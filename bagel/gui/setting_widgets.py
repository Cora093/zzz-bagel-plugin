"""贝果设置页的计数输入、方案切换、品质阶梯、范围标签、房间勾选列表，以及选择卡、入口卡、胶囊和提示条。"""

from __future__ import annotations

import math

from one_dragon_qt.widgets.adapter_init_mixin import AdapterInitMixin
from PySide6 import QtCore
from PySide6.QtCore import (
    QPointF,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    DoubleSpinBox,
    FlowLayout,
    FluentIcon,
    FluentIconBase,
    FluentStyleSheet,
    HyperlinkButton,
    IconWidget,
    IndicatorPosition,
    RadioButton,
    SegmentedWidget,
    SimpleCardWidget,
    SpinBox,
    StrongBodyLabel,
    SwitchButton,
    TransparentPushButton,
    isDarkTheme,
    qconfig,
    setCustomStyleSheet,
    setFont,
    themeColor,
)
from qfluentwidgets.components.settings.expand_setting_card import GroupSeparator

from ..config import (
    BagelCleanMode,
    BagelCleanStep,
)
from ..defs import (
    CLEAN_MODE_DEFAULT,
    CLEAN_QUALITIES,
    CLEAN_TYPES,
    MAPS,
    MAX_RUN_HOURS,
    MIN_RUN_HOURS,
    RALLY_ACTION_KEYCARD,
    RALLY_ACTION_RUN,
    RALLY_ACTIONS,
)

QUALITY_COLORS: dict[str, tuple[tuple[str, str, str], tuple[str, str, str]]] = {
    'C': (('#404650', '#edf0f4', '#bcc3cd'), ('#e0e4eb', '#353b44', '#656e7b')),
    'B': (('#145b87', '#e8f3fc', '#8db9d9'), ('#a6d9ff', '#203a4d', '#4b85ab')),
    'A': (('#6939a0', '#f1eafb', '#b99bd9'), ('#dbc0ff', '#3a2c4e', '#8e6bb7')),
    'S': (('#795200', '#fff3d6', '#d8b366'), ('#ffda82', '#473a20', '#a88b49')),
    'Z': (('#a32849', '#ffe9ef', '#dd97aa'), ('#ffb3c6', '#4b2935', '#b56d84')),
}
"""品质配色：亮色、暗色主题各一组，依次为文字、底色和边框。品质仍靠字母识别，不只靠颜色。"""

WARN_TEXT_COLORS: tuple[str, str] = ('#a4262c', '#f0b6bb')
"""设置页红字提醒的颜色（亮色、暗色），与启动检查的错误色一致。"""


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

    def __init__(self, minimum: int, maximum: int, parent: QWidget, width: int = 140) -> None:
        """设置范围、宽度和步进。"""
        SpinBox.__init__(self, parent)
        AdapterInitMixin.__init__(self)
        self.setRange(minimum, maximum)
        # Fluent 的两个步进按钮并排显示，占掉大部分宽度：宽度不够时数字会被整个裁掉，
        # 实测 92 宽时编辑区为 0 像素，130 宽才留出两位数字的位置。
        self.setFixedWidth(width)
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


