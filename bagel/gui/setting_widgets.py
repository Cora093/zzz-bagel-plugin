"""贝果设置页的句式输入、步骤编辑与范围预览组件。"""

from __future__ import annotations

from one_dragon_qt.widgets.adapter_init_mixin import AdapterInitMixin
from one_dragon_qt.widgets.multi_selection_combo_box import MultiSelectionComboBox
from PySide6 import QtCore
from PySide6.QtCore import (
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QRect,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QPainter, QPaintEvent, QWheelEvent
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QStyle,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    FlowLayout,
    FluentIcon,
    FluentStyleSheet,
    IconWidget,
    IndicatorPosition,
    RoundMenu,
    SegmentedWidget,
    SimpleCardWidget,
    SpinBox,
    StrongBodyLabel,
    SwitchButton,
    TransparentPushButton,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
    setCustomStyleSheet,
    setFont,
)
from qfluentwidgets.components.widgets.card_widget import CardSeparator
from qfluentwidgets.components.widgets.menu import (
    CheckIndicatorMenuItemDelegate,
    IndicatorMenuItemDelegate,
)

from ..config import (
    BagelCleanMode,
    BagelCleanQuality,
    BagelCleanStep,
    BagelCleanType,
)
from ..defs import (
    CLEAN_MODE_DEFAULT,
    CLEAN_QUALITIES,
    CLEAN_TYPES,
)

QUALITY_COLORS: dict[str, tuple[tuple[str, str, str], tuple[str, str, str]]] = {
    'C': (('#404650', '#edf0f4', '#bcc3cd'), ('#e0e4eb', '#353b44', '#656e7b')),
    'B': (('#145b87', '#e8f3fc', '#8db9d9'), ('#a6d9ff', '#203a4d', '#4b85ab')),
    'A': (('#6939a0', '#f1eafb', '#b99bd9'), ('#dbc0ff', '#3a2c4e', '#8e6bb7')),
    'S': (('#795200', '#fff3d6', '#d8b366'), ('#ffda82', '#473a20', '#a88b49')),
    'Z': (('#a32849', '#ffe9ef', '#dd97aa'), ('#ffb3c6', '#4b2935', '#b56d84')),
}
"""品质配色：亮色、暗色主题各一组，依次为文字、底色和边框。品质仍靠字母识别，不只靠颜色。"""


def _draw_quality_text(painter: QPainter, rect: QRect, text: str) -> None:
    """左对齐绘制一行文字；开头的品质字母画成与出售范围标签同配色的色块。"""
    flags = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    if text[:1] in QUALITY_COLORS:
        color, background, border = QUALITY_COLORS[text[0]][isDarkTheme()]
        chip = QRect(rect.x(), rect.center().y() - 10, 26, 22)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(border))
        painter.setBrush(QColor(background))
        # 偏移半个像素，让 1px 边框落在整像素上。
        painter.drawRoundedRect(QRectF(chip).adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
        font = QFont(painter.font())
        font.setWeight(QFont.Weight.Bold)
        painter.setFont(font)
        painter.setPen(QColor(color))
        painter.drawText(chip, Qt.AlignmentFlag.AlignCenter, text[0])
        painter.restore()
        rect = rect.adjusted(chip.width() + 6, 0, 0, 0)
        text = text[1:].lstrip()
    painter.drawText(rect, flags, text)


class _QualityTextDelegate:
    """菜单项代理的混入：以品质字母开头的项，底色和勾选标记照旧，文字改为带品质色块绘制。"""

    def initStyleOption(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        """让样式层不画这类项的文字。"""
        super().initStyleOption(option, index)
        if option.text[:1] in QUALITY_COLORS:
            option.text = ''

    def paint(
        self, painter: QPainter, option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        """先按原代理绘制，再补画色块和文字。"""
        super().paint(painter, option, index)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or '')
        if text[:1] not in QUALITY_COLORS:
            return
        item = QStyleOptionViewItem(option)
        super().initStyleOption(item, index)
        style = item.widget.style()
        rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, item, item.widget)
        margin = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, item, item.widget) + 1
        painter.save()
        painter.setFont(item.font)
        painter.setPen(QColor('white' if isDarkTheme() else 'black'))
        _draw_quality_text(painter, rect.adjusted(margin, 0, -margin, 0), text)
        painter.restore()


