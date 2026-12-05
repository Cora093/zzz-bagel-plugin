"""正式结算的失败分支与开房卡出售保护。"""

from unittest.mock import Mock

import pytest
from one_dragon.base.operation.operation_base import OperationResult

from bagel import app as bagel_app
from bagel.config import BagelConfig
from bagel.operation import settle
from bagel.operation.deposit import BagelDeposit
from bagel.operation.organize_backpack import BagelOrganizeBackpack


def test_defeat_during_exit_organize_uses_failure_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """在整理阶段阵亡，沿用阵亡帧和失败边，成功分支不能再读 HUD 或退出。"""
    app = bagel_app.BagelApp(Mock(), Mock(), Mock())
    app._round_needs_organize = True
    app._init_network()
    app._current_node = app._node_map['正常局退出']
    organizer = BagelOrganizeBackpack(Mock())
    organizer.last_screenshot_time = 12.0
    organizer.last_screenshot = Mock()
    organizer._previous_round_result = organizer.round_fail(organizer.STATUS_DEFEATED)
    failure = organizer.close_backpack()
    organizer.ctx.controller.screenshot.assert_not_called()
    monkeypatch.setattr(organizer, 'execute', lambda: OperationResult(False, failure.status))
    monkeypatch.setattr(bagel_app, 'BagelOrganizeBackpack', lambda *args, **kwargs: organizer)
    monkeypatch.setattr(bagel_app, 'release_flow_inputs', Mock())
    exit_op = Mock()
    monkeypatch.setattr(bagel_app, 'BagelExit', exit_op)
    read_income = Mock()
    monkeypatch.setattr(app, '_record_round_income', read_income)

    result = app.exit_after_success()
    assert result.is_fail and result.status == organizer.STATUS_DEFEATED
    assert app._get_next_node(result).cn == '失败局退出'
    assert app.last_screenshot is organizer.last_screenshot
    assert app.last_screenshot_time == 12.0
    read_income.assert_not_called()
    exit_op.assert_not_called()

    app._previous_round_result = result
    exit_op.return_value.execute.return_value = OperationResult(True, '已到结算仓库')
    save_frame = Mock(return_value=None)
    monkeypatch.setattr(bagel_app.screenshot, 'save_screenshot', save_frame)
    assert app.exit_after_defeat().is_success
    save_frame.assert_called_once_with(app.ctx, organizer.last_screenshot, 'BagelApp')
    read_income.assert_called_once_with(read_hud=False)
    assert app.consecutive_failures == 1 and app.success_rounds == 0


