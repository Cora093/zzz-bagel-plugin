from __future__ import annotations

import gc
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils.i18_utils import gt
from one_dragon.utils.log_utils import log
from zzz_od.application.zzz_application import ZApplication

from . import const, notify, screenshot, stats, time_limit, usage
from .defs import (
    CRAFT_DISK_TRIGGER_COUNT,
    KEYCARD_TOPUP,
    MAP_RALLY,
    MAPS,
    SELL_MODE_WAREHOUSE,
)
from .operation.back_to_home import BagelBackToHome
from .operation.buy_keycard import BagelBuyKeycard, plan_keycard_orders
from .operation.check_keycard import BagelCheckKeycard, KeycardStock
from .operation.craft_disk import BagelCraftDisk, craft_completed
from .operation.deposit import BagelDeposit
from .operation.enter import BagelEnter
from .operation.exit import BagelExit
from .operation.go_back import BagelReturn
from .operation.operation import (
    BagelOperation,
    BagelOutOfRaidRetryableFailure,
    BagelRecoverableFailure,
    bagel_run_events,
    execute_bagel_round,
    foreground_input_mode,
    is_bagel_result,
    is_context_paused,
    is_context_stopped,
    is_stop,
    release_flow_inputs,
)
from .operation.organize_backpack import (
    BagelOrganizeBackpack,
    organize_completed,
    organize_incomplete_reason,
)
from .operation.settle import BagelSettleWarehouse
from .radar.radar_manager import (
    RadarStopError,
    automatic_session,
    stop_radar_if_running,
)
from .red_name_diag import prune_red_name_failures
from .route import route_stats
from .route.input_worker import TurnRatioMemory
from .route.route_model import now_iso
from .route.route_stats import (
    FAIL_REASON_MAX,
    BagelRouteRecord,
    BagelRouteRecorder,
)
from .route.route_store import (
    BagelRouteCatalog,
    BagelRouteConfigError,
    BagelRouteStore,
)
from .route.route_walker import BagelRouteWalker
from .screens import ensure_screens
from .stats import BagelContainerStat, BagelRunStats, BagelSafeLedger
from .vision import screen
from .vision.map_locator import MapLocator, load_map_locators
from .vision.slots import safe_occupied_indices

if TYPE_CHECKING:
    from cv2.typing import MatLike
    from one_dragon.base.operation.operation_base import OperationResult
    from one_dragon.base.operation.operation_round_result import OperationRoundResult
    from zzz_od.context.zzz_context import ZContext

    from .config import BagelConfig
    from .route.route_model import BagelRoute, BagelSpawnPoint
    from .run_record import BagelRunRecord
    from .stats import BagelRound


def collect_round_garbage() -> None:
    """局间做一次完整垃圾回收，释放上一局留在循环引用里的截图和操作。

    框架的操作对象普遍自引用（如「检测游戏窗口」节点的闭包），引用计数归不了零，
    只能等完整垃圾回收。完整回收按对象数量触发，不看内存，长时间运行时
    每个操作留下的 1080p 截图会持续累积。这里放在局与局之间，不在路线执行循环内。
    """
    started = time.perf_counter()
    collected = gc.collect()
    log.info('贝果局间垃圾回收：回收 %s 个对象，用时 %.0f ms', collected, (time.perf_counter() - started) * 1000)


def _yes_no(value: bool) -> str:
    """日志里的是否。"""
    return '是' if value else '否'


_OUT_OF_RAID_RESET_COOLDOWN_SECONDS: float = 1.5
"""白名单回到贝果主页面后的短冷却时长，分片等待以即时响应暂停与停止。"""
_RESET_STATUS_AT_HOME: str = BagelBackToHome.STATUS_AT_HOME
_RESET_STATUS_AT_WORLD: str = BagelBackToHome.STATUS_AT_WORLD


@dataclass(frozen=True)
class _OutOfRaidResetPlan:
    """单次局外白名单复位计划；执行完成或失败后立即清空。"""

    stage: str
    reason: str
    target: str
    allow_normal_world: bool
    allow_shop_dialog: bool
    previous_round_reason: str | None = None


