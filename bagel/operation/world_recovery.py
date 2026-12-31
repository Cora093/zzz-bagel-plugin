"""一条龙启动时从贝果返回大世界。与刷取路线主动结束一局的逻辑分离。"""

from __future__ import annotations

import re
import time
from enum import Enum, auto
from typing import TYPE_CHECKING

import cv2
import numpy as np
from one_dragon.base.geometry.point import Point
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.base.screen import screen_utils
from one_dragon.utils import str_utils

from ..defs import SELL_MODE_SAFE
from ..route.route_recorder import is_foreground
from ..screens import ensure_screens
from ..vision.screen import read_area, warehouse_sale_state
from .open_compendium import count_compendium_tabs
from .operation import (
    BagelOperation,
    foreground_input_mode,
    is_context_paused,
    is_context_stopped,
)
from .settle import BagelSettleWarehouse
from .store_carried import BagelStoreCarried, carried_is_empty

if TYPE_CHECKING:
    from cv2.typing import MatLike
    from one_dragon.base.operation.operation_base import OperationResult
    from one_dragon.base.operation.operation_round_result import OperationRoundResult
    from zzz_od.context.zzz_context import ZContext


TITLE = (818, 445, 1102, 527)
DESCRIPTION = (390, 510, 1545, 600)
CONFIRM = (976, 618, 1258, 711)
CANCEL = (685, 610, 954, 708)
LEAVE = (1284, 1000, 1518, 1069)
PAUSE_TIMER = (1230, 16, 1426, 85)
UNSTUCK = (980, 1000, 1180, 1069)
KEEP_MESSAGE = '暂离后仍会保留当前空洞状态和背包内物资'


class Scene(Enum):
    """必须在新截图上重复确认的贝果画面。"""

    UNKNOWN = auto()
    WORLD = auto()
    PANEL = auto()
    HUD = auto()
    PAUSE = auto()
    LOSS = auto()
    KEEP = auto()
    BLOCKED = auto()
    RESULT = auto()
    WAREHOUSE = auto()
    REWARD = auto()
    COIN = auto()
    MATERIAL = auto()
    PREPARE = auto()
    MAP = auto()
    HUB = auto()
    COMPENDIUM = auto()


# 只点对应弹窗上已确认的按钮，退出战斗永远只允许取消。
PAUSE_BUTTONS = {
    Scene.PAUSE: Rect(*LEAVE).center,
    Scene.KEEP: Point(1141, 667),
    Scene.LOSS: Point(827, 648),
}


def _only_label(words: list[str], expected: str) -> bool:
    """按钮图标可能被读成 X、e 或数字，中文按钮文案必须唯一且完整。"""
    return [word for word in words if re.search(r'[\u4e00-\u9fff]', word)] == [expected]


def _has_hud_backpack(frame: MatLike) -> bool:
    """普通战斗也有相同秒表，额外核对 1080p RGB 画面中调查收益前的背包图案。"""
    icon = frame[340:420, 1730:1820]
    if not icon.size:
        return False
    white = cv2.inRange(cv2.cvtColor(icon, cv2.COLOR_RGB2HSV), (0, 0, 132), (179, 55, 255))
    _, _, stats, _ = cv2.connectedComponentsWithStats(white)
    # 背包分上下两块，收益数字长短不同时会一起横移，按相对位置核对。
    pieces = [(x, y) for x, y, w, h, area in stats[1:] if 26 <= w <= 38 and 15 <= h <= 23 and area >= 300]
    return any(abs(x - u) <= 5 and 17 <= v - y <= 25 for x, y in pieces for u, v in pieces)


