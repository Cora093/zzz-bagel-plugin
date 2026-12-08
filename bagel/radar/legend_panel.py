"""宝箱雷达点位图例：按分组展示全部 37 类点位的矢量形状、颜色、黑水标签与边框含义。"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentStyleSheet,
    StrongBodyLabel,
    setCustomStyleSheet,
)

from .duke_data import KIND_GROUPS, KIND_STYLES, KindStyle
from .markers import draw_marker

ICON_SIZE: int = 28
"""图例图标默认边长（逻辑像素）。"""

ICON_SCALE: float = 1.4
"""图例里标记相对局内 1080p 的放大倍数，方便在设置页分辨细小形状。"""

COLUMNS: int = 3
"""图例每行显示的列数。"""

BLACKWATER_BADGE_TEXT: str = '黑水'
"""仅黑水基地出现的点位在界面上的简短标签。"""

BLACKWATER_TOOLTIP: str = '仅黑水基地'
"""仅黑水基地点位的悬停说明。"""

# 参照主程序 ComboBoxSettingCard 的截图方式选项标签（灰底圆角胶囊、无边框、明暗主题文字色），
# 并将左右内边距由 10px 收紧到 6px 以适配紧凑的多列点位网格。
_BADGE_FONT: str = "12px 'Segoe UI', 'Microsoft YaHei', 'PingFang SC'"
_BADGE_STYLES: tuple[str, str] = (
    'QLabel#blackwaterBadge { color: #333333; background-color: rgba(128, 128, 128, 76); '
    f'border: none; border-radius: 10px; padding: 0px 6px; font: {_BADGE_FONT}; }}',
    'QLabel#blackwaterBadge { color: white; background-color: rgba(128, 128, 128, 76); '
    f'border: none; border-radius: 10px; padding: 0px 6px; font: {_BADGE_FONT}; }}',
)
"""黑水标签明暗主题样式。"""


def make_blackwater_badge(parent: QWidget) -> QLabel:
    """创建统一的「黑水」标签胶囊，供图例与点位筛选复用。"""
    badge = QLabel(BLACKWATER_BADGE_TEXT, parent)
    badge.setObjectName('blackwaterBadge')
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    # 固定高度，避免在水平卡片布局中被拉伸成竖方块。
    badge.setFixedHeight(20)
    badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    badge.setToolTip(BLACKWATER_TOOLTIP)
    # 先登记到 Fluent 样式系统，自定义明暗样式才能随主题切换生效。
    FluentStyleSheet.LABEL.apply(badge)
    setCustomStyleSheet(badge, _BADGE_STYLES[0], _BADGE_STYLES[1])
    return badge


def render_icon(
    style: KindStyle,
    device_ratio: float,
    dashed: bool = False,
    icon_size: int = ICON_SIZE,
) -> QPixmap:
    """把一类点位的标记画在深色圆角底上，模拟游戏小地图底色以保证明暗主题均清晰。

    Args:
        style: 点位样式。
        device_ratio: 屏幕缩放比，下限钳位到 1.0 以兼容无头离屏渲染。
        dashed: 是否画成虚线白边（概率刷新）。
        icon_size: 图标逻辑边长（像素）。

    Returns:
        已设置 DPI 缩放比的 ``QPixmap``。
    """
    ratio = max(1.0, float(device_ratio))
    pixel_size = max(1, round(icon_size * ratio))
    pixmap = QPixmap(pixel_size, pixel_size)
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(38, 46, 58))
    corner = max(3.0, icon_size * 0.2)
    painter.drawRoundedRect(QRectF(0, 0, icon_size, icon_size), corner, corner)
    painter.translate(icon_size / 2.0, icon_size / 2.0)
    scale = ICON_SCALE * (icon_size / ICON_SIZE)
    painter.scale(scale, scale)
    draw_marker(painter, style.shape, style.color, QPointF(0, 0), dashed=dashed)
    painter.end()
    return pixmap


class LegendPanel(QWidget):
    """分组点位图例：渲染全部 37 类点位的真实矢量图标、「黑水」标签与边框含义。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        """
        Args:
            parent: Qt 父对象。
        """
        super().__init__(parent)
        self.kind_items: dict[str, QWidget] = {}
        """类型键 → 图例单元格控件，便于界面与测试核对。"""
        self.blackwater_badges: dict[str, QLabel] = {}
        """仅黑水类型键 → 黑水标签控件。"""
        self.group_titles: dict[str, str] = {}
        """分组键 → 展示的中文组名。"""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        ratio = max(1.0, float(self.devicePixelRatioF()))
        styles_by_group: dict[str, list[KindStyle]] = {}
        for style in KIND_STYLES.values():
            styles_by_group.setdefault(style.group, []).append(style)

        for group_key, group_name in KIND_GROUPS:
            group_styles = styles_by_group.get(group_key, [])
            if not group_styles:
                continue
            self.group_titles[group_key] = group_name
            layout.addWidget(self._build_group_block(group_name, group_styles, ratio))

        layout.addWidget(self._build_border_legend(ratio))

    def _build_group_block(
        self, group_name: str, styles: list[KindStyle], ratio: float,
    ) -> QWidget:
        """构造单个分组的标题与 3 列网格图例。"""
        block = QWidget(self)
        column = QVBoxLayout(block)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(StrongBodyLabel(group_name, block))
        header.addWidget(CaptionLabel(f'共 {len(styles)} 类', block))
        header.addStretch(1)
        column.addLayout(header)

        grid = QGridLayout()
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)
        for index, style in enumerate(styles):
            cell = self._make_kind_cell(block, style, ratio)
            grid.addWidget(cell, index // COLUMNS, index % COLUMNS)
        for col in range(COLUMNS):
            grid.setColumnStretch(col, 1)
        column.addLayout(grid)
        return block

    def _make_kind_cell(self, parent: QWidget, style: KindStyle, ratio: float) -> QWidget:
        """构造单个点位图例单元格：矢量图标 + 中文名 + 可选黑水标签。"""
        cell = QWidget(parent)
        row = QHBoxLayout(cell)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        icon = QLabel(cell)
        icon.setPixmap(render_icon(style, ratio))
        icon.setFixedSize(ICON_SIZE, ICON_SIZE)
        row.addWidget(icon)

        label = BodyLabel(style.label, cell)
        row.addWidget(label)

        if style.blackwater_only:
            badge = make_blackwater_badge(cell)
            row.addWidget(badge)
            cell.setToolTip(f'{style.label}（{BLACKWATER_TOOLTIP}）')
            self.blackwater_badges[style.key] = badge

        row.addStretch(1)
        self.kind_items[style.key] = cell
        return cell

    def _build_border_legend(self, ratio: float) -> QWidget:
        """构造实线/虚线边框对比与黑水提示说明。"""
        block = QWidget(self)
        column = QVBoxLayout(block)
        column.setContentsMargins(0, 4, 0, 0)
        column.setSpacing(6)

        column.addWidget(StrongBodyLabel('边框与标注说明', block))
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 2, 0)
        row.setSpacing(24)

        sample = KIND_STYLES['electronic']
        for dashed, text in (
            (False, '实线边框：固定刷新'),
            (True, '虚线边框：概率刷新'),
        ):
            item = QHBoxLayout()
            item.setSpacing(8)
            icon = QLabel(block)
            icon.setPixmap(render_icon(sample, ratio, dashed=dashed))
            icon.setFixedSize(ICON_SIZE, ICON_SIZE)
            item.addWidget(icon)
            item.addWidget(BodyLabel(text, block))
            row.addLayout(item)
        row.addStretch(1)
        column.addLayout(row)

        hint = CaptionLabel(
            f'标有「{BLACKWATER_BADGE_TEXT}」标签的点位仅在黑水基地出现；颜色相近时请结合形状区分。'
            '固定刷新仅表示 DUKE 原图未标随机问号，并非实测必刷。',
            block,
        )
        hint.setWordWrap(True)
        column.addWidget(hint)
        return block
