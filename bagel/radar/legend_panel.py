"""宝箱雷达点位图例：按 2 个分组展示全部 11 类点位的矢量图标、黑水标签与条件点说明。"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QPixmap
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
    CheckBox,
    FluentStyleSheet,
    PushButton,
    SimpleCardWidget,
    StrongBodyLabel,
    setCustomStyleSheet,
)

from .marker_data import DEFAULT_SHOW_KINDS, KIND_GROUPS, KIND_STYLES, KindStyle
from .markers import LEGEND_ICON_SIZE, STYLE_BADGE, get_marker_pixmap
from .settings import normalize_radar_kinds

ICON_SIZE: int = int(LEGEND_ICON_SIZE)
"""图例图标默认边长（逻辑像素）。"""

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
    """把一类点位的方案 1 v2 图标画在深色圆角底上，模拟游戏小地图底色并复用缓存。

    Args:
        style: 点位样式。
        device_ratio: 屏幕缩放比，下限钳位到 1.0 以兼容无头离屏渲染。
        dashed: 是否叠加条件点金色虚线环。
        icon_size: 图标卡片逻辑边长（像素）。

    Returns:
        已设置 DPI 缩放比的 ``QPixmap``。
    """
    return get_marker_pixmap(
        style.key,
        float(icon_size),
        max(1.0, float(device_ratio)),
        dashed=dashed,
        style_flags=STYLE_BADGE,
    )


class LegendIcon(QLabel):
    """换屏、倍率变化和隐藏后重显时，按当前屏幕倍率取图。"""

    def __init__(self, parent: QWidget, style: KindStyle, *, dashed: bool = False, icon_size: int = ICON_SIZE):
        super().__init__(parent)
        self._style = style
        self._dashed = dashed
        self._size = icon_size
        self._refresh()

    def _refresh(self) -> None:
        self.setPixmap(render_icon(self._style, self.devicePixelRatioF(), dashed=self._dashed, icon_size=self._size))

    def event(self, event: QEvent) -> bool:
        result = super().event(event)
        if event.type() in (QEvent.Type.Show, QEvent.Type.DevicePixelRatioChange, QEvent.Type.ScreenChangeInternal):
            self._refresh()
        return result


class LegendPanel(QWidget):
    """与雷达控制区共用滚动条的点位图例和分组勾选。"""

    kinds_changed = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._section_keys: dict[str, tuple[str, ...]] = {}
        self.kind_checkboxes: dict[str, CheckBox] = {}
        self.kind_blackwater_badges: dict[str, QLabel] = {}
        self.section_count_labels: dict[str, CaptionLabel] = {}
        self.section_select_all_buttons: dict[str, PushButton] = {}
        self.section_clear_buttons: dict[str, PushButton] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 8, 0, 0)
        root.setSpacing(8)
        root.addLayout(self._build_header())
        root.addLayout(self._build_legend_strip())
        for key, name in KIND_GROUPS:
            styles = [style for style in KIND_STYLES.values() if style.group == key]
            self._section_keys[key] = tuple(style.key for style in styles)
            root.addWidget(self._build_section_card(key, name, styles))
        self.set_selected_kinds(list(DEFAULT_SHOW_KINDS))

    def _build_header(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(StrongBodyLabel('显示点位与图例', self))
        self.kinds_count_label = CaptionLabel(self)
        row.addWidget(self.kinds_count_label)
        row.addStretch(1)
        self.preset_default_btn = PushButton('默认高价值', self)
        self.preset_all_btn = PushButton('全选', self)
        self.preset_clear_btn = PushButton('清空', self)
        self.preset_default_btn.clicked.connect(lambda: self.apply_preset(list(DEFAULT_SHOW_KINDS)))
        self.preset_all_btn.clicked.connect(lambda: self.apply_preset(list(KIND_STYLES)))
        self.preset_clear_btn.clicked.connect(lambda: self.apply_preset([]))
        for button in (self.preset_default_btn, self.preset_all_btn, self.preset_clear_btn):
            button.setFixedHeight(28)
            row.addWidget(button)
        return row

    def _build_legend_strip(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 0, 2)
        row.setSpacing(8)
        sample = KIND_STYLES['electronic']
        for dashed, text in (
            (False, '无外环：固定点位'),
            (True, '金色虚线环：条件点位（本局可能不出现）'),
        ):
            icon = LegendIcon(self, sample, dashed=dashed)
            icon.setFixedSize(ICON_SIZE, ICON_SIZE)
            row.addWidget(icon)
            row.addWidget(BodyLabel(text, self))
            row.addSpacing(12)
        row.addWidget(make_blackwater_badge(self))
        row.addWidget(BodyLabel('仅黑水基地出现', self))
        row.addStretch(1)
        return row

    def _build_section_card(
        self,
        section_key: str,
        section_name: str,
        styles: list[KindStyle],
    ) -> SimpleCardWidget:
        """构造单个点位分组卡片：组名、计数、组内一键全选/清空按钮与 3 列网格。"""
        card = SimpleCardWidget(self)
        card.setBorderRadius(8)
        column = QVBoxLayout(card)
        column.setContentsMargins(16, 12, 16, 14)
        column.setSpacing(10)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(StrongBodyLabel(section_name, card))

        count_label = CaptionLabel('', card)
        self.section_count_labels[section_key] = count_label
        header.addWidget(count_label)
        header.addStretch(1)

        select_all_btn = PushButton('全选', card)
        select_all_btn.setFixedHeight(28)
        select_all_btn.setAccessibleName(f'{section_name}-全选')
        select_all_btn.clicked.connect(
            lambda _checked=False, key=section_key: self.select_group(key)
        )
        self.section_select_all_buttons[section_key] = select_all_btn
        header.addWidget(select_all_btn)

        clear_btn = PushButton('清空', card)
        clear_btn.setFixedHeight(28)
        clear_btn.setAccessibleName(f'{section_name}-清空')
        clear_btn.clicked.connect(
            lambda _checked=False, key=section_key: self.clear_group(key)
        )
        self.section_clear_buttons[section_key] = clear_btn
        header.addWidget(clear_btn)
        column.addLayout(header)

        grid = QGridLayout()
        grid.setContentsMargins(2, 0, 2, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(8)
        for index, style in enumerate(styles):
            cell = self._make_kind_cell(card, style)
            grid.addWidget(cell, index // COLUMNS, index % COLUMNS)
        for col in range(COLUMNS):
            grid.setColumnStretch(col, 1)
        column.addLayout(grid)
        return card

    def _make_kind_cell(self, parent: QWidget, style: KindStyle) -> QWidget:
        """构造单个点位单元格：矢量图标 + 勾选框 + 可选黑水标签。"""
        cell = QWidget(parent)
        row = QHBoxLayout(cell)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        icon = LegendIcon(cell, style)
        icon.setFixedSize(ICON_SIZE, ICON_SIZE)
        row.addWidget(icon)

        checkbox = CheckBox(style.label, cell)
        checkbox.setAccessibleName(f'雷达点位-{style.label}')
        checkbox.stateChanged.connect(self._on_checkbox_changed)
        self.kind_checkboxes[style.key] = checkbox
        row.addWidget(checkbox)

        if style.blackwater_only:
            badge = make_blackwater_badge(cell)
            row.addWidget(badge)
            tip = f'{style.label}（{BLACKWATER_TOOLTIP}）'
            checkbox.setToolTip(tip)
            cell.setToolTip(tip)
            self.kind_blackwater_badges[style.key] = badge

        row.addStretch(1)
        return cell

    def set_selected_kinds(self, selected_kinds: list[str]) -> None:
        """按给定类型列表同步勾选框与计数，不发出变更信号。"""
        selected = set(normalize_radar_kinds(selected_kinds))
        for key, checkbox in self.kind_checkboxes.items():
            with QSignalBlocker(checkbox):
                checkbox.setChecked(key in selected)
        self._refresh_counts(selected)

    def selected_kinds(self) -> list[str]:
        """按 ``KIND_STYLES`` 声明顺序返回当前勾选的点位类型键。"""
        return [
            key for key, checkbox in self.kind_checkboxes.items()
            if checkbox.isChecked()
        ]

    def apply_preset(self, kinds: list[str]) -> None:
        """应用全局预设（默认高价值 / 全选 / 清空）并通知宿主保存。"""
        self.set_selected_kinds(kinds)
        self.kinds_changed.emit(self.selected_kinds())

    def select_group(self, section_key: str) -> None:
        self.apply_preset([*self.selected_kinds(), *self._section_keys[section_key]])

    def clear_group(self, section_key: str) -> None:
        self.apply_preset([key for key in self.selected_kinds() if key not in self._section_keys[section_key]])

    def _on_checkbox_changed(self, _state: int) -> None:
        """单个勾选框变化时更新计数并通知宿主保存。"""
        kinds = self.selected_kinds()
        self._refresh_counts(set(kinds))
        self.kinds_changed.emit(kinds)

    def _refresh_counts(self, selected: set[str]) -> None:
        self.kinds_count_label.setText(f'已选 {len(selected)} / {len(KIND_STYLES)} 类')
        for section_key, label in self.section_count_labels.items():
            keys = self._section_keys.get(section_key, ())
            chosen = sum(1 for key in keys if key in selected)
            label.setText(f'{chosen} / {len(keys)}')
