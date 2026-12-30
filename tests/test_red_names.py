"""验证入仓读名和通知，所有点击及推送均在内存中模拟。"""

from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import numpy as np
from one_dragon.base.operation.operation_base import OperationResult

from bagel import notify, stats
from bagel.app import BagelApp
from bagel.config import BagelConfig
from bagel.defs import DEFAULT_SELL_MODE, SELL_MODE_WAREHOUSE
from bagel.operation import settle
from bagel.red_items import inspect_warehouse
from bagel.red_items.names import NAMES
from bagel.red_items.recognition import EXCLUDED, full_name, read_card, selected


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
            with patch.object(settle.screen, 'read_area', side_effect=['', '全部(236/280)']):
                assert not op.sell_new_items().is_success
                assert op.sell_new_items().is_success
            read.assert_called_once_with(op.ctx, 3)
            assert op.red_names == ('天青碧玉', '天青碧玉')


def test_failure_with_deposit_and_no_ledger_keeps_outcome() -> None:
    config = Mock(read_red_names=True, watched_red_names=['《苦情慢歌》'], auto_clean_warehouse=False, sell_mode=DEFAULT_SELL_MODE)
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
    assert row.watch_hits == ('《苦情慢歌》',)
    text = notify.round_text(row, None, None, [], 1, 3)
    assert '红色物品：《苦情慢歌》' in text
    assert '连续失败 1/3' in text


def test_summary_keeps_repeats_and_excludes_non_valuables() -> None:
    book = stats.BagelRunStats()
    book.start_round(1)
    book.set_outcome(stats.OUTCOME_SUCCESS)
    book.current.set_red_names(('天青碧玉', '天青碧玉'))
    success = book.finish_round()
    assert '红色物品：天青碧玉 / 天青碧玉' in notify.round_text(success, None, None, [], 0, 3)
    book.start_round(2)
    book.set_items([stats.BagelItemRecord(t, q, 1) for t, q in (
        ('蓝图', 'Z'), ('战术道具', 'Z'), ('贵重物品', 'S'), ('贵重物品', 'Z'),
    )])
    book.current.set_red_names(None)
    assert book.finish_task()
    assert not book.finish_task()
    assert book.summary_lines(rally=False).count('红色物品：天青碧玉 / 天青碧玉 / 未识别') == 1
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


def test_watch_does_not_disable_basic_reader() -> None:
    values = {'read_red_names': True}
    cfg = object.__new__(BagelConfig)
    cfg.get = values.get
    cfg.update = lambda key, value: values.update({key: value})
    assert cfg.watched_red_names == []
    cfg.watched_red_names = list(NAMES)
    assert len(cfg.watched_red_names) == 86
    assert not any('存盘' in name or '高速合成盘' in name for name in cfg.watched_red_names)
    cfg.watched_red_names = []
    assert cfg.read_red_names and cfg.watched_red_names == []


def _watch_app(mode: str = 'all') -> BagelApp:
    """仅替代消息通道和上下文，在内存中调用真实贝果通知入口。"""
    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_app_need_notify.return_value = True
    ctx.notify_config.enable_notify = True
    ctx.notify_config.title = '测试'
    ctx.notify_config.get_app_detail_mode.return_value = mode
    ctx.notify_config.merge_error_immediate_notify = False
    app = BagelApp(ctx, Mock(read_red_names=True, watched_red_names=['邦哥大（象牙白）', '黄玉'],
                             max_consecutive_failures=3), Mock())
    app._round_settle_screenshot = object()
    return app


def test_watch_separate_after_original_and_preserves_summary() -> None:
    app = _watch_app()
    book = app._stats
    book.start_round(1)
    book.set_outcome(stats.OUTCOME_SUCCESS)
    book.current.income = 321
    book.current.set_red_names(('黄玉', '天青碧玉', '邦哥大（象牙白）', '邦哥大（象牙白）', '未识别'), app.config.watched_red_names)
    done = book.finish_round()
    progress = book.progress_lines()
    original = notify.round_text(done, None, None, progress, 0, 3)
    red = '红色物品：黄玉 / 天青碧玉 / 邦哥大（象牙白） / 邦哥大（象牙白） / 未识别'
    assert red in original
    with patch.object(book, 'progress_lines', return_value=progress):
        app._notify_round(done, None)
    image = app._round_settle_screenshot
    app.ctx.run_context.notify_pool.add.assert_called_once_with(content=original, image=image)
    alert = '🎉 获得关注物品！\n\n黄玉 / 邦哥大（象牙白） / 邦哥大（象牙白）'
    assert app.ctx.push_service.push_async.call_args_list == [
        call(title='测试', content=original, image=image), call(title='测试', content=alert),
    ]
    assert book.summary_lines(rally=False)[-2:] == [
        red, '关注物品：黄玉 / 邦哥大（象牙白） / 邦哥大（象牙白）',
    ]


