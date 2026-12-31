"""检查本次任务总结的范围、入场计数与推送时机。"""

from __future__ import annotations

from unittest.mock import MagicMock, Mock, patch

import pytest
from one_dragon.base.config.notify_config import NotifyDetailMode, NotifyLifecycleMode
from one_dragon.base.operation.operation_base import OperationResult

from bagel import app as bagel_app
from bagel.defs import MAP_BLACKWATER, MAP_OUTSKIRTS, MODE_KEYCARD, MODE_RALLY, MODE_RUN
from bagel.operation.check_keycard import BagelCheckKeycard
from bagel.route.route_model import BagelRoute
from bagel.stats import OUTCOME_FAILED, OUTCOME_SUCCESS, OUTCOME_UNSUPPORTED


def _app(mode: str = MODE_RUN, detail: str = NotifyDetailMode.ERROR_ONLY.value.value) -> bagel_app.BagelApp:
    """仅替换游戏输入与通知服务，沿用正式任务的计数、结算和收尾。"""
    ctx = MagicMock()
    ctx.run_context.is_app_need_notify.return_value = True
    ctx.run_context.is_context_stop = True
    ctx.notify_config.enable_notify = True
    ctx.notify_config.title = '一条龙运行通知'
    ctx.notify_config.get_app_lifecycle_mode.return_value = NotifyLifecycleMode.START_AND_FINISH.value.value
    ctx.notify_config.get_app_detail_mode.return_value = detail
    config = Mock(
        mode=mode, is_rally=mode == MODE_RALLY, is_keycard=mode == MODE_KEYCARD, uses_keycard=True,
        run_difficulty='高危', map_name=MAP_OUTSKIRTS, auto_buy_keycard=False, keycard_reserve=0,
        max_success_rounds=1, rally_map_modes={MAP_OUTSKIRTS: (MODE_RUN, MODE_KEYCARD), MAP_BLACKWATER: ()},
    )
    app = bagel_app.BagelApp(ctx, config, Mock())
    app.screenshot = Mock()
    app._route_recorder = Mock()
    return app


def _finish(app: bagel_app.BagelApp, result: OperationResult) -> list[str]:
    with patch.object(bagel_app, 'log') as logger:
        app._finish_stats(result)
        app._finish_stats(result)
        lines = [call.args[0] % call.args[1:] for call in logger.info.call_args_list]
    assert sum('[贝果任务总结]' in line for line in lines) == 1
    app._route_recorder.load.assert_not_called()
    return lines


def test_manual_stop_pushes_summary() -> None:
    """人工停止（is_context_stop 为真）时收益摘要仍然推送，第一行写停止原因。"""
    app = _app()
    app._stats.start_round(1)
    app._stats.set_outcome(OUTCOME_SUCCESS)
    app._close_round()
    app._stats.start_round(2)
    lines = _finish(app, OperationResult(False, '人工结束'))
    assert '已停止：人工结束' in lines[1]
    assert '城郊幻境 · 跑刀 · 高危' in lines[2]
    assert '分图统计' not in '\n'.join(lines)
    app.ctx.push_service.push_async.assert_called_once()
    content = app.ctx.push_service.push_async.call_args.kwargs['content']
    assert '入场 2 次 · 成功 1 局 · 失败 0 局 · 跳过 0 局 · 未完成 1 局' in content
    assert all(line in content for line in lines[1:-1])


def test_manual_stop_before_entry_does_not_push() -> None:
    """从未入场时只写结束日志，不推送。"""
    app = _app()
    lines = _finish(app, OperationResult(False, '人工结束'))
    assert '入场 0 次' in '\n'.join(lines)
    app.ctx.push_service.push_async.assert_not_called()


def test_notify_switch_off_still_skips() -> None:
    """通知总开关关闭时人工停止也不推送。"""
    app = _app()
    app.ctx.notify_config.enable_notify = False
    app._stats.start_round(1)
    _finish(app, OperationResult(False, '人工结束'))
    app.ctx.push_service.push_async.assert_not_called()


