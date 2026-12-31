from __future__ import annotations

import re
import time
import unicodedata
from threading import Event
from typing import TYPE_CHECKING

from one_dragon.base.geometry.point import Point
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils import str_utils
from one_dragon.utils.log_utils import log

from .open_compendium import BagelOpenCompendium
from .operation import (
    BagelOperation,
    BagelOutOfRaidRetryableFailure,
    is_context_stopped,
    is_non_retryable_status,
    is_stop,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from one_dragon.base.operation.context_event_bus import ContextEventItem
    from one_dragon.base.operation.operation_base import OperationResult
    from one_dragon.base.operation.operation_round_result import OperationRoundResult
    from zzz_od.context.zzz_context import ZContext

SHOP_BACK_POS: Point = Point(84, 50)
"""大富豪商店左上角返回按钮坐标。"""
SHOP_PERMANENT_TAB_POS: Point = Point(196, 302)
"""大富豪商店左侧「常驻商店」选项坐标。"""
PLUS_BUTTON_POS: Point = Point(1271, 677)
"""兑换确认弹窗右侧「+」增加数量按钮坐标。"""
CONFIRM_BUTTON_POS: Point = Point(1122, 756)
"""兑换确认弹窗右下角「确认」按钮坐标。"""
HUB_SHOP_BUTTON_POS: Point = Point(1577, 500)
"""主页面右侧「商店」卡片坐标；区域认不出时兜底点击。"""
CARD_LIST_RECT: Rect = Rect(400, 240, 1850, 950)
"""门卡专柜商品列表区域；只在这里 OCR 找房卡标题。"""
CARD_NAME_MIN_SCORE: float = 0.8
"""商品标题与目标卡名的最低相似度（LCS 长度 / 较长串长度）。

门禁卡名两两最高相似的是「光映中心二层会客室」与「光映中心顶层会议室」（0.78），
其次「中层研究区保藏室」与「中层研究区净化室」（0.75），门槛必须高于它们，否则目标卡不在
当前页时会买成另一张。7 字卡名错 1 字为 0.86，「仓储中心二层板房」折行只读到前 12 字为 0.92，仍能命中。
"""
DIALOG_CARD_MIN_SCORE: float = 0.82
"""兑换弹窗卡名模糊复核的最低相似度；7 字卡错 1 字为 0.86，12 字折行为 0.92，低于 7 字须完全一致。"""
DIALOG_CARD_MIN_GAP: float = 0.08
"""兑换弹窗卡名与其余已知门禁卡的最小领先分差，避免落入两张相似卡之间的模糊读数。"""
DIALOG_WAIT_MAX: int = 5
"""点击房卡后等待兑换确认弹窗出现的最大轮次。"""
EXCHANGE_READ_ATTEMPTS: int = 3
"""单次核对兑换弹窗的最大停滞帧数（首次 + 最多额外重读两帧）。"""
EXCHANGE_READ_TIMEOUT_SECONDS: float = 12.0
"""加量后持续追帧核对的单调时钟总上限（秒），低于节点 20 秒超时，防止长动画无限等待。"""
_KNOWN_CARD_NAMES: tuple[str, ...] = (
    '巴哈姆特仓库二层', '风蚀公路加油站', '风蚀公路汽车旅馆二层',
    '无力野人镇芝邦邦餐厅', '无力野人镇仓储中心二层板房', '绮梦沙滩魅影水族馆西门',
    '光映中心顶层会议室', '光映中心二层会客室', '光映中心一层休息室',
    '六昏街录像店一楼', '白鸽二期工程顶层',
    '顶层「魂龛」主机区', '中层供电中心设备间', '中层研究区保藏室',
    '中层7号样本收押区', '中层研究区净化室', '底层仓库保管室',
    '底层设备配件室', '顶层专用电梯',
)
"""已知门禁卡名称表，用于弹窗复核时排除与其他相似卡名的混淆。"""
DIALOG_HEADER_RECT: Rect = Rect(500, 270, 1420, 370)
"""兑换确认弹窗标题行；「兑换确认」区域没认出时在这一行里再找一次。"""
DIALOG_ITEM_RECT: Rect = Rect(782, 420, 1253, 474)
"""兑换弹窗的「房间名 × 张数」，避开右侧时钟图标和下一行说明。"""
DIALOG_COUNT_RECT: Rect = Rect(866, 591, 1055, 632)
"""兑换弹窗灰条中的「兑换数量 × 张数」，独立复核商品行的张数。"""
GAIN_TITLE_RECT: Rect = Rect(860, 390, 1060, 455)
"""购买后「获得」弹窗的标题区域，标题文字约在 (930,405)-(990,440)。

不能全屏找「获得」：兑换确认弹窗的说明文字「……的门禁获得大量物资」也含这两个字，
弹窗没关掉（如齿轮硬币不足）时会被误判成已买到。
"""
ORDER_MAX_COUNT: int = 30
"""一个房间一次最多买的张数：兑换确认弹窗里逐次点「+」加量，张数越多越耗时。"""


def plan_keycard_orders(
    needs: Sequence[tuple[str, int]], quota: int, capacity: tuple[int, int] | None,
) -> list[tuple[str, int]]:
    """把仓库空位和本次剩余购买额度轮流分给要买卡的房间。

    门禁卡在仓库里一张占一格，放不下的卡会进背包。每个房间最多买它需要的张数（不超过
    ``ORDER_MAX_COUNT``）；空位或额度不够时按 ``needs`` 的顺序一张一张轮流分。读不到空位时只给第一个房间买 1 张。

    Args:
        needs: 要买卡的 ``(房间, 需要的张数)``，按房间清单顺序。
        quota: 本次任务还能买的张数。
        capacity: 核对库存时读到的仓库 ``(占用, 容量)``；读不到为 None。

    Returns:
        ``(房间, 张数)`` 列表，只含张数大于 0 的房间；空列表表示仓库已满、额度用完或没有要买的房间。
    """
    if not needs or quota <= 0:
        return []
    if capacity is None:
        return [(needs[0][0], 1)]
    budget = min(max(0, capacity[1] - capacity[0]), quota)
    wanted = [min(count, ORDER_MAX_COUNT) for _room, count in needs]
    got = [0] * len(needs)
    while budget > 0:
        progressed = False
        for index, limit in enumerate(wanted):
            if budget > 0 and got[index] < limit:
                got[index] += 1
                budget -= 1
                progressed = True
        if not progressed:
            break
    return [(room, count) for (room, _wanted), count in zip(needs, got, strict=True) if count > 0]


def card_title_score(text: str, target: str) -> float:
    """商品标题与目标卡名的相似度：去掉空格和间隔号后，LCS 长度除以较长串长度。"""
    clean_text = text.replace(' ', '').replace('·', '')
    clean_target = target.replace(' ', '').replace('·', '')
    if not clean_text or not clean_target:
        return 0.0
    common_len = str_utils.longest_common_subsequence_length(clean_text, clean_target)
    return common_len / max(len(clean_text), len(clean_target))


_MULTIPLY_MARKS: str = r'×xX✕✖✗✘╳⨯\*∗'
"""乘号与乘号变体字符集；归一化全半角后，商品名中不得混入这些符号。"""


def _normalize_card_name(text: str) -> str:
    """归一化全半角、空白、间隔号与括号变体，便于唯一性比对。"""
    return re.sub(r'[\s·「」『』【】\[\]（）()]', '', unicodedata.normalize('NFKC', text))


def parse_exchange_item(text: str) -> tuple[str, str] | None:
    """解析兑换弹窗商品行：归一化全半角后，必须仅含唯一数量分隔符与合法正整数。"""
    compact = ''.join(unicodedata.normalize('NFKC', text).split())
    match = re.fullmatch(rf'([^{_MULTIPLY_MARKS}]+)[×xX]([1-9][0-9]*)', compact)
    if match is None:
        return None
    return match[1], match[2]


def dialog_card_matches(observed: str, target: str) -> bool:
    """判断兑换弹窗识别到的卡名是否唯一指向目标门禁卡。

    归一化全半角与括号后，拒绝卡名内残留额外数字或乘号变体；完全一致直接放行；7 字以上卡名
    允许极少数 OCR 错漏或长名折行，但必须高于 ``DIALOG_CARD_MIN_SCORE`` 且明显领先于其余已知门禁卡。
    """
    clean_obs = _normalize_card_name(observed)
    clean_target = _normalize_card_name(target)
    if not clean_obs or not clean_target:
        return False
    if re.search(rf'[{_MULTIPLY_MARKS}]', clean_obs) and not re.search(rf'[{_MULTIPLY_MARKS}]', clean_target):
        return False
    if re.findall(r'\d+', clean_obs) != re.findall(r'\d+', clean_target):
        return False
    if clean_obs == clean_target:
        return True
    if len(clean_target) < 7:
        return False
    score = str_utils.longest_common_subsequence_length(clean_obs, clean_target) / max(len(clean_obs), len(clean_target))
    if score < DIALOG_CARD_MIN_SCORE:
        return False
    for other in _KNOWN_CARD_NAMES:
        clean_other = _normalize_card_name(other)
        if clean_other == clean_target:
            continue
        other_score = str_utils.longest_common_subsequence_length(clean_obs, clean_other) / max(len(clean_obs), len(clean_other))
        if other_score >= CARD_NAME_MIN_SCORE or score - other_score < DIALOG_CARD_MIN_GAP:
            return False
    return True


def _sort_ocr_matches(matches: Sequence[object]) -> list[object]:
    """按阅读顺序（先分行再从左到右）整理 OCR 识别框，容忍同行轻微纵坐标抖动。"""
    items = list(matches)
    if len(items) <= 1:
        return items
    positioned: list[tuple[float, float, float, object]] = []
    for item in items:
        rect = getattr(item, 'rect', None)
        if not isinstance(rect, Rect):
            return items
        cy = (rect.y1 + rect.y2) / 2.0
        height = max(1.0, float(rect.y2 - rect.y1))
        positioned.append((cy, height, float(rect.x1), item))
    positioned.sort(key=lambda entry: (entry[0], entry[2]))
    rows: list[list[tuple[float, float, float, object]]] = []
    for entry in positioned:
        cy, height, _x1, _item = entry
        if rows:
            row_cy = sum(item[0] for item in rows[-1]) / len(rows[-1])
            row_h = min(item[1] for item in rows[-1])
            if abs(cy - row_cy) <= max(12.0, min(height, row_h) * 0.5):
                rows[-1].append(entry)
                continue
        rows.append([entry])
    ordered: list[object] = []
    for row in rows:
        row.sort(key=lambda entry: entry[2])
        ordered.extend(entry[3] for entry in row)
    return ordered


class BagelBuyKeycard(BagelOperation):
    """自动前往主页面的商店，一次购买一个或多个房间的门禁卡。

    具体流程：
    1. 确保停在贝果计划-主页面（若在仓库/备战/选图则退回，若在大世界则通过快捷手册进入）；
    2. 点击右侧「商店」卡片进入大富豪商店；
    3. 左侧选择「常驻商店」，上方选择「门卡专柜」；
    4. 下滑商品列表，OCR 识别匹配当前房间名称的房卡；
    5. 点击房卡呼出「兑换确认」弹窗；
    6. 核对弹窗卡名与两处数量后，最多发送一轮「+」调整数量（上限 30 张），提交前再次核对；
    7. 点击「确认」提交兑换，等待并关闭「获得」提示弹窗；
    8. 还有下一个房间时，把商品列表滑回顶部，回到第 4 步；
    9. 全部买完后点击左上角返回，回到主页面。

    某个房间失败时停止。submitted 只记录尝试提交的订单，到账由卡包库存核实。
    """

    def __init__(self, ctx: ZContext, orders: Sequence[tuple[str, int]]) -> None:
        """
        Args:
            ctx: 绝区零上下文。
            orders: 依次购买的 ``(房间显示名称, 张数)``；名称与商店内房卡名称对应，张数上限 30 张。
        """
        if not orders:
            raise ValueError('没有要买的门禁卡')
        super().__init__(ctx, op_name='贝果-购买门禁卡', timeout_seconds=120 + 60 * (len(orders) - 1))
        self.orders: tuple[tuple[str, int], ...] = tuple(
            (name, max(1, min(count, ORDER_MAX_COUNT))) for name, count in orders
        )
        self.submitted: list[tuple[str, int]] = []
        self._order_index: int = 0
        self._scroll_count: int = 0
        self._scroll_back: int = 0
        """换下一个房间前，还要把商品列表往回滑几次。"""
        self._exchange_paused: Event = Event()
        self._reset_exchange()

    def _reset_exchange(self) -> None:
        """只在新订单开始时重置弹窗与加号预算，暂停不返还已发出的点击。"""
        self._dialog_checks: int = 0
        self._dialog_read_started: bool = False
        self._plus_remaining: int | None = None
        self._plus_sent: int = 0
        self._confirm_clicked: bool = False
        self._gain_seen: bool = False
        self._result_confirmed: bool = False
        self._finish_checks: int = 0
        self._return_waits: int = 0
        self._exchange_paused.clear()

    @property
    def room_name(self) -> str:
        """当前要买的房间显示名称。"""
        return self.orders[self._order_index][0]

    @property
    def count(self) -> int:
        """当前房间要买的张数。"""
        return self.orders[self._order_index][1]

    _PRE_SUBMIT_NODES: frozenset[str] = frozenset({
        '准备前往商店',
        '打开商店',
        '切换门卡专柜',
        '查找并选择房卡',
        '兑换确认弹窗',
    })

    def _is_retryable_pre_submit_status(self, node: str, status: str) -> bool:
        """仅白名单内的首笔提交前 UI/页面超时允许复位，未知失败默认不复位。"""
        if node == '准备前往商店':
            return status == self.STATUS_TIMEOUT or BagelOpenCompendium.is_retryable_ui_failure(status)
        if node == '打开商店':
            return status in (self.STATUS_TIMEOUT, '未找到 商店', '点击失败 商店')
        if node == '切换门卡专柜':
            return status in (self.STATUS_TIMEOUT, '未找到 门卡专柜', '点击失败 门卡专柜')
        if node == '查找并选择房卡':
            return status in (self.STATUS_TIMEOUT, '未找到门禁卡', f'在商店门卡专柜中未找到门禁卡「{self.room_name}」')
        if node == '兑换确认弹窗':
            return (
                status == self.STATUS_TIMEOUT
                or status == '未能呼出门禁卡兑换确认弹窗'
                or status == f'「{self.room_name}」核对兑换数量超时，请核对弹窗'
            )
        return False

    def out_of_raid_retry_failure(
        self, result: OperationResult,
    ) -> BagelOutOfRaidRetryableFailure | None:
        """严苛门禁：仅首笔尚未提交、未发加量/确认点击的白名单 UI/超时失败允许复位。"""
        if (result.success
                or self.submitted
                or self._order_index != 0
                or self._plus_sent > 0
                or self._confirm_clicked
                or is_context_stopped(self.ctx)
                or is_non_retryable_status(result.status)):
            return None
        status = result.status or ''
        if not status or '发生暂停' in status:
            return None
        node = self._current_node.cn if self._current_node is not None else None
        if node not in self._PRE_SUBMIT_NODES or not self._is_retryable_pre_submit_status(node, status):
            return None
        return BagelOutOfRaidRetryableFailure(
            stage='自动买卡提交前',
            reason=status,
            allow_normal_world=(node == '准备前往商店'),
            allow_shop_dialog=(node == '兑换确认弹窗'),
        )

    def handle_init(self) -> None:
        """每次运行重置计数与状态。"""
        super().handle_init()
        self.submitted = []
        self._order_index = 0
        self._scroll_count = 0
        self._scroll_back = 0
        self._reset_exchange()

    def _on_pause(self, e: ContextEventItem | None = None) -> None:
        """记录暂停并要求重新核对兑换，即使回调到达时已经恢复。"""
        self._exchange_paused.set()
        super()._on_pause(e)

    def handle_resume(self) -> None:
        """恢复回调可能先到，同样作废暂停前的画面。"""
        self._exchange_paused.set()
        super().handle_resume()

    def _check_shop_areas(self) -> OperationRoundResult | None:
        for name in ('标题', '常驻商店'):
            if self.ctx.screen_loader.get_area('贝果-商店', name) is None:
                return self.round_fail(f'区域未配置 {name}')
        return None

    def _in_shop(self) -> bool:
        """核对是否已在大富豪商店：标题或左栏「常驻商店」任一区域认出即可。"""
        return any(
            self.round_by_find_area(self.last_screenshot, '贝果-商店', name).is_success
            for name in ('标题', '常驻商店')
        )

    def _ocr_texts(self, rect: Rect) -> list[str]:
        """当前截图在指定区域内的 OCR 文本，先裁剪再识别，并按阅读顺序整理。"""
        matches = self.ctx.ocr_service.get_ocr_result_list(
            image=self.last_screenshot, rect=rect, crop_first=True,
        )
        return [str(item.data) for item in _sort_ocr_matches(matches)]

    def _dialog_open(self) -> bool:
        """兑换确认弹窗是否开着：先认区域，没认出再在弹窗标题行里找「兑换确认」。"""
        if self.round_by_find_area(self.last_screenshot, '贝果-商店', '兑换确认').is_success:
            return True
        return any('兑换确认' in text for text in self._ocr_texts(DIALOG_HEADER_RECT))

    @operation_node(name='准备前往商店', is_start_node=True, timeout_seconds=30)
    def prepare_navigation(self) -> OperationRoundResult:
        """从当前画面返回或进入主页面。"""
        missing = self._check_shop_areas()
        if missing is not None:
            return missing
        if self._in_shop():
            return self.round_success('已在商店')
        if self._at_main_page():
            return self.round_success('已在主页面')

        # 若在选图、备战、仓库等子页面，点击左上返回；区域缺失直接失败不吞错。
        for screen_name, area_name in (
            ('贝果-选图', '前往备战'),
            ('贝果-备战', '预设组合'),
            ('贝果-仓库', '放入仓库'),
        ):
            found = self.round_by_find_area(self.last_screenshot, screen_name, area_name)
            if found.is_fail:
                return found
            if found.is_success:
                back = self.round_by_click_area('菜单', '返回')
                if back.is_fail:
                    return back
                return self.round_wait('从子页面返回主页面', wait=0.8)

        # 若在大世界，通过快捷手册进入；原样透传子操作失败状态，绝不改写异常或配置缺失。
        world = self.round_by_find_area(self.last_screenshot, '大世界-普通', '快捷手册')
        if world.is_fail:
            return world
        if world.is_success:
            log.info('贝果买卡：在大世界画面，打开快捷手册进入主页面')
            operation = BagelOpenCompendium(self.ctx)
            operation.reset_stage = '自动买卡提交前'
            res = operation.execute()
            if is_stop(self.ctx, res.status):
                return self.round_fail('人工结束')
            if not res.success:
                return self.round_by_op_result(res)
            if res.status == self.STATUS_RESET_REQUIRED and isinstance(res.data, BagelOutOfRaidRetryableFailure):
                return self.round_ui_failure(res.data.reason)
            if res.status != '已到贝果入口' or res.data is not None:
                return self.round_fail(f'快捷手册返回未知结果：{res.status}')
            self.screenshot()
            return self.round_wait('等待主页面加载', wait=1.0)

        # 未知弹窗兜底：点击返回；区域缺失直接返回失败。
        back = self.round_by_click_area('菜单', '返回')
        if back.is_fail:
            return back
        return self.round_wait('尝试返回主页面', wait=0.6)

    @node_from(from_name='准备前往商店', status='已在主页面')
    @operation_node(name='打开商店', timeout_seconds=15)
    def open_shop(self) -> OperationRoundResult:
        """在主页面点击中间右侧的商店。"""
        missing = self._check_shop_areas()
        if missing is not None:
            return missing
        if self._in_shop():
            return self.round_success('已打开商店')

        # 尝试通过区域查找并点击；区域缺失直接停机，不走坐标兜底。
        click_res = self.round_by_find_and_click_area(
            self.last_screenshot, '贝果计划-主页面', '商店', success_wait=1.0, retry_wait=0.5,
        )
        if click_res.is_fail:
            return click_res
        if not click_res.is_success:
            # 坐标兜底点击
            self.ctx.controller.click(HUB_SHOP_BUTTON_POS)
            log.info('点击主页面商店按钮坐标 %s', HUB_SHOP_BUTTON_POS)

        return self.round_wait('等待打开商店', wait=1.0)

    @node_from(from_name='打开商店', status='已打开商店')
    @node_from(from_name='准备前往商店', status='已在商店')
    @operation_node(name='切换门卡专柜', timeout_seconds=15)
    def switch_shop_tabs(self) -> OperationRoundResult:
        """左侧点「常驻商店」，等页签出现后点上方「门卡专柜」。

        3.4 起门禁卡从「战备直售」移到新增的「门卡专柜」页签（#139）。上方页签随左栏切换，
        所以「门卡专柜」认到文字才点，不按坐标盲点；认不到时等待，由节点超时结束；区域缺失立刻停机。
        """
        if self.ctx.screen_loader.get_area('贝果-商店', '门卡专柜') is None:
            return self.round_fail('区域未配置 门卡专柜')
        if not self.node_clicked:
            self.ctx.controller.click(SHOP_PERMANENT_TAB_POS)
            self.node_clicked = True
            return self.round_wait('已点击常驻商店', wait=0.5)
        result = self.round_by_find_and_click_area(self.last_screenshot, '贝果-商店', '门卡专柜')
        if result.is_fail:
            return result
        if result.is_success:
            return self.round_success('已切换门卡专柜', wait=0.5)
        return self.round_wait('等待门卡专柜页签', wait=0.5)

    def _match_card_rect(self) -> Rect | None:
        """在商品列表区域里匹配对应房间的房卡标题，返回标题文字区域。"""
        results = self.ctx.ocr_service.get_ocr_result_list(
            image=self.last_screenshot, rect=CARD_LIST_RECT, crop_first=True,
        )
        best_rect: Rect | None = None
        best_score: float = 0.0
        for item in results:
            score = card_title_score(str(item.data), self.room_name)
            if score >= CARD_NAME_MIN_SCORE and score > best_score:
                best_score = score
                best_rect = item.rect
        return best_rect

    @node_from(from_name='切换门卡专柜', status='已切换门卡专柜')
    @node_from(from_name='处理购买结果并返回', status='购买下一个房间的房卡')
    @operation_node(name='查找并选择房卡', timeout_seconds=30)
    def find_and_select_card(self) -> OperationRoundResult:
        """在商品列表中查找对应房卡；未显示则下滑列表。换房间后先滑回顶部再找。"""
        if self._scroll_back > 0:
            self._scroll_back -= 1
            # 以 300 像素/s 的速度向下拖拽 500 像素使列表上滑；滑过顶部不影响。
            self.ctx.controller.drag_to(
                start=Point(1100, 250),
                end=Point(1100, 750),
                duration=500.0 / 300.0,
            )
            return self.round_wait('商品列表滑回顶部', wait=0.5)
        rect = self._match_card_rect()
        if rect is not None:
            # 准备打开新弹窗，先前在商店导航或翻页时的暂停不影响新弹窗。
            self._exchange_paused.clear()
            click_point = Point(rect.center.x, rect.center.y + 40)
            log.info('在商店中找到门禁卡「%s」，文字区域 %s，点击位置 %s', self.room_name, rect, click_point)
            self.ctx.controller.click(click_point)
            return self.round_success('已点击房卡', wait=0.8)

        if self._scroll_count < 4:
            self._scroll_count += 1
            log.info('当前未见门禁卡「%s」，向下滑动商品列表 500 像素 (第 %s 次)', self.room_name, self._scroll_count)
            # 以 300 像素/s 的速度向上拖拽 500 像素使列表下滑
            self.ctx.controller.drag_to(
                start=Point(1100, 750),
                end=Point(1100, 250),
                duration=500.0 / 300.0,
            )
            return self.round_wait('向下滑动商品列表', wait=0.5)

        return self.round_ui_failure(f'在商店门卡专柜中未找到门禁卡「{self.room_name}」')

    @node_from(from_name='查找并选择房卡', status='已点击房卡')
    @operation_node(name='兑换确认弹窗', timeout_seconds=20, screenshot_before_round=False)
    def confirm_exchange(self) -> OperationRoundResult:
        """核对弹窗卡名与两处数量；整笔最多按差额发送一轮加号，异常保留现场停止。"""
        if len(self.submitted) > self._order_index:
            return self.round_success('已确认兑换')
        resumed = self._exchange_paused.is_set()
        if resumed:
            self._exchange_paused.clear()
            if self._dialog_read_started or self._plus_sent > 0:
                return self.round_fail(
                    f'「{self.room_name}」核对或调整兑换数量期间发生暂停，无法核实最新数量，已保留现场停止，请核对弹窗',
                )
            time.sleep(0.3)

        # 尚未出现弹窗时（含选卡后暂离恢复），统一复用剩余弹窗加载等待轮次。
        reuse_frame = False
        if self._plus_remaining is None:
            interrupted = self._exchange_interruption()
            if interrupted is not None:
                return interrupted
            self.screenshot()
            interrupted = self._exchange_interruption()
            if interrupted is not None:
                return interrupted
            if not self._dialog_open():
                self._dialog_checks += 1
                if self._dialog_checks > DIALOG_WAIT_MAX:
                    return self.round_ui_failure('未能呼出门禁卡兑换确认弹窗')
                return self.round_wait('等待兑换确认弹窗', wait=0.5)
            self._dialog_read_started = True
            reuse_frame = True

        expect_target = self._plus_remaining == 0
        current, error = self._read_exchange_count(
            expect_target=expect_target, reuse_first=reuse_frame,
        )
        interrupted = self._exchange_interruption()
        if interrupted is not None:
            return interrupted
        if current is None:
            return self.round_ui_failure(error or f'无法确认「{self.room_name}」与兑换数量，请核对弹窗')
        if current > self.count:
            return self.round_fail(f'「{self.room_name}」兑换数量 {current} 张超过目标 {self.count} 张，请核对弹窗')

        if current < self.count:
            needed = self.count - current
            if self._plus_remaining is None:
                self._plus_remaining = needed
            else:
                # 暂停恢复时只允许按实数缩减余量，已发出的加号不补回预算。
                self._plus_remaining = min(self._plus_remaining, needed)
            if self._plus_remaining == 0:
                return self.round_fail(f'「{self.room_name}」兑换数量 {current} 张不足目标 {self.count} 张，请核对弹窗')
            while self._plus_remaining:
                interrupted = self._exchange_interruption()
                if interrupted is not None:
                    return interrupted
                self._plus_remaining -= 1
                self._plus_sent += 1
                if not self.ctx.controller.click(PLUS_BUTTON_POS):
                    return self.round_fail('调整兑换数量失败，请核对弹窗')
                time.sleep(0.08)
            interrupted = self._exchange_interruption()
            if interrupted is not None:
                return interrupted
            time.sleep(0.3)
            current, error = self._read_exchange_count(expect_target=True)
            interrupted = self._exchange_interruption()
            if interrupted is not None:
                return interrupted
            if current is None:
                return self.round_ui_failure(error or f'无法确认「{self.room_name}」与兑换数量，请核对弹窗')
            if current > self.count:
                return self.round_fail(f'「{self.room_name}」兑换数量 {current} 张超过目标 {self.count} 张，请核对弹窗')
            if current != self.count:
                return self.round_fail(f'「{self.room_name}」兑换数量 {current} 张不足目标 {self.count} 张，请核对弹窗')
        else:
            self._plus_remaining = 0

        # 点击可能已经生效但回执丢失，发出前就封住本笔的再次提交入口。
        self._confirm_clicked = True
        self.submitted.append((self.room_name, self.count))
        if not self.ctx.controller.click(CONFIRM_BUTTON_POS):
            return self._unknown_result()
        return self.round_success('已确认兑换', wait=1.0)

    def _exchange_interruption(self) -> OperationRoundResult | None:
        """停止即结束，暂停后交回框架等待恢复，再用新画面重读。"""
        if self.ctx.run_context.is_context_stop:
            return self.round_fail('人工结束')
        if self._exchange_paused.is_set() or not self.ctx.run_context.is_context_running:
            self._exchange_paused.set()
            return self.round_wait('等待恢复后重新核对门禁卡和兑换数量')
        return None

    def _read_exchange_count(
        self, *, expect_target: bool, reuse_first: bool = False,
    ) -> tuple[int | None, str | None]:
        """有限重读弹窗卡名与两处数量；加量后若数量严格递增接近目标则复位停滞计数，并受总时限约束。"""
        last_count: int | None = None
        last_error: str | None = None
        highest_below: int | None = None
        stalled = 0
        progress = 0
        max_progress = max(0, self.count - 1)
        deadline = time.monotonic() + EXCHANGE_READ_TIMEOUT_SECONDS
        first = True
        while stalled < EXCHANGE_READ_ATTEMPTS:
            if not first:
                if time.monotonic() >= deadline:
                    return None, f'「{self.room_name}」核对兑换数量超时，请核对弹窗'
                time.sleep(0.3)
                if time.monotonic() >= deadline:
                    return None, f'「{self.room_name}」核对兑换数量超时，请核对弹窗'
            if self._exchange_paused.is_set() or not self.ctx.run_context.is_context_running:
                return None, None
            if not (first and reuse_first):
                self.screenshot()
            first = False
            if self._exchange_paused.is_set() or not self.ctx.run_context.is_context_running:
                return None, None
            if not self._dialog_open():
                last_count = None
                last_error = f'无法确认「{self.room_name}」与兑换数量，请核对弹窗'
                stalled += 1
                if time.monotonic() >= deadline:
                    return None, f'「{self.room_name}」核对兑换数量超时，请核对弹窗'
                continue
            self._dialog_read_started = True
            item = ''.join(''.join(self._ocr_texts(DIALOG_ITEM_RECT)).split())
            parsed = parse_exchange_item(item)
            if parsed is None:
                last_count = None
                last_error = f'无法确认「{self.room_name}」与兑换数量，请核对弹窗'
                stalled += 1
                if time.monotonic() >= deadline:
                    return None, f'「{self.room_name}」核对兑换数量超时，请核对弹窗'
                continue
            observed_name, count_text = parsed
            if not dialog_card_matches(observed_name, self.room_name):
                last_count = None
                last_error = f'弹窗商品「{observed_name}」与目标「{self.room_name}」不符，请核对弹窗'
                stalled += 1
                if time.monotonic() >= deadline:
                    return None, f'「{self.room_name}」核对兑换数量超时，请核对弹窗'
                continue
            label = ''.join(
                unicodedata.normalize('NFKC', ''.join(self._ocr_texts(DIALOG_COUNT_RECT))).split(),
            )
            if not re.fullmatch(r'兑换数量[×xX]' + count_text, label):
                last_count = None
                last_error = f'「{self.room_name}」两处兑换数量不一致，请核对弹窗'
                stalled += 1
                if time.monotonic() >= deadline:
                    return None, f'「{self.room_name}」核对兑换数量超时，请核对弹窗'
                continue
            current = int(count_text)
            if time.monotonic() >= deadline:
                return None, f'「{self.room_name}」核对兑换数量超时，请核对弹窗'
            if current >= self.count or not expect_target:
                return current, None
            last_count = current
            last_error = None
            if highest_below is None:
                highest_below = current
                stalled = 1
            elif current > highest_below and progress < max_progress:
                highest_below = current
                progress += 1
                stalled = 1
            else:
                stalled += 1
        return last_count, last_error

    def _unknown_result(self) -> OperationRoundResult:
        return self.round_fail(f'「{self.room_name}」兑换结果不明，停止购买，请核对门禁卡和齿轮硬币')

    @node_from(from_name='兑换确认弹窗', status='已确认兑换')
    @operation_node(name='处理购买结果并返回', timeout_seconds=25, screenshot_before_round=False)
    def finish_and_return(self) -> OperationRoundResult:
        """分开处理等待获得、关闭提示与返回主页面，暂停恢复保留已确认的事实。"""
        if self._exchange_paused.is_set():
            self._exchange_paused.clear()
        self.screenshot()
        gain = any('获得' in text for text in self._ocr_texts(GAIN_TITLE_RECT))
        dialog_open = not gain and self._dialog_open()
        clear = not gain and not dialog_open
        in_shop = clear and self._in_shop()
        at_main = clear and not in_shop and self._at_main_page()
        interrupted = self._exchange_interruption()
        if interrupted is not None:
            return interrupted

        if gain:
            self._gain_seen = True
            self._finish_checks = 0
            log.info('关闭门禁卡获得提示弹窗')
            self.ctx.controller.click(Point(960, 950))
            return self.round_wait('等待获得弹窗关闭', wait=0.6)

        if not self._gain_seen and not self._result_confirmed:
            self._finish_checks += 1
            if self._finish_checks >= 3:
                if dialog_open:
                    return self.round_fail(
                        f'「{self.room_name}」兑换弹窗未关闭，兑换结果不明，请核对门禁卡和齿轮硬币',
                    )
                return self._unknown_result()
            return self.round_wait('等待门禁卡兑换结果', wait=0.6)

        if not self._result_confirmed:
            if clear and (in_shop or at_main):
                self._result_confirmed = True
                self._finish_checks = 0
                self._return_waits = 0
            else:
                self._finish_checks += 1
                if self._finish_checks >= 5:
                    return self._unknown_result()
                return self.round_wait('等待获得弹窗关闭', wait=0.6)

        if self._order_index + 1 < len(self.orders):
            if not in_shop:
                if at_main:
                    return self._unknown_result()
                self._finish_checks += 1
                if self._finish_checks >= 3:
                    return self._unknown_result()
                return self.round_wait('等待返回商店继续下一笔', wait=0.6)
            self._order_index += 1
            self._reset_exchange()
            self._scroll_back = self._scroll_count + 1
            self._scroll_count = 0
            return self.round_success('购买下一个房间的房卡')

        if at_main:
            return self.round_success('已提交兑换，等待核对门禁卡库存')
        if in_shop:
            self._return_waits = 0
            self.ctx.controller.click(SHOP_BACK_POS)
            return self.round_wait('点击返回主页面', wait=1.0)
        self._return_waits += 1
        if self._return_waits >= 3:
            self.round_by_click_area('菜单', '返回')
            return self.round_wait('尝试返回主页面', wait=0.8)
        return self.round_wait('等待返回主页面', wait=0.6)
