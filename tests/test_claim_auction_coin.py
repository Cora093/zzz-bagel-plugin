"""每日首次运行贝果主页面进入拍卖大亨领取 300000 竞拍硬币并返回的单元测试。"""

from __future__ import annotations

from unittest.mock import Mock, patch

import pytest
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.base.operation.operation_round_result import OperationRoundResultEnum

from bagel.app import BagelApp
from bagel.operation.claim_auction_coin import BagelClaimAuctionCoin
from bagel.operation.enter import BagelEnter
from bagel.run_record import BagelRunRecord


def _claim_op() -> BagelClaimAuctionCoin:
    """构造不依赖真实控制器的 BagelClaimAuctionCoin 实例。"""
    op = BagelClaimAuctionCoin(Mock())
    op.last_screenshot = object()
    op.last_screenshot_time = 1.0
    op.round_wait = Mock(side_effect=lambda status=None, wait=None: ('wait', status))
    op.round_retry = Mock(side_effect=lambda status=None, wait=None: ('retry', status))
    op.round_success = Mock(side_effect=lambda status=None, wait=None: ('success', status))
    op.round_fail = Mock(side_effect=lambda status=None, wait=None: ('fail', status))
    return op


def test_enter_auction_clicks_entry_on_hub() -> None:
    """停在主页面且存在拍卖大亨入口时，点击并等待前往空洞消失。"""
    op = _claim_op()
    op._at_main_page = Mock(return_value=True)
    op._has = Mock(side_effect=lambda area, screen=None: area == '拍卖大亨' and screen == '贝果计划-主页面')
    op.round_by_find_and_click_area = Mock(return_value=Mock(is_success=True))

    result = op.enter_auction()

    assert result == ('success', BagelClaimAuctionCoin.STATUS_ENTERED)
    op.round_by_find_and_click_area.assert_called_once_with(
        op.last_screenshot,
        '贝果计划-主页面',
        '拍卖大亨',
        until_not_find_all=[('贝果计划-主页面', '前往空洞')],
        pre_delay=0.15,
        success_wait=0.8,
        retry_wait=0.5,
    )


def test_enter_auction_skips_when_entry_missing() -> None:
    """主页面持续未见拍卖大亨入口时跳过，不阻塞正常跑图。"""
    op = _claim_op()
    op._at_main_page = Mock(return_value=True)
    op._has = Mock(return_value=False)

    for _ in range(3):
        assert op.enter_auction() == ('wait', '等待识别拍卖大亨入口')
    assert op.enter_auction() == ('success', BagelClaimAuctionCoin.STATUS_SKIPPED)


def test_confirm_daily_coins_with_popup_then_lobby() -> None:
    """弹出获得 300000 竞拍硬币后点击确定，再回到大厅界面完成确认。"""
    op = _claim_op()
    op._has = Mock(
        side_effect=lambda area, screen=None: (
            screen == '贝果-拍卖大亨' and area in ('获得标题', '获得货币')
        ),
    )
    op.round_by_find_and_click_area = Mock(return_value=Mock(is_success=True))

    assert op.confirm_daily_coins() == ('wait', '已点击每日竞拍硬币确认按钮')
    op.round_by_find_and_click_area.assert_called_once()

    op._has = Mock(
        side_effect=lambda area, screen=None: (
            screen == '贝果-拍卖大亨' and area in ('标题', '匹配')
        ),
    )
    assert op.confirm_daily_coins() == ('success', BagelClaimAuctionCoin.STATUS_CLAIMED)


def test_confirm_daily_coins_when_already_claimed_no_popup() -> None:
    """当天已在游戏内手动领过时无弹窗，在大厅短等 3 帧后直接返回。"""
    op = _claim_op()
    op._has = Mock(
        side_effect=lambda area, screen=None: (
            screen == '贝果-拍卖大亨' and area in ('标题', '匹配')
        ),
    )

    assert op.confirm_daily_coins() == ('wait', '等待确认拍卖大亨每日竞拍硬币弹窗')
    op.last_screenshot_time += 0.6
    assert op.confirm_daily_coins() == ('wait', '等待确认拍卖大亨每日竞拍硬币弹窗')
    op.last_screenshot_time += 0.6
    assert op.confirm_daily_coins() == ('success', BagelClaimAuctionCoin.STATUS_ALREADY_CLAIMED)


