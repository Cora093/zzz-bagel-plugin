from __future__ import annotations

from typing import TYPE_CHECKING

from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils.log_utils import log

from .operation import BagelOperation

if TYPE_CHECKING:
    from one_dragon.base.operation.operation_round_result import OperationRoundResult
    from zzz_od.context.zzz_context import ZContext


class BagelClaimAuctionCoin(BagelOperation):
    """从贝果主页面进入拍卖大亨领取每日 300000 竞拍硬币后返回主页面。"""

    STATUS_ENTERED: str = '已进入拍卖大亨'
    STATUS_CLAIMED: str = '已领取每日竞拍硬币'
    STATUS_ALREADY_CLAIMED: str = '今日每日竞拍硬币已领取'
    STATUS_SKIPPED: str = '未见拍卖大亨入口，已跳过'

    def __init__(self, ctx: ZContext) -> None:
        """初始化每日拍卖大亨竞拍硬币领取操作。"""
        super().__init__(ctx, op_name='贝果-领取每日竞拍硬币', timeout_seconds=45)
        self._hub_misses: int = 0
        self._lobby_clear_frames: int = 0
        self._confirm_clicked: bool = False
        self._confirm_clicks: int = 0
        self.coin_claimed: bool = False

    def handle_init(self) -> None:
        """每次执行重置识别与点击状态。"""
        super().handle_init()
        self._hub_misses = 0
        self._lobby_clear_frames = 0
        self._confirm_clicked = False
        self._confirm_clicks = 0
        self.coin_claimed = False

    def _has_coin_popup(self) -> bool:
        """当前是否弹出「获得 300000 竞拍硬币」提示。"""
        return all(self._has(area, '贝果-拍卖大亨') for area in ('获得标题', '获得货币'))

    def _in_auction_lobby(self) -> bool:
        """当前是否停在明亮的拍卖大亨大厅界面（未被获得弹窗压暗）。"""
        return all(self._has(area, '贝果-拍卖大亨') for area in ('标题', '匹配'))

    def _click_coin_confirm(self) -> OperationRoundResult:
        """识别并点击每日竞拍硬币弹窗的确定按钮。"""
        if self._confirm_clicks >= 4:
            return self.round_fail('多次点击竞拍硬币确认按钮后弹窗仍未关闭')
        result = self.round_by_find_and_click_area(
            self.last_screenshot,
            '贝果-拍卖大亨',
            '获得确认',
            pre_delay=0.15,
            retry_wait=0.5,
        )
        if result.is_success:
            self._confirm_clicked = True
            self._confirm_clicks += 1
            return self.round_wait('已点击每日竞拍硬币确认按钮', wait=0.6)
        return result

    @operation_node(name='进入拍卖大亨', is_start_node=True, timeout_seconds=20, node_max_retry_times=3)
    def enter_auction(self) -> OperationRoundResult:
        """在贝果计划-主页面识别并点击右侧拍卖大亨模块。"""
        if self._has_coin_popup() or self._in_auction_lobby():
            return self.round_success(self.STATUS_ENTERED, wait=0.2)
        if not self._at_main_page():
            if self._has('前往备战', '贝果-选图'):
                return self.round_fail('当前在贝果选图页，不在贝果计划-主页面')
            if self._has('标题', '贝果计划-主页面'):
                return self.round_wait('等待贝果主页面加载完整', wait=0.5)
            return self.round_retry('未识别贝果计划-主页面', wait=0.5)
        if not self._has('拍卖大亨', '贝果计划-主页面'):
            self._hub_misses += 1
            if self._hub_misses >= 4:
                log.warning('贝果计划-主页面未见拍卖大亨入口，跳过每日竞拍硬币领取')
                return self.round_success(self.STATUS_SKIPPED, wait=0.1)
            return self.round_wait('等待识别拍卖大亨入口', wait=0.5)
        self._hub_misses = 0
        result = self.round_by_find_and_click_area(
            self.last_screenshot,
            '贝果计划-主页面',
            '拍卖大亨',
            until_not_find_all=[('贝果计划-主页面', '前往空洞')],
            pre_delay=0.15,
            success_wait=0.8,
            retry_wait=0.5,
        )
        if result.is_success:
            return self.round_success(self.STATUS_ENTERED, wait=0.2)
        return result

    @node_from(from_name='进入拍卖大亨', status=STATUS_ENTERED)
    @operation_node(name='确认每日竞拍硬币', timeout_seconds=20, node_max_retry_times=3)
    def confirm_daily_coins(self) -> OperationRoundResult:
        """弹出获得 300000 竞拍硬币后点击确定，确认到达拍卖大亨大厅界面。"""
        if self._has_coin_popup():
            self._lobby_clear_frames = 0
            return self._click_coin_confirm()
        if self._in_auction_lobby():
            if self._confirm_clicked:
                self.coin_claimed = True
                log.info('贝果：已领取拍卖大亨每日竞拍硬币')
                return self.round_success(self.STATUS_CLAIMED, wait=0.2)
            # 进入大厅时获得弹窗可能略晚一帧弹出，短等确认无弹窗再返回。
            self._lobby_clear_frames += 1
            if self._lobby_clear_frames >= 3:
                log.info('贝果：拍卖大亨今日已无每日竞拍硬币弹窗，直接返回主页面')
                return self.round_success(self.STATUS_ALREADY_CLAIMED, wait=0.2)
            return self.round_wait('等待确认拍卖大亨每日竞拍硬币弹窗', wait=0.6)
        return self.round_wait('等待进入拍卖大亨界面', wait=0.5)

    @node_from(from_name='确认每日竞拍硬币')
    @operation_node(name='返回贝果主页面', timeout_seconds=20, node_max_retry_times=3)
    def return_to_hub(self) -> OperationRoundResult:
        """从拍卖大亨大厅返回贝果计划-主页面。"""
        if self._at_main_page():
            return self.round_success(
                self.STATUS_CLAIMED if self.coin_claimed else self.STATUS_ALREADY_CLAIMED,
                wait=0.2,
            )
        if self._has_coin_popup():
            return self._click_coin_confirm()
        if self._in_auction_lobby():
            result = self.round_by_click_area('贝果-拍卖大亨', '返回', pre_delay=0.15)
            if result.is_success:
                return self.round_wait('已点击拍卖大亨返回，等待回到贝果主页面', wait=0.8)
            return result
        return self.round_wait('等待返回贝果计划-主页面', wait=0.5)
