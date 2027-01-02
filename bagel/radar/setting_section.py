"""宝箱雷达页签及页头快捷开关。"""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

from one_dragon_qt.utils.config_utils import get_prop_adapter
from one_dragon_qt.widgets.setting_card.setting_card_base import SettingCardBase
from PySide6.QtCore import QRectF, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QFont,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    FluentIcon,
    FluentStyleSheet,
    IconWidget,
    IndicatorPosition,
    InfoBar,
    InfoBarIcon,
    InfoBarPosition,
    PushButton,
    SimpleCardWidget,
    Slider,
    SwitchButton,
    isDarkTheme,
    setCustomStyleSheet,
    setFont,
)

from ..gui.setting_widgets import SettingSwitch
from .legend_panel import LegendPanel
from .radar_manager import RadarManager, get_radar_manager
from .settings import RADAR_OPACITY_MAX, RADAR_OPACITY_MIN

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext

    from ..config import BagelConfig

_STATUS_COLORS: dict[str, tuple[InfoBarIcon, str, str]] = {
    'idle': (InfoBarIcon.INFORMATION, '#5f6368', '#a8abb0'),
    'ok': (InfoBarIcon.SUCCESS, '#0f7b3f', '#8fd6a8'),
    'warn': (InfoBarIcon.WARNING, '#805000', '#e9c986'),
}
"""顶部状态/提醒条配色：图标与明暗主题文字色。"""

_BANNER_PALETTES: dict[str, tuple[tuple[str, str], tuple[str, str]]] = {
    'ok': (('#eaf7ef', '#8ccca0'), ('#1c3326', '#3b7352')),
    'warn': (('#fff8e6', '#e0b96b'), ('#3d3119', '#8a6d32')),
}
"""运行态与告警态顶部横幅背景与边框色（亮色、暗色）。"""

_QUICK_TOGGLE_STYLES: dict[str, tuple[tuple[str, str, str, str], tuple[str, str, str, str]]] = {
    'idle': (
        ('#3b434d', '#f3f5f8', '#c5ced9', '#e8edf3'),
        ('#d6dde8', '#2b313a', '#465161', '#343c48'),
    ),
    'ok': (
        ('#0f7b3f', '#dff6dd', '#8ccca0', '#ceefd0'),
        ('#8fd6a8', '#1e3829', '#3f7a58', '#264633'),
    ),
    'warn': (
        ('#795200', '#fff3d6', '#d8b366', '#fce8b8'),
        ('#ffda82', '#3d3119', '#8a6d32', '#4c3c1f'),
    ),
}
"""页头快捷开关三态配色（亮色、暗色）：文字、底色、边框、悬停底色。"""

_QUICK_TOGGLE_LABELS: dict[str, str] = {
    'idle': '○ 宝箱雷达 · 关闭',
    'ok': '● 宝箱雷达 · 运行中',
    'warn': '● 宝箱雷达 · 待机',
}
"""页头快捷开关三态文案。"""


