"""宝箱雷达与贝果配置、自动任务及设置页的集成单元测试。

运行：`PYTHONPATH=<主仓>/src uv run pytest <本仓库>/tests/test_radar_integration.py`。
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from unittest.mock import Mock, call

import pytest
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.base.operation.operation_base import OperationResult
from PySide6.QtCore import QEvent, QObject, QRect, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QSizePolicy
from qfluentwidgets import InfoBar


@pytest.fixture(scope='module')
def qapp() -> QApplication:
    """离屏 Qt 应用，供图例、设置分组与管理器信号测试共用。"""
    app = QApplication.instance()
    if app is None:
        app = QApplication(['bagel-radar-test', '-platform', 'offscreen'])
    return app


def _make_stub_ctx(work_dir: Path, *, window_ready: bool = False) -> Mock:
    """构造最小 ZContext 替身：提供数据目录、小地图区域与可控游戏窗口就绪状态。"""
    ctx = Mock()
    ctx.get_plugin_data_dir.return_value = work_dir / 'plugin_data' / 'bagel'
    area = Mock()
    area.pc_rect = Rect(1533, 206, 1734, 407)
    ctx.screen_loader.get_area.return_value = area
    ctx.controller.is_game_window_ready = window_ready
    ctx.controller.game_win.refresh_win = Mock()
    return ctx


class _FakeOverlayWindow:
    """替代真实 Win32 透明浮层窗口，记录调用而不创建系统置顶窗。"""

    def __init__(self, ctx: object, settings: object, *_args: object) -> None:
        self.ctx = ctx
        self.settings = settings
        self.footprints = Mock()
        self.points: dict[str, object] = {}
        self.started: bool = False
        self.stopped: bool = False
        self.cleared_footprints: bool = False

    def set_points(self, points: dict[str, object]) -> None:
        self.points = dict(points)

    def apply_settings(self, settings: object) -> None:
        self.settings = settings

    def set_frame(self, _frame: object) -> None:
        pass

    def set_pose(self, _pose: object) -> None:
        self.pose = _pose

    def update(self) -> None:
        self.repaint_requested = True

    def set_big_map_open(self, _is_open: bool) -> None:
        pass

    def clear_footprints(self) -> None:
        self.cleared_footprints = True

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def deleteLater(self) -> None:
        pass


class _FakeTrackThread(QObject):
    """替代真实定位线程，避免在单测中启动后台截屏循环。"""

    session_reset = Signal()
    frame_ready = Signal(object)
    big_map_ready = Signal(object)
    big_map_open_changed = Signal(bool)
    status_changed = Signal(str)
    window_availability_changed = Signal(bool)
    finished = Signal()

    def __init__(
        self, ctx: object, big_map_enabled: bool, parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.big_map_enabled = big_map_enabled
        self.started: bool = False
        self.stopped: bool = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def wait(self, _ms: int = 0) -> bool:
        return True

    def isRunning(self) -> bool:
        return self.started and not self.stopped

    def set_big_map_enabled(self, enabled: bool) -> None:
        self.big_map_enabled = enabled


def _patch_manager_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    """把 ``RadarManager`` 内的窗口、定位线程与画面注入替身化。"""
    from bagel.radar import radar_manager

    monkeypatch.setattr(radar_manager, 'ensure_screens', lambda _loader: False)
    monkeypatch.setattr(radar_manager, 'RadarWindow', _FakeOverlayWindow)
    monkeypatch.setattr(radar_manager, 'BigMapWindow', _FakeOverlayWindow)
    monkeypatch.setattr(radar_manager, 'RadarTrackThread', _FakeTrackThread)


# ---------------------------------------------------------------------------
# 1. BagelConfig 雷达配置项测试
# ---------------------------------------------------------------------------


def test_bagel_config_radar_defaults_clamping_and_validation(empty_work_dir: Path) -> None:
    """校验雷达默认项（7 类高价值）、越界钳位、旧分类静默过滤、快照生成及不干扰 validate。"""
    from bagel.config import STRATEGY_DEFAULTS, BagelConfig
    from bagel.radar.marker_data import DEFAULT_SHOW_KINDS
    from bagel.radar.settings import (
        DEFAULT_BIG_MAP_ENABLED,
        DEFAULT_FOOTPRINT_ENABLED,
        DEFAULT_FOOTPRINT_OPACITY,
        DEFAULT_FOOTPRINT_RADIUS,
        DEFAULT_HIDE_FROM_CAPTURE,
        DEFAULT_RADAR_OPACITY,
        RADAR_OPACITY_MAX,
        RADAR_OPACITY_MIN,
        RadarSettings,
    )

    assert not any(key.startswith('radar_') for key in STRATEGY_DEFAULTS)

    config = BagelConfig(0, 'radar_cfg_test')
    assert len(DEFAULT_SHOW_KINDS) == 7
    assert config.radar_opacity == DEFAULT_RADAR_OPACITY
    assert config.radar_show_kinds == list(DEFAULT_SHOW_KINDS)
    assert config.radar_hide_from_capture is DEFAULT_HIDE_FROM_CAPTURE
    assert config.radar_footprint_enabled is DEFAULT_FOOTPRINT_ENABLED
    assert config.to_radar_settings().footprint_radius == DEFAULT_FOOTPRINT_RADIUS == 8
    assert config.to_radar_settings().footprint_opacity == DEFAULT_FOOTPRINT_OPACITY == 30
    assert config.radar_big_map_enabled is DEFAULT_BIG_MAP_ENABLED

    # 越界钳位
    config.radar_opacity = 5
    assert config.radar_opacity == RADAR_OPACITY_MIN
    config.radar_opacity = 999
    assert config.radar_opacity == RADAR_OPACITY_MAX

    # 点位类型去重、过滤未知项与已移除旧 key，并保留显式清空的空列表
    removed_legacy = [f'legacy_unknown_kind_{i}' for i in range(12)]
    config.update('radar_show_kinds', ['gear', *removed_legacy, 'electronic', 'gear', 'data_chassis'])
    config.validate()
    assert config.radar_show_kinds == ['gear', 'electronic', 'data_chassis']

    config.radar_show_kinds = ['gear', 'unknown_kind', 'electronic', 'gear', 'data_chassis']
    assert config.radar_show_kinds == ['gear', 'electronic', 'data_chassis']
    config.radar_show_kinds = []
    assert config.radar_show_kinds == []

    # 手改写入非法 YAML 值时：雷达属性安全回退，且绝不阻断自动跑刀的 validate()
    config.update('radar_opacity', True)
    config.update('radar_footprint_radius', 'bad')
    config.update('radar_footprint_opacity', None)
    config.update('radar_hide_from_capture', 'yes')
    config.update('radar_footprint_enabled', 123)
    config.update('radar_big_map_enabled', [])
    config.update('radar_show_kinds', 'not-a-list')

    config.validate()
    assert config.radar_opacity == DEFAULT_RADAR_OPACITY
    assert config.to_radar_settings().footprint_radius == DEFAULT_FOOTPRINT_RADIUS == 8
    assert config.to_radar_settings().footprint_opacity == DEFAULT_FOOTPRINT_OPACITY == 30
    assert config.radar_hide_from_capture is DEFAULT_HIDE_FROM_CAPTURE
    assert config.radar_footprint_enabled is DEFAULT_FOOTPRINT_ENABLED
    assert config.radar_big_map_enabled is DEFAULT_BIG_MAP_ENABLED
    assert config.radar_show_kinds == list(DEFAULT_SHOW_KINDS)

    # to_radar_settings() 快照一致性
    config.radar_opacity = 75
    config.radar_show_kinds = ['electronic', 'cabinet']
    config.radar_hide_from_capture = True
    config.radar_footprint_enabled = False
    # 旧配置中的合法自定义值也不改变固定参数。
    config.update('radar_footprint_radius', 12)
    config.update('radar_footprint_opacity', 50)
    config = BagelConfig(0, 'radar_cfg_test')
    assert config.to_radar_settings().footprint_radius == 8
    assert config.to_radar_settings().footprint_opacity == 30
    config.radar_big_map_enabled = False
    assert config.to_radar_settings() == RadarSettings(
        opacity=75,
        kinds=frozenset({'electronic', 'crates'}),
        hide_from_capture=True,
        footprint_enabled=False,
        big_map_enabled=False,
    )


# ---------------------------------------------------------------------------
# 2. BagelApp 自动关闭雷达（活跃时彻底停止；未启动时零副作用）
# ---------------------------------------------------------------------------


def test_bagel_app_stops_active_radar_on_execute(
    empty_work_dir: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """运行 ``BagelApp.execute()`` 时彻底关闭正在运行的宝箱雷达，且支持跨线程安全停止。"""
    from bagel import app as bagel_app_module
    from bagel.app import BagelApp
    from bagel.config import BagelConfig
    from bagel.radar.radar_manager import get_radar_manager
    from bagel.radar.settings import RadarSettings

    _patch_manager_runtime(monkeypatch)
    ctx = _make_stub_ctx(empty_work_dir, window_ready=True)
    ctx.run_context.event_bus = Mock()
    config = BagelConfig(0, 'app_stop_test')

    manager = get_radar_manager(ctx)
    manager.start(RadarSettings.default())
    assert manager.is_running is True

    fake_result = OperationResult(success=True, status='测试完成')
    monkeypatch.setattr(bagel_app_module.ZApplication, 'execute', lambda self: fake_result)
    monkeypatch.setattr(bagel_app_module, 'release_flow_inputs', lambda _ctx: None)

    running_states: list[bool] = []
    manager.running_changed.connect(running_states.append)

    app_op = BagelApp(ctx, config, None)
    result = app_op.execute()
    qapp.processEvents()

    assert result.success is True
    assert manager.is_running is False
    assert manager._thread is None
    assert manager._window is None
    assert manager._big_map_window is None
    assert running_states == [False]

    # 恢复阶段同样关闭重新打开的雷达
    manager.start(RadarSettings.default())
    assert manager.is_running is True
    monkeypatch.setattr(bagel_app_module.ZApplication, 'handle_resume', lambda self: None)
    app_op.handle_resume()
    assert manager.is_running is False


def test_bagel_app_zero_side_effects_when_radar_never_started(
    empty_work_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """雷达从未启动时执行 ``BagelApp`` 不应创建 ``RadarManager`` 或任何 Qt 窗口。"""
    from bagel import app as bagel_app_module
    from bagel.app import BagelApp
    from bagel.config import BagelConfig
    from bagel.radar import radar_manager

    assert radar_manager._manager is None

    ctx = _make_stub_ctx(empty_work_dir, window_ready=False)
    ctx.run_context.event_bus = Mock()
    config = BagelConfig(0, 'app_idle_test')

    fake_result = OperationResult(success=True, status='测试完成')
    monkeypatch.setattr(bagel_app_module.ZApplication, 'execute', lambda self: fake_result)
    monkeypatch.setattr(bagel_app_module, 'release_flow_inputs', lambda _ctx: None)
    monkeypatch.setattr(
        radar_manager,
        'RadarManager',
        Mock(side_effect=AssertionError('未启动雷达时不应构造 RadarManager')),
    )

    app_op = BagelApp(ctx, config, None)
    assert app_op.execute().success is True
    assert radar_manager._manager is None


def test_stop_radar_if_running_from_worker_thread(
    empty_work_dir: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """工作线程调用 ``stop_radar_if_running`` 时通过主线程队列信号安全停止雷达。"""
    from bagel.radar.radar_manager import get_radar_manager, stop_radar_if_running
    from bagel.radar.settings import RadarSettings

    _patch_manager_runtime(monkeypatch)
    ctx = _make_stub_ctx(empty_work_dir, window_ready=True)
    manager = get_radar_manager(ctx)
    manager.start(RadarSettings.default())
    assert manager.is_running is True

    stopped_flag: list[bool] = []
    worker = threading.Thread(
        target=lambda: stopped_flag.append(stop_radar_if_running(ctx)),
        daemon=True,
    )
    worker.start()
    deadline = time.monotonic() + 5
    while worker.is_alive() and time.monotonic() < deadline:
        qapp.processEvents()
        worker.join(timeout=0.02)

    assert not worker.is_alive()
    assert stopped_flag == [True]
    assert manager.is_running is False


# ---------------------------------------------------------------------------
# 3. RadarManager 游戏窗口缺失提示与重置测试
# ---------------------------------------------------------------------------


def test_radar_manager_window_missing_warnings_and_reset(
    empty_work_dir: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """启动时找不到窗口、运行期窗口丢失去重/恢复再报，以及 ``stop()`` 干净复位。"""
    from bagel.radar.radar_manager import (
        WINDOW_MISSING_RUNTIME_WARNING,
        WINDOW_MISSING_START_WARNING,
        RadarManager,
    )
    from bagel.radar.settings import RadarSettings

    _patch_manager_runtime(monkeypatch)

    # 场景 A：启动时游戏未运行 -> 立即发出启动期警告
    ctx_missing = _make_stub_ctx(empty_work_dir, window_ready=False)
    manager = RadarManager(ctx_missing)
    warnings: list[str] = []
    statuses: list[str] = []
    manager.window_missing_warning.connect(warnings.append)
    manager.status_changed.connect(statuses.append)

    manager.start(RadarSettings.default())
    assert manager.is_running is True
    assert warnings == [WINDOW_MISSING_START_WARNING]
    assert any('未检测到游戏窗口' in s for s in statuses)

    # 已告警期间再收到不可用信号不重复弹窗
    assert manager._thread is not None
    manager._thread.window_availability_changed.emit(False)
    qapp.processEvents()
    assert len(warnings) == 1

    # 窗口恢复后再丢失 -> 发出运行期警告
    manager._thread.window_availability_changed.emit(True)
    manager._thread.window_availability_changed.emit(False)
    qapp.processEvents()
    assert warnings == [WINDOW_MISSING_START_WARNING, WINDOW_MISSING_RUNTIME_WARNING]

    # stop() 彻底复位告警状态和状态文案
    manager.stop()
    assert manager.is_running is False
    assert manager._warned_missing_window is False
    assert manager.status == '雷达未启动'

    # 场景 B：启动时窗口正常 -> 不发警告，直到运行期丢失才发运行期警告
    ctx_ok = _make_stub_ctx(empty_work_dir, window_ready=True)
    manager2 = RadarManager(ctx_ok)
    warnings2: list[str] = []
    manager2.window_missing_warning.connect(warnings2.append)
    manager2.start(RadarSettings.default())
    assert warnings2 == []
    assert manager2._thread is not None
    manager2._thread.window_availability_changed.emit(False)
    qapp.processEvents()
    assert warnings2 == [WINDOW_MISSING_RUNTIME_WARNING]
    manager2.stop()


# ---------------------------------------------------------------------------
# 4. LegendPanel、RadarSettingSection 与 BagelSettingInterface 离屏 UI 测试
# ---------------------------------------------------------------------------


def test_legend_panel_renders_all_kinds_and_blackwater_badges(qapp: QApplication) -> None:
    """图例覆盖全部 10 类点位、2 个分组，3 个仅黑水点位均有无方括号的「黑水」标签与提示。"""
    from bagel.radar.legend_panel import (
        BLACKWATER_BADGE_TEXT,
        BLACKWATER_TOOLTIP,
        LegendPanel,
        render_icon,
    )
    from bagel.radar.marker_data import KIND_GROUPS, KIND_STYLES

    assert BLACKWATER_BADGE_TEXT == '黑水'
    panel = LegendPanel()
    texts = {label.text() for label in panel.findChildren(QLabel)}
    assert {'无外环：固定点位', '金色虚线环：条件点位（本局可能不出现）'} <= texts
    assert len(KIND_STYLES) == 10
    assert set(panel.kind_checkboxes.keys()) == set(KIND_STYLES.keys())
    panel.apply_preset(['cabinet', 'luggage', 'crates'])
    assert panel.selected_kinds() == ['crates']
    assert panel.kinds_count_label.text() == '已选 1 / 10 类'
    assert set(panel.section_count_labels.keys()) == {section_key for section_key, _ in KIND_GROUPS}
    assert 'facility' not in panel.section_count_labels

    expected_bw = {key for key, style in KIND_STYLES.items() if style.blackwater_only}
    assert expected_bw == {'data_chassis', 'server_rack', 'workstation'}
    assert set(panel.kind_blackwater_badges.keys()) == expected_bw
    for key in expected_bw:
        badge = panel.kind_blackwater_badges[key]
        assert badge.text() == '黑水'
        assert '[' not in badge.text() and ']' not in badge.text()
        assert badge.height() == 20
        assert BLACKWATER_TOOLTIP in badge.toolTip()
        assert BLACKWATER_TOOLTIP in panel.kind_checkboxes[key].toolTip()

    for style in KIND_STYLES.values():
        solid = render_icon(style, 1.0, dashed=False)
        dashed = render_icon(style, 2.0, dashed=True)
        assert not solid.isNull() and not dashed.isNull()
    panel.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_radar_setting_section_ui_presets_warnings_and_interface_mount(
    empty_work_dir: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验平铺图例、分组预设、足迹、透明度、页头快捷开关和窗口告警。"""
    from bagel.config import BagelConfig
    from bagel.gui.setting_interface import BagelSettingInterface
    from bagel.radar.legend_panel import BLACKWATER_BADGE_TEXT, BLACKWATER_TOOLTIP
    from bagel.radar.marker_data import DEFAULT_SHOW_KINDS, KIND_GROUPS, KIND_STYLES
    from bagel.radar.radar_manager import (
        WINDOW_MISSING_RUNTIME_WARNING,
        WINDOW_MISSING_START_WARNING,
        get_radar_manager,
    )

    _patch_manager_runtime(monkeypatch)
    warning_calls: list[tuple[str, str]] = []

    def _fake_info_warning(*, title: str, content: str, **_kwargs: object) -> Mock:
        warning_calls.append((title, content))
        return Mock()

    monkeypatch.setattr(InfoBar, 'warning', staticmethod(_fake_info_warning))

    config = BagelConfig(0, 'ui_radar_test')
    ctx = _make_stub_ctx(empty_work_dir, window_ready=False)
    ctx.run_context.get_config.return_value = config

    page = BagelSettingInterface(ctx)
    page.on_interface_shown()
    page.resize(1040, 440)
    page.show()
    qapp.processEvents()
    qapp.processEvents()

    section = page.radar_section
    legend = section.legend
    # 原主线页头全部核心按钮与元素完整保留且可用
    assert page.help_button.text() == '使用说明' and page.help_button.isEnabled()
    assert page.feedback_button.text() == '反馈与建议' and page.feedback_button.isEnabled()
    assert page.editor_button.text() == '打开路线编辑器' and page.editor_button.isEnabled()
    assert page.header_reset_button.text() == '全部恢复默认'
    assert '默认设置' in page.page_pill.text()
    assert page.header_radar_toggle.isEnabled()
    assert not page.header_radar_toggle.isChecked()
    assert page.header_radar_toggle.level == 'idle'
    assert '关闭' in page.header_radar_toggle.text()

    # 页头下方一级双页签默认选中「自动搜刮」，不把雷达混入自动搜刮「恢复默认」
    assert page.current_top_tab() == 'auto'
    assert page._tab_stack.currentWidget() is page._tab_panes['auto']
    assert '自动搜刮' in page.top_tabs.items['auto'].text()
    assert page.top_tabs.items['radar'].text() == '宝箱雷达'
    assert not any(
        any(key.startswith('radar_') for key in keys)
        for _btn, keys in page._reset_buttons
    )

    # 切入「自动搜刮」的「高级设置」二级页后返回，精确回到「自动搜刮」页签
    page.advanced_entry.clicked.emit()
    qapp.processEvents()
    assert page.is_advanced_page()
    page.advanced_back_button.click()
    qapp.processEvents()
    assert not page.is_advanced_page()
    assert page.current_top_tab() == 'auto'
    assert page._tab_stack.currentWidget() is page._tab_panes['auto']

    # 1 次点击切换至「宝箱雷达」顶层一级页签：内容无外层折叠直接平铺展开
    page.top_tabs.setCurrentItem('radar')
    qapp.processEvents()
    assert page.current_top_tab() == 'radar'
    assert page._tab_stack.currentWidget() is page._tab_panes['radar']
    from one_dragon_qt.widgets.setting_card.setting_card_base import SettingCardBase

    from bagel.gui.setting_widgets import StatePill

    assert page._page_stack.count() == 2
    assert page._page_stack.currentWidget() is page.main_page
    assert section.layout().itemAt(0).widget() is section.status_card
    assert section.status_card.sizePolicy().verticalPolicy() == QSizePolicy.Policy.Maximum
    assert section.status_card.level == 'idle'
    assert not section.status_label.wordWrap()
    assert not section.status_card.findChildren(StatePill)
    cards = [section.layout().itemAt(i).widget() for i in range(1, 6)]
    assert all(isinstance(card, SettingCardBase) for card in cards)
    assert [card.titleLabel.text() for card in cards] == [
        '启用宝箱雷达', '大地图叠加', '走过自动变淡', '标注不透明度', '防截屏',
    ]
    assert 'OBS 显示器采集' in cards[4].contentLabel.text()
    assert section.footprint_switch.parent() is section.footprint_clear_btn.parent() is cards[2]
    assert section.layout().itemAt(6).widget() is legend
    assert page.radar_scroll.verticalScrollBar().maximum() > 0
    assert legend.isVisible() and section.isAncestorOf(legend)
    assert section.big_map_switch.isChecked() and section.footprint_switch.isChecked()
    assert not section.capture_switch.isChecked()
    assert (section.opacity_slider.minimum(), section.opacity_slider.maximum()) == (20, 100)
    assert section.opacity_label.text() == '100%'

    # 10 类点位勾选框与 3 个无方括号「黑水」标签及说明
    assert BLACKWATER_BADGE_TEXT == '黑水'
    assert len(legend.kind_checkboxes) == 10
    assert legend.kind_checkboxes['crates'].text() == '普通箱柜'
    assert set(legend.kind_checkboxes.keys()) == set(KIND_STYLES.keys())
    expected_bw = {key for key, style in KIND_STYLES.items() if style.blackwater_only}
    assert expected_bw == {'data_chassis', 'server_rack', 'workstation'}
    assert set(legend.kind_blackwater_badges.keys()) == expected_bw
    for key in expected_bw:
        badge = legend.kind_blackwater_badges[key]
        assert badge.text() == '黑水'
        assert '[' not in badge.text() and ']' not in badge.text()
        assert badge.height() == 20
        assert BLACKWATER_TOOLTIP in badge.toolTip()
        assert BLACKWATER_TOOLTIP in legend.kind_checkboxes[key].toolTip()
    assert '仅黑水基地出现' in {label.text() for label in legend.findChildren(QLabel)}

    # 默认只勾选 7 类高价值点位
    checked = [k for k, cb in legend.kind_checkboxes.items() if cb.isChecked()]
    assert checked == list(DEFAULT_SHOW_KINDS)
    assert '7 / 10' in legend.kinds_count_label.text()

    for saved in (['cabinet'], ['luggage'], ['crates'], ['crates', 'cabinet', 'luggage'], []):
        config.update('radar_show_kinds', saved)
        section.load_config(config)
        assert legend.selected_kinds() == (['crates'] if saved else [])
        assert config.get('radar_show_kinds') == saved

    # 加载含已移除 12 类旧 key 的配置时静默过滤且不回显到 UI
    config.update(
        'radar_show_kinds',
        ['electronic', *(f'legacy_unknown_kind_{i}' for i in range(12))],
    )
    section.load_config(config)
    qapp.processEvents()
    assert [k for k, cb in legend.kind_checkboxes.items() if cb.isChecked()] == ['electronic']
    assert '1 / 10' in legend.kinds_count_label.text()
    legend.preset_default_btn.click()
    assert config.radar_show_kinds == list(DEFAULT_SHOW_KINDS)

    # 全部 2 个分组均具备独立一键全选/清空按钮，且互不干扰其他分组
    section_keys = [section_key for section_key, _ in KIND_GROUPS]
    assert section_keys == ['chest', 'container']
    assert set(legend.section_select_all_buttons.keys()) == set(section_keys)
    assert set(legend.section_clear_buttons.keys()) == set(section_keys)

    legend.preset_clear_btn.click()
    assert config.radar_show_kinds == []
    assert all(not cb.isChecked() for cb in legend.kind_checkboxes.values())

    for section_key in section_keys:
        expected_section_keys = [
            key for key, style in KIND_STYLES.items() if style.group == section_key
        ]
        legend.section_select_all_buttons[section_key].click()
        assert set(config.radar_show_kinds) == set(expected_section_keys)
        assert legend.section_count_labels[section_key].text() == (
            f'{len(expected_section_keys)} / {len(expected_section_keys)}'
        )
        legend.section_clear_buttons[section_key].click()
        assert config.radar_show_kinds == []
        assert legend.section_count_labels[section_key].text() == f'0 / {len(expected_section_keys)}'

    # 验证单组清空不影响另一组已选点位
    chest_keys = [key for key, style in KIND_STYLES.items() if style.group == 'chest']
    container_keys = [key for key, style in KIND_STYLES.items() if style.group == 'container']
    legend.section_select_all_buttons['chest'].click()
    legend.section_select_all_buttons['container'].click()
    assert set(config.radar_show_kinds) == set(chest_keys) | set(container_keys)
    legend.section_clear_buttons['chest'].click()
    assert config.radar_show_kinds == container_keys

    # 全局快捷预设：清空 / 全选 / 默认高价值，同步更新总计数
    legend.preset_clear_btn.click()
    assert config.radar_show_kinds == []
    assert legend.kinds_count_label.text() == '已选 0 / 10 类'

    legend.preset_all_btn.click()
    assert len(config.radar_show_kinds) == len(KIND_STYLES)
    assert all(cb.isChecked() for cb in legend.kind_checkboxes.values())
    assert '10 / 10' in legend.kinds_count_label.text()

    legend.preset_default_btn.click()
    assert config.radar_show_kinds == list(DEFAULT_SHOW_KINDS)
    assert '7 / 10' in legend.kinds_count_label.text()

    # 修改雷达参数与点位勾选绝不污染自动搜刮的「默认设置 / 全部恢复默认」与 validate()
    section.opacity_slider.setValue(75)
    qapp.processEvents()
    assert config.radar_opacity == 75
    assert '默认设置' in page.page_pill.text()
    assert page.header_reset_button.isHidden()
    config.validate()

    # 关闭足迹时子控件置灰，即使经历多轮适配器事件也不被重新启用
    section.footprint_switch.setChecked(False)
    qapp.processEvents()
    qapp.processEvents()
    assert config.radar_footprint_enabled is False
    assert not section.footprint_clear_btn.isEnabled()

    # 在自动搜刮页签使用页头快捷开关，回到雷达页检查联动。
    page.set_top_tab('auto')
    page.header_radar_toggle.click()
    qapp.processEvents()
    manager = get_radar_manager(ctx)
    assert manager.is_running is True
    assert section.run_switch.isChecked()
    assert page.header_radar_toggle.isChecked()
    assert page.header_radar_toggle.level == 'warn'
    assert '待机' in page.header_radar_toggle.text()
    assert page.top_tabs.items['radar'].text() == '宝箱雷达'
    assert sum(map(len, manager._window.points.values())) == 728
    assert manager._window.points == manager._big_map_window.points
    assert warning_calls == [('宝箱雷达', WINDOW_MISSING_START_WARNING)]
    assert section.status_card.level == 'warn'
    assert section.status_label.text() == '等待游戏窗口，启动游戏后自动定位'
    assert '默认设置' in page.page_pill.text()

    page.set_top_tab('radar')
    section.footprint_switch.setChecked(True)
    assert section.footprint_clear_btn.isEnabled()
    section.footprint_clear_btn.click()
    assert manager._window.cleared_footprints and manager._big_map_window.repaint_requested
    legend.kind_checkboxes['trash'].click()
    section.opacity_slider.setValue(20)
    assert section.opacity_label.text() == '20%'
    for overlay in (manager._window, manager._big_map_window):
        assert overlay.settings.opacity == 20 and 'trash' in overlay.settings.kinds
    section.capture_switch.setChecked(True)
    section.big_map_switch.setChecked(False)
    assert manager._window.settings.hide_from_capture and not manager._thread.big_map_enabled
    assert '默认设置' in page.page_pill.text() and page.header_reset_button.isHidden()
    assert page._page_stack.currentWidget() is page.main_page
    page.hide()
    manager.window_missing_warning.emit('隐藏页告警')
    assert len(warning_calls) == 1
    page.show()
    qapp.processEvents()
    assert section.run_switch.isChecked() and page.header_radar_toggle.isChecked()
    assert BagelConfig(0, 'ui_radar_test').radar_opacity == 20
    assert '金色虚线环：条件点位（本局可能不出现）' in {label.text() for label in legend.findChildren(QLabel)}

    # 定位线程真实上报「未检测到游戏窗口，请先启动绝区零」不冲掉顶部待机提醒
    assert manager._thread is not None
    manager._thread.status_changed.emit('未检测到游戏窗口，请先启动绝区零')
    qapp.processEvents()
    assert section.status_card.level == 'warn'
    assert section.status_label.text() == '等待游戏窗口，启动游戏后自动定位'
    assert page.header_radar_toggle.level == 'warn'

    # 游戏窗口出现后三处同步切回运行中并清空窗口缺失告警
    manager._thread.window_availability_changed.emit(True)
    manager._thread.status_changed.emit('已定位：黑水基地')
    qapp.processEvents()
    assert section.status_card.level == 'ok'
    assert '已定位：黑水基地' in section.status_label.text()
    assert page.header_radar_toggle.level == 'ok'
    assert '运行中' in page.header_radar_toggle.text()
    assert page.top_tabs.items['radar'].text() == '宝箱雷达'

    # 运行期间游戏窗口消失 -> 弹运行期告警；横幅只显示精简提示
    manager._thread.window_availability_changed.emit(False)
    manager._thread.status_changed.emit('未检测到游戏窗口，请先启动绝区零')
    qapp.processEvents()
    assert warning_calls == [
        ('宝箱雷达', WINDOW_MISSING_START_WARNING),
        ('宝箱雷达', WINDOW_MISSING_RUNTIME_WARNING),
    ]
    assert section.status_card.level == 'warn'
    assert section.status_label.text() == '等待游戏窗口，启动游戏后自动定位'
    assert page.header_radar_toggle.level == 'warn'
    assert page.top_tabs.items['radar'].text() == '宝箱雷达'

    # 重入设置页不重复连接信号、不重复弹窗，且继续显示待机提醒
    page.on_interface_shown()
    qapp.processEvents()
    qapp.processEvents()
    assert page._page_stack.currentWidget() is page.main_page
    assert len(warning_calls) == 2
    assert section.status_card.level == 'warn'
    assert section.status_label.text() == '等待游戏窗口，启动游戏后自动定位'

    # 窗口再次恢复到非贝果界面 -> 告警正常解除
    manager._thread.window_availability_changed.emit(True)
    manager._thread.status_changed.emit('等待进入贝果地图')
    qapp.processEvents()
    assert section.status_card.level == 'ok'
    assert '等待进入贝果地图' in section.status_label.text()
    assert WINDOW_MISSING_RUNTIME_WARNING not in section.status_label.text()
    assert page.header_radar_toggle.level == 'ok'

    # 雷达页签内主开关关闭 -> 页头快捷开关同步关闭，页签标题固定
    section.run_switch.setChecked(False)
    qapp.processEvents()
    assert manager.is_running is False
    assert not page.header_radar_toggle.isChecked()
    assert page.header_radar_toggle.level == 'idle'
    assert page.top_tabs.items['radar'].text() == '宝箱雷达'

    # 再由页头快捷开关重新启动，随后由 BagelApp 自动关停 -> 三处状态同步复位
    page.header_radar_toggle.click()
    qapp.processEvents()
    assert manager.is_running is True
    assert section.run_switch.isChecked()

    from bagel import app as bagel_app_module
    from bagel.app import BagelApp

    ctx.run_context.event_bus = Mock()
    monkeypatch.setattr(
        bagel_app_module.ZApplication,
        'execute',
        lambda self: OperationResult(success=True, status='测试完成'),
    )
    monkeypatch.setattr(bagel_app_module, 'release_flow_inputs', lambda _ctx: None)
    assert BagelApp(ctx, config, None).execute().success is True
    qapp.processEvents()
    assert not manager.is_running
    assert not section.run_switch.isChecked()
    assert not section.footprint_clear_btn.isEnabled()
    assert not page.header_radar_toggle.isChecked()
    assert page.header_radar_toggle.level == 'idle'
    assert '关闭' in page.header_radar_toggle.text()
    assert page.top_tabs.items['radar'].text() == '宝箱雷达'
    assert section.status_card.level == 'idle'

    # 断开管理器后不再响应旧信号
    section.disconnect_manager()
    prev_warnings = len(warning_calls)
    manager.window_missing_warning.emit('断开后不应触发')
    qapp.processEvents()
    assert len(warning_calls) == prev_warnings

    page.close()
    page.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _pump_until(app, predicate, seconds=3):
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(5)
    assert predicate()


