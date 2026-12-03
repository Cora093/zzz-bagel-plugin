"""开房卡多房间（#157）：配置迁移、按优先级选房间、可用房间与买卡、刷卡处没卡后的去向。"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.utils import os_utils

from bagel import app as bagel_app
from bagel.operation.check_keycard import KeycardStock
from bagel.route.route_store import BagelRouteCatalog, BagelRouteConfigError

REPO_DIR = Path(__file__).resolve().parents[1]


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


def test_legacy_single_room_reads_as_list(empty_work_dir: Path) -> None:
    """旧配置只有 ``keycard_room``：读成单元素列表；保存后只剩 ``keycard_rooms``。"""
    from bagel.config import BagelConfig

    config = BagelConfig(0, 'test_group')
    assert config.keycard_rooms == []
    config.update('keycard_room', 'bunless_storage_2f')
    assert config.keycard_rooms == ['bunless_storage_2f']
    config.keycard_rooms = ['bunless_zhibangbang', 'bunless_storage_2f']
    assert config.keycard_rooms == ['bunless_zhibangbang', 'bunless_storage_2f']
    assert 'keycard_room' not in config.data
    reloaded = BagelConfig(0, 'test_group')
    assert reloaded.keycard_rooms == ['bunless_zhibangbang', 'bunless_storage_2f']


def test_keycard_rooms_rejects_bad_values(empty_work_dir: Path) -> None:
    """保存时拒绝重复和非文本；启动校验拒绝手改出的重复和空列表。"""
    from bagel.config import BagelConfig

    config = BagelConfig(0, 'test_group')
    with pytest.raises(ValueError):
        config.keycard_rooms = ['a', 'a']
    with pytest.raises(ValueError):
        config.keycard_rooms = ['a', '']
    config.mode = 'keycard'
    config.update('keycard_rooms', ['a', 'a'])
    with pytest.raises(ValueError, match='不能重复'):
        config.validate()
    config.update('keycard_rooms', [])
    with pytest.raises(ValueError, match='还没有选择房间'):
        config.validate()
    config.update('keycard_rooms', ['a', 'b'])
    config.validate()


def test_pick_keycard_route_follows_priority() -> None:
    """按顺序选第一个开启了该出生点入口段的房间；都没有时返回 None；配置无效照样报错。"""
    catalog = BagelRouteCatalog([], [], {})
    routes = {('motel', 'east'): None, ('diner', 'east'): 'diner-route', ('storage', 'east'): 'storage-route'}

    def keycard_route(room_id: str, spawn_id: str) -> object:
        if room_id == 'broken':
            raise BagelRouteConfigError('坏了')
        return routes.get((room_id, spawn_id))

    catalog.keycard_route = keycard_route  # type: ignore[method-assign]
    assert catalog.pick_keycard_route('east', ['motel', 'diner', 'storage']) == ('diner', 'diner-route')
    assert catalog.pick_keycard_route('east', ['storage', 'diner']) == ('storage', 'storage-route')
    assert catalog.pick_keycard_route('west', ['diner', 'storage']) is None
    assert catalog.pick_keycard_route('east', []) is None
    with pytest.raises(BagelRouteConfigError):
        catalog.pick_keycard_route('east', ['broken', 'diner'])


def _app(reserve: int = 0, auto_buy: bool = True) -> bagel_app.BagelApp:
    """三个房间、优先级 a > b > c 的开房卡任务。"""
    app = bagel_app.BagelApp(Mock(), Mock(), Mock())
    app.config = Mock(
        is_keycard=True, keycard_reserve=reserve, auto_buy_keycard=auto_buy, buy_keycard_count=5,
        map_name='城郊幻境', auto_clean_warehouse=True, sell_interval=5, max_consecutive_failures=3,
    )
    app._room_names = {'a': '房间甲', 'b': '房间乙', 'c': '房间丙'}
    app._card_stocks = dict.fromkeys(app._room_names)
    return app


def test_available_rooms_follow_stock_and_swipe() -> None:
    """未知按可用；不多于保留张数和刷卡处没卡的房间不去；顺序始终按优先级。"""
    app = _app(reserve=1)
    assert app._available_rooms() == ['a', 'b', 'c']
    app._apply_stock(KeycardStock({'a': 1, 'b': 4, 'c': None}, (100, 280)))
    assert app._stock_known and app._warehouse_capacity == (100, 280)
    assert app._available_rooms() == ['b', 'c']
    app._swipe_disabled.add('b')
    assert app._available_rooms() == ['c']
    assert app._rooms_to_buy() == ['a', 'b']
    assert not app._cards_out()
    app._apply_stock(KeycardStock({'a': 0, 'b': 4, 'c': 1}, (100, 280)))
    assert app._cards_out()


def test_bought_room_is_not_bought_again_until_stock_returns() -> None:
    """买过的房间读到可用库存前不再买；刷卡处没卡的房间即使读到有卡也不解除防重复。"""
    app = _app()
    app._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    app._buy_attempted = {'a', 'b'}
    app._swipe_disabled = {'b'}
    assert app._rooms_to_buy() == ['c']
    app._apply_stock(KeycardStock({'a': 3, 'b': 3, 'c': 0}, None))
    assert app._buy_attempted == {'b'}
    assert app._available_rooms() == ['a']


def test_cards_out_decision_buys_only_unbought_rooms() -> None:
    """都没卡时：开自动买卡且有没买过的房间就去买，否则结束任务。"""
    app = _app()
    app._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    app._init_network()
    app._current_node = app._node_map['门禁卡用完结束']
    result = app.finish_cards_out()
    assert result.status == app.STATUS_BUY_CARDS
    assert app._get_next_node(result).cn == '自动购买房卡'
    app._buy_attempted = {'a', 'b', 'c'}
    assert app.finish_cards_out().status == app.STATUS_CARDS_OUT
    app = _app(auto_buy=False)
    app._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    assert app.finish_cards_out().status == app.STATUS_CARDS_OUT


def test_auto_buy_splits_capacity_and_resets_stock(monkeypatch: pytest.MonkeyPatch) -> None:
    """一次进商店按优先级买；买到的房间解除刷卡停用、库存改为未知，下次入场前重新核对。"""
    app = _app()
    app._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    app._swipe_disabled = {'a'}
    app._stock_known = True
    app._warehouse_capacity = (273, 280)
    buy = Mock()
    buy.return_value.bought = [('房间甲', 5), ('房间乙', 2)]
    buy.return_value.execute.return_value = OperationResult(True, '已成功购买房卡')
    monkeypatch.setattr(bagel_app, 'BagelBuyKeycard', buy)
    monkeypatch.setattr(app, 'screenshot', Mock())
    result = app.auto_buy_cards()
    assert result.is_success
    buy.assert_called_once_with(app.ctx, [('房间甲', 5), ('房间乙', 2)])
    assert app._buy_attempted == {'a', 'b'}
    assert app._swipe_disabled == set()
    assert app._card_stocks == {'a': None, 'b': None, 'c': 0}
    assert not app._stock_known
    assert app._available_rooms() == ['a', 'b']


def test_auto_buy_full_warehouse_stops() -> None:
    """仓库已满时不进商店，停止任务。"""
    app = _app()
    app._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    app._warehouse_capacity = (280, 280)
    result = app.auto_buy_cards()
    assert result.is_fail and '仓库已满' in result.status


@pytest.mark.parametrize(('others', 'status', 'next_node'), [
    ({'b': 3, 'c': 0}, '继续入场', '零携带入场'),
    ({'b': 0, 'c': 0}, '仓库没有可用的已选房间门禁卡', '门禁卡用完结束'),
])
def test_keycard_missing_disables_only_that_room(
    monkeypatch: pytest.MonkeyPatch, others: dict[str, int], status: str, next_node: str,
) -> None:
    """刷卡处没卡：退出、入仓、返回后只停用本局房间；还有可用房间就继续，否则转门禁卡用完。不计连续失败。"""
    app = _app()
    app._card_stocks = {'a': 4, **others}
    app._round_room = 'a'
    app._stats.start_round(1)
    app._init_network()
    app._current_node = app._node_map['没有门禁卡退出']
    app._previous_round_result = Mock(data='0')
    monkeypatch.setattr(bagel_app, 'release_flow_inputs', Mock())
    monkeypatch.setattr(app, '_record_round_income', Mock())
    for name in ('BagelExit', 'BagelReturn'):
        operation = Mock()
        operation.return_value.execute.return_value = OperationResult(True, '完成')
        monkeypatch.setattr(bagel_app, name, operation)
    monkeypatch.setattr(app, '_settle_warehouse', Mock(return_value=OperationResult(True, '已入仓')))
    result = app.exit_keycard_missing()
    assert result.is_success and result.status == status
    assert app._get_next_node(result).cn == next_node
    assert app._swipe_disabled == {'a'}
    assert app._card_stocks['a'] == 0
    assert app.consecutive_failures == 0


def test_enter_skips_when_known_stock_has_no_room() -> None:
    """已知库存里没有可去的房间时不入场，直接转门禁卡用完。"""
    app = _app()
    app._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    app._stock_known = True
    app.initial_clear_pending = False
    app.screenshot = Mock()  # type: ignore[method-assign]
    app.round_by_find_area = Mock(return_value=Mock(is_success=False))  # type: ignore[method-assign]
    result = app.enter()
    assert result.status == app.STATUS_CARDS_OUT


def test_room_order_list_edits_selected_rooms() -> None:
    """设置页房间列表只列已选房间：可移除、上下移、从「添加房间」加到末尾；只剩 1 个时不能移除。"""
    from PySide6.QtWidgets import QApplication
    from qfluentwidgets import TransparentPushButton

    from bagel.gui.setting_widgets import RoomOrderList

    app = QApplication.instance() or QApplication(['bagel-test', '-platform', 'offscreen'])
    rooms = [('a', '房间甲'), ('b', '房间乙'), ('c', '房间丙')]
    widget = RoomOrderList(None)  # type: ignore[arg-type]
    emitted: list[list[str]] = []
    widget.changed.connect(emitted.append)
    widget.set_rooms(rooms, ['b', 'a', 'x'], {'a': '东、西'})
    assert widget.selected() == ['b', 'a'] and emitted == []
    assert widget._layout.count() == 3  # 两行已选 + 「添加房间」
    assert widget.findChildren(TransparentPushButton)[0].text() == '添加房间'
    widget._move('a', -1)
    widget._add('c')
    widget._remove('b')
    assert emitted == [['a', 'b'], ['a', 'b', 'c'], ['a', 'c']]
    widget._remove('a')
    widget._remove('c')
    assert widget.selected() == ['c']
    app.processEvents()
    widget._add('a')
    widget._add('b')
    app.processEvents()
    assert widget.selected() == ['c', 'a', 'b']
    assert widget._layout.count() == 3  # 三个都选了，不再有「添加房间」
