"""点位标记的矢量绘制与按需缓存：小地图、大地图浮层与设置页图例共用同一套方案 1 v2 图标。

全部 11 类点位均以纯代码矢量路径在 ``[-12, 12] × [-12, 12]`` 标准坐标系中绘制，
保留实机容器的轮廓比例与高反差双色特征，外圈加粗深色描边以适配暗亮底图；
条件点在图标外侧叠加金色虚线环，与固定点位区分。
"""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)

MINIMAP_ICON_SIZE: float = 14.0
"""局内小地图点位图标逻辑边长（1080p 像素）。"""

BIGMAP_ICON_SIZE: float = 22.0
"""局内大地图点位图标逻辑边长（1080p 像素）。"""

LEGEND_ICON_SIZE: float = 28.0
"""设置页图例与点位选择页默认图标边长（逻辑像素）。"""

MARKER_RADIUS: float = MINIMAP_ICON_SIZE / 2.0
"""小地图点位基准半径（1080p 像素），用于可视范围裁切余量计算。"""

STYLE_NONE: int = 0
"""固定点位：仅绘制图标本体，无外环与背景卡片。"""

STYLE_ROTATING: int = 1 << 0
"""条件点：在图标外侧叠加金色虚线环。"""

STYLE_BADGE: int = 1 << 1
"""图例卡片样式：在深色圆角方底居中绘制图标，供设置页明暗主题复用。"""

_HALO_COLOR = QColor('#090e16')
_INK_COLOR = QColor('#0d1420')
_HI_COLOR = QColor('#f7fbff')

_BADGE_BG_COLOR = QColor(24, 29, 36)
_BADGE_BORDER_COLOR = QColor(120, 145, 175, 72)

_ROTATING_HALO_COLOR = QColor(9, 14, 22, 170)
_ROTATING_RING_COLOR = QColor(255, 224, 118, 225)

_MAX_CACHE_ENTRIES: int = 512
_PIXMAP_CACHE: OrderedDict[tuple[str, int, int, int], QPixmap] = OrderedDict()

KIND_DRAW_PRIORITY: dict[str, int] = {
    'luggage': 0,
    'crates': 0,
    'trash': 1,
    'medical': 1,
    'briefcase': 4,
    'gear': 4,
    'data_chassis': 4,
    'server_rack': 4,
    'workstation': 4,
    'mechanical': 5,
    'electronic': 5,
}
"""浮层重叠绘制顺序：数值越大越靠上，避免普通容器遮挡高价值保险箱。"""


def _pen(color: QColor | str, width: float) -> QPen:
    """构造圆头圆角实线画笔，与矢量路径风格保持一致。"""
    qcolor = color if isinstance(color, QColor) else QColor(color)
    return QPen(
        qcolor,
        width,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )


def _rr_path(x: float, y: float, w: float, h: float, r: float) -> QPainterPath:
    """圆角矩形路径，圆角半径自动钳位到宽高一半以内。"""
    rad = min(r, w / 2.0, h / 2.0)
    path = QPainterPath()
    path.addRoundedRect(QRectF(x, y, w, h), rad, rad)
    return path


def _poly_path(points: list[tuple[float, float]]) -> QPainterPath:
    """顶点序列构造闭合多边形路径。"""
    path = QPainterPath()
    path.moveTo(points[0][0], points[0][1])
    for px, py in points[1:]:
        path.lineTo(px, py)
    path.closeSubpath()
    return path


def _polyline_path(points: list[tuple[float, float]]) -> QPainterPath:
    """顶点序列构造开放折线路径。"""
    path = QPainterPath()
    path.moveTo(points[0][0], points[0][1])
    for px, py in points[1:]:
        path.lineTo(px, py)
    return path


def _draw_shell(
    painter: QPainter, path: QPainterPath, fill: str, outer_w: float,
) -> None:
    """先描粗深色外边再填充主色，让内侧描边被填充覆盖，外侧形成利落轮廓。"""
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_pen(_HALO_COLOR, outer_w))
    painter.drawPath(path)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(fill))
    painter.drawPath(path)


