from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from one_dragon.base.geometry.point import Point
from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils.log_utils import log

from ..defs import (
    DEFAULT_CLEAN_FILTER_GROUPS,
    DEFAULT_SELL_ITEMS,
    DEFAULT_SELL_MODE,
    SELL_MODE_WAREHOUSE,
    SELL_MODES,
)
from ..vision import screen
from ..vision.red_names import card_top
from ..vision.sale_preview import (
    PlannedSaleSlot,
    count_kept_s_disks,
    is_sellable,
    reward_occupied_indices,
    scan_sale_slots,
)
from ..vision.slots import safe_occupied_indices
from .clean import BagelCleanWarehouse
from .deposit import BagelDeposit
from .operation import is_context_paused, is_context_stopped
from .read_red_names import WarehouseNotRestored, inspect_warehouse
from ..vision.red_names import EXCLUDED
from .sell_safe import BagelSellSafeItems, SaleReadFrame
from .store_carried import BagelStoreCarried
from .wait_warehouse import BagelWarehouseOperation

if TYPE_CHECKING:
    from cv2.typing import MatLike
    from one_dragon.base.operation.operation_base import OperationResult
    from one_dragon.base.operation.operation_round_result import OperationRoundResult
    from zzz_od.context.zzz_context import ZContext


@dataclass
class _ReadonlyRecheck:
    started_at: float
    reason: str
    fail_reason: str
    count: int = 1


_RED_CARD_CLOSE_POINT = Point(800, 898)
_RED_CARD_MAX_CLOSES = 2


