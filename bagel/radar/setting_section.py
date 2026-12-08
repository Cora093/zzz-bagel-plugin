"""宝箱雷达设置分组：挂载于贝果设置页的独立可折叠 Fluent 区域。

沿用贝果设置页的 ``CollapseHeader``、``ExpandSettingCardGroup`` 与禁滚轮控件，
在手风琴顶部放置紧凑状态/提醒条，并通过二级推入入口打开「显示点位与图例」子页，
集中管理雷达启停、游戏窗口缺失提示、显示参数、足迹与 DUKE 数据刷新。
"""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

from one_dragon_qt.utils.config_utils import get_prop_adapter
from one_dragon_qt.widgets.setting_card.expand_setting_card_group import (
    ExpandSettingCardGroup,
)
from one_dragon_qt.widgets.setting_card.setting_card_base import SettingCardBase
from PySide6.QtCore import QRectF, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QCloseEvent, QColor, QPainter, QPaintEvent, QPen, QResizeEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    FluentIcon,
    FluentIconBase,
    IconWidget,
    IndicatorPosition,
    InfoBar,
    InfoBarIcon,
    InfoBarPosition,
    PushButton,
    SimpleCardWidget,
    SwitchButton,
    isDarkTheme,
)

from ..gui.setting_widgets import (
    CollapseHeader,
    CountSpinBox,
    SettingSwitch,
    StatePill,
)
from .duke_data import (
    DEFAULT_SHOW_KINDS,
    DUKE_SITE,
    KIND_STYLES,
)
from .kinds_subpage import RadarKindsSubPage
from .radar_manager import RadarManager, get_radar_manager
from .settings import (
    FOOTPRINT_OPACITY_MAX,
    FOOTPRINT_OPACITY_MIN,
    FOOTPRINT_RADIUS_MAX,
    FOOTPRINT_RADIUS_MIN,
    RADAR_OPACITY_MAX,
    RADAR_OPACITY_MIN,
)

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext

    from ..config import BagelConfig

_SECTION_INDENT: int = 24
"""展开内容相对折叠标题行的左缩进，与高级设置分组对齐。"""

_ROW_INDENT: int = 32
"""子折叠组内部行的左缩进，与贝果设置页一致。"""

_ROW_TEXT_LEFT: int = 48
"""自由内容区左内边距，与行卡标题文字对齐。"""

_IDLE_REMINDER_TEXT: str = (
    '雷达未启动 · 手动游玩时在游戏画面上实时标注宝箱点位，自动跑刀开始时会自动关闭'
)
"""未启动雷达时展示在手风琴最上方的单条精简提醒。"""

_STATUS_COLORS: dict[str, tuple[InfoBarIcon, str, str]] = {
    'idle': (InfoBarIcon.INFORMATION, '#5f6368', '#a8abb0'),
    'ok': (InfoBarIcon.SUCCESS, '#0f7b3f', '#8fd6a8'),
    'warn': (InfoBarIcon.WARNING, '#805000', '#e9c986'),
}
"""顶部状态/提醒条配色：图标与明暗主题文字色。"""

_WARN_BANNER_PALETTE: tuple[tuple[str, str], tuple[str, str]] = (
    ('#fff8e6', '#e0b96b'),
    ('#3d3119', '#8a6d32'),
)
"""告警态顶部提醒条背景与边框色（亮色、暗色）。"""

DATA_ATTRIBUTION: str = (
    f'点位数据来自 DUKE（{DUKE_SITE}/），雅努斯幻境与城郊幻境原图与标点作者 @KELZERO，'
    '黑水基地使用 3.4 客户端配置与解包标定。数据在运行时拉取并缓存在本机，离线时使用本地缓存。\n'
    '精度说明：雅努斯幻境与黑水基地换算较准；城郊幻境配准为估计值，部分区域可能存在偏差。'
    '黑水基地按楼层自动过滤并匹配大地图；雅努斯与城郊点位不含楼层信息。'
)
"""DUKE 数据来源与精度说明。"""


