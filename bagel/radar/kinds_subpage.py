"""宝箱雷达二级推入页：统一展示 37 类点位勾选、矢量图例、分组全选/清空与边框说明。"""

from __future__ import annotations

from one_dragon_qt.widgets.fast_scroll_area import FastScrollArea
from PySide6.QtCore import QSignalBlocker, Qt, Signal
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
    FluentIcon,
    PushButton,
    SimpleCardWidget,
    StrongBodyLabel,
    SubtitleLabel,
    TransparentPushButton,
)

from ..gui.setting_widgets import StatePill
from .duke_data import DEFAULT_SHOW_KINDS, KIND_GROUPS, KIND_STYLES, KindStyle
from .legend_panel import (
    BLACKWATER_BADGE_TEXT,
    BLACKWATER_TOOLTIP,
    make_blackwater_badge,
    render_icon,
)

_KIND_COLUMNS: int = 3
"""每组点位网格列数。"""

_KIND_ICON_SIZE: int = 24
"""点位条目矢量图标边长（逻辑像素），在独立子页中兼顾形状辨识度与紧凑排布。"""

_GROUP_BTN_HEIGHT: int = 28
"""分组标题行「全选 / 清空」按钮高度，视觉上轻于顶栏全局预设按钮。"""


class RadarKindsSubPage(QWidget):
    """宝箱雷达「显示点位与图例」推入式二级页面。

    顶部固定返回导航栏与全局快捷预设，下方为独立纵向滚动区，
    把 5 个分组的点位勾选、矢量图标、黑水标签与边框图例整合在同一视图。
    """

    back_requested = Signal()
    """用户点击顶栏「返回」按钮时发出。"""

    kinds_changed = Signal(list)
    """用户修改勾选、分组全选/清空或全局预设后发出，参数为按声明序排列的类型键列表。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        """
        Args:
            parent: Qt 父控件。
        """
        super().__init__(parent)
        self.setObjectName('radar_kinds_subpage')

        self._group_keys: dict[str, tuple[str, ...]] = {}
        """分组键 → 该组下全部点位类型键（按 ``KIND_STYLES`` 声明顺序）。"""
        self.kind_checkboxes: dict[str, CheckBox] = {}
        """点位类型键 → 勾选框。"""
        self.kind_blackwater_badges: dict[str, QLabel] = {}
        """仅黑水点位类型键 → 黑水标签控件。"""
        self.group_count_labels: dict[str, CaptionLabel] = {}
        """分组键 → 已选/总数标签。"""
        self.group_select_all_buttons: dict[str, PushButton] = {}
        """分组键 → 分组一键全选按钮。"""
        self.group_clear_buttons: dict[str, PushButton] = {}
        """分组键 → 分组一键清空按钮。"""

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 11, 0, 0)
        root.setSpacing(8)

        top_wrapper = QWidget(self)
        top_wrapper.setStyleSheet('QWidget { background-color: transparent; }')
        top_layout = QVBoxLayout(top_wrapper)
        top_layout.setContentsMargins(11, 0, 11, 0)
        top_layout.setSpacing(0)
        top_layout.addWidget(self._build_top_bar(top_wrapper))
        root.addWidget(top_wrapper, stretch=0)

        self.scroll_area: FastScrollArea = FastScrollArea(
            orient=Qt.Orientation.Vertical, parent=self,
        )
        self.scroll_area.setViewportMargins(11, 0, 11, 0)
        root.addWidget(self.scroll_area, stretch=1)

        content = QWidget()
        content.setStyleSheet('QWidget { background-color: transparent; }')
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 16)
        content_layout.setSpacing(10)

        ratio = max(1.0, float(self.devicePixelRatioF()))
        content_layout.addWidget(self._build_legend_strip(content, ratio))

        styles_by_group: dict[str, list[KindStyle]] = {}
        for style in KIND_STYLES.values():
            styles_by_group.setdefault(style.group, []).append(style)

        for group_key, group_name in KIND_GROUPS:
            group_styles = styles_by_group.get(group_key, [])
            if not group_styles:
                continue
            self._group_keys[group_key] = tuple(style.key for style in group_styles)
            content_layout.addWidget(
                self._build_group_card(content, group_key, group_name, group_styles, ratio)
            )

        content_layout.addStretch(1)
        self.scroll_area.setWidget(content)

        self.set_selected_kinds(list(DEFAULT_SHOW_KINDS))

    def _build_top_bar(self, parent: QWidget) -> SimpleCardWidget:
        """构造固定在顶部的返回栏、标题、已选计数胶囊与全局快捷预设按钮。"""
        card = SimpleCardWidget(parent)
        card.setBorderRadius(8)
        card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        row = QHBoxLayout(card)
        row.setContentsMargins(12, 10, 14, 10)
        row.setSpacing(10)

        self.back_btn: TransparentPushButton = TransparentPushButton(
            FluentIcon.RETURN, '返回', card,
        )
        self.back_btn.setAccessibleName('返回宝箱雷达设置')
        self.back_btn.clicked.connect(self.back_requested.emit)
        row.addWidget(self.back_btn)

        row.addWidget(SubtitleLabel('显示点位与图例', card))

        self.kinds_count_label: StatePill = StatePill(card, dot=False)
        row.addWidget(self.kinds_count_label)
        row.addStretch(1)

        self.preset_default_btn: PushButton = PushButton('默认高价值', card)
        self.preset_all_btn: PushButton = PushButton('全选', card)
        self.preset_clear_btn: PushButton = PushButton('清空', card)
        self.preset_default_btn.clicked.connect(
            lambda: self.apply_preset(list(DEFAULT_SHOW_KINDS))
        )
        self.preset_all_btn.clicked.connect(
            lambda: self.apply_preset(list(KIND_STYLES.keys()))
        )
        self.preset_clear_btn.clicked.connect(lambda: self.apply_preset([]))
        row.addWidget(self.preset_default_btn)
        row.addWidget(self.preset_all_btn)
        row.addWidget(self.preset_clear_btn)
        return card

    def _build_legend_strip(self, parent: QWidget, ratio: float) -> SimpleCardWidget:
        """构造紧凑的边框含义（实线固定刷新 / 虚线概率刷新）与黑水标签说明条。"""
        card = SimpleCardWidget(parent)
        card.setBorderRadius(8)
        card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        column = QVBoxLayout(card)
        column.setContentsMargins(16, 10, 16, 12)
        column.setSpacing(6)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(20)

        sample = KIND_STYLES['electronic']
        for dashed, text in (
            (False, '实线边框：固定刷新'),
            (True, '虚线边框：概率刷新'),
        ):
            item = QHBoxLayout()
            item.setContentsMargins(0, 0, 0, 0)
            item.setSpacing(6)
            icon = QLabel(card)
            icon.setPixmap(render_icon(sample, ratio, dashed=dashed, icon_size=_KIND_ICON_SIZE))
            icon.setFixedSize(_KIND_ICON_SIZE, _KIND_ICON_SIZE)
            item.addWidget(icon)
            item.addWidget(BodyLabel(text, card))
            row.addLayout(item)

        bw_item = QHBoxLayout()
        bw_item.setContentsMargins(0, 0, 0, 0)
        bw_item.setSpacing(6)
        bw_item.addWidget(make_blackwater_badge(card))
        bw_item.addWidget(BodyLabel('仅黑水基地出现', card))
        row.addLayout(bw_item)
        row.addStretch(1)
        column.addLayout(row)

        self.blackwater_hint_label: CaptionLabel = CaptionLabel(
            f'标有「{BLACKWATER_BADGE_TEXT}」标签的点位仅在黑水基地出现，在其他地图会自动忽略；'
            '颜色相近时请结合形状区分。'
            f'默认开启 {len(DEFAULT_SHOW_KINDS)} 类高价值容器；'
            '固定刷新仅表示 DUKE 原图未标随机问号，并非实测必刷。',
            card,
        )
        self.blackwater_hint_label.setWordWrap(True)
        column.addWidget(self.blackwater_hint_label)
        return card

    def _build_group_card(
        self,
        parent: QWidget,
        group_key: str,
        group_name: str,
        styles: list[KindStyle],
        ratio: float,
    ) -> SimpleCardWidget:
        """构造单个点位分组卡片：组名、计数、组内一键全选/清空按钮与 3 列网格。"""
        card = SimpleCardWidget(parent)
        card.setBorderRadius(8)
        column = QVBoxLayout(card)
        column.setContentsMargins(16, 12, 16, 14)
        column.setSpacing(10)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(StrongBodyLabel(group_name, card))

        count_label = CaptionLabel('', card)
        self.group_count_labels[group_key] = count_label
        header.addWidget(count_label)
        header.addStretch(1)

        select_all_btn = PushButton('全选', card)
        select_all_btn.setFixedHeight(_GROUP_BTN_HEIGHT)
        select_all_btn.setAccessibleName(f'{group_name}-全选')
        select_all_btn.clicked.connect(
            lambda _checked=False, key=group_key: self.select_group(key)
        )
        self.group_select_all_buttons[group_key] = select_all_btn
        header.addWidget(select_all_btn)

        clear_btn = PushButton('清空', card)
        clear_btn.setFixedHeight(_GROUP_BTN_HEIGHT)
        clear_btn.setAccessibleName(f'{group_name}-清空')
        clear_btn.clicked.connect(
            lambda _checked=False, key=group_key: self.clear_group(key)
        )
        self.group_clear_buttons[group_key] = clear_btn
        header.addWidget(clear_btn)
        column.addLayout(header)

        grid = QGridLayout()
        grid.setContentsMargins(2, 0, 2, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(8)
        for index, style in enumerate(styles):
            cell = self._make_kind_cell(card, style, ratio)
            grid.addWidget(cell, index // _KIND_COLUMNS, index % _KIND_COLUMNS)
        for col in range(_KIND_COLUMNS):
            grid.setColumnStretch(col, 1)
        column.addLayout(grid)
        return card

    def _make_kind_cell(self, parent: QWidget, style: KindStyle, ratio: float) -> QWidget:
        """构造单个点位单元格：矢量图标 + 勾选框 + 可选黑水标签。"""
        cell = QWidget(parent)
        row = QHBoxLayout(cell)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        icon = QLabel(cell)
        icon.setPixmap(render_icon(style, ratio, icon_size=_KIND_ICON_SIZE))
        icon.setFixedSize(_KIND_ICON_SIZE, _KIND_ICON_SIZE)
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
        """按给定类型列表同步全部 37 个勾选框与计数，不发出变更信号。"""
        selected = set(selected_kinds)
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
        selected = set(kinds)
        ordered = [key for key in KIND_STYLES if key in selected]
        self.set_selected_kinds(ordered)
        self.kinds_changed.emit(ordered)

    def select_group(self, group_key: str) -> None:
        """一键全选指定分组的点位类型，不改动其余分组的已选状态。"""
        group_keys = self._group_keys.get(group_key, ())
        if not group_keys:
            return
        selected = set(self.selected_kinds()) | set(group_keys)
        ordered = [key for key in KIND_STYLES if key in selected]
        self.set_selected_kinds(ordered)
        self.kinds_changed.emit(ordered)

    def clear_group(self, group_key: str) -> None:
        """一键清空指定分组的点位类型，不改动其余分组的已选状态。"""
        group_keys = self._group_keys.get(group_key, ())
        if not group_keys:
            return
        selected = set(self.selected_kinds()) - set(group_keys)
        ordered = [key for key in KIND_STYLES if key in selected]
        self.set_selected_kinds(ordered)
        self.kinds_changed.emit(ordered)

    def reset_scroll(self) -> None:
        """把子页滚动条重置到顶部。"""
        self.scroll_area.verticalScrollBar().setValue(0)

    def _on_checkbox_changed(self, _state: int) -> None:
        """单个勾选框变化时更新计数并通知宿主保存。"""
        kinds = self.selected_kinds()
        self._refresh_counts(set(kinds))
        self.kinds_changed.emit(kinds)

    def _refresh_counts(self, selected: set[str]) -> None:
        """更新顶栏总计数胶囊与 5 个分组的 ``x / n`` 计数。"""
        total = len(KIND_STYLES)
        self.kinds_count_label.set_state(
            f'已选 {len(selected)} / {total} 类',
            'ok' if selected else 'neutral',
        )
        for group_key, label in self.group_count_labels.items():
            keys = self._group_keys.get(group_key, ())
            chosen = sum(1 for key in keys if key in selected)
            label.setText(f'{chosen} / {len(keys)}')
