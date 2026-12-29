"""设置页「默认 / 已修改」标签依赖的默认值表，必须与配置缺项时读到的值一致。

运行：`PYTHONPATH=<主仓>/src uv run pytest <本仓库>/tests/`。
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

pytestmark = pytest.mark.usefixtures('readonly_routes')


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


@pytest.mark.usefixtures('controls_only')
def test_legacy_clean_steps_expand_other(
    open_settings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧「其他」按原品质拆分，已保存的本局范围和仓库范围互不影响。"""
    from bagel.config import BagelCleanStep, BagelConfig
    from bagel.defs import DEFAULT_SELL_ITEMS

    config = BagelConfig(0, 'test_legacy_other')
    assert config.active_sell_items == DEFAULT_SELL_ITEMS
    assert config.active_sell_items['材料'] == ('C', 'B', 'A', 'S')
    assert '蓝图' not in config.active_sell_items

    config.clean_mode = 'custom'
    config.clean_steps = [
        BagelCleanStep(('贵重物品', '其他'), ('C', 'B', 'A')),
    ]
    assert config.sell_items == {
        '贵重物品': ('C', 'B', 'A'), '材料': ('C', 'B', 'A'), '蓝图': ('C', 'B', 'A'),
    }
    config.validate()

    # 仅勾选「其他」也能启动。跨步骤合并已选品质，数据存盘只继承 S、Z。
    config_only_other = BagelConfig(0, 'test_legacy_only_other')
    config_only_other.clean_mode = 'custom'
    config_only_other.clean_steps = [
        BagelCleanStep(('其他',), ('Z', 'B')),
        BagelCleanStep(('其他',), ('B', 'S')),
    ]
    expected = {'材料': ('B', 'S', 'Z'), '蓝图': ('B', 'S', 'Z'), '数据存盘': ('S', 'Z')}
    assert config_only_other.active_sell_items == expected
    config_only_other.validate()

    # 打开旧配置不写回，低品质蓝图不提醒。
    _app, page_mixed = open_settings(config)
    assert 'sell_items' not in config.data
    assert page_mixed.sale_validation.isHidden()
    assert not page_mixed.sale_warning.text()

    _app, page_only = open_settings(config_only_other)
    assert 'sell_items' not in config_only_other.data
    assert page_only.sale_validation.isHidden()
    assert '数据存盘' in page_only.sale_warning.text()

    # 先修改仓库范围，也不能扩大从旧配置继承的本局范围。
    from bagel.gui import setting_interface

    monkeypatch.setattr(setting_interface.MessageBox, 'exec', lambda _self: 1)
    page_only.sell_mode_selector.setCurrentItem('warehouse')
    page_only.warehouse_sale_ladders['其他'].quality_clicked.emit('A')
    page_only.sell_mode_selector.setCurrentItem('safe')
    assert config_only_other.sell_items == expected
    assert page_only.sale_validation.isHidden()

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


@pytest.mark.parametrize('mode', ['safe', 'warehouse'])
@pytest.mark.usefixtures('controls_only')
def test_start_check_sale_warnings(open_settings, mode: str) -> None:
    """启动检查按实际出售的 S、Z 品质提醒，门禁卡受保护时不提醒。"""
    from bagel.config import BagelCleanStep, BagelConfig
    from bagel.gui.setting_interface import BodyLabel

    config = BagelConfig(0, 'sale_warnings')
    config.sell_mode = mode
    config.clean_mode = 'custom'
    config.clean_steps = [BagelCleanStep(('其他',), ('C', 'B', 'A'))]
    app, page = open_settings(config)

    def reminders() -> list[str]:
        texts = [row.findChild(BodyLabel).text() for row in page.start_check._rows]
        return [text for text in texts if text.startswith('自动出售')]

    assert not reminders()
    if mode == 'safe':
        ladders = page.sale_ladders
        ladders['蓝图'].quality_clicked.emit('S')
        assert '蓝图（S）' in reminders()[0] and '数据存盘' not in reminders()[0]
        ladders['数据存盘'].quality_clicked.emit('S')
    else:
        ladders = page.warehouse_sale_ladders
        ladders['其他'].quality_clicked.emit('S')
    ladders['门禁卡'].quality_clicked.emit('S')
    ladders['门禁卡'].quality_clicked.emit('Z')
    warning, = reminders()
    assert '蓝图（S）、数据存盘（S）、门禁卡（S、Z）' in warning
    assert ('含仓库旧库存' in warning) == (mode == 'warehouse')
    assert '材料' not in warning
    ladders['门禁卡'].quality_clicked.emit('S')
    assert '门禁卡（Z）' in reminders()[0]

    config.mode = 'keycard'
    page.on_interface_shown()
    app.processEvents()
    app.processEvents()
    warning, = reminders()
    assert '门禁卡' not in warning and '蓝图（S）、数据存盘（S）' in warning
    page.auto_clean_switch.setChecked(False)
    assert not reminders()


