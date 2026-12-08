"""宝箱雷达与贝果配置、自动任务及设置页的集成单元测试。

运行：`PYTHONPATH=<主仓>/src uv run pytest <本仓库>/tests/test_radar_integration.py`。
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.utils import os_utils
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QSizePolicy
from qfluentwidgets import InfoBar

REPO_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture(scope='module', autouse=True)
def _plugin_on_sys_path() -> Iterator[None]:
    """把插件仓根加入 sys.path，按 ``bagel`` 包名加载。"""
    entry = str(REPO_DIR)
    if entry not in sys.path:
        sys.path.insert(0, entry)
    yield


@pytest.fixture(scope='module')
def qapp() -> QApplication:
    """离屏 Qt 应用，供图例、设置分组与管理器信号测试共用。"""
    app = QApplication.instance()
    if app is None:
        app = QApplication(['bagel-radar-test', '-platform', 'offscreen'])
    return app


@pytest.fixture
def empty_work_dir(tmp_path: Path) -> Iterator[Path]:
    """把工作目录隔离到临时路径，不读写本机真实配置与缓存。"""
    original = os_utils.get_work_dir()
    os_utils.set_work_dir(tmp_path)
    try:
        yield tmp_path
    finally:
        os_utils.set_work_dir(original)


@pytest.fixture(autouse=True)
def _isolate_radar_singleton() -> Iterator[None]:
    """每个用例前后清理 ``radar_manager._manager`` 单例，避免跨用例污染。"""
    from bagel.radar import radar_manager

    original = radar_manager._manager
    radar_manager._manager = None
    try:
        yield
    finally:
        current = radar_manager._manager
        if current is not None and current.is_running:
            current.stop()
        radar_manager._manager = original


def _make_stub_ctx(work_dir: Path, *, window_ready: bool = False) -> Mock:
    """构造最小 ZContext 替身：提供数据目录、小地图区域与可控游戏窗口就绪状态。"""
    ctx = Mock()
    ctx.get_plugin_data_dir.return_value = work_dir / 'plugin_data' / 'bagel'
    area = Mock()
    area.pc_rect = Rect(1533, 206, 1734, 407)
    ctx.screen_loader.get_area.return_value = area
    ctx.controller.is_game_window_ready = window_ready
    ctx.controller.game_win.refresh_win = Mock()
    ctx.env_config.is_personal_proxy = False
    ctx.env_config.personal_proxy = ''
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
        self.preview: bool = False
        self.cleared_footprints: bool = False

    def set_points(self, points: dict[str, object]) -> None:
        self.points = dict(points)

    def apply_settings(self, settings: object) -> None:
        self.settings = settings

    def set_frame(self, _frame: object) -> None:
        pass

    def set_pose(self, _pose: object) -> None:
        pass

    def set_big_map_open(self, _is_open: bool) -> None:
        pass

    def set_preview(self, preview: bool) -> None:
        self.preview = preview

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
    """校验雷达默认项（9 类高价值）、越界钳位、坏值回退、去重、快照生成及不干扰 validate。"""
    from bagel.config import STRATEGY_DEFAULTS, BagelConfig
    from bagel.radar.duke_data import DEFAULT_SHOW_KINDS
    from bagel.radar.settings import (
        DEFAULT_BIG_MAP_ENABLED,
        DEFAULT_FOOTPRINT_ENABLED,
        DEFAULT_FOOTPRINT_OPACITY,
        DEFAULT_FOOTPRINT_RADIUS,
        DEFAULT_HIDE_FROM_CAPTURE,
        DEFAULT_RADAR_OPACITY,
        FOOTPRINT_OPACITY_MAX,
        FOOTPRINT_OPACITY_MIN,
        FOOTPRINT_RADIUS_MAX,
        FOOTPRINT_RADIUS_MIN,
        RADAR_OPACITY_MAX,
        RADAR_OPACITY_MIN,
        RadarSettings,
    )

    assert not any(key.startswith('radar_') for key in STRATEGY_DEFAULTS)

    config = BagelConfig(0, 'radar_cfg_test')
    assert len(DEFAULT_SHOW_KINDS) == 9
    assert config.radar_opacity == DEFAULT_RADAR_OPACITY
    assert config.radar_show_kinds == list(DEFAULT_SHOW_KINDS)
    assert config.radar_hide_from_capture is DEFAULT_HIDE_FROM_CAPTURE
    assert config.radar_footprint_enabled is DEFAULT_FOOTPRINT_ENABLED
    assert config.radar_footprint_radius == DEFAULT_FOOTPRINT_RADIUS
    assert config.radar_footprint_opacity == DEFAULT_FOOTPRINT_OPACITY
    assert config.radar_big_map_enabled is DEFAULT_BIG_MAP_ENABLED

    # 越界钳位
    config.radar_opacity = 5
    assert config.radar_opacity == RADAR_OPACITY_MIN
    config.radar_opacity = 999
    assert config.radar_opacity == RADAR_OPACITY_MAX

    config.radar_footprint_radius = 0
    assert config.radar_footprint_radius == FOOTPRINT_RADIUS_MIN
    config.radar_footprint_radius = 99
    assert config.radar_footprint_radius == FOOTPRINT_RADIUS_MAX

    config.radar_footprint_opacity = 1
    assert config.radar_footprint_opacity == FOOTPRINT_OPACITY_MIN
    config.radar_footprint_opacity = 250
    assert config.radar_footprint_opacity == FOOTPRINT_OPACITY_MAX

    # 点位类型去重、过滤未知项，并保留显式清空的空列表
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
    assert config.radar_footprint_radius == DEFAULT_FOOTPRINT_RADIUS
    assert config.radar_footprint_opacity == DEFAULT_FOOTPRINT_OPACITY
    assert config.radar_hide_from_capture is DEFAULT_HIDE_FROM_CAPTURE
    assert config.radar_footprint_enabled is DEFAULT_FOOTPRINT_ENABLED
    assert config.radar_big_map_enabled is DEFAULT_BIG_MAP_ENABLED
    assert config.radar_show_kinds == list(DEFAULT_SHOW_KINDS)

    # to_radar_settings() 快照一致性
    config.radar_opacity = 75
    config.radar_show_kinds = ['electronic', 'peril_cache']
    config.radar_hide_from_capture = True
    config.radar_footprint_enabled = False
    config.radar_footprint_radius = 12
    config.radar_footprint_opacity = 50
    config.radar_big_map_enabled = False
    assert config.to_radar_settings() == RadarSettings(
        opacity=75,
        kinds=frozenset({'electronic', 'peril_cache'}),
        hide_from_capture=True,
        footprint_enabled=False,
        footprint_radius=12,
        footprint_opacity=50,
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
    while worker.is_alive():
        qapp.processEvents()
        worker.join(timeout=0.02)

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


def test_legend_panel_renders_all_37_kinds_and_blackwater_badges(qapp: QApplication) -> None:
    """图例覆盖全部 37 类点位、5 个分组，28 个仅黑水点位均有无方括号的「黑水」标签与提示。"""
    from bagel.radar.duke_data import KIND_GROUPS, KIND_STYLES
    from bagel.radar.legend_panel import (
        BLACKWATER_BADGE_TEXT,
        BLACKWATER_TOOLTIP,
        LegendPanel,
        render_icon,
    )

    assert BLACKWATER_BADGE_TEXT == '黑水'
    panel = LegendPanel()
    assert len(KIND_STYLES) == 37
    assert set(panel.kind_items.keys()) == set(KIND_STYLES.keys())
    assert set(panel.group_titles.keys()) == {group_key for group_key, _ in KIND_GROUPS}

    expected_bw = {key for key, style in KIND_STYLES.items() if style.blackwater_only}
    assert len(expected_bw) == 28
    assert set(panel.blackwater_badges.keys()) == expected_bw
    for key in expected_bw:
        badge = panel.blackwater_badges[key]
        assert badge.text() == '黑水'
        assert '[' not in badge.text() and ']' not in badge.text()
        assert badge.height() == 20
        assert BLACKWATER_TOOLTIP in badge.toolTip()
        assert BLACKWATER_TOOLTIP in panel.kind_items[key].toolTip()

    for style in KIND_STYLES.values():
        solid = render_icon(style, 1.0, dashed=False)
        dashed = render_icon(style, 2.0, dashed=True)
        assert not solid.isNull() and not dashed.isNull()
    panel.deleteLater()
    qapp.processEvents()


def test_radar_setting_section_ui_presets_warnings_and_interface_mount(
    empty_work_dir: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验手风琴顶部提醒条、二级推入式点位/图例页、分组一键全选/清空、足迹联动与窗口缺失告警。"""
    from bagel.config import BagelConfig
    from bagel.gui.setting_interface import BagelSettingInterface
    from bagel.radar.duke_data import DEFAULT_SHOW_KINDS, KIND_GROUPS, KIND_STYLES
    from bagel.radar.legend_panel import BLACKWATER_BADGE_TEXT, BLACKWATER_TOOLTIP
    from bagel.radar.radar_manager import (
        WINDOW_MISSING_RUNTIME_WARNING,
        WINDOW_MISSING_START_WARNING,
        get_radar_manager,
    )

    _patch_manager_runtime(monkeypatch)
    warning_calls: list[tuple[str, str]] = []
    success_calls: list[tuple[str, str]] = []

    def _fake_info_warning(*, title: str, content: str, **_kwargs: object) -> Mock:
        warning_calls.append((title, content))
        return Mock()

    def _fake_info_success(*, title: str, content: str, **_kwargs: object) -> Mock:
        success_calls.append((title, content))
        return Mock()

    monkeypatch.setattr(InfoBar, 'warning', staticmethod(_fake_info_warning))
    monkeypatch.setattr(InfoBar, 'success', staticmethod(_fake_info_success))

    config = BagelConfig(0, 'ui_radar_test')
    ctx = _make_stub_ctx(empty_work_dir, window_ready=False)
    ctx.run_context.get_config.return_value = config

    page = BagelSettingInterface(ctx)
    page.on_interface_shown()
    qapp.processEvents()
    qapp.processEvents()

    section = page.radar_section
    subpage = page.radar_kinds_subpage
    # 独立分组默认折叠，且不混入跑刀策略恢复默认按钮
    assert not section.is_expanded()
    assert section.body.isHidden()
    assert not any(
        any(key.startswith('radar_') for key in keys)
        for _btn, keys in page._reset_buttons
    )

    section.set_expanded(True)
    assert section.is_expanded() and not section.body.isHidden()

    # 顶部单条提醒条位于手风琴内容最上方（启用开关之前），且纵向不可拉伸
    assert section.body_layout.itemAt(0).widget() is section.status_card
    assert section.body_layout.indexOf(section.status_card) < section.body_layout.indexOf(
        section.run_card
    )
    assert section.status_card.sizePolicy().verticalPolicy() == QSizePolicy.Policy.Maximum
    assert section.status_label.sizePolicy().verticalPolicy() == QSizePolicy.Policy.Maximum
    assert section.status_card.level == 'idle'

    # 点击「显示点位与图例」入口卡推入二级子页，点击返回按钮切回主设置页
    assert not page.is_subpage_shown()
    assert page._page_stack.currentWidget() is page._main_page
    subpage.scroll_area.verticalScrollBar().setRange(0, 200)
    subpage.scroll_area.verticalScrollBar().setValue(120)
    section.kinds_entry_card.clicked.emit()
    qapp.processEvents()
    assert page.is_subpage_shown()
    assert page._page_stack.currentWidget() is subpage
    assert subpage.scroll_area.verticalScrollBar().value() == 0

    subpage.back_btn.click()
    qapp.processEvents()
    assert not page.is_subpage_shown()
    assert page._page_stack.currentWidget() is page._main_page

    # 停留在二级页时离开/重载设置页均能安全回到主设置页
    section.kinds_entry_card.clicked.emit()
    assert page.is_subpage_shown()
    page.on_interface_hidden()
    assert not page.is_subpage_shown()

    section.kinds_entry_card.clicked.emit()
    assert page.is_subpage_shown()
    page.init_config()
    qapp.processEvents()
    qapp.processEvents()
    assert not page.is_subpage_shown()

    # 37 类点位勾选框与 28 个无方括号「黑水」标签及说明
    assert BLACKWATER_BADGE_TEXT == '黑水'
    assert set(section.kind_checkboxes.keys()) == set(KIND_STYLES.keys())
    expected_bw = {key for key, style in KIND_STYLES.items() if style.blackwater_only}
    assert set(section.kind_blackwater_badges.keys()) == expected_bw
    for key in expected_bw:
        badge = section.kind_blackwater_badges[key]
        assert badge.text() == '黑水'
        assert '[' not in badge.text() and ']' not in badge.text()
        assert badge.height() == 20
        assert BLACKWATER_TOOLTIP in badge.toolTip()
        assert BLACKWATER_TOOLTIP in section.kind_checkboxes[key].toolTip()
    assert BLACKWATER_BADGE_TEXT in section.blackwater_hint_label.text()

    # 默认只勾选 9 类高价值点位
    checked = [k for k, cb in section.kind_checkboxes.items() if cb.isChecked()]
    assert checked == list(DEFAULT_SHOW_KINDS)
    assert '9 / 37' in section.kinds_entry_card.content_label.text()

    # 全部 5 个分组均具备独立一键全选/清空按钮，且互不干扰其他分组
    group_keys = [group_key for group_key, _ in KIND_GROUPS]
    assert set(section.group_select_all_buttons.keys()) == set(group_keys)
    assert set(section.group_clear_buttons.keys()) == set(group_keys)

    section.preset_clear_btn.click()
    assert config.radar_show_kinds == []
    assert all(not cb.isChecked() for cb in section.kind_checkboxes.values())

    for group_key in group_keys:
        expected_group_keys = [
            key for key, style in KIND_STYLES.items() if style.group == group_key
        ]
        section.group_select_all_buttons[group_key].click()
        assert set(config.radar_show_kinds) == set(expected_group_keys)
        assert section.group_count_labels[group_key].text() == (
            f'{len(expected_group_keys)} / {len(expected_group_keys)}'
        )
        section.group_clear_buttons[group_key].click()
        assert config.radar_show_kinds == []
        assert section.group_count_labels[group_key].text() == f'0 / {len(expected_group_keys)}'

    # 验证单组清空不影响另一组已选点位
    chest_keys = [key for key, style in KIND_STYLES.items() if style.group == 'chest']
    enemy_keys = [key for key, style in KIND_STYLES.items() if style.group == 'enemy']
    section.group_select_all_buttons['chest'].click()
    section.group_select_all_buttons['enemy'].click()
    assert set(config.radar_show_kinds) == set(chest_keys) | set(enemy_keys)
    section.group_clear_buttons['chest'].click()
    assert config.radar_show_kinds == enemy_keys

    # 全局快捷预设：清空 / 全选 / 默认高价值，同步更新入口卡摘要
    section.preset_clear_btn.click()
    assert config.radar_show_kinds == []
    assert '未选择任何点位' in section.kinds_entry_card.content_label.text()

    section.preset_all_btn.click()
    assert len(config.radar_show_kinds) == len(KIND_STYLES)
    assert all(cb.isChecked() for cb in section.kind_checkboxes.values())
    assert '37 / 37' in section.kinds_entry_card.content_label.text()

    section.preset_default_btn.click()
    assert config.radar_show_kinds == list(DEFAULT_SHOW_KINDS)
    assert '9 / 37' in section.kinds_entry_card.content_label.text()

    # 关闭足迹时子控件置灰，即使经历多轮适配器事件也不被重新启用
    section.footprint_switch.setChecked(False)
    qapp.processEvents()
    qapp.processEvents()
    assert config.radar_footprint_enabled is False
    assert not section.footprint_radius_spin.isEnabled()
    assert not section.footprint_opacity_spin.isEnabled()
    assert not section.footprint_clear_btn.isEnabled()

    # 游戏未启动时打开雷达开关 -> 同时弹出精简 InfoBar.warning 与顶部琥珀高亮完整警告（含无缓存后缀）
    section.run_switch.setChecked(True)
    qapp.processEvents()
    manager = get_radar_manager(ctx)
    assert manager.is_running is True
    assert warning_calls == [('宝箱雷达', WINDOW_MISSING_START_WARNING)]
    assert section.status_card.level == 'warn'
    assert WINDOW_MISSING_START_WARNING in section.status_label.text()
    assert '没有点位数据' in section.status_label.text()
    assert '未检测到游戏' in section.header.pill.text()
    assert section.preview_switch.isEnabled()

    # 定位线程真实上报「未检测到游戏窗口，请先启动绝区零」不冲掉顶部完整启动告警与无缓存后缀
    assert manager._thread is not None
    manager._thread.status_changed.emit('未检测到游戏窗口，请先启动绝区零')
    qapp.processEvents()
    assert section.status_card.level == 'warn'
    assert WINDOW_MISSING_START_WARNING in section.status_label.text()
    assert '没有点位数据' in section.status_label.text()
    assert '未检测到游戏' in section.header.pill.text()

    # 游戏窗口出现后自动切回运行中并清空窗口缺失告警
    manager._thread.window_availability_changed.emit(True)
    manager._thread.status_changed.emit('已定位：黑水基地')
    qapp.processEvents()
    assert section.status_card.level == 'ok'
    assert '已定位：黑水基地' in section.status_label.text()
    assert '运行中' in section.header.pill.text()

    # 运行期间游戏窗口消失 -> 弹运行期告警；紧随其后的短状态句不覆盖顶部完整提示
    manager._thread.window_availability_changed.emit(False)
    manager._thread.status_changed.emit('未检测到游戏窗口，请先启动绝区零')
    qapp.processEvents()
    assert warning_calls == [
        ('宝箱雷达', WINDOW_MISSING_START_WARNING),
        ('宝箱雷达', WINDOW_MISSING_RUNTIME_WARNING),
    ]
    assert section.status_card.level == 'warn'
    assert WINDOW_MISSING_RUNTIME_WARNING in section.status_label.text()
    assert '没有点位数据' in section.status_label.text()
    assert '未检测到游戏' in section.header.pill.text()

    # 重入设置页不重复连接信号、不重复弹窗，且保留顶部完整告警文案并回到主页
    section.kinds_entry_card.clicked.emit()
    assert page.is_subpage_shown()
    page.on_interface_shown()
    qapp.processEvents()
    qapp.processEvents()
    assert not page.is_subpage_shown()
    assert len(warning_calls) == 2
    assert section.status_card.level == 'warn'
    assert WINDOW_MISSING_RUNTIME_WARNING in section.status_label.text()

    # 窗口再次恢复到非贝果界面 -> 告警正常解除
    manager._thread.window_availability_changed.emit(True)
    manager._thread.status_changed.emit('等待进入贝果地图')
    qapp.processEvents()
    assert section.status_card.level == 'ok'
    assert '等待进入贝果地图' in section.status_label.text()
    assert WINDOW_MISSING_RUNTIME_WARNING not in section.status_label.text()
    assert '运行中' in section.header.pill.text()

    # 外部停止雷达（如 BagelApp 自动关停） -> 开关、预览开关与顶部状态同步复位
    manager.stop()
    qapp.processEvents()
    assert not section.run_switch.isChecked()
    assert not section.preview_switch.isEnabled()
    assert section.status_card.level == 'idle'
    assert '未启动' in section.header.pill.text()

    # DUKE 刷新结果同步
    manager.data_changed.emit({
        'ok': True,
        'message': '点位数据已更新',
        'failures': [],
        'counts': {'黑水基地': 613},
        'summary': '黑水基地：613 个点',
    })
    qapp.processEvents()
    assert section.data_summary_label.text() == '黑水基地：613 个点'
    assert success_calls == [('DUKE 点位数据', '点位数据已更新')]

    # 断开管理器后不再响应旧信号
    section.disconnect_manager()
    prev_warnings = len(warning_calls)
    manager.window_missing_warning.emit('断开后不应触发')
    qapp.processEvents()
    assert len(warning_calls) == prev_warnings

    page.deleteLater()
    qapp.processEvents()
