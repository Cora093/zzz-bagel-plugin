"""每日首次运行贝果主页面进入拍卖大亨领取 300000 竞拍硬币并返回的单元测试。"""

from __future__ import annotations

from unittest.mock import Mock, patch

from bagel.app import BagelApp
from bagel.operation.claim_auction_coin import BagelClaimAuctionCoin
from bagel.operation.enter import BagelEnter
from bagel.run_record import BagelRunRecord


def _claim_op() -> BagelClaimAuctionCoin:
    """构造不依赖真实控制器的 BagelClaimAuctionCoin 实例。"""
    op = BagelClaimAuctionCoin.__new__(BagelClaimAuctionCoin)
    op.ctx = Mock()
    op.last_screenshot = object()
    op.node_clicked = False
    op._hub_misses = 0
    op._lobby_clear_frames = 0
    op._confirm_clicked = False
    op._confirm_clicks = 0
    op.coin_claimed = False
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
    assert op._confirm_clicked is True

    op._has = Mock(
        side_effect=lambda area, screen=None: (
            screen == '贝果-拍卖大亨' and area in ('标题', '匹配')
        ),
    )
    assert op.confirm_daily_coins() == ('success', BagelClaimAuctionCoin.STATUS_CLAIMED)
    assert op.coin_claimed is True


def test_confirm_daily_coins_when_already_claimed_no_popup() -> None:
    """当天已在游戏内手动领过时无弹窗，在大厅短等 3 帧后直接返回。"""
    op = _claim_op()
    op._has = Mock(
        side_effect=lambda area, screen=None: (
            screen == '贝果-拍卖大亨' and area in ('标题', '匹配')
        ),
    )

    assert op.confirm_daily_coins() == ('wait', '等待确认拍卖大亨每日竞拍硬币弹窗')
    assert op.confirm_daily_coins() == ('wait', '等待确认拍卖大亨每日竞拍硬币弹窗')
    assert op.confirm_daily_coins() == ('success', BagelClaimAuctionCoin.STATUS_ALREADY_CLAIMED)
    assert op.coin_claimed is False


def test_return_to_hub_clicks_back_until_main_page() -> None:
    """在拍卖大亨大厅点击返回，确认回到贝果计划-主页面后结束。"""
    op = _claim_op()
    op.coin_claimed = True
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
    assert to_names == {'打开贝果选图'}