def test_watch_merge_once_per_attempt_and_again_next_round() -> None:
    app = _watch_app('merge')
    send = app.ctx.push_service.push_async
    row = stats.BagelRound(1, 0, outcome=stats.OUTCOME_SUCCESS)
    row.set_red_names(('黄玉',), app.config.watched_red_names)
    app._notify_round(row, None)
    send.assert_called_once_with(title='测试', content='🎉 获得关注物品！\n\n黄玉')
    pool = app.ctx.run_context.notify_pool.add
    assert pool.call_count == 1 and '红色物品：黄玉' in pool.call_args.kwargs['content']
    app._notify_round(row, None)
    assert send.call_count == 1
    second = stats.BagelRound(2, 0, outcome=stats.OUTCOME_SUCCESS)
    second.set_red_names(('黄玉',), app.config.watched_red_names)
    app._notify_round(second, None)
    assert send.call_count == 2


def test_watch_follows_node_switches_and_never_sends_unknowns() -> None:
    app = _watch_app('off')
    ctx = app.ctx
    send = ctx.push_service.push_async
    row = stats.BagelRound(1, 0, outcome=stats.OUTCOME_SUCCESS)
    row.set_red_names(('黄玉',), app.config.watched_red_names)
    app._notify_round(row, None)
    ctx.notify_config.get_app_detail_mode.return_value = 'error_only'
    app._notify_round(row, None)
    ctx.notify_config.get_app_detail_mode.return_value = 'all'
    ctx.notify_config.enable_notify = False
    app._notify_round(row, None)
    ctx.notify_config.enable_notify = True
    ctx.run_context.is_app_need_notify.return_value = False
    app._notify_round(row, None)
    ctx.run_context.is_app_need_notify.return_value = True
    ctx.run_context.is_context_stop = True
    app._notify_round(row, None)
    ctx.run_context.is_context_stop = False
    for outcome in (stats.OUTCOME_UNFINISHED, stats.OUTCOME_UNSUPPORTED):
        app._notify_round(stats.BagelRound(1, 0, outcome=outcome, red_names=('黄玉',)), None)
    send.assert_not_called()
    ctx.run_context.notify_pool.add.assert_not_called()
    ctx.notify_config.get_app_detail_mode.return_value = 'error_only'
    row.outcome = stats.OUTCOME_FAILED
    app._notify_round(row, None)
    assert send.call_count == 2
    send.assert_called_with(title='测试', content='🎉 获得关注物品！\n\n黄玉')
    row.set_red_names(('未识别', '天青碧玉'), ('未识别', '黄玉'))
    assert not notify.watched_text(row)


def test_watch_empty_or_no_hit_keeps_regular_message() -> None:
    for watch in ([], ['天青碧玉']):
        app = _watch_app()
        app.config.watched_red_names = watch
        row = stats.BagelRound(1, 0, outcome=stats.OUTCOME_SUCCESS)
        row.set_red_names(('黄玉', '未识别'), watch)
        app._notify_round(row, None)
        send = app.ctx.push_service.push_async
        assert send.call_count == 1
        assert '红色物品：黄玉 / 未识别' in send.call_args.kwargs['content']


def test_green_selection_unique_and_complete() -> None:
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    points = tuple(SimpleNamespace(x=x, y=897) for x in (267, 371))
    for idx, point in enumerate(points):
        x, y = point.x, point.y
        frame[y-61:y+61, x-53:x+53] = (145, 188, 0)
        frame[y-56:y+56, x-48:x+48] = 0
        assert selected(frame, points) == (0 if idx == 0 else None)


def test_faint_title_must_match_high_confidence_reread() -> None:
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    def result(word, confidence):
        return [SimpleNamespace(data=word, x=0, y=0, h=20, confidence=confidence)]

    name = '邦哥大（象牙白）'
    for extra, expected in ((result(name, 0.9692), name), (result(name, 0.80), None),
                            (result('邦哥大（檀木黑）', 0.99), None)):
        ctx = Mock()
        ctx.ocr_service.get_ocr_result_list.side_effect = [
            result('贵重物品', 1.0), result(name, 0.8929), extra,
        ]
        assert read_card(ctx, frame, 219) == expected
        assert ctx.ocr_service.get_ocr_result_list.call_args.args[0].shape == (88, 516, 3)


