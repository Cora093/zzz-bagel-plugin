"""在新旧版节点循环上模拟操作收尾，区分日志、故障、取图与归档。"""

from __future__ import annotations

import logging
from threading import Lock
from unittest.mock import Mock

import pytest
from one_dragon.base.operation.operation import Operation
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils.log_utils import log

from bagel import app as bagel_app
from bagel.gui import route_test_thread
from bagel.operation import operation as base
from bagel.operation import store
from bagel.operation.check_keycard import BagelCheckKeycard, KeycardStock
from bagel.operation.close_search import BagelCloseSearch
from bagel.operation.enter import BagelEnter
from bagel.operation.operation import BagelOperation, BagelRecoverableFailure
from bagel.operation.organize_backpack import BagelOrganizeBackpack
from bagel.operation.store import BagelStoreSafe
from bagel.operation.unlock_safe import BagelUnlockSafe
from bagel.route import route_walker
from bagel.route.route_walker import BagelRouteWalker


@pytest.fixture
def ctx(monkeypatch):
    context = Mock()
    context.run_context.is_context_stop = context.run_context.is_context_pause = False
    context.controller.screenshot.return_value = (1.0, object())
    context.controller.game_config.turn_dx = 1.0
    context.controller.game_win.get_hwnd.return_value = None
    monkeypatch.setattr(base, 'register_release_at_exit', Mock())
    monkeypatch.setattr(base, 'ensure_screens', Mock())
    monkeypatch.setattr(base, 'release_inputs_safely', Mock())
    monkeypatch.setattr(bagel_app, 'release_flow_inputs', Mock())
    monkeypatch.setattr(Operation, '_after_round_wait', lambda *a, **k: None)
    monkeypatch.setattr(base.screenshot, 'save_screenshot', Mock(return_value='原始帧.png'))
    return context


class _FaultLog(logging.Handler):
    def __init__(self):
        super().__init__(logging.ERROR)
        self.errors = []
        self.capture = Mock()
        self.archive = Mock()
        self.finished = []
        self.exhausted = False

    def emit(self, record):
        self.errors.append(record)
        if not getattr(record, 'fault_summary', False):
            self.capture()

    def finish(self, result, user=False):
        if result.success:
            return
        if result.status != '人工结束' or (user and self.exhausted):
            self.archive()


@pytest.fixture
def faults(monkeypatch):
    events = _FaultLog()
    original_round = Operation._execute_one_round
    original_next = Operation._get_next_node
    # 新版主仓在选定下一节点后自行记录重试耗尽，只有旧版需要补记。
    simulate_retry_log = not hasattr(Operation, '_log_node_result')

    def run(op):
        op.before_round = events.capture.call_count
        return original_round(op)

    def next_node(op, result):
        if op.node_retry_times > op.node_max_retry_times:
            if not isinstance(op, bagel_app.BagelApp):
                events.exhausted = True
            if simulate_retry_log:
                if op.before_round == events.capture.call_count:
                    log.error('重试超限')
                else:
                    log.warning('异常后重试超限')
        return original_next(op, result)

    def after(op, result):
        events.finished.append(result)
        if not result.success and not op.ctx.run_context.is_context_stop and result.status != '人工结束':
            log.error('操作失败 %s', result.status, extra={'fault_summary': events.capture.call_count > op.before_round})

    monkeypatch.setattr(Operation, '_execute_one_round', run)
    monkeypatch.setattr(Operation, '_get_next_node', next_node)
    monkeypatch.setattr(Operation, 'after_operation_done', after)
    log.addHandler(events)
    try:
        yield events
    finally:
        log.removeHandler(events)