def _fill_rect(
    painter: QPainter, x: float, y: float, w: float, h: float, color: QColor | str,
) -> None:
    """填充无描边矩形。"""
    qcolor = color if isinstance(color, QColor) else QColor(color)
    painter.fillRect(QRectF(x, y, w, h), qcolor)


def _fill_circle(
    painter: QPainter, cx: float, cy: float, radius: float, color: QColor | str,
) -> None:
    """填充无描边实心圆。"""
    qcolor = color if isinstance(color, QColor) else QColor(color)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(qcolor)
    painter.drawEllipse(QPointF(cx, cy), radius, radius)


def _draw_electronic(painter: QPainter, outer_w: float) -> None:
    """电子保险箱（方案 B · 实机三灯忠实还原版）：深炭主体 + 左右亮银白厚护框 + 白芯炽红屏与双底灯 + 右上电光蓝点。"""
    shell = _rr_path(-10.7, -7.1, 21.4, 14.2, 2.6)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_pen('#080d14', outer_w + 0.3))
    painter.drawPath(shell)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor('#1b2636'))
    painter.drawPath(shell)

    # 顶部与底部微亮冰银边线，防止暗底融合
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_pen('#9bb2ca', 1.1))
    painter.drawPath(_rr_path(-10.2, -6.6, 20.4, 13.2, 2.2))

    # 左右厚实亮银白金属护框及内侧斜切阴影线
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor('#e4edf7'))
    painter.drawPath(_rr_path(-10.3, -6.6, 3.5, 13.2, 1.8))
    painter.drawPath(_rr_path(6.8, -6.6, 3.5, 13.2, 1.8))
    _fill_rect(painter, -7.5, -5.6, 0.9, 11.2, '#8fa4bc')
    _fill_rect(painter, 6.6, -5.6, 0.9, 11.2, '#8fa4bc')

    # 顶部左右暗色卡扣
    _fill_rect(painter, -5.8, -7.2, 2.6, 2.0, '#0d141e')
    _fill_rect(painter, 3.2, -7.2, 2.6, 2.0, '#0d141e')

    # 正中超大白芯炽红发光电子屏 + 屏底细红亮灯线
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor('#ff3859'))
    painter.drawPath(_rr_path(-5.2, -4.8, 10.4, 6.6, 1.6))
    painter.setBrush(QColor('#ffffff'))
    painter.drawPath(_rr_path(-3.9, -3.7, 7.8, 4.4, 1.0))
    _fill_rect(painter, -3.6, 2.1, 7.2, 0.9, '#ff6b82')

    # 底部左右双横向发光灯条（霓虹红光晕 + 纯白灯芯）
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor('#ff3355'))
    painter.drawPath(_rr_path(-9.2, 3.2, 6.4, 2.7, 1.0))
    painter.drawPath(_rr_path(2.8, 3.2, 6.4, 2.7, 1.0))
    painter.setBrush(QColor('#ffffff'))
    painter.drawPath(_rr_path(-8.4, 3.8, 4.8, 1.4, 0.6))
    painter.drawPath(_rr_path(3.6, 3.8, 4.8, 1.4, 0.6))

    # 右上角电光蓝指示灯
    _fill_circle(painter, 8.1, -4.3, 1.5, '#24e0ff')


def _draw_mechanical(painter: QPainter, outer_w: float) -> None:
    """机械保险箱：立式方正暖橙红柜体 + 银灰门板与圆盘密码转盘。"""
    shell = _poly_path([
        (-8.4, -9.6), (8.4, -9.6), (8.4, 8.2), (6.8, 8.2),
        (6.8, 9.8), (3.8, 9.8), (3.8, 8.2), (-3.8, 8.2),
        (-3.8, 9.8), (-6.8, 9.8), (-6.8, 8.2), (-8.4, 8.2),
    ])
    _draw_shell(painter, shell, '#df5f3b', outer_w)

    panel = _rr_path(-6.0, -7.0, 12.0, 12.8, 1.5)
    painter.setBrush(QColor('#cfd9e3'))
    painter.setPen(_pen('#6e2816', 1.1))
    painter.drawPath(panel)

    _fill_circle(painter, 0.0, -0.6, 4.2, '#2a3340')
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_pen(_HI_COLOR, 1.4))
    painter.drawEllipse(QPointF(0.0, -0.6), 2.3, 2.3)
    painter.setPen(_pen(_HI_COLOR, 1.2))
    painter.drawLine(QPointF(-3.2, -0.6), QPointF(3.2, -0.6))
    painter.drawLine(QPointF(0.0, -3.8), QPointF(0.0, 2.6))


