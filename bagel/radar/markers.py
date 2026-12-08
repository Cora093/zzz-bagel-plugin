"""点位标记的形状绘制：雷达浮层、大地图浮层与设置页图例共用同一套，保证图例和局内一致。

小地图上点很小，只靠颜色很难分清，所以每类点位同时有独立的形状和颜色：
形状是主要区分手段，颜色相近时看形状；外圈白边加黑色描边，保证在任何底色上都看得清。
白边是实线表示固定刷新，虚线表示概率刷新。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen, QPolygonF

MARKER_RADIUS: float = 5.5
"""标记的基准半径（1080p 像素）；各形状按它换算，视觉面积大致相同。"""

DASH_PATTERN: list[float] = [1.4, 1.2]
"""虚线白边的「线段、空隙」长度，单位是白边的线宽。"""

SUPPORTED_SHAPES: frozenset[str] = frozenset({
    'circle',
    'dot',
    'ring',
    'square',
    'diamond',
    'diamond_dot',
    'triangle',
    'triangle_down',
    'pentagon',
    'hexagon',
    'octagon',
    'star',
    'star4',
    'cross',
    'x',
    'pill',
    'shield',
    'chevron',
    'flag',
    'bolt',
})
"""所有受支持的矢量标记形状名。"""


def _polygon(vertices: list[tuple[float, float]]) -> QPainterPath:
    """顶点列表 → 闭合多边形路径。"""
    path = QPainterPath()
    path.addPolygon(QPolygonF([QPointF(x, y) for x, y in vertices]))
    path.closeSubpath()
    return path


def _regular(sides: int, radius: float, start_degree: float) -> list[tuple[float, float]]:
    """正多边形顶点，起点角度按屏幕坐标（y 向下）顺时针算。"""
    return [
        (
            radius * math.cos(math.radians(start_degree + 360.0 * i / sides)),
            radius * math.sin(math.radians(start_degree + 360.0 * i / sides)),
        )
        for i in range(sides)
    ]


def _star(points: int, outer_radius: float, inner_radius: float, start_degree: float) -> list[tuple[float, float]]:
    """星形交替内外顶点列表。"""
    outer = _regular(points, outer_radius, start_degree)
    inner = _regular(points, inner_radius, start_degree + 180.0 / points)
    return [vertex for pair in zip(outer, inner, strict=True) for vertex in pair]


def _plus(arm: float, half_width: float, rotate_degree: float) -> list[tuple[float, float]]:
    """加号（旋转 45° 即叉号）的 12 个顶点。"""
    a, w = arm, half_width
    base = [
        (-w, -a), (w, -a), (w, -w), (a, -w), (a, w), (w, w),
        (w, a), (-w, a), (-w, w), (-a, w), (-a, -w), (-w, -w),
    ]
    cos_r = math.cos(math.radians(rotate_degree))
    sin_r = math.sin(math.radians(rotate_degree))
    return [(x * cos_r - y * sin_r, x * sin_r + y * cos_r) for x, y in base]


def marker_path(shape: str, radius: float = MARKER_RADIUS) -> QPainterPath:
    """以原点为中心的矢量形状路径。

    Args:
        shape: 形状名，见 ``SUPPORTED_SHAPES``。
        radius: 基准半径。

    Raises:
        ValueError: 形状名不认识。
    """
    path = QPainterPath()
    if shape == 'circle':
        path.addEllipse(QPointF(0, 0), radius, radius)
        return path
    if shape == 'dot':
        r = radius * 0.72
        path.addEllipse(QPointF(0, 0), r, r)
        return path
    if shape == 'ring':
        path.addEllipse(QPointF(0, 0), radius, radius)
        path.addEllipse(QPointF(0, 0), radius * 0.4, radius * 0.4)
        return path
    if shape == 'square':
        half = radius * 0.85
        return _polygon([(-half, -half), (half, -half), (half, half), (-half, half)])
    if shape == 'diamond':
        vertex = radius * 1.3
        return _polygon([(0, -vertex), (vertex, 0), (0, vertex), (-vertex, 0)])
    if shape == 'diamond_dot':
        outer = radius * 1.35
        inner = radius * 0.48
        path = _polygon([(0, -outer), (outer, 0), (0, outer), (-outer, 0)])
        path.addPolygon(QPolygonF([
            QPointF(0, -inner), QPointF(inner, 0), QPointF(0, inner), QPointF(-inner, 0),
        ]))
        path.closeSubpath()
        return path
    if shape == 'triangle':
        return _polygon(_regular(3, radius * 1.5, -90.0))
    if shape == 'triangle_down':
        return _polygon(_regular(3, radius * 1.5, 90.0))
    if shape == 'pentagon':
        return _polygon(_regular(5, radius * 1.15, -90.0))
    if shape == 'hexagon':
        return _polygon(_regular(6, radius * 1.05, 0.0))
    if shape == 'octagon':
        return _polygon(_regular(8, radius * 1.05, 22.5))
    if shape == 'star':
        return _polygon(_star(5, radius * 1.45, radius * 0.87, -90.0))
    if shape == 'star4':
        return _polygon(_star(4, radius * 1.45, radius * 0.56, -90.0))
    if shape == 'cross':
        return _polygon(_plus(radius * 1.3, radius * 0.4, 0.0))
    if shape == 'x':
        return _polygon(_plus(radius * 1.3, radius * 0.4, 45.0))
    if shape == 'pill':
        w = radius * 0.72
        h = radius * 1.22
        path.addRoundedRect(QRectF(-w, -h, w * 2, h * 2), w, w)
        return path
    if shape == 'shield':
        r = radius
        return _polygon([
            (-r * 0.92, -r * 0.95),
            (r * 0.92, -r * 0.95),
            (r * 0.92, r * 0.12),
            (0.0, r * 1.22),
            (-r * 0.92, r * 0.12),
        ])
    if shape == 'chevron':
        r = radius
        return _polygon([
            (0.0, -r * 1.22),
            (r * 1.08, r * 0.15),
            (r * 0.55, r * 0.15),
            (0.0, -r * 0.52),
            (-r * 0.55, r * 0.15),
            (-r * 1.08, r * 0.15),
        ])
    if shape == 'flag':
        r = radius
        return _polygon([
            (-r * 0.78, -r * 1.15),
            (r * 1.02, -r * 0.52),
            (-r * 0.35, r * 0.15),
            (-r * 0.35, r * 1.15),
            (-r * 0.78, r * 1.15),
        ])
    if shape == 'bolt':
        r = radius
        return _polygon([
            (r * 0.22, -r * 1.3),
            (-r * 0.85, r * 0.05),
            (-r * 0.08, r * 0.05),
            (-r * 0.32, r * 1.3),
            (r * 0.85, -r * 0.12),
            (r * 0.08, -r * 0.12),
        ])
    raise ValueError(f'未知的标记形状：{shape}')


def draw_marker(
    painter: QPainter,
    shape: str,
    color: str,
    center: QPointF,
    radius: float = MARKER_RADIUS,
    dashed: bool = False,
) -> None:
    """画一个标记：黑色外描边 + 白色细边 + 彩色填充。

    Args:
        painter: 目标画笔，沿用它当前的变换、裁剪和不透明度。
        shape: 形状名，见 ``SUPPORTED_SHAPES``。
        color: 填充色，如 ``#3FA9FF``。
        center: 标记中心。
        radius: 基准半径。
        dashed: 白边画成虚线，表示概率刷新；黑色外描边仍是实线，轮廓不变。
    """
    path = marker_path(shape, radius)
    path.translate(center)
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(
        QColor(0, 0, 0, 220), radius * 0.65,
        Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin,
    ))
    painter.drawPath(path)
    border = QPen(
        QColor(255, 255, 255, 240), radius * 0.3,
        Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin,
    )
    if dashed:
        border.setCapStyle(Qt.PenCapStyle.FlatCap)
        border.setDashPattern(DASH_PATTERN)
    painter.setPen(border)
    painter.setBrush(QBrush(QColor(color)))
    painter.drawPath(path)
    painter.restore()
