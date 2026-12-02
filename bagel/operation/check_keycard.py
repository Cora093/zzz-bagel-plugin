from __future__ import annotations

from typing import TYPE_CHECKING

from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils.log_utils import log

from ..screenshot import save_screenshot
from ..vision.keycard_pack import (
    CELL_COUNT,
    DETAIL_TITLE_RECT,
    FILTER_ALL_POS,
    MAP_TAB_POS,
    PACK_BUTTON_POS,
    PACK_CLOSE_POS,
    cell_center,
    count_rect,
    match_pack_card,
    parse_pack_count,
    selected_pack_cell,
    selected_pack_map,
    title_matches,
)
from ..vision.screen import parse_capacity_pair, read_area
from .operation import BagelOperation

if TYPE_CHECKING:
    from one_dragon.base.geometry.rectangle import Rect
    from one_dragon.base.operation.operation_round_result import OperationRoundResult
    from zzz_od.context.zzz_context import ZContext

FILTER_CHECKS: int = 4
"""切到「全部」筛选最多点几次；全仓占用读数依赖它。"""
PACK_OPEN_CLICKS: int = 4
"""点钥匙按钮打开卡包的最多次数。"""
PACK_CLOSE_CLICKS: int = 4
"""点关闭按钮的最多次数；用完仍没关上就停止，保留现场。"""
TAB_CLICK_MAX: int = 3
"""切换地图后必须辨认出页签高亮，最多点击三次。"""
CELL_CLICK_MAX: int = 2
"""复核卡名时最多点同一格两次，未选中就略过。"""
COUNT_READ_MAX: int = 3
"""认出目标卡后，读不清持有张数时最多重读几帧。"""
CELL_SETTLE_SECONDS: float = 0.5
"""点卡格后等右侧详情切换的时间。"""