def test_merged_summary_arrives_before_framework_notification_and_resets_between_tasks() -> None:
    """框架发应用通知时合并摘要已入池；下次初始化失败也不沿用上次结果。"""
    app = _app(detail=NotifyDetailMode.MERGE.value.value)
    app.ctx.controller.background_mode = False
    app.ctx.run_context.is_context_stop = False
    pool = app.ctx.run_context.notify_pool

    def run() -> OperationResult:
        app._stats.start_round(1)
        app._stats.set_outcome(OUTCOME_SUCCESS)
        app._stats.record_sale(700)
        app.success_rounds = 1
        app.last_return_status = '已返回贝果入口'
        result = OperationResult(True, app.decide_success_rounds().status)
        app.after_operation_done(result)
        return result

    with (
        patch.object(bagel_app, 'log') as logger,
        patch.object(bagel_app, 'release_flow_inputs'),
        patch.object(bagel_app.ZApplication, 'execute', side_effect=run) as execute,
        patch('one_dragon.base.operation.application_base.send_application_notify') as send,
    ):
        send.side_effect = lambda *_: pool.add.assert_called_once()
        assert app.execute().success
        assert pool.method_calls[-1][0] == 'clear'
        assert '已达到成功局数上限 · 已返回贝果入口' in pool.add.call_args.kwargs['content']
        assert '齿轮硬币' not in pool.add.call_args.kwargs['content']
        execute.side_effect = None
        execute.return_value = OperationResult(False, '初始化失败')
        assert not app.execute().success
    pool.add.assert_called_once()
    lines = [call.args[0] % call.args[1:] for call in logger.info.call_args_list]
    assert sum('[贝果任务总结]' in line for line in lines) == 2
    assert '出售 1 次 · 共 700 齿轮硬币' in lines
    assert '已停止：初始化失败' in lines
    assert '入场 0 次' in lines[-2]


@pytest.mark.parametrize('status', BagelCheckKeycard.STOP_STATUSES)
def test_missing_cards_before_entry_does_not_add_unfinished_round(status: str) -> None:
    """复现 #216，11 次入场后卡用完或需要先买卡时，不多记第 12 局。"""
    app = _app(MODE_KEYCARD)
    app.ctx.run_context.is_context_stop = False
    for outcome in [OUTCOME_SUCCESS] * 4 + [OUTCOME_FAILED] + [OUTCOME_UNSUPPORTED] * 6:
        app.attempts += 1
        app._stats.start_round(app.attempts)
        app._stats.set_outcome(outcome)
        app._close_round()
    with patch.object(bagel_app, 'BagelEnter') as enter:
        enter.return_value.card_stock = None
        enter.return_value.execute.return_value = OperationResult(True, status, bagel_app.KeycardStock({}, None))
        assert app.enter().status == app.STATUS_CARDS_OUT
    assert app._stats.current is None
    lines = _finish(app, OperationResult(True, app.STATUS_CARDS_OUT))
    assert '入场 11 次 · 成功 4 局 · 失败 1 局 · 跳过 6 局' in lines
    assert '未完成' not in '\n'.join(lines)
    assert app._route_recorder.append.call_count == 11


@pytest.mark.parametrize('context_stop', [False, True])
def test_pending_cancel_keeps_framework_status_and_one_summary(context_stop):
    app = _app(MODE_KEYCARD)
    app.ctx.run_context.is_context_stop = context_stop
    app._room_names = {'a': '甲'}
    app._buy_pending = {'a': (0, 1)}
    raw = OperationResult(False, '人工结束')

    def stop():
        app.after_operation_done(raw)
        assert raw.status == '人工结束'
        return raw

    with (
        patch.object(bagel_app.ZApplication, 'execute', side_effect=stop),
        patch.object(bagel_app.ZApplication, 'after_operation_done') as finish,
        patch.object(bagel_app, 'release_flow_inputs'),
        patch.object(bagel_app, 'log') as logger,
        patch.object(bagel_app.screenshot, 'save_screenshot') as save,
    ):
        result = app.execute()
    finish.assert_called_once_with(raw)
    assert raw.status == '人工结束' and not raw.success
    assert result.status.startswith('人工结束') and result.status.count('核对门禁卡和齿轮硬币') == 1
    lines = [call.args[0] % call.args[1:] for call in logger.info.call_args_list]
    assert sum('[贝果任务总结]' in line for line in lines) == 1
    assert sum('核对门禁卡和齿轮硬币' in line for line in lines) == 1
    logger.error.assert_not_called()
    save.assert_not_called()