class MinuteSpinBox(CountSpinBox):
    """停止时刻的分钟输入：每次步进走 15 分钟，越过 0/60 时带着左边的小时框一起变。

    时刻是 ``HH:mm``，分钟按游戏里的整点习惯只走 00/15/30/45；手填了别的分钟值，
    再点步进时先吸附到最近的刻度（如 37 向上到 45、向下到 30）。
    """

    STEP_MINUTES: int = 15

    def __init__(self, hour_box: CountSpinBox, parent: QWidget, width: int = 130) -> None:
        """
        Args:
            hour_box: 同一行的小时输入，进位、借位都写到它上面。
            parent: 父控件。
            width: 输入框宽度；Fluent 两个步进按钮占掉大部分，窄了会看不到数字。
        """
        super().__init__(0, 59, parent, width=width)
        self.hour_box: CountSpinBox = hour_box
        self.setSingleStep(self.STEP_MINUTES)

    def stepBy(self, steps: int) -> None:
        """按 15 分钟一格走，并把结果拆回小时和分钟。

        先写小时再写分钟：两次 ``valueChanged`` 都会让页面按当前两个框保存，
        后一次写的就是最终值，中间那次只是过渡。
        """
        units = (self.hour_box.value() * 60 + self.value()) / self.STEP_MINUTES
        total = (math.floor(units) + 1 if steps > 0 else math.ceil(units) - 1) * self.STEP_MINUTES
        total %= 24 * 60
        self.hour_box.setValue(total // 60)
        self.setValue(total % 60)


class HoursSpinBox(DoubleSpinBox):
    """运行时长输入：0.1～24 小时，两位小数，步进按 0.5 就近对齐。

    不绑适配器：当前模式和值由页面统一保存，切到其他结束条件时保留上次输入。
    """

    STEP: float = 0.5

    def __init__(self, parent: QWidget) -> None:
        """设置范围、小数位和步进。"""
        super().__init__(parent)
        self.setRange(MIN_RUN_HOURS, MAX_RUN_HOURS)
        self.setDecimals(2)
        self.setSingleStep(self.STEP)
        self.setFixedWidth(140)
        # 手填过程中不逐字改值：半夜把 2 打成 1 就当成 1 小时开始跑，代价太大。
        self.setKeyboardTracking(False)

    def wheelEvent(self, event: QWheelEvent) -> None:
        """把滚轮交给页面滚动，防止滑过输入框就改掉时长。"""
        event.ignore()

    def stepBy(self, steps: int) -> None:
        """步进按钮吸附到 0.5 的整倍：1.25 上到 1.5、下到 1.0，1.6 上到 2.0、下到 1.5。

        单纯加减 singleStep 会让 1.25、1.75 这类手填值停在半档上，步进和手填混用时
        很难确认最终时长，所以上下都先吸附到 0.5 的整倍再走一格。
        """
        units = self.value() / self.STEP
        target = (math.floor(units) + 1 if steps > 0 else math.ceil(units) - 1) * self.STEP
        self.setValue(min(max(target, self.minimum()), self.maximum()))

    def textFromValue(self, value: float) -> str:
        """去掉末尾多余的 0：2 小时显示 2，2.25 显示 2.25。"""
        text = super().textFromValue(value)
        return text.rstrip('0').rstrip('.') if '.' in text else text


class AutoSaleSwitch(SwitchButton, AdapterInitMixin):
    """绑定自动出售开关，载入与编辑后都通知页面更新子设置。"""

    state_changed = Signal()

    def __init__(self, parent: QWidget) -> None:
        """沿用 Fluent 开关和适配器。"""
        SwitchButton.__init__(self, parent, indicatorPos=IndicatorPosition.RIGHT)
        AdapterInitMixin.__init__(self)
        # 只留开关本体：开或关看滑块位置，所在行的标题已说明含义。
        self.setOnText('')
        self.setOffText('')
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
        self.setOnText('')
        self.setOffText('')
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
    """「默认 / 自定义」两项切换，用于低优先级物品和出售范围。切换不清空自定义内容。"""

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


class CardsOutSelector(SegmentedWidget, AdapterInitMixin):
    """开房卡「可用卡用完后」：结束任务或自动购买，绑定布尔配置 ``auto_buy_keycard``。"""

    END: str = 'end'
    BUY: str = 'buy'

    state_changed = Signal()

    def __init__(self, parent: QWidget) -> None:
        """两项分段按钮，默认结束任务。"""
        SegmentedWidget.__init__(self, parent)
        AdapterInitMixin.__init__(self)
        self.addItem(self.END, '结束任务')
        self.addItem(self.BUY, '自动购买')
        self.setCurrentItem(self.END)
        self.setFixedWidth(180)
        self.setAccessibleName('可用卡用完后')
        self.currentItemChanged.connect(self._save_value)

    def is_buy(self) -> bool:
        """当前是否选了自动购买。"""
        return self.currentRouteKey() == self.BUY

    def _set_value_from_adapter(self, value: bool) -> None:
        """载入配置，不发送保存信号。"""
        with QtCore.QSignalBlocker(self):
            self.setCurrentItem(self.BUY if value else self.END)
        self.setEnabled(True)
        self.state_changed.emit()

    def _save_value(self, key: str) -> None:
        """保存为布尔值，再刷新可见区域。"""
        if self.adapter is not None:
            self.adapter.set_value(key == self.BUY)
        self.state_changed.emit()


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

    def __init__(self, name: str, parent: QWidget, note: str = '') -> None:
        """
        Args:
            name: 物品类型，显示在左侧。
            note: 类型名下方的小字说明，例如「其他」包含哪些物品；空串表示没有。
        """
        super().__init__(parent)
        self.setFixedWidth(self.WIDTH)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(10)
        names = QVBoxLayout()
        names.setContentsMargins(0, 0, 0, 0)
        names.setSpacing(0)
        label = BodyLabel(name, self)
        label.setFixedWidth(72)
        names.addWidget(label)
        if note:
            caption = CaptionLabel(note, self)
            caption.setFixedWidth(72)
            caption.setToolTip(f'{name}：{note}')
            names.addWidget(caption)
        row.addLayout(names)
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


_PILL_COLORS: dict[str, tuple[tuple[str, str], tuple[str, str]]] = {
    'ok': (('#0f7b3f', '#dff6dd'), ('#8fd6a8', '#23382a')),
    'warn': (('#795200', '#fff3d6'), ('#ffda82', '#473a20')),
    'neutral': (('#5f6368', 'rgba(0, 0, 0, 0.05)'), ('#a8abb0', 'rgba(255, 255, 255, 0.08)')),
}
"""胶囊配色：亮色、暗色主题各一组，依次为文字和底色。"""


class StatePill(QLabel):
    """圆角胶囊：「默认 / 已修改」状态，或选择卡上的适用范围。"""

    def __init__(self, parent: QWidget, dot: bool = True) -> None:
        """
        Args:
            dot: 文字前是否带状态圆点；适用范围标签不带。
        """
        super().__init__(parent)
        self._dot: bool = dot
        self.setObjectName('statePill')
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        # 先登记到主题样式管理，下面的自定义样式才会生效并随主题切换。
        FluentStyleSheet.LABEL.apply(self)
        setFont(self, 12)

    def set_modified_count(self, count: int) -> None:
        if count:
            self.set_state(f'已修改 {count}', 'warn')
        else:
            self.set_state('默认', 'ok')

    def set_state(self, text: str, kind: str) -> None:
        """设置文字和配色；``kind`` 取 ok、warn 或 neutral。"""
        self.setText(f'● {text}' if self._dot else text)
        setCustomStyleSheet(
            self,
            *(
                f'QLabel#statePill {{ color: {color}; background: {background}; '
                f'border-radius: 10px; padding: 2px 10px; }}'
                for color, background in _PILL_COLORS[kind]
            ),
        )


class ElidedCaption(CaptionLabel):
    """单行说明：放不下时末尾省略，悬停显示全文。不按文字撑宽所在的行。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._full_text: str = ''
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(40)

    def set_full_text(self, text: str) -> None:
        """设置全文，按当前宽度显示。"""
        self._full_text = text
        self.setToolTip(text)
        self._elide()

    def resizeEvent(self, event: QResizeEvent) -> None:
        """宽度变了重新省略。"""
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        self.setText(self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, self.width()))


class AdvancedSection(QWidget):
    """折叠只隐藏整组容器，保留组内由开关和方案决定的卡片可见性。"""

    def __init__(
        self, title: str, cards: list[QWidget], reset: HyperlinkButton, parent: QWidget,
    ) -> None:
        super().__init__(parent)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        self.header: TransparentPushButton = TransparentPushButton(self)
        self.header.setCheckable(True)
        self.header.setAccessibleName(title)
        self.header.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.header.setFixedHeight(38)
        row = QHBoxLayout(self.header)
        row.setContentsMargins(4, 0, 10, 0)
        row.setSpacing(10)
        label = StrongBodyLabel(title, self.header)
        self.summary: ElidedCaption = ElidedCaption(self.header)
        # 展开时留出摘要位置，使恢复按钮、状态和箭头始终靠右。
        policy = self.summary.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.summary.setSizePolicy(policy)
        self.pill: StatePill = StatePill(self.header)
        self._arrow: IconWidget = IconWidget(self.header)
        self._arrow.setFixedSize(12, 12)
        # 标题和箭头共用按钮的鼠标与键盘行为，恢复默认独立接收点击。
        for child in (label, self.pill, self._arrow):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(label)
        row.addWidget(self.summary, 1)
        row.addWidget(reset)
        row.addWidget(self.pill)
        row.addWidget(self._arrow)
        column.addWidget(self.header)
        self._body: QWidget = QWidget(self)
        body = QVBoxLayout(self._body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(4)
        for card in cards:
            body.addWidget(card)
        column.addWidget(self._body)
        self.header.toggled.connect(self._show_body)
        self.header.setChecked(True)

    def is_expanded(self) -> bool:
        return self.header.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        self.header.setChecked(expanded)

    def set_summary(self, text: str) -> None:
        self.summary.set_full_text(text)

    def set_modified_count(self, count: int) -> None:
        self.pill.set_modified_count(count)

    def _show_body(self, expanded: bool) -> None:
        self._body.setVisible(expanded)
        self.summary.setVisible(not expanded)
        self._arrow.setIcon(FluentIcon.CHEVRON_DOWN_MED if expanded else FluentIcon.CHEVRON_RIGHT_MED)
        self.header.setToolTip('收起' if expanded else '展开')


class _FlowHost(QWidget):
    """承接流式布局的容器：按当前宽度计算换行后的高度，避免胶囊被截断。"""

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        layout = self.layout()
        if layout is not None and layout.hasHeightForWidth() and self.width() > 0:
            hint.setHeight(layout.totalHeightForWidth(self.width()))
        return hint

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        layout = self.layout()
        if layout is not None and layout.hasHeightForWidth() and self.width() > 0:
            hint.setHeight(layout.totalHeightForWidth(self.width()))
        return hint

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self.updateGeometry()


class ModeChoiceCard(CardWidget):
    """运行模式的选择卡：图标、名称、单选圈、简介和适用范围标签。选中时描主题色边框。"""

    def __init__(self, key: str, icon: FluentIconBase, title: str, parent: QWidget) -> None:
        """
        Args:
            key: 模式取值，点击后由页面读取。
            icon: 卡片左上角图标。
            title: 模式名称。
        """
        super().__init__(parent)
        self.key: str = key
        self._selected: bool = False
        self.setBorderRadius(8)
        self.setMinimumHeight(112)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(f'运行模式-{title}')
        icon_widget = IconWidget(icon, self)
        icon_widget.setFixedSize(18, 18)
        self._radio: RadioButton = RadioButton(self)
        # 单选圈只显示状态，点击由整张卡片处理。
        self._radio.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._radio.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._desc: CaptionLabel = CaptionLabel(self)
        self._desc.setWordWrap(True)
        self._tags_host: _FlowHost = _FlowHost(self)
        self._tags_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._tags: FlowLayout = FlowLayout(self._tags_host, needAni=False)
        self._tags.setContentsMargins(0, 0, 0, 0)
        self._tags.setHorizontalSpacing(6)
        self._tags.setVerticalSpacing(6)
        self._tag_widgets: list[StatePill] = []
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(icon_widget)
        top.addWidget(StrongBodyLabel(title, self))
        top.addStretch(1)
        top.addWidget(self._radio)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 12, 14)
        layout.setSpacing(6)
        layout.addLayout(top)
        layout.addWidget(self._desc)
        layout.addStretch(1)
        layout.addWidget(self._tags_host)

    def set_content(self, desc: str, tags: tuple[str, ...]) -> None:
        """设置简介和适用范围标签。"""
        self._desc.setText(desc)
        for pill in self._tag_widgets:
            self._tags.removeWidget(pill)
            pill.hide()
            pill.deleteLater()
        self._tag_widgets = []
        for text in tags:
            pill = StatePill(self._tags_host, dot=False)
            pill.set_state(text, 'neutral')
            self._tags.addWidget(pill)
            self._tag_widgets.append(pill)
        self._tags_host.updateGeometry()

    def set_selected(self, selected: bool) -> None:
        """切换选中状态，不发出信号。"""
        self._selected = selected
        self._radio.setChecked(selected)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        """在卡片底色之上，给选中的卡片描主题色边框。"""
        super().paintEvent(event)
        if not self._selected:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(themeColor(), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75), 8, 8)


class NavigationEntryCard(CardWidget):
    """二级页面入口行：图标、标题、一行摘要、可选操作控件、状态胶囊和右箭头。"""

    def __init__(self, icon: FluentIconBase, title: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setFixedHeight(56)
        self.setBorderRadius(6)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(title)
        icon_widget = IconWidget(icon, self)
        icon_widget.setFixedSize(16, 16)
        self.summary: ElidedCaption = ElidedCaption(self)
        self.pill: StatePill = StatePill(self)
        chevron = IconWidget(FluentIcon.CHEVRON_RIGHT_MED, self)
        chevron.setFixedSize(12, 12)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 0, 18, 0)
        layout.setSpacing(12)
        layout.addWidget(icon_widget)
        layout.addWidget(BodyLabel(title, self))
        layout.addWidget(self.summary, 1)
        layout.addWidget(self.pill)
        layout.addWidget(chevron)

    def add_action(self, widget: QWidget) -> None:
        """在状态胶囊左侧放一个操作控件；点控件本身不会触发进入二级页面。"""
        layout = self.layout()
        layout.insertWidget(layout.indexOf(self.pill), widget)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """只响应左键按下。"""
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        """只在卡片内松开左键时触发进入，避免右键或拖出误触。"""
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        if self.rect().contains(event.position().toPoint()):
            super().mouseReleaseEvent(event)
        else:
            super(CardWidget, self).mouseReleaseEvent(event)


class RoomCheckList(QWidget):
    """开房卡房间列表：多图时按地图分组，每张地图至少保留一个已选房间。"""

    changed = Signal(list)
    """勾选变化后发出，参数为按显示顺序排列的已选房间标识。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._groups: dict[str, list[tuple[str, str]]] = {}
        self._boxes: dict[str, CheckBox] = {}
        self._spawns: dict[str, str] = {}
        """房间标识 → 可去的出生点说明；没有的房间不显示。"""
        self._layout: QVBoxLayout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(2)

    def set_rooms(
        self, groups: dict[str, list[tuple[str, str]]], selected: list[str], spawns: dict[str, str] | None = None,
    ) -> None:
        """换一组房间和勾选，不发出信号。

        Args:
            groups: 地图名到房间列表的映射，组内 ``(标识, 显示名称)`` 按房间清单顺序排列。
            selected: 已选房间标识，忽略当前各组之外的房间。
            spawns: 各房间可去的出生点说明，显示在行右侧。
        """
        self._groups = groups
        self._spawns = dict(spawns or {})
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._boxes = {}
        for map_id, rooms in groups.items():
            if len(groups) > 1:
                if self._layout.count():
                    self._layout.addWidget(GroupSeparator(self))
                title = StrongBodyLabel(map_id, self)
                title.setContentsMargins(0, 6, 0, 4)
                self._layout.addWidget(title)
            for room_id, name in rooms:
                self._layout.addWidget(self._make_row(room_id, name, room_id in selected))
        self._sync_enabled()

    def selected(self) -> list[str]:
        """按显示顺序返回各组的已选房间。"""
        return [room_id for room_id, box in self._boxes.items() if box.isChecked()]

    def set_checked(self, room_id: str, checked: bool) -> None:
        """勾选或取消一个房间，和用户点击一样发出信号；组内只剩 1 个时不能取消。"""
        box = self._boxes.get(room_id)
        if box is not None and box.isEnabled():
            box.setChecked(checked)

    def _make_row(self, room_id: str, name: str, checked: bool) -> QWidget:
        """一行：勾选框（带房间名）、可去的出生点。"""
        row = QWidget(self)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(16 if len(self._groups) > 1 else 0, 2, 0, 2)
        layout.setSpacing(10)
        box = CheckBox(name, row)
        box.setChecked(checked)
        box.setAccessibleName(f'开房卡房间{name}')
        box.stateChanged.connect(lambda _state: self._on_toggled())
        self._boxes[room_id] = box
        layout.addWidget(box)
        layout.addStretch(1)
        spawns = self._spawns.get(room_id)
        if spawns:
            hint = CaptionLabel(spawns, row)
            hint.setTextColor(QColor(0, 0, 0, 140), QColor(255, 255, 255, 140))
            layout.addWidget(hint)
        return row

    def _sync_enabled(self) -> None:
        """每张开启开房卡的地图都需要房间，其他组的勾选不能解除本组的限制。"""
        for rooms in self._groups.values():
            boxes = [self._boxes[room_id] for room_id, _name in rooms]
            checked = sum(box.isChecked() for box in boxes)
            for box in boxes:
                box.setEnabled(checked != 1 or not box.isChecked())

    def _on_toggled(self) -> None:
        self._sync_enabled()
        self.changed.emit(self.selected())


class _RallyOptionButton(QPushButton):
    """拉力模式策略表中的单个策略按钮：选中描主题色边框，不可用时置灰。"""

    def __init__(self, text: str, *, multi: bool, parent: QWidget) -> None:
        super().__init__(text, parent)
        self._multi: bool = multi
        self._hovered: bool = False
        self.setCheckable(True)
        self.setFixedHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        setFont(self, 13)
        qconfig.themeChanged.connect(self.update)

    def setEnabled(self, enabled: bool) -> None:
        """禁用时恢复普通指针并重绘置灰态。"""
        super().setEnabled(enabled)
        self.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)
        self.update()

    def enterEvent(self, event: QtCore.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event: QPaintEvent) -> None:
        """自绘圆角胶囊框、多选/单选指示器与文字，自动适配明暗主题与禁用态。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = isDarkTheme()
        enabled = self.isEnabled()
        checked = self.isChecked() and enabled
        accent = themeColor()

        if checked:
            fill = QColor(accent.red(), accent.green(), accent.blue(), 34 if dark else 22)
            border = accent
            border_width = 1.5
            text_color = QColor('#ffffff') if dark else QColor('#1a1a1a')
        elif not enabled:
            fill = QColor(255, 255, 255, 5) if dark else QColor(0, 0, 0, 5)
            border = QColor(255, 255, 255, 18) if dark else QColor(0, 0, 0, 18)
            border_width = 1.0
            text_color = QColor(255, 255, 255, 76) if dark else QColor(0, 0, 0, 82)
        else:
            alpha = 18 if self._hovered else 8
            fill = QColor(255, 255, 255, alpha) if dark else QColor(0, 0, 0, alpha)
            border = QColor(255, 255, 255, 42 if self._hovered else 30) if dark else QColor(
                0, 0, 0, 48 if self._hovered else 32,
            )
            border_width = 1.0
            text_color = QColor('#e6e6e6') if dark else QColor('#262626')

        rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        painter.setPen(QPen(border, border_width))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, 6.0, 6.0)

        # 左侧指示器：跑刀／开房卡为可多选圆角方框，跳过为互斥圆圈。
        size = 14.0
        iy = (self.height() - size) / 2.0
        indicator = QRectF(12.0, iy, size, size)
        if self._multi:
            if checked:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(accent)
                painter.drawRoundedRect(indicator, 3.5, 3.5)
                check_ink = QColor('#111111') if accent.lightness() > 145 else QColor('#ffffff')
                pen = QPen(check_ink, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                path = QPainterPath(QPointF(indicator.left() + 3.2, indicator.center().y() + 0.2))
                path.lineTo(QPointF(indicator.left() + 5.8, indicator.bottom() - 3.3))
                path.lineTo(QPointF(indicator.right() - 2.9, indicator.top() + 3.6))
                painter.drawPath(path)
            else:
                ring_color = (
                    QColor(255, 255, 255, 55 if not enabled else 110)
                    if dark else QColor(0, 0, 0, 55 if not enabled else 100)
                )
                painter.setPen(QPen(ring_color, 1.2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(indicator, 3.5, 3.5)
        elif checked:
            painter.setPen(QPen(accent, 1.6))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(indicator)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.drawEllipse(indicator.adjusted(3.6, 3.6, -3.6, -3.6))
        else:
            ring_color = QColor(255, 255, 255, 110) if dark else QColor(0, 0, 0, 100)
            painter.setPen(QPen(ring_color, 1.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(indicator)

        painter.setPen(text_color)
        painter.setFont(self.font())
        text_rect = QRectF(34.0, 0.0, max(0.0, self.width() - 42.0), float(self.height()))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())


class RallyMapMatrix(SimpleCardWidget):
    """拉力模式分地图策略表：每张地图可同时开启跑刀与开房卡，或互斥选择跳过；未开路线项置灰。"""

    SKIP_KEY: str = 'skip'
    changed = Signal(dict)
    """策略变更时发出，参数为 ``{地图名: ('run', ...)}``（跳过为空元组）。"""

    _MAP_COL_WIDTH: int = 160

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setBorderRadius(8)
        self._modes: dict[str, tuple[str, ...]] = dict.fromkeys(MAPS, ())
        self._buttons: dict[tuple[str, str], _RallyOptionButton] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QWidget(self)
        header_row = QHBoxLayout(header)
        header_row.setContentsMargins(16, 10, 16, 10)
        header_row.setSpacing(10)
        map_head = CaptionLabel('地图', header)
        map_head.setFixedWidth(self._MAP_COL_WIDTH)
        header_row.addWidget(map_head)
        for title in ('跑刀', '开房卡', '跳过'):
            label = CaptionLabel(title, header)
            header_row.addWidget(label, 1)
        layout.addWidget(header)

        for map_id in MAPS:
            layout.addWidget(GroupSeparator(self))
            row_widget = QWidget(self)
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(16, 8, 16, 8)
            row_layout.setSpacing(10)

            map_cell = QWidget(row_widget)
            map_cell.setFixedWidth(self._MAP_COL_WIDTH)
            map_box = QHBoxLayout(map_cell)
            map_box.setContentsMargins(0, 0, 0, 0)
            map_box.setSpacing(8)
            icon = IconWidget(FluentIcon.GLOBE, map_cell)
            icon.setFixedSize(16, 16)
            map_box.addWidget(icon)
            map_box.addWidget(BodyLabel(map_id, map_cell))
            map_box.addStretch(1)
            row_layout.addWidget(map_cell)

            for key, label, multi in (
                (RALLY_ACTION_RUN, '跑刀', True),
                (RALLY_ACTION_KEYCARD, '开房卡', True),
                (self.SKIP_KEY, '跳过', False),
            ):
                btn = _RallyOptionButton(label, multi=multi, parent=row_widget)
                btn.setAccessibleName(f'拉力-{map_id}-{label}')
                btn.clicked.connect(
                    lambda _checked=False, target_map=map_id, target_key=key: self._on_clicked(target_map, target_key),
                )
                row_layout.addWidget(btn, 1)
                self._buttons[(map_id, key)] = btn
            layout.addWidget(row_widget)

        layout.addWidget(GroupSeparator(self))
        footer = QWidget(self)
        footer_row = QHBoxLayout(footer)
        footer_row.setContentsMargins(16, 8, 16, 10)
        hint = CaptionLabel(
            '同一地图可同时开启跑刀与开房卡；同出生点两种路线均开启时优先使用跑刀路线。未在路线编辑器中开启的模式会置灰。',
            footer,
        )
        hint.setWordWrap(True)
        footer_row.addWidget(hint)
        layout.addWidget(footer)

    def button(self, map_id: str, action: str) -> _RallyOptionButton:
        """取指定地图和策略列（``run`` / ``keycard`` / ``skip``）对应的按钮。"""
        return self._buttons[(map_id, action)]

    def set_state(
        self,
        modes: dict[str, tuple[str, ...]],
        availability: dict[str, tuple[bool, bool]],
        reasons: dict[str, tuple[str, str]],
    ) -> None:
        """刷新三张地图的选中与可用态，不发出变更信号。"""
        self._modes = {
            map_id: tuple(action for action in RALLY_ACTIONS if action in modes.get(map_id, ()))
            for map_id in MAPS
        }
        for map_id in MAPS:
            can_run, can_keycard = availability.get(map_id, (False, False))
            run_reason, keycard_reason = reasons.get(map_id, ('', ''))
            run_btn = self._buttons[(map_id, RALLY_ACTION_RUN)]
            keycard_btn = self._buttons[(map_id, RALLY_ACTION_KEYCARD)]
            skip_btn = self._buttons[(map_id, self.SKIP_KEY)]

            active = self._modes[map_id]
            run_on = can_run and RALLY_ACTION_RUN in active
            keycard_on = can_keycard and RALLY_ACTION_KEYCARD in active
            self._modes[map_id] = tuple(
                action for action, on in (
                    (RALLY_ACTION_RUN, run_on),
                    (RALLY_ACTION_KEYCARD, keycard_on),
                ) if on
            )
            with QtCore.QSignalBlocker(run_btn), QtCore.QSignalBlocker(keycard_btn), QtCore.QSignalBlocker(skip_btn):
                run_btn.setEnabled(can_run)
                run_btn.setToolTip('' if can_run else run_reason)
                run_btn.setChecked(run_on)
                keycard_btn.setEnabled(can_keycard)
                keycard_btn.setToolTip('' if can_keycard else keycard_reason)
                keycard_btn.setChecked(keycard_on)
                skip_btn.setEnabled(True)
                skip_btn.setChecked(not run_on and not keycard_on)
            run_btn.update()
            keycard_btn.update()
            skip_btn.update()

    def _on_clicked(self, map_id: str, key: str) -> None:
        """处理单个按钮点击：跑刀与开房卡可同时开启，跳过与之互斥，全取消自动回落跳过。"""
        run_btn = self._buttons[(map_id, RALLY_ACTION_RUN)]
        keycard_btn = self._buttons[(map_id, RALLY_ACTION_KEYCARD)]
        skip_btn = self._buttons[(map_id, self.SKIP_KEY)]
        current = set(self._modes.get(map_id, ()))
        if key == self.SKIP_KEY:
            current.clear()
        elif key in current:
            current.remove(key)
        else:
            current.add(key)
        new_actions = tuple(action for action in RALLY_ACTIONS if action in current)
        self._modes[map_id] = new_actions
        with QtCore.QSignalBlocker(run_btn), QtCore.QSignalBlocker(keycard_btn), QtCore.QSignalBlocker(skip_btn):
            run_btn.setChecked(RALLY_ACTION_RUN in new_actions)
            keycard_btn.setChecked(RALLY_ACTION_KEYCARD in new_actions)
            skip_btn.setChecked(not new_actions)
        run_btn.update()
        keycard_btn.update()
        skip_btn.update()
        self.changed.emit(dict(self._modes))