def _draw_gear(painter: QPainter, outer_w: float) -> None:
    """武备箱（方案 C）：小尺寸极简高对比白箱 + 左右金护边 + 粗红灯条。"""
    shell = _poly_path([
        (-8.2, -7.2), (8.2, -7.2), (10.5, -4.9), (10.5, 4.9),
        (8.2, 7.2), (-8.2, 7.2), (-10.5, 4.9), (-10.5, -4.9),
    ])
    _draw_shell(painter, shell, '#f1f6fc', outer_w)

    painter.save()
    painter.setClipPath(shell)

    # 左右高对比琥珀金护边（宽度克制，确保主体仍一眼看作“白箱”）
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor('#f0a726'))
    _fill_rect(painter, -10.8, -7.4, 3.8, 14.8, '#f0a726')
    _fill_rect(painter, 7.0, -7.4, 3.8, 14.8, '#f0a726')

    # 左右中段浅灰白凹槽，强化上下包角视觉节奏并区别电子保险箱整条银边
    _fill_rect(painter, -10.8, -2.0, 2.8, 4.0, '#e3ebf5')
    _fill_rect(painter, 8.0, -2.0, 2.8, 4.0, '#e3ebf5')

    # 护边内侧深琥珀分界线与顶部微高光
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_pen('#a6680f', 0.85))
    painter.drawLine(QPointF(-7.0, -7.2), QPointF(-7.0, 7.2))
    painter.drawLine(QPointF(7.0, -7.2), QPointF(7.0, 7.2))
    painter.setPen(_pen('#ffe08c', 0.75))
    painter.drawLine(QPointF(-9.8, -6.2), QPointF(-7.5, -6.2))
    painter.drawLine(QPointF(7.5, -6.2), QPointF(9.8, -6.2))

    # 极简下部中板色块（去噪，16px 不发糊）
    painter.setBrush(QColor('#ced9e6'))
    painter.setPen(_pen('#7b8fa6', 0.85))
    painter.drawPath(_rr_path(-4.6, -0.1, 9.2, 5.6, 0.85))

    painter.restore()

    # 顶中加粗高对比红警示灯条
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor('#1c2430'))
    painter.drawPath(_rr_path(-5.0, -5.95, 10.0, 4.05, 0.95))
    painter.setBrush(QColor('#ff1d36'))
    painter.drawPath(_rr_path(-4.2, -5.18, 8.4, 2.5, 0.65))
    _fill_rect(painter, -3.0, -4.68, 6.0, 0.6, '#ff8e9a')


def _draw_briefcase(painter: QPainter, outer_w: float) -> None:
    """公文包：暖棕扁平皮革公文包 + 顶部拱形提手 + 双亮金搭扣。"""
    shell = _poly_path([
        (-4.2, -5.2), (-4.2, -8.8), (4.2, -8.8), (4.2, -5.2),
        (9.8, -5.2), (9.8, 7.8), (-9.8, 7.8), (-9.8, -5.2),
    ])
    _draw_shell(painter, shell, '#b5733b', outer_w)

    _fill_rect(painter, -2.3, -7.3, 4.6, 2.1, _INK_COLOR)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_pen('#5c3412', 1.9))
    painter.drawLine(QPointF(-9.4, -0.2), QPointF(9.4, -0.2))
    _fill_rect(painter, -6.2, -2.0, 3.0, 4.0, '#ffd84d')
    _fill_rect(painter, 3.2, -2.0, 3.0, 4.0, '#ffd84d')


