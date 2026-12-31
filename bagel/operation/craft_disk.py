from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils.log_utils import log

from ..vision import screen
from .open_compendium import BagelOpenCompendium
from .operation import (
    BagelOperation,
    is_context_paused,
    is_context_stopped,
    is_stop,
)

if TYPE_CHECKING:
    from cv2.typing import MatLike
    from one_dragon.base.operation.operation_base import OperationResult
    from one_dragon.base.operation.operation_round_result import OperationRoundResult
    from zzz_od.context.zzz_context import ZContext

MIN_DISKS_TO_CRAFT: int = 3
"""每合成 1 张高速迷宫存盘需要消耗的常规迷宫存盘数量。"""
ONE_KEY_CRAFT_MAX_ATTEMPTS: int = 3
"""点击一键合成后未弹出预览的最大尝试次数；超出按无可合成存盘跳过。"""
CONFIRM_MAX_CLICKS: int = 3
"""点击一键合成预览「确认」后弹窗仍未关闭的最大次数；超出按硬币不足取消并返回。"""
OPEN_DECODE_CLICK_COOLDOWN: float = 3.0
"""点击「解算中心」后这么久内只等待加载，不重复点击，避免切页慢时误点进槽位视图。"""
OPEN_DECODE_MAX_CLICKS: int = 2
"""打开解算中心最多点击次数；超出后只等待界面切换。"""
SALE_EXIT_CLICK_COOLDOWN: float = 3.0
"""点击「取消出售」后这么久内只轮询是否已退出出售模式。"""
WAREHOUSE_CLICK_COOLDOWN: float = 3.0
"""点击「存盘合成/出售」后这么久内只轮询是否已进入迷宫存盘仓库。"""
SLOT_VIEW_ESC_COOLDOWN: float = 2.0
"""在槽位视图按 ESC 后这么久内只等待画面切换，不重复按键。"""
SLOT_VIEW_MAX_ESC: int = 2
"""退出槽位视图最多按 ESC 的次数；超出仍停留则判定无法退出。"""


def parse_disk_count(text: str) -> int | None:
    """解析解算中心常规迷宫存盘数量；无法确认时返回 None。"""
    cleaned = text.strip()
    if not cleaned or not re.fullmatch(r'\d+', cleaned):
        return None
    return int(cleaned)


def parse_craftable_button_count(text: str) -> int | None:
    """解析迷宫存盘仓库左下角「合成(N)」里的可合成次数；「取消合成」或无数字返回 None。"""
    cleaned = ''.join(text.split())
    if not cleaned or '取消' in cleaned:
        return None
    match = re.search(r'合成[（(](\d+)[）)]', cleaned)
    if match is None:
        return None
    return int(match.group(1))


def parse_preview_craft_count(text: str) -> int | None:
    """解析一键合成预览弹窗里的「共计合成高级存盘数量: N」。"""
    cleaned = ''.join(text.split())
    match = re.search(r'数量[:：]?(\d+)', cleaned)
    if match is None:
        return None
    return int(match.group(1))


def parse_sale_income(text: str) -> int | None:
    """只接受完整金额，允许空格和千分位分隔符。"""
    amount = text.strip(' ').replace('，', ',')
    if not re.fullmatch(r'0|[1-9][0-9]*|[1-9][0-9]{0,2}([, ])[0-9]{3}(?:\1[0-9]{3})*', amount):
        return None
    return int(amount.replace(',', '').replace(' ', ''))


def craft_completed(result: OperationResult) -> bool:
    if not result.success or result.data is not None:
        return False
    if result.status in (BagelCraftDisk.STATUS_NOTHING_TO_CRAFT, BagelCraftDisk.STATUS_SKIPPED_COINS,
                         BagelCraftDisk.STATUS_CRAFTED):
        return True
    return bool(re.fullmatch(rf'{BagelCraftDisk.STATUS_CRAFTED} [1-9][0-9]* 个', result.status or ''))


