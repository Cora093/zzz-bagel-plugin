from __future__ import annotations

from typing import TYPE_CHECKING

from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils.i18_utils import gt
from zzz_od.operation.back_to_normal_world import BackToNormalWorld

from ..vision.screen import read_area, warehouse_sale_state
from .operation import BagelOperation, execute_foreign_operation, is_stop

if TYPE_CHECKING:
    from collections.abc import Callable

    from one_dragon.base.operation.operation_round_result import OperationRoundResult
    from zzz_od.context.zzz_context import ZContext


class BagelReturn(BagelOperation):
    """从已处理完物资的结算仓库返回，区分主页面与大世界。"""

    def __init__(self, ctx: ZContext, *, startup_check: Callable[[float, bool], bool] | None = None) -> None:
        """由调用者先完成物资处理；返回大世界时不再与达塔交互。"""
        super().__init__(ctx, op_name='贝果-返回入口', timeout_seconds=60)
        self.reward_confirmed: bool = False
        self._startup_check = startup_check
        self._station_stamp: float | None = None
        self.recovery_reason: str | None = None

    def handle_init(self) -> None:
        """重跑时允许处理本次返回的奖励提示。"""
        super().handle_init()
        self.reward_confirmed = False
        self._station_stamp = None
        self.recovery_reason = None

    @node_from(from_name='返回研究站', success=False, status='未到结算仓库')
    @node_from(from_name='返回研究站', success=False, status=BagelOperation.STATUS_TIMEOUT)
    @node_from(from_name='返回研究站', success=False, status='未找到 返回研究站')
    @node_from(from_name='等待返回入口', success=False, status=BagelOperation.STATUS_TIMEOUT)
    @node_from(from_name='返回研究站', success=False, status='点击失败 返回研究站')
    @node_from(from_name='等待返回入口', success=False, status='未找到 撤离奖励确认')
    @node_from(from_name='等待返回入口', success=False, status='点击失败 撤离奖励确认')
    @operation_node(name='返回中断后等待画面', screenshot_before_round=False)
    def begin_recovery(self) -> OperationRoundResult:
        """只在首次中断时进入观察，节点内换帧不消耗恢复机会。"""
        reason = f'{self.previous_node.name}（{self.previous_node.status}）'
        if self.recovery_reason is not None:
            return self.round_fail(f'{self.recovery_reason}恢复后仍未返回：{reason}')
        self.recovery_reason = reason
        return self.round_success(f'{reason}，等待返回画面', wait=1)

    @node_from(from_name='返回中断后等待画面')
    @operation_node(name='返回中断后复核落点', timeout_seconds=10)
    def recover_world(self) -> OperationRoundResult:
        """持续核对落点和阻挡页，画面不能确认时只等待。"""
        if warehouse_sale_state(self.ctx, self.last_screenshot):
            return self.round_fail(f'{self.recovery_reason}恢复时发现仓库出售画面')
        if self._at_reward():
            return self.round_success('继续处理撤离奖励')
        arrived = self._arrival_status()
        if arrived:
            return self.round_success(arrived)
        if all(self._has(area, '贝果-仓库') for area in ('放入仓库', '返回研究站')):
            return self.round_success('从已结算仓库返回')
        label = read_area(self.ctx, self.last_screenshot, '画面-通用', '左上角-区域')
        if ''.join(label.split()) not in {gt(word, 'game') for word in ('街区', '勘域', '区域')}:
            return self.round_wait('返回中断后等待落点或已知阻挡页', wait=1)
        operation = BackToNormalWorld(self.ctx, ensure_normal_world=True)
        operation.timeout_seconds = min(20, max(0, self.timeout_seconds - self.operation_usage_time))
        result = execute_foreign_operation(operation)
        if is_stop(self.ctx, result.status):
            return self.round_fail('人工结束')
        if not result.success:
            return self.round_fail(f'{self.recovery_reason}通用返回失败：{result.status}', data=result.data)
        return self.round_success('已返回大世界')

    @node_from(from_name='返回中断后复核落点', status='从已结算仓库返回')
    @operation_node(name='返回研究站', is_start_node=True, timeout_seconds=15)
    def return_station(self) -> OperationRoundResult:
        """游戏按钮名为「返回研究站」，但实际落点由游戏的入场来源决定。"""
        if self.recovery_reason and warehouse_sale_state(self.ctx, self.last_screenshot):
            return self.round_fail(f'{self.recovery_reason}恢复时发现仓库出售画面')
        if not self._has('放入仓库', '贝果-仓库'):
            return self.round_retry('未到结算仓库', wait=1)
        if self._startup_check is not None:
            if self._station_stamp is not None or warehouse_sale_state(self.ctx, self.last_screenshot):
                return self.round_fail('启动仓库无法安全返回，停止并保留现场')
            error = self._click_startup('返回研究站', reward=False)
            if error is not None:
                return error
            self._station_stamp = self.last_screenshot_time
            return self.round_success(wait=1)
        return self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-仓库', '返回研究站', success_wait=1, retry_wait=1,
        )

    @node_from(from_name='返回中断后复核落点', status='继续处理撤离奖励')
    @node_from(from_name='返回研究站')
    @operation_node(name='等待返回入口', timeout_seconds=25)
    def wait_entry(self) -> OperationRoundResult:
        """先处理撤离奖励提示，再核对完整入口；黑屏和渐显期间只等待。"""
        if self._at_reward():
            if self.reward_confirmed:
                return self.round_fail('撤离奖励提示未关闭，已停止重复确认')
            if self._startup_check is not None:
                if self._station_stamp is None or self.last_screenshot_time <= self._station_stamp:
                    return self.round_fail('未能确认仓库返回后的撤离奖励，停止并保留现场')
                error = self._click_startup('撤离奖励确认', reward=True)
                if error is not None:
                    return error
                self.reward_confirmed = True
                return self.round_wait('等待撤离奖励提示关闭', wait=0.5)
            result = self.round_by_find_and_click_area(
                self.last_screenshot, '贝果-仓库', '撤离奖励确认',
                success_wait=1, retry_wait=0.5,
            )
            if result.is_success:
                self.reward_confirmed = True
                return self.round_wait('等待撤离奖励提示关闭', wait=0.5)
            return result
        arrived = self._arrival_status()
        if arrived:
            return self.round_success(arrived)
        return self.round_wait('等待返回主页面或大世界', wait=0.5)

    def _click_startup(self, area: str, *, reward: bool) -> OperationRoundResult | None:
        """启动恢复的容量结论只对未中断的本次返回有效，文字定位后再复核。"""
        def check() -> OperationRoundResult | None:
            if self._input_timed_out() or self._startup_check is None or not self._startup_check(self.last_screenshot_time, reward):
                return self.round_fail('无法确认仓库空位仍然有效，停止并保留现场')
            return None

        return self._click_guarded_text(self.last_screenshot, '贝果-仓库', area, check)

    def _at_reward(self) -> bool:
        """标题和说明同时出现才处理撤离奖励。"""
        return all(self._has(area, '贝果-仓库') for area in ('撤离奖励标题', '撤离奖励说明'))

    def _arrival_status(self) -> str | None:
        """区分贝果入口和普通大世界，供正常返回和恢复复用。"""
        if self._at_bagel_hub():
            return '已返回贝果入口'
        if self._has('快捷手册', '大世界-普通'):
            return '已返回大世界'
        return None