@pytest.fixture
def threaded_radar(qapp, empty_work_dir, monkeypatch):
    """保留真实线程和 Qt 队列，用事件控制截图完成时刻。"""
    from bagel.radar import radar_manager, radar_thread

    _patch_manager_runtime(monkeypatch)
    monkeypatch.setattr(radar_manager, 'RadarTrackThread', radar_thread.RadarTrackThread)
    monkeypatch.setattr(radar_thread, 'load_map_locators', lambda: [])
    monkeypatch.setattr(radar_thread, 'MultiMapLocator', Mock())
    monkeypatch.setattr(radar_manager, 'THREAD_STOP_WAIT_MS', 100)
    ctx = _make_stub_ctx(empty_work_dir, window_ready=True)
    ctx.controller.game_win.get_hwnd.return_value = 10
    entered = threading.Event()
    release = threading.Event()

    def slow_capture():
        entered.set()
        release.wait(5)
        return None

    ctx.controller.get_screenshot.side_effect = slow_capture
    manager = radar_manager.get_radar_manager(ctx)
    try:
        yield manager, ctx, entered, release
    finally:
        release.set()
        manager.shutdown()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_old_qthread_events_after_restart(threaded_radar, qapp, monkeypatch):
    from bagel.radar import radar_thread
    from bagel.radar.settings import RadarSettings

    manager, _, entered, _ = threaded_radar
    original = radar_thread.RadarTrackThread._track

    def finish_early(thread):
        thread.status_changed.emit('过期状态')
        thread.window_availability_changed.emit(False)

    monkeypatch.setattr(radar_thread.RadarTrackThread, '_track', finish_early)
    warnings = []
    manager.window_missing_warning.connect(warnings.append)
    assert manager.start(RadarSettings.default())
    old = manager._thread
    assert old.wait(2000)
    assert manager.stop()
    monkeypatch.setattr(radar_thread.RadarTrackThread, '_track', original)
    assert manager.start(RadarSettings.default()) and entered.wait(2)
    thread, window, status = manager._thread, manager._window, manager.status
    qapp.sendPostedEvents(manager, QEvent.Type.MetaCall)
    assert manager.is_running and manager._thread is thread and thread.isRunning()
    assert manager._window is window and manager.status == status and not warnings


