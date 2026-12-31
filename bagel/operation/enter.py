from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

import cv2
from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils import str_utils
from one_dragon.utils.i18_utils import gt
from zzz_od.operation.back_to_normal_world import BackToNormalWorld
from zzz_od.operation.transport import Transport

from ..defs import (
    DEFAULT_DIFFICULTY,
    DEFAULT_SELL_MODE,
    DIFFICULTY_HAZARD,
    DIFFICULTY_RECOMMENDED_VALUES,
    MAP_JANUS,
    RECOMMENDED_VALUE,
    SELECT_PAGE_MAPS,
    SELL_MODE_SAFE,
)
from ..route.route_recorder import is_foreground
from ..vision.screen import (
    complete_containers,
    entry_warning,
    parse_capacity_pair,
    read_area,
    read_coin_value,
    read_containers,
    read_entry_warning_text,
    warehouse_sale_state,
    zero_containers,
)
from .check_keycard import BagelCheckKeycard, KeycardStock
from .claim_auction_coin import BagelClaimAuctionCoin, in_auction_lobby
from .clear_loadout import LOADOUT_CENTERS, BagelClearLoadout
from .go_back import BagelReturn
from .open_compendium import BagelOpenCompendium, count_compendium_tabs
from .operation import (
    BagelOperation,
    BagelOutOfRaidRetryableFailure,
    execute_foreign_operation,
    is_context_paused,
    is_context_stopped,
    is_non_retryable_status,
    is_stop,
)
from .settle import BagelSettleWarehouse
from .store_carried import read_carried_backpack
from .transfer import carried_slot_state
from .wait_warehouse import BagelWaitWarehouse
from .world_recovery import BagelWorldRecovery, Scene

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence

    from cv2.typing import MatLike
    from one_dragon.base.operation.operation_base import OperationResult
    from one_dragon.base.operation.operation_round_result import OperationRoundResult
    from zzz_od.context.zzz_context import ZContext

#: 入场点击后的补点时机；慢机弹窗出现或关闭可能晚于该时间，补点只做一次。
_ENTRY_RECLICK_SECONDS: float = 3
#: 同一入场提示点击后仍未消失、零投资点击后投资页仍未消失的等待上限。
_ENTRY_DIALOG_TIMEOUT_SECONDS: float = 15
_AUCTION_RECOVERY_SECONDS: float = 8