def test_return_to_hub_clicks_back_until_main_page() -> None:
    """在拍卖大亨大厅点击返回，确认回到贝果计划-主页面后结束。"""
    op = _claim_op()
    op._confirm_clicks = 1
    op._at_main_page = Mock(return_value=False)
    op._has = Mock(
        side_effect=lambda area, screen=None: (
            screen == '贝果-拍卖大亨' and area in ('标题', '匹配')
        ),
    )
    op.round_by_click_area = Mock(return_value=Mock(is_success=True))

    assert op.return_to_hub() == ('wait', '已点击拍卖大亨返回，等待回到贝果主页面')
    op.round_by_click_area.assert_called_once_with('贝果-拍卖大亨', '返回', pre_delay=0.15)

    op._at_main_page = Mock(return_value=True)
    assert op.return_to_hub() == ('success', BagelClaimAuctionCoin.STATUS_CLAIMED)


def test_lobby_needs_three_consecutive_fresh_frames() -> None:
    op = _claim_op()
    for stamp, lobby in [(1, True), (2, True), (3, False), (4, True), (4, True), (5, True), (6, True)]:
        op.last_screenshot_time = stamp
        op._has = lambda area, screen, lobby=lobby: lobby and area in ('标题', '匹配')
        assert op.confirm_daily_coins()[0] == ('success' if stamp == 6 else 'wait')


def test_late_popup_counts_as_claimed_after_return() -> None:
    op = _claim_op()
    op._at_main_page = Mock(side_effect=[False, False, True])
    op.round_by_find_and_click_area = Mock(return_value=Mock(is_success=True))
    op.round_by_click_area = Mock(return_value=Mock(is_success=True))
    op._has = lambda area, screen: area in ('获得标题', '获得货币')
    assert op.return_to_hub()[0] == 'wait'
    op._has = lambda area, screen: area in ('标题', '匹配')
    assert op.return_to_hub()[0] == 'wait'
    assert op.return_to_hub() == ('success', BagelClaimAuctionCoin.STATUS_CLAIMED)
    op.round_by_find_and_click_area.assert_called_once()
    op.round_by_click_area.assert_called_once()


def _enter() -> BagelEnter:
    op = BagelEnter(Mock(), claim_daily_auction_coin=True)
    op.ctx.run_context.is_context_stop = False
    op.screenshot = Mock()
    op._at_main_page = Mock(return_value=True)
    op._hub_in_progress = Mock(return_value=False)
    op.need_check_game_win = False
    op._init_network()
    op._current_node = op._node_map['领取每日竞拍硬币']
    return op


@pytest.mark.parametrize(('status', 'recorded'), [
    (BagelClaimAuctionCoin.STATUS_SKIPPED, False),
    (BagelClaimAuctionCoin.STATUS_CLAIMED, True),
    (BagelClaimAuctionCoin.STATUS_ALREADY_CLAIMED, True),
])
def test_only_completed_checks_mark_the_game_day(status: str, recorded: bool) -> None:
    op = _enter()
    with patch.object(BagelClaimAuctionCoin, 'execute', return_value=OperationResult(True, status)):
        result = op.claim_daily_auction_coin_step()
    assert op._get_next_node(result).cn == '打开贝果选图'
    assert op.auction_coin_claimed is recorded