class BagelWorldRecovery(BagelOperation):
    """对局中直接暂离，仅确认明确保留空洞状态和背包物资的提示。"""

    def __init__(self, ctx: ZContext) -> None:
        super().__init__(ctx, op_name='贝果-安全返回大世界', timeout_seconds=75, need_check_game_win=False)
        self._reset_recovery()

    def handle_init(self) -> None:
        """重复执行时不能沿用上次的入仓结论或奖励确认资格。"""
        super().handle_init()
        self._reset_recovery()

    def _reset_recovery(self) -> None:
        self._previous = Scene.UNKNOWN
        self._stamp = 0.0
        self._after = 0.0
        self._epoch = 0
        self._stored = False
        self._capacity_check: BagelSettleWarehouse | None = None
        self._reward_epoch: int | None = None
        self._sent: set[Scene] = set()

    @classmethod
    def from_screen(cls, ctx: ZContext, screen: MatLike) -> BagelWorldRecovery | None:
        """认领阶段不采集画面、不发输入。执行时不沿用认领时的结论。"""
        if screen is None:
            return None
        op = cls(ctx)
        if op.identify(screen) in (Scene.UNKNOWN, Scene.WORLD, Scene.COMPENDIUM):
            return None
        return op

    def identify(self, screen: MatLike) -> Scene:
        """只读取调用方提供的截图，供一条龙和贝果独立启动共用。"""
        ensure_screens(self.ctx.screen_loader)
        self.last_screenshot = screen
        return self._observe()

    def _words(self, rect: tuple[int, int, int, int]) -> list[str]:
        """保留 OCR 框边界，避免把费用、否定词或相邻按钮拼接为操作指令。"""
        boxes = self.ctx.ocr_service.get_ocr_result_list(
            image=self.last_screenshot, rect=Rect(*rect), crop_first=True,
        )
        return [str_utils.remove_whitespace(box.data) for box in boxes]

    def _dialog(self) -> Scene:
        title = self._words(TITLE)
        lines = self._words(DESCRIPTION)
        # 只认出部分警告时也要接管，不能让通用流程继续点「退出」或「确认」。
        leave = any('暂离' in line or '当前空洞状态和背包' in line for line in (*title, *lines))
        loss = any('仅保留安全箱' in line for line in lines) or self._has('提示', '贝果-退出确认')
        if loss:
            if (not leave and any('确认退出战斗' in line for line in title)
                    and _only_label(self._words(CANCEL), '取消')):
                return Scene.LOSS
            return Scene.BLOCKED
        if not leave:
            return Scene.UNKNOWN
        # 保留物资的说明后面还有版本更新和哨站失败撤离的提示，不能只看「失败」二字。
        if (title == ['暂离提示'] and any(line.startswith(KEEP_MESSAGE) for line in lines)
                and not any(word in line for line in lines for word in ('仅保留', '丢失', '丢弃', '不保留', '清空'))
                and _only_label(self._words(CANCEL), '取消') and _only_label(self._words(CONFIRM), '确认')):
            return Scene.KEEP
        return Scene.BLOCKED

    def _pause_menu(self) -> Scene:
        buttons = self._words(LEAVE)
        exit_button = self._has('按钮-退出战斗', '战斗-菜单')
        if any('暂离' in word for word in buttons):
            return Scene.PAUSE if exit_button and _only_label(buttons, '暂离') else Scene.BLOCKED
        # 文字漏识别时只阻止通用退出，不能推算或盲点暂离按钮。
        if (exit_button and '脱离卡死' in self._words(UNSTUCK)
                and any(re.search(r'\d{1,2}[:：][0-5]\d$', t) for t in self._words(PAUSE_TIMER))):
            return Scene.BLOCKED
        return Scene.UNKNOWN

    def _raid_hud(self) -> bool:
        """贝果右上倒计时带有红色或橙色秒表，不能凭战斗按钮接管其他玩法。"""
        frame = self.last_screenshot
        icon = frame[34:124, 1759:1856]
        if icon.size == 0:
            return False
        hue, sat, value = cv2.split(cv2.cvtColor(icon, cv2.COLOR_RGB2HSV))
        if np.count_nonzero(((hue < 37) | (hue > 170)) & (sat > 120) & (value > 120)) < 600:
            return False
        if not _has_hud_backpack(frame):
            return False
        timer = read_area(self.ctx, frame, '贝果-局内', '计时').replace(' ', '')
        # 低分辨率红色读秒的冒号可能被识别成 0 或 1。
        if re.fullmatch(r'\d{1,2}[:：01][0-5]\d[.:：]\d{1,2}', timer) is None:
            return False
        if self._has('按键-普通攻击', '战斗画面'):
            return True
        return any(re.fullmatch(r'\d+(?:\.\d+)?[KM]', s) for s in self._words((1767, 350, 1920, 405)))

    def _observe(self) -> Scene:
        frame = self.last_screenshot
        if screen_utils.is_target_screen(self.ctx, frame, screen_name='大世界-普通'):
            return Scene.WORLD
        dialog = self._dialog()
        if dialog != Scene.UNKNOWN:
            return dialog
        menu = self._pause_menu()
        if menu != Scene.UNKNOWN:
            return menu
        if self._raid_hud():
            return Scene.HUD
        if self._has('返回', '菜单'):
            if self._has('搜查安全箱') and any(
                re.fullmatch(r'\d{1,2}[:：][0-5]\d', s) for s in self._words((1592, 26, 1886, 110))
            ):
                return Scene.PANEL
            if self._has('大地图图例') and '愿望单' in self._words((1610, 115, 1830, 195)):
                return Scene.PANEL
            if self._has('预设组合', '贝果-备战'):
                return Scene.PREPARE
            if self._has('前往备战', '贝果-选图'):
                return Scene.MAP
            if self._at_main_page():
                return Scene.HUB
            if Scene.HUB in self._sent:
                tabs = self.ctx.screen_loader.get_area('快捷手册', 'TAB列表')
                if tabs and count_compendium_tabs(
                    self.ctx.ocr_service.get_ocr_result_list(image=frame, rect=tabs.rect),
                ) >= 2:
                    return Scene.COMPENDIUM
        if self._has('大保险解锁提示') and '退出' in self._words((916, 866, 1090, 937)):
            return Scene.PANEL
        # 结算弹窗下的仓库文字仍可能可见，先检查上层提示。
        if self._has('撤离奖励标题', '贝果-仓库') and self._has('撤离奖励说明', '贝果-仓库'):
            return Scene.REWARD
        notice = self._settle_notice()
        if notice == '贝果-竞拍卡转化提示':
            return Scene.COIN
        if notice == '贝果-拟态单质提示':
            return Scene.MATERIAL
        if (self._has('继续', '贝果-结算') and '撤离奖励' in self._words((1600, 12, 1900, 86))
                and '撤离点' in self._words((464, 723, 649, 784))):
            return Scene.RESULT
        if self._has('返回研究站', '贝果-仓库') and self._has('放入仓库', '贝果-仓库'):
            return Scene.WAREHOUSE
        return Scene.UNKNOWN

    def _active(self) -> bool:
        hwnd = self.ctx.controller.game_win.get_hwnd()
        return (hwnd is not None and is_foreground(hwnd)
                and not is_context_paused(self.ctx) and not is_context_stopped(self.ctx)
                and (not self.operation_start_time or self.operation_usage_time < self.timeout_seconds))

    def screenshot(self) -> MatLike | None:
        """取图过程中发生过暂停时，这一帧也不能用来累计连续确认次数。"""
        epoch = self._epoch
        super().screenshot()
        if self._epoch != epoch:
            self._stamp = max(self._stamp, self.last_screenshot_time)
            self.last_screenshot = None
        return self.last_screenshot

    def _discard_observation(self) -> None:
        self._epoch += 1
        self._stamp = max(self._stamp, self.last_screenshot_time)
        self._previous = Scene.UNKNOWN

    def handle_pause(self) -> None:
        """暂停期间即使 OCR 已经返回，也不得沿用其结果。"""
        self._discard_observation()
        super().handle_pause()

    def handle_resume(self) -> None:
        """暂停通知到达时若已恢复，宿主可能只调用恢复回调。"""
        self._discard_observation()
        super().handle_resume()

    def execute(self) -> OperationResult:
        """只在实际执行时切换输入模式，返回后恢复。"""
        with foreground_input_mode(self.ctx):
            return super().execute()

    def _check_running(self) -> OperationRoundResult | None:
        if is_context_stopped(self.ctx):
            return self.round_fail('贝果返回已停止')
        if is_context_paused(self.ctx):
            self.handle_pause()
            return self.round_wait('等待恢复', wait=0.3)
        if not self._active():
            return self.round_fail('游戏不在前台或等待超时，停止贝果返回')
        return None

    @operation_node(name='确认贝果状态并安全返回', is_start_node=True)
    def recover(self) -> OperationRoundResult:
        """每轮只执行经连续两帧确认的一步，点击后等待新画面。"""
        blocked = self._check_running()
        if blocked is not None:
            return blocked
        stamp = self.last_screenshot_time
        if self.last_screenshot is None or stamp <= self._stamp or stamp < self._after:
            self._previous = Scene.UNKNOWN
            return self.round_wait('等待贝果新截图', wait=0.2)
        self._stamp = stamp
        epoch = self._epoch
        scene = self._observe()
        blocked = self._check_running()
        if blocked is not None:
            return blocked
        if epoch != self._epoch or not 0 <= time.time() - stamp <= 2:
            self._previous = Scene.UNKNOWN
            return self.round_wait('画面已过期，重新识别', wait=0.2)
        if scene == Scene.UNKNOWN or self._previous != scene:
            self._previous = scene
            return self.round_wait('等待确认贝果画面', wait=0.2)
        if scene == Scene.WORLD:
            return self.round_success('已返回大世界')
        if Scene.KEEP in self._sent:
            return self.round_wait('已确认暂离，等待大世界', wait=0.5)
        if scene == Scene.BLOCKED:
            return self.round_fail('无法确认暂离会保留背包，停止并保留现场')
        if scene in self._sent or (Scene.PAUSE in self._sent and scene not in (Scene.KEEP, Scene.LOSS)):
            return self.round_wait('等待贝果画面切换，不重复操作', wait=0.4)
        self._previous = Scene.UNKNOWN
        if scene in (Scene.HUD, Scene.PANEL):
            self.ctx.controller.btn_press('esc', press_time=0.1)
        elif scene in PAUSE_BUTTONS:
            if not self.ctx.controller.click(PAUSE_BUTTONS[scene]):
                return self.round_fail('贝果暂离操作未生效')
        elif scene == Scene.WAREHOUSE:
            return self._leave_warehouse(epoch)
        else:
            return self._leave_page(scene, epoch)
        return self._sent_once(scene)

    def _leave_warehouse(self, epoch: int) -> OperationRoundResult:
        """只转存，不清仓。子操作返回后用新的仓库画面再次核实。"""
        if warehouse_sale_state(self.ctx, self.last_screenshot) is not None:
            return self.round_fail('仓库处于出售状态，停止并保留现场')
        if self._stored:
            if not carried_is_empty(self.ctx, self.last_screenshot):
                return self.round_fail('未能确认携带物已入仓，停止并保留现场')
            # 撤离奖励要到返回研究站时才转移。只复用结算末验，绝不执行出售或清仓流程。
            if self._capacity_check is None:
                self._capacity_check = BagelSettleWarehouse(self.ctx, auto_clean=False, sell_mode=SELL_MODE_SAFE)
            check = self._capacity_check
            # 这里只调用只读核验，未单独订阅暂停事件。复核期限沿用本次恢复的运行时间。
            check.operation_start_time = self.operation_start_time
            check.pause_total_time = self.pause_total_time
            check.last_screenshot = self.last_screenshot
            check.last_screenshot_time = self.last_screenshot_time
            verified = check.verify_warehouse_capacity()
            if not verified.is_success:
                return verified
            result = self._leave_page(Scene.WAREHOUSE, epoch)
            if Scene.WAREHOUSE in self._sent and verified.data['reward_reserve'] > 0:
                self._reward_epoch = epoch
            return result
        result = BagelStoreCarried(self.ctx, allow_input=lambda: self._active() and epoch == self._epoch).execute()
        if not result.success:
            return self.round_by_op_result(result)
        self._stored = True
        self._after = time.time()
        return self.round_wait('已确认携带物入仓，重新核对仓库', wait=0.5)

    def _leave_page(self, scene: Scene, epoch: int) -> OperationRoundResult:
        """仅处理已经结算的奖励和局外返回，不进入任何开局或交易流程。"""
        if scene == Scene.REWARD and self._reward_epoch != epoch:
            return self.round_fail('未能核对撤离奖励与仓库空位，停止并保留现场')
        if scene in (Scene.PREPARE, Scene.MAP, Scene.HUB, Scene.COMPENDIUM):
            result = self.round_by_click_area('菜单', '返回')
            if not result.is_success:
                return self.round_fail('贝果页面返回失败')
        else:
            screen, area = {
                Scene.RESULT: ('贝果-结算', '继续'),
                Scene.WAREHOUSE: ('贝果-仓库', '返回研究站'),
                Scene.REWARD: ('贝果-仓库', '撤离奖励确认'),
                Scene.COIN: ('贝果-竞拍卡转化提示', '确认'),
                Scene.MATERIAL: ('贝果-拟态单质提示', '确认'),
            }[scene]

            def check() -> OperationRoundResult | None:
                if not self._active() or epoch != self._epoch or not 0 <= time.time() - self._stamp <= 2:
                    return self.round_fail('贝果结算画面已过期，停止并保留现场')
                return None

            error = self._click_guarded_text(self.last_screenshot, screen, area, check)
            if error is not None:
                return error
        return self._sent_once(scene)

    def _sent_once(self, scene: Scene) -> OperationRoundResult:
        # 进入其他页面后再出现的奖励提示不属于刚才核对的仓库。
        self._reward_epoch = None
        self._sent.add(scene)
        self._after = time.time() + 0.6
        return self.round_wait('已操作，等待贝果画面切换', wait=0.6)