def _draw_data_chassis(painter: QPainter, outer_w: float) -> None:
    """数据机箱（黑水专属）：青蓝竖向机箱塔 + 双亮青发光数据条。"""
    _draw_shell(painter, _rr_path(-7.2, -10.0, 14.4, 20.0, 2.4), '#25a8c9', outer_w)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor('#0d2233'))
    painter.drawPath(_rr_path(-5.0, -7.4, 10.0, 14.8, 1.4))
    painter.setBrush(QColor('#9cfcff'))
    painter.drawPath(_rr_path(-3.6, -5.2, 7.2, 2.3, 0.7))
    painter.drawPath(_rr_path(-3.6, -1.0, 7.2, 2.3, 0.7))
    _fill_circle(painter, 0.0, 4.6, 1.7, '#53ffc6')


def _draw_server_rack(painter: QPainter, outer_w: float) -> None:
    """存盘机柜（黑水专属）：深蓝紫三层服务器机柜 + 存盘槽与状态灯。"""
    _draw_shell(painter, _rr_path(-8.2, -10.0, 16.4, 20.0, 2.2), '#5a66db', outer_w)
    for y in (-7.4, -1.9, 3.6):
        _fill_rect(painter, -5.8, y, 11.6, 3.8, '#14193b')
    _fill_rect(painter, -4.4, -6.2, 5.6, 1.5, '#8ef5ff')
    _fill_rect(painter, -4.4, -0.7, 5.6, 1.5, '#d3b8ff')
    _fill_rect(painter, -4.4, 4.8, 5.6, 1.5, '#8ef5ff')
    for cy in (-5.5, 0.0, 5.5):
        _fill_circle(painter, 3.8, cy, 1.1, '#73ffc9')


def _draw_workstation(painter: QPainter, outer_w: float) -> None:
    """工程电脑（黑水专属）：亮青宽屏显示器 + 示波折线 + 键盘底座。"""
    shell = _poly_path([
        (-9.6, -9.2), (9.6, -9.2), (9.6, 3.4), (2.4, 3.4),
        (2.4, 5.6), (8.8, 5.6), (9.8, 9.6), (-9.8, 9.6),
        (-8.8, 5.6), (-2.4, 5.6), (-2.4, 3.4), (-9.6, 3.4),
    ])
    _draw_shell(painter, shell, '#7fa0be', outer_w)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor('#47ebff'))
    painter.drawPath(_rr_path(-7.4, -7.0, 14.8, 8.2, 1.1))

    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_pen('#092438', 1.7))
    painter.drawPath(_polyline_path([
        (-5.4, -2.4), (-2.2, -2.4), (-0.4, -5.4),
        (1.8, -0.4), (3.6, -3.2), (5.6, -3.2),
    ]))
    _fill_rect(painter, -6.8, 6.8, 13.6, 1.6, '#142336')


def _draw_trash(painter: QPainter, outer_w: float) -> None:
    """垃圾桶：浅灰白/冰蓝梯形桶身 + 钴蓝斜翻盖顶帽。"""
    body = _poly_path([(-7.2, -3.2), (7.2, -3.2), (5.6, 9.6), (-5.6, 9.6)])
    _draw_shell(painter, body, '#dcebf7', outer_w)

    lid = _poly_path([
        (-8.8, -3.6), (-7.0, -7.8), (-2.6, -7.8), (-1.8, -9.8),
        (2.4, -9.8), (3.2, -7.8), (8.8, -5.8), (8.8, -2.6), (-8.8, -2.6),
    ])
    _draw_shell(painter, lid, '#2678ff', outer_w)

    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_pen('#6f8da8', 1.7))
    painter.drawLine(QPointF(-2.4, -0.2), QPointF(-1.9, 6.8))
    painter.drawLine(QPointF(2.4, -0.2), QPointF(1.9, 6.8))