@pytest.mark.usefixtures('controls_only')
def test_safe_sell_disk_and_keycard_qualities(open_settings) -> None:
    """数据存盘和门禁卡只继承 S/Z，开房卡仍能保护门禁卡。"""
    from PySide6.QtWidgets import QPushButton

    from bagel.config import BagelCleanStep, BagelConfig

    config = BagelConfig(0, 'test_sell_disk')
    config.clean_mode = 'custom'
    config.clean_steps = [BagelCleanStep(('门禁卡', '其他'), ('C', 'B', 'A', 'S'))]
    inherited = {'材料': ('C', 'B', 'A', 'S'), '蓝图': ('C', 'B', 'A', 'S')}
    assert config.sell_items == {**inherited, '门禁卡': ('S',), '数据存盘': ('S',)}
    config.update('low_priority_items', {'门禁卡': 'S'})
    assert config.active_low_priority_items == {'门禁卡': ('S',)}
    _app, page = open_settings(config)
    for ladders in (page.low_priority_ladders, page.warehouse_sale_ladders):
        buttons = ladders['门禁卡'].findChildren(QPushButton, 'ladderButton')
        assert [button.text() for button in buttons] == ['S', 'Z']
    for name in ('门禁卡', '数据存盘'):
        buttons = page.sale_ladders[name].findChildren(QPushButton, 'ladderButton')
        assert [button.text() for button in buttons] == ['S', 'Z']
        buttons[1].click()
        with pytest.raises(ValueError, match='品质'):
            config.sell_items = {name: ('A',)}
    assert config.active_sell_items == {**inherited, '门禁卡': ('S', 'Z'), '数据存盘': ('S', 'Z')}
    assert '数据存盘' in page.sale_warning.text()
    config.mode = 'keycard'
    assert config.active_sell_items == {**inherited, '数据存盘': ('S', 'Z')}
    assert config.clean_steps[0].qualities == ('C', 'B', 'A', 'S')
    config.mode = 'run'
    config.update('sell_items', {'门禁卡': ['A', 'S']})
    config.validate()
    assert config.active_sell_items == {'门禁卡': ('S',)}
    config.update('sell_items', {'门禁卡': ['A']})
    with pytest.raises(ValueError, match='还没选'):
        config.validate()


@pytest.mark.usefixtures('controls_only')
def test_legacy_warehouse_keycard_scope(open_settings) -> None:
    from bagel.config import BagelCleanStep, BagelConfig

    config = BagelConfig(0, 'legacy_warehouse')
    config.sell_mode = 'warehouse'
    config.auto_clean_warehouse = True
    config.clean_mode = 'custom'
    legacy = BagelCleanStep(('门禁卡',), ('C', 'B', 'A'))
    config.clean_steps = [legacy]
    _app, page = open_settings(config)
    assert not page.warehouse_sale_steps_hint.text()
    assert '还没选' in page.warehouse_sale_validation.text()
    assert config.clean_filter_groups() == ()
    with pytest.raises(ValueError, match='还没选'):
        config.validate()
    page.close()

    config.clean_steps = [legacy, BagelCleanStep(('其他', '门禁卡'), ('A', 'S'))]
    config.validate()
    assert config.clean_filter_groups() == (
        ('筛选-门禁卡', '筛选-S'),
        ('筛选-其他', '筛选-A', '筛选-S'),
    )
    config.mode = 'keycard'
    assert config.keycard_skipped_steps() == []
    assert config.clean_filter_groups() == (('筛选-其他', '筛选-A', '筛选-S'),)


def test_low_priority_omits_filtered_empty_types(empty_work_dir: Path) -> None:
    from bagel.config import BagelConfig

    config = BagelConfig(0, 'legacy_low_priority')
    config.low_priority_items = {'门禁卡': ('C', 'B'), '材料': ('A',)}
    assert config.data['low_priority_items'] == {'材料': ['A']}
    config.low_priority_items = {'门禁卡': ('A', 'S')}
    assert config.data['low_priority_items'] == {'门禁卡': ['S']}