class _QualityComboDelegate(_QualityTextDelegate, IndicatorMenuItemDelegate):
    """单选下拉菜单项。"""


class _QualityCheckDelegate(_QualityTextDelegate, CheckIndicatorMenuItemDelegate):
    """多选下拉菜单项。"""


class QualityComboBox(ComboBox):
    """单选下拉框：当前值和菜单项开头的品质字母显示为品质色块。"""

    def __init__(self, parent: QWidget) -> None:
        """隐藏样式层文字，由 paintEvent 绘制；固定宽度给色块留出位置。"""
        super().__init__(parent)
        self.setFixedWidth(130)
        qss = 'ComboBox, ComboBox:hover, ComboBox:pressed, ComboBox:disabled { color: transparent; }'
        setCustomStyleSheet(self, qss, qss)

    def paintEvent(self, event: QPaintEvent) -> None:
        """背景和箭头沿用 Fluent，文字按原有内边距和状态透明度绘制。"""
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        if not self.isEnabled():
            painter.setOpacity(0.36)
        elif self.isPressed:
            painter.setOpacity(0.63)
        painter.setPen(QColor('white' if isDarkTheme() else 'black'))
        painter.setFont(self.font())
        # 左侧为 11px 内边距加 1px 边框，右侧 31px 留给下拉箭头。
        _draw_quality_text(painter, self.rect().adjusted(12, 0, -31, -1), self.text())

    def _createComboMenu(self) -> RoundMenu:
        """菜单沿用 Fluent，只换成着色代理。"""
        menu = super()._createComboMenu()
        menu.view.setItemDelegate(_QualityComboDelegate(menu.view))
        return menu


class QualityMultiSelectionComboBox(MultiSelectionComboBox):
    """品质多选框：菜单项和已选标签用与出售范围预览相同的品质配色。"""

    def _show_dropdown_menu(self) -> None:
        """框架弹出菜单后换上着色代理。"""
        super()._show_dropdown_menu()
        self._menu.view.setItemDelegate(_QualityCheckDelegate(self._menu.view))

    def _update_tags(self) -> None:
        """框架重建标签后逐个上色。"""
        super()._update_tags()
        for item, tag in zip(self._selected_items, self._dropdown_btn._tags, strict=True):
            light, dark = QUALITY_COLORS[item.value]
            # 框架样式用两级类型选择器，这里须用 ID 选择器才能盖过。
            styles = [
                f'#fluentTag, #fluentTag:hover {{ background-color: {background}; border: 1px solid {border}; border-radius: 4px; }}'
                for _, background, border in (light, dark)
            ]
            setCustomStyleSheet(tag, styles[0], styles[1])
            tag._text_label.setTextColor(light[0], dark[0])
            setFont(tag._text_label, 14, QFont.Weight.Bold)


class QualityHintLabel(CaptionLabel):
    """说明文字中的单个品质字母按品质着色，随主题切换。"""

    def __init__(self, before: str, quality: str, after: str, parent: QWidget) -> None:
        """
        Args:
            before: 字母前的文字。
            quality: 品质字母。
            after: 字母后的文字。
        """
        super().__init__(parent)
        self._parts: tuple[str, str, str] = (before, quality, after)
        self._refresh()
        qconfig.themeChanged.connect(self._refresh)

    def _refresh(self) -> None:
        """按当前主题重新生成富文本。"""
        before, quality, after = self._parts
        color = QUALITY_COLORS[quality][isDarkTheme()][0]
        self.setText(
            f'{before}<span style="color: {color}; font-weight: 700;">{quality}</span>{after}'
        )


