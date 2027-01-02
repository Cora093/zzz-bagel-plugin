"""雷达定位线程：只读截图，定位玩家并换算到统一楼层画布，不做任何输入。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from threading import Event
from typing import TYPE_CHECKING

import numpy as np
from one_dragon.base.screen import screen_utils
from one_dragon.utils import cv2_utils
from one_dragon.utils.log_utils import log
from PySide6.QtCore import QThread, Signal

from ..route.route_recorder import MINIMAP_AREA
from ..vision.map_locator import MapLocator, MultiMapLocator, load_map_locators
from .bigmap_registration import (
    BigMapRegistrar,
    build_canvas_masks_from_locators,
    is_big_map_open,
)
from .marker_data import layer_placements

if TYPE_CHECKING:
    from cv2.typing import MatLike
    from one_dragon.base.geometry.rectangle import Rect
    from PySide6.QtCore import QObject
    from zzz_od.context.zzz_context import ZContext

    from .bigmap_registration import BigMapPose

TRACK_INTERVAL: float = 0.05
"""采样周期（秒）：从上一帧开始截图算起，处理耗时会从等待里扣掉。"""

MIN_WAIT: float = 0.005
"""处理比采样周期还慢时也要留的最短间隙，让出 CPU。"""

SEARCH_INTERVAL: float = 0.5
"""丢失定位超过宽限后放慢采样，避免在非贝果场景白占 CPU。"""

PAUSED_INTERVAL: float = 0.2
"""游戏不在前台时的轮询间隔（秒）。"""

IDLE_INTERVAL: float = 1.0
"""游戏窗口不可用时的重试间隔（秒）。"""

LOST_GRACE: float = 1.5
"""丢失定位后多久才清掉雷达上的点位，避免偶发一帧没识别到就闪烁。"""

BIG_MAP_RETRY_INTERVAL: float = 0.3
"""大地图已打开但没配准上时的重试间隔（秒）。"""


@dataclass(frozen=True)
class RadarFrame:
    """一次成功的定位结果。"""

    map_id: str
    """命中的贝果地图标识。"""

    position: tuple[float, float]
    """玩家在当前楼层统一画布上的坐标 ``(x, y)``。"""

    timestamp: float = field(default_factory=time.monotonic, compare=False)
    """截图时刻（``time.monotonic`` 秒），足迹判定按它算前后时间窗口。"""

    floor: str = ''
    """所属楼层名（黑水基地为 ``能源层``/``实验层``/``阿塔庄园``，单层地图为空字符串）。"""

    layer: str = ''
    """命中的贝果分层名（如 ``黑水基地/Layer01_1``）。"""


def automation_active(ctx: ZContext) -> bool:
    """框架运行和暂停期间均由自动流程独占截图。"""
    return getattr(getattr(ctx, 'run_context', None), 'is_context_stop', None) is False


def is_game_window_available(ctx: ZContext) -> bool:
    """检查游戏窗口当前是否已启动且句柄有效（不激活窗口，无头与单测环境安全）。"""
    controller = getattr(ctx, 'controller', None)
    if controller is None:
        return False
    if bool(getattr(controller, 'is_game_window_ready', False)):
        return True
    game_win = getattr(controller, 'game_win', None)
    refresh = getattr(game_win, 'refresh_win', None)
    if callable(refresh):
        try:
            refresh()
        except Exception:
            return False
        return bool(getattr(controller, 'is_game_window_ready', False))
    return False


def locator_hit_to_frame(
    hit: MapLocator, center: tuple[int, int], timestamp: float,
) -> RadarFrame:
    """把 ``MultiMapLocator`` 命中的分层与坐标转换成统一楼层画布的 ``RadarFrame``。"""
    position = layer_placements()[hit.name].project(*center)
    return RadarFrame(
        map_id=hit.map_id,
        position=position,
        timestamp=timestamp,
        floor=hit.floor,
        layer=hit.name,
    )


def _crop_minimap(screenshot: MatLike, rect: Rect) -> MatLike | None:
    """裁出三通道小地图，与贝果定位用同一套裁剪。"""
    crop = cv2_utils.crop_image_only(screenshot, rect)
    if crop is None or crop.size == 0:
        return None
    if crop.ndim == 2:
        crop = np.stack([crop] * 3, axis=-1)
    return crop


def _format_location_label(map_id: str, floor: str) -> str:
    """格式化状态栏显示的地图/楼层文案。"""
    return f'{map_id} · {floor}' if floor else map_id


class RadarTrackThread(QThread):
    """游戏在前台时持续定位，把结果交给浮层窗口；调用 ``stop`` 后退出。

    平时定位小地图；局内大地图打开时，改为把大地图配准到统一楼层画布。
    """

    session_reset = Signal()
    frame_ready = Signal(object)
    """小地图定位结果：``RadarFrame``；丢失定位超过宽限时为 None。"""

    big_map_ready = Signal(object)
    """大地图配准结果：``BigMapPose``；大地图关闭或没配准上时为 None。"""

    big_map_open_changed = Signal(bool)
    """大地图是否盖住了小地图，只在变化时发出；不管有没有配准上都算打开。游戏失去前台时算已关闭。"""

    status_changed = Signal(str)
    """当前状态文案，只在变化时发出。"""

    window_availability_changed = Signal(bool)
    """游戏窗口可用状态变化时发出（True = 找到游戏窗口，False = 未启动或已关闭）。"""

    def __init__(
        self, ctx: ZContext, big_map_enabled: bool, parent: QObject | None = None,
    ) -> None:
        """
        Args:
            ctx: 运行上下文。
            big_map_enabled: 是否在局内大地图上标注。
            parent: Qt 父对象。
        """
        super().__init__(parent)
        self.ctx: ZContext = ctx
        self._stop: Event = Event()
        self._status: str = ''
        self._big_map_enabled: bool = big_map_enabled
        self._big_map_open: bool = False
        self._window_available: bool | None = None

    def stop(self) -> None:
        """请求停止；当前这一帧处理完就退出。"""
        self._stop.set()

    def set_big_map_enabled(self, enabled: bool) -> None:
        """开关大地图标注，下一帧生效。"""
        self._big_map_enabled = enabled

    def run(self) -> None:
        """线程入口：异常只记日志并把状态交给界面。"""
        try:
            self._track()
        except Exception:
            log.error('贝果宝箱雷达定位线程异常退出', exc_info=True)
            self._set_status('定位线程异常退出，详见日志')

    def _set_status(self, text: str) -> None:
        """状态变化才通知界面。"""
        if text != self._status:
            self._status = text
            self.status_changed.emit(text)

    def _set_big_map_open(self, is_open: bool) -> None:
        """大地图开关状态变化才通知界面。"""
        if is_open != self._big_map_open:
            self._big_map_open = is_open
            self.big_map_open_changed.emit(is_open)

    def _set_window_available(self, available: bool) -> None:
        """游戏窗口可用性变化才通知管理器。"""
        if available != self._window_available:
            self._window_available = available
            self.window_availability_changed.emit(available)

    def _track(self) -> None:
        """循环：游戏在前台时截图，大地图打开就配准大地图，否则定位小地图。"""
        area = self.ctx.screen_loader.get_area(*MINIMAP_AREA)
        if area is None:
            self._set_status('缺少贝果的小地图区域定义，请确认贝果画面已加载')
            return
        rect = area.pc_rect

        if self._stop.is_set():
            return
        map_locators = load_map_locators()
        if self._stop.is_set():
            return
        locator = MultiMapLocator(map_locators, cancelled=self._stop.is_set)
        registrar = None
        last_hit: float | None = None
        hint = None
        pose: BigMapPose | None = None
        hwnd = None
        active = False
        next_due = time.monotonic()
        account = getattr(self.ctx, 'current_instance_idx', None)
        while not self._stop.is_set():
            started = time.monotonic()
            if account != getattr(self.ctx, 'current_instance_idx', None) or automation_active(self.ctx):
                self._set_status('账号已切换或自动任务已启动，雷达已关闭')
                return
            available = is_game_window_available(self.ctx)
            self._set_window_available(available)
            game = self.ctx.controller.game_win if available else None
            handle = getattr(game, 'get_hwnd', lambda: None)()
            if hwnd is not None and handle != hwnd:
                self.session_reset.emit()
                locator = MultiMapLocator(map_locators, cancelled=self._stop.is_set)
                hint = last_hit = pose = None
                active = False
            hwnd = handle
            if not available or not game.is_win_active:
                if active:
                    self.frame_ready.emit(None)
                    self.big_map_ready.emit(None)
                    last_hit = pose = None
                    active = False
                self._set_big_map_open(False)
                self._set_status('游戏不在前台，已暂停' if available else '未检测到游戏窗口，请先启动绝区零')
                self._stop.wait(PAUSED_INTERVAL if available else IDLE_INTERVAL)
                next_due = time.monotonic()
                continue

            active = True
            if self._stop.is_set() or automation_active(self.ctx):
                return
            screenshot = self._grab_screenshot(self.ctx.controller)
            if self._stop.is_set():
                return
            opened = screenshot is not None and is_big_map_open(screenshot)
            self._set_big_map_open(opened)
            interval = TRACK_INTERVAL
            if not self._big_map_enabled:
                registrar = None
            if pose is not None and (not opened or not self._big_map_enabled):
                pose = None
                self.big_map_ready.emit(None)
            if opened:
                if last_hit is not None:
                    last_hit = None
                    self.frame_ready.emit(None)
                if not self._big_map_enabled:
                    self._set_status('大地图已打开，小地图定位已暂停')
                    interval = PAUSED_INTERVAL
                else:
                    if registrar is None:
                        masks = build_canvas_masks_from_locators(map_locators, cancelled=self._cancel_map)
                        registrar = BigMapRegistrar(masks, cancelled=self._cancel_map)
                        if self._cancel_map():
                            registrar = None
                            continue
                    current = registrar.register(screenshot, pose, hint_key=hint)
                    if self._cancel_map():
                        continue
                    if current != pose:
                        self.big_map_ready.emit(current)
                    pose = current
                    if pose is None:
                        interval = BIG_MAP_RETRY_INTERVAL
                        self._set_status('大地图上没认出地图，等待重试')
                    else:
                        hint = pose.canvas_key
                        self._set_status(f'已标注大地图：{_format_location_label(*hint)}')
            else:
                crop = _crop_minimap(screenshot, rect) if screenshot is not None else None
                result = locator.locate(crop) if crop is not None else None
                if result is not None:
                    hit, _score, center = result
                    frame = locator_hit_to_frame(hit, center, started)
                    last_hit = started
                    hint = (frame.map_id, frame.floor)
                    self._set_status(f'已定位：{_format_location_label(*hint)}')
                    self.frame_ready.emit(frame)
                elif last_hit is None or started - last_hit > LOST_GRACE:
                    interval = SEARCH_INTERVAL
                    if last_hit is not None:
                        self.frame_ready.emit(None)
                        last_hit = None
                    if hint and screenshot is not None and self._outside_round(screenshot):
                        self.session_reset.emit()
                        locator = MultiMapLocator(map_locators, cancelled=self._stop.is_set)
                        hint = None
                    self._set_status('等待进入贝果地图')
            now = time.monotonic()
            next_due = max(next_due + interval, now) if interval == TRACK_INTERVAL else now + interval
            self._stop.wait(max(MIN_WAIT, next_due - now))

    def _cancel_map(self) -> bool:
        return self._stop.is_set() or not self._big_map_enabled

    def _outside_round(self, screenshot: MatLike) -> bool:
        """仅在已有定位又丢失时检查备战或失败结算，普通开菜单不清足迹。"""
        def found(screen: str, area: str) -> bool:
            return screen_utils.find_area(self.ctx, screenshot, screen, area) == screen_utils.FindAreaResultEnum.TRUE

        return found('贝果-结算', '失败') or (found('贝果-备战', '预设组合') and found('贝果-备战', '前往空洞'))

    @staticmethod
    def _grab_screenshot(controller: object) -> MatLike | None:
        """截一帧；游戏窗口在两次检查之间关闭时返回 None。"""
        try:
            return controller.get_screenshot()  # type: ignore[attr-defined]
        except RuntimeError:
            return None
