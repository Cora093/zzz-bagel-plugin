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


def test_strategy_defaults_match_missing_keys(empty_work_dir: Path) -> None:
    """新配置缺全部键时，各属性读到的就是 ``STRATEGY_DEFAULTS`` 里的值。"""
    from bagel.config import STRATEGY_DEFAULTS, BagelConfig

    config = BagelConfig(0, 'test_group')
    for key, value in STRATEGY_DEFAULTS.items():
        assert getattr(config, key) == value, key


def test_blackwater_switch_from_normal(empty_work_dir: Path) -> None:
    """切到黑水后不能运行常规，切回原图仍能读取之前的难度。"""
    from bagel.config import BagelConfig

    config = BagelConfig(0, 'test_group')
    config.difficulty = '常规'
    config.map_name = '黑水基地'
    assert config.map_difficulties == ('困难', '高危')
    assert config.run_difficulty == '高危'
    with pytest.raises(ValueError):
        config.difficulty = '常规'
    config.map_name = '城郊幻境'
    assert config.run_difficulty == '常规'


def test_low_priority_mode_follows_legacy_blacklist(empty_work_dir: Path) -> None:
    """旧配置没有方案键：已存非空低优先级名单的按自定义，空的按默认；默认方案用默认名单。"""
    from bagel.config import BagelConfig

    config = BagelConfig(0, 'test_group')
    config.low_priority_items = {'材料': ('C', 'B')}
    assert config.low_priority_mode == 'custom'
    assert config.active_low_priority_items == {'材料': ('C', 'B')}
    config.low_priority_mode = 'default'
    assert config.active_low_priority_items == {'装备': ('C', 'B', 'A'), '战术道具': ('C', 'B', 'A'), '材料': ('C', 'B', 'A')}
    assert config.low_priority_items == {'材料': ('C', 'B')}


def test_low_priority_reads_legacy_ceiling(empty_work_dir: Path) -> None:
    """旧配置存品质上限：读成该档及以下；校验放行；保存后改存品质列表。"""
    from bagel.config import BagelConfig

    config = BagelConfig(0, 'test_group')
    config.update('low_priority_items', {'材料': 'A', '蓝图': 'C'})
    assert config.low_priority_items == {'材料': ('C', 'B', 'A'), '蓝图': ('C',)}
    config.low_priority_items = {'材料': ('S', 'C'), '蓝图': ()}
    assert config.get('low_priority_items') == {'材料': ['C', 'S']}


def test_blueprint_priority_overrides_low_priority(empty_work_dir: Path) -> None:
    """蓝图优先开启时，运行时的低优先级物品不含蓝图；关闭后才生效。"""
    from bagel.config import BagelConfig

    config = BagelConfig(0, 'test_group')
    config.low_priority_items = {'蓝图': ('C',), '材料': ('C',)}
    assert config.blueprint_priority is True
    assert config.active_low_priority_items == {'材料': ('C',)}
    config.blueprint_priority = False
    assert config.active_low_priority_items == {'蓝图': ('C',), '材料': ('C',)}


def test_settings_keep_custom_schemes_after_clearing(empty_work_dir: Path) -> None:
    """清空名单和出售范围后，再次打开设置页应保留自定义选择。"""
    from PySide6.QtWidgets import QApplication

    from bagel.config import BagelCleanStep, BagelConfig
    from bagel.defs import DEFAULT_CLEAN_FILTER_GROUPS
    from bagel.gui.setting_interface import BagelSettingInterface

    app = QApplication.instance() or QApplication(['bagel-test', '-platform', 'offscreen'])
    config = BagelConfig(0, 'test_group')
    config.clean_mode = 'custom'
    config.low_priority_items = {'材料': ('C',)}
    ctx = Mock()
    ctx.run_context.get_config.return_value = config
    ctx.get_plugin_data_dir.return_value = empty_work_dir / 'bagel'

    def open_settings() -> BagelSettingInterface:
        page = BagelSettingInterface(ctx)
        page.on_interface_shown()
        app.processEvents()  # 适配器先读取配置，再在下一轮事件中应用到控件。
        app.processEvents()
        return page

    page = open_settings()
    assert 'clean_steps' not in config.data
    assert 'low_priority_mode' not in config.data
    page.low_priority_ladders['材料'].quality_clicked.emit('C')
    page.clean_mode.setCurrentItem('default')
    page.clean_mode.setCurrentItem('custom')
    assert config.clean_filter_groups() == DEFAULT_CLEAN_FILTER_GROUPS
    config.clean_steps = []
    page = open_settings()
    assert config.low_priority_items == {} and page.low_priority_selector.currentRouteKey() == 'custom'
    assert config.clean_steps == []
    assert page.sale_group.isExpand and page.advanced_header.is_expanded() and not page.advanced_body.isHidden()
    page.clean_mode.setCurrentItem('default')
    page.clean_mode.setCurrentItem('custom')
    assert config.clean_steps == []

    config.mode = 'keycard'
    config.clean_steps = [BagelCleanStep(('门禁卡', '其他'), ('S', 'Z'))]
    page = open_settings()
    warning = page.sale_warning.text()
    assert '门禁卡' not in warning and '「其他」' in warning and '金色和红色蓝图' in warning