class CountSpinBox(SpinBox, AdapterInitMixin):
    """句式中的计数输入。"""

    def __init__(self, minimum: int, maximum: int, parent: QWidget) -> None:
        """设置范围和宽度。"""
        SpinBox.__init__(self, parent)
        AdapterInitMixin.__init__(self)
        self.setRange(minimum, maximum)
        # Fluent 的两个步进按钮并排显示，须为四位数保留输入宽度。
        self.setFixedWidth(140)
        self.setKeyboardTracking(False)
        self.valueChanged.connect(self._save_value)

    def wheelEvent(self, event: QWheelEvent) -> None:
        """把滚轮事件交给页面滚动，防止误改并保存数值。"""
        event.ignore()

    def _set_value_from_adapter(self, value: int) -> None:
        """阻断初始化信号，防止加载时写回。"""
        with QtCore.QSignalBlocker(self):
            self.setValue(value)
        self.setEnabled(True)

    def _save_value(self, value: int) -> None:
        """用户修改后即时保存。"""
        if self.adapter is not None:
            self.adapter.set_value(value)


class AutoSaleSwitch(SwitchButton, AdapterInitMixin):
    """绑定自动出售开关，载入与编辑后都通知页面更新子设置。"""

    state_changed = Signal()

    def __init__(self, parent: QWidget) -> None:
        """沿用 Fluent 开关和适配器。"""
        SwitchButton.__init__(self, parent, indicatorPos=IndicatorPosition.RIGHT)
        AdapterInitMixin.__init__(self)
        self.setOnText('已开启')
        self.setOffText('已关闭')
        self.setAccessibleName('自动出售')
        self.checkedChanged.connect(self._save_value)

    def _set_value_from_adapter(self, value: bool) -> None:
        """载入开关值，不发送保存信号。"""
        with QtCore.QSignalBlocker(self):
            self.setChecked(value)
        self.setEnabled(True)
        self.state_changed.emit()

    def _save_value(self, value: bool) -> None:
        """先保存开关，再刷新可见区域。"""
        if self.adapter is not None:
            self.adapter.set_value(value)
        self.state_changed.emit()


class SettingSwitch(SwitchButton, AdapterInitMixin):
    """通用配置开关，支持自定义无障碍名称和状态通知。"""

    state_changed = Signal()

    def __init__(self, name: str, parent: QWidget) -> None:
        """沿用 Fluent 开关和适配器。"""
        SwitchButton.__init__(self, parent, indicatorPos=IndicatorPosition.RIGHT)
        AdapterInitMixin.__init__(self)
        self.setOnText('已开启')
        self.setOffText('已关闭')
        self.setAccessibleName(name)
        self.checkedChanged.connect(self._save_value)

    def _set_value_from_adapter(self, value: bool) -> None:
        """载入开关值，不发送保存信号。"""
        with QtCore.QSignalBlocker(self):
            self.setChecked(bool(value))
        self.setEnabled(True)
        self.state_changed.emit()

    def _save_value(self, value: bool) -> None:
        """先保存开关，再刷新可见区域。"""
        if self.adapter is not None:
            self.adapter.set_value(bool(value))
        self.state_changed.emit()