@pytest.mark.parametrize('case', ['未登记', '拉力跳过', '拉力无路线', '房卡无路线', '普通无路线'])
def test_miss_execute(ctx, faults, monkeypatch, case):
    store = Mock()
    store.load_spawns.return_value = []
    store.active_route.return_value = store.pick_keycard_route.return_value = None
    monkeypatch.setattr(route_walker, 'BagelRouteStore', Mock(return_value=store))
    walker = BagelRouteWalker(ctx, map_layers=[Mock(map_id='城郊幻境')])
    spawn = route_walker.BagelSpawnPoint('a', '出生点', '城郊幻境/0', 0, 0, 30)
    walker.locate = lambda: (0, 0)
    if case != '未登记':
        walker.spawn_candidates = lambda: [spawn]
        walker.locate_at_spawns = lambda candidates: (0, 0)
        walker.last_map_id = spawn.map_id
    if case.startswith('拉力'):
        walker.rally_map_modes = {spawn.map_id: () if case == '拉力跳过' else (route_walker.RALLY_ACTION_RUN,)}
    if case == '房卡无路线':
        walker.keycard_rooms = ('a',)
    result = walker.execute()
    assert faults.errors == [] and not faults.exhausted
    assert faults.finished == [result]
    assert result.success and result.status == walker.STATUS_ANCHOR_MISS
    base.screenshot.save_screenshot.assert_not_called()
    if case == '房卡无路线':
        store.pick_keycard_route.assert_called_once()
    if case in ('普通无路线', '拉力无路线'):
        store.active_route.assert_called_once()


@pytest.mark.parametrize(('status', 'data', 'target'), [
    (BagelRouteWalker.STATUS_DONE, None, '正常局退出'),
    (BagelRouteWalker.STATUS_ANCHOR_MISS, None, '退出非支持局'),
    (BagelRouteWalker.STATUS_SPAWN_FAILED, '定位失败', '失败局退出'),
    (BagelRouteWalker.STATUS_KEYCARD_MISSING, '房卡 0/1', '没有门禁卡退出'),
    (BagelOperation.STATUS_DEFEATED, '入箱被打断', '失败局退出'),
    (BagelOperation.STATUS_ROUND_FAILED, BagelRecoverableFailure('屏障'), '失败局退出'),
    (BagelOperation.STATUS_ROUND_FAILED, '屏障', None),
    (BagelOperation.STATUS_DEFEATED, {}, None),
    (BagelRouteWalker.STATUS_DONE, BagelRecoverableFailure('屏障'), None),
    (None, None, None),
    ('未识别状态', None, None),
])
def test_flow_dispatch(ctx, monkeypatch, status, data, target):
    app = bagel_app.BagelApp(ctx, Mock(is_rally=False, is_keycard=True, uses_keycard=True, keycard_reserve=0), None)
    app._init_network()
    app._current_node = app._node_map['执行局内流程']
    app._map_layers = [Mock()]
    app._available_rooms = Mock(return_value=[])
    monkeypatch.setattr(bagel_app, 'collect_round_garbage', Mock())
    monkeypatch.setattr(route_walker, 'BagelRouteStore', Mock())
    def execute(walker):
        walker.input_worker.shutdown()
        return OperationResult(True, status, data)

    monkeypatch.setattr(BagelRouteWalker, 'execute', execute)
    result = app.run_flow()
    node = app._get_next_node(result)
    if target is None:
        assert result.is_fail and node is None
    else:
        assert node.cn == target
        if target == '失败局退出':
            assert result.is_fail
            if status == BagelOperation.STATUS_DEFEATED:
                assert result.status == status and result.data == data


@pytest.mark.parametrize('status', [*BagelCheckKeycard.STOP_STATUSES, None, '未知', '人工结束'])
def test_stock_never_enters(ctx, monkeypatch, status):
    config = Mock(is_keycard=True, is_rally=False, uses_keycard=True, keycard_reserve=0, auto_buy_keycard=False)
    app = bagel_app.BagelApp(ctx, config, None)
    app._room_names = {'a': '甲'}
    app._room_maps = {'a': '城郊幻境'}
    app.round_by_find_area = Mock(return_value=Mock(is_success=False))
    stock = KeycardStock({'a': 0}, None)
    monkeypatch.setattr(BagelEnter, 'execute', lambda self: OperationResult(True, status, stock))
    result = app.enter()
    assert app.attempts == 0 and app._stats.current is None
    if status in BagelCheckKeycard.STOP_STATUSES:
        assert result.is_success and result.status == app.STATUS_CARDS_OUT
    else:
        assert result.is_fail