def test_reset_buttons_restore_defaults(empty_work_dir: Path) -> None:
    """「恢复默认」只在有改动时显示；分组按钮只改回本组，自定义内容保留。"""
    from PySide6.QtWidgets import QApplication

    from bagel.config import STRATEGY_DEFAULTS, BagelConfig
    from bagel.gui.setting_interface import BagelSettingInterface

    app = QApplication.instance() or QApplication(['bagel-test', '-platform', 'offscreen'])
    config = BagelConfig(0, 'test_group')
    config.max_consecutive_failures = 10
    config.sell_interval = 3
    config.low_priority_mode = 'custom'
    config.low_priority_items = {'材料': ('C', 'B')}
    ctx = Mock()
    ctx.run_context.get_config.return_value = config
    ctx.get_plugin_data_dir.return_value = empty_work_dir / 'bagel'
    page = BagelSettingInterface(ctx)
    page.on_interface_shown()
    app.processEvents()
    app.processEvents()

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


def test_quality_buttons_toggle_each_quality(empty_work_dir: Path) -> None:
    """出售和低优先级物品都按单个品质选中或取消，可以跳过中间某档；蓝图优先开启时蓝图一行不可选。"""
    from PySide6.QtWidgets import QApplication

    from bagel.config import BagelConfig
    from bagel.gui.setting_interface import BagelSettingInterface

    app = QApplication.instance() or QApplication(['bagel-test', '-platform', 'offscreen'])
    config = BagelConfig(0, 'test_group')
    config.clean_mode = 'custom'
    ctx = Mock()
    ctx.run_context.get_config.return_value = config
    ctx.get_plugin_data_dir.return_value = empty_work_dir / 'bagel'
    page = BagelSettingInterface(ctx)
    page.on_interface_shown()
    app.processEvents()
    app.processEvents()

    page.clean_mode.setCurrentItem('default')
    page.clean_mode.setCurrentItem('custom')
    page.sale_ladders['贵重物品'].quality_clicked.emit('Z')
    page.sale_ladders['贵重物品'].quality_clicked.emit('A')
    sold = {name: step.qualities for step in config.clean_steps for name in step.types}
    assert sold['贵重物品'] == ('C', 'B', 'S', 'Z')

    page.low_priority_ladders['材料'].quality_clicked.emit('S')
    page.low_priority_ladders['材料'].quality_clicked.emit('C')
    assert config.low_priority_items == {'材料': ('C', 'S')}
    assert not page.low_priority_ladders['蓝图'].isEnabled()
    page.blueprint_priority.setChecked(False)
    app.processEvents()
    assert config.blueprint_priority is False and page.low_priority_ladders['蓝图'].isEnabled()


def test_low_priority_default_scheme(empty_work_dir: Path) -> None:
    """默认方案显示默认名单；首次切到自定义时从默认名单开始。"""
    from PySide6.QtWidgets import QApplication

    from bagel.config import BagelConfig
    from bagel.gui.setting_interface import BagelSettingInterface

    app = QApplication.instance() or QApplication(['bagel-test', '-platform', 'offscreen'])
    config = BagelConfig(0, 'test_group')
    ctx = Mock()
    ctx.run_context.get_config.return_value = config
    ctx.get_plugin_data_dir.return_value = empty_work_dir / 'bagel'
    page = BagelSettingInterface(ctx)
    page.on_interface_shown()
    app.processEvents()
    app.processEvents()

    default = {'装备': ('C', 'B', 'A'), '战术道具': ('C', 'B', 'A'), '材料': ('C', 'B', 'A')}
    assert config.active_low_priority_items == default
    assert not page.low_priority_default.isHidden() and page.low_priority_custom.isHidden()
    page.low_priority_selector.setCurrentItem('custom')
    assert config.low_priority_items == default
    assert page.low_priority_default.isHidden() and not page.low_priority_custom.isHidden()
