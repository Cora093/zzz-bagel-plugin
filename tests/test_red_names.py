"""验证入仓读名和通知，所有点击及推送均在内存中模拟。"""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from one_dragon.base.operation.operation_base import OperationResult

from bagel import notify, stats
from bagel.app import BagelApp
from bagel.config import BagelConfig
from bagel.defs import DEFAULT_SELL_MODE, SELL_MODE_WAREHOUSE
from bagel.operation import settle
from bagel.red_items import inspect_warehouse
from bagel.red_items.recognition import EXCLUDED, full_name, read_card


def test_disabled_by_default_and_no_startup_inventory() -> None:
    config = object.__new__(BagelConfig)
    config.get = {}.get
    assert config.read_red_names is False
    with patch.object(settle, 'inspect_warehouse') as read:
        for mode in (DEFAULT_SELL_MODE, SELL_MODE_WAREHOUSE):
            op = settle.BagelSettleWarehouse(Mock(), True, sell_mode=mode, starting=True, red_name_attempt=1)
            assert op.sell_new_items().is_success
            assert op.red_names is None
        read.assert_not_called()
    ctx = Mock()
    ctx.notify_config.enable_notify = False
    assert inspect_warehouse(ctx, 1) is None
    ctx.controller.screenshot.assert_not_called()
    ctx.controller.click.assert_not_called()


def test_read_once_before_sale_and_wait_for_new_frame() -> None:
    for mode in (DEFAULT_SELL_MODE, SELL_MODE_WAREHOUSE):
        op = settle.BagelSettleWarehouse(Mock(), False, sell_mode=mode, red_name_attempt=3)
        before = op.last_screenshot = Mock()
        op._warehouse_ready = Mock(return_value=True)
        op._settle_notice = Mock(return_value=None)
        with patch.object(settle, 'inspect_warehouse', return_value=('天青碧玉',) * 2) as read:
            assert not op.sell_new_items().is_success
            assert op.pre_deposit_screenshot is before
            op.last_screenshot = Mock()
            with patch.object(settle, 'card_top', return_value=210):
                assert not op.sell_new_items().is_success
            assert op.sell_new_items().is_success
            read.assert_called_once_with(op.ctx, 3)
            assert op.red_names == ('天青碧玉', '天青碧玉')


def test_failure_with_deposit_and_no_ledger_keeps_outcome() -> None:
    config = Mock(read_red_names=True, auto_clean_warehouse=False, sell_mode=DEFAULT_SELL_MODE)
    app = BagelApp(Mock(), config, Mock())
    app._stats.start_round(2)
    app._stats.set_outcome(stats.OUTCOME_FAILED)
    app._record_auction_settlement = Mock()
    with patch('bagel.app.BagelSettleWarehouse') as create:
        op = create.return_value
        op.execute.return_value = OperationResult(True, '已入仓')
        op.red_names = ('《苦情慢歌》',)
        assert app._settle_warehouse().success
        assert create.call_args.kwargs['red_name_attempt'] == 2
    row = app._stats.finish_round()
    assert row.outcome == stats.OUTCOME_FAILED
    text = notify.round_text(row, None, None, [], 1, 3)
    assert '红色物品：《苦情慢歌》' in text
    assert '连续失败 1/3' in text


def test_summary_keeps_repeats_and_excludes_non_valuables() -> None:
    book = stats.BagelRunStats()
    book.start_round(1)
    book.set_outcome(stats.OUTCOME_SUCCESS)
    book.current.set_red_names(('天青碧玉', '天青碧玉'))
    success = book.finish_round()
    assert '红色物品：天青碧玉/天青碧玉' in notify.round_text(success, None, None, [], 0, 3)
    book.start_round(2)
    book.set_items([stats.BagelItemRecord(t, q, 1) for t, q in (
        ('蓝图', 'Z'), ('战术道具', 'Z'), ('贵重物品', 'S'), ('贵重物品', 'Z'),
    )])
    book.current.set_red_names(None)
    assert book.finish_task()
    assert not book.finish_task()
    assert book.summary_lines(rally=False).count('红色物品：天青碧玉/天青碧玉/未识别') == 1
    assert book.red_totals == {'蓝图': 1, '战术道具': 1, '贵重物品': 1}


def test_empty_scan_overrides_ledger_and_ocr_error_does_not_block_deposit() -> None:
    op = settle.BagelSettleWarehouse(Mock(), False, red_name_attempt=1)
    op._warehouse_ready = Mock(return_value=True)
    op._settle_notice = Mock(return_value=None)
    op.last_screenshot = Mock()
    with patch.object(settle, 'inspect_warehouse', side_effect=ValueError) as read:
        assert not op.sell_new_items().is_success
        op.last_screenshot = Mock()
        assert op.sell_new_items().is_success
        read.assert_called_once()
    row = stats.BagelRound(1, 0, items=[stats.BagelItemRecord('贵重物品', 'Z', 1)])
    row.set_red_names(())
    assert '红色物品：无' in notify.round_text(row, None, None, [], 0, 3)


def test_only_accept_confident_complete_valuable_names() -> None:
    def match(text, confidence=0.99):
        return SimpleNamespace(x=0, y=0, h=18, data=text, confidence=confidence)

    assert full_name([match('金摆件·布思考')]) == '金摆件·布思考'
    assert full_name([match('金摆件·思考布')]) == '金摆件·思考布'
    assert full_name([match('天青碧')]) is None
    assert full_name([match('天青碧玉', 0.7)]) is None
    ctx = Mock()
    frame = np.zeros((400, 1400, 3), dtype=np.uint8)
    for category in ('骸影', '蓝图'):
        ctx.ocr_service.get_ocr_result_list.return_value = [match(category)]
        assert read_card(ctx, frame, 100) == EXCLUDED