class ChoiceSegment(SegmentedWidget):
    """设置页顶部的单选分段按钮：固定总宽、各项平分，可以单项置灰。

    不绑定配置；由页面读写，因为模式、地图、难度之间互相约束。
    """

    WIDTH: int = 270
    """三组按钮统一的总宽，让左右边缘对齐。"""

    def __init__(self, options: list[tuple[str, str]], name: str, parent: QWidget) -> None:
        """
        Args:
            options: (取值, 显示文字) 列表。
            name: 无障碍名称。
        """
        super().__init__(parent)
        for key, text in options:
            item = self.addItem(key, text)
            setCustomStyleSheet(
                item,
                'SegmentedItem:disabled { color: rgba(0, 0, 0, 0.32); }',
                'SegmentedItem:disabled { color: rgba(255, 255, 255, 0.32); }',
            )
        # Pivot 的布局默认按内容收缩并靠左，会让固定宽度失效；改成各项平分整宽。
        self.hBoxLayout.setSizeConstraint(QHBoxLayout.SizeConstraint.SetDefaultConstraint)
        self.hBoxLayout.setAlignment(Qt.AlignmentFlag(0))
        self.setFixedWidth(self.WIDTH)
        self.setAccessibleName(name)

    def set_value(self, key: str) -> None:
        """切换选中项，不发出变更信号。"""
        with QtCore.QSignalBlocker(self):
            self.setCurrentItem(key)

    def set_allowed(self, allowed: tuple[str, ...], reason: str) -> None:
        """不在 ``allowed`` 里的项置灰，悬停提示 ``reason``。"""
        for key, item in self.items.items():
            enabled = key in allowed
            item.setEnabled(enabled)
            item.setToolTip('' if enabled else reason)


class SaleModeSelector(SegmentedWidget, AdapterInitMixin):
    """紧邻出售范围标题的默认、自定义切换。"""

    state_changed = Signal()

    def __init__(self, parent: QWidget) -> None:
        """从现有枚举创建选项，不增加方案或保存步骤。"""
        SegmentedWidget.__init__(self, parent)
        AdapterInitMixin.__init__(self)
        for mode in BagelCleanMode:
            self.addItem(mode.value.value, mode.value.ui_text)
        self.setCurrentItem(CLEAN_MODE_DEFAULT)
        self.setFixedWidth(180)
        self.setAccessibleName('出售方案')
        self.currentItemChanged.connect(self._save_value)

    def _set_value_from_adapter(self, value: str) -> None:
        """阻断初始化信号，保留原配置。"""
        with QtCore.QSignalBlocker(self):
            self.setCurrentItem(value)
        self.setEnabled(True)
        self.state_changed.emit()

    def _save_value(self, value: str) -> None:
        """保存当前方案，但不清空自定义步骤。"""
        if self.adapter is not None:
            self.adapter.set_value(value)
        self.state_changed.emit()