@pytest.mark.parametrize('capacity', ['10/100', '100/100'])
@pytest.mark.parametrize('remaining', [False, True])
def test_protected_only_sale_keeps_deposit_checks(
    capacity: str, remaining: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """仅出售门禁卡的合法方案被过滤为空后，保留满仓、残留复核和计数规则。"""
    config = object.__new__(BagelConfig)
    config.get = {
        'mode': 'keycard', 'keycard_room': 'windworn_motel_2f',
        'clean_mode': 'custom', 'clean_steps': [{'types': ['门禁卡'], 'qualities': ['S']}],
    }.get
    config.validate()
    op = settle.BagelSettleWarehouse(Mock(), True, filter_groups=config.clean_filter_groups())
    first_status = BagelDeposit.STATUS_FULL if remaining else BagelDeposit.STATUS_DONE
    deposit = Mock(return_value=OperationResult(True, first_status))
    monkeypatch.setattr(op, '_deposit', deposit)
    monkeypatch.setattr(op, '_warehouse_ready', lambda: True)
    monkeypatch.setattr(settle, 'safe_occupied_indices', lambda _: (0,) if remaining else ())
    monkeypatch.setattr(settle.screen, 'read_area', lambda *args: capacity)
    sale = Mock()
    monkeypatch.setattr(settle, 'BagelCleanWarehouse', sale)

    assert op.deposit_first().is_success
    assert op.clean_after_deposit().is_success
    assert not op.sale_completed and op.sale_coins is None
    sale.assert_not_called()
    result = op.deposit_after_sale()
    if remaining:
        assert result.is_fail
        assert deposit.call_count == 2
        deposit.assert_called_with(retry=True)
    else:
        deposit.assert_called_once_with()
        assert result.is_success
        assert op.verify_warehouse_capacity().status == BagelDeposit.STATUS_DONE


def _counting_app(monkeypatch: pytest.MonkeyPatch, max_success: int, statuses: list[str]) -> bagel_app.BagelApp:
    """按给定的入仓结果依次返回结算成功；跑刀模式、出售间隔 5。"""
    app = bagel_app.BagelApp(Mock(), Mock(), Mock())
    app.config = Mock(
        max_success_rounds=max_success, sell_interval=5, auto_clean_warehouse=True, is_keycard=False,
    )
    results = iter(OperationResult(True, status) for status in statuses)
    settle_op = Mock()
    settle_op.return_value.execute.side_effect = lambda: next(results)
    monkeypatch.setattr(bagel_app, 'BagelSettleWarehouse', settle_op)
    return app


def test_zero_item_round_counts_success_without_sale(monkeypatch: pytest.MonkeyPatch) -> None:
    """路线走完、结算 0 件也计成功；出售累计不变，达到上限就结束。"""
    app = _counting_app(monkeypatch, 2, [BagelDeposit.STATUS_EMPTY, BagelDeposit.STATUS_EMPTY])
    app.rounds_since_sell = 4
    for attempt in (1, 2):
        app._stats.start_round(attempt)
        assert app.settle().is_success
        assert app._stats.current is not None and app._stats.current.outcome == bagel_app.stats.OUTCOME_SUCCESS
        app._stats.finish_round()
        decision = app.decide_success_rounds()
        assert decision.is_success
        assert decision.status == ('继续入场' if attempt == 1 else '已成功 2 局')
    assert app.success_rounds == 2 and app.rounds_since_sell == 4


def test_unlimited_zero_item_rounds_never_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    """成功上限 0 时，连续四局 0 件都计成功并继续，不再有三局停止条件。"""
    app = _counting_app(monkeypatch, 0, [BagelDeposit.STATUS_EMPTY] * 4)
    for _ in range(4):
        assert app.settle().is_success
        assert app.decide_success_rounds().status == '继续入场'
    assert app.success_rounds == 4


def test_zero_item_success_clears_consecutive_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    """先有连续失败，再正常走完并以 0 件结算：连续失败清零。"""
    app = _counting_app(monkeypatch, 0, [BagelDeposit.STATUS_EMPTY])
    app.consecutive_failures = 2
    assert app.settle().is_success
    assert app.consecutive_failures == 0


def test_failure_limit_ignores_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """连续失败上限只看连续失败局数，不分路线：同一路线失败夹着其他路线的成功不会触发停止。"""
    app = _counting_app(monkeypatch, 0, [BagelDeposit.STATUS_DONE] * 5)
    app.config.max_consecutive_failures = 2
    route = Mock()
    route.name = '设备检修站 TOPS-默认'
    for _ in range(5):
        app._round_route = route
        app.consecutive_failures += 1  # 本路线失败一局
        assert app._defeat_limit_subject() is None
        assert app.settle().is_success  # 其他路线成功一局
        assert app.consecutive_failures == 0
    app.consecutive_failures = 2
    assert app._defeat_limit_subject() == '连续失败 2 局'


def test_verify_warehouse_capacity_reports_full_tab_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """结算末尾读到「全部(x/y)」时返回仓库容量；非「全部」筛选返回 None 以免误当全仓。"""
    op = settle.BagelSettleWarehouse(Mock(), False)
    monkeypatch.setattr(op, '_warehouse_ready', lambda: True)
    monkeypatch.setattr(settle, 'safe_occupied_indices', lambda _: ())
    monkeypatch.setattr(settle.screen, 'read_area', lambda *args: '全部(279/280)')
    res_full = op.verify_warehouse_capacity()
    assert res_full.is_success and res_full.data['warehouse_capacity'] == (279, 280)

    monkeypatch.setattr(settle.screen, 'read_area', lambda *args: '门禁卡(12/280)')
    res_partial = op.verify_warehouse_capacity()
    assert res_partial.is_success and res_partial.data['warehouse_capacity'] is None


@pytest.mark.parametrize('branch', ['limit', 'cards_out', 'card_error'])
def test_decide_defeat_rounds_closes_round_on_all_stopping_branches(
    monkeypatch: pytest.MonkeyPatch, branch: str,
) -> None:
    """失败结算后达到上限、门禁卡用完或买卡异常停仓时，都必须写路线记录并发失败通知。"""
    from one_dragon.base.config.notify_config import NotifyDetailMode

    ctx = Mock()
    ctx.current_instance_idx = 0
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_app_need_notify.return_value = True
    ctx.notify_config.enable_notify = True
    ctx.notify_config.title = '测试通知'
    ctx.notify_config.merge_error_immediate_notify = False
    ctx.notify_config.get_app_detail_mode.return_value = NotifyDetailMode.ERROR_ONLY.value.value

    app = bagel_app.BagelApp(ctx, Mock(), Mock())
    app.config = Mock(
        mode='keycard', run_difficulty='高危', is_keycard=True,
        max_consecutive_failures=1 if branch == 'limit' else 3,
        keycard_reserve=0, auto_buy_keycard=False, buy_keycard_limit=10,
    )
    app.consecutive_failures = 1
    app.failure_reason = '贝果局内流程失败：卡位'
    app._round_failure = ('贝果局内流程失败', app.failure_reason)
    app._round_map_id = '城郊幻境'
    app._round_stop = (2, 'beacon')
    settle_img = Mock()
    app._round_settle_screenshot = settle_img
    app._stats.start_round(1)
    app._stats.set_outcome(bagel_app.stats.OUTCOME_FAILED)

    recorded: list[object] = []
    monkeypatch.setattr(app._route_recorder, 'append', recorded.append)
    if branch == 'cards_out':
        monkeypatch.setattr(app, '_card_decision', Mock(return_value=(True, app.STATUS_CARDS_OUT)))
    elif branch == 'card_error':
        monkeypatch.setattr(app, '_card_decision', Mock(return_value=(False, '仓库已满')))

    result = app.decide_defeat_rounds()
    assert result.is_fail is (branch != 'cards_out')
    assert len(recorded) == 1
    assert app._route_rounds == 1
    ctx.push_service.push_async.assert_called_once()
    pushed = ctx.push_service.push_async.call_args.kwargs
    assert '第 1 次入场 · 失败' in pushed['content']
    assert pushed['image'] is settle_img


def test_loading_defeat_advances_attempt_number_for_next_round(monkeypatch: pytest.MonkeyPatch) -> None:
    """加载期间已阵亡时本局已消耗入场序号，下一局不再复用「第 1 次入场」。"""
    app = bagel_app.BagelApp(Mock(), Mock(), Mock())
    app.config = Mock(
        is_keycard=False, map_name='黑水基地', run_difficulty='高危',
        auto_clean_warehouse=False, clean_filter_groups=Mock(return_value=()),
        max_consecutive_failures=3,
    )
    app.initial_clear_pending = False
    app.screenshot = Mock()  # type: ignore[method-assign]
    app.round_by_find_area = Mock(return_value=Mock(is_success=False))  # type: ignore[method-assign]
    enter_op = Mock()
    enter_op.card_stock = None
    enter_op.execute.return_value = OperationResult(True, '已进入黑水基地高危')
    monkeypatch.setattr(bagel_app, 'BagelEnter', Mock(return_value=enter_op))
    monkeypatch.setattr(bagel_app, 'is_bagel_result', lambda _op: True)

    first_enter = app.enter()
    assert first_enter.is_success
    assert app.attempts == 1
    assert app._stats.current is not None and app._stats.current.attempt == 1
    assert app.check_spawn().status == bagel_app.BagelOperation.STATUS_DEFEATED
    app._stats.set_outcome(bagel_app.stats.OUTCOME_FAILED)
    first_round = app._stats.finish_round()
    assert first_round is not None and first_round.attempt == 1

    # 下一局入场，序号递增为 2。
    second_enter = app.enter()
    assert second_enter.is_success
    assert app.attempts == 2
    assert app._stats.current is not None and app._stats.current.attempt == 2