def _draw_medical(painter: QPainter, outer_w: float) -> None:
    """医疗站：高挑正红竖柜 + 上方亮白十字 + 下方取物槽。"""
    _draw_shell(painter, _rr_path(-6.8, -10.2, 13.6, 20.4, 2.2), '#e83544', outer_w)
    _fill_rect(painter, -1.7, -7.4, 3.4, 9.2, _HI_COLOR)
    _fill_rect(painter, -4.6, -4.5, 9.2, 3.4, _HI_COLOR)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor('#5c1119'))
    painter.drawPath(_rr_path(-4.4, 4.2, 8.8, 3.4, 0.9))
    _fill_rect(painter, -2.6, 5.3, 5.2, 1.2, '#ffb5bc')


def _draw_luggage(painter: QPainter, outer_w: float) -> None:
    """行李箱与提包：酒红方箱 + 顶部拉杆 + 双浅米色竖绑带。"""
    shell = _poly_path([
        (-3.4, -5.6), (-3.4, -9.8), (3.4, -9.8), (3.4, -5.6),
        (8.0, -5.6), (8.0, 9.4), (-8.0, 9.4), (-8.0, -5.6),
    ])
    _draw_shell(painter, shell, '#b33450', outer_w)
    _fill_rect(painter, -1.7, -8.2, 3.4, 2.6, _INK_COLOR)
    _fill_rect(painter, -4.6, -5.2, 2.2, 14.2, '#f5dcba')
    _fill_rect(painter, 2.4, -5.2, 2.2, 14.2, '#f5dcba')


def _draw_crates(painter: QPainter, outer_w: float) -> None:
    """普通箱柜：暖木棕板条箱 + 外框边与斜撑木条。"""
    _draw_shell(painter, _rr_path(-8.4, -8.4, 16.8, 16.8, 1.8), '#c49258', outer_w)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_pen('#523415', 1.9))
    painter.drawRect(QRectF(-5.6, -5.6, 11.2, 11.2))
    painter.drawLine(QPointF(-5.2, 5.2), QPointF(5.2, -5.2))


_KIND_PAINTERS: dict[str, Callable[[QPainter, float], None]] = {
    'electronic': _draw_electronic,
    'mechanical': _draw_mechanical,
    'gear': _draw_gear,
    'briefcase': _draw_briefcase,
    'data_chassis': _draw_data_chassis,
    'server_rack': _draw_server_rack,
    'workstation': _draw_workstation,
    'trash': _draw_trash,
    'medical': _draw_medical,
    'luggage': _draw_luggage,
    'crates': _draw_crates,
}

SUPPORTED_KINDS: frozenset[str] = frozenset(_KIND_PAINTERS.keys())
"""支持绘制的点位类型键。"""

SUPPORTED_SHAPES: frozenset[str] = SUPPORTED_KINDS
"""与 ``SUPPORTED_KINDS`` 等价，供元数据校验使用。"""


def _draw_rotating_ring(painter: QPainter, size_px: float) -> None:
    """在图标外侧绘制金色虚线环，标示条件点。"""
    ring_r = size_px * 0.62
    pen_w = 1.2 if size_px <= 16.0 else 1.5
    dash_px, gap_px = (2.5, 2.2) if size_px <= 16.0 else (4.0, 3.0)

    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)

    halo_pen = QPen(
        _ROTATING_HALO_COLOR,
        pen_w + 1.2,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.FlatCap,
        Qt.PenJoinStyle.RoundJoin,
    )
    halo_pen.setDashPattern([dash_px / (pen_w + 1.2), gap_px / (pen_w + 1.2)])
    painter.setPen(halo_pen)
    painter.drawEllipse(QPointF(0.0, 0.0), ring_r, ring_r)

    ring_pen = QPen(
        _ROTATING_RING_COLOR,
        pen_w,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.FlatCap,
        Qt.PenJoinStyle.RoundJoin,
    )
    ring_pen.setDashPattern([dash_px / pen_w, gap_px / pen_w])
    painter.setPen(ring_pen)
    painter.drawEllipse(QPointF(0.0, 0.0), ring_r, ring_r)
    painter.restore()


