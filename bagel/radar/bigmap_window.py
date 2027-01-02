"""大地图标注浮层：盖满游戏画面，把宝箱点位画在局内大地图的对应位置，点击穿透。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QPainter, QPainterPath, QPaintEvent

from .bigmap_registration import SCREEN_HEIGHT, SCREEN_WIDTH, UI_RECTS
from .marker_data import KIND_STYLES
from .markers import BIGMAP_ICON_SIZE, KIND_DRAW_PRIORITY, draw_marker
from .overlay_window import GameOverlayWindow

if TYPE_CHECKING:
    from one_dragon.base.geometry.rectangle import Rect
    from zzz_od.context.zzz_context import ZContext

    from .bigmap_registration import BigMapPose
    from .footprints import FootprintTracker
    from .marker_data import TreasurePoint
    from .settings import RadarSettings

BIG_MARKER_RADIUS: float = BIGMAP_ICON_SIZE / 2.0
"""大地图上标记的基准半径（1080p 像素）；大地图画面大，比小地图上的标记画得大一些。"""


def _map_area_clip() -> QPainterPath:
    """整个画面扣掉界面面板：点位只画在地图上，不盖住面板。"""
    clip = QPainterPath()
    clip.addRect(QRectF(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT))
    for left, top, right, bottom in UI_RECTS:
        panel = QPainterPath()
        panel.addRect(QRectF(left, top, right - left, bottom - top))
        clip = clip.subtracted(panel)
    return clip


class BigMapWindow(GameOverlayWindow):
    """与游戏画面重合的透明窗口，只在大地图打开并配准成功时显示。

    配准给出 ``(map_id, floor)`` 统一画布到大地图 1080p 屏幕坐标的变换，
    点位按楼层筛选后直接投影，再按游戏画面实际宽度缩放。
    """

    def __init__(self, ctx: ZContext, settings: RadarSettings, footprints: FootprintTracker) -> None:
        """
        Args:
            ctx: 运行上下文，用来取游戏窗口。
            settings: 初始显示参数。
            footprints: 小地图雷达记录的足迹，用来淡化走近过的点位。
        """
        super().__init__(ctx, settings)
        self.setWindowTitle('贝果宝箱雷达-大地图')
        self._footprints: FootprintTracker = footprints
        self._points: dict[str, list[TreasurePoint]] = {}
        self._pose: BigMapPose | None = None
        self._clip: QPainterPath = _map_area_clip()

    def set_points(self, points: dict[str, list[TreasurePoint]]) -> None:
        """设置各地图的点位，键是贝果地图标识；按视觉优先级排序避免杂箱盖住高价值容器。"""
        self._points = {
            map_id: sorted(items, key=lambda pt: KIND_DRAW_PRIORITY.get(pt.kind, 0))
            for map_id, items in points.items()
        }
        self.update()

    def set_pose(self, pose: BigMapPose | None) -> None:
        """更新大地图配准结果；None 表示大地图已关闭或没配准上。"""
        if self._pose == pose:
            return
        self._pose = pose
        # 窗口位置由定时器跟随；只在需要显示或隐藏时才立刻处理，省掉高频帧里的窗口查询
        if pose is None or not self.isVisible():
            self._follow_game_window()
        self.update()

    def _discard_frame(self) -> None:
        self._pose = None

    def _wants_visible(self, game_active: bool) -> bool:
        """游戏在前台、开关打开且大地图已配准才显示。"""
        return game_active and self._pose is not None and self._settings.big_map_enabled

    def _target_geometry(self, game: Rect) -> tuple[int, int, int, int]:
        """盖满整个游戏画面。"""
        return game.x1, game.y1, game.x2, game.y2

    def paintEvent(self, event: QPaintEvent) -> None:
        """把当前楼层被选中类型的点位投影到大地图上画出来。"""
        painter = QPainter(self)
        self._clear_transparent(painter, event.rect())
        pose = self._pose
        if pose is None:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        ratio = self.width() / SCREEN_WIDTH
        vertical = self.height() / SCREEN_HEIGHT
        painter.scale(ratio, vertical)
        painter.setClipPath(self._clip)

        settings = self._settings
        normal_opacity = settings.opacity / 100.0
        visited_opacity = normal_opacity * settings.footprint_opacity / 100.0
        # 足迹属于别的地图时不能拿来判断
        footprints = (
            self._footprints
            if settings.footprint_enabled and self._footprints.map_id == pose.map_id
            else None
        )
        eff_dpr = max(1.0, float(self.devicePixelRatioF()) * max(ratio, vertical))
        margin = BIGMAP_ICON_SIZE
        for point in self._points.get(pose.map_id, ()):
            if (
                point.floor != pose.floor
                or point.kind not in settings.kinds
                or point.kind not in KIND_STYLES
            ):
                continue
            x, y = pose.project(point.x, point.y)
            if not -margin <= x <= SCREEN_WIDTH + margin or not -margin <= y <= SCREEN_HEIGHT + margin:
                continue
            visited = footprints is not None and footprints.is_visited(point.point_id)
            painter.setOpacity(visited_opacity if visited else normal_opacity)
            draw_marker(
                painter,
                point.kind,
                QPointF(x, y),
                BIGMAP_ICON_SIZE,
                dashed=point.random_spawn,
                dpr=eff_dpr,
            )
