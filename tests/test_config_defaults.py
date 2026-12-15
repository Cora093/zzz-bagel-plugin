"""设置页「默认 / 已修改」标签依赖的默认值表、按地图调查入口、二级高级设置页与仅卖本局新物品配置测试。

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
    """默认/自定义方案切换、七类单品质勾选、蓝图优先联动、清空后重开保留自定义与开房卡出售提示。"""
    from bagel.config import BagelConfig
    from bagel.defs import DEFAULT_SELL_ITEMS, SELL_TYPES

    default_low = {'装备': ('C', 'B', 'A'), '战术道具': ('C', 'B', 'A'), '材料': ('C', 'B', 'A')}
    config = BagelConfig(0, 'test_group')
    app, page = _open_settings(empty_work_dir, config)

    # 默认方案显示默认名单，首次切自定义从默认名单起步
    assert config.active_low_priority_items == default_low
    assert not page.low_priority_default.isHidden() and page.low_priority_custom.isHidden()
    page.low_priority_selector.setCurrentItem('custom')
    assert config.low_priority_items == default_low
    assert page.low_priority_default.isHidden() and not page.low_priority_custom.isHidden()

    # 出售与低优先级按七类单品质开关，可跳档；材料与蓝图分离
    assert tuple(page.sale_ladders.keys()) == SELL_TYPES
    page.clean_mode.setCurrentItem('custom')
    assert config.sell_items == DEFAULT_SELL_ITEMS
    page.sale_ladders['贵重物品'].quality_clicked.emit('Z')
    page.sale_ladders['贵重物品'].quality_clicked.emit('A')
    assert config.sell_items['贵重物品'] == ('C', 'B', 'S', 'Z')

    config.low_priority_items = {'材料': ()}
    page.low_priority_ladders['材料'].quality_clicked.emit('S')
    page.low_priority_ladders['材料'].quality_clicked.emit('C')
    assert config.low_priority_items == {'材料': ('C', 'S')}
    assert not page.low_priority_ladders['蓝图'].isEnabled()
    page.blueprint_priority.setChecked(False)
    app.processEvents()
    assert config.blueprint_priority is False and page.low_priority_ladders['蓝图'].isEnabled()

    # 清空自定义后重开设置页仍保留自定义，入口摘要标出异常，切默认再切回不覆盖空字典
    config2 = BagelConfig(0, 'test_group_2')
    config2.clean_mode = 'custom'
    config2.low_priority_items = {'材料': ('C',)}
    app, page2 = _open_settings(empty_work_dir, config2)
    assert 'sell_items' not in config2.data and 'low_priority_mode' not in config2.data
    page2.low_priority_ladders['材料'].quality_clicked.emit('C')
    page2.clean_mode.setCurrentItem('default')
    page2.clean_mode.setCurrentItem('custom')
    assert config2.sell_items == DEFAULT_SELL_ITEMS
    config2.sell_items = {}
    config2.mode = 'keycard'
    app, page2 = _open_settings(empty_work_dir, config2)
    assert config2.low_priority_items == {} and page2.low_priority_selector.currentRouteKey() == 'custom'
    assert config2.sell_items == {}
    assert not page2.is_advanced_page()
    assert '卖什么' in page2.advanced_entry.summary._full_text
    page2._open_advanced_page()
    assert page2.is_advanced_page() and not page2.sale_validation.isHidden()
    page2.clean_mode.setCurrentItem('default')
    page2.clean_mode.setCurrentItem('custom')
    assert config2.sell_items == {}

    # 切到包含门禁卡、蓝图与高品材料的自定义方案，校验提示文案（开房卡排除门禁卡）
    config2.sell_items = {'门禁卡': ('S', 'Z'), '蓝图': ('S', 'Z'), '材料': ('S',)}
    page2.on_interface_shown()
    app.processEvents()
    app.processEvents()
    warning = page2.sale_warning.text()
    assert '门禁卡' not in warning and '蓝图' in warning and '高品材料' in warning


def test_map_entry_cards_and_difficulty_preservation(empty_work_dir: Path) -> None:
    """四张调查入口卡按游戏选图顺序排列；切入拉力保留单图难度，切到无房间地图自动切跑刀。"""
    from bagel.config import BagelConfig
    from bagel.defs import (
        DIFFICULTY_HARD,
        DIFFICULTY_HAZARD,
        MAP_BLACKWATER,
        MAP_JANUS,
        MAP_OUTSKIRTS,
        MAP_RALLY,
        MODE_KEYCARD,
        MODE_RALLY,
        MODE_RUN,
        SELECT_PAGE_MAPS,
    )

    config = BagelConfig(0, 'test_map_entries')
    config.map_name = MAP_JANUS
    config.difficulty = DIFFICULTY_HARD
    _app, page = _open_settings(empty_work_dir, config)

    assert tuple(page.entry_cards.keys()) == SELECT_PAGE_MAPS
    assert not page.strategy_card.isHidden() and not page.difficulty_card.isHidden()
    assert page.rally_matrix.isHidden()
    assert not page.strategy_segment.items[MODE_KEYCARD].isEnabled()

    # 雅努斯(困难) -> 拉力(固定高危) -> 雅努斯：保留单图困难难度
    page._on_entry_changed(MAP_RALLY)
    assert config.mode == MODE_RALLY and config.run_difficulty == DIFFICULTY_HAZARD
    assert page.strategy_card.isHidden() and page.difficulty_card.isHidden()
    assert not page.rally_matrix.isHidden()

    page._on_entry_changed(MAP_JANUS)
    assert config.mode == MODE_RUN and config.map_name == MAP_JANUS
    assert config.difficulty == DIFFICULTY_HARD and config.run_difficulty == DIFFICULTY_HARD

    # 城郊切开房卡 -> 切到黑水（无房间）自动落回跑刀；切回城郊切开房卡后再进拉力再回城郊保留开房卡
    page._on_entry_changed(MAP_OUTSKIRTS)
    assert page.strategy_segment.items[MODE_KEYCARD].isEnabled()
    page._on_strategy_changed(MODE_KEYCARD)
    assert config.mode == MODE_KEYCARD and not page.keycard_title.isHidden()
    assert not page.difficulty_fixed.isHidden() and page.difficulty_segment.isHidden()

    page._on_entry_changed(MAP_BLACKWATER)
    assert config.map_name == MAP_BLACKWATER and config.mode == MODE_RUN
    assert page.keycard_title.isHidden()

    page._on_entry_changed(MAP_OUTSKIRTS)
    page._on_strategy_changed(MODE_KEYCARD)
    page._on_entry_changed(MAP_RALLY)
    page._on_entry_changed(MAP_OUTSKIRTS)
    assert config.mode == MODE_KEYCARD and config.map_name == MAP_OUTSKIRTS


def test_advanced_settings_subpage_navigation(empty_work_dir: Path) -> None:
    """高级设置走二级页面入口，三组内容平铺展示；返回、快捷键、重置与弹出栈行为互不干扰。"""
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QKeyEvent, QMouseEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QVBoxLayout, QWidget

    from bagel.config import STRATEGY_DEFAULTS, BagelConfig

    config = BagelConfig(0, 'test_group_nav')
    config.max_consecutive_failures = 8
    app, page = _open_settings(empty_work_dir, config)
    host = QWidget()
    host.resize(960, 720)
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

    # 右键不触发进入，左键进入二级页面且三组全部平铺可见
    QTest.mouseClick(page.advanced_entry, Qt.MouseButton.RightButton, pos=QPoint(40, 28))
    app.processEvents()
    assert not page.is_advanced_page()

    QTest.mouseClick(page.advanced_entry, Qt.MouseButton.LeftButton, pos=QPoint(40, 28))
    QTest.qWait(220)
    assert page.is_advanced_page()
    assert page.blueprint_priority.isVisible()
    assert page.clean_mode.isVisible()
    assert page.failure_count.isVisible()

    # 二级页内刷新配置仍停留在二级页
    page.init_config()
    app.processEvents()
    assert page.is_advanced_page()

    # 返回按钮、Alt+Left、鼠标侧键都能返回主设置页
    QTest.mouseClick(page.advanced_back_button, Qt.MouseButton.LeftButton)
    QTest.qWait(220)
    assert not page.is_advanced_page()

    page._open_advanced_page()
    QTest.qWait(220)
    assert page.is_advanced_page()
    app.sendEvent(page, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier))
    QTest.qWait(220)
    assert not page.is_advanced_page()

    page._open_advanced_page()
    QTest.qWait(220)
    assert page.is_advanced_page()
    app.sendEvent(
        page,
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(100, 100),
            QPointF(100, 100),
            Qt.MouseButton.BackButton,
            Qt.MouseButton.BackButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )
    QTest.qWait(220)
    assert not page.is_advanced_page()

    # 模拟宿主 PageStackWrapper 弹出设置页：脱离父控件后自动重置回主设置页
    page._open_advanced_page()
    QTest.qWait(220)
    assert page.is_advanced_page()
    layout.removeWidget(page)
    page.setParent(None)
    app.processEvents()
    assert not page.is_advanced_page()
    host.close()


def test_reset_buttons_restore_defaults(empty_work_dir: Path) -> None:
    """「恢复默认」只在有改动时显示；分组按钮只改回本组，自定义内容保留。"""
    from bagel.config import STRATEGY_DEFAULTS, BagelConfig

    config = BagelConfig(0, 'test_group')
    config.max_consecutive_failures = 10
    config.clean_mode = 'custom'
    config.sell_items = {'贵重物品': ('C', 'B')}
    config.low_priority_mode = 'custom'
    config.low_priority_items = {'材料': ('C', 'B')}
    app, page = _open_settings(empty_work_dir, config)

    visible = {keys: not button.isHidden() for button, keys in page._reset_buttons}
    assert all(visible.values())
    page._reset_keys(('max_consecutive_failures',))
    app.processEvents()
    app.processEvents()
    assert config.max_consecutive_failures == STRATEGY_DEFAULTS['max_consecutive_failures']
    assert config.clean_mode == 'custom' and config.low_priority_mode == 'custom'
    assert page.failure_count.value() == STRATEGY_DEFAULTS['max_consecutive_failures']
    stop_button = next(button for button, keys in page._reset_buttons if keys == ('max_consecutive_failures',))
    assert stop_button.isHidden()

    page._reset_keys(('clean_mode',))
    assert config.clean_mode == 'default' and config.sell_items == {'贵重物品': ('C', 'B')}
    page._reset_keys(('low_priority_mode',))
    assert config.low_priority_mode == 'default' and config.low_priority_items == {'材料': ('C', 'B')}
