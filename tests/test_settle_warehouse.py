"""正式结算的失败分支与开房卡出售保护。"""

from pathlib import Path
from unittest.mock import Mock

import pytest
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.base.operation.operation_round_result import OperationRoundResultEnum
from one_dragon.utils import cv2_utils

from bagel import app as bagel_app
from bagel.config import BagelConfig
from bagel.operation import settle
from bagel.operation.deposit import BagelDeposit
from bagel.operation.go_back import BagelReturn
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


def test_protected_only_sale_keeps_deposit_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """仅出售门禁卡的合法方案在开房卡下被过滤为空后，跳过出售、照常入仓，仓满时停止不卖旧库存。"""
    config = object.__new__(BagelConfig)
    config.get = {
        'mode': 'keycard', 'keycard_room': 'windworn_motel_2f',
        'clean_mode': 'custom', 'sell_items': {'门禁卡': ['S']},
    }.get
    config.validate()
    assert config.active_sell_items == {}

    for remaining, capacity in ((True, '100/100'), (False, '10/100'), (False, '100/100')):
        op = settle.BagelSettleWarehouse(Mock(), True, sell_items=config.active_sell_items)
        op.last_screenshot = Mock()
        first_status = BagelDeposit.STATUS_FULL if remaining else BagelDeposit.STATUS_DONE
        deposit = Mock(return_value=OperationResult(True, first_status))
        monkeypatch.setattr(op, '_deposit', deposit)
        monkeypatch.setattr(op, '_warehouse_ready', lambda: True)
        monkeypatch.setattr(op, '_settle_notice', lambda: None)
        monkeypatch.setattr(settle, 'safe_occupied_indices', lambda _, rem=remaining: (0,) if rem else ())
        monkeypatch.setattr(settle, 'reward_occupied_indices', lambda *_: ())
        monkeypatch.setattr(settle.screen, 'read_area', lambda *args, cap=capacity: cap)
        sale = Mock()
        monkeypatch.setattr(settle, 'BagelSellSafeItems', sale)

        assert op.sell_new_items().is_success
        assert not op.sale_completed and op.sale_coins is None
        sale.assert_not_called()
        result = op.deposit_remaining()
        deposit.assert_called_once_with()
        if remaining:
            assert result.is_fail and '仓库已满' in result.status
        else:
            assert result.is_success
            assert op.verify_warehouse_capacity().status == BagelDeposit.STATUS_DONE


def test_sell_new_items_waits_for_slow_warehouse(monkeypatch: pytest.MonkeyPatch) -> None:
    op = settle.BagelSettleWarehouse(Mock(), False)
    monkeypatch.setattr(op, '_settle_notice', lambda: None)
    monkeypatch.setattr(op, '_warehouse_ready', Mock(side_effect=[False] * 7 + [True]))
    for _ in range(7):
        assert op.sell_new_items().result == OperationRoundResultEnum.WAIT
    assert op.sell_new_items().status == '跳过出售'


@pytest.fixture
def reward_only(monkeypatch: pytest.MonkeyPatch) -> settle.BagelSettleWarehouse:
    """保留实拍撤离奖励，把安全箱替换为空箱。"""
    screens = Path(__file__).resolve().parents[1] / 'docs/materials/screens'
    op = settle.BagelSettleWarehouse(Mock(), True)
    op.last_screenshot = cv2_utils.read_image(str(screens / 'warehouse_after_settle.webp'))
    empty = cv2_utils.read_image(str(screens / 'warehouse_after_deposit.webp'))
    op.last_screenshot[830:960] = empty[830:960]
    op.ctx.ocr_service.get_ocr_result_list.return_value = [Mock(data='撤离奖励', x=0, y=0)]
    monkeypatch.setattr(op, '_warehouse_ready', lambda: True)
    monkeypatch.setattr(op, '_settle_notice', lambda: None)
    return op