def test_slow_capture_blocks_restart_and_inputs(threaded_radar, monkeypatch):
    from bagel import app as app_module
    from bagel.config import BagelConfig
    from bagel.radar.radar_manager import RadarState
    from bagel.radar.settings import RadarSettings

    manager, ctx, entered, release = threaded_radar
    assert manager.start(RadarSettings.default()) and entered.wait(2)
    first = manager._thread
    execute = Mock()
    monkeypatch.setattr(app_module.ZApplication, 'execute', execute)
    result = app_module.BagelApp(ctx, BagelConfig(0, 'slow'), None).execute()
    assert not result.success and '超时' in result.status
    execute.assert_not_called()
    assert manager.state is RadarState.STOPPING and manager._window.stopped
    assert not manager.start(RadarSettings.default()) and manager._thread is first
    release.set()
    manager.shutdown()
    assert manager.state is RadarState.STOPPED and not first.isRunning()


def test_blocked_main_loop_and_shared_stop(threaded_radar, qapp, monkeypatch):
    from bagel.radar import radar_manager
    from bagel.radar.settings import RadarSettings

    manager, ctx, entered, release = threaded_radar
    assert manager.start(RadarSettings.default()) and entered.wait(2)
    results = []

    def request():
        try:
            results.append(radar_manager.stop_radar_if_running(ctx))
        except radar_manager.RadarStopError as exc:
            results.append(str(exc))

    worker = threading.Thread(target=request)
    worker.start()
    worker.join(2)
    assert not worker.is_alive() and '超时' in results.pop()
    assert manager.is_running
    monkeypatch.setattr(radar_manager, 'THREAD_STOP_WAIT_MS', 2000)
    requests = [threading.Thread(target=request) for _ in range(2)]
    for worker in requests:
        worker.start()
    _pump_until(qapp, lambda: manager._window.stopped)
    release.set()
    _pump_until(qapp, lambda: len(results) == 2)
    for worker in requests:
        worker.join(1)
        assert not worker.is_alive()
    assert results == [True, True] and not manager.is_running