class BagelCraftDisk(BagelOperation):
    """解算中心领取、合成高速迷宫存盘、出售用完的红数据存盘，再返回主页面。"""

    STATUS_CRAFTED: str = '已合成高速迷宫存盘'
    STATUS_NOTHING_TO_CRAFT: str = '无可合成的高速迷宫存盘'
    STATUS_SKIPPED_COINS: str = '一键合成未完成，可能齿轮硬币不足'

    def __init__(self, ctx: ZContext) -> None:
        super().__init__(ctx, op_name='贝果-自动管理迷宫存盘', timeout_seconds=120)
        self._claim_clicked = False
        self.crafted_count: int | None = None
        """本次从一键合成预览读到的预计合成数量；未读到为 None。"""
        self._no_craft_checks: int = 0
        self._one_key_attempts: int = 0
        self._confirm_clicks: int = 0
        self._gain_seen: bool = False
        self._clear_frames: int = 0
        self._outcome_status: str = self.STATUS_NOTHING_TO_CRAFT
        self._open_decode_clicks: int = 0
        self._open_decode_clicked_at: float | None = None
        self._slot_view_esc: int = 0
        self._slot_view_esc_at: float | None = None
        self._warehouse_clicked_at: float | None = None
        self._sale_exit_clicked_at: float | None = None
        self._reset_sale()

    def _reset_sale(self) -> None:
        self._pause_gen = 0
        self._frame_gen = self._pause_snapshot()
        self._last_sale_stamp: float | None = None
        self._clear_selection()

    def _clear_selection(self) -> None:
        self._selected_gen: tuple[int, float, float] | None = None
        self._quick_select_dark = False
        self._last_income: int | None = None

    def _pause_snapshot(self) -> tuple[int, float, float]:
        # 主仓在恢复回调前先更新操作的累计暂停时间，同时兼容上下文提供的累计值。
        return self._pause_gen, self.pause_total_time, getattr(self.ctx.run_context, 'total_pause_time', 0)

    def screenshot(self) -> MatLike:
        self._frame_gen = self._pause_snapshot()
        return super().screenshot()

    def handle_init(self) -> None:
        """每次运行重置计数与状态。"""
        super().handle_init()
        self._claim_clicked = False
        self.crafted_count = None
        self._no_craft_checks = 0
        self._one_key_attempts = 0
        self._confirm_clicks = 0
        self._gain_seen = False
        self._clear_frames = 0
        self._outcome_status = self.STATUS_NOTHING_TO_CRAFT
        self._open_decode_clicks = 0
        self._open_decode_clicked_at = None
        self._slot_view_esc = 0
        self._slot_view_esc_at = None
        self._warehouse_clicked_at = None
        self._sale_exit_clicked_at = None
        self._reset_sale()

    def handle_pause(self) -> None:
        super().handle_pause()
        self._pause_gen += 1
        self._clear_selection()

    def handle_resume(self) -> None:
        # 暂停事件可能排队到恢复后才送达，被主仓跳过。
        self._pause_gen += 1
        self._clear_selection()
        super().handle_resume()

    @property
    def _craft_submitted(self) -> bool:
        """只有点过预览确认，本轮「获得」才可能是合成结果。"""
        return self._confirm_clicks > 0

    def _in_decode_center(self) -> bool:
        """当前是否在解算中心页面。"""
        return any(
            self.round_by_find_area(self.last_screenshot, '贝果-解算中心', name).is_success
            for name in ('标题', '存盘合成出售')
        )

    def _in_decode_slot_view(self) -> bool:
        """当前是否误入无标题栏的解算槽位视图：筛选、数据金专购与一键填充同时可见。"""
        if not all(
            self.round_by_find_area(self.last_screenshot, '贝果-解算中心', name).is_success
            for name in ('筛选', '数据金专购', '一键填充')
        ):
            return False
        return not (
            self._in_decode_center()
            or self._in_disk_warehouse()
            or self._gain_open()
            or self._preview_open()
        )

    def _reset_slot_view_esc(self) -> None:
        """回到正常解算中心总览页或主页面后，重置槽位视图 ESC 计数。"""
        self._slot_view_esc = 0
        self._slot_view_esc_at = None

    def _exit_decode_slot_view(self) -> OperationRoundResult:
        """按 ESC 退出槽位视图；冷却内只等待，超过次数仍停留则明确失败。"""
        now = time.monotonic()
        if (
            self._slot_view_esc_at is not None
            and now - self._slot_view_esc_at < SLOT_VIEW_ESC_COOLDOWN
        ):
            return self.round_wait('等待退出解算槽位视图', wait=0.4)
        if self._slot_view_esc >= SLOT_VIEW_MAX_ESC:
            return self.round_fail('无法退出解算中心槽位视图')
        self._slot_view_esc += 1
        self._slot_view_esc_at = now
        self.ctx.controller.btn_press('esc', press_time=0.1)
        return self.round_wait('已按ESC退出解算槽位视图', wait=0.6)

    def _in_disk_warehouse(self) -> bool:
        """当前是否在迷宫存盘仓库页面。"""
        return self.round_by_find_area(self.last_screenshot, '贝果-存盘仓库', '标题').is_success

    def _in_craft_mode(self) -> bool:
        """当前是否已在迷宫存盘仓库的合成模式。"""
        return any(
            self.round_by_find_area(self.last_screenshot, '贝果-存盘仓库', name).is_success
            for name in ('合成预览', '取消合成')
        )

    def _preview_open(self) -> bool:
        """一键合成预览弹窗是否开着。"""
        return self.round_by_find_area(
            self.last_screenshot, '贝果-存盘仓库', '一键合成预览标题',
        ).is_success

    def _gain_open(self) -> bool:
        """领取、合成与出售共用的「获得」弹窗是否开着。"""
        return self.round_by_find_area(
            self.last_screenshot, '贝果-存盘仓库', '获得标题',
        ).is_success

    def _close_gain(self) -> OperationRoundResult:
        if self.round_by_find_and_click_area(self.last_screenshot, '贝果-存盘仓库', '获得确认').is_success:
            return self.round_wait('已点击获得弹窗确认，等待关闭', wait=0.6)
        return self.round_wait('等待识别获得弹窗确认按钮', wait=0.5)

    def _click_back(self) -> bool:
        """通过主程序「菜单/返回」模板识别并点击左上角返回图标。"""
        return self.round_by_find_and_click_area(
            self.last_screenshot, '菜单', '返回',
        ).is_success

    @operation_node(name='准备前往解算中心', is_start_node=True, timeout_seconds=30)
    def prepare_navigation(self) -> OperationRoundResult:
        """从当前画面回到或进入贝果计划-主页面。"""
        if self._gain_open():
            return self._close_gain()
        if self._preview_open():
            return self.round_success('已在预览弹窗')
        if self._in_disk_warehouse():
            return self.round_success('已在存盘仓库')
        if self._in_decode_center():
            self._reset_slot_view_esc()
            return self.round_success('已在解算中心')
        if self._at_main_page():
            self._reset_slot_view_esc()
            return self.round_success('已在主页面')

        if (
            self.round_by_find_area(self.last_screenshot, '贝果-选图', '前往备战').is_success
            or self.round_by_find_area(self.last_screenshot, '贝果-备战', '预设组合').is_success
            or self.round_by_find_area(self.last_screenshot, '贝果-仓库', '放入仓库').is_success
            or self.round_by_find_area(self.last_screenshot, '贝果-商店', '标题').is_success
        ):
            self._click_back()
            return self.round_wait('从子页面返回主页面', wait=0.8)

        if self.round_by_find_area(self.last_screenshot, '大世界-普通', '快捷手册').is_success:
            log.info('贝果自动合成：当前在大世界画面，通过快捷手册进入主页面')
            res = BagelOpenCompendium(self.ctx).execute()
            if is_stop(self.ctx, res.status):
                return self.round_fail('人工结束')
            if not res.success:
                return self.round_by_op_result(res)
            if res.status != '已到贝果入口' or res.data is not None:
                return self.round_fail(f'快捷手册返回未知结果：{res.status}')
            self.screenshot()
            return self.round_wait('等待主页面加载', wait=1.0)

        if self._in_decode_slot_view():
            return self._exit_decode_slot_view()

        self._click_back()
        return self.round_wait('尝试返回主页面', wait=0.6)

    @node_from(from_name='准备前往解算中心', status='已在主页面')
    @operation_node(name='打开解算中心', timeout_seconds=20)
    def open_decode_center(self) -> OperationRoundResult:
        """在贝果主页面 OCR 识别并点击右侧「解算中心」，切页慢时防连点并处理槽位视图。"""
        if self._gain_open():
            return self._close_gain()
        if self._in_decode_center():
            self._reset_slot_view_esc()
            return self.round_success('已打开解算中心')

        if self._slot_view_esc > 0 and self._at_main_page():
            # ESC 已把槽位视图退回主页面，重置恢复计数与点击额度后重新尝试。
            self._reset_slot_view_esc()
            self._open_decode_clicks = 0
            self._open_decode_clicked_at = None

        now = time.monotonic()
        cooling = (
            self._open_decode_clicked_at is not None
            and now - self._open_decode_clicked_at < OPEN_DECODE_CLICK_COOLDOWN
        )
        if self._open_decode_clicks > 0:
            if self._in_decode_slot_view():
                return self._exit_decode_slot_view()
            if cooling or self._open_decode_clicks >= OPEN_DECODE_MAX_CLICKS:
                return self.round_wait('等待解算中心加载', wait=0.4)
            if not self._at_main_page():
                return self.round_wait('等待解算中心加载', wait=0.4)

        clicked = self.round_by_find_and_click_area(
            self.last_screenshot, '贝果计划-主页面', '解算中心',
        ).is_success
        if clicked:
            self._open_decode_clicks += 1
            self._open_decode_clicked_at = time.monotonic()
            return self.round_wait('已点击解算中心，等待加载', wait=0.8)
        if self._in_decode_slot_view():
            return self._exit_decode_slot_view()
        return self.round_wait('等待识别主页面解算中心入口', wait=0.5)

    @node_from(from_name='打开解算中心', status='已打开解算中心')
    @node_from(from_name='准备前往解算中心', status='已在解算中心')
    @operation_node(name='一键领取', timeout_seconds=12)
    def claim_rewards(self) -> OperationRoundResult:
        if self._gain_open():
            return self._close_gain()
        if not self._in_decode_center():
            return self.round_wait('等待返回解算中心', wait=0.4)
        if self._claim_clicked or not screen.disk_button_lit(self.ctx, self.last_screenshot, '贝果-解算中心', '一键领取'):
            return self.round_success()
        for name in ('一键领取', '一键领取宽框'):
            if self.round_by_find_and_click_area(self.last_screenshot, '贝果-解算中心', name).is_success:
                self._claim_clicked = True
                return self.round_wait('已点击一键领取，等待领取结果', wait=1.0)
        return self.round_retry('等待识别一键领取', wait=0.4)

    @node_from(from_name='一键领取', success=False, status='等待识别一键领取')
    @node_from(from_name='一键领取', success=False, status=BagelOperation.STATUS_TIMEOUT)
    @operation_node(name='跳过领取', screenshot_before_round=False)
    def skip_claim(self) -> OperationRoundResult:
        if is_stop(self.ctx, self.previous_node.status):
            return self.round_fail('人工结束')
        log.warning('贝果存盘：一键领取未完成（%s），跳过领取，继续管理存盘', self.previous_node.status)
        return self.round_success()

    @node_from(from_name='跳过领取')
    @node_from(from_name='一键领取')
    @operation_node(name='打开迷宫存盘仓库', timeout_seconds=15)
    def open_disk_warehouse(self) -> OperationRoundResult:
        """在解算中心确认可合成后，OCR 识别并点击左下角「存盘合成/出售」。"""
        if self._gain_open():
            return self._close_gain()
        if self._in_disk_warehouse():
            return self.round_success('已打开存盘仓库')
        if not self._in_decode_center():
            return self.round_wait('等待解算中心加载', wait=0.5)

        if not self.node_clicked:
            craftable_badge = self.round_by_find_area(
                self.last_screenshot, '贝果-解算中心', '可合成',
            ).is_success
            if not craftable_badge:
                count_text = screen.read_area(
                    self.ctx, self.last_screenshot, '贝果-解算中心', '常规存盘数量',
                )
                regular_count = parse_disk_count(count_text)
                if regular_count is not None and regular_count < MIN_DISKS_TO_CRAFT:
                    self._no_craft_checks += 1
                    if self._no_craft_checks < 2:
                        return self.round_wait('复核常规迷宫存盘数量', wait=0.4)
                    log.info(
                        '贝果自动合成：当前常规迷宫存盘 %s 张，不足 %s 张，跳过合成',
                        regular_count, MIN_DISKS_TO_CRAFT,
                    )
                    self._outcome_status = self.STATUS_NOTHING_TO_CRAFT
                    return self.round_success('无需合成')
            self._no_craft_checks = 0

        return self._click_warehouse()

    def _click_warehouse(self) -> OperationRoundResult:
        now = time.monotonic()
        if not self.node_clicked:
            # 框架切换节点时会重置 node_clicked，这里同步清掉上个节点留下的冷却。
            self._warehouse_clicked_at = None
        if (
            self._warehouse_clicked_at is not None
            and now - self._warehouse_clicked_at < WAREHOUSE_CLICK_COOLDOWN
        ):
            return self.round_wait('等待进入迷宫存盘仓库', wait=0.4)
        clicked = self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-解算中心', '存盘合成出售',
        ).is_success
        if clicked:
            self.node_clicked = True
            self._warehouse_clicked_at = time.monotonic()
            return self.round_wait('已点击存盘合成/出售，等待进入迷宫存盘仓库', wait=0.8)
        return self.round_wait('等待识别存盘合成/出售按钮', wait=0.5)

    @node_from(from_name='打开迷宫存盘仓库', status='已打开存盘仓库')
    @node_from(from_name='准备前往解算中心', status='已在存盘仓库')
    @operation_node(name='进入存盘合成模式', timeout_seconds=15)
    def enter_craft_mode(self) -> OperationRoundResult:
        """在迷宫存盘仓库 OCR 识别并点击左下角「合成」进入合成模式。"""
        if self._gain_open():
            return self._close_gain()
        if self._preview_open():
            return self.round_success('已在预览弹窗')
        if self._in_craft_mode():
            return self.round_success('已进入合成模式')
        if self._in_sale_mode():
            return self.round_success('无需合成')
        if not self._in_disk_warehouse():
            return self.round_wait('等待迷宫存盘仓库加载', wait=0.5)

        button_text = screen.read_area(
            self.ctx, self.last_screenshot, '贝果-存盘仓库', '合成按钮',
        )
        if '取消合成' in button_text:
            return self.round_success('已进入合成模式')
        button_count = parse_craftable_button_count(button_text)
        if button_count == 0:
            log.info('贝果自动合成：仓库合成按钮显示可合成 0 次，跳过合成')
            self._outcome_status = self.STATUS_NOTHING_TO_CRAFT
            return self.round_success('无需合成')

        clicked = self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-存盘仓库', '合成',
        ).is_success
        if clicked:
            return self.round_wait('已点击合成，等待进入合成模式', wait=0.6)
        return self.round_wait('等待识别左下角合成按钮', wait=0.5)

    @node_from(from_name='进入存盘合成模式', status='已进入合成模式')
    @operation_node(name='点击一键合成', timeout_seconds=15)
    def click_one_key_craft(self) -> OperationRoundResult:
        """在合成模式下 OCR 识别并点击右下角「一键合成」。"""
        if self._gain_open():
            return self._close_gain()
        if self._preview_open():
            return self.round_success('已打开一键合成预览')

        if self.round_by_find_area(
            self.last_screenshot, '贝果-存盘仓库', '缺少迷宫存盘',
        ).is_success:
            log.info('贝果自动合成：当前缺少迷宫存盘，跳过合成')
            self._outcome_status = self.STATUS_NOTHING_TO_CRAFT
            return self.round_success('无需合成')

        if self._one_key_attempts >= ONE_KEY_CRAFT_MAX_ATTEMPTS:
            log.info('贝果自动合成：点击一键合成后未弹出预览，可能可合成存盘不足，跳过合成')
            self._outcome_status = self.STATUS_NOTHING_TO_CRAFT
            return self.round_success('无需合成')

        clicked = self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-存盘仓库', '一键合成',
        ).is_success
        if clicked:
            self._one_key_attempts += 1
            return self.round_wait('已点击一键合成，等待预览弹窗', wait=0.7)
        return self.round_wait('等待识别右下角一键合成按钮', wait=0.5)

    @node_from(from_name='点击一键合成', status='已打开一键合成预览')
    @node_from(from_name='进入存盘合成模式', status='已在预览弹窗')
    @node_from(from_name='准备前往解算中心', status='已在预览弹窗')
    @operation_node(name='确认一键合成', timeout_seconds=20)
    def confirm_craft_preview(self) -> OperationRoundResult:
        """在一键合成预览弹窗中，于放宽的 OCR 区域识别并点击「确认」。"""
        if self._gain_open():
            if not self._craft_submitted:
                return self._close_gain()
            return self.round_success('已确认合成')
        if not self._preview_open():
            if self._craft_submitted:
                return self.round_success('已确认合成')
            return self.round_wait('等待一键合成预览弹窗', wait=0.5)

        if self.crafted_count is None:
            summary_text = screen.read_area(
                self.ctx, self.last_screenshot, '贝果-存盘仓库', '一键合成数量',
            )
            self.crafted_count = parse_preview_craft_count(summary_text)
            if self.crafted_count is not None:
                log.info('贝果自动合成：预览预计合成高速迷宫存盘 %s 个', self.crafted_count)

        if self._confirm_clicks >= CONFIRM_MAX_CLICKS:
            log.warning('贝果自动合成：一键合成预览弹窗未关闭，可能齿轮硬币不足，取消本次合成')
            clicked = self.round_by_find_and_click_area(
                self.last_screenshot, '贝果-存盘仓库', '一键合成取消',
            ).is_success
            if clicked:
                self._outcome_status = self.STATUS_SKIPPED_COINS
                return self.round_success('取消合成', wait=0.6)
            return self.round_wait('等待识别预览弹窗取消按钮', wait=0.5)

        clicked = self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-存盘仓库', '一键合成确认',
        ).is_success
        if clicked:
            self._confirm_clicks += 1
            return self.round_wait('已点击一键合成确认，等待合成结果', wait=0.8)
        return self.round_wait('在预览弹窗底部寻找确认按钮', wait=0.5)

    def _cancel_remaining_preview(self) -> OperationRoundResult:
        clicked = self.round_by_find_and_click_area(self.last_screenshot, '贝果-存盘仓库', '一键合成取消')
        if not clicked.is_success:
            return self.round_wait('等待识别预览弹窗取消按钮', wait=0.5)
        if self._craft_submitted and self._outcome_status != self.STATUS_SKIPPED_COINS:
            self._confirm_clicks = 0
            self.crafted_count = None
            self._outcome_status = '未确认合成结果，已取消预览'
        return self.round_wait('取消残留预览弹窗', wait=0.6)

    @node_from(from_name='确认一键合成', status='已确认合成')
    @operation_node(name='确认获得存盘', timeout_seconds=15)
    def confirm_gain(self) -> OperationRoundResult:
        """在「获得」弹窗 OCR 识别并点击「确认」按钮并等待弹窗关闭。"""
        if self._gain_open():
            self._gain_seen = True
            return self._close_gain()

        if self._preview_open():
            return self._cancel_remaining_preview()

        if not self._gain_seen and self._clear_frames < 2:
            self._clear_frames += 1
            return self.round_wait('确认获得弹窗是否出现', wait=0.5)

        if self._craft_submitted:
            self._outcome_status = self.STATUS_CRAFTED
        return self.round_success('已关闭获得弹窗')

    def _in_sale_mode(self) -> bool:
        return self.round_by_find_area(self.last_screenshot, '贝果-存盘仓库', '出售预览').is_success

    def _sale_button_lit(self, name: str) -> bool:
        return screen.disk_button_lit(self.ctx, self.last_screenshot, '贝果-存盘仓库', name)

    @node_from(from_name='确认获得存盘', status='已关闭获得弹窗')
    @node_from(from_name='打开迷宫存盘仓库', status='无需合成')
    @node_from(from_name='进入存盘合成模式', status='无需合成')
    @node_from(from_name='点击一键合成', status='无需合成')
    @node_from(from_name='确认一键合成', status='取消合成')
    @operation_node(name='进入存盘出售模式', timeout_seconds=20)
    def enter_sale_mode(self) -> OperationRoundResult:
        if self._gain_open():
            return self._close_gain()
        if self._preview_open():
            return self._cancel_remaining_preview()
        # 常规存盘不足时在解算中心就跳过了合成，仍须进仓库出售。
        if self._in_decode_center():
            return self._click_warehouse()
        if not self._in_disk_warehouse():
            return self.round_wait('等待迷宫存盘仓库加载', wait=0.5)
        if self._in_craft_mode():
            self.round_by_find_and_click_area(self.last_screenshot, '贝果-存盘仓库', '取消合成')
            return self.round_wait('等待退出合成模式', wait=0.6)
        if self._in_sale_mode():
            return self.round_success()
        # 「出售」也能匹配「取消出售」，先排除切换中的画面。
        if self.round_by_find_area(self.last_screenshot, '贝果-存盘仓库', '取消出售').is_success:
            return self.round_wait('等待出售预览', wait=0.4)
        if self.round_by_find_and_click_area(self.last_screenshot, '贝果-存盘仓库', '出售').is_success:
            return self.round_success('已点击出售', wait=0.6)
        return self.round_wait('等待识别出售按钮', wait=0.5)

    def _new_sale_frame(self) -> bool:
        if self._last_sale_stamp is not None and self.last_screenshot_time <= self._last_sale_stamp:
            return False
        self._last_sale_stamp = self.last_screenshot_time
        return True

    def _sale_income(self) -> int | None:
        return parse_sale_income(screen.read_coin_value(
            self.ctx, self.last_screenshot, '贝果-存盘仓库', '收益', single_box=True,
        ))

    def _sale_click_gate(self, generation: tuple[int, float, float]) -> OperationRoundResult | None:
        if is_context_stopped(self.ctx):
            self._selected_gen = None
            return self.round_fail('人工结束')
        if self.operation_usage_time >= self.timeout_seconds:
            self._selected_gen = None
            return self.round_fail(self.STATUS_TIMEOUT)
        if is_context_paused(self.ctx) or generation != self._pause_snapshot():
            self._clear_selection()
            return self.round_wait('等待恢复后重新核对出售预览', wait=0.4)
        if self.last_screenshot_time != self._last_sale_stamp:
            return self.round_retry('等待重新核对出售预览', wait=0.4)
        return None

    @node_from(from_name='进入存盘出售模式')
    @node_from(from_name='确认出售存盘', status='重新核对出售预览')
    @operation_node(name='快速选择存盘', timeout_seconds=10, node_max_retry_times=5)
    def select_used_disks(self) -> OperationRoundResult:
        generation = self._frame_gen
        if generation != self._pause_snapshot():
            self._clear_selection()
            return self.round_wait('重新核对出售预览', wait=0.4)
        if not self._new_sale_frame():
            return self.round_retry('等待出售预览新画面', wait=0.4)
        if self._gain_open():
            self._clear_selection()
            return self._close_gain()
        was_dark = self._quick_select_dark
        self._quick_select_dark = False
        if not self._in_sale_mode():
            return self.round_retry('等待出售预览', wait=0.4)
        income = self._sale_income()
        if income or self._sale_button_lit('确认出售'):
            log.warning('贝果存盘：已有选中的存盘，跳过出售')
            return self.round_success('跳过出售')
        if income is None:
            return self.round_retry('等待出售收益刷新', wait=0.4)
        if not self._sale_button_lit('快速选择'):
            if was_dark:
                return self.round_success('跳过出售')
            self._quick_select_dark = True
            return self.round_retry('等待快速选择刷新', wait=0.4)
        gated = self._click_guarded_text(
            self.last_screenshot, '贝果-存盘仓库', '快速选择', lambda: self._sale_click_gate(generation),
        )
        if gated is not None:
            return gated
        self._selected_gen = generation
        self._last_income = None
        return self.round_success('已快速选择', wait=0.6)

    @node_from(from_name='快速选择存盘', status='已快速选择')
    @operation_node(name='确认出售存盘', timeout_seconds=10, node_max_retry_times=5)
    def confirm_sale(self) -> OperationRoundResult:
        """仅在本次快速选择后连续两张新图收益一致、确认均亮时提交。"""
        generation = self._selected_gen
        if generation != self._frame_gen or generation != self._pause_snapshot():
            self._clear_selection()
            return self.round_success('重新核对出售预览')
        if not self._new_sale_frame():
            return self.round_retry('等待出售预览新画面', wait=0.4)
        if self._gain_open():
            self._clear_selection()
            return self._close_gain()
        previous = self._last_income
        self._last_income = None
        if not self._in_sale_mode():
            return self.round_retry('等待出售预览刷新', wait=0.4)
        income = self._sale_income()
        if not income:
            return self.round_retry('出售收益为零或无法识别', wait=0.4)
        if not self._sale_button_lit('确认出售'):
            return self.round_retry('确认出售尚未亮起', wait=0.4)
        self._last_income = income
        if income != previous:
            return self.round_retry('复核出售收益', wait=0.4)
        gated = self._click_guarded_text(
            self.last_screenshot, '贝果-存盘仓库', '确认出售', lambda: self._sale_click_gate(generation),
        )
        if gated is not None:
            return gated
        return self.round_success('已点击确认出售', wait=0.6)

    @node_from(from_name='确认出售存盘', status='已点击确认出售')
    @operation_node(name='领取出售收益', timeout_seconds=15)
    def collect_sale_income(self) -> OperationRoundResult:
        if self._gain_open():
            return self._close_gain()
        if self.node_clicked and self._in_sale_mode() and not any(
            self._sale_button_lit(name) for name in ('快速选择', '确认出售')
        ):
            log.info('贝果存盘：已出售用完的红数据存盘')
            return self.round_success()
        return self.round_wait('等待领取出售收益并返回出售预览', wait=0.4)

    @node_from(from_name='快速选择存盘', status='跳过出售')
    @node_from(from_name='快速选择存盘', success=False)
    @node_from(from_name='确认出售存盘', success=False)
    @node_from(from_name='领取出售收益')
    @node_from(from_name='领取出售收益', success=False)
    @operation_node(name='退出存盘出售模式', timeout_seconds=15)
    def leave_sale_mode(self) -> OperationRoundResult:
        if is_stop(self.ctx, self.previous_node.status):
            return self.round_fail('人工结束')
        if self.previous_node.is_fail and self.previous_node.status not in (
            self.STATUS_TIMEOUT, '等待重新核对出售预览', '等待出售预览新画面', '等待出售预览',
            '等待出售收益刷新', '等待快速选择刷新', '等待出售预览刷新', '出售收益为零或无法识别',
            '确认出售尚未亮起', '复核出售收益',
        ):
            return self.round_fail(self.previous_node.status)
        if not self.node_clicked and self.previous_node.is_fail:
            log.warning('贝果存盘：%s未完成（%s），退出本次出售', self.previous_node.name, self.previous_node.status)
        if self._gain_open():
            return self._close_gain()
        if self._in_disk_warehouse() and not self._in_sale_mode():
            return self.round_success()
        now = time.monotonic()
        if (
            self._sale_exit_clicked_at is not None
            and now - self._sale_exit_clicked_at < SALE_EXIT_CLICK_COOLDOWN
        ):
            return self.round_wait('等待退出出售模式', wait=0.4)
        if self.round_by_find_and_click_area(self.last_screenshot, '贝果-存盘仓库', '取消出售').is_success:
            self._sale_exit_clicked_at = time.monotonic()
            return self.round_wait('已取消出售，等待返回存盘仓库', wait=0.6)
        return self.round_wait('等待退出出售模式', wait=0.4)

    @node_from(from_name='退出存盘出售模式')
    @operation_node(name='返回贝果主页面', timeout_seconds=25)
    def return_to_hub(self) -> OperationRoundResult:
        """通过识别返回图标连续退回：迷宫存盘仓库 -> 解算中心 -> 贝果主页面。"""
        if self._at_main_page():
            self._reset_slot_view_esc()
            if self._outcome_status == self.STATUS_CRAFTED and self.crafted_count:
                status = f'{self.STATUS_CRAFTED} {self.crafted_count} 个'
            else:
                status = self._outcome_status
            log.info('贝果自动合成结束并已返回主页面：%s', status)
            return self.round_success(status)

        if self._gain_open():
            return self._close_gain()

        if self._preview_open():
            return self._cancel_remaining_preview()

        if self._in_disk_warehouse():
            if self._click_back():
                return self.round_wait('从迷宫存盘仓库返回解算中心', wait=0.8)
            return self.round_wait('等待识别存盘仓库返回按钮', wait=0.5)

        if self._in_decode_center():
            self._reset_slot_view_esc()
            if self._click_back():
                return self.round_wait('从解算中心返回主页面', wait=0.8)
            return self.round_wait('等待识别解算中心返回按钮', wait=0.5)

        if self._in_decode_slot_view():
            return self._exit_decode_slot_view()

        self._click_back()
        return self.round_wait('等待返回主页面', wait=0.8)
