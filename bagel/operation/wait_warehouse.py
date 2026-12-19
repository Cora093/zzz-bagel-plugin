from __future__ import annotations

from typing import TYPE_CHECKING

from one_dragon.base.operation.operation_node import operation_node

from .operation import BagelOperation

if TYPE_CHECKING:
    from one_dragon.base.operation.operation_base import OperationResult
    from one_dragon.base.operation.operation_round_result import OperationRoundResult
    from zzz_od.context.zzz_context import ZContext


class BagelWarehouseOperation(BagelOperation):
    """跨退出、等待、出售和入仓保留转化提示，包括节点交接时只出现一帧的提示。"""

    saw_auction_notice: bool = False

    def handle_init(self) -> None:
        super().handle_init()
        self.saw_auction_notice = False

    def _observe_notice(self) -> str | None:
        notice = self._settle_notice()
        if notice == '贝果-竞拍卡转化提示':
            self.saw_auction_notice = True
        return notice

    def _wait_for_warehouse(self) -> OperationResult:
        operation = BagelWaitWarehouse(self.ctx)
        result = operation.execute()
        self.saw_auction_notice |= operation.saw_auction_notice
        self.last_screenshot = operation.last_screenshot
        self.last_screenshot_time = operation.last_screenshot_time
        return result

    def _close_settle_notice(self) -> OperationRoundResult | None:
        """节点交接时的迟到提示也要处理，已有入仓基线不在此覆盖。"""
        if self._observe_notice() is None:
            return None
        result = self._wait_for_warehouse()
        if not result.success:
            return self.round_by_op_result(result)
        return self.round_wait('结算提示已关闭，重新核对仓库', wait=0.5)


class BagelWaitWarehouse(BagelWarehouseOperation):
    """处理结算后的提示（拟态单质失活、竞拍卡转化），确认仓库持续可见后交给物资操作。"""

    def __init__(self, ctx: ZContext) -> None:
        """最多等待三十秒；提示处理与仓库确认共用同一时限。"""
        super().__init__(ctx, op_name='贝果-等待结算仓库', timeout_seconds=30)
        self._warehouse_since: float | None = None
        self._last_observed: float | None = None
        self._warehouse_frames: int = 0

    def handle_init(self) -> None:
        """重复执行时清除前次仓库观察。"""
        super().handle_init()
        self._last_observed = None
        self._reset_warehouse()

    def handle_pause(self) -> None:
        """暂停前后的画面不能计作连续仓库帧。"""
        super().handle_pause()
        self._reset_warehouse()

    def _reset_warehouse(self) -> None:
        """提示或未知画面出现时重新累计仓库稳定条件。"""
        self._warehouse_since = None
        self._warehouse_frames = 0

    @operation_node(name='处理提示并确认仓库', is_start_node=True, timeout_seconds=30)
    def wait_warehouse(self) -> OperationRoundResult:
        """每轮优先处理专用提示；三张新截图跨越一秒才确认仓库。"""
        stamp = self.last_screenshot_time
        if self._last_observed is not None and stamp <= self._last_observed:
            return self.round_wait('等待结算仓库的新截图', wait=0.5)
        self._last_observed = stamp
        notice = self._observe_notice()
        if notice is not None:
            self._reset_warehouse()
            clicked = self.round_by_find_and_click_area(
                self.last_screenshot, notice, '确认',
                success_wait=0.5, retry_wait=0.5,
            )
            if clicked.is_fail:
                return clicked
            # 点击失败或按钮暂不可见时继续识别，仍受整个操作的三十秒时限约束。
            return self.round_wait('等待结算提示关闭' if clicked.is_success else clicked.status)
        if not all(self._has(area, '贝果-仓库') for area in ('放入仓库', '返回研究站')):
            self._reset_warehouse()
            return self.round_wait('等待结算仓库', wait=0.5)
        if self._warehouse_since is None:
            self._warehouse_since = stamp
        self._warehouse_frames += 1
        if self._warehouse_frames >= 3 and stamp - self._warehouse_since >= 1:
            return self.round_success('已到结算仓库')
        return self.round_wait('确认结算仓库持续可见', wait=0.5)