def test_reward_only_sale_then_full_warehouse(monkeypatch: pytest.MonkeyPatch, reward_only) -> None:
    op = reward_only
    sale = Mock()
    sale.STATUS_DONE = settle.BagelSellSafeItems.STATUS_DONE
    sale.return_value.execute.return_value = OperationResult(True, sale.STATUS_DONE, data={'sale_coins': 40000})
    monkeypatch.setattr(settle, 'BagelSellSafeItems', sale)
    monkeypatch.setattr(settle.screen, 'read_area', lambda *_: '全部(280/280)')
    monkeypatch.setattr(op, '_deposit', lambda: OperationResult(True, BagelDeposit.STATUS_EMPTY))
    assert op.sell_new_items().status == '已出售本局物品'
    _, planned, occupied = sale.call_args.args
    assert occupied == (5,) and [s.center.tuple() for s in planned] == [(267, 230)]
    op.ctx.ocr_service.get_ocr_result_list.return_value[0].data = '背包(0/20)'
    assert op.deposit_remaining().is_success
    assert op.clean_after_deposit().is_success
    assert op.deposit_after_sale().is_success
    result = op.verify_warehouse_capacity()
    assert result.is_success and result.status == BagelDeposit.STATUS_DONE
    assert result.data == {'sale_completed': True, 'sale_coins': 40000, 'warehouse_capacity': (280, 280), 'reward_reserve': 0}


@pytest.mark.parametrize('used', [279, 280])
def test_retained_reward_needs_room_before_return(monkeypatch: pytest.MonkeyPatch, reward_only, used: int) -> None:
    op = reward_only
    op.sell_items = {'材料': ('S',)}
    monkeypatch.setattr(settle.screen, 'read_area', lambda *_: f'全部({used}/280)')
    sale = Mock()
    monkeypatch.setattr(settle, 'BagelSellSafeItems', sale)
    monkeypatch.setattr(settle, 'BagelCleanWarehouse', sale)
    assert op.sell_new_items().status == '跳过出售'

    deposit = BagelDeposit(op.ctx, return_on_remaining=True)
    deposit.last_screenshot = op.last_screenshot
    monkeypatch.setattr(deposit, '_warehouse_ready', lambda: True)
    monkeypatch.setattr(deposit, '_settle_notice', lambda: None)
    monkeypatch.setattr(deposit, '_warehouse_count', lambda: used)
    click = Mock()
    monkeypatch.setattr(deposit, 'round_by_find_and_click_area', click)
    result = deposit.prepare_and_click()
    assert result.is_success and result.status == BagelDeposit.STATUS_EMPTY
    click.assert_not_called()
    monkeypatch.setattr(op, '_deposit', lambda: OperationResult(True, result.status))
    assert op.deposit_remaining().is_success
    assert op.clean_after_deposit().is_success
    verified = op.verify_warehouse_capacity()
    sale.assert_not_called()
    if used == 280:
        assert verified.is_fail and '空位不足' in verified.status
    else:
        assert verified.is_success and verified.data['warehouse_capacity'] == (280, 280)


def test_starting_reward_skips_planning_and_only_transfers(monkeypatch: pytest.MonkeyPatch, reward_only) -> None:
    op = settle.BagelSettleWarehouse(reward_only.ctx, True, starting=True)
    op.last_screenshot = reward_only.last_screenshot
    monkeypatch.setattr(settle, 'plan_safe_sale', Mock(side_effect=AssertionError))
    transfer = Mock()
    transfer.return_value.execute.return_value = OperationResult(True, '携带物已全部转存', data={'moved': 0})
    monkeypatch.setattr(settle, 'BagelStoreCarried', transfer)
    assert op.sell_new_items().status == '跳过出售'
    assert op.deposit_remaining().is_success
    transfer.return_value.execute.assert_called_once()
    assert op.clean_after_deposit().is_success and not op.sale_completed