def test_failed_detail_restore_stops_before_sale_and_preserves_names() -> None:
    """读到了名字但无法确认详情关闭时，既保留已读名称，也不能继续入仓。"""
    from bagel.red_items import warehouse

    for mode, failure in ((DEFAULT_SELL_MODE, None), (SELL_MODE_WAREHOUSE, ValueError('截图异常'))):
        ctx = Mock()
        ctx.controller.click.return_value = True
        op = settle.BagelSettleWarehouse(ctx, True, sell_mode=mode, red_name_attempt=1)
        op.last_screenshot = Mock()
        op._warehouse_ready = Mock(return_value=True)
        op._close_settle_notice = Mock(return_value=None)
        sample = (1, op.last_screenshot)
        points = warehouse.WAREHOUSE_SAFE_CENTERS[:3]
        with (
            patch.object(warehouse.time, 'sleep'),
            patch.multiple(
                warehouse,
                _fresh=Mock(return_value=sample),
                _ready=Mock(return_value=True),
                _idle=Mock(return_value=True),
                _same_page=Mock(return_value=True),
                _left_slots=Mock(return_value=points),
                _targets=Mock(return_value=(0, 1, 2)),
                selection_hits=Mock(return_value=()),
                card_top=Mock(return_value=None),
                _observe=Mock(side_effect=[(2, '黄玉', True), (3, '天青碧玉', True)]),
                _restore=Mock(side_effect=[sample, failure]),
            ),
        ):
            result = op.sell_new_items()
        assert result.is_fail and '未确认仓库恢复' in result.status
        assert op.red_names == ('黄玉', '天青碧玉', '未识别')
        assert ctx.controller.click.call_count == 2


def test_summary_only_includes_previous_and_interrupted_round_once() -> None:
    """节点关闭时仍记入汇总，修改名单不追溯上一局。"""
    app = _watch_app('off')
    app.config.mode = 'run'
    app.config.map_name = '黑水基地'
    app.config.run_difficulty = '高危'
    app.ctx.notify_config.get_app_lifecycle_mode.return_value = 'finish_only'
    book = app._stats
    book.start_round(1)
    book.set_outcome(stats.OUTCOME_SUCCESS)
    book.current.set_red_names(('黄玉', '天青碧玉', '未识别'), app.config.watched_red_names)
    app._notify_round(book.finish_round(), None)
    app.ctx.push_service.push_async.assert_not_called()
    app.config.watched_red_names = ['天青碧玉']
    book.start_round(2)
    book.current.set_red_names(('天青碧玉', '天青碧玉', '黄玉'), app.config.watched_red_names)
    app.ctx.run_context.is_context_stop = True
    result = OperationResult(False, '手动停止')
    app._finish_stats(result)
    app._finish_stats(result)
    app.ctx.push_service.push_async.assert_called_once()
    message = app.ctx.push_service.push_async.call_args.kwargs['content']
    assert '已停止：手动停止' in message
    assert message.splitlines()[-2:] == [
        '红色物品：黄玉 / 天青碧玉 / 未识别 / 天青碧玉 / 天青碧玉 / 黄玉',
        '关注物品：黄玉 / 天青碧玉 / 天青碧玉',
    ]
    app.ctx.run_context.notify_pool.add.assert_not_called()


def test_empty_watch_and_disabled_reader_are_distinct() -> None:
    for selected in ((), ('天青碧玉',)):
        app = _watch_app('merge')
        app.ctx.notify_config.get_app_lifecycle_mode.return_value = 'finish_only'
        book = app._stats
        book.start_round(1)
        book.set_outcome(stats.OUTCOME_FAILED)
        book.current.set_red_names(('黄玉', '未识别'), selected)
        assert book.finish_task()
        app._push_summary('\n'.join(book.summary_lines(rally=False)))
        app.ctx.push_service.push_async.assert_not_called()
        pool = app.ctx.run_context.notify_pool.add
        pool.assert_called_once()
        assert pool.call_args.kwargs['content'].splitlines()[-2:] == [
            '红色物品：黄玉 / 未识别', '关注物品：无',
        ]
    other = stats.BagelRunStats()
    other.start_round(1)
    assert other.finish_task()
    assert not any(line.startswith('关注物品') for line in other.summary_lines(rally=False))