def paint_marker_vector(
    painter: QPainter,
    kind: str,
    size_px: float = MINIMAP_ICON_SIZE,
    *,
    dashed: bool = False,
) -> None:
    """在当前画笔原点处直接矢量绘制方案 1 v2 图标。

    Args:
        painter: 已平移到目标中心的 ``QPainter``。
        kind: 点位类型键，见 ``SUPPORTED_KINDS``。
        size_px: 图标逻辑边长（像素）。
        dashed: 是否在图标外侧绘制条件点金色虚线环。

    Raises:
        ValueError: 点位类型键不在支持范围内。
    """
    draw_fn = _KIND_PAINTERS.get(kind)
    if draw_fn is None:
        raise ValueError(f'未知的标记类型：{kind}')

    if dashed:
        _draw_rotating_ring(painter, size_px)

    scale = size_px / 24.0
    outer_w = 3.5 if size_px <= 16.0 else (2.9 if size_px <= 24.0 else 2.5)
    painter.save()
    painter.scale(scale, scale)
    draw_fn(painter, outer_w)
    painter.restore()


def _sprite_canvas_size(size_px: float, style_flags: int) -> int:
    """计算容纳图标、外描边及可选虚线环且不裁切的偶数逻辑画布边长。"""
    if style_flags & STYLE_BADGE:
        return max(1, round(size_px))
    factor = 1.4 if (style_flags & STYLE_ROTATING) else 1.15
    raw = math.ceil(size_px * factor) + 4
    return raw + (raw % 2)


def _check_size(size_px: float, dpr: float) -> None:
    """同时限制逻辑边长与物理像素，避免异常倍率分配超大位图。"""
    if not 0 < size_px <= 128 or not 0 < dpr <= 8 or size_px * dpr > 256:
        raise ValueError('图标尺寸或倍率超出范围')


def _quantize_cache_key(
    kind: str, size_px: float, dpr: float, style_flags: int,
) -> tuple[str, int, int, int]:
    """生成 ``(kind, size_px, dpr, style_flags)`` 缓存键，避免浮点抖动导致缓存膨胀。"""
    _check_size(size_px, dpr)
    size_key = max(1, round(float(size_px) * 2.0))
    dpr_key = max(4, round(max(1.0, float(dpr)) * 4.0))
    return (kind, size_key, dpr_key, int(style_flags))


