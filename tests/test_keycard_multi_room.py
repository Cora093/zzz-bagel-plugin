"""开房卡多房间（#157、#170）：配置迁移、按可用卡选房间、出生点无房可去才买卡、刷卡处没卡后的去向。"""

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


def test_pick_keycard_route_follows_given_order() -> None:
    """按给定顺序选第一个开启了该出生点入口段的房间；都没有时返回 None；配置无效照样报错。"""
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
    """三个房间：出生点 x 能去甲、乙（共用），出生点 y 只能去丙。"""
    app = bagel_app.BagelApp(Mock(), Mock(), Mock())
    app.config = Mock(
        is_keycard=True, keycard_reserve=reserve, auto_buy_keycard=auto_buy, buy_keycard_limit=10,
        map_name='城郊幻境', auto_clean_warehouse=True, sell_interval=5, max_consecutive_failures=3,
    )
    app._room_names = {'a': '房间甲', 'b': '房间乙', 'c': '房间丙'}
    app._spawn_rooms = {'x': ['a', 'b'], 'y': ['c']}
    app._spawn_names = {'x': '出生点X', 'y': '出生点Y'}
    app._card_stocks = dict.fromkeys(app._room_names)
    return app


def test_available_rooms_follow_stock_and_swipe() -> None:
    """未知按可用、排最后；不多于保留张数和刷卡处没卡的房间不去。"""
    app = _app(reserve=1)
    assert app._available_rooms() == ['a', 'b', 'c']
    app._apply_stock(KeycardStock({'a': 1, 'b': 4, 'c': None}, (100, 280)))
    assert app._stock_known and app._warehouse_capacity == (100, 280)
    assert app._available_rooms() == ['b', 'c']
    app._swipe_disabled.add('b')
    assert app._available_rooms() == ['c']
    assert app._stranded_spawns() == ['x']
    assert app._rooms_to_buy() == ['a', 'b']
    assert not app._cards_out()
    app._apply_stock(KeycardStock({'a': 0, 'b': 4, 'c': 1}, (100, 280)))
    assert app._cards_out()


def test_available_rooms_prefer_more_usable_cards() -> None:
    """可用卡多的房间排前面，一样多按房间清单顺序；路线执行器按出生点取第一个，即卡多的。"""
    app = _app(reserve=1)
    app._card_stocks = {'a': 2, 'b': 5, 'c': 3}
    assert app._available_rooms() == ['b', 'c', 'a']
    app._card_stocks = {'a': 3, 'b': 3, 'c': 3}
    assert app._available_rooms() == ['a', 'b', 'c']


def test_shared_spawn_uses_stock_before_buying() -> None:
    """共用出生点的房间：一个用完但另一个还有卡时不买；都用完才一起补，只补这个出生点能去的房间。"""
    app = _app()
    app._warehouse_capacity = (100, 280)
    app._card_stocks = {'a': 0, 'b': 3, 'c': 3}
    assert app._purchase_orders() == []
    assert app._card_decision() == (True, app.STATUS_CONTINUE)
    app._card_stocks = {'a': 0, 'b': 0, 'c': 3}
    assert app._purchase_orders() == [('a', 3), ('b', 3)]
    assert app._card_decision() == (True, app.STATUS_BUY_CARDS)
    app._card_stocks = {'a': 3, 'b': 3, 'c': 0}
    assert app._purchase_orders() == [('c', 3)]


def test_without_auto_buy_runs_until_all_out() -> None:
    """没开自动买卡：有房间可去就继续，全部用完才结束。"""
    app = _app(auto_buy=False)
    app._card_stocks = {'a': 0, 'b': 0, 'c': 3}
    assert app._card_decision() == (True, app.STATUS_CONTINUE)
    app._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    assert app._card_decision() == (True, app.STATUS_CARDS_OUT)


def test_purchase_tops_up_to_reserve_plus_topup() -> None:
    """要补的房间补到保留张数外 3 张；刷卡处没卡的按 0 张算；额度不够时轮流分。"""
    app = _app(reserve=2)
    app._card_stocks = {'a': 1, 'b': 5, 'c': None}
    app._swipe_disabled = {'b'}
    app._warehouse_capacity = (0, 280)
    assert app._rooms_to_buy() == ['a', 'b']
    assert app._purchase_orders() == [('a', 4), ('b', 5)]
    app._cards_bought = 4
    assert app._purchase_orders() == [('a', 3), ('b', 3)]
    app = _app(reserve=2, auto_buy=False)
    app._card_stocks = {'a': 1, 'b': 5, 'c': None}
    assert app._purchase_orders() == []