class BagelApp(ZApplication):
    """支持出生点收集并按成功局数循环。"""

    STATUS_ANCHOR_SKIP: str = '出生点没有可执行路线，退出重开'
    STATUS_A: str = '已进入局内，开始识别出生点'
    STATUS_KEYCARD_MISSING: str = '刷卡处显示没有该房间的门禁卡'
    STATUS_CARDS_OUT: str = '仓库没有可用的已选房间门禁卡'
    """已选房间都没有可用的卡：仓库没有、只剩保留张数，或本次运行刷卡处已显示没卡。"""
    STATUS_BUY_CARDS: str = '需要自动购买房卡'
    STATUS_CONTINUE: str = '继续入场'
    STATUS_TIME_LIMIT: str = '已到结束时间'
    """到点的停止状态。必须用具体状态边接住：``返回入口`` 的出边是兜底边，会被路由去下一局。"""
    STATUS_OUT_OF_RAID_RESET: str = '局外失败，准备复位重开'
    STATUS_OUT_OF_RAID_RETRY_ENTER: str = '局外复位完成，重新入场'
    STATUS_OUT_OF_RAID_RETRY_BUY: str = '局外复位完成，重新买卡'

    def __init__(
        self, ctx: ZContext, config: BagelConfig, record: BagelRunRecord,
    ) -> None:
        """注入工厂对应账号、分组的配置。"""
        super().__init__(
            ctx,
            app_id=const.APP_ID,
            op_name=const.APP_NAME,
            need_check_game_win=True,
            run_record=record,
        )
        self.config: BagelConfig = config
        self.attempts: int = 0
        self._last_watch_attempt: int = -1
        self.success_rounds: int = 0
        self.defeat_rounds: int = 0
        self.rounds_since_sell: int = 0
        """批量出售模式：距上次批量出售后累计有物品入仓的局数。"""
        self.disks_since_craft: int = 0
        """本次运行会话内存计数：累计实际入仓的 S 级数据存盘张数（不跨会话持久化）。"""
        self._craft_pending: bool = False
        self.consecutive_failures: int = 0
        """连续失败局数，不分路线和出生点；任一局成功后清零。"""
        self.failure_retry_pending: bool = False
        self.failure_reason: str | None = None
        self.failure_history: list[dict[str, object]] = []
        self._out_of_raid_reset: _OutOfRaidResetPlan | None = None
        self._spawn_hud_misses: int = 0
        self.initial_clear_pending: bool = True
        self.last_return_status: str | None = None
        self._stats: BagelRunStats = BagelRunStats()
        """每局收益、红色物品与用时统计；写日志，任务结束推送摘要。"""
        self._auction_card_capped = False
        self._carried_auction_gold_card: bool | None = None
        self._auction_interrupted = False
        self._auction_exit_week: str | None = None
        self._saw_auction_notice = False
        self._round_ledger: BagelSafeLedger | None = None
        """本局路线执行器的安全箱账本；本局没跑路线时为 None。"""
        self._turn_memory: TurnRatioMemory = TurnRatioMemory()
        """跨局转向校准记忆：上一局学到的校准值作下一局起步值，只放内存，不写 turn_dx。"""
        self._round_survey: int = 0
        """本局调查收益的最后一次读数；零携带入场后为 0，路线执行器读到后更新。"""
        self._map_layers: list[MapLocator] | None = None
        """本次运行共用的只读地图层；首次执行路线时加载，运行结束时释放。"""
        self._entry_map: str | None = None
        """本次入场核对的地图，与复用的分层对应。"""
        self._route_recorder: BagelRouteRecorder = BagelRouteRecorder(self.ctx)
        """每局写一行，供跨任务分析近七天路线收益。"""
        self._round_map_id: str | None = None
        self._round_spawn: BagelSpawnPoint | None = None
        self._round_route: BagelRoute | None = None
        """本局的地图、出生点和执行的路线；没定位或没跑路线时为 None。"""
        self._room_names: dict[str, str] = {}
        """开房卡／拉力模式：已选房间标识 -> 显示名称，按房间清单顺序；启动检查时读出。"""
        self._room_maps: dict[str, str] = {}
        """开房卡／拉力模式：已选房间标识 -> 所属真实地图名，用于卡包切页签。"""
        self._has_rally_run_routes: bool = False
        """拉力模式是否至少有一张地图开启了跑刀路线；门禁卡用完时据此决定继续跑刀还是结束。"""
        self._rally_cards_out_logged: bool = False
        self._spawn_rooms: dict[str, list[str]] = {}
        """开房卡模式：开了入口段的出生点 -> 能去的已选房间（房间清单顺序）；启动检查时读出。"""
        self._spawn_names: dict[str, str] = {}
        """开房卡模式：出生点标识 -> 显示名称，用于日志。"""
        self._card_stocks: dict[str, int | None] = {}
        """已选房间的门禁卡持有张数。所有地图核对完成后，张数未知的房间按可用处理。"""
        self._stock_known: bool = False
        """本次核对是否覆盖所有已选房间。缺少任一地图的读数时，下次入场前在备战重新核对。"""
        self._swipe_disabled: set[str] = set()
        """开房卡模式：本次运行刷卡处显示没卡的房间；买到卡之前不再去，读到有卡也不恢复。"""
        self._buy_pending: dict[str, tuple[int, int]] = {}
        """已提交、待核实到账的房间 -> (购前张数, 计划增量)。"""
        self._cards_bought: int = 0
        """开房卡模式：本次任务自动买到的总张数，不超过「本次最多买」。"""
        self._buy_limit_logged: bool = False
        self._round_room: str | None = None
        """开房卡模式：本局选中的房间；还没选或没有可去的房间时为 None。"""
        self._round_card_swiped: bool = False
        """开房卡模式：本局是否已刷开房卡门。"""
        self._round_card_observed: int | None = None
        """开房卡模式：本局刷卡处拦截时读到的持卡数；未拦截时为 None。"""
        self._round_pickup_presses: int = 0
        """本局为拾取点按 F 的次数（含地面拾取与容器全部拾取）。"""
        self._round_needs_organize: bool = False
        """本局是否存在尚未整理进安全箱的新拾取；为 False 时退出前不打开背包。"""
        self._round_route_seconds: float | None = None
        """本局路线执行器的用时，已扣除暂停；没进到执行器时为 None。以下几项只用于路线数据记录。"""
        self._round_stop: tuple[int, str | None] | None = None
        """执行器停下时的（点序号, 点类型）；没执行路线时为 None，路线走完时类型为 None。"""
        self._round_containers: list[BagelContainerStat] = []
        self._round_safe_capacity: int | None = None
        self._round_failure: tuple[str, str] | None = None
        self._round_failure_image: str | None = None
        """失败局的（失败状态, 原因原文）。"""
        self._round_settle_screenshot: MatLike | None = None
        """本局结算时入仓前的整屏截图，每局通知附带；没结算到入仓时为 None。"""
        self._warehouse_capacity: tuple[int, int] | None = None
        """开房卡模式：最近一次核对库存读到的仓库 (占用, 容量)，读不到为 None；自动买卡按它定张数。"""
        self._run_started_at: float = time.time()
        """本次应用的启动时刻（epoch 秒），运行时长从这里算起，不含暂停扣减。"""
        self._time_limit_plan: time_limit.TimeLimitPlan | None = None
        """本次的结束计划，启动校验通过时算一次；未启用时间结束条件为 None。"""
        self._time_limit_stop_note: str | None = None
        """本次因时间结束条件停止时，摘要里写明是哪一种到点；其他结束为 None。"""

    def _stop_radar(self) -> None:
        """自动任务开始或恢复前彻底关闭运行中的宝箱雷达，未运行时零副作用。"""
        if stop_radar_if_running(self.ctx):
            log.info('贝果自动任务启动，已关闭正在运行的宝箱雷达')

    def execute(self) -> OperationResult:
        """正式应用返回前完成本次运行的事件收尾。"""
        with automatic_session():
            try:
                self._stop_radar()
            except RadarStopError as exc:
                return self.op_fail(str(exc))
            return self._execute_automatic()

    def _execute_automatic(self) -> OperationResult:
        with bagel_run_events(self), foreground_input_mode(self.ctx):
            # 框架可能在 handle_init 之前返回初始化失败，跳过 after_operation_done。
            self._stats = BagelRunStats()
            self.failure_image = None
            result = self.op_fail('执行异常')
            try:
                result = super().execute()
                if not result.success and self._buy_pending:
                    # 框架按原始状态完成收尾后，单独生成对外核账提示。
                    result = self.op_fail(self._pending_message(result.status), data=result.data)
                if self.run_record is not None:
                    self.run_record.update('retry_summary', {
                        'consecutive_failures': self.consecutive_failures,
                        'limit': self.config.max_consecutive_failures,
                        'failures': self.failure_history,
                        'success_rounds': self.success_rounds,
                        'stop_reason': result.status,
                        'stop_detail': str(result.data) if result.data is not None else None,
                    })
                return result
            finally:
                release_flow_inputs(self.ctx)
                self._finish_stats(result)

    def after_operation_done(self, result: OperationResult) -> None:
        """正式任务停止也保存现场，程序错误或收尾失败不能只留下旧的局内截图。"""
        failed = not result.success and not is_stop(self.ctx, result.status)
        try:
            if failed and getattr(self, 'failure_image', None) is None:
                if self.last_screenshot is not None:
                    self.screenshot()
                    screenshot.save_screenshot(self.ctx, self.last_screenshot, 'BagelApp')
                else:
                    log.warning('没有可保存的现场截图。')
        except Exception:
            log.error('保存贝果任务停止截图时发生异常', exc_info=True)
            log.warning('现场截图没有保存成功。')
        finally:
            if failed:
                log.warning('停止原因：%s；详情：%s', result.status, result.data)
                log.info(usage.stop_guidance(result.status))
                usage.log_feedback()
            self._finish_stats(result)
            self._map_layers = None
            super().after_operation_done(result)

    def _task_conclusion(self, result: OperationResult) -> str:
        """结论放在总结首行，停止详情留在原始错误日志和运行记录里。"""
        if not result.success:
            if self._buy_pending:
                return f'已停止：{self._pending_message(result.status)}'
            reason = (result.status or '执行异常').split('；')[0]
            return f'已停止：{reason}'
        reason = self._time_limit_stop_note or result.status or '正常结束'
        if reason == f'已成功 {self.success_rounds} 局':
            reason = '已达到成功局数上限'
            if self.last_return_status:
                reason += f' · {self.last_return_status}'
        return f'结束原因：{reason}'

    def _finish_stats(self, result: OperationResult) -> None:
        """在框架发送应用通知前输出一次本次任务总结，保留异常收尾兜底。"""
        try:
            if not self._stats.finish_task():
                return
            rally = self._is_rally()
            mode = route_stats.MODE_LABELS[self.config.mode]
            if not rally:
                mode = f'{self.config.map_name} · {mode}'
            lines = [self._task_conclusion(result), f'任务模式：{mode} · {self.config.run_difficulty}']
            lines.extend(self._stats.summary_lines(rally=rally))
            # 主程序按日志记录分行显示，方括号内的标题会高亮。
            log.info('━━━━━━ [贝果任务总结] ━━━━━━')
            for line in lines:
                log.info('%s', line)
            if sale := self._stats.sale_summary():
                log.info('%s', sale)
            log.info('━━━━━━━━━━━━━━━━━━')
        except Exception:
            log.error('输出贝果统计总表失败', exc_info=True)
            return
        try:
            if self._stats.finished_rounds:
                self._push_summary('\n'.join(lines))
        except Exception:
            log.error('推送贝果收益摘要失败', exc_info=True)

    def _close_round(self) -> None:
        """收尾当前局：输出本局统计，写路线数据记录，再按通知设置发每局通知。"""
        finished = self._stats.finish_round()
        record = self._record_route(finished)
        self._notify_round(finished, record)

    def _record_route(self, finished: BagelRound | None) -> BagelRouteRecord | None:
        """把收尾的这一局写入路线数据记录；未完成的局不写。只写记录，出错不影响流程。

        Args:
            finished: ``BagelRunStats.finish_round`` 返回的这一局。

        Returns:
            写入的记录；未完成的局或生成记录出错时为 None。
        """
        if finished is None or finished.outcome == stats.OUTCOME_UNFINISHED:
            return None
        try:
            route = self._round_route
            failed = finished.outcome == stats.OUTCOME_FAILED
            failure = self._round_failure if failed else None
            stop = self._round_stop if failed else None
            record = BagelRouteRecord(
                ended_at=now_iso(),
                instance=self.ctx.current_instance_idx,
                plugin_version=route_stats.plugin_version(),
                mode=self.config.mode,
                difficulty=self.config.run_difficulty,
                map_id=self._round_map_id,
                spawn_id=self._round_spawn.spawn_id if self._round_spawn is not None else None,
                route_source=route.source if route is not None else None,
                route_id=route.route_id if route is not None else None,
                route_name=route.name if route is not None else None,
                route_version=route_stats.route_version(route) if route is not None else None,
                room_id=self._round_room,
                card_used=self._round_room is not None and self._round_card_swiped,
                outcome=finished.outcome,
                seconds=round(finished.seconds, 1),
                route_seconds=self._round_route_seconds,
                income=finished.income,
                sold=finished.sold,
                safe_capacity=self._round_safe_capacity,
                fail_status=failure[0] if failure is not None else None,
                fail_reason=failure[1] if failure is not None else None,
                fail_point=stop[0] if stop is not None else None,
                fail_kind=stop[1] if stop is not None else None,
                red=stats.red_counts(finished.items),
                containers=self._round_containers,
            )
            self._route_recorder.append(record)
            return record
        except Exception:
            log.error('记录贝果路线数据失败', exc_info=True)
            return None

    def _notify_round(self, finished: BagelRound | None, record: BagelRouteRecord | None) -> None:
        """按一条龙「通知设置」里贝果的「节点」发每局通知，附入仓前的结算仓库截图；出错只记日志。

        只发成功局和失败局；用户手动停止、通知总开关关闭或应用不需要通知时不发。
        """
        if finished is None or not notify.is_notified_outcome(finished.outcome):
            return
        try:
            if self.ctx.run_context.is_context_stop:
                return
            if not self.ctx.notify_config.enable_notify or not self.ctx.run_context.is_app_need_notify(self.app_id):
                return
            pooled, send_now = notify.round_plan(
                self.ctx.notify_config.get_app_detail_mode(self.app_id),
                finished.outcome == stats.OUTCOME_FAILED,
                self.ctx.notify_config.merge_error_immediate_notify,
            )
            if not pooled and not send_now:
                return
            content = notify.round_text(
                finished, record,
                self._round_spawn.name if self._round_spawn is not None else None,
                self._stats.progress_lines(),
                self.consecutive_failures, self.config.max_consecutive_failures,
            )
            image = self._round_settle_screenshot
            if pooled:
                self.ctx.run_context.notify_pool.add(content=content, image=image)
            if send_now:
                self.ctx.push_service.push_async(title=self.ctx.notify_config.title, content=content, image=image)
        except Exception:
            log.error('发送贝果每局通知失败', exc_info=True)
            return
        self._notify_watched_red_names(finished)

    def _notify_watched_red_names(self, finished: BagelRound) -> None:
        """沿用本局通知的发送资格，额外发送一条即时文字提醒，不附图、不入池。"""
        try:
            if finished.attempt <= self._last_watch_attempt or not finished.red_names:
                return
            if getattr(self.config, 'read_red_names', False) is not True:
                return
            content = notify.watched_text(finished)
            if not content:
                return
            self._last_watch_attempt = finished.attempt
            self.ctx.push_service.push_async(title=self.ctx.notify_config.title, content=content)
        except Exception:
            log.error('发送贝果关注物品提醒失败', exc_info=True)

    def _push_summary(self, summary: str) -> None:
        """任务结束推送收益摘要，按本应用的「应用」通知设置发送。

        摘要是应用结束时的通知，所以归「应用」下拉框管：关闭不发；「节点」为合并时放进通知池，
        由框架在应用结束时和结束通知一起发出，否则立即发。正常结束、异常停止和人工停止都可能
        发生在任一节点，所以在 ``after_operation_done`` 里统一发送。

        首行写结束条件：时间条件停止时写明是指定时刻到点还是运行时长已满，光看「成功 N 局」
        分不清这两种到点。人工停止也发：按下停止键后人通常已经离开，收益是这次任务的实际成果。
        """
        if not self.ctx.notify_config.enable_notify or not self.ctx.run_context.is_app_need_notify(self.app_id):
            return
        plan = notify.summary_plan(
            self.ctx.notify_config.get_app_lifecycle_mode(self.app_id),
            self.ctx.notify_config.get_app_detail_mode(self.app_id),
        )
        if plan == notify.SUMMARY_OFF:
            return
        title = f'{gt("任务")}「{gt(const.APP_NAME)}」{gt("收益统计")}'
        content = f'{title}\n{summary}'
        if plan == notify.SUMMARY_POOL:
            self.ctx.run_context.notify_pool.add(content=content)
        else:
            self.ctx.push_service.push_async(title=self.ctx.notify_config.title, content=content)

    def _execute_one_round(self) -> OperationRoundResult:
        """初始化以外的程序异常也直接停止，不获得业务重开额度。"""
        return execute_bagel_round(self)

    def handle_pause(self) -> None:
        """暂停释放按键，不打断当前拖拽，也不重置累计状态；暂停时长不计入统计用时。"""
        self._auction_interrupted = True
        release_flow_inputs(self.ctx, release_mouse=False)
        self._stats.pause()
        super().handle_pause()

    def handle_resume(self) -> None:
        """恢复后关闭可能重开的宝箱雷达，并让统计继续计时。"""
        self._stop_radar()
        self._stats.resume()
        super().handle_resume()

    def handle_init(self) -> None:
        """新任务重置计数；子操作切换和暂停恢复不调用此初始化。"""
        super().handle_init()
        self._stop_radar()
        ensure_screens(self.ctx.screen_loader)
        self.attempts = 0
        self._last_watch_attempt = -1
        self.success_rounds = 0
        self.rounds_since_sell = 0
        self.disks_since_craft = 0
        self._craft_pending = False
        self.defeat_rounds = 0
        self.consecutive_failures = 0
        self.failure_retry_pending = False
        self.failure_reason = None
        self.failure_history = []
        self._out_of_raid_reset = None
        self._spawn_hud_misses = 0
        self.initial_clear_pending = True
        self.last_return_status = None
        self._round_ledger = None
        self._round_survey = 0
        self._reset_round_route()
        self._room_names = {}
        self._room_maps = {}
        self._has_rally_run_routes = False
        self._rally_cards_out_logged = False
        self._spawn_rooms = {}
        self._spawn_names = {}
        self._card_stocks = {}
        self._stock_known = False
        self._swipe_disabled = set()
        self._buy_pending = {}
        self._cards_bought = 0
        self._buy_limit_logged = False
        self._round_card_swiped = False
        self._warehouse_capacity = None
        self._run_started_at = time.time()
        self._time_limit_plan = None
        self._time_limit_stop_note = None
        self._route_recorder.prune()
        screenshot.prune_screenshots(self.ctx)
        prune_red_name_failures(self.ctx)

    def _reset_round_route(self) -> None:
        """新的一局开始前清空地图、出生点和路线。"""
        self._carried_auction_gold_card = None
        self._auction_interrupted = False
        self._auction_exit_week = None
        self._saw_auction_notice = False
        self._round_map_id = None
        self._round_spawn = None
        self._round_route = None
        self._round_room = None
        self._round_card_swiped = False
        self._round_card_observed = None
        self._round_pickup_presses = 0
        self._round_needs_organize = False
        self._round_route_seconds = None
        self._round_stop = None
        self._round_containers = []
        self._round_safe_capacity = None
        self._round_failure = None
        self._round_failure_image = None
        self._round_settle_screenshot = None

    def _failure_progress(self) -> str:
        """连续失败进度的日志文本。"""
        return f'连续失败 {self.consecutive_failures}/{self.config.max_consecutive_failures}'

    def _record_round_income(self, read_hud: bool) -> None:
        """把本局调查收益和带出物品记入统计；只写统计，出错不影响流程。

        Args:
            read_hud: 是否先截一张新图读 HUD。失败局已在结算画面，HUD 不可见。
        """
        try:
            value: int | None = None
            if read_hud:
                self.screenshot()
                value = stats.parse_value(screen.read_area(
                    self.ctx, self.last_screenshot, '贝果-局内', '调查收益',
                ))
            if self._round_ledger is not None:
                self._stats.set_items(self._round_ledger.report())
            self._stats.set_income(value if value is not None else self._round_survey)
        except Exception:
            log.error('记录贝果本局收益失败', exc_info=True)

    def _is_rally(self) -> bool:
        """当前配置是否为拉力模式；兼容单测中未设置 ``is_rally`` 的 Mock。"""
        return getattr(self.config, 'is_rally', False) is True

    def _uses_keycard(self) -> bool:
        """当前配置是否使用开房卡流程（纯开房卡，或拉力模式中至少一图启用开房卡）。"""
        if self._is_rally():
            return getattr(self.config, 'uses_keycard', False) is True
        return self.config.is_keycard is True

    def _entry_map_name(self) -> str:
        """选图页要选择的入口名称：拉力模式为「拉力调查模式」，其余为所选地图。"""
        return MAP_RALLY if self._is_rally() else self.config.map_name

    def _can_continue_without_cards(self) -> bool:
        """门禁卡全部用完时是否还能继续跑（拉力模式且存在已开启的跑刀路线）。"""
        return self._is_rally() and self._has_rally_run_routes

    def _card_rooms_by_map(self) -> list[tuple[str, tuple[tuple[str, str], ...]]]:
        """把已选房间按真实地图分组，供邦邦卡包按地图页签读取库存。"""
        grouped: dict[str, list[tuple[str, str]]] = {}
        for room_id, name in self._room_names.items():
            map_id = self._room_maps.get(room_id, self.config.map_name)
            grouped.setdefault(map_id, []).append((room_id, name))
        ordered = [map_id for map_id in MAPS if map_id in grouped]
        ordered.extend(map_id for map_id in grouped if map_id not in ordered)
        return [(map_id, tuple(grouped[map_id])) for map_id in ordered]

    @operation_node(
        name='检查贝果运行条件', is_start_node=True, screenshot_before_round=False,
    )
    def check_ready(self) -> OperationRoundResult:
        """校验配置和路线选择；是否零携带由入场时的当前画面确认。

        路线选择无效时拒绝开始，不自动换成其他路线。
        """
        try:
            self.config.validate()
            self._time_limit_plan = self._build_time_limit_plan()
            catalog = BagelRouteStore(self.ctx).load_catalog()
            if self._is_rally():
                self._room_names = self._check_rally_ready(catalog)
                self._card_stocks = dict.fromkeys(self._room_names)
            elif self.config.is_keycard:
                self._room_names = self._check_keycard_ready(catalog)
                self._card_stocks = dict.fromkeys(self._room_names)
            else:
                catalog.validate_run_selection(self.config.map_name, self.config.run_difficulty)
        except (OSError, ValueError, BagelRouteConfigError) as error:
            return self.round_fail(f'贝果配置无效：{error}')
        if not self._is_rally() and not self.config.is_keycard:
            for spawn in catalog.spawns:
                if spawn.map_id != self.config.map_name or not spawn.appears_in(self.config.run_difficulty):
                    continue
                ref = catalog.active_ref(spawn.spawn_id)
                route = catalog.route(ref) if ref is not None else None
                log.info('贝果出生点 %s：%s', spawn.name, f'开启「{route.name}」' if route is not None else '未开启路线')
        usage.log_start(
            self.config, list(self._room_names.values()) if self._uses_keycard() else None,
            time_limited=self._time_limit_plan is not None,
        )
        usage.log_time_limit(self._time_limit_plan)
        return self.round_success()

    def _build_time_limit_plan(self) -> time_limit.TimeLimitPlan | None:
        """启动时算一次结束计划；运行中不重算，暂停期间墙钟继续走。"""
        return time_limit.plan_stop(
            start=datetime.fromtimestamp(self._run_started_at),
            now=datetime.now(),
            mode=self.config.stop_mode,
            stop_at_time=self.config.stop_at_time,
            max_run_hours=self.config.max_run_hours,
        )

    def _time_limit_reason(self) -> str | None:
        """到点返回停止原因，未启用或还没到点返回 None；判定点统一走这里，不各自拼文案。"""
        plan = self._time_limit_plan
        if plan is None or time.time() < plan.deadline_seconds:
            return None
        return plan.reason

    def _success_limit_enabled(self) -> bool:
        """成功局数上限是否参与判定。

        启用时间结束条件后由时间条件接管：不管成功多少局都继续跑，直到到点、连续失败上限、
        门禁卡用完或出错才停。两种结束互斥，避免「填了 12 小时、却因为成功局数默认 1 局就停」。
        """
        return self._time_limit_plan is None

    def _last_round(self) -> bool:
        """本局结算之后是否要结束：已到时间条件，或未启用时间条件时成功局数将达上限。

        用于决定批量出售是否补卖，以及结算后是否继续核对库存。
        """
        if self._time_limit_reason() is not None:
            return True
        return (
            self._success_limit_enabled()
            and self.config.max_success_rounds > 0
            and self.success_rounds + 1 >= self.config.max_success_rounds
        )

    def _check_rally_ready(self, catalog: BagelRouteCatalog) -> dict[str, str]:
        """拉力模式启动检查：校验各启用地图的跑刀路线与开房卡房间，记录同出生点优先跑刀后的房卡依赖。"""
        difficulty = self.config.run_difficulty
        run_maps = self.config.rally_run_maps
        keycard_maps = self.config.rally_keycard_maps
        run_spawn_ids: set[str] = set()
        if run_maps:
            for map_id in run_maps:
                catalog.validate_run_selection(map_id, difficulty, rally=True)
                for spawn in catalog.spawns:
                    if (
                        spawn.map_id == map_id
                        and spawn.appears_in(difficulty, rally=True)
                        and catalog.active_ref(spawn.spawn_id) is not None
                    ):
                        run_spawn_ids.add(spawn.spawn_id)
                        route = catalog.route(catalog.active_ref(spawn.spawn_id))
                        log.info('贝果拉力模式 %s 出生点 %s：开启跑刀「%s」',
                                 map_id, spawn.name, route.name if route is not None else '')
        self._has_rally_run_routes = bool(run_spawn_ids)
        self._room_maps = {}
        self._spawn_rooms = {}
        self._spawn_names = {}
        if not keycard_maps:
            return {}

        names: dict[str, str] = {}
        listed = [room.room_id for room in catalog.rooms]
        rooms_by_map: dict[str, list[str]] = {map_id: [] for map_id in keycard_maps}
        for room_id in sorted(self.config.keycard_rooms, key=lambda key: listed.index(key) if key in listed else -1):
            room = catalog.room(room_id)
            if room is None:
                raise ValueError(f'拉力模式选择的房间 {room_id} 未登记')
            if room.map_id not in keycard_maps:
                raise ValueError(f'{room.name}在{room.map_id}，该地图未启用开房卡，请在设置页重新选择')
            problem = catalog.keycard_problem(room_id)
            if problem is not None:
                raise ValueError(problem)
            selection = catalog.keycard_selection(room_id)
            room_route = catalog.route(selection.room) if selection.room is not None else None
            if room_route is None:
                raise ValueError(f'{room.name}没有开启房间段，先在路线编辑器里录制并开启')
            if not any(
                spawn.map_id == room.map_id
                and spawn.appears_in(difficulty, rally=True)
                and selection.entries.get(spawn.spawn_id) is not None
                for spawn in catalog.spawns
            ):
                raise ValueError(f'没有出生点开启去{room.name}的入口段，先在路线编辑器里录制并开启')
            names[room_id] = room.name
            self._room_maps[room_id] = room.map_id
            rooms_by_map[room.map_id].append(room_id)
            log.info('贝果拉力模式开房卡：%s（%s），房间段「%s」', room.name, room.map_id, room_route.name)
        for map_id, selected_rooms in rooms_by_map.items():
            if not selected_rooms:
                raise ValueError(f'拉力模式为{map_id}开启了开房卡，但还没有选择该地图的房间')
        for spawn in catalog.spawns:
            if spawn.map_id not in keycard_maps or not spawn.appears_in(difficulty, rally=True):
                continue
            if spawn.spawn_id in run_spawn_ids:
                # 同一出生点同时开启跑刀与开房卡时优先跑刀，不把该出生点算进房卡依赖。
                log.info('贝果拉力模式出生点 %s：同时开启跑刀与开房卡，优先使用跑刀路线', spawn.name)
                continue
            reachable = [
                room_id for room_id in rooms_by_map[spawn.map_id]
                if catalog.keycard_selection(room_id).entries.get(spawn.spawn_id) is not None
            ]
            if reachable:
                self._spawn_rooms[spawn.spawn_id] = reachable
                self._spawn_names[spawn.spawn_id] = spawn.name
            log.info('贝果拉力模式 %s 出生点 %s：%s', spawn.map_id, spawn.name,
                     '开房卡 ' + '、'.join(names[room_id] for room_id in reachable) if reachable else '没有开启入口段，退出重开')
        return names

    def _check_keycard_ready(self, catalog: BagelRouteCatalog) -> dict[str, str]:
        """开房卡启动检查：每个已选房间都已登记且与所选地图一致、房间段与入口段有效、至少一个出生点开启了入口段。

        同时记下每个出生点能去的已选房间。

        Returns:
            房间标识 -> 显示名称，按房间清单顺序。

        Raises:
            ValueError: 任一房间不满足条件。
        """
        names: dict[str, str] = {}
        listed = [room.room_id for room in catalog.rooms]
        for room_id in sorted(self.config.keycard_rooms, key=lambda key: listed.index(key) if key in listed else -1):
            room = catalog.room(room_id)
            if room is None:
                raise ValueError(f'开房卡选择的房间 {room_id} 未登记')
            if room.map_id != self.config.map_name:
                raise ValueError(f'{room.name}在{room.map_id}，与所选地图{self.config.map_name}不一致，请在设置页重新选择')
            problem = catalog.keycard_problem(room_id)
            if problem is not None:
                raise ValueError(problem)
            selection = catalog.keycard_selection(room_id)
            room_route = catalog.route(selection.room) if selection.room is not None else None
            if room_route is None:
                raise ValueError(f'{room.name}没有开启房间段，先在路线编辑器里录制并开启')
            if not any(
                spawn.map_id == self.config.map_name
                and spawn.appears_in(self.config.run_difficulty)
                and selection.entries.get(spawn.spawn_id) is not None
                for spawn in catalog.spawns
            ):
                raise ValueError(f'没有出生点开启去{room.name}的入口段，先在路线编辑器里录制并开启')
            log.info('贝果开房卡：%s，房间段「%s」', room.name, room_route.name)
            names[room_id] = room.name
            self._room_maps[room_id] = room.map_id
        self._spawn_rooms = {}
        self._spawn_names = {}
        for spawn in catalog.spawns:
            if spawn.map_id != self.config.map_name or not spawn.appears_in(self.config.run_difficulty):
                continue
            reachable = [
                room_id for room_id in names
                if catalog.keycard_selection(room_id).entries.get(spawn.spawn_id) is not None
            ]
            if reachable:
                self._spawn_rooms[spawn.spawn_id] = reachable
                self._spawn_names[spawn.spawn_id] = spawn.name
            log.info('贝果出生点 %s：%s', spawn.name,
                     '、'.join(names[room_id] for room_id in reachable) if reachable else '没有开启入口段，退出重开')
        return names

    def _usable(self, room_id: str) -> int | None:
        """房间的可用卡张数（持有张数减保留张数）；张数未知为 None。"""
        count = self._card_stocks.get(room_id)
        return None if count is None else count - self.config.keycard_reserve

    def _available_rooms(self) -> list[str]:
        """开房卡本局可去的房间：张数未知或多于保留张数，且本次运行刷卡处没显示过没卡。

        可用卡多的在前，张数未知的排最后，一样多时按房间清单顺序；路线执行器按出生点取第一个开了入口段的。
        """
        if not self._stock_known:
            return []
        rooms = [
            room_id for room_id in self._room_names
            if room_id not in self._swipe_disabled and ((usable := self._usable(room_id)) is None or usable > 0)
        ]
        return sorted(rooms, key=lambda room_id: (self._usable(room_id) is None, -(self._usable(room_id) or 0)))

    def _stranded_spawns(self) -> list[str]:
        """开了入口段、但能去的已选房间都不可去的出生点。"""
        available = set(self._available_rooms())
        return [spawn_id for spawn_id, rooms in self._spawn_rooms.items() if available.isdisjoint(rooms)]

    def _rooms_to_buy(self) -> list[str]:
        """要补卡的房间，按房间清单顺序：无房可去的出生点能去的房间，且不在等待买后核对。"""
        wanted = {room_id for spawn_id in self._stranded_spawns() for room_id in self._spawn_rooms[spawn_id]}
        return [room_id for room_id in self._room_names if room_id in wanted and room_id not in self._buy_pending]

    def _need_buy_groups(self) -> list[list[str]]:
        """入场前核对库存时用的出生点房间分组：还能自动买卡时传入，某组都没卡就先买再入场。"""
        pending = sum(count for _, count in self._buy_pending.values())
        if not self.config.auto_buy_keycard or self._cards_bought + pending >= self.config.buy_keycard_limit:
            return []
        return list(self._spawn_rooms.values())

    def _held_before_buy(self, room_id: str) -> int:
        """买卡前按多少张算：刷卡处显示没卡的按 0，其余用最近一次卡包读数。"""
        if room_id in self._swipe_disabled:
            return 0
        return self._card_stocks.get(room_id) or 0

    def _purchase_orders(self) -> list[tuple[str, int]]:
        """本次要买的 ``(房间, 张数)``：每个房间补到保留张数外 ``KEYCARD_TOPUP`` 张，受仓库空位和剩余额度限制。

        没开自动买卡、没有无房可去的出生点、额度用完或仓库没空位时为空。
        """
        if not self._uses_keycard() or not self._stock_known or self._buy_pending or not self.config.auto_buy_keycard:
            return []
        rooms = self._rooms_to_buy()
        if not rooms:
            return []
        quota = self.config.buy_keycard_limit - self._cards_bought
        if quota <= 0:
            if not self._buy_limit_logged:
                log.info('贝果开房卡：本次已买 %s 张，达到「本次最多买」，不再买卡', self._cards_bought)
                self._buy_limit_logged = True
            return []
        reserve = self.config.keycard_reserve
        needs = [(room_id, reserve + KEYCARD_TOPUP - self._held_before_buy(room_id)) for room_id in rooms]
        return plan_keycard_orders(needs, quota, self._warehouse_capacity)

    def _cards_out(self) -> bool:
        """仅在所有地图核对完成后判定已选房间是否都没有可用的卡。"""
        return self._uses_keycard() and self._stock_known and bool(self._room_names) and not self._available_rooms()

    def _apply_stock(self, stock: KeycardStock) -> None:
        """只有卡包实增与订单相符才记账并恢复轮换。未核实的订单保留，阻止继续购买。"""
        # 卡包页读完会返回该页全部房间，个别张数看不清时值为 None。缺键表示整页未读完，不能沿用旧张数。
        self._stock_known = self._room_names.keys() <= stock.counts.keys()
        self._card_stocks = {room_id: stock.counts.get(room_id) for room_id in self._room_names}
        self._warehouse_capacity = stock.capacity
        for room_id, (before, planned) in list(self._buy_pending.items()):
            count = stock.counts.get(room_id)
            if count is None or count - before != planned:
                continue
            del self._buy_pending[room_id]
            self._cards_bought += planned
            self._stats.record_cards_bought(planned)
            self._swipe_disabled.discard(room_id)
            log.info('贝果开房卡：「%s」门禁卡已到账 %s 张', self._room_names[room_id], planned)

    def _pending_message(self, reason: str | None = None) -> str:
        names = '、'.join(self._room_names[room_id] for room_id in self._buy_pending)
        message = f'自动买卡后「{names}」的到账张数未能核实，停止任务，请到仓库核对门禁卡和齿轮硬币'
        if not reason:
            return message
        if reason.endswith(message):
            return reason
        cleaned = re.sub(
            r'(?:；)?自动买卡后「[^」]+」的到账张数未能核实，停止任务，请到仓库核对门禁卡和齿轮硬币$',
            '',
            reason,
        )
        cleaned = cleaned.split('，请核对门禁卡和齿轮硬币')[0].split('，请到仓库核对门禁卡和齿轮硬币')[0]
        cleaned = cleaned.rstrip('；')
        return f'{cleaned}；{message}' if cleaned else message

    def _card_decision(self) -> tuple[bool, str]:
        """开房卡／拉力模式结算后或入场前决定去向：``(是否正常, 状态)``，不正常时状态就是停止原因。

        正常状态：有出生点无房可去且能买就 ``STATUS_BUY_CARDS``；已选房间都没有可用的卡且没有其余跑刀路线就
        ``STATUS_CARDS_OUT``；否则 ``STATUS_CONTINUE``。买卡到账未核实，或都没卡而仓库放不下买的卡时停止。
        """
        if not self._uses_keycard() or not self._room_names:
            return True, self.STATUS_CONTINUE
        if self._buy_pending:
            return False, self._pending_message()
        if not self._stock_known:
            return True, self.STATUS_CONTINUE
        orders = self._purchase_orders()
        if orders:
            log.info('贝果开房卡：%s 能去的房间都没有可用的卡，准备去商店给 %s 补卡',
                     '、'.join(self._spawn_names.get(spawn_id, spawn_id) for spawn_id in self._stranded_spawns()),
                     '、'.join(self._room_names[room_id] for room_id, _count in orders))
            return True, self.STATUS_BUY_CARDS
        rooms = self._rooms_to_buy() if self.config.auto_buy_keycard else []
        full = (
            bool(rooms) and self._cards_bought < self.config.buy_keycard_limit
            and self._warehouse_capacity is not None
            and self._warehouse_capacity[0] >= self._warehouse_capacity[1]
        )
        if not self._cards_out():
            if full:
                log.info('贝果开房卡：仓库没有空位，暂不买卡，先跑其他出生点')
            return True, self.STATUS_CONTINUE
        if self._can_continue_without_cards():
            if not self._rally_cards_out_logged:
                log.warning('贝果拉力模式：已选房间均无可用门禁卡，后续仅执行已开启的跑刀路线')
                self._rally_cards_out_logged = True
            return True, self.STATUS_CONTINUE
        if full:
            used, total = self._warehouse_capacity
            return False, f'仓库已满（{used}/{total}），买的门禁卡放不下；请先腾出仓库空位再启动'
        return True, self.STATUS_CARDS_OUT

    def _need_daily_auction_coin(self) -> bool:
        """今天首次运行且尚未完成每日竞拍硬币检查时返回真。"""
        if not self.initial_clear_pending or self.run_record is None:
            return False
        claimed = getattr(self.run_record, 'is_auction_coin_claimed_today', None)
        if claimed is None:
            return False
        return not bool(claimed)

    @node_from(from_name='检查贝果运行条件')
    @node_from(from_name='返回入口')
    @node_from(from_name='判断成功局数', status='继续入场')
    @node_from(from_name='没有门禁卡退出', status='继续入场')
    @node_from(from_name='门禁卡用完结束', status='继续入场')
    @node_from(from_name='自动购买房卡', status='待核对房卡到账', ignore_status=False)
    @node_from(from_name='局外失败复位重开', status=STATUS_OUT_OF_RAID_RETRY_ENTER, ignore_status=False)
    @operation_node(name='零携带入场', screenshot_before_round=False)
    def enter(self) -> OperationRoundResult:
        """非支持出生点可继续重开，不受尝试次数限制。"""
        self.screenshot()
        allow_clear_loadout = self.initial_clear_pending
        claim_daily_auction_coin = self._need_daily_auction_coin()
        # 资格在调用入场前消耗，不能等出生识别增加 attempts 才关闭。
        self.initial_clear_pending = False
        if not allow_clear_loadout and all(
            self.round_by_find_area(self.last_screenshot, '贝果-仓库', name).is_success
            for name in ('放入仓库', '返回研究站')
        ):
            occupied = safe_occupied_indices(self.last_screenshot)
            if occupied is None:
                return self.round_fail('结算仓库安全箱格子状态不明，禁止开始新局')
            if occupied:
                return self.round_fail('结算仓库的安全箱里仍有物品，先核对去向，不开始新局')
        keycard = self._uses_keycard()
        if keycard and self._stock_known and (
            (self._cards_out() and not self._can_continue_without_cards()) or self._purchase_orders()
        ):
            return self.round_success(self.STATUS_CARDS_OUT)
        self._spawn_hud_misses = 0
        checking_purchase = keycard and bool(self._buy_pending)
        stop_after_stock = checking_purchase and (
            self._craft_pending or self._time_limit_reason() is not None
        )
        retrying_failure = self.failure_retry_pending and not stop_after_stock
        if retrying_failure:
            self.failure_retry_pending = False
            log.warning('贝果失败重开：%s；%s', self.failure_reason, self._failure_progress())
        if stop_after_stock:
            log.info('贝果开房卡：前往备战核对门禁卡到账')
        else:
            log.info('贝果：准备第 %s 次入场', self.attempts + 1)
        started = self._stats.clock()
        self._round_ledger = None
        self._round_survey = 0
        self._reset_round_route()
        self._auction_card_capped = self.run_record is not None and self.run_record.is_auction_card_capped()
        map_name = self._entry_map_name()
        sell_mode = self.config.sell_mode
        operation = BagelEnter(
            self.ctx, allow_clear_loadout=allow_clear_loadout, allow_world_recovery=True,
            prepare_shortcut_entry=allow_clear_loadout,
            recovery_auto_clean=self.config.auto_clean_warehouse,
            recovery_sell_mode=sell_mode,
            recovery_filter_groups=(
                self.config.clean_filter_groups() if sell_mode == SELL_MODE_WAREHOUSE and self.config.auto_clean_warehouse else None
            ),
            difficulty=self.config.run_difficulty,
            map_name=map_name,
            check_card_stock=checking_purchase or (keycard and not self._stock_known),
            stop_after_stock=stop_after_stock,
            card_rooms=tuple(self._room_names.items()) if keycard else (),
            card_rooms_by_map=self._card_rooms_by_map() if keycard else (),
            card_reserve=self.config.keycard_reserve if keycard else 0,
            card_unavailable=frozenset(self._swipe_disabled.difference(self._buy_pending)) if keycard else frozenset(),
            card_need_groups=self._need_buy_groups() if keycard else (),
            card_buy_pending={room: before + planned for room, (before, planned) in self._buy_pending.items()} if keycard else None,
            claim_daily_auction_coin=claim_daily_auction_coin,
            deadline_check=self._time_limit_reason,
        )
        result = operation.execute()
        if is_stop(self.ctx, result.status):
            return self.round_fail('人工结束')
        if operation.auction_coin_claimed and self.run_record is not None:
            mark = getattr(self.run_record, 'mark_auction_coin_claimed', None)
            if callable(mark):
                mark()
        if result.success and result.status in BagelCheckKeycard.STOP_STATUSES:
            if not keycard or not isinstance(result.data, KeycardStock):
                return self.round_fail('入场返回的门禁卡库存结论无效')
            self._apply_stock(result.data)
        elif keycard and isinstance(operation.card_stock, KeycardStock):
            self._apply_stock(operation.card_stock)
        if keycard and self._buy_pending:
            reason = result.status
            if (retrying_failure or (stop_after_stock and self.failure_retry_pending)) and self.failure_reason:
                if reason and not reason.startswith('自动买卡后'):
                    reason = f'本局失败：{self.failure_reason}；额外入场失败：{reason}'
                else:
                    reason = f'本局失败：{self.failure_reason}'
            return self.round_fail(self._pending_message(reason), data=result.data)
        if result.success and result.status == BagelEnter.STATUS_TIME_LIMIT and isinstance(result.data, str):
            log.info('贝果结束条件满足：%s，不再入场。', result.data)
            return self.round_success(self.STATUS_TIME_LIMIT, data=result.data)
        if result.success and result.status in BagelCheckKeycard.STOP_STATUSES:
            return self.round_success(self.STATUS_CARDS_OUT)
        if not checking_purchase and (not result.success or result.status == BagelOperation.STATUS_RESET_REQUIRED):
            retry_failure = self._extract_out_of_raid_failure(operation, result)
            if retry_failure is not None:
                if getattr(operation, 'last_screenshot', None) is not None:
                    self.last_screenshot = operation.last_screenshot
                    self.last_screenshot_time = operation.last_screenshot_time
                previous_round_reason = (
                    self.failure_reason
                    if (retrying_failure or (stop_after_stock and self.failure_retry_pending))
                    else None
                )
                return self._handle_out_of_raid_failure(
                    retry_failure,
                    target='enter',
                    previous_round_reason=previous_round_reason,
                )
        if result.success:
            if stop_after_stock:
                if result.status == '已核对房卡库存' and isinstance(result.data, KeycardStock):
                    return self.round_success('已核对房卡到账')
                return self.round_fail(f'未确认核账完成：{result.status}')
            if result.status != f'已进入{map_name}{self.config.run_difficulty}' or result.data is not None:
                return self.round_fail(f'未确认入场完成：{result.status}')
            self.attempts += 1
            self._stats.start_round(self.attempts, started)
            if self._entry_map != map_name:
                self._map_layers = None
                self._entry_map = map_name
        if (retrying_failure or (stop_after_stock and self.failure_retry_pending)) and not result.success:
            return self._finish_failed_round(result, '额外入场')
        return self.round_by_op_result(result, wait=1)

    def _read_card_stock(self, settlement: OperationResult | None = None) -> OperationRoundResult | None:
        """开房卡／拉力模式：本局执行了开房卡路线时，结算入仓后就地读卡包里各已选房间的卡张数。

        跑刀局或未进入开房卡路线时跳过。任一地图读取失败时保留其他地图的读数，下一局入场前重新核对。
        """
        if not self._uses_keycard() or not self._room_names or self._round_room is None:
            return
        self.screenshot()
        merged_counts: dict[str, int | None] = {}
        capacity: tuple[int, int] | None = None
        for map_id, rooms in self._card_rooms_by_map():
            result = BagelCheckKeycard(
                self.ctx, map_id, rooms, from_prepare=False,
                reserve=self.config.keycard_reserve, unavailable=frozenset(self._swipe_disabled),
            ).execute()
            if is_stop(self.ctx, result.status):
                return self.round_fail('人工结束')
            if result.success and not BagelCheckKeycard.is_stock_result(result):
                return self.round_fail(f'结算查卡返回未知结果：{result.status}')
            if not result.success and not BagelCheckKeycard.is_read_failure(result.status, map_id, rooms):
                return self.round_by_op_result(result)
            self.screenshot()
            if isinstance(result.data, KeycardStock):
                merged_counts.update(result.data.counts)
                if result.data.capacity is not None:
                    capacity = result.data.capacity
            else:
                log.warning('贝果开房卡：结算后读%s卡包未完成（%s），下一局入场前再读', map_id, result.status)
        # 卡包在返回前读取，格数尚未包含待转移的奖励。只处理本次结算，下一次备战读数已含奖励。
        if settlement is not None and isinstance(settlement.data, dict):
            reserved = settlement.data.get('reward_reserve', 0)
            if reserved:
                verified = settlement.data['warehouse_capacity']
                if capacity is None or capacity[1] != verified[1]:
                    capacity = verified
                else:
                    used = max(verified[0], capacity[0] + reserved)
                    capacity = (min(used, capacity[1]), capacity[1])
        self._apply_stock(KeycardStock(merged_counts, capacity))

    @node_from(from_name='零携带入场', status=STATUS_CARDS_OUT, ignore_status=False)
    @node_from(from_name='零携带入场', status='已核对房卡到账')
    @node_from(from_name='没有门禁卡退出', status=STATUS_CARDS_OUT, ignore_status=False)
    @operation_node(name='门禁卡用完结束', screenshot_before_round=False)
    def finish_cards_out(self) -> OperationRoundResult:
        """入场前缺卡或仅核对到账后停在备战：能买就去商店；待合成或到期则在此处理；无卡时正常结束。"""
        ok, decision = self._card_decision()
        if not ok:
            return self.round_fail(decision)
        if decision == self.STATUS_CONTINUE:
            reason = self._time_limit_reason()
            if reason is not None:
                log.info('贝果结束条件满足：%s，不再入场。', reason)
                return self.round_success(self.STATUS_TIME_LIMIT, data=reason)
            if self._craft_pending and not self.ctx.run_context.is_context_stop:
                craft_failure = self._run_pending_craft(failed_round=self.failure_retry_pending)
                if craft_failure is not None:
                    return craft_failure
                reason = self._time_limit_reason()
                if reason is not None:
                    return self.round_success(self.STATUS_TIME_LIMIT, data=reason)
            return self.round_success('继续入场')
        if decision != self.STATUS_BUY_CARDS:
            return self.round_success(self.STATUS_CARDS_OUT)
        reason = self._time_limit_reason()
        if reason is not None:
            log.info('贝果结束条件满足：%s，不再买卡、不再入场。', reason)
            return self.round_success(self.STATUS_TIME_LIMIT, data=reason)
        return self.round_success(decision)

    @node_from(from_name='门禁卡用完结束', status=STATUS_BUY_CARDS, ignore_status=False)
    @node_from(from_name='没有门禁卡退出', status=STATUS_BUY_CARDS, ignore_status=False)
    @node_from(from_name='判断成功局数', status=STATUS_BUY_CARDS, ignore_status=False)
    @node_from(from_name='判断连续失败次数', status=STATUS_BUY_CARDS, ignore_status=False)
    @node_from(from_name='局外失败复位重开', status=STATUS_OUT_OF_RAID_RETRY_BUY, ignore_status=False)
    @operation_node(name='自动购买房卡', screenshot_before_round=False)
    def auto_buy_cards(self) -> OperationRoundResult:
        """一次进商店，给无房可去的出生点能去的房间补卡；总张数受仓库空位和「本次最多买」限制，不够时轮流分。"""
        orders = self._purchase_orders()
        if not orders:
            return self.round_fail('没有需要购买门禁卡的房间')
        if self._warehouse_capacity is None:
            log.warning('贝果开房卡：没读到仓库空位，只给第一个房间买 1 张，以免放不下的卡进背包')
        log.info('贝果开房卡：自动购买门禁卡，%s；本次已买 %s/%s 张',
                 '、'.join(f'「{self._room_names[room_id]}」{count} 张' for room_id, count in orders),
                 self._cards_bought, self.config.buy_keycard_limit)
        requested = [(self._room_names[room_id], count) for room_id, count in orders]
        op = BagelBuyKeycard(self.ctx, requested)
        result = op.execute()
        for room_id, count in orders[:len(op.submitted)]:
            self._buy_pending[room_id] = (self._held_before_buy(room_id), count)
            self._card_stocks[room_id] = None
        if is_stop(self.ctx, result.status):
            return self.round_fail('人工结束')
        if not self._buy_pending and not op.submitted and (
            not result.success or result.status == BagelOperation.STATUS_RESET_REQUIRED
        ):
            retry_failure = self._extract_out_of_raid_failure(op, result)
            if retry_failure is not None:
                if getattr(op, 'last_screenshot', None) is not None:
                    self.last_screenshot = op.last_screenshot
                    self.last_screenshot_time = op.last_screenshot_time
                else:
                    self.screenshot()
                previous_round_reason = self.failure_reason if self.failure_retry_pending else None
                return self._handle_out_of_raid_failure(
                    retry_failure,
                    target='buy',
                    previous_round_reason=previous_round_reason,
                )
        self._stock_known = False
        self.screenshot()
        if not result.success:
            reason = f'自动购买门禁卡失败：{result.status}'
            return self.round_fail(self._pending_message(reason) if self._buy_pending else reason, data=result.data)
        if (op.submitted != requested or result.status != '已提交兑换，等待核对门禁卡库存'
                or result.data is not None):
            return self.round_fail('门禁卡兑换结果不明，请核对门禁卡和齿轮硬币')
        return self.round_success('待核对房卡到账')

    @staticmethod
    def _extract_out_of_raid_failure(
        operation: object, result: OperationResult,
    ) -> BagelOutOfRaidRetryableFailure | None:
        """仅接收操作显式返回的白名单局外可复位标记，防止单测 Mock 属性误触发。"""
        checker = getattr(operation, 'retry_plan', None)
        failure = checker(result) if callable(checker) else None
        return failure if isinstance(failure, BagelOutOfRaidRetryableFailure) else None

    def _handle_out_of_raid_failure(
        self,
        failure: BagelOutOfRaidRetryableFailure,
        *,
        target: str,
        previous_round_reason: str | None = None,
    ) -> OperationRoundResult:
        """记录局外失败并递增连续失败次数；达上限或到点立刻停机，未达上限进入白名单复位。"""
        release_flow_inputs(self.ctx)
        if is_context_stopped(self.ctx):
            return self.round_fail('人工结束')
        self.consecutive_failures += 1
        path = self._save_limit_image()
        full_reason = f'局外{failure.stage}失败：{failure.reason}'
        self.failure_history.append({
            'stage': failure.stage,
            'reason': full_reason,
            'screenshot': str(path) if path is not None else '',
            'consecutive_failures': self.consecutive_failures,
            'route': None,
        })
        log.warning('贝果%s。%s。', full_reason, self._failure_progress())
        limit = self.config.max_consecutive_failures
        if self.consecutive_failures >= limit:
            if previous_round_reason:
                return self.round_fail(
                    f'连续失败 {self.consecutive_failures} 次，达到上限 {limit}，停止自动重开；'
                    f'上一局失败：{previous_round_reason}；{full_reason}',
                )
            return self.round_fail(
                f'连续失败 {self.consecutive_failures} 次，达到上限 {limit}，停止自动重开；{full_reason}',
            )
        if (time_reason := self._time_limit_reason()) is not None:
            log.info('贝果结束条件满足：%s，不再执行局外复位。', time_reason)
            return self.round_success(self.STATUS_TIME_LIMIT, data=time_reason)
        if previous_round_reason:
            self.failure_retry_pending = True
        self._out_of_raid_reset = _OutOfRaidResetPlan(
            stage=failure.stage,
            reason=failure.reason,
            target=target,
            allow_normal_world=failure.allow_normal_world,
            allow_shop_dialog=failure.allow_shop_dialog,
            previous_round_reason=previous_round_reason,
        )
        return self.round_success(self.STATUS_OUT_OF_RAID_RESET)

    def _cooldown_after_reset(self) -> bool:
        """白名单复位后的短冷却；按 0.25 秒分片检查停止与暂停，人工停止返回假。"""
        elapsed = 0.0
        while elapsed < _OUT_OF_RAID_RESET_COOLDOWN_SECONDS:
            if is_context_stopped(self.ctx):
                return False
            if is_context_paused(self.ctx):
                time.sleep(0.25)
                continue
            step = min(0.25, _OUT_OF_RAID_RESET_COOLDOWN_SECONDS - elapsed)
            time.sleep(step)
            elapsed += step
        return not is_context_stopped(self.ctx)

    @node_from(from_name='零携带入场', status=STATUS_OUT_OF_RAID_RESET, ignore_status=False)
    @node_from(from_name='自动购买房卡', status=STATUS_OUT_OF_RAID_RESET, ignore_status=False)
    @operation_node(name='局外失败复位重开', screenshot_before_round=False)
    def reset_after_out_of_raid_failure(self) -> OperationRoundResult:
        """执行插件自有白名单回到贝果主页复位；失败立刻停机保现场，成功短冷却后重进局外入口。"""
        plan = self._out_of_raid_reset
        self._out_of_raid_reset = None
        if plan is None:
            return self.round_fail('缺少局外复位计划，停止并保留现场')
        if is_context_stopped(self.ctx):
            return self.round_fail('人工结束')
        if (time_reason := self._time_limit_reason()) is not None:
            log.info('贝果结束条件满足：%s，不再执行局外复位。', time_reason)
            return self.round_success(self.STATUS_TIME_LIMIT, data=time_reason)
        reset_op = BagelBackToHome(
            self.ctx,
            allow_normal_world=plan.allow_normal_world,
            allow_shop_dialog=plan.allow_shop_dialog,
        )
        reset_result = reset_op.execute()
        if getattr(reset_op, 'last_screenshot', None) is not None:
            self.last_screenshot = reset_op.last_screenshot
            self.last_screenshot_time = reset_op.last_screenshot_time
        if is_stop(self.ctx, reset_result.status):
            return self.round_fail('人工结束')
        if reset_result.success and (reset_result.status not in (_RESET_STATUS_AT_HOME, _RESET_STATUS_AT_WORLD)
                                     or reset_result.data is not None):
            return self.round_fail(f'未确认复位落点：{reset_result.status}')
        if not reset_result.success:
            detail = f'局外{plan.stage}失败：{plan.reason}；回到贝果主页面复位失败：{reset_result.status}'
            if plan.previous_round_reason:
                detail = f'本局失败：{plan.previous_round_reason}；{detail}'
            return self.round_fail(detail, data=reset_result.data)
        if not self._cooldown_after_reset():
            return self.round_fail('人工结束')
        if (time_reason := self._time_limit_reason()) is not None:
            log.info('贝果结束条件满足：%s，复位后不再重开。', time_reason)
            return self.round_success(self.STATUS_TIME_LIMIT, data=time_reason)
        if plan.target == 'buy' and reset_result.status == _RESET_STATUS_AT_HOME and self._stock_known:
            log.info('贝果局外复位完成（%s），重新执行自动购买门禁卡', reset_result.status)
            return self.round_success(self.STATUS_OUT_OF_RAID_RETRY_BUY)
        if plan.target == 'buy':
            self._stock_known = False
        log.info('贝果局外复位完成（%s），重新进入零携带入场', reset_result.status)
        return self.round_success(self.STATUS_OUT_OF_RAID_RETRY_ENTER)

    @node_from(from_name='零携带入场')
    @operation_node(name='识别出生点', timeout_seconds=10)
    def check_spawn(self) -> OperationRoundResult:
        """支持点进入短线收集；其余正常退出重开。"""
        if is_bagel_result(self):
            return self.round_fail(BagelOperation.STATUS_DEFEATED)
        if not self.round_by_find_area(
            self.last_screenshot, '战斗画面', '按键-普通攻击',
        ).is_success:
            self._spawn_hud_misses += 1
            if self._spawn_hud_misses < 4:
                return self.round_wait('局内 HUD 暂未识别，再看一帧', wait=0.3)
            return self.round_fail(BagelOperation.STATUS_ROUND_FAILED, data='未识别贝果局内画面')
        self._spawn_hud_misses = 0
        area = self.ctx.screen_loader.get_area('贝果-局内', '定位小地图')
        if area is None:
            return self.round_fail('缺少贝果定位小地图区域')
        # 出生点识别由路线执行器完成：这里只确认画面是贝果局内并可以开始。
        log.info('贝果：第 %s 次入场成功，开始识别出生点', self.attempts)
        return self.round_success(self.STATUS_A)

    @node_from(from_name='执行局内流程', status=STATUS_ANCHOR_SKIP)
    @operation_node(name='退出非支持局', screenshot_before_round=False)
    def exit_unsupported(self) -> OperationRoundResult:
        """出生点没有可执行路线：空跑退出，失败时留图。

        路线执行器识别到的出生点不在已登记范围内，或该出生点没有开启路线时也走这里，
        退出去重开，不计成功，也不计入连续失败。
        """
        self._stats.set_outcome(stats.OUTCOME_UNSUPPORTED)
        self._stats.set_income(0)
        return self.round_by_op_result(self._exit_to_warehouse())

    @node_from(from_name='退出非支持局')
    @node_from(from_name='判断连续失败次数', status='继续入场')
    @operation_node(name='返回入口', screenshot_before_round=False)
    def return_entry(self) -> OperationRoundResult:
        """返回主页面后开下一局；大世界落点由入场操作重建入口。

        失败局继续入场和非支持出生点的退出重开都在这里回到入口，回入口、收尾本局之后再判时间：
        到点返回“已到结束时间”，不进入入场节点。
        """
        result = self._return_to_entry()
        self._close_round()
        if not result.success:
            return (
                self._finish_failed_round(result, '返回入口') if self.failure_retry_pending
                else self.round_by_op_result(result)
            )
        reason = self._time_limit_reason()
        if reason is not None:
            log.info('贝果结束条件满足：%s，不再入场。', reason)
            return self.round_success(self.STATUS_TIME_LIMIT, data=reason)
        if not self.ctx.run_context.is_context_stop:
            craft_failure = self._run_pending_craft(failed_round=self.failure_retry_pending)
            if craft_failure is not None:
                return craft_failure
        return self.round_by_op_result(result)

    @node_from(from_name='识别出生点', status=STATUS_A)
    @operation_node(name='执行局内流程', screenshot_before_round=False)
    def run_flow(self) -> OperationRoundResult:
        """按出生点开启的路线执行；出生点识别与推进由路线执行器负责。"""
        collect_round_garbage()
        try:
            is_rally = self._is_rally()
            uses_keycard = self._uses_keycard()
            if self._map_layers is None:
                self._map_layers = load_map_locators(map_id=None if is_rally else self._entry_map)
            walker = BagelRouteWalker(
                self.ctx, blueprint_priority=self.config.blueprint_priority,
                keycard_rooms=self._available_rooms() if uses_keycard else None,
                turn_memory=self._turn_memory,
                organize_backpack=True,
                map_layers=self._map_layers,
                low_priority=self.config.active_low_priority_items,
                auction_card_capped=self._auction_card_capped,
                skip_low_yield=self.config.skip_low_yield,
                difficulty=self.config.run_difficulty,
                keycard_reserve=self.config.keycard_reserve if uses_keycard else 0,
                keycard_stocks=self._card_stocks if uses_keycard else None,
                rally=is_rally,
                rally_map_modes=self.config.rally_map_modes if is_rally else None,
            )
        except ValueError as error:
            return self.round_fail(f'路线执行器初始化失败：{error}')
        walker_started = self._stats.clock()
        outcome = walker.execute()
        self._round_route_seconds = round(self._stats.clock() - walker_started, 1)
        walker.remember_turn_ratio()
        self._round_ledger = walker.ledger
        self._carried_auction_gold_card = walker.carried_auction_gold_card
        if walker.search_interrupted is True:
            self._auction_interrupted = True
        self._round_failure_image = walker.fail_image_path
        self._round_survey = walker.survey_value
        self._round_spawn = walker.spawn
        self._round_route = walker.routes[0] if walker.routes else None
        if self._round_route is not None:
            points = self._round_route.points
            self._round_stop = (walker.cursor, points[walker.cursor].kind if walker.cursor < len(points) else None)
        self._round_containers = list(walker.containers)
        self._round_safe_capacity = walker.safe_capacity
        self._round_map_id = walker.spawn.map_id if walker.spawn is not None else walker.last_map_id
        self._round_card_swiped = walker.card_swiped
        self._round_card_observed = walker.card_observed_count
        self._round_room = walker.keycard_room_id
        if self._round_room is not None:
            self._stats.set_keycard(self._room_names.get(self._round_room, self._round_room), walker.card_swiped)
        if is_rally and self._stats.current is not None:
            # 同一地图可同时开启两种策略。只有实际选中路线才计入对应策略。
            self._stats.current.map_id = self._round_map_id if self._round_map_id in MAPS else None
            if self._round_route is not None:
                self._stats.current.strategy = '开房卡' if self._round_room is not None else '跑刀'
        self._round_pickup_presses = walker.pickup_presses
        self._round_needs_organize = walker.needs_backpack_organize
        if walker.last_screenshot is not None:
            self.last_screenshot = walker.last_screenshot
            self.last_screenshot_time = walker.last_screenshot_time
        if is_stop(self.ctx, outcome.status):
            return self.round_fail('人工结束')
        if not outcome.success:
            if outcome.status == BagelRouteWalker.STATUS_CONFIG_INVALID:
                return self.round_fail(f'贝果路线配置无效：{outcome.data}')
            if outcome.status in (self.STATUS_TIMEOUT, BagelRouteWalker.STATUS_NOT_FOREGROUND):
                return self.round_by_op_result(outcome)
            # 禁止未知失败恰好撞上应用内部的失败边。
            return self.round_fail(f'路线执行失败：{outcome.status}', data=outcome.data)
        if outcome.status == BagelRouteWalker.STATUS_DONE and outcome.data is None:
            return self.round_success(BagelRouteWalker.STATUS_DONE)
        if outcome.status == BagelRouteWalker.STATUS_ANCHOR_MISS and outcome.data is None:
            return self.round_success(self.STATUS_ANCHOR_SKIP)
        if outcome.status == BagelRouteWalker.STATUS_SPAWN_FAILED and isinstance(outcome.data, str):
            return self.round_fail(BagelOperation.STATUS_ROUND_FAILED, data=f'{outcome.status}：{outcome.data}')
        if outcome.status == BagelRouteWalker.STATUS_KEYCARD_MISSING and isinstance(outcome.data, str):
            if self._uses_keycard():
                return self.round_success(self.STATUS_KEYCARD_MISSING, data=outcome.data)
            return self.round_fail(BagelOperation.STATUS_ROUND_FAILED, data=f'{outcome.status}：{outcome.data}')
        if outcome.status == BagelOperation.STATUS_DEFEATED and (outcome.data is None or isinstance(outcome.data, str)):
            return self.round_fail(BagelOperation.STATUS_DEFEATED, data=outcome.data)
        if outcome.status == BagelOperation.STATUS_ROUND_FAILED and isinstance(outcome.data, BagelRecoverableFailure):
            return self.round_fail(BagelOperation.STATUS_ROUND_FAILED, data=outcome.data.reason)
        return self.round_fail('路线执行提前结束，未确认全部路线完成', data=outcome.status)

    @node_from(from_name='执行局内流程', status=STATUS_KEYCARD_MISSING)
    @operation_node(name='没有门禁卡退出', screenshot_before_round=False)
    def exit_keycard_missing(self) -> OperationRoundResult:
        """刷卡处持卡计数为 0：退出、入仓并返回入口，本次运行停用这个房间。

        开了自动买卡且能买就先去买；否则还有可用的已选房间就继续入场，没有就按门禁卡用完处理。不计入连续失败。
        """
        previous = self._previous_round_result
        detail = previous.data if previous is not None else None
        room_id = self._round_room
        self._round_failure = (self.STATUS_KEYCARD_MISSING, str(detail or '')[:FAIL_REASON_MAX])
        release_flow_inputs(self.ctx)
        self._stats.set_outcome(stats.OUTCOME_FAILED)
        self._record_round_income(read_hud=True)
        exited = self._exit_to_warehouse()
        if is_stop(self.ctx, exited.status):
            return self.round_fail('人工结束')
        if not exited.success:
            return self.round_fail(f'{self.STATUS_KEYCARD_MISSING}；退出失败：{exited.status}', data=exited.data)
        stored = self._settle_warehouse()
        if is_stop(self.ctx, stored.status):
            return self.round_fail('人工结束')
        if not stored.success:
            return self.round_fail(f'{self.STATUS_KEYCARD_MISSING}；入仓失败：{stored.status}', data=stored.data)
        if isinstance(stored.data, dict) and stored.data.get('warehouse_capacity') is None:
            failure = self._read_card_stock()
            if failure is not None:
                return failure
        returned = self._return_to_entry()
        if is_stop(self.ctx, returned.status):
            return self.round_fail('人工结束')
        self._close_round()
        if not returned.success:
            return self.round_fail(
                f'{self.STATUS_KEYCARD_MISSING}（{detail}），已退出并把安全箱入仓；返回入口失败：{returned.status}',
            )
        if room_id is None:
            return self.round_fail(
                f'{self.STATUS_KEYCARD_MISSING}（{detail}），已退出并把安全箱入仓，停止任务。'
                '没有记录本局去的房间，请确认仓库里有已选房间的门禁卡',
            )
        observed = self._round_card_observed
        if observed is not None and observed > 0:
            self._card_stocks[room_id] = observed
            log.warning(
                '贝果开房卡：刷卡处显示「%s」仅剩 %s 张（保留 %s 张，%s），已退出并入仓，保留的卡不消耗',
                self._room_names.get(room_id, room_id), observed, self.config.keycard_reserve, detail,
            )
        else:
            self._swipe_disabled.add(room_id)
            self._card_stocks[room_id] = 0
            log.warning('贝果开房卡：刷卡处显示没有「%s」的门禁卡（%s），已退出并入仓，本次运行不再去这个房间',
                        self._room_names.get(room_id, room_id), detail)
        ok, decision = self._card_decision()
        if not ok:
            return self.round_fail(decision)
        if decision != self.STATUS_CARDS_OUT:
            reason = self._time_limit_reason()
            if reason is not None:
                log.info('贝果结束条件满足：%s，不再买卡、不再入场。', reason)
                return self.round_success(self.STATUS_TIME_LIMIT, data=reason)
            if decision != self.STATUS_BUY_CARDS and not self.ctx.run_context.is_context_stop:
                craft_failure = self._run_pending_craft(
                    prefix=f'{self.STATUS_KEYCARD_MISSING}（{detail}），已退出并把安全箱入仓',
                )
                if craft_failure is not None:
                    return craft_failure
        return self.round_success(decision)

    @node_from(from_name='执行局内流程', status=BagelRouteWalker.STATUS_DONE)
    @operation_node(name='正常局退出', screenshot_before_round=False)
    def exit_after_success(self) -> OperationRoundResult:
        """路线完整结束后退出到仓库；存在尚未整理的拾取时先整理背包。退出失败时不入仓或计成功。

        退出只保留安全箱物资，整理把背包里更值钱的物品换进安全箱。
        跑刀与开房卡统一处理：已在最后一个容器内整理且之后未再拾取时直接跳过；
        若末点非容器、容器内整理未完成、或关面板后又触发了拾取，则在这里打开背包兜底整理。
        整理中确认阵亡时走失败局结算，其他整理失败继续正常退出。
        """
        release_flow_inputs(self.ctx)
        if not self._round_needs_organize:
            if self._round_pickup_presses == 0:
                log.info('贝果本局没有点按 F 拾取，退出前不整理背包')
            else:
                log.info('贝果已在最后一个容器内整理背包，退出前不再打开背包')
        else:
            # 路线已结束，退出前兜底整理不再套用低优先级物品，按优先级填满安全箱空位。
            organizer = BagelOrganizeBackpack(
                self.ctx, blueprint_priority=self.config.blueprint_priority, ledger=self._round_ledger,
                auction_card_capped=self._auction_card_capped,
            )
            self._carried_auction_gold_card = None
            organized = organizer.execute()
            if is_stop(self.ctx, organized.status):
                return self.round_fail('人工结束')
            reason = organize_incomplete_reason(organized)
            if reason:
                log.warning('贝果退出前整理未完成：%s，照常退出结算', reason)
            elif not organized.success:
                return self.round_by_op_result(organized)
            elif organized.status == BagelOperation.STATUS_DEFEATED and (
                organized.data is None or isinstance(organized.data, str)
            ):
                self.last_screenshot = organizer.last_screenshot
                self.last_screenshot_time = organizer.last_screenshot_time
                return self.round_fail(BagelOperation.STATUS_DEFEATED, data=organized.data)
            elif organize_completed(organized):
                self._carried_auction_gold_card = organizer.carried_auction_gold_card
            else:
                return self.round_fail(f'退出前整理返回未知结果：{organized.status}')
        self._record_round_income(read_hud=True)
        return self.round_by_op_result(self._exit_to_warehouse())

    def _return_to_entry(self) -> OperationResult:
        if is_context_stopped(self.ctx):
            return self.op_fail('人工结束')
        result = BagelReturn(self.ctx).execute()
        if is_stop(self.ctx, result.status):
            return self.op_fail('人工结束')
        if result.success and (result.status not in ('已返回贝果入口', '已返回大世界') or result.data is not None):
            return self.op_fail(f'未确认返回入口：{result.status}')
        return result

    def _exit_to_warehouse(self) -> OperationResult:
        """所有退出路径都保留提示。只有正常确认仓库才允许本局累计未转化次数。"""
        week = self.run_record.current_week() if self.run_record is not None else None
        operation = BagelExit(self.ctx)
        if is_context_stopped(self.ctx):
            return self.op_fail('人工结束')
        result = operation.execute()
        if is_stop(self.ctx, result.status):
            return self.op_fail('人工结束')
        if result.success and (result.status != '已到结算仓库' or result.data is not None):
            return self.op_fail(f'退出后未确认结算仓库：{result.status}')
        self._auction_exit_week = week if result.success and operation.warehouse_confirmed else None
        if operation.saw_auction_notice:
            self._record_auction_notice()
        self.last_screenshot = operation.last_screenshot
        self.last_screenshot_time = operation.last_screenshot_time
        return result

    def _record_auction_notice(self) -> None:
        """提示是确定的正向证据，即使后续失败也恢复。"""
        if self._saw_auction_notice or self.run_record is None:
            return
        self._saw_auction_notice = True
        capped = self.run_record.is_auction_card_capped()
        self.run_record.record_auction_card_notice_seen()
        log.info('贝果已看到竞拍卡转化提示%s', '，已自动恢复竞拍金卡的原优先级' if capped else '')

    def _record_auction_settlement(self, op: BagelSettleWarehouse, success: bool) -> None:
        """每次退出最多计一次。暂停、中断、跨周或不完整的结算没有反向证据。"""
        week = self._auction_exit_week
        self._auction_exit_week = None
        if op.starting or self.run_record is None:
            return
        if op.saw_auction_notice:
            self._record_auction_notice()
        if not success or self._saw_auction_notice or self._carried_auction_gold_card is not True:
            return
        run = self.ctx.run_context
        if self._auction_interrupted or not run.is_context_running or getattr(run, 'inputs_taken', False) is True:
            return
        if week is None or week != self.run_record.current_week():
            return
        streak = self.run_record.record_auction_card_miss()
        if streak == 1:
            log.info('贝果竞拍金卡本周疑似已满（1/2）')
        elif streak == 2:
            log.info('贝果已自动判定竞拍金卡本周已满 40 张，后续仅填补空位')

    @node_from(from_name='正常局退出')
    @operation_node(name='结算仓库', screenshot_before_round=False)
    def settle(self) -> OperationRoundResult:
        """路线正常走完并通过仓库结算核验即计成功 1 局，带回 0 件也一样。"""
        finishing = self._last_round()
        result = self._settle_warehouse(finishing=finishing)
        if is_stop(self.ctx, result.status):
            return self.round_fail('人工结束')
        if result.success:
            self.success_rounds += 1
            self.consecutive_failures = 0
            self._stats.set_outcome(stats.OUTCOME_SUCCESS)
            # 本局之后达到成功上限就要结束，不再核对库存；仅本局执行了开房卡路线时结算后查卡包。
            if not finishing and self._round_room is not None:
                failure = self._read_card_stock(result)
                if failure is not None:
                    return failure
            if self.config.sell_mode == SELL_MODE_WAREHOUSE:
                log.info('贝果本局结算：第 %s 次入场，%s；已成功 %s 局，出售间隔 %s/%s',
                         self.attempts, result.status,
                         self.success_rounds, self.rounds_since_sell, self.config.sell_interval)
            else:
                log.info('贝果本局结算：第 %s 次入场，%s；已成功 %s 局',
                         self.attempts, result.status, self.success_rounds)
        return self.round_by_op_result(result)

    def _settle_warehouse(self, finishing: bool = False) -> OperationResult:
        """默认仅卖本局安全箱物品和撤离奖励，批量出售模式按间隔清理仓库。"""
        sell_mode = self.config.sell_mode
        count_disks = self._auto_craft_disk()
        extra_kwargs: dict[str, object] = {'count_carried_disks': True} if count_disks else {}
        current = self._stats.current if getattr(self.config, 'read_red_names', False) is True else None
        if current is not None and current.red_names is None:
            extra_kwargs['red_name_attempt'] = current.attempt
        if sell_mode == SELL_MODE_WAREHOUSE:
            due = self.rounds_since_sell + 1 >= self.config.sell_interval
            log.info('贝果出售计划：批量出售，自动出售 %s，出售间隔 %s/%s，本局到期 %s，结束补卖 %s',
                     _yes_no(self.config.auto_clean_warehouse), self.rounds_since_sell,
                     self.config.sell_interval, _yes_no(due), _yes_no(finishing))
            op = BagelSettleWarehouse(
                self.ctx, self.config.auto_clean_warehouse,
                sell_mode=SELL_MODE_WAREHOUSE,
                filter_groups=self.config.clean_filter_groups() if self.config.auto_clean_warehouse else (),
                sell_due=due or finishing,
                **extra_kwargs,
            )
        else:
            sell_items = self.config.active_sell_items if self.config.auto_clean_warehouse else {}
            log.info('贝果出售计划：仅卖本局新物品，自动出售 %s（仓库旧库存始终不卖）',
                     _yes_no(self.config.auto_clean_warehouse))
            op = BagelSettleWarehouse(
                self.ctx, self.config.auto_clean_warehouse,
                sell_mode=sell_mode,
                sell_items=sell_items,
                **extra_kwargs,
            )
        try:
            result = op.execute()
        finally:
            # 仅在产出读名结果，或已开始有效扫描且未停止/未暂停时写入；未开始扫描、暂停或进节点前手停不覆盖原分类计数。
            if current is not None and current.red_names is None and (
                op.red_names is not None
                or (
                    getattr(op, 'red_names_attempted', False) is True
                    and not is_context_stopped(self.ctx)
                    and not is_context_paused(self.ctx)
                )
            ):
                watched = getattr(self.config, 'watched_red_names', ())
                current.set_red_names(op.red_names, watched if isinstance(watched, (list, tuple)) else ())
        if is_stop(self.ctx, result.status):
            result = self.op_fail('人工结束')
        elif result.success and (result.status not in (BagelDeposit.STATUS_DONE, BagelDeposit.STATUS_EMPTY)
                                 or not isinstance(result.data, dict)):
            return self.op_fail(f'仓库结算返回未知结果：{result.status}')
        self._record_auction_settlement(op, result.success)
        if op.pre_deposit_screenshot is not None:
            self._round_settle_screenshot = op.pre_deposit_screenshot
        if not result.success:
            if op.sale_confirmed:
                self._stats.record_sale(op.sale_coins)
            return result
        data = result.data if isinstance(result.data, dict) else {}
        if 'warehouse_capacity' in data:
            self._warehouse_capacity = data['warehouse_capacity']
        if data.get('sale_completed'):
            self.rounds_since_sell = 0
            self._stats.record_sale(data.get('sale_coins'))
        elif sell_mode == SELL_MODE_WAREHOUSE and result.status == BagelSettleWarehouse.STATUS_DONE:
            self.rounds_since_sell += 1
        carried_disks = data.get('carried_s_disks', 0)
        if count_disks and type(carried_disks) is int and carried_disks > 0:
            self.disks_since_craft += carried_disks
            if self.disks_since_craft >= CRAFT_DISK_TRIGGER_COUNT:
                self._craft_pending = True
            log.info(
                '贝果自动管理迷宫存盘：本局入仓 %s 张数据存盘，累计 %s/%s%s',
                carried_disks,
                self.disks_since_craft,
                CRAFT_DISK_TRIGGER_COUNT,
                '，返回入口后执行' if self._craft_pending else '',
            )
        return result

    def _auto_craft_disk(self) -> bool:
        """读取是否开启自动管理迷宫存盘；兼容单测未配置该字段的情况。"""
        return getattr(self.config, 'auto_craft_disk', False) is True

    def _maybe_craft_disk(self) -> OperationResult | None:
        """累计入仓满 3 张数据存盘后，前往解算中心领取、合成、出售并返回主页面。"""
        if self._buy_pending:
            return None
        if not self._craft_pending and self.disks_since_craft < CRAFT_DISK_TRIGGER_COUNT:
            return None
        if not self._auto_craft_disk():
            self._craft_pending = False
            self.disks_since_craft = 0
            return None
        if is_context_stopped(self.ctx):
            return self.op_fail('人工结束')
        log.info(
            '贝果自动管理迷宫存盘：已累计入仓 %s/%s 张数据存盘，前往解算中心领取、合成和出售',
            self.disks_since_craft, CRAFT_DISK_TRIGGER_COUNT,
        )
        # 无论成功、硬币不足跳过或意外失败，均立即清零，防止下一局重复切页死循环。
        self._craft_pending = False
        self.disks_since_craft = 0
        try:
            op = BagelCraftDisk(self.ctx)
            result = op.execute()
            if op.last_screenshot is not None:
                self.last_screenshot = op.last_screenshot
                self.last_screenshot_time = op.last_screenshot_time
        except Exception as error:
            log.error('贝果自动管理迷宫存盘出现意外异常：%s', error, exc_info=True)
            return self.op_fail('人工结束') if is_context_stopped(self.ctx) else None
        if is_stop(self.ctx, result.status):
            return self.op_fail('人工结束')
        if not result.success:
            log.warning('贝果自动管理迷宫存盘失败：%s (%s)', result.status, result.data)
        elif not craft_completed(result):
            return self.op_fail(f'存盘管理返回未知结果：{result.status}')
        else:
            self.last_return_status = '已返回贝果入口'
            log.info('贝果自动管理迷宫存盘完成：%s', result.status)
        return result

    def _run_pending_craft(
        self, prefix: str | None = None, *, failed_round: bool = False,
    ) -> OperationRoundResult | None:
        """执行待触发的自动合成；未触发或成功时返回 None，失败时返回对应的失败节点结果。"""
        craft_result = self._maybe_craft_disk()
        if craft_result is None or craft_result.success:
            return None
        if craft_result.status == '人工结束':
            return self.round_fail('人工结束')
        if failed_round:
            return self._finish_failed_round(craft_result, '自动管理迷宫存盘')
        reason = f'自动管理迷宫存盘失败：{craft_result.status}'
        if prefix:
            reason = f'{prefix}；{reason}'
        return self.round_fail(reason, data=craft_result.data)

    @node_from(from_name='结算仓库')
    @operation_node(name='成功局返回入口', screenshot_before_round=False)
    def return_after_success(self) -> OperationRoundResult:
        """最后一局也返回，并记录实际到达的页面。"""
        result = self._return_to_entry()
        self._close_round()
        self.last_return_status = result.status if result.success else None
        return self.round_by_op_result(result)

    @node_from(from_name='成功局返回入口')
    @operation_node(name='判断成功局数', screenshot_before_round=False)
    def decide_success_rounds(self) -> OperationRoundResult:
        """只有正常走完并通过结算核验的局数计入上限；达到停止条件时不额外切页合成。"""
        if (
            self._success_limit_enabled()
            and self.config.max_success_rounds > 0
            and self.success_rounds >= self.config.max_success_rounds
        ):
            return self.round_success(f'已成功 {self.success_rounds} 局')
        ok, decision = self._card_decision()
        if not ok:
            return self.round_fail(decision)
        if decision != self.STATUS_CARDS_OUT and (reason := self._time_limit_reason()) is not None:
            # 现有停止条件都没触发、本来要下一局或买卡时才看时间，到点就不买了也不合成。
            log.info('贝果结束条件满足：%s，不再买卡、不再入场。', reason)
            return self.round_success(self.STATUS_TIME_LIMIT, data=reason)
        if decision == self.STATUS_CONTINUE and not self.ctx.run_context.is_context_stop:
            craft_failure = self._run_pending_craft()
            if craft_failure is not None:
                return craft_failure
        return self.round_success(decision)

    def _save_limit_image(self):
        """只在达到上限的当次保留退出或清理前的画面。"""
        if is_context_stopped(self.ctx) or self._defeat_limit_subject() is None or self.last_screenshot is None:
            return None
        if getattr(self, 'failure_image', None) is not None:
            return self.failure_image
        self.failure_image = screenshot.save_screenshot(self.ctx, self.last_screenshot, 'BagelApp')
        return self.failure_image

    @node_from(from_name='识别出生点', success=False, status=BagelOperation.STATUS_DEFEATED)
    @node_from(from_name='识别出生点', success=False, status=BagelOperation.STATUS_ROUND_FAILED)
    @node_from(from_name='识别出生点', success=False, status=ZApplication.STATUS_TIMEOUT)
    @node_from(from_name='执行局内流程', success=False, status=BagelOperation.STATUS_ROUND_FAILED)
    @node_from(from_name='执行局内流程', success=False, status=ZApplication.STATUS_TIMEOUT)
    @node_from(from_name='执行局内流程', success=False, status=BagelOperation.STATUS_CONTAINER_FAILED)
    @node_from(from_name='执行局内流程', success=False, status=BagelOperation.STATUS_DEFEATED)
    @node_from(from_name='正常局退出', success=False, status=BagelOperation.STATUS_DEFEATED)
    @operation_node(name='失败局退出', screenshot_before_round=False)
    def exit_after_defeat(self) -> OperationRoundResult:
        """记住原始失败，释放输入并从新画面选择退出和结算路径。"""
        previous = self._previous_round_result
        self.failure_reason = (
            f'{previous.status}：{previous.data}' if previous is not None and previous.data
            else previous.status if previous is not None else '局内失败'
        )
        self._round_failure = (
            previous.status if previous is not None else '局内失败', self.failure_reason[:FAIL_REASON_MAX],
        )
        release_flow_inputs(self.ctx)
        if is_stop(self.ctx, previous.status if previous is not None else None):
            return self.round_fail('人工结束')
        self.consecutive_failures += 1
        self._stats.set_outcome(stats.OUTCOME_FAILED)
        self._record_round_income(read_hud=False)
        path = self._round_failure_image or self._save_limit_image()
        self.failure_history.append({
            'stage': '局内',
            'reason': self.failure_reason,
            'screenshot': str(path) if path is not None else '',
            'consecutive_failures': self.consecutive_failures,
            'route': str(self._round_route.ref) if self._round_route is not None else None,
        })
        write = log.info if self._round_failure[0] == BagelOperation.STATUS_DEFEATED else log.warning
        write('本局失败：%s。正在退出并结算，本局不计成功。%s。', self.failure_reason, self._failure_progress())
        return self._finish_failed_round(self._exit_to_warehouse(), '退出')

    def _finish_failed_round(self, result: OperationResult, phase: str) -> OperationRoundResult:
        """收尾失败同时报告原始原因，不能继续返回或开局。"""
        if is_stop(self.ctx, result.status):
            return self.round_fail('人工结束')
        if not result.success:
            return self.round_fail(
                f'本局失败：{self.failure_reason}；{phase}失败：{result.status}',
                data=result.data,
            )
        return self.round_by_op_result(result)

    @node_from(from_name='失败局退出')
    @operation_node(name='失败局结算仓库', screenshot_before_round=False)
    def settle_after_defeat(self) -> OperationRoundResult:
        """失败局同样入仓清理；清理失败则保留其错误，不改口成撤离失败。"""
        result = self._settle_warehouse()
        if is_stop(self.ctx, result.status):
            return self.round_fail('人工结束')
        if result.success:
            if self._defeat_limit_subject() is None and self._round_room is not None:
                failure = self._read_card_stock(result)
                if failure is not None:
                    return failure
            self.defeat_rounds += 1
            if self.config.sell_mode == SELL_MODE_WAREHOUSE:
                log.info('贝果失败局结算：第 %s 次入场，%s；累计失败 %s 局，出售间隔 %s/%s',
                         self.attempts, result.status, self.defeat_rounds,
                         self.rounds_since_sell, self.config.sell_interval)
            else:
                log.info('贝果失败局结算：第 %s 次入场，%s；累计失败 %s 局',
                         self.attempts, result.status, self.defeat_rounds)
        return self._finish_failed_round(result, '入仓或清理')

    def _defeat_limit_subject(self) -> str | None:
        """连续失败达到上限时返回说明，否则返回 None。不分路线和出生点。"""
        if self.consecutive_failures >= self.config.max_consecutive_failures:
            return f'连续失败 {self.consecutive_failures} 局'
        return None

    @node_from(from_name='失败局结算仓库')
    @operation_node(name='判断连续失败次数', screenshot_before_round=False)
    def decide_defeat_rounds(self) -> OperationRoundResult:
        """结算后决定是否再开：连续失败达到上限就停止。"""
        limit = self.config.max_consecutive_failures
        subject = self._defeat_limit_subject()
        if subject is None:
            ok, decision = self._card_decision()
            if not ok:
                self._close_round()
                return self.round_fail(f'{decision}；最后一局失败：{self.failure_reason}')
            if decision != self.STATUS_CONTINUE:
                if decision == self.STATUS_BUY_CARDS:
                    # 买完仍按失败重开入场，沿用失败局的重试记录。
                    self.failure_retry_pending = True
                    # 与成功局一致：先从结算仓库返回入口，买卡从主页面或大世界出发。
                    # 返回入口会处理撤离奖励提示和落点等待，买卡操作不处理这些。
                    returned = self._return_to_entry()
                    self._close_round()
                    if not returned.success:
                        return self._finish_failed_round(returned, '返回入口')
                    reason = self._time_limit_reason()
                    if reason is not None:
                        log.info('贝果结束条件满足：%s，不再买卡、不再入场。', reason)
                        return self.round_success(self.STATUS_TIME_LIMIT, data=reason)
                    return self.round_success(self.STATUS_BUY_CARDS)
                self._close_round()
                return self.round_success(self.STATUS_CARDS_OUT)
            self.failure_retry_pending = True
            return self.round_success('继续入场')
        self._close_round()
        self.failure_image = (self.failure_history[-1]['screenshot'] or None) if self.failure_history else None
        return self.round_fail(
            f'{subject}，达到上限 {limit}，已完成仓库结算，停止自动重开；'
            f'最后一局失败：{self.failure_reason}',
        )

    @node_from(from_name='零携带入场', status=STATUS_TIME_LIMIT)
    @node_from(from_name='自动购买房卡', status=STATUS_TIME_LIMIT, ignore_status=False)
    @node_from(from_name='局外失败复位重开', status=STATUS_TIME_LIMIT, ignore_status=False)
    @node_from(from_name='判断成功局数', status=STATUS_TIME_LIMIT)
    @node_from(from_name='返回入口', status=STATUS_TIME_LIMIT)
    @node_from(from_name='判断连续失败次数', status=STATUS_TIME_LIMIT)
    @node_from(from_name='没有门禁卡退出', status=STATUS_TIME_LIMIT)
    @node_from(from_name='门禁卡用完结束', status=STATUS_TIME_LIMIT)
    @operation_node(name='结束时间到', screenshot_before_round=False)
    def finish_time_limit(self) -> OperationRoundResult:
        """到点后正常结束任务；本局的入仓已经在结算仓库做完，这里只收尾。

        没有出边：返回成功后应用就以这个原因结束，不会再进下一局。
        """
        previous = self._previous_round_result
        reason = str(previous.data) if previous is not None and previous.data else self.STATUS_TIME_LIMIT
        plan = self._time_limit_plan
        if plan is not None:
            self._time_limit_stop_note = plan.stop_text
        log.info(
            '贝果结束条件满足：%s。任务正常结束：入场 %s 次，成功 %s 局，失败 %s 局。',
            reason, self.attempts, self.success_rounds, self.defeat_rounds,
        )
        return self.round_success(reason)