class BagelEnter(BagelOperation):
    """从已知安全画面进入贝果，核实地图、难度、携带和零投资。

    两种模式都要求零携带。3.4 起门禁卡留在仓库里局内即可使用，开房卡不再把卡放进安全箱；
    ``check_card_stock`` 为真时，入场前从备战进仓库读邦邦卡包里各已选房间的卡张数。
    """

    STATUS_NEED_STOCK_CHECK: str = '需要核对房卡库存'
    STATUS_RECOVER_AUCTION: str = '每日领币未完成，尝试返回贝果主页面'
    STATUS_TIME_LIMIT: str = '已到结束时间'
    STATUS_IN_PROGRESS: str = '贝果调查进行中，本次任务已停止，请先手动处理原调查'

    def __init__(
        self, ctx: ZContext, *, allow_clear_loadout: bool = False,
        allow_world_recovery: bool = False, prepare_shortcut_entry: bool = False,
        recovery_auto_clean: bool = False,
        recovery_sell_mode: str = DEFAULT_SELL_MODE,
        recovery_filter_groups: tuple[tuple[str, ...], ...] | None = None,
        difficulty: str = DEFAULT_DIFFICULTY, map_name: str = MAP_JANUS,
        check_card_stock: bool = False, card_rooms: Sequence[tuple[str, str]] = (),
        card_rooms_by_map: Sequence[tuple[str, Sequence[tuple[str, str]]]] = (),
        card_reserve: int = 0,
        card_unavailable: Collection[str] = (), card_need_groups: Sequence[Collection[str]] = (),
        card_buy_pending: Mapping[str, int] | None = None,
        claim_daily_auction_coin: bool = False,
        stop_after_stock: bool = False,
        deadline_check: Callable[[], str | None] | None = None,
    ) -> None:
        """正式应用首次入场允许清空并重建快捷手册入口；独立工具默认复用现有贝果页。

        Args:
            recovery_auto_clean, recovery_sell_mode, recovery_filter_groups: 兼容旧调用，启动恢复一律只转存。
            map_name: 选图页要选择的入口名称（单张地图或「拉力调查模式」）。
            check_card_stock: 是否在入场前核对已选房间门禁卡的持有张数；不核对时只做零携带。
            card_rooms: 单图开房卡已选房间 ``(标识, 显示名称)``，按房间清单顺序。
            card_rooms_by_map: 按真实地图分组的已选房间 ``[(地图名, ((标识, 显示名称), ...)), ...]``；
                拉力模式等选图页入口与卡包地图页签不同名时传入。为空时沿用 ``(map_name, card_rooms)``。
            card_reserve: 保留张数；持有张数不多于它就按没有可用的卡处理。全部房间都没有可用的卡时不入场。
            card_unavailable: 照常读张数、但不算作可用的房间。
            card_need_groups: 各出生点能去的房间；某组都没有可用的卡时不入场，由调用方先买卡。
            card_buy_pending: 待核验的房间 -> 预期总库存（购前张数加计划增量）。
            stop_after_stock: 核对库存后停在备战，由应用决定是否合成和入场。
            deadline_check: 点击「前往空洞」前复核是否已到结束时间的回调；返回非空原因时停在备战。
            claim_daily_auction_coin: 首次来到贝果计划-主页面时是否先进入拍卖大亨领取每日竞拍硬币。
        """
        timeout = 660 if allow_clear_loadout else 240
        if check_card_stock:
            timeout += 120
        if claim_daily_auction_coin:
            timeout += BagelClaimAuctionCoin.TIMEOUT_SECONDS + _AUCTION_RECOVERY_SECONDS
        super().__init__(ctx, op_name='贝果-入场', timeout_seconds=timeout)
        self.claim_daily_auction_coin: bool = claim_daily_auction_coin
        self.auction_coin_claimed: bool = False
        self.card_rooms: tuple[tuple[str, str], ...] = tuple(card_rooms)
        self.card_rooms_by_map: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = tuple(
            (group_map, tuple(group_rooms))
            for group_map, group_rooms in card_rooms_by_map
            if group_rooms
        )
        self.card_reserve: int = card_reserve
        self.card_unavailable: frozenset[str] = frozenset(card_unavailable)
        self.card_need_groups: tuple[frozenset[str], ...] = tuple(frozenset(group) for group in card_need_groups)
        self.card_buy_pending: dict[str, int] = dict(card_buy_pending) if card_buy_pending else {}
        self.check_card_stock: bool = check_card_stock
        self.stop_after_stock = stop_after_stock
        self.deadline_check: Callable[[], str | None] | None = deadline_check
        self.card_stock: KeycardStock | None = None
        """本次入场核对到的各房间门禁卡张数；没核对或一个房间都没读到为 None。"""
        self.stock_checked: bool = False
        """本次入场是否已核对过库存；只核对一次。"""
        self.difficulty: str = difficulty
        self.map_name: str = map_name
        self.target_recommended_value: str = DIFFICULTY_RECOMMENDED_VALUES.get(difficulty, RECOMMENDED_VALUE)
        """目标难度的推荐价值；三张地图共用同一张表。"""
        self.need_investment: bool = (self.difficulty == DIFFICULTY_HAZARD)
        self.allow_clear_loadout: bool = allow_clear_loadout
        self.allow_world_recovery: bool = allow_world_recovery
        self.prepare_shortcut_entry: bool = prepare_shortcut_entry
        self.world_recovery_attempted: bool = False
        self.clear_attempted: bool = False
        self.loadout_misses: int = 0
        self._loadout_read_timed_out: bool = False
        self._stock_retry_failure: BagelOutOfRaidRetryableFailure | None = None
        self.zero_checked: bool = False
        self.confirmed_warnings: set[str] = set()
        self.investment_confirmed: bool = False
        self.investment_retries: int = 0
        self._investment_clicked_at: float = 0
        self._entry_clicked_at: float = 0
        self._entry_reclicked: bool = False
        self._pending_warning: str | None = None
        self._warning_started_at: float = 0
        self._warning_reclicked: bool = False
        self._resume_check: bool = False
        self._pause_epoch: int = 0
        self._capture_epoch: int = 0
        self._discarded_until: float = -1

    def handle_init(self) -> None:
        """重复运行时清除上一局的确认状态。"""
        super().handle_init()
        self.world_recovery_attempted = False
        self.zero_checked = False
        self.confirmed_warnings.clear()
        self.investment_confirmed = False
        self.investment_retries = 0
        self._investment_clicked_at = 0
        self._entry_clicked_at = 0
        self._entry_reclicked = False
        self.clear_attempted = False
        self.loadout_misses = 0
        self._loadout_read_timed_out = False
        self._stock_retry_failure = None
        self._pending_warning = None
        self._warning_started_at = 0
        self._warning_reclicked = False
        self._resume_check = False
        self._pause_epoch = self._capture_epoch = 0
        self._discarded_until = -1
        self.card_stock = None
        self.stock_checked = False
        self.auction_coin_claimed = False

    def out_of_raid_retry_failure(
        self, result: OperationResult,
    ) -> BagelOutOfRaidRetryableFailure | None:
        """严格按白名单识别可复位重开的局外失败；未知失败、非零携带、清空途中与入场加载超时一律拒绝。"""
        if (result.success
                or self.zero_checked
                or is_context_stopped(self.ctx)
                or is_non_retryable_status(result.status)):
            return None
        node = self._current_node.cn if self._current_node is not None else None
        status = result.status or ''
        if node is None or not status:
            return None
        if node == '打开贝果主页面':
            if not self.world_recovery_attempted and status == self.STATUS_TIMEOUT:
                return BagelOutOfRaidRetryableFailure('进大厅入口', status, allow_normal_world=True)
            return None
        if node == '传送录像店':
            if status == self.STATUS_TIMEOUT:
                return BagelOutOfRaidRetryableFailure('传送入口', status, allow_normal_world=True)
            return None
        if node == '从快捷手册进入贝果':
            if status == self.STATUS_TIMEOUT or BagelOpenCompendium.is_retryable_ui_failure(status):
                return BagelOutOfRaidRetryableFailure('快捷手册入口', status, allow_normal_world=True)
            return None
        if node == '打开贝果选图':
            if status in (self.STATUS_TIMEOUT, '请从贝果计划-主页面开始', '未找到 前往空洞', '点击失败 前往空洞'):
                return BagelOutOfRaidRetryableFailure('打开选图', status, allow_normal_world=True)
            return None
        if node == '备战返回选图':
            if status in (self.STATUS_TIMEOUT, '等待备战返回选图', '未找到 返回', '点击失败 返回'):
                return BagelOutOfRaidRetryableFailure('选图备战', status, allow_normal_world=False)
            return None
        if node in ('选择地图', '选择难度'):
            target = self.map_name if node == '选择地图' else self.difficulty
            if status in (self.STATUS_TIMEOUT, f'未找到 {target}', f'点击失败 {target}'):
                return BagelOutOfRaidRetryableFailure('选图备战', status, allow_normal_world=False)
            return None
        if node == '打开备战':
            if status in (self.STATUS_TIMEOUT, '未找到 前往备战', '点击失败 前往备战'):
                return BagelOutOfRaidRetryableFailure('选图备战', status, allow_normal_world=False)
            return None
        if node == '核对零携带':
            if (not self.zero_checked and not self.node_clicked
                    and ((self._loadout_read_timed_out and status.startswith('无法完整识别携带，'))
                         or status in (self.STATUS_TIMEOUT, '未识别备战页', '未找到 前往空洞'))):
                return BagelOutOfRaidRetryableFailure('备战核对携带', status, allow_normal_world=False)
            return None
        if node == '核对房卡库存':
            if not self.card_buy_pending and self._stock_retry_failure is not None:
                return self._stock_retry_failure
            return None
        return None

    def _map_state(self) -> str:
        """读选图页：``ok`` 地图与难度都对，``wrong`` 明确选错，``unknown`` 读数不明。"""
        selected = read_area(self.ctx, self.last_screenshot, '贝果-选图', '选中地图')
        value = read_coin_value(self.ctx, self.last_screenshot, '贝果-选图', '推荐价值')
        expected = self.target_recommended_value
        if selected == self.map_name and value == expected:
            return 'ok'
        if selected in SELECT_PAGE_MAPS and selected != self.map_name:
            return 'wrong'
        if selected == self.map_name and value.isdecimal() and value != expected:
            return 'wrong'
        return 'unknown'

    def screenshot(self) -> MatLike | None:
        """截屏或后续识别跨过暂停时，连同缓存中同一时间戳的画面一起作废。"""
        self._capture_epoch = self._pause_epoch
        frame = super().screenshot()
        if self._capture_epoch != self._pause_epoch:
            self._discarded_until = max(self._discarded_until, self.last_screenshot_time)
        return frame

    def _invalidate_entry(self) -> None:
        self._pause_epoch += 1
        self._discarded_until = max(self._discarded_until, self.last_screenshot_time)
        self._resume_check = True
        self.zero_checked = False

    def handle_pause(self) -> None:
        self._invalidate_entry()
        super().handle_pause()

    def handle_resume(self) -> None:
        """快速恢复时宿主可能跳过暂停回调，仍要重新核对携带和难度。"""
        self._invalidate_entry()
        super().handle_resume()

    def _interrupted_frame(self) -> bool:
        return self._capture_epoch != self._pause_epoch or self.last_screenshot_time <= self._discarded_until

    def _at_compendium(self) -> bool:
        """无颜色过滤识别快捷手册页签，兼容亮黄页签环境。"""
        area = self.ctx.screen_loader.get_area('快捷手册', 'TAB列表')
        if area is None:
            return False
        matches = self.ctx.ocr_service.get_ocr_result_list(
            image=self.last_screenshot, rect=area.rect,
        )
        return count_compendium_tabs(matches) >= 2

    def _ordinary_warehouse(self) -> str | None:
        """普通仓库是其他应用的局部画面，按标题限定识别。"""
        for screen_name, area_name in (
            ('仓库-材料道具', '标题-材料道具'),
            ('仓库-音擎仓库', '标题-音擎仓库'),
            ('仓库-驱动仓库', '标题-驱动仓库'),
        ):
            area = self.ctx.screen_loader.get_area(screen_name, area_name)
            if area is None:
                continue
            title = read_area(self.ctx, self.last_screenshot, screen_name, area_name)
            if area.text in title:
                return screen_name
        return None

    @operation_node(name='恢复启动贝果局', is_start_node=True, timeout_seconds=150)
    def recover_start(self) -> OperationRoundResult:
        """只在首次入场检查遗留局。对局中直接暂离，已结束的调查才可进入结算仓库。"""
        if not self.allow_clear_loadout:
            return self.round_success()
        if self.last_screenshot is None:
            return self.round_retry('等待启动画面', wait=0.5)
        recovery = BagelWorldRecovery(self.ctx)
        scene = recovery.identify(self.last_screenshot)
        if scene in (Scene.UNKNOWN, Scene.PANEL) and self._has('玩法引导标题', '贝果-局内'):
            return self._close_entry_guide()
        if scene in (Scene.HUD, Scene.PANEL, Scene.PAUSE, Scene.KEEP, Scene.LOSS, Scene.BLOCKED):
            result = recovery.execute()
            self.last_screenshot = recovery.last_screenshot
            self.last_screenshot_time = recovery.last_screenshot_time
            if is_stop(self.ctx, result.status):
                return self.round_fail('人工结束')
            if not result.success:
                return self.round_by_op_result(result)
            if result.status != '已返回大世界' or result.data is not None:
                return self.round_fail(f'启动暂离返回未知落点：{result.status}')
            # 入场节点返回成功会接着选图、开局，必须在这里结束本次任务。
            return self.round_fail('已返回大世界，贝果任务已停止，请先手动处理原调查')
        if scene == Scene.HUB and self._hub_in_progress():
            return self.round_fail(self.STATUS_IN_PROGRESS)
        if scene == Scene.REWARD:
            return self.round_fail('无法核对撤离奖励与仓库空位，停止并保留现场，请手动处理')
        if scene in (Scene.RESULT, Scene.COIN, Scene.MATERIAL):
            if scene == Scene.RESULT:
                error = self._click_guarded_text(self.last_screenshot, '贝果-结算', '继续', self._check_start_click)
                if error is not None:
                    return error
            waiter = BagelWaitWarehouse(self.ctx)
            waiter.need_check_game_win = False
            result = waiter.execute()
            if is_stop(self.ctx, result.status):
                return self.round_fail('人工结束')
            if result.success and (result.status != '已到结算仓库' or result.data is not None):
                return self.round_fail(f'启动结算返回未知结果：{result.status}')
            return self.round_by_op_result(result)
        if scene == Scene.UNKNOWN and (
            self._has('按键-普通攻击', '战斗画面') or self._has('按钮-退出战斗', '战斗-菜单')
        ):
            return self.round_fail('当前战斗画面不能确认为贝果，停止并保留现场')
        return self.round_success()

    @staticmethod
    def _valid_battle_timer(timer: str) -> bool:
        """七段计时的冒号可能被识别为数字 1。"""
        return re.fullmatch(r'\d{1,2}[:：1]\d{2}(?:[.:：]\d{1,2})?', timer.replace(' ', '')) is not None

    def _hub_in_progress(self) -> bool:
        """暂离后主页面按钮仍写着「前往空洞」，下方多了黄色「进行中」标签。"""
        text = read_area(self.ctx, self.last_screenshot, '贝果计划-主页面', '前往空洞')
        if '进行中' in str_utils.remove_whitespace(text):
            return True
        # 1080p 的标签底色在此区域约占 1450 像素，普通入口无底色。漏字时也不能点入原调查。
        badge = self.last_screenshot[912:945, 1380:1480]
        yellow = cv2.inRange(cv2.cvtColor(badge, cv2.COLOR_RGB2HSV), (12, 60, 130), (38, 255, 255))
        return cv2.countNonZero(yellow) >= 700

    def _check_start_click(self) -> OperationRoundResult | None:
        """文字定位期间暂停、过期或失焦时，不再操作旧画面。"""
        hwnd = self.ctx.controller.game_win.get_hwnd()
        if self._input_timed_out():
            return self.round_fail('贝果入口已超时，停止并保留现场')
        if hwnd is None or not is_foreground(hwnd) or is_context_stopped(self.ctx):
            return self.round_fail('贝果入口已停止或失去焦点，停止并保留现场')
        if is_context_paused(self.ctx) or self._interrupted_frame():
            return self.round_wait('暂停后重新识别贝果入口', wait=0.2)
        if not 0 <= time.time() - self.last_screenshot_time <= 2:
            return self.round_fail('贝果入口画面已过期或失去焦点，停止并保留现场')
        return None

    @node_from(from_name='恢复启动贝果局')
    @operation_node(name='处理启动仓库')
    def handle_starting_warehouse(self) -> OperationRoundResult:
        """首次启动恢复仓库遗留物，包括上次清空途中停下的备战仓库。"""
        sale_state = warehouse_sale_state(self.ctx, self.last_screenshot)
        if sale_state is not None:
            return self.round_fail(f'检测到仓库出售状态（{sale_state}），停止并保留现场')
        if not self._has('放入仓库', '贝果-仓库'):
            return self.round_success()
        if not self.allow_clear_loadout:
            return self.round_fail('本次入场不允许转存遗留的携带物')
        if (read_carried_backpack(self.ctx, self.last_screenshot) is None
                or parse_capacity_pair(read_area(self.ctx, self.last_screenshot, '贝果-仓库', '仓库数量')) is None):
            return self.round_retry('无法核对启动仓库数量', wait=0.5)
        settlement = self._has('返回研究站', '贝果-仓库')
        epoch = self._capture_epoch
        if self._interrupted_frame():
            return self.round_wait('暂停后重新核对启动仓库', wait=0.2)
        # 启动前的物资不属于本次刷取，不能用批量出售腾位或跳过独立奖励的容量检查。
        stored = BagelSettleWarehouse(
            self.ctx, False, sell_mode=SELL_MODE_SAFE, starting=True, starting_settlement=settlement,
        ).execute()
        if is_stop(self.ctx, stored.status):
            return self.round_fail('人工结束')
        if stored.success and (stored.status not in ('已入仓并清空安全箱', '安全箱已空')
                               or not isinstance(stored.data, dict)):
            return self.round_fail(f'启动仓库结算返回未知结果：{stored.status}')
        self.screenshot()
        if not stored.success:
            return self.round_by_op_result(stored)
        if not settlement:
            return self.round_success('启动仓库返回')
        reserved = (stored.data or {}).get('reward_reserve', 0)

        def can_return(stamp: float, reward: bool) -> bool:
            hwnd = self.ctx.controller.game_win.get_hwnd()
            return (hwnd is not None and is_foreground(hwnd) and not is_context_stopped(self.ctx)
                    and not is_context_paused(self.ctx) and not self._input_timed_out() and epoch == self._pause_epoch
                    and stamp > self.last_screenshot_time and 0 <= time.time() - stamp <= 2
                    and (not reward or reserved > 0))

        result = BagelReturn(self.ctx, startup_check=can_return).execute()
        if is_stop(self.ctx, result.status):
            return self.round_fail('人工结束')
        if result.success and (result.status not in ('已返回贝果入口', '已返回大世界') or result.data is not None):
            return self.round_fail(f'启动仓库返回未知落点：{result.status}')
        self.screenshot()
        return self.round_by_op_result(result)

    @node_from(from_name='处理启动仓库', status='启动仓库返回')
    @operation_node(name='返回启动仓库上一页', timeout_seconds=20)
    def leave_starting_warehouse(self) -> OperationRoundResult:
        """已转存的非结算仓库回上一页，重新识别后再执行选图核验。"""
        sale_state = warehouse_sale_state(self.ctx, self.last_screenshot)
        if sale_state is not None:
            return self.round_fail(f'检测到仓库出售状态（{sale_state}），停止并保留现场')
        if self._has('预设组合', '贝果-备战'):
            return self.round_success()
        if self._at_main_page():
            return self.round_success()
        if self.node_clicked:
            return self.round_retry('等待仓库返回备战或主页面', wait=0.5)
        if not self._has('放入仓库', '贝果-仓库'):
            return self.round_retry('未识别可返回的启动仓库', wait=0.5)
        result = self.round_by_click_area('菜单', '返回')
        if result.is_success:
            self.node_clicked = True
            return self.round_wait('已点击启动仓库返回', wait=0.5)
        return result

    @node_from(from_name='处理启动仓库')
    @node_from(from_name='返回启动仓库上一页')
    @operation_node(name='打开贝果主页面', timeout_seconds=120)
    def open_hub(self) -> OperationRoundResult:
        """首次重建快捷手册入口；后续各局复用已打开的贝果页面。"""
        at_prepare = self._has('预设组合', '贝果-备战')
        at_map = self._has('前往备战', '贝果-选图')
        at_main = self._at_main_page()
        if at_main and self._hub_in_progress():
            return self.round_fail(self.STATUS_IN_PROGRESS)
        if not self.prepare_shortcut_entry:
            if at_prepare:
                return self.round_success('已在备战')
            if at_map or at_main:
                return self.round_success()
        at_dialog = all(self._has(name, '贝果计划-主页面') for name in ('对话人', '出发对话'))
        # 首次启动要重新传送；停在贝果页面时先自行点返回退出，避免通用返回把右上角图标误判为小地图。
        if at_prepare or at_map or at_main:
            result = self.round_by_click_area('菜单', '返回')
            if not result.is_success:
                return result
            return self.round_wait('退出贝果页面以准备快捷手册入口', wait=0.8)
        if self._has('标题', '贝果计划-主页面') and not self._has('投资风险提示', '贝果-入场确认'):
            # 主页面标题已出、「前往空洞」还没出来，是加载中，不能当成不支持的画面。
            return self.round_wait('等待主页面加载完整', wait=0.5)
        current = self.check_and_update_current_screen(self.last_screenshot)
        if current is None:
            current = self._ordinary_warehouse()
        if current is None and self._at_compendium():
            current = '快捷手册'
        # 现有贝果页面无法确定入场前位置，因此首次启动必须重新传送。
        allowed = at_dialog or current in {
            '大世界-普通', '大世界-勘域',
            '菜单', '菜单-更多功能', '快捷手册', '仓库-材料道具',
            '仓库-驱动仓库', '仓库-音擎仓库', '地图',
        } or (current is not None and current.startswith('快捷手册-'))
        if not allowed:
            if (
                self.allow_world_recovery and not self.world_recovery_attempted
                and current is None
                and not self._has('按键-普通攻击', '战斗画面')
            ):
                self.world_recovery_attempted = True
                operation = BackToNormalWorld(self.ctx)
                operation.timeout_seconds = min(30, max(0, self.timeout_seconds - self.operation_usage_time))
                result = execute_foreign_operation(operation)
                if not result.success:
                    return self.round_by_op_result(result)
                return self.round_wait('已返回大世界，重新检查贝果入场', wait=0.5)
            return self.round_fail(f'当前画面 {current or "未知"} 不支持自动进入贝果，已留现场')
        if current in {'仓库-材料道具', '仓库-音擎仓库', '仓库-驱动仓库'}:
            self.ctx.screen_loader.update_current_screen_name(current)
        return self.round_success('需要快捷手册入口')

    @node_from(from_name='打开贝果主页面', status='需要快捷手册入口')
    @operation_node(name='传送录像店', screenshot_before_round=False)
    def transport_for_shortcut(self) -> OperationRoundResult:
        """传送到「录像店－房间」，下一节点再打开快捷手册。"""
        operation = Transport(self.ctx, '录像店', '房间')
        operation.timeout_seconds = min(120, max(0, self.timeout_seconds - self.operation_usage_time))
        return self.round_by_op_result(execute_foreign_operation(operation))

    @node_from(from_name='传送录像店')
    @operation_node(name='从快捷手册进入贝果', screenshot_before_round=False)
    def enter_by_compendium(self) -> OperationRoundResult:
        """传送成功后才打开快捷手册，完整识别主页面后继续。"""
        operation = BagelOpenCompendium(self.ctx)
        operation.reset_stage = '快捷手册入口'
        operation.timeout_seconds = min(90, max(0, self.timeout_seconds - self.operation_usage_time))
        result = operation.execute()
        if is_stop(self.ctx, result.status):
            return self.round_fail('人工结束')
        if not result.success:
            return self.round_by_op_result(result)
        if result.status == self.STATUS_RESET_REQUIRED and isinstance(result.data, BagelOutOfRaidRetryableFailure):
            return self.round_ui_failure(result.data.reason)
        if result.status != '已到贝果入口' or result.data is not None:
            return self.round_fail(f'快捷手册返回未知结果：{result.status}')
        return self.round_success(result.status)

    @node_from(from_name='从快捷手册进入贝果', status='已到贝果入口')
    @node_from(from_name='打开贝果主页面')
    @operation_node(name='领取每日竞拍硬币', screenshot_before_round=False)
    def claim_daily_auction_coin_step(self) -> OperationRoundResult:
        """每日首次进入贝果主页面时，进拍卖大亨领取每日竞拍硬币后返回主页面。"""
        if not self.claim_daily_auction_coin or self.auction_coin_claimed:
            return self.round_success()
        self.screenshot()
        if not self._at_main_page():
            return self.round_success()
        if self._hub_in_progress():
            return self.round_fail(self.STATUS_IN_PROGRESS)
        result = BagelClaimAuctionCoin(self.ctx).execute()
        if is_stop(self.ctx, result.status):
            return self.round_fail('人工结束')
        if result.success:
            if result.status not in (
                BagelClaimAuctionCoin.STATUS_CLAIMED, BagelClaimAuctionCoin.STATUS_ALREADY_CLAIMED,
                BagelClaimAuctionCoin.STATUS_SKIPPED,
            ) or result.data is not None:
                return self.round_fail(f'领币返回未知结果：{result.status}')
            self.auction_coin_claimed = result.status in (
                BagelClaimAuctionCoin.STATUS_CLAIMED, BagelClaimAuctionCoin.STATUS_ALREADY_CLAIMED,
            )
            return self.round_success(result.status)
        if result.status not in (
            self.STATUS_TIMEOUT, '未识别贝果计划-主页面', '当前在贝果选图页，不在贝果计划-主页面',
            '多次点击竞拍硬币确认按钮后弹窗仍未关闭',
        ):
            return self.round_by_op_result(result)
        return self.round_fail(self.STATUS_RECOVER_AUCTION, data=result.status)

    @node_from(from_name='领取每日竞拍硬币', success=False, status=STATUS_RECOVER_AUCTION)
    @operation_node(name='领币异常返回主页面', timeout_seconds=_AUCTION_RECOVERY_SECONDS)
    def recover_auction(self) -> OperationRoundResult:
        """领币失败后只从已知大厅返回，不在未知页面或弹窗上发送输入。"""
        if self._at_main_page():
            return self.round_success('已返回贝果主页面，跳过本次领币')
        if not self.node_clicked and in_auction_lobby(self):
            result = self.round_by_click_area('贝果-拍卖大亨', '返回', pre_delay=0.15)
            if not result.is_success:
                return result
            self.node_clicked = True
        return self.round_wait('等待返回贝果主页面', wait=0.5)

    @node_from(from_name='领取每日竞拍硬币')
    @node_from(from_name='领币异常返回主页面')
    @operation_node(name='打开贝果选图', timeout_seconds=20)
    def open_map(self) -> OperationRoundResult:
        """只接受主页面或选图页，不从未知备战直接进局。"""
        if self._has('前往备战', '贝果-选图'):
            return self.round_success()
        if not self._at_main_page():
            return self.round_retry('请从贝果计划-主页面开始', wait=1)
        if self._hub_in_progress():
            return self.round_fail(self.STATUS_IN_PROGRESS)
        if not self.node_clicked:
            error = self._click_guarded_text(self.last_screenshot, '贝果计划-主页面', '前往空洞', self._check_start_click)
            if error is not None:
                return error
        return self.round_wait('等待进入贝果选图', wait=1)

    @node_from(from_name='打开贝果主页面', status='已在备战')
    @node_from(from_name='核对零携带', status='重新核对选图')
    @node_from(from_name='打开备战', status='重新核对选图')
    @operation_node(name='备战返回选图', timeout_seconds=15)
    def return_to_map(self) -> OperationRoundResult:
        """直接从备战启动时先返回选图，不能沿用未经核对的地图和难度。"""
        if self._has('前往备战', '贝果-选图'):
            return self.round_success()
        if not self._has('预设组合', '贝果-备战'):
            return self.round_retry('等待备战返回选图', wait=0.5)
        return self.round_by_find_and_click_area(
            self.last_screenshot, '菜单', '返回',
            until_find_all=[('贝果-选图', '前往备战')], success_wait=1, retry_wait=0.5,
        )

    @node_from(from_name='备战返回选图')
    @node_from(from_name='打开贝果选图')
    @operation_node(name='选择地图', timeout_seconds=15)
    def choose_map(self) -> OperationRoundResult:
        """每局读取实际选中地图；已正确则免点击，读数不明不操作。"""
        selected = read_area(self.ctx, self.last_screenshot, '贝果-选图', '选中地图')
        if selected == self.map_name:
            return self.round_success(f'已核对{self.map_name}')
        if self.node_clicked or selected not in SELECT_PAGE_MAPS:
            return self.round_wait('等待核对选中地图', wait=0.25)
        result = self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-选图', self.map_name,
            pre_delay=0.15, retry_wait=0.25,
        )
        if result.is_success:
            return self.round_wait(f'等待{self.map_name}选择生效', wait=0.25)
        return result

    @node_from(from_name='选择地图')
    @operation_node(name='选择难度', timeout_seconds=15)
    def choose_difficulty(self) -> OperationRoundResult:
        """选中后用对应推荐价值与地图名复核，不能只检测页签文字存在。"""
        state = self._map_state()
        if self._interrupted_frame():
            return self.round_wait('暂停后重新核对选图', wait=0.25)
        if state == 'ok':
            self._resume_check = False
            return self.round_success()
        selected = read_area(self.ctx, self.last_screenshot, '贝果-选图', '选中地图')
        value = read_coin_value(self.ctx, self.last_screenshot, '贝果-选图', '推荐价值')
        if self.node_clicked or selected != self.map_name or not value.isdecimal():
            return self.round_wait(f'等待核对{self.map_name}难度', wait=0.25)
        result = self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-选图', self.difficulty, pre_delay=0.15, retry_wait=0.25,
        )
        if result.is_success:
            return self.round_wait(f'等待{self.difficulty}选择生效', wait=0.25)
        return result

    @node_from(from_name='选择难度')
    @operation_node(name='打开备战', timeout_seconds=20)
    def open_prepare(self) -> OperationRoundResult:
        """地图和难度确认之后才打开备战。"""
        if self._has('预设组合', '贝果-备战'):
            return self.round_success()
        state = self._map_state()
        if self._resume_check or state == 'wrong':
            return self.round_success('重新核对选图')
        if state != 'ok':
            return self.round_wait('等待重新核对地图和难度', wait=0.25)
        return self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-选图', '前往备战',
            until_find_all=[('贝果-备战', '预设组合')], success_wait=1, retry_wait=1,
        )

    def _deadline_reason(self) -> str | None:
        deadline_check = getattr(self, 'deadline_check', None)
        return deadline_check() if deadline_check is not None else None

    def _click_enter_hollow(self, *, pre_delay: float = 0.3) -> OperationRoundResult:
        """插件内先等再识别备战「前往空洞」，在发出控制器点击前最后一次复核截止时间。"""
        if (reason := self._deadline_reason()) is not None:
            return self.round_success(self.STATUS_TIME_LIMIT, data=reason)
        area = self.ctx.screen_loader.get_area('贝果-备战', '前往空洞')
        if area is None:
            return self.round_fail('区域未配置 前往空洞')
        if (area.is_text_area or area.is_template_area) and not area.can_match:
            return self.round_retry('未找到 前往空洞')
        if pre_delay > 0:
            time.sleep(pre_delay)
        if (reason := self._deadline_reason()) is not None:
            return self.round_success(self.STATUS_TIME_LIMIT, data=reason)

        to_click = None
        if area.is_text_area:
            ocr_result_list = self.ctx.ocr_service.get_ocr_result_list(
                image=self.last_screenshot,
                rect=area.rect,
                color_range=area.color_range,
                crop_first=True,
            )
            target_text = gt(area.text, 'game')
            for ocr_result in ocr_result_list:
                if str_utils.find_by_lcs(target_text, ocr_result.data, percent=area.lcs_percent):
                    to_click = ocr_result.center
                    break
        elif area.is_template_area:
            mrl = self.ctx.tm.crop_and_match_template(
                self.last_screenshot, area.rect, area.template_sub_dir, area.template_id,
                threshold=area.template_match_threshold,
            )
            if mrl.max is not None:
                to_click = mrl.max.center + area.rect.left_top
        else:
            to_click = area.center

        if to_click is None:
            return self.round_retry('未找到 前往空洞')
        if (reason := self._deadline_reason()) is not None:
            return self.round_success(self.STATUS_TIME_LIMIT, data=reason)

        clicked = self.ctx.controller.click(
            to_click, pc_alt=area.pc_alt, gamepad_key=area.gamepad_key,
        )
        if clicked:
            self.node_clicked = True
            self.update_screen_after_operation('贝果-备战', '前往空洞')
            return self.round_success('前往空洞')
        return self.round_retry('点击失败 前往空洞')

    @node_from(from_name='打开备战')
    @node_from(from_name='清空启动战备')
    @node_from(from_name='核对房卡库存', ignore_status=False)
    @operation_node(name='核对零携带', timeout_seconds=15)
    def verify_zero_loadout(self) -> OperationRoundResult:
        """未知先重读；首次非零转入清空，其余入场继续拒绝残留。"""
        if self._resume_check:
            return self.round_success('重新核对选图')
        if not self._has('预设组合', '贝果-备战'):
            return self.round_retry('未识别备战页', wait=1)
        values = read_containers(self.ctx, self.last_screenshot)
        states = [carried_slot_state(self.last_screenshot, center) for center in LOADOUT_CENTERS]
        if not complete_containers(values) or None in states:
            self.loadout_misses += 1
            if self.loadout_misses < 5:
                return self.round_wait(f'携带识别不完整，重新核对 {values}，槽位 {states}', wait=0.5)
            self._loadout_read_timed_out = True
            return self.round_ui_failure(f'无法完整识别携带，停止并保留现场 {values}，槽位 {states}')
        self.loadout_misses = 0
        self._loadout_read_timed_out = False
        carrying = not zero_containers(values) or any(states)
        if carrying and self.allow_clear_loadout and not self.clear_attempted:
            # 首次入场先清空全部携带。
            return self.round_success('需要清空启动战备')
        if carrying:
            return self.round_fail(f'无法确认零携带，请先清空武备、装备、道具、背包和安全箱；容器 {values}，槽位 {states}')
        if self.check_card_stock and not self.stock_checked:
            return self.round_success(self.STATUS_NEED_STOCK_CHECK)
        result = self._click_enter_hollow()
        if result.is_success:
            if result.status == self.STATUS_TIME_LIMIT:
                return result
            self.zero_checked = True
            self._entry_clicked_at = self.operation_usage_time
            self._entry_reclicked = False
            return self.round_success(wait=1)
        return result

    @node_from(from_name='核对零携带', status=STATUS_NEED_STOCK_CHECK, ignore_status=False)
    @operation_node(name='核对房卡库存', screenshot_before_round=False)
    def check_stock(self) -> OperationRoundResult:
        """从备战进仓库读卡包里各已选房间的门禁卡张数，回到备战后重新核对携带。

        全部房间都没有可用的卡（张数不多于保留张数），或 ``card_need_groups`` 里有一组都没有可用的卡时，
        以停止状态结束，``data`` 为读数，由调用方买卡或结束任务。
        """
        self.stock_checked = True
        self._stock_retry_failure = None
        # 有状态的成功结果结束本操作，默认无状态的成功结果继续核对零携带。
        status = '已核对房卡库存' if self.stop_after_stock else None
        groups = self.card_rooms_by_map or ((self.map_name, self.card_rooms),)
        merged_counts: dict[str, int | None] = {}
        capacity: tuple[int, int] | None = None
        for stock_map, stock_rooms in groups:
            room_ids = {room_id for room_id, _name in stock_rooms}
            pending = {room_id: expected for room_id, expected in self.card_buy_pending.items() if room_id in room_ids}
            check_op = BagelCheckKeycard(
                self.ctx, stock_map, stock_rooms, from_prepare=True,
                reserve=self.card_reserve, unavailable=self.card_unavailable, need_groups=self.card_need_groups if len(groups) == 1 else (),
                buy_pending=pending, allow_reset=not self.card_buy_pending,
            )
            result = check_op.execute()
            if is_stop(self.ctx, result.status):
                return self.round_fail('人工结束')
            if getattr(check_op, 'last_screenshot', None) is not None:
                self.last_screenshot = check_op.last_screenshot
                self.last_screenshot_time = check_op.last_screenshot_time
            if result.success and result.status != self.STATUS_RESET_REQUIRED and not BagelCheckKeycard.is_stock_result(result):
                return self.round_fail(f'房卡库存返回未知结果：{result.status}')
            if isinstance(result.data, KeycardStock):
                merged_counts.update(result.data.counts)
                if result.data.capacity is not None:
                    capacity = result.data.capacity
            if not result.success or result.status == self.STATUS_RESET_REQUIRED:
                self.card_stock = KeycardStock(merged_counts, capacity) if merged_counts else None
                if not self.card_buy_pending:
                    self._stock_retry_failure = check_op.retry_plan(result)
                    if isinstance(self._stock_retry_failure, BagelOutOfRaidRetryableFailure):
                        return self.round_success(self.STATUS_RESET_REQUIRED, data=self._stock_retry_failure)
                if result.success:
                    reason = (result.data.reason if isinstance(result.data, BagelOutOfRaidRetryableFailure)
                              else '查卡复位条件不符，停止任务')
                    return self.round_fail(reason, data=self.card_stock)
                return self.round_fail(result.status, data=self.card_stock or result.data)
        self.card_stock = KeycardStock(merged_counts, capacity)
        if len(groups) == 1 and result.status in BagelCheckKeycard.STOP_STATUSES:
            return self.round_success(result.status, data=self.card_stock)

        def _usable(room_id: str) -> bool:
            if room_id in self.card_unavailable:
                return False
            count = merged_counts.get(room_id)
            return count is None or count > self.card_reserve

        if not any(_usable(room_id) for room_id in merged_counts):
            return self.round_success(BagelCheckKeycard.STATUS_NONE_AVAILABLE, data=self.card_stock)
        if any(not any(_usable(room_id) for room_id in group) for group in self.card_need_groups):
            return self.round_success(BagelCheckKeycard.STATUS_NEED_BUY, data=self.card_stock)
        return self.round_success(status, data=self.card_stock if self.stop_after_stock else None, wait=0.5)

    @node_from(from_name='核对零携带', status='需要清空启动战备')
    @operation_node(name='清空启动战备', screenshot_before_round=False)
    def clear_starting_loadout(self) -> OperationRoundResult:
        """清空成功后重新截图核对携带，不能直接设置已核验或跳过投资。"""
        if not self.allow_clear_loadout or self.clear_attempted:
            return self.round_fail('本次入场不允许再次清空战备')
        self.clear_attempted = True
        result = BagelClearLoadout(self.ctx).execute()
        if is_stop(self.ctx, result.status):
            return self.round_fail('人工结束')
        if result.success and not (
            (result.status == '已是零携带' and result.data is None)
            or (result.status == '战备已全部清空' and isinstance(result.data, dict))
        ):
            return self.round_fail(f'未确认启动战备已清空：{result.status}')
        self.screenshot()
        return self.round_by_op_result(result)

    @node_from(from_name='核对零携带', ignore_status=False)
    @operation_node(name='确认入场并等待加载', timeout_seconds=90, node_max_retry_times=3)
    def confirm_entry(self) -> OperationRoundResult:
        """零携带核验后处理装备与未满编提示，未知弹窗保留现场。"""
        if self._resume_check:
            return self.round_fail('入场暂停后需重新核对选图与携带，请从入口重新运行')
        if not self.zero_checked:
            return self.round_fail('尚未核对携带，禁止确认入场')
        if (not self.need_investment or self.investment_confirmed) and self.is_bagel_result():
            # 入场加载期间已经死亡也属于本局，让正式任务的出生检查进入失败结算。
            return self.round_success(f'已进入{self.map_name}{self.difficulty}')
        # 入场后可能弹出「玩法引导」盖住局内大地图；先识别并点击右上角关闭按钮，再继续后续流程。
        if self._has('玩法引导标题', '贝果-局内'):
            return self._close_entry_guide()
        # 开局会自动弹出局内大地图；识别后主动关闭，不空等约 30 秒自动关掉。
        if self._has('大地图图例', '贝果-局内'):
            return self._close_entry_map()
        if self._has('按键-普通攻击', '战斗画面'):
            if self.need_investment and not self.investment_confirmed:
                return self.round_fail(f'未核对{self.difficulty}零投资，停止并保留现场')
            return self.round_success(f'已进入{self.map_name}{self.difficulty}')
        if self._has('投资标题', '贝果-入场确认'):
            self._pending_warning = None
            if self.investment_confirmed:
                # 慢机开始加载时画面可能停住，投资页残留不代表点击无效；只等待，不重复点击。
                if self.operation_usage_time - self._investment_clicked_at >= _ENTRY_DIALOG_TIMEOUT_SECONDS:
                    return self.round_fail('零投资入场未生效，停止并保留现场')
                return self.round_wait('等待零投资入场', wait=0.5)
            amount = read_coin_value(self.ctx, self.last_screenshot, '贝果-入场确认', '投资金额')
            if amount != '0':
                # WAIT 会重置框架重试次数，单独限次以防 MIN 无效时反复点击。
                if self.investment_retries >= 3:
                    return self.round_fail('无法确认零投资，停止并保留现场')
                self.investment_retries += 1
                valid_amount = re.fullmatch(r'[0-9]+(?:\.[0-9]+)?[KM]|[0-9]+', amount) is not None
                if not valid_amount or float(amount.rstrip('KM')) <= 0:
                    return self.round_retry('投资金额识别不明，重新核对', wait=1)
                result = self.round_by_find_and_click_area(
                    self.last_screenshot, '贝果-入场确认', '投资最小值', retry_wait=1,
                )
                if result.is_success:
                    return self.round_wait('已点击 MIN，等待重新核对投资金额', wait=1)
                return result
            result = self.round_by_find_and_click_area(
                self.last_screenshot, '贝果-入场确认', '零投资前往空洞',
            )
            if result.is_success:
                self.investment_confirmed = True
                self._investment_clicked_at = self.operation_usage_time
                return self.round_wait('等待零投资入场', wait=1)
            return result
        text = read_entry_warning_text(self.ctx, self.last_screenshot)
        warning = entry_warning(text, self.target_recommended_value)
        if warning is not None:
            if warning == self._pending_warning:
                elapsed = self.operation_usage_time - self._warning_started_at
                if elapsed >= _ENTRY_DIALOG_TIMEOUT_SECONDS:
                    return self.round_fail('入场确认持续未消失，停止并保留现场')
                if elapsed < _ENTRY_RECLICK_SECONDS or self._warning_reclicked:
                    return self.round_wait('等待入场确认切换', wait=0.25)
            elif warning in self.confirmed_warnings:
                return self.round_fail('已处理的入场提示再次出现，停止并保留现场')
            result = self.round_by_find_and_click_area(
                self.last_screenshot, '贝果-入场确认', '确认',
                pre_delay=0.15, retry_wait=0.25,
            )
            if result.is_success:
                if warning == self._pending_warning:
                    self._warning_reclicked = True
                else:
                    self._pending_warning = warning
                    self._warning_started_at = self.operation_usage_time
                    self._warning_reclicked = False
                self.confirmed_warnings.add(warning)
                return self.round_wait(warning, wait=0.25)
            return result
        if text and self._has('确认', '贝果-入场确认'):
            return self.round_fail('未知入场确认，停止并保留现场')
        if self._pending_warning is not None:
            # 慢机下一个弹窗可能出现得晚，只等待，由节点超时兜底。
            # 无投资弹窗时，若已确认过提示且等待超过1秒，弹窗已关闭，直接转入等待加载
            if not self.need_investment and self.operation_usage_time - self._warning_started_at >= 1.0:
                self._pending_warning = None
                return self.round_wait('等待贝果加载完成', wait=1)
            return self.round_wait('等待入场提示切换', wait=0.25)
        if (not self.confirmed_warnings and not self._entry_reclicked
                and self.operation_usage_time - self._entry_clicked_at >= _ENTRY_RECLICK_SECONDS
                and self._has('预设组合', '贝果-备战')):
            # 「前往空洞」点击后一直没有弹窗、仍停在备战页时，补点一次；补点前复核截止时间。
            result = self._click_enter_hollow()
            if result.is_success:
                if result.status == self.STATUS_TIME_LIMIT:
                    return result
                self._entry_reclicked = True
                return self.round_wait('补点前往空洞', wait=1)
        return self.round_wait('等待贝果加载完成', wait=1)

    def _close_entry_guide(self) -> OperationRoundResult:
        """关闭已识别的开局玩法引导弹窗，下一轮重新核对局内画面。"""
        result = self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-局内', '玩法引导关闭', retry_wait=0.5,
        )
        if result.is_success:
            return self.round_wait('关闭开局玩法引导', wait=0.5)
        return result

    def _close_entry_map(self) -> OperationRoundResult:
        """关闭已识别的开局地图，下一轮重新核对局内画面。"""
        result = self.round_by_click_area('贝果-局内', '大地图返回', retry_wait=1)
        if result.is_success:
            return self.round_wait('关闭开局大地图', wait=1)
        return result

    @node_from(from_name='确认入场并等待加载', success=False, status=BagelOperation.STATUS_TIMEOUT)
    @operation_node(name='复核入场加载结果', timeout_seconds=10)
    def recover_entry_load(self) -> OperationRoundResult:
        """加载超时后用新画面确认已入场，沿用本次携带和投资核验。"""
        if self._resume_check or not self.zero_checked or (self.need_investment and not self.investment_confirmed):
            return self.round_fail('确认入场并等待加载超时，携带或投资核验无效')
        if self.is_bagel_result():
            return self.round_success(f'已进入{self.map_name}{self.difficulty}')
        if self._has('玩法引导标题', '贝果-局内'):
            return self._close_entry_guide()
        if self._has('大地图图例', '贝果-局内'):
            return self._close_entry_map()
        if self._has('按键-普通攻击', '战斗画面'):
            timer = read_area(self.ctx, self.last_screenshot, '贝果-局内', '计时')
            if self._valid_battle_timer(timer):
                return self.round_success(f'已进入{self.map_name}{self.difficulty}')
        return self.round_wait('入场超时后等待局内画面', wait=1)