@pytest.mark.parametrize('status', [BagelRouteWalker.STATUS_DONE, BagelRouteWalker.STATUS_ANCHOR_MISS,
                                    BagelOperation.STATUS_DEFEATED, BagelOperation.STATUS_ROUND_FAILED, None])
def test_trial_only_done(ctx, monkeypatch, status):
    thread = Mock(ctx=ctx)
    thread._stop_requested.is_set.return_value = False
    thread._state.is_context_stop = False
    thread._run_lock = Lock()
    ctx.run_context.current_application = None
    data = BagelRecoverableFailure('前方有能量屏障挡路') if status == BagelOperation.STATUS_ROUND_FAILED else None
    thread._run_with_state.return_value = OperationResult(True, status, data)
    monkeypatch.setattr(route_test_thread, 'load_map_locators', lambda: [])
    monkeypatch.setattr(route_test_thread, 'register_release_at_exit', Mock())
    monkeypatch.setattr(route_test_thread, 'BagelRouteWalker', Mock(STATUS_DONE=BagelRouteWalker.STATUS_DONE, return_value=Mock(routes=[])))
    route_test_thread.BagelRouteTestThread.run(thread)
    success, detail = thread.done.emit.call_args.args
    assert success == ('走完' in detail) == (status == BagelRouteWalker.STATUS_DONE)
    if data:
        assert data.reason in detail


class _Child(BagelOperation):
    @operation_node(name='动作', is_start_node=True, node_max_retry_times=2)
    def act(self):
        return self.action()

    @node_from(from_name='动作', success=False, status='恢复')
    @operation_node(name='恢复')
    def recover(self):
        return self.round_success('完成')


@pytest.mark.parametrize('recover', [True, False])
@pytest.mark.parametrize('retries', [0, 2, 3])
def test_child_retry_budget(ctx, faults, recover, retries):
    child = _Child(ctx, need_check_game_win=False)
    status = '恢复' if recover else '失败'
    child.action = Mock(side_effect=[child.round_retry(status) for _ in range(retries)] + [child.round_fail(status)])
    result = child.execute()
    assert result.success == recover
    assert faults.exhausted == (retries == 3)
    assert faults.capture.call_count == int(retries == 3 or not recover)
    assert len(faults.errors) == int(retries == 3) + int(not recover)
    faults.finish(result)
    assert faults.archive.call_count == int(not recover)


@pytest.mark.parametrize('context_stop', [True, False])
def test_stop_has_no_extra_evidence(ctx, faults, context_stop):
    child = _Child(ctx, need_check_game_win=False)

    def cancel():
        ctx.run_context.is_context_stop = context_stop
        return child.round_fail('恢复' if context_stop else '人工结束')

    child.action = cancel
    result = child.execute()
    assert not result.success and result.status == '人工结束'
    assert faults.finished == [result] and faults.errors == []
    base.screenshot.save_screenshot.assert_not_called()


def test_nested_errors_reuse_only_current_image(ctx, faults):
    parent = _Child(ctx, need_check_game_win=False)
    child = _Child(ctx, need_check_game_win=False)
    child.action = lambda: child.round_fail('操作失败')
    parent.action = lambda: parent.round_by_op_result(child.execute())
    for _ in range(2):
        result = parent.execute()
        assert not result.success
    assert len(faults.errors) == 4 and faults.capture.call_count == 2
    assert base.screenshot.save_screenshot.call_count == 2
    faults.finish(result)
    faults.archive.assert_called_once()


@pytest.mark.parametrize(('counts', 'need', 'expected'), [
    ((0,), (), BagelCheckKeycard.STATUS_NONE_AVAILABLE),
    ((0, 0), (), BagelCheckKeycard.STATUS_NONE_AVAILABLE),
    ((0, 2), (('0',),), BagelCheckKeycard.STATUS_NEED_BUY),
    ((0, 2), (('0', '1'),), '已核对房卡库存'),
])
def test_stock_execute(ctx, faults, monkeypatch, counts, need, expected):
    groups = tuple((str(i), ((str(i), '房间'),)) for i in range(len(counts)))
    enter = BagelEnter(ctx, check_card_stock=True, card_rooms_by_map=groups, card_need_groups=need, stop_after_stock=True)

    def init_check(check):
        check._current_node = check._node_map['核对后返回备战']
        check.counts = {check.map_name: counts[int(check.map_name)]}
        check.outcome = check._stock_outcome()
        check._at_prepare = lambda: True

    monkeypatch.setattr(BagelCheckKeycard, 'handle_init', init_check)
    enter.handle_init = lambda: setattr(enter, '_current_node', enter._node_map['核对房卡库存'])
    result = enter.execute()
    assert result.success and result.status == expected
    assert result.data.counts == {str(i): count for i, count in enumerate(counts)}
    assert len(faults.finished) == len(counts) + 1
    assert not faults.errors and not faults.exhausted
    base.screenshot.save_screenshot.assert_not_called()