def render_marker_image(
    kind: str,
    size_px: float = MINIMAP_ICON_SIZE,
    dpr: float = 1.0,
    *,
    dashed: bool = False,
    style_flags: int = STYLE_NONE,
) -> QImage:
    """离屏渲染方案 1 v2 图标为透明底 ``QImage``（不依赖 GUI 事件循环）。

    Args:
        kind: 点位类型键，见 ``SUPPORTED_KINDS``。
        size_px: 逻辑尺寸（常规模式为图标本体边长；``STYLE_BADGE`` 模式为卡片总边长）。
        dpr: 设备像素比，下限钳位到 1.0。
        dashed: 是否绘制条件点虚线环（与 ``STYLE_ROTATING`` 等效）。
        style_flags: 样式位掩码，见 ``STYLE_ROTATING``、``STYLE_BADGE``。

    Returns:
        已设置 ``devicePixelRatio`` 的 ``QImage``。
    """
    if kind not in _KIND_PAINTERS:
        raise ValueError(f'未知的标记类型：{kind}')

    flags = int(style_flags) | (STYLE_ROTATING if dashed else STYLE_NONE)
    _check_size(size_px, dpr)
    ratio = max(1.0, float(dpr))
    canvas_px = _sprite_canvas_size(size_px, flags)
    pixel_size = max(1, round(canvas_px * ratio))
    actual_ratio = pixel_size / canvas_px

    image = QImage(pixel_size, pixel_size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    image.setDevicePixelRatio(actual_ratio)

    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    try:
        if flags & STYLE_BADGE:
            corner = max(4.0, canvas_px * 0.22)
            painter.setBrush(_BADGE_BG_COLOR)
            painter.setPen(QPen(_BADGE_BORDER_COLOR, 1.0))
            painter.drawRoundedRect(
                QRectF(0.5, 0.5, canvas_px - 1.0, canvas_px - 1.0), corner, corner,
            )
            inner_size = canvas_px * 0.72
        else:
            inner_size = float(size_px)

        painter.translate(canvas_px / 2.0, canvas_px / 2.0)
        paint_marker_vector(painter, kind, inner_size, dashed=bool(flags & STYLE_ROTATING))
    finally:
        painter.end()
    return image


def get_marker_pixmap(
    kind: str,
    size_px: float = MINIMAP_ICON_SIZE,
    dpr: float = 1.0,
    *,
    dashed: bool = False,
    style_flags: int = STYLE_NONE,
) -> QPixmap:
    """按 ``(kind, size_px, dpr, style_flags)`` 缓存并返回渲染好的 ``QPixmap``。"""
    if kind not in _KIND_PAINTERS:
        raise ValueError(f'未知的标记类型：{kind}')

    flags = int(style_flags) | (STYLE_ROTATING if dashed else STYLE_NONE)
    key = _quantize_cache_key(kind, size_px, dpr, flags)
    cached = _PIXMAP_CACHE.get(key)
    if cached is not None:
        _PIXMAP_CACHE.move_to_end(key)
        return cached

    quantized_size = key[1] / 2.0
    quantized_dpr = key[2] / 4.0
    image = render_marker_image(
        kind, quantized_size, quantized_dpr, style_flags=flags,
    )
    pixmap = QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(image.devicePixelRatio())

    _PIXMAP_CACHE[key] = pixmap
    if len(_PIXMAP_CACHE) > _MAX_CACHE_ENTRIES:
        _PIXMAP_CACHE.popitem(last=False)
    return pixmap


def clear_marker_cache() -> None:
    """清空图标 ``QPixmap`` 缓存。"""
    _PIXMAP_CACHE.clear()


def marker_cache_size() -> int:
    """返回当前已缓存的图标条目数。"""
    return len(_PIXMAP_CACHE)


def _infer_effective_dpr(painter: QPainter) -> float:
    """从画笔设备与当前缩放矩阵估算有效渲染倍率，防止高分屏放大时发虚。"""
    device = painter.device()
    base_dpr = float(device.devicePixelRatioF()) if device is not None else 1.0
    transform = painter.transform()
    scale = math.hypot(transform.m11(), transform.m12())
    return max(1.0, base_dpr * (scale if scale > 0.0 else 1.0))


def draw_marker(
    painter: QPainter,
    kind: str,
    center: QPointF,
    size_px: float = MINIMAP_ICON_SIZE,
    *,
    dashed: bool = False,
    dpr: float | None = None,
    use_cache: bool = True,
) -> None:
    """在指定中心点绘制方案 1 v2 点位标记，运行时优先复用缓存 ``QPixmap``。

    Args:
        painter: 目标画笔，沿用其当前的变换、裁剪与不透明度。
        kind: 点位类型键，见 ``SUPPORTED_KINDS``。
        center: 标记中心坐标。
        size_px: 图标逻辑边长（像素）。
        dashed: 是否叠加条件点金色虚线环。
        dpr: 显式传入有效设备像素比；缺省时由画笔设备与当前缩放推导。
        use_cache: 是否启用 ``QPixmap`` 缓存（无 ``QGuiApplication`` 时自动回退直绘）。
    """
    if kind not in _KIND_PAINTERS:
        raise ValueError(f'未知的标记类型：{kind}')

    if use_cache and QGuiApplication.instance() is not None:
        eff_dpr = _infer_effective_dpr(painter) if dpr is None else max(1.0, float(dpr))
        pixmap = get_marker_pixmap(kind, size_px, eff_dpr, dashed=dashed)
        ratio = pixmap.devicePixelRatio() or 1.0
        logical_w = pixmap.width() / ratio
        logical_h = pixmap.height() / ratio
        target = QRectF(
            center.x() - logical_w / 2.0,
            center.y() - logical_h / 2.0,
            logical_w,
            logical_h,
        )
        painter.drawPixmap(target, pixmap, QRectF(0.0, 0.0, pixmap.width(), pixmap.height()))
        return

    painter.save()
    painter.translate(center)
    paint_marker_vector(painter, kind, size_px, dashed=dashed)
    painter.restore()