class CleanStepCard(SimpleCardWidget):
    """一步一张卡，仅编辑条件；总预览由页面统一显示。"""

    changed = Signal()
    move_requested = Signal(int)
    delete_requested = Signal()

    def __init__(
        self, index: int, count: int, step: BagelCleanStep, parent: QWidget
    ) -> None:
        """复用正式多选框，保留连续勾选和标签移除行为。"""
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)
        heading = QHBoxLayout()
        heading.addWidget(StrongBodyLabel(f'第 {index + 1} 步', self))
        heading.addStretch(1)
        for offset, icon, text in (
            (-1, FluentIcon.UP, '上移'),
            (1, FluentIcon.DOWN, '下移'),
        ):
            button = TransparentToolButton(icon, self)
            button.setFixedSize(28, 28)
            button.setToolTip(text)
            button.setAccessibleName(f'{text}第 {index + 1} 步')
            button.setEnabled(0 <= index + offset < count)
            button.clicked.connect(
                lambda _checked=False, delta=offset: self.move_requested.emit(delta)
            )
            heading.addWidget(button)
        delete_button = TransparentPushButton('删除', self)
        delete_button.setAccessibleName(f'删除第 {index + 1} 步')
        delete_button.clicked.connect(self.delete_requested)
        heading.addWidget(delete_button)
        layout.addLayout(heading)

        self.types_box: MultiSelectionComboBox = MultiSelectionComboBox(
            fixed_width=160, parent=self
        )
        self.qualities_box: QualityMultiSelectionComboBox = QualityMultiSelectionComboBox(
            fixed_width=120, parent=self
        )
        self.types_box.set_items([item.value for item in BagelCleanType])
        self.qualities_box.set_items([item.value for item in BagelCleanQuality])
        self.types_box.set_value(list(step.types), emit_signal=False)
        self.qualities_box.set_value(list(step.qualities), emit_signal=False)
        self._fields: list[tuple[QWidget, MultiSelectionComboBox]] = []
        self._resize_timer: QTimer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.timeout.connect(self._fit_fields)
        fields = QHBoxLayout()
        fields.setSpacing(18)
        for title, box, stretch in (
            ('物品类型 · 可多选', self.types_box, 135),
            ('品质 · 可多选', self.qualities_box, 100),
        ):
            field = QWidget(self)
            field.setMinimumWidth(0)
            field.setSizePolicy(
                QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
            )
            column = QVBoxLayout(field)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(6)
            label = CaptionLabel(title, field)
            label.setBuddy(box)
            column.addWidget(label)
            column.addWidget(box)
            column.addStretch(1)
            fields.addWidget(field, stretch)
            box.setAccessibleName(f'第 {index + 1} 步{title}')
            box.selection_changed.connect(self._on_selection_changed)
            self._fields.append((field, box))
            field.installEventFilter(self)
        layout.addLayout(fields)
        self._resize_timer.start(0)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """字段宽度变化后重排标签；计时器随卡片销毁。"""
        if watched is not self and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
        ):
            self._resize_timer.start(0)
        return super().eventFilter(watched, event)

    def _fit_fields(self) -> None:
        """按字段实际宽度换行，不让选中的标签撑宽整页。"""
        for field, box in self._fields:
            box.setFixedWidth(max(120, field.width()))
            # 固定宽度后先应用子布局，再测量标签换行高度。
            dropdown = box._dropdown_btn
            dropdown.layout().activate()
            flow_widget = dropdown._flow_widget
            flow_widget.parentWidget().layout().activate()
            height = dropdown._flow_layout.heightForWidth(max(1, flow_widget.width()))
            dropdown.setMinimumHeight(max(32, height + 8))
            box.updateGeometry()
        self.updateGeometry()

    def _on_selection_changed(self, _values: list[str]) -> None:
        """不重建卡片或菜单，只保存值并更新总预览。"""
        self._resize_timer.start(0)
        self.changed.emit()

    def value(self) -> BagelCleanStep:
        """读取这一步的两项条件。"""
        return BagelCleanStep(
            tuple(self.types_box.get_value()), tuple(self.qualities_box.get_value())
        )


def scope_groups(steps: list[BagelCleanStep]) -> list[BagelCleanStep]:
    """合并已填完整步骤的范围，不产生跨步骤的额外类型与品质组合。"""
    groups: dict[tuple[str, ...], list[str]] = {}
    for item_type in CLEAN_TYPES:
        qualities = tuple(
            quality
            for quality in CLEAN_QUALITIES
            if any(
                item_type in step.types and quality in step.qualities for step in steps
            )
        )
        if qualities:
            groups.setdefault(qualities, []).append(item_type)
    return [
        BagelCleanStep(tuple(types), qualities) for qualities, types in groups.items()
    ]


def value_tag(value: str, parent: QWidget) -> QLabel:
    """单个标签；品质使用粗体字母和对应底色，兼容明暗主题。"""
    label = QLabel(value, parent)
    label.setObjectName('scopeTag')
    label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    FluentStyleSheet.LABEL.apply(label)
    is_quality = value in CLEAN_QUALITIES
    setFont(
        label,
        14 if is_quality else 12,
        QFont.Weight.Bold if is_quality else QFont.Weight.Normal,
    )
    if is_quality:
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    light, dark = QUALITY_COLORS.get(
        value,
        (('#3d3d3d', '#ffffff', '#dfe2e7'), ('#d8d9dd', '#303136', '#484950')),
    )
    styles = [
        f'QLabel#scopeTag {{ color: {text}; background: {background}; border: 1px solid {border}; border-radius: 4px; padding: 3px 10px; }}'
        for text, background, border in (light, dark)
    ]
    setCustomStyleSheet(label, styles[0], styles[1])
    return label


