"""浮层窗口基类：透明、置顶、点击穿透，并跟随游戏窗口；小地图雷达和大地图标注共用。"""

from __future__ import annotations

import ctypes
import math
from typing import TYPE_CHECKING

import win32api
import win32con
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.utils.log_utils import log
from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QGuiApplication,
    QHideEvent,
    QPainter,
    QShowEvent,
)
from PySide6.QtWidgets import QWidget

from . import window_utils

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext

    from .settings import RadarSettings

STANDARD_WIDTH: float = 1920.0
STANDARD_HEIGHT: float = 1080.0

FOLLOW_INTERVAL_MS: int = 150


def _screen_for_monitor(monitor: int) -> tuple[QPoint, float] | None:
    """Windows 上 Qt 保留屏幕原点，按该点的显示器句柄唯一配对。"""
    match = None
    for screen in QGuiApplication.screens():
        origin = screen.geometry().topLeft()
        handle = win32api.MonitorFromPoint((origin.x(), origin.y()), win32con.MONITOR_DEFAULTTONULL)
        if not handle:
            return None
        if int(handle) != monitor:
            continue
        ratio = screen.devicePixelRatio()
        if match is not None or not math.isfinite(ratio) or ratio <= 0:
            return None
        match = origin, ratio
    return match


class GameOverlayWindow(QWidget):
    """盖在游戏画面上的透明窗口；子类决定盖住哪一块、什么时候显示、画什么。"""

    def __init__(self, ctx: ZContext, settings: RadarSettings) -> None:
        """
        Args:
            ctx: 运行上下文，用来取游戏窗口。
            settings: 初始显示参数。
        """
        super().__init__()
        self._ctx: ZContext = ctx
        self._settings: RadarSettings = settings
        self._capture_excluded: tuple[int, bool] | None = None
        self._capture_warned: tuple[int, bool] | None = None
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        # Qt6 下 WA_TranslucentBackground 走 UpdateLayeredWindow，会导致
        # SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) 失败；改用 DWM 透明帧 + LWA_ALPHA。
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._follow_timer: QTimer = QTimer(self)
        self._follow_timer.setInterval(FOLLOW_INTERVAL_MS)
        self._follow_timer.timeout.connect(self._follow_game_window)

    def start(self) -> None:
        """开始跟随游戏窗口。"""
        self._follow_timer.start()
        self._follow_game_window()

    def stop(self) -> None:
        """停止跟随并隐藏。"""
        self._follow_timer.stop()
        self.hide()

    def apply_settings(self, settings: RadarSettings) -> None:
        """更新显示参数并立即生效。"""
        self._settings = settings
        if self.isVisible():
            self._set_capture_excluded(settings.hide_from_capture)
        self.update()

    def showEvent(self, event: QShowEvent) -> None:
        """窗口真正创建后启用透明合成、点击穿透和防截屏。"""
        super().showEvent(event)
        hwnd = int(self.winId())
        window_utils.set_window_click_through(hwnd, True)
        window_utils.enable_transparent_overlay(hwnd)
        self._set_capture_excluded(self._settings.hide_from_capture)

    def hideEvent(self, event: QHideEvent) -> None:
        self._set_capture_excluded(False)
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._set_capture_excluded(False)
        super().closeEvent(event)

    @staticmethod
    def _clear_transparent(painter: QPainter, rect: QRect) -> None:
        """以透明像素清空重绘区域，配合 DWM 透明帧实现逐像素透明。"""
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(rect, QColor(0, 0, 0, 0))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

    def _set_capture_excluded(self, enabled: bool) -> None:
        hwnd = int(self.winId())
        state = (hwnd, enabled)
        if self._capture_excluded == state:
            return
        if not enabled and (self._capture_excluded is None or self._capture_excluded[0] != hwnd):
            self._capture_excluded = state
            self._capture_warned = None
            return
        ctypes.set_last_error(0)
        if window_utils.set_window_display_affinity(hwnd, enabled):
            self._capture_excluded = state
            self._capture_warned = None
            return
        error_code = ctypes.get_last_error()
        if self._capture_warned != state:
            self._capture_warned = state
            log.warning(
                '宝箱雷达防截屏设置失败（hwnd=%#x, enabled=%s, error_code=%d）',
                hwnd,
                enabled,
                error_code,
            )

    def _wants_visible(self, game_active: bool) -> bool:
        """当前是否应该显示；子类按自己的状态决定。"""
        raise NotImplementedError

    def _target_geometry(self, game: Rect) -> tuple[float, float, float, float]:
        """返回与客户区同单位的桌面左、上、右、下边界，保留小数。"""
        raise NotImplementedError

    def _follow_game_window(self) -> None:
        """盖到游戏画面上；游戏不可见，或子类不需要显示时隐藏。"""
        rect = self._game_rect()
        controller = getattr(self._ctx, 'controller', None)
        game_win = getattr(controller, 'game_win', None) if controller is not None else None
        active = game_win is not None and bool(game_win.is_win_active)
        if not active or rect is None:
            self._discard_frame()
        target = None
        if rect is not None and self._wants_visible(active):
            target = self._to_qt_rect(self._target_geometry(rect))
        if target is None or target.width <= 0 or target.height <= 0:
            if self.isVisible():
                self.hide()
            return

        self.setGeometry(target.x1, target.y1, target.width, target.height)
        if self.isVisible():
            self._set_capture_excluded(self._settings.hide_from_capture)
        else:
            self.show()

    def _game_rect(self) -> Rect | None:
        """游戏画面在桌面上的位置；窗口不存在、最小化或不可见时为 None。"""
        controller = getattr(self._ctx, 'controller', None)
        game_win = getattr(controller, 'game_win', None) if controller is not None else None
        if game_win is None or not game_win.is_win_valid:
            return None
        hwnd = game_win.get_hwnd()
        if not hwnd or window_utils.is_window_minimized(hwnd):
            return None
        if not window_utils.is_window_visible(hwnd):
            return None
        rect = game_win.win_rect
        if rect is None or rect.width <= 0 or rect.height <= 0:
            return None
        # 最小化的窗口会报告停靠坐标
        if rect.x1 <= -30000 and rect.y1 <= -30000:
            return None
        return rect

    def _discard_frame(self) -> None:
        """跟随定时器可能先于工作线程发现游戏已失焦。"""
        raise NotImplementedError

    @staticmethod
    def _to_qt_rect(edges: tuple[float, float, float, float]) -> Rect | None:
        """按浮层覆盖最多的屏幕换算四边。屏幕切换中无法配对时等下一拍。"""
        try:
            aware = window_utils.is_process_dpi_aware()
            if aware is None:
                return None
            bounds = tuple(round(edge) for edge in edges)
            if not aware:
                return Rect(*bounds)

            monitor = win32api.MonitorFromRect(bounds, win32con.MONITOR_DEFAULTTONULL)
            if not monitor:
                return None
            x, y = win32api.GetMonitorInfo(monitor)['Monitor'][:2]
            match = _screen_for_monitor(int(monitor))
            if match is None:
                return None
            logical, ratio = match
            # 选屏需要整数矩形，实际换算仍用原始边界，避免两次取整。
            left, top, right, bottom = edges
            return Rect(
                logical.x() + round((left - x) / ratio),
                logical.y() + round((top - y) / ratio),
                logical.x() + round((right - x) / ratio),
                logical.y() + round((bottom - y) / ratio),
            )
        except (win32api.error, OSError, RuntimeError, KeyError, TypeError, ValueError, OverflowError):
            return None
