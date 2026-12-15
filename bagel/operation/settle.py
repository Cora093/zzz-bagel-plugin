from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING

from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils.log_utils import log

from ..defs import DEFAULT_SELL_ITEMS
from ..vision import screen
from ..vision.sale_preview import plan_safe_sale
from ..vision.slots import safe_occupied_indices
from .deposit import BagelDeposit
from .operation import BagelOperation
from .sell_safe import BagelSellSafeItems
from .store_carried import BagelStoreCarried
from .wait_warehouse import BagelWaitWarehouse

if TYPE_CHECKING:
    from cv2.typing import MatLike
    from one_dragon.base.operation.operation_base import OperationResult
    from one_dragon.base.operation.operation_round_result import OperationRoundResult
    from zzz_od.context.zzz_context import ZContext


class BagelSettleWarehouse(BagelOperation):
    """正式结算先按范围逐格出售本局安全箱物品，再将剩余物品入仓；仓库旧库存与启动携带物一律不卖。"""

    STATUS_DONE: str = BagelDeposit.STATUS_DONE

    def __init__(
        self,
        ctx: ZContext,
        auto_clean: bool,
        *,
        starting: bool = False,
        sell_items: Mapping[str, Collection[str]] | None = None,
    ) -> None:
        """
        Args:
            ctx: 运行上下文。
            auto_clean: 是否开启自动出售本局带出物品；启动转存（``starting=True``）始终只入仓不出售。
            starting: True 表示首次启动转存遗留携带物（走 ``BagelStoreCarried``，绝不出售）。
            sell_items: 允许出售的 ``{物品类型: 品质集合}``；None 使用 ``DEFAULT_SELL_ITEMS``。
        """
        super().__init__(ctx, op_name='贝果-结算仓库', timeout_seconds=180)
        self.starting: bool = starting
        self.auto_clean: bool = auto_clean and not starting
        self.sell_items: dict[str, tuple[str, ...]] = (
            {name: tuple(qualities) for name, qualities in sell_items.items() if qualities}
            if sell_items is not None
            else dict(DEFAULT_SELL_ITEMS)
        )
        self.deposit_status: str = BagelDeposit.STATUS_EMPTY
        self.sale_completed: bool = False
        self.sale_coins: int | None = None
        """本局出售获得的齿轮硬币；未出售或读不到即为 None，只用于统计日志。"""
        self.pre_deposit_screenshot: MatLike | None = None
        """结算仓库刚就绪、出售和入仓前的整屏截图，只用于每局通知；启动转存不记。"""

    def handle_init(self) -> None:
        """同一操作再次运行也不能沿用上次出售结果。"""
        super().handle_init()
        self.deposit_status = BagelDeposit.STATUS_EMPTY
        self.sale_completed = False
        self.sale_coins = None
        self.pre_deposit_screenshot = None

    def _deposit(self) -> OperationResult:
        """启动转存核对全部携带物，正式结算核对安全箱剩余物品。"""
        if self.starting:
            result = BagelStoreCarried(self.ctx, return_on_remaining=True, click_when_empty=False).execute()
            if result.success and result.status != BagelDeposit.STATUS_FULL:
                result.status = BagelDeposit.STATUS_DONE if result.data.get('moved', 0) else BagelDeposit.STATUS_EMPTY
            return result
        op = BagelDeposit(self.ctx, return_on_remaining=True, click_when_empty=False)
        result = op.execute()
        if self.pre_deposit_screenshot is None:
            self.pre_deposit_screenshot = op.ready_screenshot
        return result

    def _warehouse_ready(self) -> bool:
        """启动可在备战仓库；正式结算必须在退出后的仓库。"""
        names = ('放入仓库', '批量出售' if self.starting else '返回研究站')
        return all(self.round_by_find_area(self.last_screenshot, '贝果-仓库', name).is_success for name in names)

    def _close_settle_notice(self) -> OperationRoundResult | None:
        """进入结算仓库时若出现迟到的结算提示，先复用仓库等待关闭提示。"""
        if self._settle_notice() is None:
            return None
        operation = BagelWaitWarehouse(self.ctx)
        result = operation.execute()
        self.last_screenshot = operation.last_screenshot
        self.last_screenshot_time = operation.last_screenshot_time
        if not result.success:
            return self.round_by_op_result(result)
        return self.round_wait('结算提示已关闭，重新核对仓库', wait=0.5)

    @operation_node(name='出售本局物品', is_start_node=True, timeout_seconds=110)
    def sell_new_items(self) -> OperationRoundResult:
        """正式结算且开启自动出售时，在入仓前先逐格出售安全箱里命中范围的本局物品。"""
        if self.starting:
            return self.round_success('跳过出售')
        notice = self._close_settle_notice()
        if notice is not None:
            return notice
        if not self._warehouse_ready():
            return self.round_retry('等待结算仓库画面', wait=0.5)
        if self.pre_deposit_screenshot is None:
            self.pre_deposit_screenshot = self.last_screenshot
        if not self.auto_clean:
            return self.round_success('跳过出售')
        if not self.sell_items:
            log.info('贝果结算：当前模式没有可出售的物品范围，跳过出售，全部入仓')
            return self.round_success('跳过出售')
        plan = plan_safe_sale(self.last_screenshot, self.sell_items)
        if plan is None:
            return self.round_fail('出售前安全箱格子状态不明，停止并保留现场')
        occupied, planned = plan
        if not occupied:
            log.info('贝果结算：安全箱原本 0 件，跳过出售，继续核对仓库容量')
            return self.round_success('跳过出售')
        if not planned:
            log.info('贝果结算：本局安全箱 %s 件均不在出售范围，全部入仓', len(occupied))
            return self.round_success('跳过出售')
        summary = '、'.join(f'格{slot.index + 1}:{slot.quality}{slot.item_type}' for slot in planned)
        log.info('贝果结算：本局待售 %s/%s 件（%s），仓库旧库存不参与出售',
                 len(planned), len(occupied), summary)
        result = BagelSellSafeItems(self.ctx, planned, occupied).execute()
        if not result.success:
            return self.round_by_op_result(result)
        if result.status != BagelSellSafeItems.STATUS_DONE:
            return self.round_fail(f'本局出售未完成确认（{result.status}），停止并保留现场')
        self.sale_completed = True
        self.sale_coins = result.data.get('sale_coins') if isinstance(result.data, dict) else None
        return self.round_success('已出售本局物品')

    @node_from(from_name='出售本局物品')
    @operation_node(name='剩余物品入仓', screenshot_before_round=False)
    def deposit_remaining(self) -> OperationRoundResult:
        """将未出售的本局物品（或启动携带物）入仓；仓库放不下时直接停止，绝不出售旧库存腾位。"""
        result = self._deposit()
        if not result.success:
            return self.round_by_op_result(result)
        if result.status == BagelDeposit.STATUS_FULL:
            if self.starting:
                return self.round_fail('仓库已满，启动携带物无法全部入仓，停止并保留现场')
            return self.round_fail('仓库已满，本局保留物品无法入仓，停止并保留现场')
        self.deposit_status = BagelDeposit.STATUS_DONE if self.sale_completed else result.status
        return self.round_success('已入仓')

    @node_from(from_name='剩余物品入仓', status='已入仓')
    @operation_node(name='核对结算后仓库', timeout_seconds=10)
    def verify_warehouse_capacity(self) -> OperationRoundResult:
        """用新画面确认安全箱为空且容量可读；仓库已满不阻止返回和开新局。"""
        if not self._warehouse_ready():
            return self.round_retry('等待结算后仓库画面', wait=0.5)
        occupied = safe_occupied_indices(self.last_screenshot)
        if occupied is None:
            return self.round_fail('结算后安全箱格子状态不明，停止并保留现场')
        if occupied:
            return self.round_fail('结算后安全箱里仍有物品，停止并保留现场')
        header = screen.read_area(self.ctx, self.last_screenshot, '贝果-仓库', '仓库数量')
        pair = screen.parse_capacity_pair(header)
        if pair is None:
            return self.round_retry('结算后无法核对仓库容量，停止前再看一帧', wait=0.5)
        full_capacity = pair if '全部' in header else None
        log.info('贝果结算核验：安全箱已空，仓库 %s/%s，允许结束结算', pair[0], pair[1])
        return self.round_success(self.deposit_status, data={
            'sale_completed': self.sale_completed,
            'sale_coins': self.sale_coins,
            'warehouse_capacity': full_capacity,
        })