class BagelSettleWarehouse(BagelWarehouseOperation):
    """结算仓库：支持「仅卖本局（默认）」与「批量出售（旧版）」两种出售模式。

    - ``safe``（默认）：入仓前逐格出售本局安全箱与撤离奖励中的命中物品，仓库旧库存与启动携带物绝不出售。
    - ``warehouse``（旧版）：先入仓，再按出售间隔或满仓残留执行仓库批量清理（含旧库存），有残留时重试入仓一次。
    """

    STATUS_DONE: str = BagelDeposit.STATUS_DONE

    def __init__(
        self,
        ctx: ZContext,
        auto_clean: bool,
        *,
        sell_mode: str = DEFAULT_SELL_MODE,
        starting: bool = False,
        starting_settlement: bool = False,
        sell_items: Mapping[str, Collection[str]] | None = None,
        sell_due: bool = True,
        filter_groups: tuple[tuple[str, ...], ...] | None = None,
        count_carried_disks: bool = False,
        red_name_attempt: int | None = None,
        watched_red_names: Collection[str] = (),
        sell_unwatched_red: bool = False,
    ) -> None:
        """
        Args:
            ctx: 运行上下文。
            auto_clean: 是否开启自动出售；``safe`` 模式下启动转存（``starting=True``）始终只入仓不出售。
            sell_mode: ``safe`` 仅卖本局新物品（默认），``warehouse`` 旧版批量出售。
            starting: True 表示首次启动转存遗留携带物（走 ``BagelStoreCarried``）。
            starting_settlement: 启动入口已确认是结算仓库，后续不能因漏识别跳过奖励核验。
            sell_items: ``safe`` 模式下允许出售的 ``{物品类型: 品质集合}``；None 使用 ``DEFAULT_SELL_ITEMS``。
            sell_due: ``warehouse`` 模式下是否已到出售间隔或正常结束补卖；满仓残留允许提前出售。
            filter_groups: ``warehouse`` 模式下每步快速选择筛选区域；None 使用 ``DEFAULT_CLEAN_FILTER_GROUPS``。
            count_carried_disks: 是否在入仓前只读统计本局实际入仓的 S 级数据存盘数（与自动出售解耦）。
            red_name_attempt: 要读取红色贵重物品名称的入场序号，默认不读取。
            watched_red_names: 关注名单。``sell_unwatched_red`` 开启时，名单外的红色贵重物品出售。
            sell_unwatched_red: 关注名单开关「没选中的红色卖掉」。需同时满足读名开启（即 ``red_name_attempt``
                非 None），否则不生效；名字未读出的红色一律保留。
        """
        super().__init__(ctx, op_name='贝果-结算仓库', timeout_seconds=180)
        if sell_mode not in SELL_MODES:
            raise ValueError(f'sell_mode 只能是 {" 或 ".join(SELL_MODES)}')
        self.sell_mode: str = sell_mode
        self.starting: bool = starting
        self.starting_settlement = starting_settlement
        self.auto_clean: bool = auto_clean if sell_mode == SELL_MODE_WAREHOUSE else (auto_clean and not starting)
        self.sell_items: dict[str, tuple[str, ...]] = (
            {name: tuple(qualities) for name, qualities in sell_items.items() if qualities}
            if sell_items is not None
            else dict(DEFAULT_SELL_ITEMS)
        )
        self.filter_groups: tuple[tuple[str, ...], ...] = (
            filter_groups if filter_groups is not None else DEFAULT_CLEAN_FILTER_GROUPS
        )
        self.sell_due: bool = sell_due
        self.count_carried_disks: bool = count_carried_disks and not starting
        self.carried_s_disks: int = 0
        """本局实际入仓的 S 级数据存盘数量；未开启计数或识别失败时为 0。"""
        self._disks_counted: bool = False
        self.deposit_status: str = BagelDeposit.STATUS_EMPTY
        self.sale_completed: bool = False
        self.sale_confirmed: bool = False  # 至少有一笔已核验成交，后续入仓失败也要统计。
        self.retry_deposit: bool = False
        self.sale_coins: int | None = None
        """本局出售获得的齿轮硬币；未出售或读不到即为 None，只用于统计日志。"""
        self.pre_deposit_screenshot: MatLike | None = None
        """结算仓库刚就绪、出售和入仓前的整屏截图，只用于每局通知；启动转存不记。"""
        self.red_name_attempt = None if starting else red_name_attempt
        self.red_names: tuple[str, ...] | None = None
        self.red_names_attempted: bool = False
        self.red_slot_names: dict[int, str] = {}
        """读名得到的「格下标 -> 物品名」；仅 ``red_name_attempt`` 非 None 且读名成功时非空。"""
        self.sell_unwatched_red: bool = (
            sell_unwatched_red and self.red_name_attempt is not None and bool(watched_red_names is not None)
        )
        self.watched_red_names: tuple[str, ...] = (
            tuple(watched_red_names) if watched_red_names is not None else ()
        )
        self._red_card_close_attempts: int = 0
        self._paused_usage_time: float | None = None
        self._first_pause_start_time: float | None = None
        self._max_seen_frame: float | None = None
        self._pause_gen = 0
        self._readonly_rechecks: dict[str, _ReadonlyRecheck] = {}

    @property
    def operation_usage_time(self) -> float:
        """暂停期间冻结计时，避免只读复核上限在暂停时被消耗。"""
        if self._paused_usage_time is not None:
            return self._paused_usage_time
        return super().operation_usage_time

    def handle_init(self) -> None:
        """同一操作再次运行也不能沿用上次出售结果。"""
        super().handle_init()
        self.deposit_status = BagelDeposit.STATUS_EMPTY
        self.sale_completed = False
        self.sale_confirmed = False
        self.retry_deposit = False
        self.sale_coins = None
        self.pre_deposit_screenshot = None
        self.red_names = None
        self.red_names_attempted = False
        self.red_slot_names = {}
        self._red_card_close_attempts = 0
        self.carried_s_disks = 0
        self._disks_counted = False
        self._paused_usage_time = None
        self._first_pause_start_time = None
        self._max_seen_frame = None
        self._pause_gen = 0
        self._readonly_rechecks.clear()

    def _advance_seen_frame(self, stamp: float) -> None:
        """单调推进历史最大截图水位，绝不因倒退帧拉低水位。"""
        if self._max_seen_frame is None or stamp > self._max_seen_frame:
            self._max_seen_frame = stamp

    def _observe_frame(self) -> SaleReadFrame:
        frame = SaleReadFrame(self._pause_gen, self.last_screenshot, self.last_screenshot_time, self._max_seen_frame)
        self._advance_seen_frame(frame.stamp)
        return frame

    def handle_pause(self) -> None:
        """暂停冻结计时并要求恢复后重新取新图核对。"""
        if self._paused_usage_time is None:
            self._paused_usage_time = self.operation_usage_time
            self._first_pause_start_time = self.pause_start_time
        elif self._first_pause_start_time is not None:
            self.pause_start_time = self._first_pause_start_time
        super().handle_pause()
        self._pause_gen += 1
        self._advance_seen_frame(self.last_screenshot_time)

    def handle_resume(self) -> None:
        """恢复后解除计时冻结。"""
        self._paused_usage_time = None
        self._first_pause_start_time = None
        super().handle_resume()

    def _readonly_recheck_gate(self, frame: SaleReadFrame) -> OperationRoundResult | None:
        """读数前后均核对当前帧，末验容量与奖励共享同一帧且各自受原期限约束。"""
        if is_context_stopped(self.ctx):
            return self.round_fail('人工结束')
        if is_context_paused(self.ctx) or frame.changed(self, self._pause_gen):
            return self.round_wait('等待恢复后重新核对仓库', wait=0.25)
        for state in self._readonly_rechecks.values():
            if self.operation_usage_time - state.started_at >= 4.0:
                return self.round_fail(state.fail_reason)
        if frame.previous is not None and frame.stamp <= frame.previous and (self._readonly_rechecks or self._pause_gen):
            pending = next(iter(self._readonly_rechecks.values()), None)
            return self.round_wait(pending.reason if pending else '等待恢复后重新核对仓库', wait=0.25)
        return None

    def _readonly_recheck(
        self,
        key: str,
        *,
        reason: str,
        fail_reason: str,
        max_new_frames: int = 3,
    ) -> OperationRoundResult:
        """仅用于确认前的纯只读读数复核：严格递增截图时间戳、零输入、受时间与新帧上限约束。"""
        state = self._readonly_rechecks.get(key)
        if state is None:
            self._readonly_rechecks[key] = _ReadonlyRecheck(self.operation_usage_time, reason, fail_reason)
            return self.round_wait(reason, wait=0.5)
        state.count += 1
        if state.count > max_new_frames:
            return self.round_fail(fail_reason)
        return self.round_wait(reason, wait=0.5)

    def _record_carried_disks(self, frame: MatLike | None) -> None:
        """只读扫描安全箱与撤离奖励中的 S 级数据存盘数；识别异常或状态不明时记日志并按 0 降级。"""
        if not self.count_carried_disks or self._disks_counted:
            return
        self._disks_counted = True
        if frame is None:
            log.warning('贝果自动合成高速存盘：缺少入仓前仓库截图，本局存盘计数按 0 处理')
            return
        try:
            scanned = scan_sale_slots(self.ctx, frame)
        except Exception:
            log.warning('贝果自动合成高速存盘：只读识别本局存盘异常，本局存盘计数按 0 处理', exc_info=True)
            return
        if scanned is None:
            log.warning('贝果自动合成高速存盘：无法确认安全箱或撤离奖励状态，本局存盘计数按 0 处理')
            return
        _occupied, marks = scanned
        self.carried_s_disks = count_kept_s_disks(marks)
        if self.carried_s_disks > 0:
            log.info('贝果自动合成高速存盘：入仓前只读识别到 %s 张 S 级数据存盘', self.carried_s_disks)

    def _slot_sellable(self, mark: PlannedSaleSlot) -> bool:
        """综合出售范围与关注名单判断一格是否出售；mark 下标须与读名格编号同源。"""
        if is_sellable(mark, self.sell_items):
            return True
        if not self.sell_unwatched_red:
            return False
        # 撤离奖励排红色默认排除（is_sellable 原逻辑），开启开关后名单外红色也卖。
        name = self.red_slot_names.get(mark.index)
        if name is None:
            # 名字没读出来的红色一律保留，避免误卖未确认的物品。
            return False
        return name not in self.watched_red_names

    def _deposit(self, retry: bool = False) -> OperationResult:
        """启动转存核对全部携带物，正式结算核对安全箱剩余物品。"""
        if self.starting:
            result = BagelStoreCarried(self.ctx, return_on_remaining=True, click_when_empty=retry).execute()
            if result.success and result.status != BagelDeposit.STATUS_FULL:
                result.status = BagelDeposit.STATUS_DONE if result.data.get('moved', 0) else BagelDeposit.STATUS_EMPTY
            return result
        op = BagelDeposit(self.ctx, return_on_remaining=True, click_when_empty=retry)
        result = op.execute()
        self.saw_auction_notice |= op.saw_auction_notice
        if self.pre_deposit_screenshot is None:
            self.pre_deposit_screenshot = op.ready_screenshot
        return result

    def _warehouse_ready(self) -> bool:
        """启动可在备战仓库；正式结算必须在退出后的仓库。"""
        names = ('放入仓库', '批量出售' if self.starting else '返回研究站')
        return all(self.round_by_find_area(self.last_screenshot, '贝果-仓库', name).is_success for name in names)

    @operation_node(name='出售本局物品', is_start_node=True, timeout_seconds=110)
    def sell_new_items(self) -> OperationRoundResult:
        """按需在两种模式的首次出售或入仓前读名。启动转存直接跳过。"""
        batch = self.sell_mode == SELL_MODE_WAREHOUSE
        if self.starting or (batch and self.red_name_attempt is None):
            return self.round_success('跳过出售')
        frame = self._observe_frame()
        gated = self._readonly_recheck_gate(frame)
        if gated is not None:
            return gated
        notice = self._close_settle_notice()
        if notice is not None:
            return notice
        if not self._warehouse_ready():
            return self.round_wait('等待结算仓库画面', wait=0.5)
        if self.pre_deposit_screenshot is None:
            self.pre_deposit_screenshot = self.last_screenshot
            if self.red_name_attempt is not None:
                def _mark_red_names_started() -> None:
                    self.red_names_attempted = True

                def _record_slot_name(slot_index: int, name: str) -> None:
                    # 仅记录红色贵重物品目标格的名字，与出售格编号同源，供按名单决定卖留。
                    if name and name != EXCLUDED:
                        self.red_slot_names[slot_index] = name

                try:
                    self.red_names = inspect_warehouse(
                        self.ctx,
                        self.red_name_attempt,
                        on_scan_started=_mark_red_names_started,
                        on_named=_record_slot_name,
                    )
                    if self.red_names is not None:
                        self.red_names_attempted = True
                except WarehouseNotRestored as exc:
                    self.red_names_attempted = True
                    self.red_names = exc.rows
                    return self.round_fail(str(exc))
                except Exception as exc:
                    log.warning('贝果未能读取红色贵重物品名称，继续结算：%s', exc)
                # 读取会开关详情卡，旧画面不能用于出售或入仓。
                return self.round_wait('重新核对结算仓库', wait=0.2)
        if self.red_name_attempt is not None:
            try:
                detail_open = card_top(self.last_screenshot) is not None
            except Exception as exc:
                log.warning('贝果结算：检查红色物品详情卡状态异常，继续核验：%s', exc)
                detail_open = False
            if detail_open:
                if self._red_card_close_attempts < _RED_CARD_MAX_CLOSES:
                    self._red_card_close_attempts += 1
                    log.info(
                        '贝果结算：检测到物品详情未关闭，尝试点击空白处关闭（%s/%s）',
                        self._red_card_close_attempts, _RED_CARD_MAX_CLOSES,
                    )
                    self.ctx.controller.click(_RED_CARD_CLOSE_POINT, press_time=0.08)
                    return self.round_wait('等待物品详情关闭', wait=0.5)
                return self.round_fail('读名后物品详情仍未关闭，停止并保留现场')
            self._red_card_close_attempts = 0
            if self.red_names:
                # 入仓会直接读取这个区域，详情卡关闭动画结束前不能把旧帧当作基线。
                header = screen.read_area(self.ctx, self.last_screenshot, '贝果-仓库', '仓库数量')
                if screen.parse_capacity_pair(header) is None:
                    return self.round_retry('读名后等待仓库数量恢复', wait=0.5)
        if batch:
            return self.round_success('跳过出售')
        if not self.auto_clean:
            self._record_carried_disks(self.last_screenshot)
            return self.round_success('跳过出售')
        if not self.sell_items:
            log.info('贝果结算：当前模式没有可出售的物品范围，跳过出售，全部入仓')
            self._record_carried_disks(self.last_screenshot)
            return self.round_success('跳过出售')
        carried_s_disks = None
        if self.count_carried_disks:
            scanned = scan_sale_slots(self.ctx, frame.image)
            plan = None
            if scanned is not None:
                occupied, marks = scanned
                planned = tuple(
                    PlannedSaleSlot(mark.index, mark.center, mark.quality, mark.item_type)
                    for mark in marks
                    if self._slot_sellable(mark)
                )
                carried_s_disks = count_kept_s_disks(marks, {slot.index for slot in planned})
                plan = occupied, planned
        else:
            scanned = scan_sale_slots(self.ctx, frame.image)
            plan = None
            if scanned is not None:
                occupied, marks = scanned
                plan = occupied, tuple(
                    PlannedSaleSlot(mark.index, mark.center, mark.quality, mark.item_type)
                    for mark in marks
                    if self._slot_sellable(mark)
                )
        gated = self._readonly_recheck_gate(frame)
        if gated is not None:
            return gated
        if plan is None:
            return self._readonly_recheck(
                'plan',
                reason='出售前无法核对本局物品，等待仓库刷新',
                fail_reason='出售前无法核对本局物品，停止并保留现场',
            )
        occupied, planned = plan
        if planned:
            summary = '、'.join(f'{slot.label} {slot.quality}{slot.item_type}' for slot in planned)
            log.info('贝果结算：本局待售 %s/%s 格（%s），仓库旧库存不参与出售',
                     len(planned), len(occupied), summary)
            gated = self._readonly_recheck_gate(frame)
            if gated is not None:
                return gated
        if carried_s_disks is not None:
            self.carried_s_disks = carried_s_disks
            self._disks_counted = True
        self._readonly_rechecks.pop('plan', None)
        if not planned:
            log.info('贝果结算：本局没有符合出售范围的物品，跳过出售')
            return self.round_success('跳过出售')
        if self.sell_unwatched_red and self.red_slot_names:
            kept = sorted(
                name for idx, name in self.red_slot_names.items()
                if name in self.watched_red_names
            )
            sold = sorted(
                name for idx, name in self.red_slot_names.items()
                if name not in self.watched_red_names
            )
            if kept:
                log.info('贝果结算：关注名单保留 %s', '、'.join(kept))
            if sold:
                log.info('贝果结算：名单外红色出售 %s', '、'.join(sold))
        result = BagelSellSafeItems(self.ctx, planned, occupied).execute()
        if not result.success:
            return self.round_by_op_result(result)
        if result.status != BagelSellSafeItems.STATUS_DONE:
            return self.round_fail(f'本局出售未完成确认（{result.status}），停止并保留现场')
        self.sale_completed = True
        self.sale_confirmed = True
        self.sale_coins = result.data.get('sale_coins') if isinstance(result.data, dict) else None
        return self.round_success('已出售本局物品')

    @node_from(from_name='出售本局物品')
    @operation_node(name='剩余物品入仓', screenshot_before_round=False)
    def deposit_remaining(self) -> OperationRoundResult:
        """将未出售的本局物品（或启动携带物）入仓。

        ``safe`` 模式下仓满直接停止，绝不卖旧库存；``warehouse`` 模式开启自动出售时标记清理后重试入仓。
        """
        result = self._deposit()
        if not result.success:
            return self.round_by_op_result(result)
        if self.count_carried_disks and not self._disks_counted:
            self._record_carried_disks(self.pre_deposit_screenshot)
        if result.status == BagelDeposit.STATUS_FULL:
            if self.sell_mode == SELL_MODE_WAREHOUSE:
                if not self.auto_clean:
                    return self.round_fail('安全箱里仍有物品且自动出售关闭，停止并保留现场')
                if self.count_carried_disks and self.carried_s_disks > 0:
                    log.info('贝果自动合成高速存盘：仓库已满触发批量清理，存盘计数按入仓前画面记录')
                self.retry_deposit = True
                self.deposit_status = result.status
                return self.round_success('已入仓')
            if self.starting:
                return self.round_fail('仓库已满，启动携带物无法全部入仓，停止并保留现场')
            return self.round_fail('仓库已满，本局保留物品无法入仓，停止并保留现场')
        self.deposit_status = BagelDeposit.STATUS_DONE if self.sale_completed else result.status
        return self.round_success('已入仓')

    @node_from(from_name='剩余物品入仓', status='已入仓')
    @operation_node(name='入仓后清理', timeout_seconds=100, screenshot_before_round=False)
    def clean_after_deposit(self) -> OperationRoundResult:
        """批量出售模式下，安全箱原本为空或未到出售时机时跳过，其余按步骤出售。"""
        if self.sell_mode != SELL_MODE_WAREHOUSE:
            return self.round_success(self.deposit_status)
        if self.deposit_status == BagelDeposit.STATUS_EMPTY:
            log.info('贝果结算：安全箱原本 0 件，跳过出售，继续核对安全箱和仓库容量')
            return self.round_success(self.deposit_status)
        if not self.auto_clean:
            return self.round_success(self.deposit_status)
        self.screenshot()
        frame = self._observe_frame()
        if not self._warehouse_ready():
            return self._readonly_recheck_gate(frame) or self.round_retry('等待入仓后的仓库画面', wait=0.5)
        occupied = safe_occupied_indices(self.last_screenshot)
        if occupied is None:
            return self.round_fail('出售前安全箱或仓库容量不明，停止并保留现场')
        gated = self._readonly_recheck_gate(frame)
        if gated is not None:
            return gated
        pair = screen.parse_capacity_pair(screen.read_area(
            self.ctx, self.last_screenshot, '贝果-仓库', '仓库数量',
        ))
        gated = self._readonly_recheck_gate(frame)
        if gated is not None:
            return gated
        if pair is None:
            return self._readonly_recheck(
                'clean_capacity',
                reason='出售前无法读取仓库容量，等待仓库刷新',
                fail_reason='出售前安全箱或仓库容量不明，停止并保留现场',
                max_new_frames=2,
            )
        retry_deposit = self.retry_deposit or bool(occupied)
        if not self.sell_due and not retry_deposit and pair[0] < pair[1]:
            self._readonly_rechecks.pop('clean_capacity', None)
            log.info('贝果结算：未到出售间隔，本局只入仓；安全箱已空，仓库=%s/%s', pair[0], pair[1])
            return self.round_success(self.deposit_status)
        if not self.filter_groups:
            self._readonly_rechecks.pop('clean_capacity', None)
            self.retry_deposit = retry_deposit
            log.info('贝果结算：当前模式没有可执行的出售步骤，跳过出售')
            return self.round_success(self.deposit_status)
        if any(not areas for areas in self.filter_groups):
            return self.round_fail('自定义出售每一步都要同时选择类型和品质')
        reason = '有残留' if retry_deposit else '仓库已满' if pair[0] >= pair[1] else '到期或正常结束'
        log.info('贝果结算：出售原因=%s，步骤=%s；安全箱占用=%s，仓库=%s/%s，需重试入仓=%s',
                 reason, len(self.filter_groups), occupied, pair[0], pair[1], retry_deposit)
        for index, areas in enumerate(self.filter_groups, start=1):
            log.info('贝果出售步骤：%s/%s，筛选=%s', index, len(self.filter_groups),
                     '、'.join(name.removeprefix('筛选-') for name in areas))
            if index == 1:
                gated = self._readonly_recheck_gate(frame)
                if gated is not None:
                    return gated
                self._readonly_rechecks.pop('clean_capacity', None)
                self.retry_deposit = retry_deposit
                self.sale_coins = 0
            result = BagelCleanWarehouse(
                self.ctx, areas, allow_safe_items=self.retry_deposit,
            ).execute()
            if not result.success:
                return self.round_by_op_result(result)
            if result.status not in (BagelCleanWarehouse.STATUS_DONE, BagelCleanWarehouse.STATUS_SKIPPED):
                return self.round_fail(f'第 {index} 步出售未完成确认（{result.status}），停止并保留现场')
            log.info('贝果出售第 %s 步完成：%s', index, result.status)
            if result.status == BagelCleanWarehouse.STATUS_DONE:
                self.sale_confirmed = True
                coins = result.data.get('sale_coins') if isinstance(result.data, dict) else None
                self.sale_coins = None if coins is None or self.sale_coins is None else self.sale_coins + coins
        self.sale_completed = True
        return self.round_success(self.deposit_status)

    @node_from(from_name='入仓后清理')
    @operation_node(name='出售后重试入仓', screenshot_before_round=False)
    def deposit_after_sale(self) -> OperationRoundResult:
        """批量出售模式有残留时给一次再入仓机会，不能再次出售；其他情况直接通过。"""
        if not self.retry_deposit:
            return self.round_success(self.deposit_status)
        log.info('贝果结算：首次入仓有残留，重试一次入仓')
        result = self._deposit(retry=True)
        if not result.success:
            return self.round_by_op_result(result)
        if result.status == BagelDeposit.STATUS_FULL:
            return self.round_fail('重试入仓仍有残留，视为爆仓，停止并保留现场')
        self.deposit_status = BagelDeposit.STATUS_DONE
        return self.round_success(self.deposit_status)

    @node_from(from_name='出售后重试入仓')
    @operation_node(name='核对结算后仓库', timeout_seconds=10)
    def verify_warehouse_capacity(self) -> OperationRoundResult:
        """核对安全箱与仓库容量，仅卖本局还要为返回时自动转移的撤离奖励留出空位。"""
        frame = self._observe_frame()
        if not self._warehouse_ready():
            return self._readonly_recheck_gate(frame) or self.round_retry('等待结算后仓库画面', wait=0.5)
        occupied = safe_occupied_indices(self.last_screenshot)
        if occupied is None:
            return self.round_fail('结算后安全箱格子状态不明，停止并保留现场')
        if occupied:
            return self.round_fail('结算后安全箱里仍有物品，停止并保留现场')
        gated = self._readonly_recheck_gate(frame)
        if gated is not None:
            return gated
        header = screen.read_area(self.ctx, self.last_screenshot, '贝果-仓库', '仓库数量')
        pair = screen.parse_capacity_pair(header)
        gated = self._readonly_recheck_gate(frame)
        if gated is not None:
            return gated
        if pair is None:
            return self._readonly_recheck(
                'verify_capacity',
                reason='结算后无法核对仓库容量，等待仓库刷新',
                fail_reason='结算后无法核对仓库容量，停止并保留现场',
            )
        full_capacity = screen.parse_warehouse_capacity(header)
        reward_reserve = 0
        check_rewards = self.sell_mode != SELL_MODE_WAREHOUSE and (
            not self.starting or self.starting_settlement or self._has('返回研究站', '贝果-仓库')
        )
        rewards = reward_occupied_indices(self.ctx, frame.image) if check_rewards else ()
        gated = self._readonly_recheck_gate(frame)
        if gated is not None:
            return gated
        self._readonly_rechecks.pop('verify_capacity', None)
        if check_rewards:
            if rewards is None or (rewards and full_capacity is None):
                return self._readonly_recheck(
                    'verify_rewards',
                    reason='无法核对撤离奖励与仓库空位，等待仓库刷新',
                    fail_reason='无法核对撤离奖励与仓库空位，停止并保留现场',
                )
            self._readonly_rechecks.pop('verify_rewards', None)
            if rewards:
                # 安全箱已空时不会再点入仓。返回时才自动转移，买卡也不能预支这几格。
                if len(rewards) > pair[1] - pair[0]:
                    return self.round_fail('仓库空位不足，撤离奖励无法全部转存，停止并保留现场')
                reward_reserve = len(rewards)
                full_capacity = (pair[0] + reward_reserve, pair[1])
                log.info('贝果结算：已为撤离奖励预留 %s 格仓库空位', len(rewards))
        log.info('贝果结算核验：安全箱已空，仓库 %s/%s，允许结束结算', pair[0], pair[1])
        data: dict[str, object] = {
            'sale_completed': self.sale_completed,
            'sale_coins': self.sale_coins,
            'warehouse_capacity': full_capacity,
            'reward_reserve': reward_reserve,
        }
        if self.count_carried_disks:
            data['carried_s_disks'] = self.carried_s_disks
        return self.round_success(self.deposit_status, data=data)