def test_recovery_waits_for_known_page_and_only_returns_from_lobby() -> None:
    op = _enter()
    with patch.object(BagelClaimAuctionCoin, 'execute', return_value=OperationResult(False, '执行超时')):
        recovery = op._get_next_node(op.claim_daily_auction_coin_step())
    assert recovery is not None and recovery.timeout_seconds > 0
    op._current_node = recovery
    op._reset_status_for_new_node()
    op._at_main_page.return_value = False
    op.round_by_click_area = Mock(return_value=op.round_success())
    for visible in ((), ('标题',), ('标题', '匹配', '获得标题'), ('标题', '匹配', '获得货币'), ('标题', '匹配', '获得标题', '获得货币')):
        op._has = lambda area, screen, visible=visible: area in visible
        assert recovery.op_method(op).result == OperationRoundResultEnum.WAIT
        op.round_by_click_area.assert_not_called()
    op._has = lambda area, screen: area in ('标题', '匹配')
    for _ in range(2):
        assert recovery.op_method(op).result == OperationRoundResultEnum.WAIT
    op.round_by_click_area.assert_called_once_with('贝果-拍卖大亨', '返回', pre_delay=0.15)
    op._at_main_page.return_value = True
    assert op._get_next_node(recovery.op_method(op)).cn == '打开贝果选图'
    assert op.auction_coin_claimed is False


def test_only_hub_can_resume_entry_after_failure() -> None:
    op = _enter()
    with patch.object(BagelClaimAuctionCoin, 'execute', return_value=OperationResult(False, '执行超时')):
        op._current_node = op._get_next_node(op.claim_daily_auction_coin_step())
    op._reset_status_for_new_node()
    op.round_by_click_area = Mock()
    result = op.recover_auction()
    assert result.is_success and op._get_next_node(result).cn == '打开贝果选图'
    op._at_main_page.return_value = False
    op._current_node_start_time = 0
    result = op._execute_one_round()
    assert result.is_fail and op._get_next_node(result) is None
    op.round_by_click_area.assert_not_called()


@pytest.mark.parametrize('status', ['人工结束', '异常', '初始化失败', '区域未配置 返回', '未知失败'])
def test_stop_or_internal_error_does_not_start_recovery(status: str) -> None:
    op = _enter()
    with patch.object(BagelClaimAuctionCoin, 'execute', return_value=OperationResult(False, status)):
        result = op.claim_daily_auction_coin_step()
    assert result.is_fail and op._get_next_node(result) is None
    assert op.auction_coin_claimed is False


def test_run_record_daily_auction_coin_flag(tmp_path) -> None:
    """运行记录按游戏刷新日期判定当天是否已领取竞拍硬币。"""
    record = BagelRunRecord.__new__(BagelRunRecord)
    record.data = {}
    record.save = Mock()
    record.update = lambda k, v, save=True: record.data.__setitem__(k, v)

    with patch.object(BagelRunRecord, 'get_current_dt', return_value='20261212'):
        assert record.is_auction_coin_claimed_today is False
        record.mark_auction_coin_claimed()
        assert record.auction_coin_claimed_dt == '20261212'
        assert record.is_auction_coin_claimed_today is True

    with patch.object(BagelRunRecord, 'get_current_dt', return_value='20261213'):
        assert record.is_auction_coin_claimed_today is False


def test_app_and_enter_wiring() -> None:
    """BagelApp 与 BagelEnter 正确传递每日领币开关并在首局节点间串联。"""
    app = BagelApp.__new__(BagelApp)
    app.initial_clear_pending = True
    app.run_record = Mock(is_auction_coin_claimed_today=False)
    assert app._need_daily_auction_coin() is True

    app.initial_clear_pending = False
    assert app._need_daily_auction_coin() is False

    app.initial_clear_pending = True
    app.run_record.is_auction_coin_claimed_today = True
    assert app._need_daily_auction_coin() is False

    enter = BagelEnter(Mock(), claim_daily_auction_coin=True)
    _start, node_list, edge_list = enter._analyse_node_annotations()
    node_names = [n.cn for n in node_list]
    assert '领取每日竞拍硬币' in node_names
    from_names = {e.node_from.cn for e in edge_list if e.node_to.cn == '领取每日竞拍硬币'}
    to_names = {e.node_to.cn for e in edge_list if e.node_from.cn == '领取每日竞拍硬币'}
    assert from_names == {'从快捷手册进入贝果', '打开贝果主页面'}
    assert to_names == {'打开贝果选图', '领币异常返回主页面'}