def test_return_confirms_automatic_reward_transfer_once(monkeypatch: pytest.MonkeyPatch) -> None:
    op = BagelReturn(Mock())
    visible = {'撤离奖励标题'}
    monkeypatch.setattr(op, '_has', lambda area, _: area in visible)
    monkeypatch.setattr(op, '_arrival_status', lambda: None)
    click = Mock(return_value=op.round_success('撤离奖励确认'))
    monkeypatch.setattr(op, 'round_by_find_and_click_area', click)
    assert op.wait_entry().result == OperationRoundResultEnum.WAIT
    click.assert_not_called()
    visible.add('撤离奖励说明')
    assert op.wait_entry().result == OperationRoundResultEnum.WAIT
    assert op.wait_entry().is_fail
    click.assert_called_once()
    assert click.call_args.args[-1] == '撤离奖励确认'


def test_sell_new_items_before_deposit_and_starting_never_sells(monkeypatch: pytest.MonkeyPatch) -> None:
    """正式结算先逐格卖本局命中项再入仓；启动转存（starting=True）绝不触发出售。"""
    from one_dragon.base.geometry.point import Point

    from bagel.vision.sale_preview import PlannedSaleSlot

    planned = (PlannedSaleSlot(1, Point(371, 897), 'S', '贵重物品', None),)
    op = settle.BagelSettleWarehouse(Mock(), True, sell_items={'贵重物品': ('S',)})
    op.last_screenshot = Mock()
    monkeypatch.setattr(op, '_warehouse_ready', lambda: True)
    monkeypatch.setattr(op, '_settle_notice', lambda: None)
    monkeypatch.setattr(settle, 'plan_safe_sale', lambda *_: ((0, 1), planned))
    sale_op = Mock()
    sale_op.STATUS_DONE = settle.BagelSellSafeItems.STATUS_DONE
    sale_op.return_value.execute.return_value = OperationResult(
        True, settle.BagelSellSafeItems.STATUS_DONE, data={'sale_coins': 180000, 'sold_count': 1},
    )
    monkeypatch.setattr(settle, 'BagelSellSafeItems', sale_op)
    monkeypatch.setattr(op, '_deposit', Mock(return_value=OperationResult(True, BagelDeposit.STATUS_DONE)))
    monkeypatch.setattr(settle, 'safe_occupied_indices', lambda _: ())
    monkeypatch.setattr(settle, 'reward_occupied_indices', lambda *_: ())
    monkeypatch.setattr(settle.screen, 'read_area', lambda *args: '全部(216/280)')

    assert op.sell_new_items().is_success
    sale_op.assert_called_once_with(op.ctx, planned, (0, 1))
    assert op.sale_completed is True and op.sale_coins == 180000
    assert op.deposit_remaining().is_success
    verified = op.verify_warehouse_capacity()
    assert verified.is_success and verified.data['sale_completed'] is True and verified.data['sale_coins'] == 180000

    # 启动转存即使传入 auto_clean=True 也强制只入仓、不出售
    start_op = settle.BagelSettleWarehouse(Mock(), True, starting=True)
    sale_op.reset_mock()
    assert start_op.auto_clean is False
    assert start_op.sell_new_items().status == '跳过出售'
    sale_op.assert_not_called()

    # 若本局安全箱物品全部命中出售范围，售完后安全箱已空，入仓返回 STATUS_EMPTY 仍计 STATUS_DONE
    all_sold = settle.BagelSettleWarehouse(Mock(), True, sell_items={'贵重物品': ('S',)})
    all_sold.last_screenshot = Mock()
    monkeypatch.setattr(all_sold, '_warehouse_ready', lambda: True)
    monkeypatch.setattr(all_sold, '_settle_notice', lambda: None)
    monkeypatch.setattr(settle, 'plan_safe_sale', lambda *_: ((1,), planned))
    monkeypatch.setattr(settle, 'BagelSellSafeItems', sale_op)
    monkeypatch.setattr(all_sold, '_deposit', Mock(return_value=OperationResult(True, BagelDeposit.STATUS_EMPTY)))
    assert all_sold.sell_new_items().is_success
    assert all_sold.deposit_remaining().is_success
    verified_all = all_sold.verify_warehouse_capacity()
    assert verified_all.is_success and verified_all.status == BagelDeposit.STATUS_DONE
    assert verified_all.data['sale_completed'] is True and verified_all.data['sale_coins'] == 180000

    # 若本局安全箱物品均不在出售范围且仓库已满，不触发出售、直接报仓满停止，保护旧库存
    keep_only = settle.BagelSettleWarehouse(Mock(), True, sell_items={'贵重物品': ('S',)})
    keep_only.last_screenshot = Mock()
    sale_op.reset_mock()
    monkeypatch.setattr(keep_only, '_warehouse_ready', lambda: True)
    monkeypatch.setattr(keep_only, '_settle_notice', lambda: None)
    monkeypatch.setattr(settle, 'plan_safe_sale', lambda *_: ((0, 1), ()))
    monkeypatch.setattr(settle, 'BagelSellSafeItems', sale_op)
    monkeypatch.setattr(keep_only, '_deposit', Mock(return_value=OperationResult(True, BagelDeposit.STATUS_FULL)))
    assert keep_only.sell_new_items().status == '跳过出售'
    sale_op.assert_not_called()
    full_res = keep_only.deposit_remaining()
    assert full_res.is_fail and '仓库已满' in full_res.status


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


