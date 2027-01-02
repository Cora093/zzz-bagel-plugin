"""标注浮层窗口：盖在游戏自带的小地图上，把宝箱点位画在对应位置，点击穿透。"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import (
    QPainter,
    QPainterPath,
    QPaintEvent,
)

from .footprints import FootprintTracker
from .marker_data import KIND_STYLES
from .markers import KIND_DRAW_PRIORITY, MINIMAP_ICON_SIZE, draw_marker
from .overlay_window import STANDARD_HEIGHT, STANDARD_WIDTH, GameOverlayWindow

if TYPE_CHECKING:
    from one_dragon.base.geometry.rectangle import Rect
    from zzz_od.context.zzz_context import ZContext

    from .marker_data import TreasurePoint
    from .radar_thread import RadarFrame
    from .settings import RadarSettings

MAP_RADIUS: float = 96.0
"""游戏小地图圆形视野的半径（1080p 像素），点位只画在圆内。"""


class RadarWindow(GameOverlayWindow):
    """与游戏小地图重合的透明窗口。

    游戏小地图朝北固定、以玩家为圆心，一个小地图像素对应一个贝果统一楼层画布像素，
    所以点位相对玩家的偏移不用旋转或缩放，直接按像素画上去就和小地图对齐。
    """

    def __init__(self, ctx: ZContext, settings: RadarSettings, minimap_rect: Rect) -> None:
        """
        Args:
            ctx: 运行上下文，用来取游戏窗口。
            settings: 初始显示参数。
            minimap_rect: 游戏小地图在 1080p 画面里的位置，与贝果定位用的是同一块区域。
        """
        super().__init__(ctx, settings)
        self.setWindowTitle('贝果宝箱雷达-小地图')
        self._minimap_rect: Rect = minimap_rect
        self._points: dict[str, list[TreasurePoint]] = {}
        self._frame: RadarFrame | None = None
        self._footprints: FootprintTracker = FootprintTracker(settings.footprint_radius)

    @property
    def footprints(self) -> FootprintTracker:
        """足迹记录，大地图标注共用它来淡化走近过的点位。"""
        return self._footprints

    def apply_settings(self, settings: RadarSettings) -> None:
        """更新显示参数并立即生效。"""
        was_enabled = self._settings.footprint_enabled
        if was_enabled and not settings.footprint_enabled:
            self._footprints.clear()
        super().apply_settings(settings)

    def set_points(self, points: dict[str, list[TreasurePoint]]) -> None:
        """设置各地图的点位，键是贝果地图标识；按视觉优先级排序避免杂箱盖住高价值容器。"""
        self._points = {
            map_id: sorted(items, key=lambda pt: KIND_DRAW_PRIORITY.get(pt.kind, 0))
            for map_id, items in points.items()
        }
        self.update()

    def clear_footprints(self) -> None:
        """清空足迹，已走近过的点位恢复正常显示。"""
        self._footprints.clear()
        self.update()

    def set_big_map_open(self, is_open: bool) -> None:
        """大地图盖住小地图期间，足迹的「多久没定位」计时暂停，免得开久了被当成换了一局。"""
        if is_open:
            self._footprints.pause(time.monotonic())
        else:
            self._footprints.resume(time.monotonic())

    def set_frame(self, frame: RadarFrame | None) -> None:
        """更新玩家定位；None 表示当前没有定位。"""
        self._frame = frame
        if self._settings.footprint_enabled:
            points = self._points.get(frame.map_id, []) if frame is not None else []
            self._footprints.update_frame(frame, points)
        # 窗口位置由定时器跟随；只在需要显示或隐藏时才立刻处理，省掉高频帧里的窗口查询
        if frame is None or not self.isVisible():
            self._follow_game_window()
        self.update()

    def _discard_frame(self) -> None:
        if self._frame is not None:
            self._frame = None
            self._footprints.mark_lost()
            self.update()

    def _wants_visible(self, game_active: bool) -> bool:
        return game_active and self._frame is not None

    def _target_geometry(self, game: Rect) -> tuple[float, float, float, float]:
        """按截图的两个轴分别缩放。"""
        minimap = self._minimap_rect
        return (
            game.x1 + game.width * minimap.x1 / STANDARD_WIDTH,
            game.y1 + game.height * minimap.y1 / STANDARD_HEIGHT,
            game.x1 + game.width * minimap.x2 / STANDARD_WIDTH,
            game.y1 + game.height * minimap.y2 / STANDARD_HEIGHT,
        )

    def paintEvent(self, event: QPaintEvent) -> None:
        """以窗口中心（玩家位置）为原点，按 1080p 像素画圆内的宝箱点。"""
        painter = QPainter(self)
        self._clear_transparent(painter, event.rect())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setOpacity(self._settings.opacity / 100.0)
        painter.translate(self.width() / 2.0, self.height() / 2.0)
        ratio = self.width() / self._minimap_rect.width
        vertical = self.height() / self._minimap_rect.height
        painter.scale(ratio, vertical)

        if self._frame is not None:
            eff_dpr = max(1.0, float(self.devicePixelRatioF()) * max(ratio, vertical))
            self._draw_points(painter, self._frame, eff_dpr)

    def _draw_points(self, painter: QPainter, frame: RadarFrame, eff_dpr: float) -> None:
        """画当前楼层圆内被选中类型的宝箱点；点位与玩家的画布坐标差就是小地图上的像素差。"""
        clip = QPainterPath()
        clip.addEllipse(QRectF(-MAP_RADIUS, -MAP_RADIUS, MAP_RADIUS * 2, MAP_RADIUS * 2))
        painter.setClipPath(clip)

        player_x, player_y = frame.position
        reach = (MAP_RADIUS + MINIMAP_ICON_SIZE) ** 2
        settings = self._settings
        normal_opacity = settings.opacity / 100.0
        visited_opacity = normal_opacity * settings.footprint_opacity / 100.0
        footprints = (
            self._footprints
            if settings.footprint_enabled and self._footprints.map_id == frame.map_id
            else None
        )
        for point in self._points.get(frame.map_id, ()):
            if (
                point.floor != frame.floor
                or point.kind not in settings.kinds
                or point.kind not in KIND_STYLES
            ):
                continue
            dx = point.x - player_x
            dy = point.y - player_y
            if dx * dx + dy * dy > reach:
                continue
            visited = footprints is not None and footprints.is_visited(point.point_id)
            painter.setOpacity(visited_opacity if visited else normal_opacity)
            draw_marker(
                painter,
                point.kind,
                QPointF(dx, dy),
                MINIMAP_ICON_SIZE,
                dashed=point.random_spawn,
                dpr=eff_dpr,
            )
