"""设置页「默认 / 已修改」标签依赖的默认值表，必须与配置缺项时读到的值一致。

运行：`PYTHONPATH=<主仓>/src uv run pytest <本仓库>/tests/`。
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest
from one_dragon.utils import os_utils

REPO_DIR = Path(__file__).resolve().parents[1]
"""插件仓库根，放进 sys.path 后插件以 ``bagel`` 包名加载。"""


@pytest.fixture
def empty_work_dir(tmp_path: Path) -> Iterator[Path]:
    """配置文件写进临时工作目录，不碰本机配置。"""
    entry = str(REPO_DIR)
    if entry not in sys.path:
        sys.path.insert(0, entry)
    original = os_utils.get_work_dir()
    os_utils.set_work_dir(tmp_path)
    try:
        yield tmp_path
    finally:
        os_utils.set_work_dir(original)


def test_strategy_defaults_and_blackwater_difficulty(empty_work_dir: Path) -> None:
    """缺省键读出默认值表；切黑水屏蔽常规难度，切回原图保留旧难度。"""
    from bagel.config import STRATEGY_DEFAULTS, BagelConfig

    config = BagelConfig(0, 'test_group')
    for key, value in STRATEGY_DEFAULTS.items():
        assert getattr(config, key) == value, key

    config.difficulty = '常规'
    config.map_name = '黑水基地'
    assert config.map_difficulties == ('困难', '高危')
    assert config.run_difficulty == '高危'
    with pytest.raises(ValueError):
        config.difficulty = '常规'
    config.map_name = '城郊幻境'
    assert config.run_difficulty == '常规'


def test_low_priority_migration_and_blueprint_override(empty_work_dir: Path) -> None:
    """旧配置黑名单/品质上限自动迁移；默认方案用默认名单；蓝图优先开启时屏蔽蓝图低优先级。"""
    from bagel.config import BagelConfig

    config = BagelConfig(0, 'test_group')
    config.low_priority_items = {'材料': ('C', 'B')}
    assert config.low_priority_mode == 'custom'
    assert config.active_low_priority_items == {'材料': ('C', 'B')}
    config.low_priority_mode = 'default'
    assert config.active_low_priority_items == {'装备': ('C', 'B', 'A'), '战术道具': ('C', 'B', 'A'), '材料': ('C', 'B', 'A')}
    assert config.low_priority_items == {'材料': ('C', 'B')}

    config.update('low_priority_items', {'材料': 'A', '蓝图': 'C'})
    assert config.low_priority_items == {'材料': ('C', 'B', 'A'), '蓝图': ('C',)}
    config.low_priority_items = {'材料': ('S', 'C'), '蓝图': ()}
    assert config.get('low_priority_items') == {'材料': ['C', 'S']}

    config.low_priority_mode = 'custom'
    config.low_priority_items = {'蓝图': ('C',), '材料': ('C',)}
    assert config.blueprint_priority is True
    assert config.active_low_priority_items == {'材料': ('C',)}
    config.blueprint_priority = False
    assert config.active_low_priority_items == {'蓝图': ('C',), '材料': ('C',)}


def test_legacy_clean_steps_migration_never_maps_other(empty_work_dir: Path) -> None:
    """旧 clean_steps 只迁移同名类型，绝不把「其他」自动映射到材料或蓝图；仅含「其他」时拦下启动。"""
    from bagel.config import BagelCleanStep, BagelConfig
    from bagel.defs import DEFAULT_SELL_ITEMS

    config = BagelConfig(0, 'test_legacy_other')
    assert config.active_sell_items == DEFAULT_SELL_ITEMS
    assert '材料' not in config.active_sell_items and '蓝图' not in config.active_sell_items

    config.clean_mode = 'custom'
    config.clean_steps = [
        BagelCleanStep(('贵重物品', '其他'), ('C', 'B', 'A')),
    ]
    assert config.sell_items == {'贵重物品': ('C', 'B', 'A')}
    assert '材料' not in config.sell_items and '蓝图' not in config.sell_items
    assert config.legacy_sell_has_other() is True
    config.validate()

    # 若旧配置仅勾选了「其他」，迁移后为空，必须阻止启动等待用户单独确认材料或蓝图
    config_only_other = BagelConfig(0, 'test_legacy_only_other')
    config_only_other.clean_mode = 'custom'
    config_only_other.clean_steps = [BagelCleanStep(('其他',), ('C', 'B', 'A'))]
    assert config_only_other.sell_items == {}
    assert config_only_other.legacy_sell_has_other() is True
    with pytest.raises(ValueError, match='其他'):
        config_only_other.validate()

    config.auto_clean_warehouse = False
    config.sell_interval = 9
    config.validate()
    assert config.sell_mode == 'safe' and not config.auto_clean_warehouse
    config.sell_items = {'蓝图': ('B',)}
    config.sell_mode = 'warehouse'
    assert config.sell_interval == 9
    assert config.clean_steps == [BagelCleanStep(('贵重物品', '其他'), ('C', 'B', 'A'))]
    config.sell_mode = 'safe'
    assert config.active_sell_items == {'蓝图': ('B',)}


def _open_settings(empty_work_dir: Path, config):
    from PySide6.QtWidgets import QApplication

    from bagel.gui.setting_interface import BagelSettingInterface

    app = QApplication.instance() or QApplication(['bagel-test', '-platform', 'offscreen'])
    ctx = Mock()
    ctx.run_context.get_config.return_value = config
    ctx.get_plugin_data_dir.return_value = empty_work_dir / 'bagel'
    page = BagelSettingInterface(ctx)
    page.on_interface_shown()
    app.processEvents()  # 适配器先读取配置，再在下一轮事件中应用到控件。
    app.processEvents()
    return app, page


def test_settings_schemes_toggles_and_clear_persistence(empty_work_dir: Path) -> None:
    """默认/自定义方案切换、单个品质勾选、蓝图优先联动、清空后重开保留自定义与开房卡出售提示。"""
    from bagel.config import BagelCleanStep, BagelConfig
    from bagel.defs import DEFAULT_CLEAN_FILTER_GROUPS

    default_low = {'装备': ('C', 'B', 'A'), '战术道具': ('C', 'B', 'A'), '材料': ('C', 'B', 'A')}
    config = BagelConfig(0, 'test_group')
    app, page = _open_settings(empty_work_dir, config)

    # 默认方案显示默认名单，首次切自定义从默认名单起步
    assert config.active_low_priority_items == default_low
    assert not page.low_priority_default.isHidden() and page.low_priority_custom.isHidden()
    page.low_priority_selector.setCurrentItem('custom')
    assert config.low_priority_items == default_low
    assert page.low_priority_default.isHidden() and not page.low_priority_custom.isHidden()

    # 出售与低优先级按单品质开关，可跳档；蓝图优先联动蓝图行可用状态
    page.clean_mode.setCurrentItem('custom')
    assert config.clean_filter_groups() == DEFAULT_CLEAN_FILTER_GROUPS
    page.sale_ladders['贵重物品'].quality_clicked.emit('Z')
    page.sale_ladders['贵重物品'].quality_clicked.emit('A')
    sold = {name: step.qualities for step in config.clean_steps for name in step.types}
    assert sold['贵重物品'] == ('C', 'B', 'S', 'Z')

    config.low_priority_items = {'材料': ()}
    page.low_priority_ladders['材料'].quality_clicked.emit('S')
    page.low_priority_ladders['材料'].quality_clicked.emit('C')
    assert config.low_priority_items == {'材料': ('C', 'S')}
    assert '材料 C、S' in page.pickup_section.summary.toolTip()
    config.low_priority_items = {'材料': ('C', 'S'), '蓝图': ('C', 'B')}
    page.init_config()
    app.processEvents()
    app.processEvents()
    assert '蓝图 B 及以下' not in page.pickup_section.summary.toolTip()
    assert not page.low_priority_ladders['蓝图'].isEnabled()
    page.blueprint_priority.setChecked(False)
    app.processEvents()
    assert config.blueprint_priority is False and page.low_priority_ladders['蓝图'].isEnabled()
    assert '蓝图 B 及以下' in page.pickup_section.summary.toolTip()

    # 清空自定义后重开设置页仍保留自定义，入口摘要标出异常，切默认再切回不覆盖空列表
    config2 = BagelConfig(0, 'test_group_2')
    config2.clean_mode = 'custom'
    config2.low_priority_items = {'材料': ('C',)}
    app, page2 = _open_settings(empty_work_dir, config2)
    assert 'clean_steps' not in config2.data and 'low_priority_mode' not in config2.data
    page2.low_priority_ladders['材料'].quality_clicked.emit('C')
    page2.clean_mode.setCurrentItem('default')
    page2.clean_mode.setCurrentItem('custom')
    assert config2.clean_filter_groups() == DEFAULT_CLEAN_FILTER_GROUPS
    config2.clean_steps = []
    config2.mode = 'keycard'
    app, page2 = _open_settings(empty_work_dir, config2)
    assert config2.low_priority_items == {} and page2.low_priority_selector.currentRouteKey() == 'custom'
    assert config2.clean_steps == []
    assert not page2.is_advanced_page()
    assert '卖什么' in page2.advanced_entry.summary._full_text
    page2._open_advanced_page()
    assert page2.is_advanced_page() and not page2.sale_validation.isHidden()
    page2.clean_mode.setCurrentItem('default')
    page2.clean_mode.setCurrentItem('custom')
    assert config2.clean_steps == []

    # 切到包含门禁卡与其他高品蓝图的自定义方案，校验提示文案
    config2.clean_steps = [BagelCleanStep(('门禁卡', '其他'), ('S', 'Z'))]
    page2.on_interface_shown()
    app.processEvents()
    app.processEvents()
    warning = page2.sale_warning.text()
    assert '门禁卡' not in warning and '「其他」' in warning and '金色和红色蓝图' in warning


def test_advanced_settings_subpage_navigation(empty_work_dir: Path) -> None:
    """高级设置走二级页面入口，三组内容默认展开；两页独立保留滚动位置。"""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QVBoxLayout, QWidget

    from bagel.config import STRATEGY_DEFAULTS, BagelConfig

    config = BagelConfig(0, 'test_group_nav')
    config.max_consecutive_failures = 8
    app, page = _open_settings(empty_work_dir, config)
    host = QWidget()
    host.resize(960, 560)
    layout = QVBoxLayout(host)
    layout.addWidget(page)
    host.show()
    app.processEvents()

    assert not page.is_advanced_page()

    # 点击入口卡上的「全部恢复默认」不应跳入二级页面
    entry_reset = next(btn for btn, _keys in page._reset_buttons if btn.parent() is page.advanced_entry)
    assert not entry_reset.isHidden()
    QTest.mouseClick(entry_reset, Qt.MouseButton.LeftButton)
    app.processEvents()
    app.processEvents()
    assert not page.is_advanced_page()
    assert config.max_consecutive_failures == STRATEGY_DEFAULTS['max_consecutive_failures']

    main_scroll = page.main_scroll.verticalScrollBar()
    main_scroll.setValue(main_scroll.maximum())
    main_position = main_scroll.value()
    assert main_position > 0

    # 按下后拖出卡片取消点击，右键同样不能进入。
    outside = QPoint(-10, 28)
    QTest.mousePress(page.advanced_entry, Qt.MouseButton.LeftButton, pos=QPoint(40, 28))
    QTest.mouseMove(page.advanced_entry, outside)
    QTest.mouseRelease(page.advanced_entry, Qt.MouseButton.LeftButton, pos=outside)
    assert not page.is_advanced_page()
    QTest.mouseClick(page.advanced_entry, Qt.MouseButton.RightButton, pos=QPoint(40, 28))
    app.processEvents()
    assert not page.is_advanced_page()

    QTest.mouseClick(page.advanced_entry, Qt.MouseButton.LeftButton, pos=QPoint(40, 28))
    QTest.qWait(220)
    assert page.is_advanced_page()
    assert page.blueprint_priority.isVisible()
    assert page.sell_interval.isVisible()
    assert page.failure_count.isVisible()

    # 二级页内刷新配置仍停留在二级页
    page.init_config()
    app.processEvents()
    assert page.is_advanced_page()

    # 在同一次设置会话内往返时保留滚动位置，避免修改页尾选项时反复从头查找。
    scroll = page.advanced_scroll.verticalScrollBar()
    scroll.setValue(scroll.maximum())
    position = scroll.value()
    assert position > 0

    QTest.mouseClick(page.advanced_back_button, Qt.MouseButton.LeftButton)
    QTest.qWait(220)
    assert not page.is_advanced_page()
    assert main_scroll.value() == main_position

    QTest.mouseClick(page.advanced_entry, Qt.MouseButton.LeftButton, pos=QPoint(40, 28))
    QTest.qWait(220)
    assert page.is_advanced_page()
    assert scroll.value() == position
    page.sale_section.set_expanded(False)
    page.stop_section.set_expanded(False)
    assert not page.sell_interval.isVisible() and not page.failure_count.isVisible()
    QTest.mouseClick(page.advanced_back_button, Qt.MouseButton.LeftButton)
    QTest.qWait(220)
    assert not page.is_advanced_page()

    # 有阻止启动的配置时，错误定位优先于上次的滚动位置。
    config.clean_mode = 'custom'
    config.clean_steps = []
    page.init_config()
    app.processEvents()
    app.processEvents()
    scroll.setValue(0)
    page._open_advanced_page()
    QTest.qWait(220)
    assert page.is_advanced_page()
    assert page.sell_interval.isVisible() and not page.failure_count.isVisible()
    viewport = page.advanced_scroll.viewport()
    message = page.sale_validation
    assert message.isVisible()
    assert viewport.rect().contains(message.rect().translated(message.mapTo(viewport, QPoint())))

    host.close()


def test_pop_during_advanced_transition(empty_work_dir: Path) -> None:
    """宿主在入场动画结束前弹出设置页，旧动画不能把再次打开的页面切回高级设置。"""
    from one_dragon_qt.widgets.base_interface import BaseInterface
    from one_dragon_qt.widgets.page_stack_wrapper import PageStackWrapper
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from bagel.config import BagelConfig

    _, page = _open_settings(empty_work_dir, BagelConfig(0, 'test_group_pop'))
    host = PageStackWrapper(BaseInterface('test', '测试', ''))
    host.resize(960, 560)
    host.show()
    host.push_setting('贝果计划', page)
    QTest.qWait(230)
    page.main_scroll.ensureWidgetVisible(page.advanced_entry)
    QTest.mouseClick(page.advanced_entry, Qt.MouseButton.LeftButton)
    assert page.is_advanced_page()
    page.stop_section.set_expanded(False)
    host.reset_to_root()
    assert not page.is_advanced_page()

    host.push_setting('贝果计划', page)
    QTest.qWait(250)
    assert not page.is_advanced_page()
    assert page.stop_section.is_expanded()
    assert page.main_scroll.verticalScrollBar().value() == 0
    host.reset_to_root()
    host.close()


def test_advanced_sections_keep_state_and_refresh_summary(empty_work_dir: Path) -> None:
    """收起与恢复默认互不触发，往返保留分组状态，关闭自动出售后不再显示旧间隔。"""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from bagel.config import STRATEGY_DEFAULTS, BagelConfig

    config = BagelConfig(0, 'test_group_sections')
    config.max_consecutive_failures = 8
    app, page = _open_settings(empty_work_dir, config)
    page._open_advanced_page()
    page.resize(720, 640)
    page.show()
    app.processEvents()
    stop = page.stop_section
    sale = page.sale_section
    QTest.mouseClick(stop.header, Qt.MouseButton.LeftButton, pos=QPoint(20, 18))
    assert not page.failure_count.isVisible() and stop.summary.isVisible()
    assert '8 次' in stop.summary.text() and '已修改' in stop.pill.text()
    assert page.blueprint_priority.isVisible() and page.sell_interval.isVisible()

    reset = next(button for button, keys in page._reset_buttons if keys == ('max_consecutive_failures',))
    QTest.mouseClick(reset, Qt.MouseButton.LeftButton)
    app.processEvents()
    app.processEvents()
    assert stop.summary.isVisible() and '默认' in stop.pill.text()
    assert f"{STRATEGY_DEFAULTS['max_consecutive_failures']} 次" in stop.summary.text()

    QTest.mouseClick(sale.header, Qt.MouseButton.LeftButton, pos=QPoint(sale.header.width() - 16, 18))
    assert not page.sell_interval.isVisible()
    page.hide()
    page._close_advanced_page()
    page.auto_clean_switch.setChecked(False)
    page._open_advanced_page()
    page.show()
    app.processEvents()
    assert stop.summary.isVisible() and sale.summary.isVisible()
    assert '不出售' in sale.summary.text()
    sale.header.click()
    assert page.sale_disabled_card.isVisible() and not page.sell_interval.isVisible()

    # 高级页保持打开时重新加载配置，只有出现阻止启动的错误才自动展开。
    sale.header.click()
    config.auto_clean_warehouse = True
    config.clean_mode = 'custom'
    config.clean_steps = []
    page.init_config()
    for _ in range(3):
        app.processEvents()
    assert page.sale_validation.isVisible() and stop.summary.isVisible()
    page.close()


def test_reset_buttons_restore_defaults(empty_work_dir: Path) -> None:
    """「恢复默认」只在有改动时显示；分组按钮只改回本组，自定义内容保留。"""
    from bagel.config import STRATEGY_DEFAULTS, BagelConfig

    config = BagelConfig(0, 'test_group')
    config.max_consecutive_failures = 10
    config.sell_interval = 3
    config.low_priority_mode = 'custom'
    config.low_priority_items = {'材料': ('C', 'B')}
    app, page = _open_settings(empty_work_dir, config)

    visible = {keys: not button.isHidden() for button, keys in page._reset_buttons}
    assert all(visible.values())
    page._reset_keys(('max_consecutive_failures',))
    app.processEvents()
    app.processEvents()
    assert config.max_consecutive_failures == STRATEGY_DEFAULTS['max_consecutive_failures']
    assert config.sell_interval == 3 and config.low_priority_mode == 'custom'
    assert page.failure_count.value() == STRATEGY_DEFAULTS['max_consecutive_failures']
    stop_button = next(button for button, keys in page._reset_buttons if keys == ('max_consecutive_failures',))
    assert stop_button.isHidden()

    page._reset_keys(('low_priority_mode',))
    assert config.low_priority_mode == 'default' and config.low_priority_items == {'材料': ('C', 'B')}