@pytest.mark.usefixtures('controls_only')
def test_feedback_requires_confirmation(open_settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """两个反馈入口都要先确认，防止超链接控件自行跳转或重复打开浏览器。"""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices

    from bagel import usage
    from bagel.config import BagelConfig
    from bagel.gui import setting_interface as ui

    open_url = Mock()
    monkeypatch.setattr(QDesktopServices, 'openUrl', open_url)
    confirm = Mock(side_effect=[0, 1, 0, 1])
    monkeypatch.setattr(ui.MessageBox, 'exec', confirm)
    _app, page = open_settings(BagelConfig(0, 'feedback'))
    button = next(b for b in page.findChildren(ui.HyperlinkButton) if b.text() == '反馈与建议')
    help_dialog = ui._UsageDialog(page)
    link = next(label for label in help_dialog.findChildren(ui.BodyLabel) if usage.ISSUES_URL in label.text())
    assert not link.openExternalLinks()
    for activate in (button.click, lambda: link.linkActivated.emit(usage.ISSUES_URL)):
        activate()
        open_url.assert_not_called()
        activate()
        open_url.assert_called_once_with(QUrl(usage.ISSUES_URL))
        open_url.reset_mock()
    assert confirm.call_count == 4


@pytest.mark.usefixtures('controls_only')
def test_settings_schemes_toggles_and_clear_persistence(open_settings) -> None:
    """默认/自定义方案切换、单品质勾选、蓝图优先联动、清空后重开保留自定义与开房卡出售提示。"""
    from bagel.config import BagelConfig
    from bagel.defs import DEFAULT_SELL_ITEMS

    default_low = {'装备': ('C', 'B', 'A'), '战术道具': ('C', 'B', 'A'), '材料': ('C', 'B', 'A')}
    config = BagelConfig(0, 'test_group')
    app, page = open_settings(config)

    # 默认方案显示默认名单，首次切自定义从默认名单起步
    assert config.active_low_priority_items == default_low
    assert not page.low_priority_default.isHidden() and page.low_priority_custom.isHidden()
    page.low_priority_selector.setCurrentItem('custom')
    assert config.low_priority_items == default_low
    assert page.low_priority_default.isHidden() and not page.low_priority_custom.isHidden()

    # 出售和低优先级物品独立选择品质，可跳档；材料与蓝图分离
    common_order = ('贵重物品', '战术棱镜', '装备', '战术道具', '材料', '蓝图', '门禁卡')
    assert tuple(page.low_priority_ladders) == common_order
    assert tuple(page.sale_ladders) == (*common_order, '数据存盘')
    page.clean_mode.setCurrentItem('custom')
    assert config.sell_items == DEFAULT_SELL_ITEMS
    assert page.sale_warning.isHidden() and not page.sale_warning.text()
    page.sale_ladders['材料'].quality_clicked.emit('Z')
    assert '红色（Z）' in page.sale_warning.text() and page.sale_warning.text().count('材料') == 1
    page.sale_ladders['贵重物品'].quality_clicked.emit('Z')
    page.sale_ladders['贵重物品'].quality_clicked.emit('A')
    assert config.sell_items['贵重物品'] == ('C', 'B', 'S', 'Z')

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

    # 清空自定义后重开设置页仍保留自定义，入口摘要标出异常，切默认再切回不覆盖空字典
    config2 = BagelConfig(0, 'test_group_2')
    config2.clean_mode = 'custom'
    config2.low_priority_items = {'材料': ('C',)}
    app, page2 = open_settings(config2)
    assert 'sell_items' not in config2.data and 'low_priority_mode' not in config2.data
    page2.low_priority_ladders['材料'].quality_clicked.emit('C')
    page2.clean_mode.setCurrentItem('default')
    page2.clean_mode.setCurrentItem('custom')
    assert config2.sell_items == DEFAULT_SELL_ITEMS
    config2.sell_items = {}
    config2.mode = 'keycard'
    app, page2 = open_settings(config2)
    assert config2.low_priority_items == {} and page2.low_priority_selector.currentRouteKey() == 'custom'
    assert config2.sell_items == {}
    assert not page2.is_advanced_page()
    assert '卖什么' in page2.advanced_entry.summary._full_text
    page2._open_advanced_page()
    assert page2.is_advanced_page() and not page2.sale_validation.isHidden()
    page2.clean_mode.setCurrentItem('default')
    page2.clean_mode.setCurrentItem('custom')
    assert config2.sell_items == {}

    # 开房卡排除门禁卡，S 级材料在默认范围内，只有蓝图需要提示。
    config2.sell_items = {'门禁卡': ('S', 'Z'), '蓝图': ('S', 'Z'), '材料': ('S',)}
    page2.on_interface_shown()
    app.processEvents()
    app.processEvents()
    warning = page2.sale_warning.text()
    assert '门禁卡' not in warning and '蓝图' in warning and '材料' not in warning


@pytest.mark.usefixtures('controls_only')
def test_map_entry_cards_and_difficulty_preservation(open_settings) -> None:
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
    _app, page = open_settings(config)

    assert tuple(page.entry_cards.keys()) == SELECT_PAGE_MAPS
    assert not page.strategy_card.isHidden() and not page.difficulty_card.isHidden()
    assert page.rally_matrix.isHidden()
    assert not page.strategy_segment.items[MODE_KEYCARD].isEnabled()

    # 雅努斯(困难) -> 拉力(固定高危) -> 雅努斯：保留单图困难难度
    page.entry_cards[MAP_RALLY].clicked.emit()
    assert config.mode == MODE_RALLY and config.run_difficulty == DIFFICULTY_HAZARD
    assert page.strategy_card.isHidden() and page.difficulty_card.isHidden()
    assert not page.rally_matrix.isHidden()

    page._on_entry_changed(MAP_JANUS)
    assert config.mode == MODE_RUN and config.map_name == MAP_JANUS
    assert config.difficulty == DIFFICULTY_HARD and config.run_difficulty == DIFFICULTY_HARD

    # 切到城郊默认开房卡，切到无房间的地图仍用跑刀。
    page._on_entry_changed(MAP_OUTSKIRTS)
    assert page.strategy_segment.items[MODE_KEYCARD].isEnabled()
    assert config.mode == MODE_KEYCARD and not page.keycard_title.isHidden()
    assert not page.difficulty_fixed.isHidden() and page.difficulty_segment.isHidden()

    page._on_entry_changed(MAP_BLACKWATER)
    assert config.map_name == MAP_BLACKWATER and config.mode == MODE_RUN
    assert page.keycard_title.isHidden()

    page._on_entry_changed(MAP_OUTSKIRTS)
    assert config.mode == MODE_KEYCARD
    page._on_strategy_changed(MODE_RUN)
    page.init_config()
    page._on_entry_changed(MAP_OUTSKIRTS)
    assert config.mode == MODE_RUN and config.run_difficulty == DIFFICULTY_HARD
    page._on_entry_changed(MAP_RALLY)
    page._on_entry_changed(MAP_OUTSKIRTS)
    assert config.mode == MODE_KEYCARD and config.map_name == MAP_OUTSKIRTS

    page._on_entry_changed(MAP_JANUS)
    page._rooms = []
    page._on_entry_changed(MAP_OUTSKIRTS)
    assert config.mode == MODE_RUN and not page.strategy_segment.items[MODE_KEYCARD].isEnabled()


def _finish_transition(app, stack) -> None:
    """推进真实切页动画到终点，保留完成信号、布局更新和零延迟滚动。"""
    from PySide6.QtCore import QAbstractAnimation
    from PySide6.QtTest import QSignalSpy

    finished = QSignalSpy(stack.aniFinished)
    animation = stack._ani
    assert animation.state() == QAbstractAnimation.State.Running
    animation.setCurrentTime(animation.duration())
    assert finished.count() == 1
    app.processEvents()
    app.processEvents()


def test_advanced_settings_subpage_navigation(open_settings) -> None:
    """高级设置走二级页面入口，三组内容默认展开；两页独立保留滚动位置。"""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

    from bagel.config import STRATEGY_DEFAULTS, BagelConfig

    config = BagelConfig(0, 'test_group_nav')
    config.max_consecutive_failures = 8
    app, page = open_settings(config)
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
    _finish_transition(app, page._page_stack)
    assert page.is_advanced_page()
    assert page.advanced_back_button.text() == '返回主设置'
    assert page.advanced_back_button.icon().isNull()
    assert page.blueprint_priority.isVisible()
    assert page.sell_mode_selector.isVisible()
    assert page.failure_count.isVisible()

    # 两种默认范围都按物品、品质分行，常规窗口下同一行的标签不应逐个换行。
    for scope, items, qualities in (
        (page.low_priority_default, ['装备', '战术道具', '材料'], ['C', 'B', 'A']),
        (page.default_scope, ['贵重物品', '战术棱镜', '材料'], ['C', 'B', 'A', 'S']),
    ):
        tags = scope.findChildren(QLabel, 'scopeTag')
        assert [tag.text() for tag in tags] == items + qualities
        bounds = [tag.rect().translated(tag.mapTo(scope, QPoint())) for tag in tags]
        item_row, quality_row = bounds[:len(items)], bounds[len(items):]
        for row in (item_row, quality_row):
            assert max(rect.top() for rect in row) <= min(rect.bottom() for rect in row)
        assert item_row[0].left() == quality_row[0].left()
        assert max(rect.bottom() for rect in item_row) < min(rect.top() for rect in quality_row)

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
    _finish_transition(app, page._page_stack)
    assert not page.is_advanced_page()
    assert main_scroll.value() == main_position

    QTest.mouseClick(page.advanced_entry, Qt.MouseButton.LeftButton, pos=QPoint(40, 28))
    _finish_transition(app, page._page_stack)
    assert page.is_advanced_page()
    assert scroll.value() == position
    page.sale_section.set_expanded(False)
    page.stop_section.set_expanded(False)
    assert not page.sell_mode_selector.isVisible() and not page.failure_count.isVisible()
    page.advanced_back_button.setFocus()
    assert app.focusWidget() is page.advanced_back_button
    QTest.keyClick(app.focusWidget(), Qt.Key.Key_Escape)
    _finish_transition(app, page._page_stack)
    assert not page.is_advanced_page()

    # 有阻止启动的配置时，错误定位优先于上次的滚动位置。
    config.clean_mode = 'custom'
    config.clean_steps = []
    page.init_config()
    app.processEvents()
    app.processEvents()
    scroll.setValue(0)
    page._open_advanced_page()
    _finish_transition(app, page._page_stack)
    assert page.is_advanced_page()
    assert page.sell_mode_selector.isVisible() and not page.failure_count.isVisible()
    viewport = page.advanced_scroll.viewport()
    message = page.sale_validation
    assert message.isVisible()
    assert viewport.rect().contains(message.rect().translated(message.mapTo(viewport, QPoint())))

    host.close()


@pytest.mark.usefixtures('controls_only')
def test_pop_during_advanced_transition(open_settings) -> None:
    """宿主在入场动画结束前弹出设置页，旧动画不能把再次打开的页面切回高级设置。"""
    from one_dragon_qt.widgets.base_interface import BaseInterface
    from one_dragon_qt.widgets.page_stack_wrapper import PageStackWrapper
    from PySide6.QtCore import QAbstractAnimation, Qt
    from PySide6.QtTest import QTest

    from bagel.config import BagelConfig

    app, page = open_settings(BagelConfig(0, 'test_group_pop'))
    host = PageStackWrapper(BaseInterface('test', '测试', ''))
    host.resize(960, 560)
    host.show()
    host.push_setting('贝果计划', page)
    _finish_transition(app, host._page_stack)
    page.main_scroll.ensureWidgetVisible(page.advanced_entry)
    QTest.mouseClick(page.advanced_entry, Qt.MouseButton.LeftButton)
    assert page.is_advanced_page()
    entering = page._page_stack._ani
    assert entering.state() == QAbstractAnimation.State.Running
    page.stop_section.set_expanded(False)
    host.reset_to_root()
    assert entering.state() == QAbstractAnimation.State.Stopped
    assert not page.is_advanced_page()

    host.push_setting('贝果计划', page)
    _finish_transition(app, host._page_stack)
    assert not page.is_advanced_page()
    assert page.stop_section.is_expanded()
    assert page.main_scroll.verticalScrollBar().value() == 0
    host.reset_to_root()
    host.close()


@pytest.mark.usefixtures('controls_only')
def test_advanced_sections_keep_state_and_refresh_summary(open_settings) -> None:
    """收起与恢复默认互不触发，往返保留分组状态，关闭自动出售后不再显示旧间隔。"""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from bagel.config import STRATEGY_DEFAULTS, BagelConfig

    config = BagelConfig(0, 'test_group_sections')
    config.max_consecutive_failures = 8
    app, page = open_settings(config)
    page._open_advanced_page()
    page.resize(720, 640)
    page.show()
    app.processEvents()
    stop = page.stop_section
    sale = page.sale_section
    QTest.mouseClick(stop.header, Qt.MouseButton.LeftButton, pos=QPoint(20, 18))
    assert not page.failure_count.isVisible() and stop.summary.isVisible()
    assert '8 次' in stop.summary.text() and '已修改' in stop.pill.text()
    assert page.blueprint_priority.isVisible() and page.sell_mode_selector.isVisible()

    reset = next(button for button, keys in page._reset_buttons if keys == ('max_consecutive_failures',))
    QTest.mouseClick(reset, Qt.MouseButton.LeftButton)
    app.processEvents()
    app.processEvents()
    assert stop.summary.isVisible() and '默认' in stop.pill.text()
    assert f"{STRATEGY_DEFAULTS['max_consecutive_failures']} 次" in stop.summary.text()

    QTest.mouseClick(sale.header, Qt.MouseButton.LeftButton, pos=QPoint(sale.header.width() - 16, 18))
    assert not page.sell_mode_selector.isVisible()
    page.hide()
    page._close_advanced_page()
    page.auto_clean_switch.setChecked(False)
    page._open_advanced_page()
    page.show()
    app.processEvents()
    assert stop.summary.isVisible() and sale.summary.isVisible()
    assert '不出售' in sale.summary.text()
    sale.header.click()
    assert page.sale_disabled_card.isVisible() and not page.sell_mode_selector.isVisible()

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


@pytest.mark.usefixtures('controls_only')
def test_reset_buttons_restore_defaults(open_settings) -> None:
    """「恢复默认」只在有改动时显示；分组按钮只改回本组，自定义内容保留。"""
    from bagel.config import STRATEGY_DEFAULTS, BagelConfig

    config = BagelConfig(0, 'test_group')
    config.max_consecutive_failures = 10
    config.sell_mode = 'warehouse'
    config.sell_interval = 3
    config.auto_craft_disk = True
    config.low_priority_mode = 'custom'
    config.low_priority_items = {'材料': ('C', 'B')}
    app, page = open_settings(config)

    visible = {keys: not button.isHidden() for button, keys in page._reset_buttons}
    assert all(visible.values())
    page._reset_keys(('max_consecutive_failures',))
    app.processEvents()
    app.processEvents()
    assert config.max_consecutive_failures == STRATEGY_DEFAULTS['max_consecutive_failures']
    assert config.sell_interval == 3 and config.auto_craft_disk is True and config.low_priority_mode == 'custom'
    assert page.failure_count.value() == STRATEGY_DEFAULTS['max_consecutive_failures']
    stop_button = next(button for button, keys in page._reset_buttons if keys == ('max_consecutive_failures',))
    assert stop_button.isHidden()

    page._reset_keys(('low_priority_mode',))
    assert config.low_priority_mode == 'default' and config.low_priority_items == {'材料': ('C', 'B')}


@pytest.mark.parametrize('invalid_mode', ['warehosue', 1, ['safe']])
@pytest.mark.usefixtures('controls_only')
def test_settings_repairs_invalid_sell_mode(
    open_settings, monkeypatch: pytest.MonkeyPatch, invalid_mode: object,
) -> None:
    """手改非法出售方式时，打开设置页恢复默认并写回，重开后无需再次修复。"""
    from bagel.config import BagelConfig
    from bagel.defs import DEFAULT_SELL_MODE
    from bagel.gui import setting_interface

    config = BagelConfig(0, 'test_invalid_sell_mode')
    config.update('sell_mode', invalid_mode)
    with pytest.raises(ValueError, match='sell_mode'):
        config.validate()
    warning = Mock()
    monkeypatch.setattr(setting_interface.log, 'warning', warning)
    _app, page = open_settings(config)
    assert page.sell_mode_selector.currentRouteKey() == DEFAULT_SELL_MODE
    assert page.sale_interval_card.isHidden()
    saved = BagelConfig(0, 'test_invalid_sell_mode')
    assert saved.get('sell_mode') == DEFAULT_SELL_MODE
    saved.validate()
    page.init_config()
    warning.assert_called_once()
    assert '出售方式' in warning.call_args.args[0]


@pytest.mark.usefixtures('controls_only')
def test_dual_sell_mode_ui_and_validation(open_settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """新默认「仅卖本局」与保留的旧版「批量出售」可在设置页切换，各自范围互不覆盖且校验生效。"""
    from bagel.config import BagelCleanStep, BagelConfig
    from bagel.defs import DEFAULT_CLEAN_STEPS, SELL_MODE_SAFE, SELL_MODE_WAREHOUSE
    from bagel.gui import setting_interface

    config = BagelConfig(0, 'test_dual_sell')
    assert config.sell_mode == SELL_MODE_SAFE
    config.sell_interval = 3  # 仅卖本局模式下隐藏出售间隔，不应计入已修改

    app, page = open_settings(config)
    assert page.sell_mode_selector.currentRouteKey() == SELL_MODE_SAFE
    assert page.sale_interval_card.isHidden()
    assert not page.default_scope.isHidden() and page.warehouse_default_scope.isHidden()
    assert page._modified(('sell_mode', 'sell_interval', 'clean_mode')) == 0
    page._reset_keys(('sell_mode', 'sell_interval', 'clean_mode'))
    assert config.sell_interval == 3
    assert '仅卖本局' in page.sale_card.contentLabel.text()

    monkeypatch.setattr(setting_interface.MessageBox, 'exec', lambda _self: 0)
    page.sell_mode_selector.setCurrentItem(SELL_MODE_WAREHOUSE)
    app.processEvents()
    assert config.sell_mode == SELL_MODE_SAFE
    assert page.sell_mode_selector.currentRouteKey() == SELL_MODE_SAFE and page.sale_interval_card.isHidden()
    monkeypatch.setattr(setting_interface.MessageBox, 'exec', lambda _self: 1)

    # 切到批量出售（旧版）：显示出售间隔与两步默认表，并把 sell_mode + sell_interval 计入已修改
    page.sell_mode_selector.setCurrentItem(SELL_MODE_WAREHOUSE)
    app.processEvents()
    assert config.sell_mode == SELL_MODE_WAREHOUSE
    assert not page.sale_interval_card.isHidden()
    assert page.default_scope.isHidden() and not page.warehouse_default_scope.isHidden()
    assert page._modified(('sell_mode', 'sell_interval', 'clean_mode')) == 2
    assert '每入仓 3 次批量出售' in page.sale_card.contentLabel.text()

    # 批量出售切自定义：自动填入旧版默认两步，点击六类阶梯写回 clean_steps，且不污染 sell_items
    page.clean_mode.setCurrentItem('custom')
    app.processEvents()
    assert config.clean_steps == [BagelCleanStep(t, q) for t, q in DEFAULT_CLEAN_STEPS]
    assert not page.warehouse_custom_scope.isHidden() and page.custom_scope.isHidden()
    original = config.sell_items
    page.warehouse_sale_ladders['贵重物品'].quality_clicked.emit('Z')
    page.warehouse_sale_ladders['其他'].quality_clicked.emit('S')
    assert '蓝图（S）、数据存盘（S）' in page.warehouse_sale_warning.text()
    assert config.sell_items == original

    # 切回仅卖本局并编辑 sell_items，再切回批量出售仍保留原 clean_steps
    page.sell_mode_selector.setCurrentItem(SELL_MODE_SAFE)
    app.processEvents()
    page.sale_ladders['材料'].quality_clicked.emit('C')
    assert config.sell_items['材料'] == ('B', 'A', 'S')
    page.sell_mode_selector.setCurrentItem(SELL_MODE_WAREHOUSE)
    app.processEvents()
    assert any('其他' in step.types and 'S' in step.qualities for step in config.clean_steps)

    # 批量出售空步骤拦下启动校验；恢复默认弹确认后切回仅卖本局默认方案且不清空自定义内容
    config.clean_steps = []
    with pytest.raises(ValueError, match='同时选择类型和品质'):
        config.validate()
    page._reset_keys(('sell_mode', 'sell_interval', 'clean_mode'))
    app.processEvents()
    app.processEvents()
    assert config.sell_mode == SELL_MODE_SAFE and config.clean_mode == 'default' and config.sell_interval == 5
    assert config.sell_items['材料'] == ('B', 'A', 'S')


@pytest.mark.usefixtures('controls_only')
def test_account_switch_rejects_bad_rounds_and_detaches_previous_bindings(open_settings) -> None:
    from bagel.config import BagelConfig

    first = BagelConfig(0, 'sale_account')
    second = BagelConfig(1, 'sale_account')
    first.sell_mode = 'warehouse'
    first.auto_clean_warehouse = second.auto_clean_warehouse = False
    app, page = open_settings(first)
    for invalid in ('5', True, -1, 1001):
        # 上一账号的异步读数仍在队列中时切换。
        page.ctx.run_context.get_config.return_value = first
        page.init_config()
        second.update('max_success_rounds', invalid)
        page.ctx.run_context.get_config.return_value = second
        page.init_config()
        app.processEvents()
        app.processEvents()
        assert not page._config_loaded and not page._config_error.isHidden()
        assert not page.auto_clean_switch.isEnabled() and page.auto_clean_switch.adapter is None
        page.auto_clean_switch.setChecked(True)
        assert not first.auto_clean_warehouse and not second.auto_clean_warehouse
        assert second.max_success_rounds == invalid
        page.auto_clean_switch.setChecked(False)

    second.max_success_rounds = 5
    page.init_config()
    app.processEvents()
    app.processEvents()
    assert page._config_error.isHidden() and page.auto_clean_switch.isEnabled()
    assert page.success_count.value() == 5
    page.auto_clean_switch.setChecked(True)
    assert not first.auto_clean_warehouse and second.auto_clean_warehouse
    page.close()


@pytest.mark.usefixtures('controls_only')
def test_incomplete_legacy_scope_rejected_until_saved_independently(open_settings) -> None:
    from bagel.config import BagelCleanStep, BagelConfig
    from bagel.gui.setting_interface import BodyLabel

    config = BagelConfig(0, 'incomplete_sale')
    config.clean_mode = 'custom'
    config.clean_steps = [BagelCleanStep(('其他',), ('A',)), BagelCleanStep(('装备',), ())]
    config.auto_clean_warehouse = False
    config.validate()
    _app, page = open_settings(config)
    assert not page._sale_error
    page.auto_clean_switch.setChecked(True)
    assert page._sale_error and '不完整' in page.sale_validation.text()
    assert any('不完整' in row.findChild(BodyLabel).text() for row in page.start_check._rows)
    with pytest.raises(ValueError, match='每一步'):
        config.validate()
    page.sale_ladders['材料'].quality_clicked.emit('B')
    assert not page._sale_error and not page.sale_validation.text()
    config.validate()
    assert config.clean_steps[1].qualities == ()
    page.close()


@pytest.mark.usefixtures('controls_only')
def test_warehouse_step_hint_respects_saved_boundaries_and_keycard_protection(open_settings) -> None:
    from bagel.config import BagelCleanStep, BagelConfig

    config = BagelConfig(0, 'sale_steps')
    config.sell_mode = 'warehouse'
    config.clean_mode = 'custom'
    config.clean_steps = [BagelCleanStep(('其他',), (quality,)) for quality in ('A', 'S')]
    app, page = open_settings(config)
    assert len(config.clean_filter_groups()) == 2 and '2 步' in page.warehouse_sale_steps_hint.text()
    config.mode = 'keycard'
    config.clean_steps = [BagelCleanStep(('门禁卡',), ('S',))]
    page.init_config()
    app.processEvents()
    app.processEvents()
    assert config.clean_filter_groups() == ()
    assert '没有可执行' in page.warehouse_sale_steps_hint.text()
    assert not page._sale_error
    page.close()


@pytest.mark.usefixtures('controls_only')
def test_auto_craft_disk_config_upgrade_and_ui(open_settings) -> None:
    """自动合成高速迷宫存盘开关默认值、老配置升级兼容、独立可见性、摘要联动与冲突提醒。"""
    from bagel import usage
    from bagel.config import STRATEGY_DEFAULTS, BagelCleanStep, BagelConfig
    from bagel.gui.setting_interface import BodyLabel

    # 1. 缺项与含旧字段 craft_disk_interval 的旧配置均默认保持关闭
    legacy = BagelConfig(0, 'test_legacy_craft')
    legacy.update('craft_disk_interval', 2)
    assert legacy.auto_craft_disk is False == STRATEGY_DEFAULTS['auto_craft_disk']
    legacy.validate()

    for enabled in (True, False):
        legacy.update('auto_craft_disk', enabled)
        assert BagelConfig(0, 'test_legacy_craft').auto_craft_disk is enabled

    for bad in (1, 0, 'true'):
        with pytest.raises(ValueError, match='auto_craft_disk'):
            legacy.auto_craft_disk = bad  # type: ignore[assignment]
        legacy.update('auto_craft_disk', bad)
        with pytest.raises(ValueError, match='auto_craft_disk'):
            legacy.validate()
    legacy.auto_craft_disk = False
    legacy.validate()

    # 2. UI 独立可见性、胶囊/摘要/恢复默认联动
    config = BagelConfig(0, 'test_craft_ui')
    app, page = open_settings(config)

    def check_texts() -> list[str]:
        return [row.findChild(BodyLabel).text() for row in page.start_check._rows]

    assert not page.craft_disk_card.isHidden()
    header = page.craft_disk_card.layout().itemAt(0).widget()
    assert header.titleLabel.text() == '自动管理迷宫存盘'
    for action in ('一键领取', '一键合成', '自动出售用完的红数据存盘'):
        assert action in header.contentLabel.text()
    assert not page.auto_craft_disk.isChecked()
    assert page.craft_disk_sell_notice.isHidden()
    assert page.craft_disk_keycard_notice.isHidden()
    assert '满 3 盘自动管理' not in page.sale_card.contentLabel.text()
    assert '默认设置' in page.page_pill.text()

    page.auto_craft_disk.setChecked(True)
    app.processEvents()
    assert config.auto_craft_disk is True
    assert page.sale_card.contentLabel.text() == '仅卖本局 · 默认范围 · 满 3 盘自动管理'
    assert '已修改 1' in page.sale_section.pill.text()
    assert '已修改 1' in page.advanced_page_pill.text()
    assert '已修改 1 项' in page.page_pill.text()
    assert page.craft_disk_sell_notice.isHidden()
    assert page.craft_disk_keycard_notice.isHidden()

    # 关闭自动出售后，自动合成卡片仍保持可见且摘要正确追加
    page.auto_clean_switch.setChecked(False)
    app.processEvents()
    assert not page.sale_disabled_card.isHidden()
    assert not page.craft_disk_card.isHidden()
    assert page.sale_card.contentLabel.text() == '只入仓，不出售 · 满 3 盘自动管理'

    # 3. 冲突 1：safe 模式自定义勾选 S 级数据存盘
    page.auto_clean_switch.setChecked(True)
    page.clean_mode.setCurrentItem('custom')
    page.sale_ladders['数据存盘'].quality_clicked.emit('S')
    app.processEvents()
    assert not page.craft_disk_sell_notice.isHidden()
    assert usage.CRAFT_DISK_SELL_CHECK_NOTICE in check_texts()

    # 关掉自动出售时不再报出售冲突
    page.auto_clean_switch.setChecked(False)
    app.processEvents()
    assert page.craft_disk_sell_notice.isHidden()
    assert usage.CRAFT_DISK_SELL_CHECK_NOTICE not in check_texts()
    page.auto_clean_switch.setChecked(True)
    app.processEvents()

    # warehouse 模式自定义勾选「其他」的 S 品质同样报冲突
    config.sell_mode = 'warehouse'
    config.clean_steps = [BagelCleanStep(('其他',), ('S',))]
    page.init_config()
    app.processEvents()
    app.processEvents()
    assert not page.craft_disk_sell_notice.isHidden()
    assert usage.CRAFT_DISK_SELL_CHECK_NOTICE in check_texts()

    # 4. 冲突 2：开房卡模式同时开启自动买房卡
    config.sell_mode = 'safe'
    config.clean_mode = 'default'
    config.mode = 'keycard'
    config.auto_buy_keycard = True
    page.init_config()
    app.processEvents()
    app.processEvents()
    assert page.craft_disk_sell_notice.isHidden()
    assert not page.craft_disk_keycard_notice.isHidden()
    assert usage.CRAFT_DISK_KEYCARD_CHECK_NOTICE in check_texts()

    # 切回跑刀模式时不会误报房卡冲突
    config.mode = 'run'
    page.init_config()
    app.processEvents()
    app.processEvents()
    assert page.craft_disk_keycard_notice.isHidden()
    assert usage.CRAFT_DISK_KEYCARD_CHECK_NOTICE not in check_texts()

    # 5. 恢复默认将 auto_craft_disk 置回 False
    page._reset_keys(('auto_craft_disk',))
    app.processEvents()
    app.processEvents()
    assert config.auto_craft_disk is False and not page.auto_craft_disk.isChecked()
    assert '满 3 盘自动管理' not in page.sale_card.contentLabel.text()
    page.close()