def test_settlement_timeout_preserves_real_entry_and_preparation_time() -> None:
    app = _app()
    app.ctx.run_context.is_context_stop = False
    with patch.object(bagel_app, 'BagelEnter') as enter, patch.object(app._stats, 'clock', return_value=22.0):
        enter.return_value.card_stock = None
        enter.return_value.execute.return_value = OperationResult(True, '已进入城郊幻境高危')
        assert app.enter().is_success
    assert app._stats.current.started == 22.0
    result = OperationResult(False, '结算仓库超时')
    with patch.object(app, '_settle_warehouse', return_value=result):
        assert app.settle().is_fail
    lines = _finish(app, result)
    assert '已停止：结算仓库超时' in lines[1]
    assert '入场 1 次 · 成功 0 局 · 失败 0 局 · 跳过 0 局 · 未完成 1 局' in lines
    app._route_recorder.append.assert_not_called()


def test_rally_uses_actual_route_and_lists_skipped_and_unknown_separately() -> None:
    app = _app(MODE_RALLY, NotifyDetailMode.MERGE.value.value)
    app.ctx.run_context.is_context_stop = False
    app._room_names = {'a': '房间甲', 'b': '房间乙'}
    app._map_layers = []
    app._available_rooms = Mock(return_value=('a', 'b'))
    with patch.object(bagel_app, 'collect_round_garbage'), patch.object(bagel_app, 'BagelRouteWalker') as walker:
        for index, (map_id, room_id, outcome) in enumerate((
            (MAP_OUTSKIRTS, None, OUTCOME_SUCCESS), (MAP_OUTSKIRTS, 'a', OUTCOME_FAILED),
            (MAP_BLACKWATER, None, OUTCOME_UNSUPPORTED), (None, None, OUTCOME_FAILED),
        ), 1):
            app._stats.start_round(index)
            op = walker.return_value
            op.execute.return_value = OperationResult(True, walker.STATUS_DONE)
            op.spawn = Mock(map_id=map_id) if map_id else None
            op.last_map_id = map_id
            op.routes = [BagelRoute('r', '路线', 's')] if map_id == MAP_OUTSKIRTS else []
            op.cursor = 0
            op.keycard_room_id = room_id
            op.card_swiped = room_id is not None
            assert app.run_flow().is_success
            app._stats.set_outcome(outcome)
            app.ctx.run_context.is_context_stop = True
            app._close_round()
            app.ctx.run_context.is_context_stop = False
    lines = _finish(app, OperationResult(True, '已成功 1 局'))
    assert '拉力模式 · 高危' in lines[2] and MAP_OUTSKIRTS not in lines[2]
    assert '入场 4 次 · 成功 1 局 · 失败 2 局 · 跳过 1 局' in lines
    assert '城郊幻境 · 跑刀 · 成功 1 局' in lines
    assert '城郊幻境 · 开房卡 · 失败 1 局' in lines
    assert '黑水基地 · 跳过 1 局' in lines
    assert '未识别地图 · 失败 1 局' in lines
    assert '房间甲' in '\n'.join(lines) and '房间乙' not in '\n'.join(lines)
    app.ctx.push_service.push_async.assert_not_called()
    app.ctx.run_context.notify_pool.add.assert_called_once()
    assert '未识别地图 · 失败 1 局' in app.ctx.run_context.notify_pool.add.call_args.kwargs['content']