def test_zero_item_rounds_count_success_clear_failures_and_respect_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """结算 0 件计成功且清零连续失败；上限为 0 时连续 0 件也不提前停。"""
    app = _counting_app(monkeypatch, 2, [BagelDeposit.STATUS_EMPTY, BagelDeposit.STATUS_EMPTY])
    app.consecutive_failures = 2
    for attempt in (1, 2):
        app._stats.start_round(attempt)
        assert app.settle().is_success
        assert app.consecutive_failures == 0
        assert app._stats.current is not None and app._stats.current.outcome == bagel_app.stats.OUTCOME_SUCCESS
        app._stats.finish_round()
        decision = app.decide_success_rounds()
        assert decision.is_success
        assert decision.status == ('继续入场' if attempt == 1 else '已成功 2 局')
    assert app.success_rounds == 2

    unlimited = _counting_app(monkeypatch, 0, [BagelDeposit.STATUS_EMPTY] * 4)
    for _ in range(4):
        assert unlimited.settle().is_success
        assert unlimited.decide_success_rounds().status == '继续入场'
    assert unlimited.success_rounds == 4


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
    monkeypatch.setattr(settle, 'reward_occupied_indices', lambda *_: ())
    monkeypatch.setattr(settle.screen, 'read_area', lambda *args: '全部(279/280)')
    res_full = op.verify_warehouse_capacity()
    assert res_full.is_success and res_full.data['warehouse_capacity'] == (279, 280)

    monkeypatch.setattr(settle.screen, 'read_area', lambda *args: '门禁卡(12/280)')
    res_partial = op.verify_warehouse_capacity()
    assert res_partial.is_success and res_partial.data['warehouse_capacity'] is None


def test_decide_defeat_rounds_closes_round_on_all_stopping_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    """失败结算后达到上限、门禁卡用完或买卡异常停仓时，都必须写路线记录并发失败通知。"""
    from one_dragon.base.config.notify_config import NotifyDetailMode

    for branch in ('limit', 'cards_out', 'card_error'):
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
        assert result.is_fail is (branch != 'cards_out'), branch
        assert len(recorded) == 1 and app._stats.finished_rounds == 1
        ctx.push_service.push_async.assert_called_once()
        pushed = ctx.push_service.push_async.call_args.kwargs
        assert '第 1 次入场 · 失败' in pushed['content'] and pushed['image'] is settle_img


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

    assert app.enter().is_success and app.attempts == 1
    assert app._stats.current is not None and app._stats.current.attempt == 1
    assert app.check_spawn().status == bagel_app.BagelOperation.STATUS_DEFEATED
    app._stats.set_outcome(bagel_app.stats.OUTCOME_FAILED)
    first_round = app._stats.finish_round()
    assert first_round is not None and first_round.attempt == 1

    assert app.enter().is_success and app.attempts == 2
    assert app._stats.current is not None and app._stats.current.attempt == 2