@pytest.mark.parametrize('order', ['ab', 'ba'])
@pytest.mark.parametrize('force_reset', [False, True])
def test_cross_map_pending_blocks_reset(ctx, faults, monkeypatch, order, force_reset):
    groups = tuple((room, ((room, '房间'),)) for room in order)
    enter = BagelEnter(ctx, check_card_stock=True, card_rooms_by_map=groups, card_buy_pending={'b': 3})
    reason = '点了钥匙按钮卡包仍没有打开'

    def init_check(check):
        if check.map_name == 'b':
            check._current_node = check._node_map['核对后返回备战']
            check.counts = {'b': 3}
            check.capacity = (10, 50)
            check.outcome = check._stock_outcome()
            check._at_prepare = lambda: True
        else:
            check._current_node = check._node_map['打开卡包']
            check._pack_open = lambda: False
            if force_reset:
                # 模拟子操作违规返回复位请求，父操作仍须保留原因和已读库存。
                check.allow_reset = True

    monkeypatch.setattr(BagelCheckKeycard, 'handle_init', init_check)
    enter.handle_init = lambda: setattr(enter, '_current_node', enter._node_map['核对房卡库存'])
    result = enter.execute()
    assert not result.success and result.status == reason
    assert result.data == enter.card_stock == (KeycardStock({'b': 3}, (10, 50)) if order == 'ba' else None)
    assert enter.retry_plan(result) is None
    check_result = faults.finished[-2]
    assert check_result.success == force_reset
    assert check_result.status == (enter.STATUS_RESET_REQUIRED if force_reset else reason)


@pytest.mark.parametrize('defeated', [False, True])
def test_organize_open_execute(ctx, faults, defeated):
    op = BagelOrganizeBackpack(ctx, in_search_panel=True)
    op.is_bagel_result = lambda: defeated
    op._backpack_open = Mock(return_value=False)
    result = op.execute()
    assert result.success
    if defeated:
        assert result.status == op.STATUS_DEFEATED
    else:
        assert result.status == op.STATUS_INCOMPLETE and '面板已关闭' in result.data
    assert op._backpack_open.call_count == int(not defeated)
    ctx.controller.btn_press.assert_not_called()
    assert not faults.errors and not faults.exhausted


def test_organize_unrecognized_hud_exits(ctx, faults, monkeypatch):
    app = bagel_app.BagelApp(ctx, Mock(), None)
    app._round_needs_organize = True
    app._record_round_income = Mock()
    app._exit_to_warehouse = Mock(return_value=OperationResult(True, '已到结算仓库'))
    monkeypatch.setattr(BagelOrganizeBackpack, 'round_by_find_area', lambda op, *a: op.round_fail('未找到'))
    monkeypatch.setattr(BagelOrganizeBackpack, '_has', lambda op, *a: False)
    assert app.exit_after_success().is_success
    app._exit_to_warehouse.assert_called_once()
    assert faults.finished[0].status == BagelOrganizeBackpack.STATUS_INCOMPLETE
    assert not faults.errors and not faults.exhausted
    base.screenshot.save_screenshot.assert_not_called()


