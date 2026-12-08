"""浮层窗口基类：透明、置顶、点击穿透，并跟随游戏窗口；小地图雷达和大地图标注共用。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from one_dragon.base.geometry.rectangle import Rect
from one_dragon_qt.overlay.utils import win32_utils
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QShowEvent
from PySide6.QtWidgets import QWidget

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext

    from .settings import RadarSettings

STANDARD_WIDTH: float = 1920.0
"""界面坐标按 1080p 给出，按游戏画面实际宽度等比缩放。"""

FOLLOW_INTERVAL_MS: int = 150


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
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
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
            self._apply_capture_affinity()
        self.update()

    def showEvent(self, event: QShowEvent) -> None:
        """窗口真正创建后设置点击穿透和截图可见性。"""
        super().showEvent(event)
        win32_utils.set_window_click_through(int(self.winId()), True)
        self._apply_capture_affinity()

    def _apply_capture_affinity(self) -> None:
        """按设置决定浮层是否排除在截图之外；排除后不会盖住贝果定位用的画面。"""
        win32_utils.set_window_display_affinity(int(self.winId()), self._settings.hide_from_capture)

    def _wants_visible(self, game_active: bool) -> bool:
        """当前是否应该显示；子类按自己的状态决定。"""
        raise NotImplementedError

    def _target_geometry(self, game: Rect) -> tuple[int, int, int, int]:
        """窗口的 (x, y, 宽, 高)，Qt 逻辑坐标；``game`` 是游戏画面在桌面上的位置。"""
        raise NotImplementedError

    def _follow_game_window(self) -> None:
        """盖到游戏画面上；游戏不可见，或子类不需要显示时隐藏。"""
        rect = self._game_rect()
        controller = getattr(self._ctx, 'controller', None)
        game_win = getattr(controller, 'game_win', None) if controller is not None else None
        active = game_win is not None and bool(game_win.is_win_active)
        if rect is None or not self._wants_visible(active):
            if self.isVisible():
                self.hide()
            return

        x, y, width, height = self._target_geometry(self._to_qt_rect(rect))
        self.setGeometry(x, y, max(1, width), max(1, height))
        if not self.isVisible():
            self.show()

    def _game_rect(self) -> Rect | None:
        """游戏画面在桌面上的位置；窗口不存在、最小化或不可见时为 None。"""
        controller = getattr(self._ctx, 'controller', None)
        game_win = getattr(controller, 'game_win', None) if controller is not None else None
        if game_win is None or not game_win.is_win_valid:
            return None
        hwnd = game_win.get_hwnd()
        if hwnd is None or win32_utils.is_window_minimized(hwnd):
            return None
        if not win32_utils.is_window_visible(hwnd):
            return None
        rect = game_win.win_rect
        if rect is None or rect.width <= 0 or rect.height <= 0:
            return None
        # 最小化的窗口会报告停靠坐标
        if rect.x1 <= -30000 and rect.y1 <= -30000:
            return None
        return rect

    @staticmethod
    def _to_qt_rect(rect: Rect) -> Rect:
        """物理像素换成 Qt 逻辑坐标，高 DPI 缩放下才不会错位。"""
        screen = QGuiApplication.screenAt(QPoint(int(rect.x1), int(rect.y1)))
        if screen is None or not win32_utils.is_process_dpi_aware():
            return rect
        dpr = float(screen.devicePixelRatio() or 1.0)
        if dpr <= 1.01:
            return rect
        return Rect(
            round(rect.x1 / dpr),
            round(rect.y1 / dpr),
            round((rect.x1 + rect.width) / dpr),
            round((rect.y1 + rect.height) / dpr),
        )