def test_buy_limit_stops_buying() -> None:
    """买够「本次最多买」后不再买：还有可用房间就继续，都用完就结束任务；入场前也不再按出生点分组停下。"""
    app = _app()
    app._warehouse_capacity = (100, 280)
    assert app._need_buy_groups() == [['a', 'b'], ['c']]
    app._cards_bought = 10
    assert app._need_buy_groups() == []
    app._card_stocks = {'a': 0, 'b': 0, 'c': 3}
    assert app._card_decision() == (True, app.STATUS_CONTINUE)
    app._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    assert app._card_decision() == (True, app.STATUS_CARDS_OUT)


def test_full_warehouse_uses_other_spawns_then_stops() -> None:
    """仓库没空位：先跑还有房间可去的出生点；都用完且仓库仍满时停止任务。"""
    app = _app()
    app._warehouse_capacity = (280, 280)
    app._card_stocks = {'a': 0, 'b': 0, 'c': 3}
    assert app._card_decision() == (True, app.STATUS_CONTINUE)
    app._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    ok, status = app._card_decision()
    assert not ok and '仓库已满' in status


def test_cards_out_routes_to_buy_continue_or_end() -> None:
    """入场前停下后：能买就转自动购买；仓库满但还有房间可去就照常入场；额度用完或没开自动买卡就结束任务。"""
    app = _app()
    app._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    app._init_network()
    app._current_node = app._node_map['门禁卡用完结束']
    result = app.finish_cards_out()
    assert result.status == app.STATUS_BUY_CARDS
    assert app._get_next_node(result).cn == '自动购买房卡'
    app._card_stocks = {'a': 0, 'b': 0, 'c': 3}
    app._warehouse_capacity = (280, 280)
    result = app.finish_cards_out()
    assert result.status == '继续入场'
    assert app._get_next_node(result).cn == '零携带入场'
    app._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    app._warehouse_capacity = None
    app._cards_bought = 10
    assert app.finish_cards_out().status == app.STATUS_CARDS_OUT
    app = _app(auto_buy=False)
    app._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    assert app.finish_cards_out().status == app.STATUS_CARDS_OUT


def test_auto_buy_records_purchase_and_checks_next_stock(monkeypatch: pytest.MonkeyPatch) -> None:
    """一次进商店，空位不够时轮流补卡；买到的房间解除刷卡停用、库存改为未知；下次读数没增加就停止任务。"""
    app = _app()
    app._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    app._swipe_disabled = {'a'}
    app._stock_known = True
    app._warehouse_capacity = (273, 280)
    buy = Mock()
    buy.return_value.bought = [('房间甲', 3), ('房间乙', 2), ('房间丙', 2)]
    buy.return_value.execute.return_value = OperationResult(True, '已成功购买房卡')
    monkeypatch.setattr(bagel_app, 'BagelBuyKeycard', buy)
    monkeypatch.setattr(app, 'screenshot', Mock())
    result = app.auto_buy_cards()
    assert result.is_success
    buy.assert_called_once_with(app.ctx, [('房间甲', 3), ('房间乙', 2), ('房间丙', 2)])
    assert app._cards_bought == 7
    assert app._buy_pending == {'a': 0, 'b': 0, 'c': 0}
    assert app._swipe_disabled == set()
    assert app._card_stocks == {'a': None, 'b': None, 'c': None}
    assert not app._stock_known
    assert app._rooms_to_buy() == []
    app._apply_stock(KeycardStock({'a': 3, 'b': 0, 'c': 1}, (280, 280)))
    assert app._buy_pending == {}
    assert app._buy_unconfirmed == ['b']
    ok, status = app._card_decision()
    assert not ok and '房间乙' in status


@pytest.mark.parametrize(('auto_buy', 'others', 'status', 'next_node'), [
    (False, {'b': 3, 'c': 0}, '继续入场', '零携带入场'),
    (False, {'b': 0, 'c': 0}, '仓库没有可用的已选房间门禁卡', '门禁卡用完结束'),
    (True, {'b': 3, 'c': 3}, '继续入场', '零携带入场'),
    (True, {'b': 0, 'c': 3}, '需要自动购买房卡', '自动购买房卡'),
])
def test_keycard_missing_disables_only_that_room(
    monkeypatch: pytest.MonkeyPatch, auto_buy: bool, others: dict[str, int], status: str, next_node: str,
) -> None:
    """刷卡处没卡：退出、入仓、返回后只停用本局房间；出生点无房可去且能买就去买，否则有可用房间就继续，都没有转门禁卡用完。不计连续失败。"""
    app = _app(auto_buy=auto_buy)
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