@pytest.mark.parametrize('status', ['异常', '区域未配置 背包标题', '初始化失败', '人工结束', '未知成功'])
def test_organize_fault_never_skipped(ctx, monkeypatch, status):
    outcome = OperationResult(status == '未知成功', status)
    monkeypatch.setattr(BagelOrganizeBackpack, 'execute', lambda self: outcome)
    monkeypatch.setattr(route_walker, 'BagelRouteStore', Mock())
    walker = BagelRouteWalker(ctx, map_layers=[Mock()], organize_backpack=True)
    walker.pickup_presses = 1
    try:
        panel = walker.organize_in_panel()
        assert panel.is_fail and status in panel.status
        assert walker.needs_backpack_organize
    finally:
        walker.input_worker.shutdown()
    app = bagel_app.BagelApp(ctx, Mock(), None)
    app._round_needs_organize = True
    app._exit_to_warehouse = Mock()
    result = app.exit_after_success()
    assert result.is_fail and status in result.status
    app._exit_to_warehouse.assert_not_called()


@pytest.mark.parametrize('operation', [BagelStoreSafe, BagelUnlockSafe, BagelCloseSearch])
def test_container_defeat_execute(ctx, faults, operation):
    op = operation(ctx)
    op._has = lambda area, *_: area == '失败'
    op.is_bagel_result = lambda: True
    result = op.execute()
    assert result.success and result.status == op.STATUS_DEFEATED
    assert faults.finished == [result] and not faults.errors and not faults.exhausted
    base.screenshot.save_screenshot.assert_not_called()


@pytest.mark.parametrize('case', ['搜查打断', '解锁打断', '格位不明', '缺少对照'])
def test_container_failure_to_app(ctx, faults, monkeypatch, case):
    app = bagel_app.BagelApp(ctx, Mock(is_rally=False, is_keycard=False, uses_keycard=False), None)
    app._map_layers = [Mock()]
    app._init_network()
    app._current_node = app._node_map['执行局内流程']
    monkeypatch.setattr(bagel_app, 'collect_round_garbage', Mock())
    monkeypatch.setattr(route_walker, 'BagelRouteStore', Mock())
    monkeypatch.setattr(BagelRouteWalker, 'is_bagel_result', lambda self: False)
    monkeypatch.setattr(BagelRouteWalker, '_has', lambda self, area, *_: area == '搜查安全箱')

    def start(walker):
        if case == '解锁打断':
            walker._current_node = walker._node_map['按类型交互']
            monkeypatch.setattr(walker._current_node, 'op_method', BagelRouteWalker._run_unlock_safe)
        else:
            walker._current_node = walker._node_map['收集入箱']

    monkeypatch.setattr(BagelRouteWalker, 'handle_init', start)
    if case == '解锁打断':
        def wait_search(op):
            op._current_node = op._node_map['等待电子保险箱搜查面板']
            op.search_hud_since = 0
            op.is_bagel_result = lambda: False
            op._has = lambda area, *_: area == '按键-普通攻击'

        monkeypatch.setattr(BagelUnlockSafe, 'handle_init', wait_search)
    elif case == '搜查打断':
        monkeypatch.setattr(BagelStoreSafe, '_has', lambda self, area, *_: area == '按键-普通攻击')
    else:
        monkeypatch.setattr(BagelStoreSafe, '_check_search_panel', lambda self: None)
        if case == '缺少对照':
            monkeypatch.setattr(BagelStoreSafe, 'handle_init', lambda op: setattr(op, '_current_node', op._node_map['核对入箱变化']))
        else:
            monkeypatch.setattr(store, 'inspect_safe_slots', lambda screen: None)
            monkeypatch.setattr(store, 'inspect_occupied', lambda *args: [])

    result = app.run_flow()
    assert result.is_fail and result.status == BagelOperation.STATUS_ROUND_FAILED
    assert app._get_next_node(result).cn == '失败局退出'
    assert not faults.errors and not faults.exhausted
    assert len(faults.finished) == 2
    assert app._auction_interrupted == case.endswith('打断')
    ctx.controller.drag_to.assert_not_called()
    if app._auction_interrupted:
        assert '被打断' in result.data
        base.screenshot.save_screenshot.assert_not_called()
    else:
        assert ('缺少入箱前后对照数据' if case == '缺少对照' else '安全箱格子状态不明') in result.data
        app.config.max_consecutive_failures = 1
        app._previous_round_result = result
        app._record_round_income = Mock()
        app._exit_to_warehouse = Mock(return_value=OperationResult(True, '已到结算仓库'))
        assert app.exit_after_defeat().is_success
        assert app.failure_history[-1]['screenshot'] == '原始帧.png'
        base.screenshot.save_screenshot.assert_called_once_with(ctx, app.last_screenshot, 'BagelStoreSafe')