def test_exclusive_session_and_owner_switch(empty_work_dir, qapp, monkeypatch):
    from bagel.radar.radar_manager import automatic_session, get_radar_manager
    from bagel.radar.settings import RadarSettings

    _patch_manager_runtime(monkeypatch)
    ctx = _make_stub_ctx(empty_work_dir, window_ready=True)
    manager = get_radar_manager(ctx)
    settings = RadarSettings.default()
    manager.bind((0, 'a'))
    with automatic_session():
        assert not manager.start(settings)
        assert '自动任务' in manager.status
    ctx.run_context.is_context_stop = False
    assert not manager.start(settings)
    ctx.run_context.is_context_stop = True
    assert manager.start(settings)
    manager.clear_footprints()
    assert manager._big_map_window.repaint_requested
    manager.bind((0, 'a'))
    assert manager.is_running
    manager.bind((0, 'b'))
    assert not manager.is_running
    assert manager.start(settings)
    manager.bind((1, 'b'))
    assert not manager.is_running


@pytest.fixture
def overlays(qapp, monkeypatch):
    from bagel.radar import window_utils
    from bagel.radar.bigmap_window import BigMapWindow
    from bagel.radar.radar_window import RadarWindow
    from bagel.radar.settings import RadarSettings

    ctx = Mock()
    game = ctx.controller.game_win
    game.win_rect = Rect(938, 507, 2858, 1587)
    game.get_hwnd.return_value = 123
    monkeypatch.setattr(window_utils, 'is_window_minimized', lambda hwnd: False)
    monkeypatch.setattr(window_utils, 'is_window_visible', lambda hwnd: True)
    monkeypatch.setattr(window_utils, 'is_process_dpi_aware', lambda: True)
    monkeypatch.setattr(window_utils, 'set_window_click_through', Mock())
    monkeypatch.setattr(window_utils, 'enable_transparent_overlay', Mock(return_value=True))
    monkeypatch.setattr(window_utils, 'set_window_display_affinity', Mock(return_value=True))
    settings = RadarSettings.default()
    small = RadarWindow(ctx, settings, Rect(1533, 206, 1734, 407))
    large = BigMapWindow(ctx, settings, small.footprints)
    small._frame = Mock()
    large._pose = Mock()
    for window in (small, large):
        monkeypatch.setattr(window, 'setGeometry', Mock())
    try:
        yield game, small, large
    finally:
        for window in (small, large):
            window.stop()
            window.deleteLater()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _mock_screens(monkeypatch, *monitors):
    """按物理交集模拟选屏，Qt 以相反顺序枚举。"""
    from bagel.radar import overlay_window

    areas = {}
    screens = []
    for handle, (name, bounds, ratio) in enumerate(monitors, 1):
        area = QRect(*bounds)
        areas[handle] = area
        screen = Mock()
        screen.name.return_value = name
        screen.geometry.return_value = QRect(
            area.x(), area.y(), round(area.width() / ratio), round(area.height() / ratio),
        )
        screen.devicePixelRatio.return_value = ratio
        screens.insert(0, screen)

    def from_rect(edges, flags):
        assert flags == 0
        x, y, right, bottom = edges
        rect = QRect(x, y, right - x, bottom - y)
        overlaps = {key: rect.intersected(area) for key, area in areas.items()}
        handle = max(overlaps, key=lambda key: overlaps[key].width() * overlaps[key].height())
        return None if overlaps[handle].isEmpty() else handle

    def from_point(point, flags):
        assert flags == 0
        return next((key for key, area in areas.items() if area.contains(*point)), None)

    def info(handle):
        x, y, w, h = areas[handle].getRect()
        return {'Device': rf'\\.\DISPLAY{handle}', 'Monitor': (x, y, x + w, y + h)}

    monkeypatch.setattr(overlay_window.win32api, 'MonitorFromRect', from_rect)
    monkeypatch.setattr(overlay_window.win32api, 'MonitorFromPoint', from_point)
    monkeypatch.setattr(overlay_window.win32api, 'GetMonitorInfo', info)
    monkeypatch.setattr(overlay_window.QGuiApplication, 'screens', lambda: screens)
    return screens


