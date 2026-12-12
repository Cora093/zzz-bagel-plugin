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
    assert not page.low_priority_ladders['蓝图'].isEnabled()
    page.blueprint_priority.setChecked(False)
    app.processEvents()
    assert config.blueprint_priority is False and page.low_priority_ladders['蓝图'].isEnabled()

    # 清空自定义后重开设置页仍保留自定义，且高级区域展开、切默认再切回不覆盖空列表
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
    assert page2.sale_group.isExpand and page2.advanced_header.is_expanded() and not page2.advanced_body.isHidden()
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


def test_auction_card_priority_config_and_ui(empty_work_dir: Path) -> None:
    """竞拍金卡优先级调整默认关闭，校验拒绝非法值；设置页切换即时保存并计入已修改与恢复默认。"""
    from bagel.config import STRATEGY_DEFAULTS, BagelConfig
    from bagel.defs import (
        AUCTION_CARD_OFF,
        AUCTION_CARD_PURPLE_MATERIAL,
        AUCTION_CARD_SKIP,
    )

    config = BagelConfig(0, 'test_group_auction')
    assert config.auction_card_priority == AUCTION_CARD_OFF
    config.validate()

    config.update('auction_card_priority', 'bad_mode')
    with pytest.raises(ValueError, match='auction_card_priority'):
        config.validate()
    config.auction_card_priority = AUCTION_CARD_OFF

    app, page = _open_settings(empty_work_dir, config)
    assert page.auction_card_selector.currentRouteKey() == AUCTION_CARD_OFF

    page.auction_card_selector.setCurrentItem(AUCTION_CARD_PURPLE_MATERIAL)
    app.processEvents()
    assert config.auction_card_priority == AUCTION_CARD_PURPLE_MATERIAL
    assert '与紫色材料相同优先级' in page.pickup_group.card.contentLabel.text()
    assert '已修改 1' in page.pickup_pill.text()

    page.auction_card_selector.setCurrentItem(AUCTION_CARD_SKIP)
    app.processEvents()
    assert config.auction_card_priority == AUCTION_CARD_SKIP
    assert '空位' in page.auction_card_card.contentLabel.text()

    page._reset_keys(('auction_card_priority',))
    app.processEvents()
    app.processEvents()
    assert config.auction_card_priority == STRATEGY_DEFAULTS['auction_card_priority']
    assert page.auction_card_selector.currentRouteKey() == AUCTION_CARD_OFF