def test_warehouse_sell_mode_preserves_legacy_bulk_clean_and_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """保留的旧版批量出售模式：先入仓，仓满时执行 BagelCleanWarehouse 腾位并重试入仓一次。"""
    from bagel.defs import SELL_MODE_WAREHOUSE

    op = settle.BagelSettleWarehouse(
        Mock(),
        True,
        sell_mode=SELL_MODE_WAREHOUSE,
        filter_groups=(('筛选-贵重物品', '筛选-S'),),
        sell_due=False,
    )
    op.last_screenshot = Mock()
    monkeypatch.setattr(op, 'screenshot', lambda: None)
    monkeypatch.setattr(op, '_warehouse_ready', lambda: True)
    deposit_results = iter([
        OperationResult(True, BagelDeposit.STATUS_FULL),
        OperationResult(True, BagelDeposit.STATUS_DONE),
    ])
    deposit_calls: list[bool] = []

    def fake_deposit(retry: bool = False) -> OperationResult:
        deposit_calls.append(retry)
        return next(deposit_results)

    monkeypatch.setattr(op, '_deposit', fake_deposit)
    safe_states = iter([(0,), ()])
    monkeypatch.setattr(settle, 'safe_occupied_indices', lambda _sc: next(safe_states))
    cap_texts = iter(['全部(280/280)', '全部(275/280)'])
    monkeypatch.setattr(settle.screen, 'read_area', lambda *_args: next(cap_texts))

    clean_op = Mock()
    clean_op.STATUS_DONE = settle.BagelCleanWarehouse.STATUS_DONE
    clean_op.STATUS_SKIPPED = settle.BagelCleanWarehouse.STATUS_SKIPPED
    clean_op.return_value.execute.return_value = OperationResult(
        True, settle.BagelCleanWarehouse.STATUS_DONE, data={'sale_coins': 250000},
    )
    monkeypatch.setattr(settle, 'BagelCleanWarehouse', clean_op)

    assert op.sell_new_items().status == '跳过出售'
    assert op.deposit_remaining().is_success and op.retry_deposit is True
    assert op.clean_after_deposit().is_success and op.sale_completed is True and op.sale_coins == 250000
    clean_op.assert_called_once_with(op.ctx, ('筛选-贵重物品', '筛选-S'), allow_safe_items=True)
    assert op.deposit_after_sale().is_success and deposit_calls == [False, True]
    verified = op.verify_warehouse_capacity()
    assert verified.is_success and verified.data == {
        'sale_completed': True,
        'sale_coins': 250000,
        'warehouse_capacity': (275, 280),
        'reward_reserve': 0,
    }


def test_app_settle_warehouse_tracks_interval_only_in_warehouse_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """BagelApp 仅在批量出售模式下按 sell_interval 累计与清零 rounds_since_sell。"""
    from bagel.defs import SELL_MODE_WAREHOUSE

    app = bagel_app.BagelApp(Mock(), Mock(), Mock())
    app.config = Mock(
        auto_clean_warehouse=True,
        sell_mode=SELL_MODE_WAREHOUSE,
        sell_interval=2,
        clean_filter_groups=Mock(return_value=(('筛选-贵重物品', '筛选-S'),)),
    )
    captured_kwargs: list[dict[str, object]] = []
    outcomes = iter([
        OperationResult(True, BagelDeposit.STATUS_DONE, data={'sale_completed': False, 'sale_coins': None}),
        OperationResult(True, BagelDeposit.STATUS_DONE, data={'sale_completed': True, 'sale_coins': 120000}),
    ])

    class _StubSettle:
        STATUS_DONE = BagelDeposit.STATUS_DONE

        def __init__(self, _ctx, _auto_clean, **kwargs) -> None:
            captured_kwargs.append(kwargs)
            self.pre_deposit_screenshot = None

        def execute(self) -> OperationResult:
            return next(outcomes)

    monkeypatch.setattr(bagel_app, 'BagelSettleWarehouse', _StubSettle)

    assert app._settle_warehouse(finishing=False).success
    assert captured_kwargs[0]['sell_mode'] == SELL_MODE_WAREHOUSE
    assert captured_kwargs[0]['sell_due'] is False
    assert app.rounds_since_sell == 1

    assert app._settle_warehouse(finishing=False).success
    assert captured_kwargs[1]['sell_due'] is True
    assert app.rounds_since_sell == 0