@pytest.mark.parametrize(('ratio', 'mini', 'full'), [
    (1, (1683, 281, 201, 201), (150, 75, 1920, 1080)),
    (1.25, (1346, 225, 161, 161), (120, 60, 1536, 864)),
    (1.5, (1122, 187, 134, 134), (100, 50, 1280, 720)),
    (1.75, (962, 161, 115, 114), (86, 43, 1097, 617)),
    (2, (842, 140, 100, 101), (75, 38, 960, 540)),
])
def test_single_screen_scaling(overlays, monkeypatch, ratio, mini, full):
    game, small, large = overlays
    game.win_rect = Rect(150, 75, 2070, 1155)
    _mock_screens(monkeypatch, ('Mi Monitor', (0, 0, 3840, 2160), ratio))
    for window, expected in ((small, mini), (large, full)):
        window._follow_game_window()
        window.setGeometry.assert_called_once_with(*expected)


@pytest.mark.parametrize(('left', 'primary'), [('Q24G2', 'Mi Monitor'), ('same', 'same'), ('', '')])
def test_mixed_dpi_targets(overlays, monkeypatch, left, primary):
    game, small, large = overlays
    _mock_screens(monkeypatch, (left, (-2560, 0, 2560, 1440), 1.25), (primary, (0, 0, 3840, 2160), 1.5))
    for client, mini, full in [
        ((938, 507, 1920, 1080), (1647, 475, 134, 134), (625, 338, 1280, 720)),
        ((938, 507, 1366, 768), (1352, 436, 96, 95), (625, 338, 911, 512)),
        ((2560, 600, 1280, 720), (2388, 492, 89, 89), (1707, 400, 853, 480)),
        ((-2240, 180, 1920, 1080), (-1078, 309, 161, 161), (-2304, 144, 1536, 864)),
        ((-1200, 180, 1920, 1080), (222, 257, 134, 134), (-1472, 144, 1536, 864)),
    ]:
        x, y, w, h = client
        game.win_rect = Rect(x, y, x + w, y + h)
        for window, expected in ((small, mini), (large, full)):
            window._follow_game_window()
            window.setGeometry.assert_called_with(*expected)