class _RadarSpinBox(CountSpinBox):
    """带异步载入完成信号的禁滚轮计数框，避免异步回填覆盖子控件的置灰状态。"""

    adapter_applied = Signal()

    def _on_adapter_value_applied(self, value: object) -> None:
        super()._on_adapter_value_applied(value)
        self.adapter_applied.emit()


class _AdaptiveBody(QWidget):
    """按当前宽度计算高度的自由内容容器，避免折叠组为换行文字留过多空白。"""

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        layout = self.layout()
        if layout is not None and layout.hasHeightForWidth() and self.width() > 0:
            hint.setHeight(layout.totalHeightForWidth(self.width()))
        return hint

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self.updateGeometry()


class _StatusBannerCard(SimpleCardWidget):
    """手风琴最上方的紧凑提醒/状态条：告警态绘制琥珀高亮底色与描边，纵向不拉伸。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._level: str = 'idle'
        self.setBorderRadius(6)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

    @property
    def level(self) -> str:
        """当前视觉级别：``idle``、``ok`` 或 ``warn``。"""
        return self._level

    def set_level(self, level: str) -> None:
        """切换状态级别并重绘背景高亮。"""
        if self._level != level:
            self._level = level
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        """告警态使用明暗自适应琥珀底色和边框，其余状态沿用标准 Fluent 卡片样式。"""
        if self._level != 'warn':
            super().paintEvent(event)
            return
        bg, border = _WARN_BANNER_PALETTE[isDarkTheme()]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(QColor(bg))
        painter.setPen(QPen(QColor(border), 1.0))
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.drawRoundedRect(rect, 6, 6)


class _NavEntryCard(CardWidget):
    """可整卡点击的二级页面入口行卡：左侧图标与标题摘要，右侧提示字与右箭头。"""

    def __init__(
        self,
        icon: FluentIconBase,
        title: str,
        content: str,
        action_text: str,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.setFixedHeight(64)
        self.setBorderRadius(6)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(title)

        row = QHBoxLayout(self)
        row.setContentsMargins(16, 0, 18, 0)
        row.setSpacing(14)

        icon_widget = IconWidget(icon, self)
        icon_widget.setFixedSize(16, 16)
        row.addWidget(icon_widget, 0, Qt.AlignmentFlag.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        text_col.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.title_label: BodyLabel = BodyLabel(title, self)
        self.content_label: CaptionLabel = CaptionLabel(content, self)
        text_col.addWidget(self.title_label)
        text_col.addWidget(self.content_label)
        row.addLayout(text_col, 1)

        action_label = CaptionLabel(action_text, self)
        row.addWidget(action_label, 0, Qt.AlignmentFlag.AlignVCenter)

        chevron = IconWidget(FluentIcon.CHEVRON_RIGHT_MED, self)
        chevron.setFixedSize(12, 12)
        row.addWidget(chevron, 0, Qt.AlignmentFlag.AlignVCenter)

    def setContent(self, content: str) -> None:
        """更新卡片副标题摘要。"""
        self.content_label.setText(content)


def _make_row_card(
    icon: FluentIconBase,
    title: str,
    content: str,
    parent: QWidget,
    widgets: list[QWidget],
    indent: int = 0,
) -> SettingCardBase:
    """一行雷达设置卡，视觉规格与 ``BagelSettingInterface._row_card`` 一致。"""
    card = SettingCardBase(icon=icon, title=title, content=content, parent=parent)
    card.setFixedHeight(64)
    if indent:
        margins = card.hBoxLayout.contentsMargins()
        margins.setLeft(margins.left() + indent)
        card.hBoxLayout.setContentsMargins(margins)
    for widget in widgets:
        card.hBoxLayout.addWidget(widget, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(8)
    card.hBoxLayout.addSpacing(8)
    return card


def _make_body(parent: QWidget, left: int = _ROW_TEXT_LEFT) -> tuple[QWidget, QVBoxLayout]:
    """创建子折叠组内的自由内容区。"""
    body = _AdaptiveBody(parent)
    layout = QVBoxLayout(body)
    layout.setContentsMargins(left, 14, 20, 16)
    layout.setSpacing(12)
    return body, layout


def _make_runtime_switch(name: str, parent: QWidget) -> SwitchButton:
    """不直接绑定配置的运行期开关（启用雷达 / 预览范围）。"""
    switch = SwitchButton(parent, indicatorPos=IndicatorPosition.RIGHT)
    switch.setOnText('')
    switch.setOffText('')
    switch.setAccessibleName(name)
    return switch


_NO_DATA_SUFFIX_MARKER: str = '；没有点位数据'
"""``RadarManager._on_thread_status`` 在无缓存时追加的提示前缀。"""


def _is_window_missing_status(text: str) -> bool:
    """判断状态文案是否表示游戏未启动或找不到游戏窗口。"""
    return '未检测到游戏窗口' in text or '等待游戏窗口' in text or '游戏窗口已关闭' in text


def _extract_no_data_suffix(text: str) -> str:
    """提取状态文案末尾的无缓存提醒后缀，不存在时返回空串。"""
    index = text.find(_NO_DATA_SUFFIX_MARKER)
    return text[index:] if index != -1 else ''


def _compose_warning_status(message: str, status_text: str) -> str:
    """保留完整窗口缺失提示，并尽量拼接状态文案里的无缓存提醒后缀。"""
    suffix = _extract_no_data_suffix(status_text)
    if not suffix or suffix in message:
        return message
    return f'{message}{suffix}'


class RadarSettingSection(QWidget):
    """贝果设置页中的独立「宝箱雷达」可折叠分组。"""

    open_kinds_requested = Signal()
    """用户点击「显示点位与图例」入口卡时发出，由宿主设置页推入二级子页。"""

    def __init__(
        self,
        ctx: ZContext,
        parent: QWidget | None = None,
        *,
        host_interface: QWidget | None = None,
        manager: RadarManager | None = None,
    ) -> None:
        """
        Args:
            ctx: 运行上下文。
            parent: Qt 父控件。
            host_interface: 宿主设置页，用于挂载 ``InfoBar`` 提示；缺省时自动取顶层窗口。
            manager: 可选注入的 ``RadarManager``（主要用于测试）；缺省取全局单例。
        """
        super().__init__(parent)
        self.ctx: ZContext = ctx
        self._host_interface: QWidget | None = host_interface
        self.manager: RadarManager = get_radar_manager(ctx) if manager is None else manager
        self.config: BagelConfig | None = None
        self._config_loaded: bool = False
        self._warning_active: bool = False
        self._warning_message: str = ''
        self._manager_connected: bool = False

        # 二级推入页先挂在本控件下保持生命周期，由宿主设置页装入页面栈后自动移交父对象。
        self.kinds_subpage: RadarKindsSubPage = RadarKindsSubPage(self)
        self.kinds_subpage.hide()
        self.kinds_subpage.kinds_changed.connect(self._on_kinds_changed)

        self.kind_checkboxes: dict[str, CheckBox] = self.kinds_subpage.kind_checkboxes
        """点位类型键 → 勾选框（位于二级推入页）。"""
        self.kind_blackwater_badges: dict[str, QLabel] = self.kinds_subpage.kind_blackwater_badges
        """仅黑水点位类型键 → 黑水标签（位于二级推入页）。"""
        self.group_count_labels: dict[str, CaptionLabel] = self.kinds_subpage.group_count_labels
        """分组键 → 已选/总数标签（位于二级推入页）。"""
        self.group_select_all_buttons: dict[str, PushButton] = (
            self.kinds_subpage.group_select_all_buttons
        )
        """分组键 → 组内一键全选按钮（位于二级推入页）。"""
        self.group_clear_buttons: dict[str, PushButton] = (
            self.kinds_subpage.group_clear_buttons
        )
        """分组键 → 组内一键清空按钮（位于二级推入页）。"""
        self.preset_default_btn: PushButton = self.kinds_subpage.preset_default_btn
        self.preset_all_btn: PushButton = self.kinds_subpage.preset_all_btn
        self.preset_clear_btn: PushButton = self.kinds_subpage.preset_clear_btn
        self.kinds_count_label: StatePill = self.kinds_subpage.kinds_count_label
        self.blackwater_hint_label: CaptionLabel = self.kinds_subpage.blackwater_hint_label

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)

        self.header: CollapseHeader = CollapseHeader(FluentIcon.GLOBE, '宝箱雷达', self)
        self.header.toggled.connect(self.set_expanded)
        root.addWidget(self.header)

        self.body: QWidget = QWidget(self)
        self.body_layout: QVBoxLayout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(_SECTION_INDENT, 0, 0, 0)
        self.body_layout.setSpacing(4)

        self._build_top_reminder(self.body_layout)
        self._build_runtime_controls(self.body_layout)
        self._build_display_controls(self.body_layout)
        self._build_kinds_entry(self.body_layout)
        self._build_footprint_group(self.body_layout)
        self._build_data_section(self.body_layout)

        self.body.setVisible(False)
        root.addWidget(self.body)

        self._connect_manager()
        self._sync_from_manager()

    def _build_top_reminder(self, layout: QVBoxLayout) -> None:
        """手风琴最上方的单条提醒/状态条，位于启用开关与全部卡片之上。"""
        self.status_card: _StatusBannerCard = _StatusBannerCard(self.body)
        status_row = QHBoxLayout(self.status_card)
        status_row.setContentsMargins(16, 10, 16, 10)
        status_row.setSpacing(8)
        self.status_icon: IconWidget = IconWidget(InfoBarIcon.INFORMATION, self.status_card)
        self.status_icon.setFixedSize(16, 16)
        status_row.addWidget(self.status_icon, 0, Qt.AlignmentFlag.AlignTop)
        self.status_label: BodyLabel = BodyLabel('', self.status_card)
        self.status_label.setWordWrap(True)
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum,
        )
        status_row.addWidget(self.status_label, 1, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.status_card)

    def _build_runtime_controls(self, layout: QVBoxLayout) -> None:
        """运行开关与小地图范围预览开关。"""
        self.run_switch: SwitchButton = _make_runtime_switch('启用宝箱雷达', self.body)
        self.run_switch.checkedChanged.connect(self._on_run_toggled)
        self.run_card: SettingCardBase = _make_row_card(
            FluentIcon.PLAY,
            '启用宝箱雷达',
            '手动游玩时在游戏小地图上实时标注宝箱点位；自动跑刀开始时会自动关闭',
            self.body,
            [self.run_switch],
        )
        layout.addWidget(self.run_card)

        self.preview_switch: SwitchButton = _make_runtime_switch('预览小地图范围', self.body)
        self.preview_switch.checkedChanged.connect(self._on_preview_toggled)
        layout.addWidget(_make_row_card(
            FluentIcon.VIEW,
            '预览区域',
            '未定位到玩家时也画出小地图范围的虚线圈，确认浮层与游戏画面对齐；不会保存',
            self.body,
            [self.preview_switch],
        ))

    def _build_display_controls(self, layout: QVBoxLayout) -> None:
        """大地图叠加、标注不透明度与防截屏开关。"""
        self.big_map_switch: SettingSwitch = SettingSwitch('大地图叠加', self.body)
        self.big_map_switch.state_changed.connect(self._on_setting_changed)
        layout.addWidget(_make_row_card(
            FluentIcon.GLOBE,
            '大地图叠加',
            '打开局内大地图时把点位投影到大地图上；黑水基地按当前楼层自动匹配',
            self.body,
            [self.big_map_switch],
        ))

        self.opacity_spin: _RadarSpinBox = _RadarSpinBox(
            RADAR_OPACITY_MIN, RADAR_OPACITY_MAX, self.body,
        )
        self.opacity_spin.setSingleStep(5)
        self.opacity_spin.setAccessibleName('雷达不透明度')
        self.opacity_spin.valueChanged.connect(self._on_setting_changed)
        self.opacity_spin.adapter_applied.connect(self._refresh_summaries)
        layout.addWidget(_make_row_card(
            FluentIcon.BRIGHTNESS,
            '标注不透明度',
            '小地图与大地图点位的整体不透明度',
            self.body,
            [self.opacity_spin, BodyLabel('%', self.body)],
        ))

        self.capture_switch: SettingSwitch = SettingSwitch('雷达防截屏', self.body)
        self.capture_switch.state_changed.connect(self._on_setting_changed)
        layout.addWidget(_make_row_card(
            FluentIcon.CAMERA,
            '防截屏',
            '把雷达浮层排除在 BitBlt 等前台截图之外',
            self.body,
            [self.capture_switch],
        ))

    def _build_kinds_entry(self, layout: QVBoxLayout) -> None:
        """点位筛选与图例的紧凑入口行卡，点击推入二级配置页。"""
        self.kinds_entry_card: _NavEntryCard = _NavEntryCard(
            FluentIcon.TAG,
            '显示点位与图例',
            f'已选 {len(DEFAULT_SHOW_KINDS)} / {len(KIND_STYLES)} 类（高价值默认开启）',
            '进入配置',
            self.body,
        )
        self.kinds_entry_card.clicked.connect(self.open_kinds_requested.emit)
        layout.addWidget(self.kinds_entry_card)

    def _build_footprint_group(self, layout: QVBoxLayout) -> None:
        """足迹设置折叠组：开关、判定半径、走过点位不透明度与清空按钮。"""
        self.footprint_group: ExpandSettingCardGroup = ExpandSettingCardGroup(
            FluentIcon.HISTORY, '足迹记录', content=' ', parent=self.body,
        )
        self.footprint_switch: SettingSwitch = SettingSwitch('记录足迹', self.footprint_group)
        self.footprint_switch.state_changed.connect(self._on_setting_changed)

        self.footprint_radius_spin: _RadarSpinBox = _RadarSpinBox(
            FOOTPRINT_RADIUS_MIN, FOOTPRINT_RADIUS_MAX, self.footprint_group,
        )
        self.footprint_radius_spin.setSingleStep(1)
        self.footprint_radius_spin.setAccessibleName('足迹判定距离')
        self.footprint_radius_spin.valueChanged.connect(self._on_setting_changed)
        self.footprint_radius_spin.adapter_applied.connect(self._sync_footprint_controls)

        self.footprint_opacity_spin: _RadarSpinBox = _RadarSpinBox(
            FOOTPRINT_OPACITY_MIN, FOOTPRINT_OPACITY_MAX, self.footprint_group,
        )
        self.footprint_opacity_spin.setSingleStep(5)
        self.footprint_opacity_spin.setAccessibleName('已走过点位不透明度')
        self.footprint_opacity_spin.valueChanged.connect(self._on_setting_changed)
        self.footprint_opacity_spin.adapter_applied.connect(self._sync_footprint_controls)

        self.footprint_clear_btn: PushButton = PushButton('清空足迹', self.footprint_group)
        self.footprint_clear_btn.clicked.connect(self.manager.clear_footprints)

        note_body, note_layout = _make_body(self.footprint_group, _ROW_INDENT + _ROW_TEXT_LEFT)
        note = CaptionLabel(
            '靠近点位前后各约 1 秒内定位连续且无跳变才判定为已到访，因此走近后会晚约 1 秒变淡。'
            '黑水基地切换楼层会保留其余楼层足迹；换地图或换局自动清空。',
            note_body,
        )
        note.setWordWrap(True)
        note_layout.addWidget(note)

        self.footprint_group.addSettingCards([
            _make_row_card(
                FluentIcon.HISTORY,
                '记录足迹',
                '走近过的宝箱点位自动变淡，一眼看出哪些已经去过',
                self.footprint_group,
                [self.footprint_switch],
                _ROW_INDENT,
            ),
            _make_row_card(
                FluentIcon.PIN,
                '判定距离',
                '与点位的距离不超过它才算走近过（画布像素）',
                self.footprint_group,
                [self.footprint_radius_spin, BodyLabel('像素', self.footprint_group)],
                _ROW_INDENT,
            ),
            _make_row_card(
                FluentIcon.BRIGHTNESS,
                '已走过点位不透明度',
                '相对正常点位的百分比，越小越淡',
                self.footprint_group,
                [self.footprint_opacity_spin, BodyLabel('%', self.footprint_group)],
                _ROW_INDENT,
            ),
            _make_row_card(
                FluentIcon.BROOM,
                '清空足迹',
                '手动重置本局已记录的足迹',
                self.footprint_group,
                [self.footprint_clear_btn],
                _ROW_INDENT,
            ),
            note_body,
        ])
        layout.addWidget(self.footprint_group)

    def _build_data_section(self, layout: QVBoxLayout) -> None:
        """DUKE 点位数据刷新卡、各地图缓存概览与出处声明。"""
        self.refresh_btn: PushButton = PushButton('刷新数据', self.body)
        self.refresh_btn.clicked.connect(self._on_refresh_clicked)
        layout.addWidget(_make_row_card(
            FluentIcon.SYNC,
            'DUKE 点位数据',
            '从 dukezzz.com 拉取雅努斯幻境、城郊幻境与黑水基地最新点位',
            self.body,
            [self.refresh_btn],
        ))

        info_card = SimpleCardWidget(self.body)
        info_card.setBorderRadius(6)
        info_layout = QVBoxLayout(info_card)
        info_layout.setContentsMargins(16, 12, 16, 12)
        info_layout.setSpacing(6)
        self.data_summary_label: CaptionLabel = CaptionLabel('', info_card)
        self.data_summary_label.setWordWrap(True)
        info_layout.addWidget(self.data_summary_label)

        self.attribution_label: CaptionLabel = CaptionLabel(DATA_ATTRIBUTION, info_card)
        self.attribution_label.setWordWrap(True)
        info_layout.addWidget(self.attribution_label)
        layout.addWidget(info_card)

    def is_expanded(self) -> bool:
        """当前宝箱雷达分组是否已展开。"""
        return self.header.is_expanded()

    def set_expanded(self, expanded: bool) -> None:
        """展开或收起宝箱雷达分组内容。"""
        self.header.set_expanded(expanded)
        self.body.setVisible(expanded)

    def load_config(self, config: BagelConfig) -> None:
        """绑定指定账号和应用组的 ``BagelConfig`` 并同步全部控件与运行状态。"""
        self._config_loaded = False
        self.config = config
        for control, field in (
            (self.big_map_switch, 'radar_big_map_enabled'),
            (self.opacity_spin, 'radar_opacity'),
            (self.capture_switch, 'radar_hide_from_capture'),
            (self.footprint_switch, 'radar_footprint_enabled'),
            (self.footprint_radius_spin, 'radar_footprint_radius'),
            (self.footprint_opacity_spin, 'radar_footprint_opacity'),
        ):
            control.setEnabled(False)
            control.init_with_adapter(get_prop_adapter(config, field))

        self.kinds_subpage.set_selected_kinds(config.radar_show_kinds)
        self._sync_footprint_controls()
        self._sync_from_manager()
        self._refresh_summaries()
        if self.manager.is_running:
            self.set_expanded(True)
        self._config_loaded = True

    def disconnect_manager(self) -> None:
        """断开与 ``RadarManager`` 的全部信号连接，防止销毁或重载后残留回调。"""
        if not self._manager_connected:
            return
        self._manager_connected = False
        for signal, slot in (
            (self.manager.running_changed, self._on_running_changed),
            (self.manager.status_changed, self._on_status_changed),
            (self.manager.data_changed, self._on_data_changed),
            (self.manager.window_missing_warning, self._on_window_missing_warning),
        ):
            with suppress(RuntimeError, TypeError):
                signal.disconnect(slot)

    def closeEvent(self, event: QCloseEvent) -> None:
        """窗口关闭时主动断开管理器信号。"""
        self.disconnect_manager()
        super().closeEvent(event)

    def _connect_manager(self) -> None:
        """连接 ``RadarManager`` 状态、刷新与游戏窗口缺失告警信号。"""
        if self._manager_connected:
            return
        self._manager_connected = True
        self.manager.running_changed.connect(self._on_running_changed)
        self.manager.status_changed.connect(self._on_status_changed)
        self.manager.data_changed.connect(self._on_data_changed)
        self.manager.window_missing_warning.connect(self._on_window_missing_warning)

    def _sync_from_manager(self) -> None:
        """按当前 ``RadarManager`` 实际状态同步开关、顶部状态条与缓存概览。"""
        running = self.manager.is_running
        status = self.manager.status
        self._warning_active = running and _is_window_missing_status(status)
        if not self._warning_active:
            self._warning_message = ''
        display = (
            _compose_warning_status(self._warning_message, status)
            if self._warning_active and self._warning_message
            else status
        )
        self._sync_running_controls(running)
        self._set_status_display(
            display,
            'warn' if self._warning_active else ('ok' if running else 'idle'),
        )
        self.refresh_btn.setEnabled(not self.manager.is_refreshing)
        self.data_summary_label.setText(self.manager.data_summary())
        self._refresh_header()

    def _sync_running_controls(self, running: bool) -> None:
        """运行开关与预览开关跟随雷达实际运行状态。"""
        with QSignalBlocker(self.run_switch):
            self.run_switch.setChecked(running)
        if not running:
            with QSignalBlocker(self.preview_switch):
                self.preview_switch.setChecked(False)
        self.preview_switch.setEnabled(running)

    def _set_status_display(self, text: str, level: str) -> None:
        """更新顶部提醒/状态条的图标、背景高亮、配色与文案。"""
        icon, light, dark = _STATUS_COLORS[level]
        shown = _IDLE_REMINDER_TEXT if level == 'idle' and text == '雷达未启动' else text
        self.status_card.set_level(level)
        self.status_icon.setIcon(icon)
        self.status_label.setText(shown)
        self.status_label.setTextColor(light, dark)

    def _info_bar_parent(self) -> QWidget:
        """返回挂载 ``InfoBar`` 的宿主控件，兼容真实主窗口与离屏测试。"""
        if self._host_interface is not None:
            return self._host_interface
        top = self.window()
        return top if top is not None else self

    def _show_warning_bar(self, title: str, content: str) -> InfoBar:
        """弹出 Fluent 警告提示条。"""
        return InfoBar.warning(
            title=title,
            content=content,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            duration=5000,
            position=InfoBarPosition.TOP_RIGHT,
            parent=self._info_bar_parent(),
        )

    def _show_data_bar(self, title: str, content: str, *, is_warning: bool) -> InfoBar:
        """弹出数据刷新结果提示条。"""
        factory = InfoBar.warning if is_warning else InfoBar.success
        return factory(
            title=title,
            content=content,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            duration=3500,
            position=InfoBarPosition.TOP_RIGHT,
            parent=self._info_bar_parent(),
        )

    def _on_run_toggled(self, checked: bool) -> None:
        """用户切换宝箱雷达开关。"""
        if self.config is None:
            self._sync_running_controls(False)
            return
        if checked:
            self.manager.start(self.config.to_radar_settings())
        else:
            self.manager.stop()
        self._sync_running_controls(self.manager.is_running)
        self._refresh_header()

    def _on_preview_toggled(self, checked: bool) -> None:
        """切换小地图范围预览。"""
        self.manager.set_preview(checked)

    def _on_running_changed(self, running: bool) -> None:
        """响应雷达启停（含自动跑刀自动关闭雷达时的同步）。"""
        if not running:
            self._warning_active = False
            self._warning_message = ''
            self._set_status_display(self.manager.status, 'idle')
        self._sync_running_controls(running)
        self._refresh_header()

    def _on_status_changed(self, text: str) -> None:
        """响应定位线程状态变化；游戏窗口恢复后自动解除告警样式。"""
        if _is_window_missing_status(text):
            self._warning_active = True
            # 只要已记录详细窗口缺失提示，就不让后续短状态句冲掉完整说明，仅同步无缓存后缀。
            display = (
                _compose_warning_status(self._warning_message, text)
                if self._warning_message
                else text
            )
            self._set_status_display(display, 'warn')
        elif self.manager.is_running:
            self._warning_active = False
            self._warning_message = ''
            self._set_status_display(text, 'ok')
        else:
            self._warning_active = False
            self._warning_message = ''
            self._set_status_display(text, 'idle')
        self._refresh_header()

    def _on_window_missing_warning(self, message: str) -> None:
        """启动或运行中找不到游戏窗口时，同时弹出 ``InfoBar.warning`` 与顶部高亮警告。"""
        self._warning_active = True
        self._warning_message = message
        self._set_status_display(_compose_warning_status(message, self.manager.status), 'warn')
        self._refresh_header()
        self._show_warning_bar('宝箱雷达', message)

    def _on_setting_changed(self, *_args: object) -> None:
        """任意显示或足迹配置变化后，同步子项可用状态并推给运行中的雷达。"""
        self._sync_footprint_controls()
        self._refresh_summaries()
        if self._config_loaded and self.config is not None and self.manager.is_running:
            self.manager.update_settings(self.config.to_radar_settings())

    def _sync_footprint_controls(self) -> None:
        """足迹关闭时置灰判定距离、不透明度与清空按钮。"""
        enabled = self.config is not None and self.config.radar_footprint_enabled
        self.footprint_radius_spin.setEnabled(enabled)
        self.footprint_opacity_spin.setEnabled(enabled)
        self.footprint_clear_btn.setEnabled(enabled)
        self._refresh_summaries()

    def _on_kinds_changed(self, kinds: list[str]) -> None:
        """二级页中点位勾选、分组快捷按钮或全局预设变化后保存并推送给运行中的雷达。"""
        if not self._config_loaded or self.config is None:
            return
        self.config.radar_show_kinds = list(kinds)
        self._refresh_summaries()
        if self.manager.is_running:
            self.manager.update_settings(self.config.to_radar_settings())

    def _refresh_summaries(self) -> None:
        """刷新点位入口卡、足迹分组与折叠头的摘要文案。"""
        if self.config is None:
            self._refresh_header()
            return
        selected = set(self.config.radar_show_kinds)
        total = len(KIND_STYLES)
        if not selected:
            kinds_text = '未选择任何点位'
        elif selected == set(DEFAULT_SHOW_KINDS):
            kinds_text = f'已选 {len(selected)} / {total} 类（高价值默认开启）'
        elif len(selected) == total:
            kinds_text = f'已选 {total} / {total} 类（全部开启）'
        else:
            kinds_text = f'已选 {len(selected)} / {total} 类'
        self.kinds_entry_card.setContent(kinds_text)

        if self.config.radar_footprint_enabled:
            self.footprint_group.card.setContent(
                f'已开启 · 距离 {self.config.radar_footprint_radius} 像素 · '
                f'已走过不透明度 {self.config.radar_footprint_opacity}%'
            )
        else:
            self.footprint_group.card.setContent('已关闭')
        self._refresh_header()

    def _refresh_header(self) -> None:
        """刷新顶层折叠标题行的状态胶囊与单行摘要。"""
        running = self.manager.is_running
        if self._warning_active:
            self.header.pill.set_state('未检测到游戏', 'warn')
        elif running:
            self.header.pill.set_state('运行中', 'ok')
        else:
            self.header.pill.set_state('未启动', 'neutral')

        if running:
            self.header.summary.set_full_text(self.status_label.text() or self.manager.status)
        elif self.config is not None:
            big_map = '开' if self.config.radar_big_map_enabled else '关'
            footprint = '开' if self.config.radar_footprint_enabled else '关'
            self.header.summary.set_full_text(
                f'已选 {len(self.config.radar_show_kinds)} 类 · 大地图 {big_map} · 足迹 {footprint}'
            )
        else:
            self.header.summary.set_full_text('手动游玩小地图与大地图宝箱点位浮层')

    def _on_refresh_clicked(self) -> None:
        """触发后台拉取 DUKE 点位数据。"""
        if self.manager.is_refreshing:
            return
        self.refresh_btn.setEnabled(False)
        if not self.manager.is_running:
            self._set_status_display('正在从 DUKE 拉取点位数据…', 'idle')
        self.manager.refresh_data()

    def _on_data_changed(self, payload: dict[str, object]) -> None:
        """数据拉取结束后恢复按钮、更新缓存概览并弹出结果提示。"""
        self.refresh_btn.setEnabled(True)
        summary = str(payload.get('summary') or self.manager.data_summary())
        message = str(payload.get('message') or '点位数据已更新')
        ok = bool(payload.get('ok', True))
        self.data_summary_label.setText(summary)
        if not self.manager.is_running:
            self._set_status_display(message, 'ok' if ok else 'warn')
        self._refresh_header()
        self._show_data_bar('DUKE 点位数据', message, is_warning=not ok)