def tag_row(values: tuple[str, ...], parent: QWidget) -> QWidget:
    """显示一组可换行标签。"""
    widget = QWidget(parent)
    flow = FlowLayout(widget)
    flow.setContentsMargins(0, 0, 0, 0)
    flow.setHorizontalSpacing(6)
    flow.setVerticalSpacing(6)
    for value in values:
        flow.addWidget(value_tag(value, widget))
    return widget


def section_card(
    icon: FluentIcon, title: str, parent: QWidget,
) -> tuple[SimpleCardWidget, QHBoxLayout, QFrame, QVBoxLayout]:
    """设置页分区卡片：图标标题栏、分隔线和缩进的内容区。

    Returns:
        卡片、标题栏布局（可追加开关）、内容区和内容区布局。
    """
    card = SimpleCardWidget(parent)
    card.setBorderRadius(8)
    layout = QVBoxLayout(card)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    header = QHBoxLayout()
    header.setContentsMargins(20, 17, 22, 17)
    header.setSpacing(12)
    icon_widget = IconWidget(icon, card)
    icon_widget.setFixedSize(24, 24)
    header.addWidget(icon_widget)
    header.addWidget(StrongBodyLabel(title, card), 1)
    layout.addLayout(header)
    layout.addWidget(CardSeparator(card))
    body = QFrame(card)
    body.setObjectName('sectionBody')
    body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    FluentStyleSheet.CARD_WIDGET.apply(body)
    setCustomStyleSheet(
        body,
        'QFrame#sectionBody { background: #fafbfc; border: none; border-bottom-left-radius: 8px; border-bottom-right-radius: 8px; }',
        'QFrame#sectionBody { background: #25262a; border: none; border-bottom-left-radius: 8px; border-bottom-right-radius: 8px; }',
    )
    body_layout = QVBoxLayout(body)
    body_layout.setContentsMargins(60, 20, 22, 22)
    body_layout.setSpacing(14)
    layout.addWidget(body)
    return card, header, body, body_layout


class SaleScopePreview(SimpleCardWidget):
    """全部自定义步骤共用的出售范围总预览。"""

    def __init__(self, parent: QWidget) -> None:
        """预览只显示选择范围，不查询库存。"""
        super().__init__(parent)
        self._layout: QVBoxLayout = QVBoxLayout(self)
        self._layout.setContentsMargins(16, 15, 16, 15)
        self._layout.setSpacing(12)
        heading = QHBoxLayout()
        heading.addWidget(StrongBodyLabel('出售范围总预览', self))
        self._incomplete_hint: CaptionLabel = CaptionLabel('仅汇总已填完整的步骤', self)
        heading.addWidget(self._incomplete_hint)
        heading.addStretch(1)
        self._layout.addLayout(heading)
        self._table: QWidget = QWidget(self)
        self._layout.addWidget(self._table)

    def set_steps(self, steps: list[BagelCleanStep]) -> None:
        """按类型汇总品质并去重，品质集合相同的类型合为一行。"""
        groups = scope_groups(steps)
        self._incomplete_hint.setVisible(
            bool(groups) and any(not step.types or not step.qualities for step in steps)
        )
        table = QWidget(self)
        grid = QGridLayout(table)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(12)
        grid.setColumnStretch(0, 56)
        grid.setColumnStretch(1, 44)
        if groups:
            grid.addWidget(CaptionLabel('物品类型', table), 0, 0)
            grid.addWidget(CaptionLabel('品质', table), 0, 1)
            for row, group in enumerate(groups, start=1):
                grid.addWidget(
                    tag_row(group.types, table), row, 0, Qt.AlignmentFlag.AlignTop
                )
                grid.addWidget(
                    tag_row(group.qualities, table), row, 1, Qt.AlignmentFlag.AlignTop
                )
        else:
            text = (
                '补全类型和品质后显示。'
                if steps
                else '添加步骤并选择类型和品质后显示。'
            )
            grid.addWidget(BodyLabel(text, table), 0, 0, 1, 2)
        self._layout.replaceWidget(self._table, table)
        self._table.hide()
        self._table.deleteLater()
        self._table = table