@pytest.mark.parametrize(('x', 'y'), [(1920, 0), (-2560, 0), (0, -1440)])
def test_secondary_monitor_and_nonstandard_aspect(overlays, monkeypatch, x, y):
    game, small, large = overlays
    screens = _mock_screens(monkeypatch, ('main', (0, 0, 1920, 1080), 1), ('second', (x, y, 2560, 1440), 1.5))
    screens[0].geometry.return_value.translate(0, 150)
    game.win_rect = Rect(x + 150, y + 150, x + 2070, y + 1350)
    large._follow_game_window()
    large.setGeometry.assert_called_once_with(x + 100, y + 250, 1280, 800)
    small._minimap_rect = Rect(500, 540, 680, 720)
    assert small._target_geometry(Rect(0, 0, 1920, 1200)) == (500, 600, 680, 800)
    small._follow_game_window()
    small.setGeometry.assert_called_once_with(x + 433, y + 650, 120, 133)
    assert small._wants_visible(True) and not small._wants_visible(False)
    small._discard_frame()
    assert small._frame is None and not small._wants_visible(True)


def test_monitor_removed_and_restored(overlays, monkeypatch):
    _, small, _ = overlays
    screens = _mock_screens(monkeypatch, ('main', (0, 0, 3840, 2160), 1.5))
    small._follow_game_window()
    assert small.isVisible()
    screen = screens.pop()
    small._follow_game_window()
    assert not small.isVisible()
    screens.extend([screen, screen])
    small._follow_game_window()
    assert not small.isVisible()
    screens.pop()
    small._follow_game_window()
    assert small.isVisible()
    assert small.setGeometry.call_args_list == [call(1647, 475, 134, 134)] * 2


@pytest.mark.parametrize('ratio', [0, -1, float('nan'), float('inf')])
def test_invalid_dpr(overlays, monkeypatch, ratio):
    _, small, _ = overlays
    screens = _mock_screens(monkeypatch, ('main', (0, 0, 3840, 2160), 1.5))
    screens[0].devicePixelRatio.return_value = ratio
    small._follow_game_window()
    small.setGeometry.assert_not_called()
    assert not small.isVisible()


@pytest.mark.parametrize('api', ['MonitorFromRect', 'MonitorFromPoint', 'GetMonitorInfo'])
def test_monitor_query_failure(overlays, monkeypatch, api):
    from bagel.radar import overlay_window

    _, small, _ = overlays
    _mock_screens(monkeypatch, ('main', (0, 0, 3840, 2160), 1.5))
    small._follow_game_window()
    monkeypatch.setattr(overlay_window.win32api, api, Mock(side_effect=overlay_window.win32api.error()))
    small._follow_game_window()
    assert not small.isVisible()
    small.setGeometry.assert_called_once_with(1647, 475, 134, 134)