@pytest.mark.parametrize('submitted', [False, True])
def test_reset_before_child_finishes(ctx, faults, submitted, monkeypatch):
    buy = bagel_app.BagelBuyKeycard(ctx, [('甲', 1)])
    reason = '未能呼出门禁卡兑换确认弹窗'

    def init():
        buy._current_node = buy._node_map['兑换确认弹窗']
        monkeypatch.setattr(buy._current_node, 'op_method', lambda op: op.round_ui_failure(reason))
        if submitted:
            buy.submitted.append(('甲', 1))

    buy.handle_init = init
    result = buy.execute()
    assert result.success == (not submitted)
    assert faults.capture.call_count == int(submitted)
    assert (buy.retry_plan(result) is None) == submitted
    if not submitted:
        assert result.status == buy.STATUS_RESET_REQUIRED and result.data.reason == reason
        buy.submitted.append(('甲', 1))
        assert buy.retry_plan(result) is None


@pytest.mark.parametrize('limit', [1, 3])
def test_limit_only_saves_original(ctx, faults, limit):
    app = bagel_app.BagelApp(ctx, Mock(max_consecutive_failures=limit), None)
    app._record_round_income = Mock()
    app._exit_to_warehouse = Mock(return_value=OperationResult(True, '已到结算仓库'))
    app._previous_round_result = app.round_fail(BagelOperation.STATUS_DEFEATED, data='入箱打断')
    for index in range(1, limit + 1):
        frame = object()
        app.last_screenshot = frame
        assert app.exit_after_defeat().is_success
        assert app.consecutive_failures == index
        assert app.failure_history[-1]['screenshot'] == ('原始帧.png' if index == limit else '')
        assert base.screenshot.save_screenshot.call_count == int(index == limit)
    base.screenshot.save_screenshot.assert_called_once_with(ctx, frame, 'BagelApp')
    assert not faults.errors
    assert app.decide_defeat_rounds().is_fail


@pytest.mark.parametrize('frame_available', [True, False])
def test_limit_missing_image_falls_back(ctx, monkeypatch, frame_available):
    app = bagel_app.BagelApp(ctx, Mock(max_consecutive_failures=1), None)
    app._record_round_income = Mock()
    app._finish_stats = Mock()
    app._exit_to_warehouse = Mock(return_value=OperationResult(True, '已到结算仓库'))
    app._previous_round_result = app.round_fail(BagelOperation.STATUS_DEFEATED)
    app.last_screenshot = object() if frame_available else None
    save = base.screenshot.save_screenshot
    save.side_effect = [None, '终态.png']
    assert app.exit_after_defeat().is_success
    assert app.failure_history[-1]['screenshot'] == ''
    decision = app.decide_defeat_rounds()
    assert decision.is_fail
    warning = Mock()
    monkeypatch.setattr(log, 'warning', warning)
    monkeypatch.setattr(bagel_app.ZApplication, 'after_operation_done', Mock())
    app.after_operation_done(app.op_fail(decision.status))
    if frame_available:
        assert save.call_count == 2
        save.assert_called_with(ctx, ctx.controller.screenshot.return_value[1], 'BagelApp')
    else:
        save.assert_not_called()
        warning.assert_any_call('没有可保存的现场截图。')


@pytest.mark.parametrize(('user', 'retries'), [(True, True), (False, True), (True, False)])
def test_stop_after_recovery(ctx, faults, user, retries):
    child = _Child(ctx, need_check_game_win=False)
    child.action = Mock(side_effect=[child.round_retry('恢复')] * 3 if retries else [child.round_fail('恢复')])
    assert child.execute().success
    child.action = lambda: child.round_fail('人工结束')
    result = child.execute()
    faults.finish(result, user=user)
    assert faults.capture.call_count == int(retries)
    assert faults.archive.call_count == int(user and retries)