class BagelCheckKeycard(BagelOperation):
    """打开邦邦卡包，读目标房间门禁卡的持有张数，读完关闭卡包。

    持有张数包含仓库和安全箱里的卡。优先用卡面定位，读取同一帧中该格下方的张数。
    模板未确认时，逐格核对选中高亮和右侧卡名，再读选中格的张数。
    张数为 0 以 ``STATUS_NO_CARD`` 结束；不多于 ``reserve`` 以 ``STATUS_RESERVE`` 结束；
    否则以 ``STATUS_OK`` 成功，``data`` 为张数。两个停止状态的 ``data`` 是仓库 ``(占用, 容量)``，
    读不到为 None，供自动买卡定张数。

    ``from_prepare`` 为真时从备战页进出仓库；否则就在当前仓库（结算仓库）读，读完不离开。
    无论读到什么，结束前都会关掉卡包。
    """

    STATUS_OK: str = '房卡库存充足'
    STATUS_NO_CARD: str = '仓库没有该房间的门禁卡'
    STATUS_RESERVE: str = '仓库该房间的门禁卡已到保留张数'
    STOP_STATUSES: tuple[str, ...] = (STATUS_NO_CARD, STATUS_RESERVE)
    """仓库没有可用的卡：调用方应买卡或正常结束任务。"""

    def __init__(
        self, ctx: ZContext, map_name: str, room_name: str, *, from_prepare: bool, reserve: int = 0,
        room_id: str = '',
    ) -> None:
        """
        Args:
            map_name: 房间所在地图，决定点卡包里的哪个页签。
            room_name: 房间显示名称，与卡包详情里的卡名一致。
            room_id: 房间标识，用于定位卡包模板；缺省时按卡名复核。
            from_prepare: 是否从备战页进入仓库并在读完后返回备战。
            reserve: 保留张数；持有张数不多于它就按没有可用的卡处理。
        """
        super().__init__(ctx, op_name='贝果-核对房卡库存', timeout_seconds=90)
        self.map_name: str = map_name
        self.room_name: str = room_name
        self.room_id: str = room_id
        self.from_prepare: bool = from_prepare
        self.reserve: int = reserve
        self.capacity: tuple[int, int] | None = None
        self.count: int | None = None
        self.outcome: OperationRoundResult | None = None
        self._filter_clicks: int = 0
        self._pack_clicks: int = 0
        self._close_clicks: int = 0
        self._viewing_backpack: bool = False
        self._tab_clicks: int = 0
        self._cell: int = 0
        self._cell_clicks: int = 0
        self._title_confirmed: bool = False
        self._count_reads: int = 0

    def handle_init(self) -> None:
        """重复执行时清除前次读数与进度。"""
        super().handle_init()
        self.capacity = None
        self.count = None
        self.outcome = None
        self._filter_clicks = 0
        self._pack_clicks = 0
        self._close_clicks = 0
        self._viewing_backpack = False
        self._tab_clicks = 0
        self._visit_cell(0)

    def _at_warehouse(self) -> bool:
        return self.round_by_find_area(self.last_screenshot, '贝果-仓库', '放入仓库').is_success

    def _at_prepare(self) -> bool:
        return self.round_by_find_area(self.last_screenshot, '贝果-备战', '预设组合').is_success

    def _pack_open(self) -> bool:
        return self._has('标题', '贝果-卡包')

    def _ocr(self, rect: Rect) -> str:
        matches = self.ctx.ocr_service.get_ocr_result_list(self.last_screenshot, rect=rect, crop_first=True)
        return ''.join(match.data for match in sorted(matches, key=lambda match: (match.y, match.x)))

    @operation_node(name='打开核对仓库', is_start_node=True, timeout_seconds=20)
    def open_warehouse(self) -> OperationRoundResult:
        """备战页先切到背包视图，再点「前往仓库」；已在仓库时直接开始。"""
        if self._at_warehouse():
            return self.round_success()
        if not self.from_prepare:
            return self.round_retry('等待仓库画面', wait=0.5)
        if not self._at_prepare():
            return self.round_retry('等待备战仓库打开', wait=0.5)
        if self.node_clicked:
            return self.round_wait('已点击前往仓库，等待切换', wait=0.5)
        if self.round_by_find_area(self.last_screenshot, '贝果-备战', '前往仓库').is_success:
            result = self.round_by_find_and_click_area(
                self.last_screenshot, '贝果-备战', '前往仓库', success_wait=0.5, retry_wait=0.5,
            )
            if result.is_success:
                self.node_clicked = True
                return self.round_wait('等待备战仓库', wait=0.5)
            return result
        if not self._viewing_backpack:
            self._viewing_backpack = True
            result = self.round_by_click_area('贝果-备战', '背包数量')
            if result.is_success:
                return self.round_wait('切换到备战背包视图', wait=0.5)
            return result
        return self.round_retry('未识别前往仓库', wait=0.5)

    @node_from(from_name='打开核对仓库')
    @operation_node(name='读取仓库容量', timeout_seconds=15)
    def read_capacity(self) -> OperationRoundResult:
        """筛选切到「全部」后读仓库 ``(占用, 容量)``；读不到只记警告，容量用于自动买卡定张数。"""
        header = read_area(self.ctx, self.last_screenshot, '贝果-仓库', '仓库数量')
        if '全部' in header:
            self.capacity = parse_capacity_pair(header)
            return self.round_success()
        if self._filter_clicks >= FILTER_CHECKS:
            log.warning('贝果房卡库存：点了 %s 次全部筛选，标题仍是「%s」，仓库容量未知', self._filter_clicks, header)
            return self.round_success()
        self._filter_clicks += 1
        self.ctx.controller.click(FILTER_ALL_POS, press_time=0.05)
        return self.round_wait('点击全部筛选', wait=0.8)

    @node_from(from_name='读取仓库容量')
    @operation_node(name='打开卡包', timeout_seconds=15)
    def open_pack(self) -> OperationRoundResult:
        """点仓库左下角的钥匙按钮，认出「邦邦卡包」标题后继续。"""
        if self._pack_open():
            return self.round_success()
        if self._pack_clicks >= PACK_OPEN_CLICKS:
            return self.round_fail('点了钥匙按钮卡包仍没有打开')
        self._pack_clicks += 1
        self.ctx.controller.click(PACK_BUTTON_POS, press_time=0.05)
        return self.round_wait('点击卡包按钮', wait=1)

    @node_from(from_name='打开卡包')
    @operation_node(name='读取房卡张数', timeout_seconds=40)
    def read_count(self) -> OperationRoundResult:
        """确认地图页签后，同一帧匹配卡格并读张数。"""
        tab = MAP_TAB_POS.get(self.map_name)
        if tab is None:
            return self._conclude(self.round_fail(f'卡包没有「{self.map_name}」页签'))
        if selected_pack_map(self.last_screenshot) != self.map_name:
            if self._tab_clicks >= TAB_CLICK_MAX:
                return self._conclude(self._fail(f'无法确认已选中「{self.map_name}」卡包页签'))
            if not self._pack_open():
                return self._conclude(self._fail('核对房卡库存时卡包画面不可见'))
            self._tab_clicks += 1
            self._visit_cell(0)
            self.ctx.controller.click(tab, press_time=0.05)
            return self.round_wait('等待目标地图页签高亮', wait=0.8)
        if self.room_id:
            cell = match_pack_card(self.last_screenshot, self.room_id)
            if cell is not None:
                return self._read_cell_count(cell, '卡面模板')
        return self._read_count_by_title()

    def _visit_cell(self, index: int) -> None:
        """换格后清除前一个卡格的点击、卡名和张数读数进度。"""
        self._cell = index
        self._cell_clicks = 0
        self._title_confirmed = False
        self._count_reads = 0

    def _read_count_by_title(self) -> OperationRoundResult:
        """模板读不准时，先确认选中格，再复核右侧卡名。"""
        if self._cell >= CELL_COUNT:
            return self._conclude(self._fail(f'卡包「{self.map_name}」页里没找到「{self.room_name}」'))
        if selected_pack_cell(self.last_screenshot) != self._cell:
            if self._cell_clicks >= CELL_CLICK_MAX:
                self._visit_cell(self._cell + 1)
                return self.round_wait('卡格未选中，检查下一格', wait=0.05)
            self._title_confirmed = False
            self._cell_clicks += 1
            self.ctx.controller.click(cell_center(self._cell), press_time=0.05)
            return self.round_wait('等待卡格高亮和详情切换', wait=CELL_SETTLE_SECONDS)
        if not title_matches(self._ocr(DETAIL_TITLE_RECT), self.room_name):
            self._visit_cell(self._cell + 1)
            return self.round_wait('卡名不符，看下一格', wait=0.05)
        if not self._title_confirmed:
            self._title_confirmed = True
            return self.round_wait('再次确认选中格和卡名', wait=0.2)
        return self._read_cell_count(self._cell, '选中格与卡名')

    def _read_cell_count(self, cell: int, source: str) -> OperationRoundResult:
        """读取本帧已确认的卡格下方数字，并区分零张与读数失败。"""
        count = parse_pack_count(self._ocr(count_rect(cell)))
        if count is None:
            self._count_reads += 1
            if self._count_reads >= COUNT_READ_MAX:
                return self._conclude(self._fail(f'认出「{self.room_name}」但读不清持有张数'))
            return self.round_wait('重读持有张数', wait=0.3)
        self.count = count
        log.info('贝果房卡库存：「%s」持有 %s 张，保留 %s 张，仓库 %s（第 %s 格，%s）',
                 self.room_name, count, self.reserve, self.capacity, cell + 1, source)
        if count == 0:
            return self._conclude(self.round_fail(self.STATUS_NO_CARD, data=self.capacity))
        if count <= self.reserve:
            return self._conclude(self.round_fail(self.STATUS_RESERVE, data=self.capacity))
        return self._conclude(self.round_success(self.STATUS_OK, data=count))

    def _fail(self, reason: str) -> OperationRoundResult:
        """读取失败：存下现场截图，记下失败结果，等关卡包后返回。"""
        path = save_screenshot(self.ctx, self.last_screenshot, 'BagelKeycardPackFail')
        log.warning('贝果房卡库存读取失败：%s；现场截图 %s', reason, path)
        return self.round_fail(reason)

    def _conclude(self, outcome: OperationRoundResult) -> OperationRoundResult:
        """记下结论，进入关闭卡包。本节点总是成功，免得失败时卡包还开着。"""
        self.outcome = outcome
        return self.round_success('已读取，关闭卡包')

    @node_from(from_name='读取房卡张数')
    @operation_node(name='关闭卡包', timeout_seconds=20)
    def close_pack(self) -> OperationRoundResult:
        """点右上角关闭，直到卡包标题消失；用完次数仍开着就停止并保留现场。"""
        if not self._pack_open():
            return self.round_success()
        if self._close_clicks >= PACK_CLOSE_CLICKS:
            return self.round_fail('点了关闭按钮卡包仍开着，停止并保留现场')
        self._close_clicks += 1
        self.ctx.controller.click(PACK_CLOSE_POS, press_time=0.05)
        return self.round_wait('点击关闭卡包', wait=0.8)

    @node_from(from_name='关闭卡包')
    @operation_node(name='核对后返回备战', timeout_seconds=20)
    def return_prepare(self) -> OperationRoundResult:
        """从备战进来的走左上返回；结算仓库里读则留在原地。返回读到的结论。"""
        outcome = self.outcome
        if outcome is None:
            return self.round_fail('没有读取结论')
        if not self.from_prepare or self._at_prepare():
            return outcome
        if not self._at_warehouse():
            return self.round_wait('等待返回备战', wait=0.5)
        result = self.round_by_click_area('菜单', '返回')
        if result.is_success:
            return self.round_wait('已点击返回备战', wait=1)
        return result