def test_capture_retry_and_release(overlays, monkeypatch):
    from bagel.radar import window_utils
    from bagel.radar.settings import RadarSettings

    _, small, _ = overlays
    _mock_screens(monkeypatch, ('main', (0, 0, 3840, 2160), 1.5))
    affinity = window_utils.set_window_display_affinity
    affinity.side_effect = [False, True, True, True, True]
    small.apply_settings(RadarSettings(hide_from_capture=True))
    small._follow_game_window()
    hwnd = int(small.winId())
    affinity.assert_called_once_with(hwnd, True)
    small._follow_game_window()
    small._follow_game_window()
    small.hide()
    small._follow_game_window()
    small.close()
    assert affinity.call_args_list == [call(hwnd, value) for value in (True, True, False, True, False)]


def test_unaware_and_failed_dpi_query(monkeypatch):
    from bagel.radar import overlay_window, window_utils

    monkeypatch.setattr(window_utils, '_host', Mock(is_process_dpi_aware=lambda: False))
    query = Mock(return_value=-1)
    monkeypatch.setattr(window_utils.ctypes.windll.shcore, 'GetProcessDpiAwareness', query)
    monitor = Mock()
    monkeypatch.setattr(overlay_window.win32api, 'MonitorFromRect', monitor)
    convert = overlay_window.GameOverlayWindow._to_qt_rect
    edges = (938, 507, 2858, 1587)
    assert convert(edges) is None

    def unaware(process, output):
        output._obj.value = 0
        return 0

    query.side_effect = unaware
    assert convert(edges) == Rect(*edges)
    monitor.assert_not_called()


def test_window_utils_without_host(monkeypatch):
    import runpy
    import sys

    import win32con

    from bagel.radar import window_utils

    monkeypatch.setitem(sys.modules, 'one_dragon_qt.overlay.utils', None)
    user32 = Mock()
    user32.IsIconic.return_value = 0
    user32.IsWindowVisible.return_value = 1
    user32.GetWindowLongW.return_value = 8
    user32.SetLayeredWindowAttributes.return_value = 1
    user32.SetWindowDisplayAffinity.side_effect = [0, 1]
    user32.GetWindowDisplayAffinity.return_value = 1
    dwmapi = Mock()
    dwmapi.DwmExtendFrameIntoClientArea.return_value = 0

    def fake_windll(name: str, **_kwargs: object) -> Mock:
        return dwmapi if name == 'dwmapi' else user32

    monkeypatch.setattr(window_utils.ctypes, 'WinDLL', fake_windll)
    fallback = runpy.run_path(window_utils.__file__)
    assert not fallback['is_window_minimized'](123)
    assert fallback['is_window_visible'](123)
    assert fallback['set_window_click_through'](123, True)
    assert user32.SetWindowLongW.call_args.args[2] == 8 | win32con.WS_EX_LAYERED | win32con.WS_EX_TRANSPARENT
    assert fallback['enable_transparent_overlay'](123)
    dwmapi.DwmExtendFrameIntoClientArea.assert_called_once()
    user32.SetLayeredWindowAttributes.assert_called_once()
    assert not fallback['set_window_display_affinity'](123, True)
    assert fallback['set_window_display_affinity'](123, False)
    assert [args[1] for args, _ in user32.SetWindowDisplayAffinity.call_args_list] == [0x11, 0]
    assert fallback['get_window_display_affinity'](123) == 0


def test_legend_dpr_and_lru(qapp, monkeypatch):
    from bagel.radar import markers
    from bagel.radar.legend_panel import LegendIcon, LegendPanel

    panel = LegendPanel()
    try:
        icon = panel.findChild(LegendIcon)
        monkeypatch.setattr(icon, 'devicePixelRatioF', lambda: 1.5)
        assigned = Mock(wraps=icon.setPixmap)
        monkeypatch.setattr(icon, 'setPixmap', assigned)
        qapp.sendEvent(icon, QEvent(QEvent.Type.DevicePixelRatioChange))
        assert assigned.call_args.args[0].devicePixelRatio() == 1.5
        markers.clear_marker_cache()
        monkeypatch.setattr(markers, '_MAX_CACHE_ENTRIES', 2)
        first = markers.get_marker_pixmap('electronic')
        second = markers.get_marker_pixmap('gear')
        assert first is markers.get_marker_pixmap('electronic')
        markers.get_marker_pixmap('mechanical')
        assert markers.marker_cache_size() == 2
        assert first is markers.get_marker_pixmap('electronic')
        assert second is not markers.get_marker_pixmap('gear')
        with pytest.raises(ValueError):
            markers.get_marker_pixmap('gear', 100000)
        with pytest.raises(ValueError):
            markers.render_marker_image('gear', 64, 10000)
    finally:
        panel.deleteLater()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        markers.clear_marker_cache()


def test_map_without_overlay_focus_and_round_boundary(qapp, empty_work_dir, monkeypatch):
    """关闭标注仍能暂停足迹，失焦撤帧，换窗口和结算清空历史。"""
    from bagel.radar import radar_thread
    from bagel.radar.footprints import FootprintTracker
    from bagel.radar.marker_data import TreasurePoint
    from bagel.radar.radar_thread import RadarFrame, RadarTrackThread

    ctx = _make_stub_ctx(empty_work_dir, window_ready=True)
    game = ctx.controller.game_win
    game.is_win_active = True
    game.get_hwnd.return_value = 1
    point = TreasurePoint('gear', 30, 45)
    tracker = FootprintTracker(8)
    for step in range(15):
        tracker.update('城郊幻境', (30, 45), step / 5, points=[point])
    assert tracker.is_visited(point.point_id)
    thread = RadarTrackThread(ctx, False)
    opened, frames, poses, resets = [], [], [], []
    thread.frame_ready.connect(frames.append)
    thread.big_map_ready.connect(poses.append)
    thread.session_reset.connect(lambda: resets.append(True))
    thread.session_reset.connect(tracker.clear)

    def on_open(value):
        opened.append(value)
        if value:
            tracker.pause(3)
        else:
            tracker.resume(123)
            tracker.update('城郊幻境', (30, 45), 123.2, points=[point])

    thread.big_map_open_changed.connect(on_open)
    monkeypatch.setattr(radar_thread, 'load_map_locators', lambda: [])
    monkeypatch.setattr(radar_thread, 'MultiMapLocator', Mock())
    monkeypatch.setattr(radar_thread, 'is_big_map_open', Mock(side_effect=[True, False, False, False]))
    monkeypatch.setattr(radar_thread, '_crop_minimap', lambda screen, rect: screen)
    locator = radar_thread.MultiMapLocator.return_value
    locator.locate.side_effect = [(1, 1, 1), (1, 1, 1), None]
    frame = RadarFrame('城郊幻境', (30, 45))
    monkeypatch.setattr(radar_thread, 'locator_hit_to_frame', lambda *args: frame)
    monkeypatch.setattr(radar_thread, 'BigMapRegistrar', Mock(side_effect=AssertionError('意外构造大地图')))
    clock = Mock()
    clock.monotonic.side_effect = range(40)
    monkeypatch.setattr(radar_thread, 'time', clock)
    monkeypatch.setattr(thread, '_outside_round', lambda screen: True)
    steps = iter(range(6))

    def advance(_delay):
        step = next(steps)
        if step == 1:
            assert tracker.is_visited(point.point_id)
            game.is_win_active = False
        elif step == 2:
            assert frames == [frame, None] and poses == [None]
            assert tracker.is_visited(point.point_id)
            game.is_win_active = True
            game.get_hwnd.return_value = 2
        elif step == 3:
            assert not tracker.visited and resets == [True]
        elif step == 4:
            thread.stop()

    monkeypatch.setattr(thread._stop, 'wait', advance)
    thread._track()
    assert opened == [True, False] and len(resets) == 2
    assert frames == [frame, None, frame, None]