class RadarQuickToggle(QPushButton):
    """页头动作区「宝箱雷达」一键快捷开关胶囊：适配明暗主题，实时映射关闭 / 运行中 / 待机三态。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._level: str = 'idle'
        self.setObjectName('radarQuickToggle')
        self.setCheckable(True)
        self.setFixedHeight(32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName('页头快捷开关-宝箱雷达')
        self.setToolTip('无需切换页签，一键开启或关闭宝箱雷达')
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        FluentStyleSheet.LABEL.apply(self)
        setFont(self, 12, QFont.Weight.DemiBold)
        self.set_radar_state('idle', False)

    @property
    def level(self) -> str:
        """当前视觉状态：``idle``、``ok`` 或 ``warn``。"""
        return self._level

    def set_radar_state(self, level: str, running: bool) -> None:
        """同步开关选中态、文案与明暗主题配色，不触发点击信号。"""
        self._level = level if level in _QUICK_TOGGLE_STYLES else 'idle'
        with QSignalBlocker(self):
            self.setChecked(running)
        self.setText(_QUICK_TOGGLE_LABELS[self._level])
        light, dark = _QUICK_TOGGLE_STYLES[self._level]
        setCustomStyleSheet(
            self,
            *(
                f'QPushButton#radarQuickToggle {{ color: {fg}; background-color: {bg}; '
                f'border: 1px solid {border}; border-radius: 16px; padding: 0px 12px; }}'
                f'QPushButton#radarQuickToggle:hover {{ background-color: {hover}; }}'
                for fg, bg, border, hover in (light, dark)
            ),
        )


class _StatusBannerCard(SimpleCardWidget):
    """雷达页顶部状态条：告警态绘制琥珀高亮底色与描边，纵向不拉伸。"""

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
        """运行态与告警态使用明暗自适应底色和边框，未启动沿用标准 Fluent 卡片样式。"""
        palette = _BANNER_PALETTES.get(self._level)
        if palette is None:
            super().paintEvent(event)
            return
        bg, border = palette[isDarkTheme()]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(QColor(bg))
        painter.setPen(QPen(QColor(border), 1.0))
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.drawRoundedRect(rect, 6, 6)


def _is_window_missing_status(text: str) -> bool:
    """判断状态文案是否表示游戏未启动或找不到游戏窗口。"""
    return '未检测到游戏窗口' in text or '等待游戏窗口' in text or '游戏窗口已关闭' in text


class RadarSettingSection(QWidget):
    """雷达的运行状态、常用控制和点位图例。"""

    radar_state_changed = Signal(str, bool)

    def __init__(
        self, ctx: ZContext, parent: QWidget | None = None, *,
        host_interface: QWidget | None = None, manager: RadarManager | None = None,
    ) -> None:
        super().__init__(parent)
        self._host_interface = host_interface
        self.manager = get_radar_manager(ctx) if manager is None else manager
        self.config: BagelConfig | None = None
        self._manager_connected = False
        self._opacity_save = QTimer(self)
        self._opacity_save.setSingleShot(True)
        self._opacity_save.setInterval(150)
        self._opacity_save.timeout.connect(self._save_opacity)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 12)
        layout.setSpacing(5)
        self.status_card = _StatusBannerCard(self)
        row = QHBoxLayout(self.status_card)
        row.setContentsMargins(16, 10, 16, 10)
        row.setSpacing(10)
        self.status_icon = IconWidget(InfoBarIcon.INFORMATION, self.status_card)
        self.status_icon.setFixedSize(16, 16)
        row.addWidget(self.status_icon)
        self.status_label = BodyLabel('', self.status_card)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Maximum)
        row.addWidget(self.status_label, 1)
        layout.addWidget(self.status_card)
        self._build_controls(layout)
        self.legend = LegendPanel(self)
        self.legend.kinds_changed.connect(self._on_kinds_changed)
        layout.addWidget(self.legend)
        layout.addStretch(1)
        self._sync_from_manager()

    def _build_controls(self, layout: QVBoxLayout) -> None:
        self.run_switch = SwitchButton(self, indicatorPos=IndicatorPosition.RIGHT)
        self.run_switch.setOnText('')
        self.run_switch.setOffText('')
        self.run_switch.setAccessibleName('启用宝箱雷达')
        self.run_switch.checkedChanged.connect(self.set_radar_running)
        self.big_map_switch = SettingSwitch('大地图叠加', self)
        self.footprint_switch = SettingSwitch('走过自动变淡', self)
        self.capture_switch = SettingSwitch('防截屏', self)
        for control in (self.big_map_switch, self.footprint_switch, self.capture_switch):
            control.state_changed.connect(self._on_setting_changed)

        self.footprint_clear_btn = PushButton('清空足迹', self)
        self.footprint_clear_btn.setFixedHeight(28)
        self.footprint_clear_btn.clicked.connect(self.manager.clear_footprints)
        self.opacity_slider = Slider(Qt.Orientation.Horizontal, self)
        self.opacity_slider.setRange(RADAR_OPACITY_MIN, RADAR_OPACITY_MAX)
        self.opacity_slider.setFixedWidth(184)
        self.opacity_slider.setAccessibleName('标注不透明度')
        self.opacity_label = BodyLabel('100%', self)
        self.opacity_label.setFixedWidth(46)
        self.opacity_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.opacity_slider.valueChanged.connect(self._on_opacity_changed)

        rows = (
            (FluentIcon.PLAY, '启用宝箱雷达', '手操时在游戏小地图上标注宝箱，自动搜刮开始时自动关闭',
             [self.run_switch]),
            (FluentIcon.GLOBE, '大地图叠加', '按 M 打开局内大地图时同步标注点位', [self.big_map_switch]),
            (FluentIcon.HISTORY, '走过自动变淡', '走近过的点位自动变淡，新开一局自动重置',
             [self.footprint_clear_btn, self.footprint_switch]),
            (FluentIcon.BRIGHTNESS, '标注不透明度', '调整小地图和大地图上的标记深浅',
             [self.opacity_slider, self.opacity_label]),
            (FluentIcon.CAMERA, '防截屏', '开启后在系统截屏与 OBS 显示器采集等整屏录屏中隐藏雷达浮层',
             [self.capture_switch]),
        )
        for icon, title, content, controls in rows:
            card = SettingCardBase(icon=icon, title=title, content=content, parent=self)
            card.setFixedHeight(60)
            for control in controls:
                card.hBoxLayout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
                card.hBoxLayout.addSpacing(10)
            card.hBoxLayout.addSpacing(6)
            layout.addWidget(card)

    def unbind_config(self) -> None:
        self.disconnect_manager()
        self.config = None
        for control in (self.big_map_switch, self.footprint_switch, self.capture_switch):
            control.init_with_adapter(None)

    def load_config(self, config: BagelConfig) -> None:
        """切换账号时先保存上一次拖动，再回填当前配置。"""
        self._flush_opacity()
        self.manager.bind(config.radar_owner)
        self.config = None
        self.opacity_slider.setValue(config.radar_opacity)
        self.opacity_label.setText(f'{config.radar_opacity}%')
        for control, field in (
            (self.big_map_switch, 'radar_big_map_enabled'),
            (self.capture_switch, 'radar_hide_from_capture'),
            (self.footprint_switch, 'radar_footprint_enabled'),
        ):
            control.setEnabled(False)
            control.init_with_adapter(get_prop_adapter(config, field))
        self.legend.set_selected_kinds(config.radar_show_kinds)
        self.config = config
        if self._host_interface is None or self._host_interface.isVisible():
            self.connect_manager()
        self._sync_from_manager()
        self._on_setting_changed()

    def disconnect_manager(self) -> None:
        self._flush_opacity()
        if not self._manager_connected:
            return
        self._manager_connected = False
        for signal, slot in (
            (self.manager.running_changed, self._sync_from_manager),
            (self.manager.status_changed, self._sync_from_manager),
            (self.manager.window_missing_warning, self._show_warning),
        ):
            with suppress(RuntimeError, TypeError):
                signal.disconnect(slot)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.disconnect_manager()
        super().closeEvent(event)

    def connect_manager(self) -> None:
        if self._manager_connected:
            return
        self._manager_connected = True
        self.manager.running_changed.connect(self._sync_from_manager)
        self.manager.status_changed.connect(self._sync_from_manager)
        self.manager.window_missing_warning.connect(self._show_warning)
        self._sync_from_manager()

    def radar_state(self) -> tuple[str, bool]:
        if not self.manager.is_running:
            return 'idle', False
        if _is_window_missing_status(self.manager.status):
            return 'warn', True
        return 'ok', True

    def _sync_from_manager(self) -> None:
        level, running = self.radar_state()
        with QSignalBlocker(self.run_switch):
            self.run_switch.setChecked(running)
        self._sync_clear_button()
        text = self.manager.status
        if level == 'warn':
            text = '等待游戏窗口，启动游戏后自动定位'
        elif text == '雷达未启动':
            text = '开启后手操生效，自动搜刮开始时自动关闭'
        icon, light, dark = _STATUS_COLORS[level]
        self.status_card.set_level(level)
        self.status_icon.setIcon(icon)
        self.status_label.setText(text)
        self.status_label.setTextColor(light, dark)
        self.radar_state_changed.emit(level, running)

    def set_radar_running(self, checked: bool) -> None:
        """页头和页内开关共用管理器的实际状态。"""
        if checked and self.config is not None:
            if not self.manager.start(self.config.to_radar_settings()):
                self._show_warning(self.manager.status)
        elif not checked:
            self.manager.stop()
        self._sync_from_manager()

    def _show_warning(self, message: str) -> None:
        InfoBar.warning(
            title='宝箱雷达', content=message, orient=Qt.Orientation.Horizontal,
            isClosable=True, duration=5000, position=InfoBarPosition.TOP_RIGHT,
            parent=self._host_interface or self.window(),
        )

    def _on_opacity_changed(self, value: int) -> None:
        self.opacity_label.setText(f'{value}%')
        if self.config is None:
            return
        # 每帧更新两张浮层，连续拖动只在停下时写一次配置文件。
        self.config.update('radar_opacity', value, save=False)
        self._opacity_save.start()
        self._on_setting_changed()

    def _save_opacity(self) -> None:
        if self.config is not None:
            self.config.save()

    def _flush_opacity(self) -> None:
        if self._opacity_save.isActive():
            self._opacity_save.stop()
            self._save_opacity()

    def _sync_clear_button(self) -> None:
        enabled = self.manager.is_running and self.config is not None and self.config.radar_footprint_enabled
        self.footprint_clear_btn.setEnabled(enabled)

    def _on_setting_changed(self) -> None:
        self._sync_clear_button()
        if self.config is not None and self.manager.is_running:
            self.manager.update_settings(self.config.to_radar_settings())

    def _on_kinds_changed(self, kinds: list[str]) -> None:
        if self.config is not None:
            self.config.radar_show_kinds = kinds
            self._on_setting_changed()