def test_enter_buys_first_when_a_spawn_has_no_room() -> None:
    """已知库存里有出生点无房可去且能买卡时，先转去买卡，不入场。"""
    app = _app()
    app._card_stocks = {'a': 0, 'b': 0, 'c': 3}
    app._warehouse_capacity = (100, 280)
    app._stock_known = True
    app.initial_clear_pending = False
    app.screenshot = Mock()  # type: ignore[method-assign]
    app.round_by_find_area = Mock(return_value=Mock(is_success=False))  # type: ignore[method-assign]
    assert app.enter().status == app.STATUS_CARDS_OUT


def test_room_check_list_toggles_rooms() -> None:
    """设置页房间列表按清单列出所选地图的房间逐行勾选；只剩 1 个时不能取消。"""
    from PySide6.QtWidgets import QApplication

    from bagel.gui.setting_widgets import RoomCheckList

    app = QApplication.instance() or QApplication(['bagel-test', '-platform', 'offscreen'])
    rooms = [('a', '房间甲'), ('b', '房间乙'), ('c', '房间丙')]
    widget = RoomCheckList(None)  # type: ignore[arg-type]
    emitted: list[list[str]] = []
    widget.changed.connect(emitted.append)
    widget.set_rooms(rooms, ['b', 'a', 'x'], {'a': '东、西'})
    assert widget.selected() == ['a', 'b'] and emitted == []
    assert widget._layout.count() == 3
    widget.set_checked('c', True)
    widget.set_checked('a', False)
    widget.set_checked('b', False)
    assert emitted == [['a', 'b', 'c'], ['b', 'c'], ['c']]
    widget.set_checked('c', False)
    assert widget.selected() == ['c']
    assert not widget._boxes['c'].isEnabled()
    widget.set_checked('a', True)
    assert widget._boxes['c'].isEnabled()
    assert widget.selected() == ['a', 'c']
    app.processEvents()


def test_keycard_missing_with_reserve_records_observed_count_without_zeroing(monkeypatch: pytest.MonkeyPatch) -> None:
    """保留 1 张、门口读到 1/1 拦截退出：写回真实持卡 1 张、不永久停用，补买只补到保留外 3 张。"""
    app = _app(reserve=1, auto_buy=True)
    app._card_stocks = {'a': None, 'b': 1, 'c': 3}
    app._warehouse_capacity = (100, 280)
    app._round_room = 'a'
    app._round_card_observed = 1
    app._stats.start_round(1)
    app._previous_round_result = Mock(data='房间甲1/1')
    monkeypatch.setattr(bagel_app, 'release_flow_inputs', Mock())
    monkeypatch.setattr(app, '_record_round_income', Mock())
    for name in ('BagelExit', 'BagelReturn'):
        operation = Mock()
        operation.return_value.execute.return_value = OperationResult(True, '完成')
        monkeypatch.setattr(bagel_app, name, operation)
    monkeypatch.setattr(
        app, '_settle_warehouse',
        Mock(return_value=OperationResult(True, '已入仓', data={'warehouse_capacity': (100, 280)})),
    )
    result = app.exit_keycard_missing()
    assert result.is_success and result.status == app.STATUS_BUY_CARDS
    assert app._swipe_disabled == set()
    assert app._card_stocks['a'] == 1
    assert app._purchase_orders() == [('a', 3), ('b', 3)]


def test_enter_stops_immediately_when_buy_unconfirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    """入场核验拿到未增加的买后读数时，enter() 立即失败，不会进入局内让成功上限掩盖。"""
    app = _app()
    app._buy_pending = {'a': 0, 'b': 0}
    app._stock_known = False
    app.initial_clear_pending = False
    app.screenshot = Mock()  # type: ignore[method-assign]
    app.round_by_find_area = Mock(return_value=Mock(is_success=False))  # type: ignore[method-assign]
    enter_op = Mock()
    enter_op.card_stock = KeycardStock({'a': 0, 'b': 3, 'c': 3}, (100, 280))
    enter_op.execute.return_value = OperationResult(False, '自动买卡后「房间甲」的门禁卡张数没有增加')
    enter_cls = Mock(return_value=enter_op)
    monkeypatch.setattr(bagel_app, 'BagelEnter', enter_cls)
    result = app.enter()
    assert result.is_fail and '房间甲' in (result.status or '')
    assert app.attempts == 0
    assert enter_cls.call_args.kwargs['card_buy_pending'] == {'a': 0, 'b': 0}