def test_static_pose_and_failed_registration_backoff(qapp, empty_work_dir, monkeypatch):
    from bagel.radar import radar_thread
    from bagel.radar.bigmap_registration import BigMapPose
    from bagel.radar.radar_thread import RadarTrackThread

    ctx = _make_stub_ctx(empty_work_dir, window_ready=True)
    thread = RadarTrackThread(ctx, True)
    poses = []
    thread.big_map_ready.connect(poses.append)
    monkeypatch.setattr(radar_thread, 'load_map_locators', lambda: [])
    monkeypatch.setattr(radar_thread, 'MultiMapLocator', Mock())
    monkeypatch.setattr(radar_thread, 'is_big_map_open', lambda screen: True)
    monkeypatch.setattr(radar_thread, 'build_canvas_masks_from_locators', Mock())
    pose = BigMapPose('城郊幻境', (1, 0, 2, 0, 1, 3))
    registrar = Mock()
    registrar.register.side_effect = [pose, pose, None]
    builder = Mock(return_value=registrar)
    monkeypatch.setattr(radar_thread, 'BigMapRegistrar', builder)
    waits = []

    def advance(delay):
        waits.append(delay)
        if len(waits) == 3:
            thread.stop()

    monkeypatch.setattr(thread._stop, 'wait', advance)
    thread._track()
    builder.assert_called_once()
    assert poses == [pose, None]
    assert waits[-1] == pytest.approx(radar_thread.BIG_MAP_RETRY_INTERVAL)


def test_stop_exception_reaches_worker(threaded_radar, qapp, monkeypatch):
    from bagel.radar import radar_manager
    from bagel.radar.settings import RadarSettings

    manager, ctx, entered, _ = threaded_radar
    assert manager.start(RadarSettings.default()) and entered.wait(2)
    errors = []

    def request():
        try:
            radar_manager.stop_radar_if_running(ctx)
        except radar_manager.RadarStopError as exc:
            errors.append(exc)

    with monkeypatch.context() as patch:
        patch.setattr(manager, 'stop', Mock(side_effect=RuntimeError('测试异常')))
        patch.setattr(radar_manager, 'THREAD_STOP_WAIT_MS', 2000)
        worker = threading.Thread(target=request)
        worker.start()
        _pump_until(qapp, lambda: not worker.is_alive())
        worker.join(1)
    assert len(errors) == 1 and '停止失败' in str(errors[0])
    assert manager.is_running and manager._pending is None


def test_capture_cache_per_hwnd_and_warning_dedup(overlays, monkeypatch):
    """按 (hwnd, enabled) 缓存防截屏状态：失败只告警一次不刷屏，句柄重建后重新下发。"""
    from bagel.radar import overlay_window, window_utils
    from bagel.radar.settings import RadarSettings

    _, small, large = overlays
    assert small.windowTitle() == '贝果宝箱雷达-小地图'
    assert large.windowTitle() == '贝果宝箱雷达-大地图'

    _mock_screens(monkeypatch, ('main', (0, 0, 3840, 2160), 1.5))
    current_hwnd = [0x1111]
    warn = Mock()
    results = [False, False, True, False, True]

    def fake_affinity(hwnd: int, enabled: bool) -> bool:
        ok = results.pop(0) if results else True
        if not ok:
            ctypes.set_last_error(8)
        return ok

    affinity = Mock(side_effect=fake_affinity)
    with monkeypatch.context() as patch:
        patch.setattr(small, 'winId', lambda: current_hwnd[0])
        patch.setattr(overlay_window.log, 'warning', warn)
        patch.setattr(window_utils, 'set_window_display_affinity', affinity)

        small.apply_settings(RadarSettings(hide_from_capture=True))
        # 首次 show 失败 -> 记录单次 warning（含 hwnd、enabled、error_code=8）
        small._follow_game_window()
        assert warn.call_count == 1
        assert warn.call_args.args[1:] == (0x1111, True, 8)
        # 再次跟随（模拟 150ms 节拍）仍失败 -> 同一 (hwnd, enabled) 不重复刷屏
        small._follow_game_window()
        assert warn.call_count == 1
        # 第三次成功 -> 命中缓存后不再重复调用 Win32 API
        small._follow_game_window()
        small._follow_game_window()
        assert affinity.call_args_list == [call(0x1111, True)] * 3

        # 模拟原生句柄重建 -> 新 hwnd 即使目标同为 True 也必须重新下发，失败时记新告警
        current_hwnd[0] = 0x2222
        small._follow_game_window()
        assert warn.call_count == 2
        assert warn.call_args.args[1:] == (0x2222, True, 8)
        # 新句柄重试成功
        small._follow_game_window()
        small._follow_game_window()
        assert affinity.call_args_list == [
            call(0x1111, True),
            call(0x1111, True),
            call(0x1111, True),
            call(0x2222, True),
            call(0x2222, True),
        ]


@pytest.mark.skipif(sys.platform != 'win32', reason='仅 Windows 支持 SetWindowDisplayAffinity')
def test_real_windows_overlay_display_affinity():
    """非 Mock 真实 Windows 回归：独立原生窗口进程实测 RadarWindow 与 BigMapWindow 的防截屏开/关。"""
    probe = textwrap.dedent("""
        import sys
        from unittest.mock import Mock
        from one_dragon.base.geometry.rectangle import Rect
        from PySide6.QtCore import QRect
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtWidgets import QApplication
        from bagel.radar import window_utils
        from bagel.radar.bigmap_window import BigMapWindow
        from bagel.radar.radar_window import RadarWindow
        from bagel.radar.settings import RadarSettings

        app = QApplication(['bagel-real-win-affinity-test', '-platform', 'windows'])
        if QGuiApplication.primaryScreen() is None:
            sys.exit(42)

        ctx = Mock()
        settings = RadarSettings.default()
        small = RadarWindow(ctx, settings, Rect(1533, 206, 1734, 407))
        large = BigMapWindow(ctx, settings, small.footprints)
        try:
            for window, expected_title in (
                (small, '贝果宝箱雷达-小地图'),
                (large, '贝果宝箱雷达-大地图'),
            ):
                assert window.windowTitle() == expected_title
                window.setGeometry(QRect(120, 120, 160, 160))
                window.show()
                app.processEvents()
                hwnd = int(window.winId())
                assert hwnd != 0
                assert window_utils.get_window_display_affinity(hwnd) == 0x0

                window.apply_settings(RadarSettings(hide_from_capture=True))
                app.processEvents()
                assert window_utils.get_window_display_affinity(hwnd) == 0x11, (
                    f'{expected_title} 开启防截屏后真实 DisplayAffinity 不是 0x11，'
                    f'实测={window_utils.get_window_display_affinity(hwnd)!r}'
                )
                assert window._capture_excluded == (hwnd, True)
                assert window_utils.set_window_display_affinity(hwnd, True) is True
                assert window_utils.get_window_display_affinity(hwnd) == 0x11

                window.apply_settings(RadarSettings(hide_from_capture=False))
                app.processEvents()
                assert window._capture_excluded == (hwnd, False)
                assert window_utils.get_window_display_affinity(hwnd) == 0x0

                window.apply_settings(RadarSettings(hide_from_capture=True))
                app.processEvents()
                assert window_utils.get_window_display_affinity(hwnd) == 0x11
                window.hide()
                app.processEvents()
                assert window_utils.get_window_display_affinity(hwnd) == 0x0
        finally:
            small.close()
            large.close()
            app.processEvents()
    """)
    env = os.environ.copy()
    env['PYTHONPATH'] = os.pathsep.join(entry for entry in sys.path if entry)
    result = subprocess.run(
        [sys.executable, '-c', probe],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode == 42:
        pytest.skip('当前环境无可用 Windows 图形桌面')
    assert result.returncode == 0, (
        f'真实 Windows 防截屏回归失败 (rc={result.returncode})\n'
        f'stdout: {result.stdout}\nstderr: {result.stderr}'
    )
