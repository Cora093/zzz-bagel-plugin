"""贝果设置页的计数输入、方案切换、品质阶梯与范围标签组件。"""

from __future__ import annotations

from one_dragon_qt.widgets.adapter_init_mixin import AdapterInitMixin
from PySide6 import QtCore
from PySide6.QtCore import (
    Qt,
    Signal,
)
from PySide6.QtGui import QFont, QWheelEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FlowLayout,
    FluentStyleSheet,
    IndicatorPosition,
    SegmentedWidget,
    SpinBox,
    SwitchButton,
    isDarkTheme,
    qconfig,
    setCustomStyleSheet,
    setFont,
)

from ..config import (
    BagelCleanMode,
    BagelCleanStep,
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


class SchemeSelector(SegmentedWidget, AdapterInitMixin):
    """「默认 / 自定义」两项切换，用于中途不入箱和出售范围。切换不清空自定义内容。"""

    state_changed = Signal(bool)
    """用户切换时传 True，加载已保存的方案时传 False。"""

    def __init__(self, name: str, parent: QWidget) -> None:
        """
        Args:
            name: 无障碍名称。
        """
        SegmentedWidget.__init__(self, parent)
        AdapterInitMixin.__init__(self)
        for mode in BagelCleanMode:
            self.addItem(mode.value.value, mode.value.ui_text)
        self.setCurrentItem(CLEAN_MODE_DEFAULT)
        self.setFixedWidth(180)
        self.setAccessibleName(name)
        self.currentItemChanged.connect(self._save_value)

    def _set_value_from_adapter(self, value: str) -> None:
        """阻断初始化信号，保留原配置。"""
        with QtCore.QSignalBlocker(self):
            self.setCurrentItem(value)
        self.setEnabled(True)
        self.state_changed.emit(False)

    def _save_value(self, value: str) -> None:
        """保存当前方案，不清空自定义内容。"""
        if self.adapter is not None:
            self.adapter.set_value(value)
        self.state_changed.emit(True)


class QualityLadder(QWidget):
    """一种物品类型的品质阶梯：类型名、C B A S Z 五个按钮和一句当前值。

    只负责显示和发出点击；点哪一档、怎么改配置由页面决定。
    """

    quality_clicked = Signal(str)
    """点了某个品质按钮，参数为品质字母。"""

    WIDTH: int = 330
    """固定宽度，放进流式布局时两列对齐，窄窗口自动换成一列。"""

    _EMPTY_COLORS: tuple[tuple[str, str, str], tuple[str, str, str]] = (
        ('#a0a4aa', '#ffffff', '#dcdfe4'),
        ('#7a7e85', '#2b2b2b', '#45474d'),
    )
    """未选中按钮的配色：亮色、暗色主题各一组，依次为文字、底色和边框。"""

    def __init__(self, name: str, parent: QWidget) -> None:
        """
        Args:
            name: 物品类型，显示在左侧。
        """
        super().__init__(parent)
        self.setFixedWidth(self.WIDTH)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(10)
        label = BodyLabel(name, self)
        label.setFixedWidth(72)
        row.addWidget(label)
        buttons = QHBoxLayout()
        buttons.setSpacing(3)
        self._buttons: dict[str, QPushButton] = {}
        for quality in CLEAN_QUALITIES:
            button = QPushButton(quality, self)
            button.setObjectName('ladderButton')
            button.setFixedSize(30, 26)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAccessibleName(f'{name}-{quality}')
            # 先登记到主题样式管理，下面的自定义样式才会生效并随主题切换。
            FluentStyleSheet.LABEL.apply(button)
            setFont(button, 13, QFont.Weight.Bold)
            button.clicked.connect(lambda _checked=False, value=quality: self.quality_clicked.emit(value))
            buttons.addWidget(button)
            self._buttons[quality] = button
        row.addLayout(buttons)
        self._value: CaptionLabel = CaptionLabel(self)
        row.addWidget(self._value, 1)
        self.set_state((), '')

    def set_state(self, filled: tuple[str, ...], text: str, warn: bool = False) -> None:
        """设置已选中的品质和右侧说明。

        Args:
            filled: 显示为选中色块的品质。
            text: 右侧说明。
            warn: 说明是否用红字，例如会卖红色物品时。
        """
        for quality, button in self._buttons.items():
            light, dark = QUALITY_COLORS[quality] if quality in filled else self._EMPTY_COLORS
            setCustomStyleSheet(
                button,
                *(
                    f'QPushButton#ladderButton {{ color: {color}; background: {background}; '
                    f'border: 1px solid {border}; border-radius: 4px; padding: 0px; font-weight: bold; }}'
                    for color, background, border in (light, dark)
                ),
            )
        self._value.setText(text)
        if warn:
            self._value.setTextColor('#a4262c', '#f0b6bb')
        else:
            self._value.setTextColor('#5f6368', '#a0a0a0')


def ladder_flow(ladders: list[QualityLadder], parent: QWidget) -> QWidget:
    """把一组品质阶梯排成流式两列，窄窗口自动换成一列。"""
    widget = QWidget(parent)
    flow = FlowLayout(widget)
    flow.setContentsMargins(0, 0, 0, 0)
    flow.setHorizontalSpacing(36)
    flow.setVerticalSpacing(6)
    for ladder in ladders:
        flow.addWidget(ladder)
    return widget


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
