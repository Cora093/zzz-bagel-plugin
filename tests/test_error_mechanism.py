"""在旧版节点循环上模拟新版操作收尾，区分日志、故障、取图与归档。"""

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
from bagel.operation.check_keycard import BagelCheckKeycard, KeycardStock
from bagel.operation.enter import BagelEnter
from bagel.operation.operation import BagelOperation, BagelRecoverableFailure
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

    def run(op):
        op.before_round = events.capture.call_count
        return original_round(op)

    def next_node(op, result):
        # 旧框架仅在 RETRY 耗尽时保留大于上限的次数。
        if op.node_retry_times > op.node_max_retry_times:
            if not isinstance(op, bagel_app.BagelApp):
                events.exhausted = True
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
    thread._run_with_state.return_value = OperationResult(True, status)
    monkeypatch.setattr(route_test_thread, 'load_map_locators', lambda: [])
    monkeypatch.setattr(route_test_thread, 'register_release_at_exit', Mock())
    monkeypatch.setattr(route_test_thread, 'BagelRouteWalker', Mock(STATUS_DONE=BagelRouteWalker.STATUS_DONE, return_value=Mock(routes=[])))
    route_test_thread.BagelRouteTestThread.run(thread)
    success, detail = thread.done.emit.call_args.args
    assert success == ('走完' in detail) == (status == BagelRouteWalker.STATUS_DONE)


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