def test_keycard_missing_refreshes_warehouse_capacity_before_ordering(monkeypatch: pytest.MonkeyPatch) -> None:
    """缺卡退出结算后仓库从 277/280 变为 279/280，只按最新空位下单 1 张；出售腾出空位则正常下单 3 张。"""
    app = _app(auto_buy=True)
    app._card_stocks = {'a': 4, 'b': 0, 'c': 3}
    app._warehouse_capacity = (277, 280)
    app._round_room = 'a'
    app._stats.start_round(1)
    app._previous_round_result = Mock(data='0/1')
    monkeypatch.setattr(bagel_app, 'release_flow_inputs', Mock())
    monkeypatch.setattr(app, '_record_round_income', Mock())
    for name in ('BagelExit', 'BagelReturn'):
        operation = Mock()
        operation.return_value.execute.return_value = OperationResult(True, '完成')
        monkeypatch.setattr(bagel_app, name, operation)
    settle_op = Mock()
    settle_op.return_value.pre_deposit_screenshot = None
    settle_op.return_value.execute.return_value = OperationResult(
        True, '已入仓并清空安全箱', data={'sale_completed': False, 'sale_coins': None, 'warehouse_capacity': (279, 280)},
    )
    monkeypatch.setattr(bagel_app, 'BagelSettleWarehouse', settle_op)
    result = app.exit_keycard_missing()
    assert result.is_success and result.status == app.STATUS_BUY_CARDS
    assert app._warehouse_capacity == (279, 280)
    assert app._purchase_orders() == [('a', 1)]

    # 反过来：原本 280/280 满仓，这局结算触发出售腾出空位变 240/280，不再按满仓拒绝购买。
    app2 = _app(auto_buy=True)
    app2._card_stocks = {'a': 4, 'b': 0, 'c': 0}
    app2._warehouse_capacity = (280, 280)
    app2._round_room = 'a'
    app2._stats.start_round(1)
    app2._previous_round_result = Mock(data='0/1')
    monkeypatch.setattr(app2, '_record_round_income', Mock())
    settle_op.return_value.execute.return_value = OperationResult(
        True, '已入仓并清空安全箱', data={'sale_completed': True, 'sale_coins': 5000, 'warehouse_capacity': (240, 280)},
    )
    result2 = app2.exit_keycard_missing()
    assert result2.is_success and result2.status == app2.STATUS_BUY_CARDS
    assert app2._warehouse_capacity == (240, 280)
    assert app2._purchase_orders() == [('a', 3), ('b', 3), ('c', 3)]


def test_keycard_missing_reads_stock_when_settle_capacity_not_full_tab(monkeypatch: pytest.MonkeyPatch) -> None:
    """结算仓库不在「全部」筛选时，缺卡退出在返回前就地读卡包刷新全仓空位，再覆盖当前房间为 0。"""
    app = _app(auto_buy=True)
    app._card_stocks = {'a': 4, 'b': 0, 'c': 3}
    app._warehouse_capacity = (277, 280)
    app._round_room = 'a'
    app._stats.start_round(1)
    app._previous_round_result = Mock(data='0/1')
    monkeypatch.setattr(bagel_app, 'release_flow_inputs', Mock())
    monkeypatch.setattr(app, '_record_round_income', Mock())
    monkeypatch.setattr(app, 'screenshot', Mock())
    for name in ('BagelExit', 'BagelReturn'):
        operation = Mock()
        operation.return_value.execute.return_value = OperationResult(True, '完成')
        monkeypatch.setattr(bagel_app, name, operation)
    settle_op = Mock()
    settle_op.return_value.pre_deposit_screenshot = None
    settle_op.return_value.execute.return_value = OperationResult(
        True, '已入仓并清空安全箱', data={'sale_completed': False, 'sale_coins': None, 'warehouse_capacity': None},
    )
    monkeypatch.setattr(bagel_app, 'BagelSettleWarehouse', settle_op)
    check_op = Mock()
    check_op.return_value.execute.return_value = OperationResult(
        True, '房卡库存充足', data=KeycardStock({'a': 1, 'b': 0, 'c': 3}, (279, 280)),
    )
    monkeypatch.setattr(bagel_app, 'BagelCheckKeycard', check_op)
    result = app.exit_keycard_missing()
    assert result.is_success and result.status == app.STATUS_BUY_CARDS
    check_op.assert_called_once()
    assert app._warehouse_capacity == (279, 280)
    assert app._card_stocks['a'] == 0 and 'a' in app._swipe_disabled
    assert app._purchase_orders() == [('a', 1)]
