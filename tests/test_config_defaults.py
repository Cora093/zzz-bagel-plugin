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


def test_store_blacklist_mode_follows_legacy_blacklist(empty_work_dir: Path) -> None:
    """旧配置没有方案键：已存非空黑名单的按自定义，空的按默认；默认方案下不生效。"""
    from bagel.config import BagelConfig

    config = BagelConfig(0, 'test_group')
    config.store_blacklist = {'材料': 'B'}
    assert config.store_blacklist_mode == 'custom'
    assert config.active_store_blacklist == {'材料': 'B'}
    config.store_blacklist_mode = 'default'
    assert config.active_store_blacklist == {}
    assert config.store_blacklist == {'材料': 'B'}


def test_settings_keep_custom_schemes_after_clearing(empty_work_dir: Path) -> None:
    """清空名单和出售范围后，再次打开设置页应保留自定义选择。"""
    from PySide6.QtWidgets import QApplication

    from bagel.config import BagelCleanStep, BagelConfig
    from bagel.defs import DEFAULT_CLEAN_FILTER_GROUPS
    from bagel.gui.setting_interface import BagelSettingInterface

    app = QApplication.instance() or QApplication(['bagel-test', '-platform', 'offscreen'])
    config = BagelConfig(0, 'test_group')
    config.clean_mode = 'custom'
    config.store_blacklist = {'材料': 'C'}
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
    assert 'store_blacklist_mode' not in config.data
    page.blacklist_ladders['材料'].quality_clicked.emit('C')
    page.clean_mode.setCurrentItem('default')
    page.clean_mode.setCurrentItem('custom')
    assert config.clean_filter_groups() == DEFAULT_CLEAN_FILTER_GROUPS
    config.clean_steps = []
    page = open_settings()
    assert config.store_blacklist == {} and page.blacklist_mode.currentRouteKey() == 'custom'
    assert config.clean_steps == []
    assert page.sale_group.isExpand
    page.clean_mode.setCurrentItem('default')
    page.clean_mode.setCurrentItem('custom')
    assert config.clean_steps == []

    config.mode = 'keycard'
    config.clean_steps = [BagelCleanStep(('门禁卡', '其他'), ('S', 'Z'))]
    page = open_settings()
    warning = page.sale_warning.text()
    assert '门禁卡' not in warning and '「其他」' in warning and '金色和红色蓝图' in warning