def test_real_failure_without_saved_image(ctx, faults):
    child = _Child(ctx, need_check_game_win=False)
    child.action = lambda: child.round_fail('区域未配置')
    base.screenshot.save_screenshot.return_value = None
    result = child.execute()
    assert not result.success and result.status == '区域未配置'
    assert len(faults.errors) == faults.capture.call_count == 1
    base.screenshot.save_screenshot.assert_called_once()


def test_application_retry_exhaustion(ctx, faults, monkeypatch):
    app = bagel_app.BagelApp(ctx, Mock(), None)

    def init():
        app._current_node = app._node_map['执行局内流程']
        monkeypatch.setattr(app._current_node, 'node_max_retry_times', 2)
        monkeypatch.setattr(app._current_node, 'op_method', lambda op: op.round_retry('未完成'))

    monkeypatch.setattr(app, 'handle_init', init)
    monkeypatch.setattr(app, 'after_operation_done', lambda result: Operation.after_operation_done(app, result))
    result = Operation.execute(app)
    assert not result.success and not faults.exhausted
    assert faults.capture.call_count == 1 and len(faults.errors) == 2


@pytest.mark.parametrize('case', ['达限', '到点', '复位失败', '正常结算'])
def test_application_reset_execute(ctx, faults, monkeypatch, case):
    config = Mock(is_rally=False, is_keycard=False, uses_keycard=False, map_name='城郊幻境', run_difficulty='困难',
                  max_consecutive_failures=1 if case == '达限' else 2, max_success_rounds=1)
    app = bagel_app.BagelApp(ctx, config, None)
    app._time_limit_reason = lambda: '结束时间已到' if case == '到点' else None
    app._cooldown_after_reset = lambda: True
    app._record_round_income = Mock()
    app._close_round = Mock()
    app._finish_stats = Mock()
    app._exit_to_warehouse = Mock(return_value=OperationResult(True, '已到结算仓库'))
    app._settle_warehouse = Mock(return_value=OperationResult(True, '已入仓并清空安全箱'))
    app._return_to_entry = Mock(return_value=OperationResult(True, '已返回贝果入口'))
    app.round_by_find_area = lambda screen, name, area: Mock(is_success=area == '按键-普通攻击')
    reset = Mock()
    reset.execute.return_value = (OperationResult(False, '无法返回') if case == '复位失败'
                                  else OperationResult(True, bagel_app._RESET_STATUS_AT_HOME))
    monkeypatch.setattr(bagel_app, 'BagelBackToHome', Mock(return_value=reset))
    failure = base.BagelOutOfRaidRetryableFailure('入场', '未找到迷宫诡域')
    enter = Mock(auction_coin_claimed=False)
    enter.retry_plan.return_value = failure
    enter.execute.side_effect = [
        OperationResult(True, BagelOperation.STATUS_RESET_REQUIRED, failure),
        OperationResult(True, f'已进入{app._entry_map_name()}{config.run_difficulty}'),
    ]
    monkeypatch.setattr(bagel_app, 'BagelEnter', Mock(return_value=enter))

    def init():
        app._current_node = app._node_map['零携带入场']
        monkeypatch.setattr(app._node_map['执行局内流程'], 'op_method', lambda op: op.round_success(BagelRouteWalker.STATUS_DONE))

    app.handle_init = init
    monkeypatch.setattr(bagel_app.ZApplication, 'after_operation_done', Operation.after_operation_done)
    result = Operation.execute(app)
    assert len(app.failure_history) == 1 and failure.reason in app.failure_history[0]['reason']
    assert reset.execute.call_count == int(case in ('复位失败', '正常结算'))
    assert app.success_rounds == app.attempts == app._settle_warehouse.call_count == int(case == '正常结算')
    assert app.consecutive_failures == int(case != '正常结算')
    assert result.success == (case in ('到点', '正常结算'))
    assert len(faults.errors) == int(not result.success) and not faults.exhausted
    assert base.screenshot.save_screenshot.call_count == int(not result.success)
    if case == '到点':
        assert result.status == '结束时间已到'
    elif case == '正常结算':
        assert result.status == '已成功 1 局'
    else:
        assert failure.reason in result.status
        assert ('达到上限' if case == '达限' else '无法返回') in result.status
