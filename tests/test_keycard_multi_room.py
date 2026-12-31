"""开房卡多房间（#157、#170）：配置迁移、按可用卡选房间、出生点无房可去才买卡、刷卡处没卡后的去向。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock, call

import pytest
from one_dragon.base.operation.operation import Operation
from one_dragon.base.operation.operation_base import OperationResult

from bagel import app as bagel_app
from bagel import usage
from bagel.operation.buy_keycard import (
    CONFIRM_BUTTON_POS,
    DIALOG_ITEM_RECT,
    GAIN_TITLE_RECT,
    BagelBuyKeycard,
)
from bagel.operation.check_keycard import KeycardStock
from bagel.route.route_store import BagelRouteCatalog, BagelRouteConfigError


def test_keycard_rooms_config_migration_and_validation(empty_work_dir: Path) -> None:
    """旧单房间键迁移为列表并清理旧键；保存与启动校验拒绝重复、空项与空列表。"""
    from bagel.config import BagelConfig

    config = BagelConfig(0, 'test_group')
    assert config.keycard_rooms == []
    config.update('keycard_room', 'bunless_storage_2f')
    assert config.keycard_rooms == ['bunless_storage_2f']
    config.keycard_rooms = ['bunless_zhibangbang', 'bunless_storage_2f']
    assert config.keycard_rooms == ['bunless_zhibangbang', 'bunless_storage_2f']
    assert 'keycard_room' not in config.data
    assert BagelConfig(0, 'test_group').keycard_rooms == ['bunless_zhibangbang', 'bunless_storage_2f']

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
    # 这些用例从入场核对完成后开始，房间张数可未知，卡包页已读完。
    app._apply_stock(KeycardStock(dict.fromkeys(app._room_names), None))
    return app


def test_available_rooms_stock_priority_and_swipe() -> None:
    """可用房间按余卡降序、等量保持清单顺序、未知排最后；保留张数内和刷卡停用房间排除。"""
    app = _app(reserve=1)
    assert app._available_rooms() == ['a', 'b', 'c']
    app._card_stocks = {'a': 2, 'b': 5, 'c': 3}
    assert app._available_rooms() == ['b', 'c', 'a']
    app._card_stocks = {'a': 3, 'b': 3, 'c': 3}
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


def test_purchase_orders_and_shared_spawn_decisions() -> None:
    """共用出生点全空才补卡；补卡补至保留+3 张，刷卡停用按 0 张算，额度不足轮流分。"""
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

    app = _app(reserve=2)
    app._card_stocks = {'a': 1, 'b': 5, 'c': None}
    app._swipe_disabled = {'b'}
    app._warehouse_capacity = (0, 280)
    assert app._rooms_to_buy() == ['a', 'b']
    assert app._purchase_orders() == [('a', 4), ('b', 5)]
    app._cards_bought = 4
    assert app._purchase_orders() == [('a', 3), ('b', 3)]


def test_buy_limit_auto_buy_off_and_full_warehouse_decisions() -> None:
    """关自动买卡、买满限额、仓库已满三类约束下：有可用房继续，全不可用按对应原因结束。"""
    off = _app(reserve=2, auto_buy=False)
    off._card_stocks = {'a': 1, 'b': 5, 'c': None}
    assert off._purchase_orders() == []
    off = _app(auto_buy=False)
    off._card_stocks = {'a': 0, 'b': 0, 'c': 3}
    assert off._card_decision() == (True, off.STATUS_CONTINUE)
    off._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    assert off._card_decision() == (True, off.STATUS_CARDS_OUT)

    limited = _app()
    limited._warehouse_capacity = (100, 280)
    assert limited._need_buy_groups() == [['a', 'b'], ['c']]
    limited._cards_bought = 10
    assert limited._need_buy_groups() == []
    limited._card_stocks = {'a': 0, 'b': 0, 'c': 3}
    assert limited._card_decision() == (True, limited.STATUS_CONTINUE)
    limited._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    assert limited._card_decision() == (True, limited.STATUS_CARDS_OUT)

    full = _app()
    full._warehouse_capacity = (280, 280)
    full._card_stocks = {'a': 0, 'b': 0, 'c': 3}
    assert full._card_decision() == (True, full.STATUS_CONTINUE)
    full._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    ok, status = full._card_decision()
    assert not ok and '仓库已满' in status and '买的门禁卡放不下' in status
    guidance = usage.stop_guidance(status)
    assert '门禁卡' in guidance and '安全箱' not in guidance
    assert '安全箱' in usage.stop_guidance('仓库已满，本局保留物品无法入仓，停止并保留现场')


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
    """空位不够时轮流补卡。到账前冻结额度，到账后仅逐笔记入与订单相符的增量。"""
    app = _app()
    app._card_stocks = {'a': 0, 'b': 0, 'c': 0}
    app._swipe_disabled = {'a'}
    app._stock_known = True
    app._warehouse_capacity = (273, 280)
    buy = Mock()
    buy.return_value.submitted = [('房间甲', 3), ('房间乙', 2), ('房间丙', 2)]
    buy.return_value.execute.return_value = OperationResult(True, '已提交兑换，等待核对门禁卡库存')
    monkeypatch.setattr(bagel_app, 'BagelBuyKeycard', buy)
    monkeypatch.setattr(app, 'screenshot', Mock())
    result = app.auto_buy_cards()
    assert result.is_success
    buy.assert_called_once_with(app.ctx, [('房间甲', 3), ('房间乙', 2), ('房间丙', 2)])
    assert app._cards_bought == app._stats.cards_bought == 0
    assert app._buy_pending == {'a': (0, 3), 'b': (0, 2), 'c': (0, 2)}
    assert app._swipe_disabled == {'a'}
    assert app._card_stocks == {'a': None, 'b': None, 'c': None}
    assert not app._stock_known
    assert app._rooms_to_buy() == []
    app._apply_stock(KeycardStock({'a': 3, 'b': 0, 'c': 1}, (280, 280)))
    assert app._buy_pending == {'b': (0, 2), 'c': (0, 2)}
    assert app._cards_bought == app._stats.cards_bought == 3
    assert app._swipe_disabled == set()
    assert app._purchase_orders() == []
    ok, status = app._card_decision()
    assert not ok and '房间乙' in status and '房间丙' in status


@pytest.mark.parametrize('actual', [None, 2, 4, 5, 6])
def test_entry_accounts_only_for_exact_delta(monkeypatch: pytest.MonkeyPatch, actual: int | None) -> None:
    """无待合成且未到期时，核对通过即在同一次入场完成进入，不再冗余退回选图；异常立即停止。"""
    app = _app(reserve=2)
    app.config.buy_keycard_limit = 3
    app._card_stocks = {'a': 3, 'b': 3, 'c': 2}
    app._warehouse_capacity = (277, 280)
    app.failure_retry_pending = True
    app.initial_clear_pending = False
    app._init_network()
    app._current_node = app._node_map['自动购买房卡']
    monkeypatch.setattr(app, 'screenshot', Mock())
    monkeypatch.setattr(app, 'round_by_find_area', Mock(return_value=Mock(is_success=False)))
    buy = Mock()
    buy.return_value.submitted = [('房间丙', 3)]
    buy.return_value.execute.return_value = OperationResult(True, '已提交兑换，等待核对门禁卡库存')
    monkeypatch.setattr(bagel_app, 'BagelBuyKeycard', buy)
    result = app.auto_buy_cards()
    assert app._get_next_node(result).cn == '零携带入场'
    assert app._cards_bought == app._stats.cards_bought == 0
    assert app._buy_pending == {'c': (2, 3)}
    assert app._need_buy_groups() == []
    assert app.auto_buy_cards().is_fail
    buy.assert_called_once_with(app.ctx, [('房间丙', 3)])

    enter = Mock()
    stock = KeycardStock({'a': 5, 'b': 3, 'c': actual}, (280, 280))
    enter.return_value.card_stock = stock
    enter.return_value.auction_coin_claimed = False
    enter.return_value.execute.return_value = OperationResult(actual == 5, f'已进入{app._entry_map_name()}{app.config.run_difficulty}')
    monkeypatch.setattr(bagel_app, 'BagelEnter', enter)
    result = app.enter()
    assert enter.call_args.kwargs['card_buy_pending'] == {'c': 5}
    assert enter.call_args.kwargs['check_card_stock']
    assert not enter.call_args.kwargs['stop_after_stock']
    assert app._card_stocks == stock.counts
    if actual == 5:
        # 正常无合成：一次入场直接完成核账与入场，不再二次调用 BagelEnter
        assert result.is_success and app.attempts == 1 and not app._buy_pending
        assert not app.failure_retry_pending
        assert enter.call_count == 1
        app._current_node = app._node_map['零携带入场']
        assert app._get_next_node(result).cn == '识别出生点'
        app._apply_stock(stock)
        assert app._cards_bought == app._stats.cards_bought == 3
    else:
        assert result.is_fail and '房间丙' in result.status and app.attempts == 0
        assert result.status.count('核对门禁卡和齿轮硬币') == 1
        assert app._cards_bought == app._stats.cards_bought == 0
        assert app._buy_pending == {'c': (2, 3)}


@pytest.mark.parametrize('mode', ['card', 'run', 'rally_run', 'rally_card'])
@pytest.mark.parametrize('cross', ['already', 'map', 'stock', 'zero_loadout', 'delay', 'ocr', 'reclick', 'craft_reenter', 'never'])
def test_deadline_crossed_during_enter_stages_stops_before_hollow(
    monkeypatch: pytest.MonkeyPatch, mode: str, cross: str,
) -> None:
    """真实宿主调用链：选图、核账、零携带、预等待、OCR、备战补点及合成后重进跨过截止，均零控制器入场点击。"""
    from types import SimpleNamespace as NS

    from bagel.operation import enter as enter_mod
    from bagel.operation.check_keycard import BagelCheckKeycard
    from bagel.operation.enter import BagelEnter

    uses_keycard = mode in ('card', 'rally_card')
    if cross in ('stock', 'craft_reenter') and not uses_keycard:
        return

    app = _app()
    app.config.is_rally = mode.startswith('rally')
    app.config.uses_keycard = uses_keycard
    app.config.is_keycard = mode == 'card'
    app.config.run_difficulty = '高危'
    app.config.auto_craft_disk = cross == 'craft_reenter'
    app._stock_known = False
    if uses_keycard:
        app._buy_pending = {'c': (0, 3)}
    app._craft_pending = cross == 'craft_reenter'
    app.disks_since_craft = 3 if cross == 'craft_reenter' else 0
    app.initial_clear_pending = False
    ctx = app.ctx
    ctx.run_context.is_context_pause = False
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_context_running = True
    ctx.controller.screenshot.return_value = (0.0, None)
    ctx.screen_loader.get_area.return_value = NS(
        is_text_area=True, is_template_area=False, can_match=True,
        rect=None, color_range=None, text='前往空洞', lcs_percent=0.7,
        pc_alt=False, gamepad_key=None, goto_list=[],
    )
    monkeypatch.setattr(app, 'screenshot', Mock())
    monkeypatch.setattr(app, 'round_by_find_area', Mock(return_value=Mock(is_success=False)))
    monkeypatch.setattr(Operation, '_after_round_wait', lambda *_a, **_kw: None)
    monkeypatch.setattr('bagel.operation.operation.release_inputs_safely', Mock())
    monkeypatch.setattr(enter_mod, 'read_containers', lambda *_a, **_kw: {})
    monkeypatch.setattr(enter_mod, 'complete_containers', lambda *_a, **_kw: True)
    monkeypatch.setattr(enter_mod, 'zero_containers', lambda *_a, **_kw: True)
    monkeypatch.setattr(enter_mod, 'carried_slot_state', lambda *_a, **_kw: False)

    expired = [cross == 'already']
    controller_clicks: list[bool] = []
    enter_maps: list[str] = []
    reclick_round = [0]

    def fake_sleep(seconds: float) -> None:
        if seconds == 0.3 and (cross == 'delay' or (cross == 'reclick' and len(controller_clicks) == 1)):
            expired[0] = True

    def fake_ocr(*_args: object, **_kwargs: object) -> list[NS]:
        if cross == 'ocr' or (cross == 'craft_reenter' and len(enter_maps) == 2):
            expired[0] = True
        return [NS(data='前往空洞', center=(10, 10))]

    def fake_click(*_args: object, **_kwargs: object) -> bool:
        controller_clicks.append(expired[0])
        return True

    ctx.ocr_service.get_ocr_result_list.side_effect = fake_ocr
    ctx.controller.click.side_effect = fake_click
    monkeypatch.setattr('bagel.operation.enter.time.sleep', fake_sleep)
    monkeypatch.setattr(app, '_time_limit_reason', lambda: '已到指定时刻' if expired[0] else None)

    def init_enter(op: BagelEnter) -> None:
        enter_maps.append(op.map_name)
        op._current_node = op._node_map['选择地图']
        op.need_investment = False
        op.is_bagel_result = lambda: False
        op._map_state = lambda: 'ok'

        def has(name: str, _screen: str = '贝果-局内') -> bool:
            if cross == 'zero_loadout' and name == '预设组合' and (not uses_keycard or op.stock_checked):
                expired[0] = True
            if cross == 'reclick' and op._current_node is not None and op._current_node.cn == '确认入场并等待加载':
                if name == '按键-普通攻击':
                    return False
                if name == '预设组合':
                    reclick_round[0] += 1
                    op._entry_clicked_at = op.operation_usage_time - 5.0
                    return True
            return name in ('预设组合', '按键-普通攻击')

        op._has = has  # type: ignore[method-assign]

    def read_map(*_args: object, **_kwargs: object) -> str:
        if cross == 'map':
            expired[0] = True
        return enter_maps[-1]

    def check_stock(_op: BagelCheckKeycard) -> OperationResult:
        if cross == 'stock':
            expired[0] = True
        return OperationResult(True, BagelCheckKeycard.STATUS_OK, KeycardStock({'a': 3, 'b': 3, 'c': 3}, (203, 280)))

    craft = Mock()
    craft.return_value.last_screenshot = None
    craft.return_value.execute.return_value = OperationResult(True, '已合成高速迷宫存盘')
    monkeypatch.setattr(BagelEnter, 'handle_init', init_enter)
    monkeypatch.setattr(enter_mod, 'read_area', read_map)
    monkeypatch.setattr(enter_mod, 'read_entry_warning_text', lambda *_a, **_kw: '')
    monkeypatch.setattr(BagelCheckKeycard, 'execute', check_stock)
    monkeypatch.setattr(bagel_app, 'BagelCraftDisk', craft)

    def init_app() -> None:
        app._current_node = app._node_map['零携带入场']
        app._node_map['识别出生点'].op_method = lambda obj: obj.round_fail('离线钩子结束')

    monkeypatch.setattr(app, 'handle_init', init_app)
    monkeypatch.setattr(app, 'after_operation_done', Mock())
    res = Operation.execute(app)

    assert app._cards_bought == app._stats.cards_bought == (3 if uses_keycard else 0)
    assert not app._buy_pending
    if cross == 'never':
        assert len(enter_maps) == 1
        assert controller_clicks == [False] and app.attempts == 1
        assert res.status == '离线钩子结束'
        craft.assert_not_called()
    elif cross == 'reclick':
        # 首次点击未到期但未离备战；3 秒后补点时已到期，拦截补点且不发第二次点击
        assert len(enter_maps) == 1
        assert controller_clicks == [False] and app.attempts == 0
        assert res.success and res.status == '已到指定时刻'
    else:
        assert len(enter_maps) == (2 if cross == 'craft_reenter' else 1)
        assert controller_clicks == [] and app.attempts == 0
        assert res.success and res.status == '已到指定时刻'
        assert craft.return_value.execute.call_count == (1 if cross == 'craft_reenter' else 0)


@pytest.mark.parametrize('craft', [False, True])
@pytest.mark.parametrize('mode', ['error', 'mismatch', 'unknown'])
def test_cross_map_both_pending_preserves_failure_reason_and_dedups_warning(
    monkeypatch: pytest.MonkeyPatch, craft: bool, mode: str,
) -> None:
    """两图都有待核订单且处于失败重开：首图记账 3、次图异常时同时保留原失败原因与单次待核提示，不合成不入场。"""
    from bagel.operation.check_keycard import BagelCheckKeycard
    from bagel.operation.enter import BagelEnter

    app = _app()
    app.config.mode = 'rally'
    app.config.is_rally = True
    app.config.is_keycard = False
    app.config.uses_keycard = True
    app._room_names = {'r1': '雅努斯房间', 'r2': '城郊房间'}
    app._room_maps = {'r1': '雅努斯幻境', 'r2': '城郊幻境'}
    app._spawn_rooms = {'s1': ['r1'], 's2': ['r2']}
    app._buy_pending = {'r1': (1, 3), 'r2': (2, 2)}
    app._stock_known = False
    app._craft_pending = craft
    app.disks_since_craft = 3 if craft else 0
    app.failure_retry_pending = True
    app.failure_reason = '局内导航超时'
    app.initial_clear_pending = False
    monkeypatch.setattr(app, 'screenshot', Mock())
    monkeypatch.setattr(app, 'round_by_find_area', Mock(return_value=Mock(is_success=False)))
    monkeypatch.setattr('bagel.operation.check_keycard.save_screenshot', Mock(return_value='mock'))

    def fake_check(checker: BagelCheckKeycard) -> OperationResult:
        room_id = checker.rooms[0][0]
        if room_id == 'r2' and mode == 'error':
            return OperationResult(False, '图二读取失败')
        actual = 4 if room_id == 'r1' else (None if mode == 'unknown' else 3)
        checker.counts = {room_id: actual}
        outcome = checker._stock_outcome()
        return OperationResult(outcome.is_success, outcome.status, outcome.data)

    def run_check(enter_op: BagelEnter) -> OperationResult:
        enter_op.screenshot = Mock()  # type: ignore[method-assign]
        rr = enter_op.check_stock()
        return OperationResult(rr.is_success, rr.status, rr.data)

    monkeypatch.setattr(BagelCheckKeycard, 'execute', fake_check)
    monkeypatch.setattr(BagelEnter, 'execute', run_check)
    res = app.enter()
    assert res.is_fail and app.attempts == 0
    assert app._cards_bought == app._stats.cards_bought == 3
    assert app._buy_pending == {'r2': (2, 2)}
    assert app._maybe_craft_disk() is None
    assert '局内导航超时' in res.status
    if mode == 'error':
        assert '图二读取失败' in res.status
    assert res.status.count('城郊房间') == 1
    assert '雅努斯房间' not in res.status
    assert res.status.count('到账张数未能核实') == 1
    assert res.status.count('核对门禁卡和齿轮硬币') == 1


def test_cross_map_pending_dedups_warning_and_preserves_failure_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    """跨图多卡待核：首图不符时列出全部待核房间且提示仅出现一次；首图核实后次图失败保留原失败原因。"""
    from bagel.operation.enter import BagelEnter

    app = _app()
    app.config.mode = 'rally'
    app.config.is_rally = True
    app.config.is_keycard = False
    app.config.uses_keycard = True
    app._room_names = {'r1': '雅努斯房间', 'r2': '城郊房间'}
    app._room_maps = {'r1': '雅努斯幻境', 'r2': '城郊幻境'}
    app._spawn_rooms = {'s1': ['r1'], 's2': ['r2']}
    app._buy_pending = {'r1': (0, 3), 'r2': (0, 3)}
    app._stock_known = False
    app.initial_clear_pending = False
    monkeypatch.setattr(app, 'screenshot', Mock())
    monkeypatch.setattr(app, 'round_by_find_area', Mock(return_value=Mock(is_success=False)))

    def map1_mismatch(_ctx, map_name, _rooms, **_kwargs):
        checker = Mock()
        if map_name == '雅努斯幻境':
            checker.execute.return_value = OperationResult(
                False,
                '自动买卡后「雅努斯房间」的到账张数未能核实，停止任务，请到仓库核对门禁卡和齿轮硬币',
                data=KeycardStock({'r1': 2}, (202, 280)),
            )
            return checker
        raise AssertionError('首图失败应直接中止')

    def run_check(enter_op: BagelEnter) -> OperationResult:
        enter_op.screenshot = Mock()  # type: ignore[method-assign]
        rr = enter_op.check_stock()
        return OperationResult(rr.is_success, rr.status, rr.data)

    with monkeypatch.context() as mp:
        checker_cls = Mock(side_effect=map1_mismatch)
        checker_cls.STOP_STATUSES = bagel_app.BagelCheckKeycard.STOP_STATUSES
        mp.setattr('bagel.operation.enter.BagelCheckKeycard', checker_cls)
        mp.setattr(BagelEnter, 'execute', run_check)
        res = app.enter()
    assert res.is_fail
    assert '雅努斯房间' in res.status and '城郊房间' in res.status
    assert res.status.count('到账张数未能核实') == 1
    assert res.status.count('核对门禁卡和齿轮硬币') == 1

    # 首图待核通过，次图（无待核）读取失败且存在失败重开原因：保留原始失败原因
    app._buy_pending = {'r1': (0, 3)}
    app._stock_known = False
    app.failure_retry_pending = True
    app.failure_reason = '局内导航超时'

    def map2_read_fail(_ctx, map_name, _rooms, **_kwargs):
        checker = Mock()
        if map_name == '雅努斯幻境':
            checker.execute.return_value = OperationResult(True, '房卡库存充足', data=KeycardStock({'r1': 3}, (203, 280)))
        else:
            checker.execute.return_value = OperationResult(False, '卡包「城郊幻境」页里没读到「城郊房间」的持有张数')
        return checker

    with monkeypatch.context() as mp:
        checker_cls2 = Mock(side_effect=map2_read_fail)
        checker_cls2.STOP_STATUSES = bagel_app.BagelCheckKeycard.STOP_STATUSES
        mp.setattr('bagel.operation.enter.BagelCheckKeycard', checker_cls2)
        mp.setattr(BagelEnter, 'execute', run_check)
        res2 = app.enter()
    assert res2.is_fail and '局内导航超时' in res2.status and not app._buy_pending
    assert app._cards_bought == 3


def test_buy_failure_with_pending_dedups_coin_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    """兑换失败且有待核订单时，保留原始原因（如兑换结果不明），核对提示只出现一次。"""
    app = _app()
    app._card_stocks = {'a': 0, 'b': 0, 'c': 3}
    app._warehouse_capacity = (200, 280)
    monkeypatch.setattr(app, 'screenshot', Mock())
    buy = Mock()
    buy.return_value.submitted = [('房间甲', 3)]
    buy.return_value.execute.return_value = OperationResult(
        False, '「房间甲」兑换弹窗未关闭，兑换结果不明，请核对门禁卡和齿轮硬币',
    )
    monkeypatch.setattr(bagel_app, 'BagelBuyKeycard', buy)
    res = app.auto_buy_cards()
    assert res.is_fail
    assert '兑换结果不明' in res.status and '房间甲' in res.status
    assert res.status.count('核对门禁卡和齿轮硬币') == 1


@pytest.mark.parametrize(('failure', 'expected', 'submitted'), [
    ('取消', '人工结束', 1),
    ('超时', '执行超时', 1),
    ('点击异常', '异常', 1),
    ('换卡中断', '人工结束', 1),
    ('第二笔异常', '异常', 2),
])
def test_host_interruption_keeps_submitted_orders(
    monkeypatch: pytest.MonkeyPatch, failure: str, expected: str, submitted: int,
) -> None:
    """从兑换节点运行宿主循环，覆盖节点抛错及宿主直接结束。仅模拟画面和输入。"""
    app = _app()
    app._card_stocks = {'a': 0, 'b': 0, 'c': 3}
    app._warehouse_capacity = (278, 280)
    ctx = app.ctx
    ctx.run_context.is_context_running = True
    ctx.run_context.is_context_pause = False
    ctx.run_context.is_context_stop = False
    ctx.controller.screenshot.return_value = (0.0, None)
    op = BagelBuyKeycard(ctx, [('房间甲', 1), ('房间乙', 1)])
    op.need_check_game_win = False
    monkeypatch.setattr(bagel_app, 'BagelBuyKeycard', Mock(return_value=op))
    monkeypatch.setattr('bagel.operation.operation.release_inputs_safely', Mock())
    monkeypatch.setattr('bagel.operation.buy_keycard.time.sleep', Mock())

    def start_exchange() -> None:
        op._current_node = op._node_map['兑换确认弹窗']

    def ocr(rect: object) -> list[str]:
        if rect == GAIN_TITLE_RECT:
            return [] if op._gain_seen else ['获得']
        if rect == DIALOG_ITEM_RECT:
            return [f'{op.room_name}×1']
        return ['兑换数量×1']

    def click(point: object) -> bool:
        if point != CONFIRM_BUTTON_POS:
            return True
        if failure == '取消':
            ctx.run_context.is_context_stop = True
        elif failure == '超时':
            op.timeout_seconds = 0
        elif failure == '点击异常' or (failure == '第二笔异常' and op.room_name == '房间乙'):
            raise RuntimeError('点击回执丢失')
        return True

    def scroll(**_kwargs: object) -> None:
        if failure == '换卡中断':
            ctx.run_context.is_context_stop = True

    monkeypatch.setattr(op, 'handle_init', start_exchange)
    monkeypatch.setattr(op, '_ocr_texts', ocr)
    monkeypatch.setattr(op, '_dialog_open', lambda: op._current_node.cn == '兑换确认弹窗')
    monkeypatch.setattr(op, '_in_shop', lambda: True)
    monkeypatch.setattr(op, '_match_card_rect', lambda: DIALOG_ITEM_RECT)
    ctx.controller.drag_to.side_effect = scroll
    ctx.controller.click.side_effect = click
    result = app.auto_buy_cards()
    assert result.is_fail and expected in result.status
    detail = app._task_conclusion(OperationResult(False, result.status))
    if expected == '人工结束':
        assert result.status == '人工结束'
    assert '房间甲' in detail and ('房间乙' in detail) == (submitted == 2)
    assert detail.count('核对门禁卡和齿轮硬币') == 1
    assert ctx.controller.click.call_args_list.count(call(CONFIRM_BUTTON_POS)) == submitted
    assert len(app._buy_pending) == submitted and app._cards_bought == 0
    assert app._purchase_orders() == []


def test_host_stops_between_purchase_and_stock_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """商店成功返回后宿主直接停机，应用收尾仍须列出待核订单。"""
    app = _app()
    app._card_stocks = {'a': 3, 'b': 3, 'c': 0}
    app._warehouse_capacity = (277, 280)
    app.ctx.run_context.is_context_stop = False
    app.ctx.run_context.is_context_pause = False
    app.ctx.controller.screenshot.return_value = (0.0, None)

    def start_purchase() -> None:
        app._current_node = app._node_map['自动购买房卡']

    def submit() -> OperationResult:
        app.ctx.run_context.is_context_stop = True
        return OperationResult(True, '已提交兑换')

    buy = Mock()
    buy.return_value.submitted = [('房间丙', 3)]
    buy.return_value.execute.side_effect = submit
    monkeypatch.setattr(bagel_app, 'BagelBuyKeycard', buy)
    monkeypatch.setattr(app, 'handle_init', start_purchase)
    monkeypatch.setattr(app, '_finish_stats', Mock())
    monkeypatch.setattr(bagel_app.ZApplication, 'after_operation_done', Mock())
    result = Operation.execute(app)
    assert not result.success and result.status == '人工结束'
    assert '房间丙' in app._task_conclusion(result)
    assert app._task_conclusion(result).count('核对门禁卡和齿轮硬币') == 1
    buy.return_value.execute.assert_called_once()


def test_run_mode_skips_shop_and_inventory(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app()
    app.config.is_keycard = False
    app._card_stocks = dict.fromkeys(app._room_names, 0)
    app._warehouse_capacity = (0, 280)
    buy = Mock()
    monkeypatch.setattr(bagel_app, 'BagelBuyKeycard', buy)
    assert app.auto_buy_cards().is_fail
    buy.assert_not_called()
    assert app._card_decision() == (True, app.STATUS_CONTINUE)


def test_keycard_missing_disables_only_that_room(monkeypatch: pytest.MonkeyPatch) -> None:
    """刷卡处没卡：只停用本局房间，不计连续失败；按余卡和自动买卡配置转继续、买卡或结束。"""
    cases = (
        (False, {'b': 3, 'c': 0}, '继续入场', '零携带入场'),
        (False, {'b': 0, 'c': 0}, '仓库没有可用的已选房间门禁卡', '门禁卡用完结束'),
        (True, {'b': 3, 'c': 3}, '继续入场', '零携带入场'),
        (True, {'b': 0, 'c': 3}, '需要自动购买房卡', '自动购买房卡'),
    )
    monkeypatch.setattr(bagel_app, 'release_flow_inputs', Mock())
    for name in ('BagelExit', 'BagelReturn'):
        operation = Mock()
        operation.return_value.execute.return_value = OperationResult(True, '已到结算仓库' if name == 'BagelExit' else '已返回贝果入口')
        monkeypatch.setattr(bagel_app, name, operation)

    for auto_buy, others, status, next_node in cases:
        app = _app(auto_buy=auto_buy)
        app._card_stocks = {'a': 4, **others}
        app._round_room = 'a'
        app._stats.start_round(1)
        app._init_network()
        app._current_node = app._node_map['没有门禁卡退出']
        app._previous_round_result = Mock(data='0')
        monkeypatch.setattr(app, '_record_round_income', Mock())
        monkeypatch.setattr(app, '_settle_warehouse', Mock(return_value=OperationResult(True, '已入仓')))
        result = app.exit_keycard_missing()
        assert result.is_success and result.status == status, (auto_buy, others)
        assert app._get_next_node(result).cn == next_node
        assert app._swipe_disabled == {'a'}
        assert app._card_stocks['a'] == 0
        assert app.consecutive_failures == 0


def test_enter_skips_or_buys_from_known_stock() -> None:
    """已知库存无可用房或某出生点无房可去且可补卡时，均不入场直接转门禁卡用完节点分流。"""
    for stocks, capacity in (({'a': 0, 'b': 0, 'c': 0}, None), ({'a': 0, 'b': 0, 'c': 3}, (100, 280))):
        app = _app()
        app._card_stocks = stocks
        app._warehouse_capacity = capacity
        app._stock_known = True
        app.initial_clear_pending = False
        app.screenshot = Mock()  # type: ignore[method-assign]
        app.round_by_find_area = Mock(return_value=Mock(is_success=False))  # type: ignore[method-assign]
        assert app.enter().status == app.STATUS_CARDS_OUT, stocks


def test_room_check_list_toggles_rooms() -> None:
    """设置页房间列表按清单列出所选地图的房间逐行勾选；只剩 1 个时不能取消。"""
    from PySide6.QtWidgets import QApplication

    from bagel.gui.setting_widgets import RoomCheckList

    app = QApplication.instance() or QApplication(['bagel-test', '-platform', 'offscreen'])
    rooms = [('a', '房间甲'), ('b', '房间乙'), ('c', '房间丙')]
    widget = RoomCheckList(None)  # type: ignore[arg-type]
    emitted: list[list[str]] = []
    widget.changed.connect(emitted.append)
    widget.set_rooms({'城郊幻境': rooms}, ['b', 'a', 'x'], {'a': '东、西'})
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
        operation.return_value.execute.return_value = OperationResult(True, '已到结算仓库' if name == 'BagelExit' else '已返回贝果入口')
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
    app._buy_pending = {'a': (0, 3), 'b': (0, 3)}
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
    assert enter_cls.call_args.kwargs['card_buy_pending'] == {'a': 3, 'b': 3}
    assert app._cards_bought == app._stats.cards_bought == 3


def test_keycard_missing_refreshes_warehouse_capacity_and_fallback_pack_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """缺卡退出按结算最新空位（含出售腾位）下单；非全仓筛选时就地读卡包刷新容量并覆盖本房为 0。"""
    monkeypatch.setattr(bagel_app, 'release_flow_inputs', Mock())
    for name in ('BagelExit', 'BagelReturn'):
        operation = Mock()
        operation.return_value.execute.return_value = OperationResult(True, '已到结算仓库' if name == 'BagelExit' else '已返回贝果入口')
        monkeypatch.setattr(bagel_app, name, operation)

    settle_op = Mock()
    settle_op.return_value.pre_deposit_screenshot = None
    monkeypatch.setattr(bagel_app, 'BagelSettleWarehouse', settle_op)

    # 1) 空位收紧 277->279：只下单 1 张
    app = _app(auto_buy=True)
    app._card_stocks = {'a': 4, 'b': 0, 'c': 3}
    app._warehouse_capacity = (277, 280)
    app._round_room = 'a'
    app._stats.start_round(1)
    app._previous_round_result = Mock(data='0/1')
    monkeypatch.setattr(app, '_record_round_income', Mock())
    settle_op.return_value.execute.return_value = OperationResult(
        True, '已入仓并清空安全箱', data={'sale_completed': False, 'sale_coins': None, 'warehouse_capacity': (279, 280)},
    )
    assert app.exit_keycard_missing().status == app.STATUS_BUY_CARDS
    assert app._warehouse_capacity == (279, 280) and app._purchase_orders() == [('a', 1)]

    # 2) 原满仓经出售腾出空位 280->240：恢复各下单 3 张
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
    assert app2.exit_keycard_missing().status == app2.STATUS_BUY_CARDS
    assert app2._warehouse_capacity == (240, 280) and app2._purchase_orders() == [('a', 3), ('b', 3), ('c', 3)]

    # 3) 结算未停在「全部」筛选：就地读卡包刷新容量，再将当前房覆盖为 0 并停用
    app3 = _app(auto_buy=True)
    app3._card_stocks = {'a': 4, 'b': 0, 'c': 3}
    app3._warehouse_capacity = (277, 280)
    app3._round_room = 'a'
    app3._stats.start_round(1)
    app3._previous_round_result = Mock(data='0/1')
    monkeypatch.setattr(app3, '_record_round_income', Mock())
    monkeypatch.setattr(app3, 'screenshot', Mock())
    settle_op.return_value.execute.return_value = OperationResult(
        True, '已入仓并清空安全箱', data={'sale_completed': False, 'sale_coins': None, 'warehouse_capacity': None},
    )
    check_op = Mock()
    check_op.return_value.execute.return_value = OperationResult(
        True, '房卡库存充足', data=KeycardStock({'a': 1, 'b': 0, 'c': 3}, (279, 280)),
    )
    monkeypatch.setattr(bagel_app, 'BagelCheckKeycard', check_op)
    assert app3.exit_keycard_missing().status == app3.STATUS_BUY_CARDS
    check_op.assert_called_once()
    assert app3._warehouse_capacity == (279, 280)
    assert app3._card_stocks['a'] == 0 and 'a' in app3._swipe_disabled
    assert app3._purchase_orders() == [('a', 1)]


@pytest.mark.parametrize('failed', [True, False])
@pytest.mark.parametrize(('reserved', 'used', 'capacity', 'orders'), [
    (1, 279, (279, 280), []),
    (5, 275, None, []),
    (5, 274, (274, 280), [('a', 1)]),
    (1, 278, (279, 280), []),
])
def test_card_refresh_respects_pending_rewards(
    monkeypatch: pytest.MonkeyPatch, failed: bool, reserved: int, used: int, capacity, orders,
) -> None:
    app = _app()
    app.config.sell_mode = 'safe'
    app.config.max_success_rounds = 0
    app._round_room = 'a'
    app._stats.start_round(1)
    monkeypatch.setattr(app, 'screenshot', Mock())
    op = Mock()
    op.return_value.execute.return_value = OperationResult(True, '已入仓并清空安全箱', data={
        'warehouse_capacity': (used + reserved, 280), 'reward_reserve': reserved,
    })
    monkeypatch.setattr(bagel_app, 'BagelSettleWarehouse', op)
    check = Mock()
    counts = {'a': 0, 'b': 0, 'c': 3}
    check.return_value.execute.return_value = OperationResult(True, '房卡库存充足', data=KeycardStock(counts, capacity))
    monkeypatch.setattr(bagel_app, 'BagelCheckKeycard', check)
    result = app.settle_after_defeat() if failed else app.settle()
    assert result.is_success and app._card_stocks == counts
    assert app._purchase_orders() == orders
    app._apply_stock(KeycardStock(counts, (279, 280)))
    assert app._purchase_orders() == [('a', 1)]