@pytest.mark.parametrize(('used', 'count', 'ok'), [(280, 1, False), (276, 5, False), (275, 5, True)])
def test_starting_settlement_retains_reward_check_when_return_text_disappears(
    monkeypatch: pytest.MonkeyPatch, reward_only, used: int, count: int, ok: bool,
) -> None:
    from bagel.operation import enter
    from bagel.vision.slots import WAREHOUSE_REWARD_CENTERS

    screen = reward_only.last_screenshot
    for center in WAREHOUSE_REWARD_CENTERS[1:count]:
        screen[170:288, center.x - 50:center.x + 50] = screen[170:288, 217:317]
    op = enter.BagelEnter(reward_only.ctx, allow_clear_loadout=True)
    op.last_screenshot = screen
    monkeypatch.setattr(op, 'screenshot', Mock())
    monkeypatch.setattr(op, '_has', lambda name, _: name in ('放入仓库', '返回研究站'))
    monkeypatch.setattr(enter, 'warehouse_sale_state', lambda *_: None)
    monkeypatch.setattr(enter, 'read_carried_backpack', lambda *_: 0)
    monkeypatch.setattr(enter, 'read_area', lambda *_: f'全部({used}/280)')
    monkeypatch.setattr(settle.screen, 'read_area', enter.read_area)
    back = Mock()
    back.return_value.execute.return_value = OperationResult(True, '已返回')
    monkeypatch.setattr(enter, 'BagelReturn', back)

    def verify(child):
        child.last_screenshot = screen
        child._warehouse_ready = lambda: True
        child._has = lambda *_: False
        assert child.starting and not child.auto_clean
        result = child.verify_warehouse_capacity()
        if result.is_success:
            assert result.data['reward_reserve'] == count
            assert result.data['warehouse_capacity'] == (280, 280)
        return OperationResult(result.is_success, result.status, data=result.data)

    monkeypatch.setattr(settle.BagelSettleWarehouse, 'execute', verify)
    result = op.handle_starting_warehouse()
    assert result.is_success == ok
    if not ok:
        assert '空位不足' in result.status
    assert back.call_count == int(ok)


@pytest.mark.parametrize('coins', [40000, None])
def test_confirmed_sale_counted_when_deposit_fails(
    monkeypatch: pytest.MonkeyPatch, reward_only, coins: int | None,
) -> None:
    app = bagel_app.BagelApp(reward_only.ctx, Mock(), Mock())
    app.config = Mock(sell_mode='safe', auto_clean_warehouse=True, max_success_rounds=0)
    app._stats.start_round(1)
    sale = Mock()
    sale.STATUS_DONE = settle.BagelSellSafeItems.STATUS_DONE
    sale.return_value.execute.return_value = OperationResult(True, sale.STATUS_DONE, data={'sale_coins': coins})
    monkeypatch.setattr(settle, 'BagelSellSafeItems', sale)
    monkeypatch.setattr(reward_only, '_deposit', lambda: OperationResult(True, BagelDeposit.STATUS_FULL))

    def execute():
        assert reward_only.sell_new_items().is_success
        result = reward_only.deposit_remaining()
        return OperationResult(result.is_success, result.status)

    monkeypatch.setattr(reward_only, 'execute', execute)
    monkeypatch.setattr(bagel_app, 'BagelSettleWarehouse', lambda *args, **kwargs: reward_only)
    result = app.settle()
    assert result.is_fail and '仓库已满' in result.status
    assert app.success_rounds == 0 and app._stats.sale_count == 1
    assert app._stats.sale_coins == (coins or 0) and app._stats.sale_unknown == int(coins is None)
    assert app._stats.sale_summary()
    monkeypatch.setattr(settle.BagelOperation, 'handle_init', Mock())
    reward_only.handle_init()
    assert not reward_only.sale_confirmed
