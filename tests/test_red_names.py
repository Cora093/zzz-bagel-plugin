"""验证入仓读名、恢复保护、诊断清理、左栏边界、弹窗交互与静态数据契约。"""

from __future__ import annotations

import ast
import json
import os
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import cv2
import numpy as np
import pytest
from one_dragon.base.operation.operation_base import OperationResult

from bagel import notify, red_name_diag, red_valuables, stats
from bagel.app import BagelApp
from bagel.config import BagelConfig
from bagel.defs import DEFAULT_SELL_MODE, SELL_MODE_WAREHOUSE
from bagel.operation import read_red_names, settle
from bagel.red_valuables import (
    ALLOWED_RED_VALUABLE_MAPS,
    RED_VALUABLES_PATH,
    RedValuable,
    _validate_red_valuables,
    load_red_valuable_names,
    load_red_valuables,
    normalize_red_name,
)
from bagel.vision.red_names import EXCLUDED, full_name, read_card, selected

_REPO_ROOT = Path(__file__).resolve().parents[1]

# 86 件红色贵重物品的固定展示顺序：价值降序 → 同价值套系分组 → 地图与名称。
_EXPECTED_RED_NAMES: tuple[str, ...] = (
    '纯金冰淇淋',
    '金摆件·布思考',
    '金摆件·思考布',
    '金摆件·布思布考',
    '金摆件·招财纳福',
    '邦布牌·恶魔',
    '金摆件·王下一桶',
    '月夜密语·柔声面纱',
    '绒耳寒枝·叮铃踝环',
    '午后茶歇·小咪发箍',
    '寒锋执罚·天网收缚',
    '绯红摇滚·天琴座之星',
    '不死祝福·回生胶囊',
    '破晓残昼·无摧坚盾',
    '《戴珍珠耳环的邦布》',
    '《拾萝布》',
    '《杜拉罕的微笑》',
    '挂饰「血蝉」',
    '挂饰「蝉」',
    '辉瓷戒指',
    '红宝石戒指',
    '摆件·古怪萝卜',
    '星徽骑士变身器·雷欧',
    '稳定萝卜',
    '邦布牌·天使',
    '金摆件·布理布财',
    '玩偶·仪玄布',
    '玩偶·艾鲨布',
    '玩偶·蕾米布',
    '玩偶·小光布',
    '玩偶·雅雅布',
    '玩偶·挽昼布',
    '玩偶·菲欧布',
    '纪念邮票·维克',
    '纪念邮票·丹',
    '纪念邮票·乔伊斯',
    '纪念邮票·挽昼',
    '嗯呢钟（白昼橙）',
    '嗯呢钟（霜晓白）',
    '嗯呢钟（午夜黑）',
    '邦哥大（檀木黑）',
    '邦哥大（琥珀橙）',
    '邦哥大（象牙白）',
    '星徽骑士变身器·射手',
    '星徽骑士变身器·金牛',
    '星徽骑士变身器·？黑洞？',
    '挂钟·安眠骑士',
    '挂饰·百兽之王',
    '空洞探索者奖章',
    '观测数据球',
    '金卡带游戏机',
    '封存资料·以骸机械',
    '封存资料·帕帕戈',
    '封存资料·绝密',
    '封存资料·黑水基地',
    '焦点相机·暗夜快门',
    '焦点相机·朱明满堂',
    '焦点相机·海滨丽影',
    '焦点相机·采青踏春',
    '辉瓷盘摆件·孤芳自赏',
    '辉瓷盘摆件·空谷幽兰',
    '辉瓷盘摆件·傲雪凌霜',
    '辉瓷盘摆件·清正有节',
    '红烧牛肉布摆件',
    '香菇炖鸡布摆件',
    '酸菜布摆件',
    '鲜虾鱼板布摆件',
    '天青碧玉',
    '月牙金玉',
    '玄墨黑玉',
    '羊脂白玉',
    '红宝石',
    '祖母绿',
    '海蓝宝石',
    '黄玉',
    '摆件·天使布',
    '摆件·胆小布',
    '摆件·恶魔布',
    '燃油汽水摆件',
    '奶油布丁摆件',
    '脆皮煎饺摆件',
    '《星徽骑士典藏版》',
    '《苦情慢歌》',
    '调频电视',
    '闭路电视',
    '猎犬遗骸',
)

_VALUE_LABELS: dict[int, str] = {
    3000000: '300万',
    1000000: '100万',
    666666: '666,666',
    500000: '50万',
    300000: '30万',
    200000: '20万',
}


def _blank_frame() -> np.ndarray:
    return np.zeros((1080, 1920, 3), dtype=np.uint8)


def _active_ctx(frames: list[tuple[float, np.ndarray]] | None = None) -> Mock:
    ctx = Mock()
    ctx.run_context.is_context_running = True
    ctx.run_context.is_context_stop = False
    ctx.controller.background_mode = False
    ctx.controller.is_game_window_ready = True
    ctx.controller.game_win.is_win_active = True
    ctx.controller.click.return_value = True
    if frames is not None:
        ctx.controller.screenshot.side_effect = frames
    return ctx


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
    # 后台模式或非前台时不截图也不点击。
    ctx = _active_ctx()
    ctx.controller.background_mode = True
    assert read_red_names.inspect_warehouse(ctx, 1) is None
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
            assert op.red_names_attempted is True
            assert op.pre_deposit_screenshot is before
            op.last_screenshot = Mock()
            with patch.object(settle, 'card_top', return_value=210):
                assert not op.sell_new_items().is_success
            with patch.object(settle.screen, 'read_area', side_effect=['', '全部(236/280)']):
                assert not op.sell_new_items().is_success
                assert op.sell_new_items().is_success
            read.assert_called_once()
            assert read.call_args.args == (op.ctx, 3)
            assert callable(read.call_args.kwargs['on_scan_started'])
            assert op.red_names == ('天青碧玉', '天青碧玉')


def test_failure_with_deposit_and_no_ledger_keeps_outcome() -> None:
    config = Mock(
        read_red_names=True,
        watched_red_names=['《苦情慢歌》'],
        auto_clean_warehouse=False,
        sell_mode=DEFAULT_SELL_MODE,
    )
    app = BagelApp(Mock(), config, Mock())
    app._stats.start_round(2)
    app._stats.set_outcome(stats.OUTCOME_FAILED)
    app._record_auction_settlement = Mock()
    with patch('bagel.app.BagelSettleWarehouse') as create:
        op = create.return_value
        op.execute.return_value = OperationResult(True, '已入仓并清空安全箱', {})
        op.red_names = ('《苦情慢歌》',)
        op.red_names_attempted = True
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
    assert full_name([match('天青碧玉', float('nan'))]) is None
    assert full_name([match('天青碧玉', float('inf'))]) is None
    ctx = Mock()
    frame = np.zeros((400, 1400, 3), dtype=np.uint8)
    for category in ('骸影', '蓝图', '迷宫存盘', '高速合成盘'):
        ctx.ocr_service.get_ocr_result_list.return_value = [match(category)]
        assert read_card(ctx, frame, 100) == EXCLUDED
    # 置信度检查跳过纯空白框，与 _match_title 一致。
    ctx.ocr_service.get_ocr_result_list.side_effect = [
        [match('   ', 0.1), match('贵重物品', 0.99)],
        [match(' ', 0.2), match('天青碧玉', 0.98)],
    ]
    assert read_card(ctx, frame, 100) == '天青碧玉'
    # NaN 置信度在类别和标题处均安全拒绝。
    ctx.ocr_service.get_ocr_result_list.side_effect = [
        [match('贵重物品', float('nan'))],
    ]
    assert read_card(ctx, frame, 100) is None


def test_watch_does_not_disable_basic_reader() -> None:
    values = {'read_red_names': True}
    cfg = object.__new__(BagelConfig)
    cfg.get = values.get
    cfg.update = lambda key, value: values.update({key: value})
    assert cfg.watched_red_names == []
    cfg.watched_red_names = list(load_red_valuable_names())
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
    app = BagelApp(
        ctx,
        Mock(
            read_red_names=True,
            watched_red_names=['邦哥大（象牙白）', '黄玉'],
            max_consecutive_failures=3,
        ),
        Mock(),
    )
    app._round_settle_screenshot = object()
    return app


def test_watch_separate_after_original_and_preserves_summary() -> None:
    app = _watch_app()
    book = app._stats
    book.start_round(1)
    book.set_outcome(stats.OUTCOME_SUCCESS)
    book.current.income = 321
    book.current.set_red_names(
        ('黄玉', '天青碧玉', '邦哥大（象牙白）', '邦哥大（象牙白）', '未识别'),
        app.config.watched_red_names,
    )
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
        call(title='测试', content=original, image=image),
        call(title='测试', content=alert),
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
    frame = _blank_frame()
    points = tuple(SimpleNamespace(x=x, y=897) for x in (267, 371))
    for idx, point in enumerate(points):
        x, y = point.x, point.y
        frame[y - 61:y + 61, x - 53:x + 53] = (145, 188, 0)
        frame[y - 56:y + 56, x - 48:x + 48] = 0
        assert selected(frame, points) == (0 if idx == 0 else None)


def test_faint_title_must_match_high_confidence_reread() -> None:
    frame = _blank_frame()

    def result(word, confidence):
        return [SimpleNamespace(data=word, x=0, y=0, h=20, confidence=confidence)]

    name = '邦哥大（象牙白）'
    for extra, expected in (
        (result(name, 0.9692), name),
        (result(name, 0.80), None),
        (result('邦哥大（檀木黑）', 0.99), None),
    ):
        ctx = Mock()
        ctx.ocr_service.get_ocr_result_list.side_effect = [
            result('贵重物品', 1.0), result(name, 0.8929), extra,
        ]
        assert read_card(ctx, frame, 219) == expected
        assert ctx.ocr_service.get_ocr_result_list.call_args.args[0].shape == (88, 516, 3)


def test_failed_detail_restore_stops_before_sale_and_preserves_names() -> None:
    """读到了名字但无法确认详情关闭时，既保留已读名称，也不能继续入仓。"""
    warehouse = read_red_names
    restored = (warehouse._RestoreState.RESTORED, (1, _blank_frame()))
    blocked = (warehouse._RestoreState.BLOCKED, None)

    for mode, failure in ((DEFAULT_SELL_MODE, blocked), (SELL_MODE_WAREHOUSE, ValueError('截图异常'))):
        ctx = _active_ctx()
        op = settle.BagelSettleWarehouse(ctx, True, sell_mode=mode, red_name_attempt=1)
        op.last_screenshot = _blank_frame()
        op._warehouse_ready = Mock(return_value=True)
        op._close_settle_notice = Mock(return_value=None)
        sample = (1.0, op.last_screenshot)
        points = warehouse.WAREHOUSE_SAFE_CENTERS[:3]
        with (
            patch.object(warehouse.time, 'sleep'),
            patch.multiple(
                warehouse,
                _fresh=Mock(return_value=sample),
                _ready=Mock(return_value=True),
                _idle=Mock(return_value=True),
                safe_occupied_indices=Mock(return_value=(0, 1, 2)),
                _same_page=Mock(return_value=True),
                _left_slots=Mock(return_value=points),
                _targets=Mock(return_value=(0, 1, 2)),
                selection_hits=Mock(return_value=()),
                card_top=Mock(return_value=None),
                _observe=Mock(side_effect=[(2.0, '黄玉', True, False), (3.0, '天青碧玉', True, False)]),
                _restore=Mock(side_effect=[restored, failure]),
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
    for watch_list in ((), ('天青碧玉',)):
        app = _watch_app('merge')
        app.ctx.notify_config.get_app_lifecycle_mode.return_value = 'finish_only'
        book = app._stats
        book.start_round(1)
        book.set_outcome(stats.OUTCOME_FAILED)
        book.current.set_red_names(('黄玉', '未识别'), watch_list)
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


# ── 行为边界与静态数据契约测试 ───────────────────────────────────────────────


def test_notify_off_still_reads_names_and_unscanned_never_overwrites_ledger() -> None:
    """关闭通知仍照常读名记入汇总日志；未执行扫描时不覆盖原分类计数。"""
    base = _blank_frame()
    ctx = _active_ctx([(1.0, base), (2.0, base), (3.0, base)])
    ctx.notify_config.enable_notify = False
    ctx.notify_config.get_app_lifecycle_mode.return_value = 'off'
    ctx.notify_config.get_app_detail_mode.return_value = 'off'
    ctx.run_context.is_app_need_notify.return_value = False
    points = read_red_names.WAREHOUSE_SAFE_CENTERS[:1]
    with (
        patch.object(read_red_names.time, 'sleep') as sleep_mock,
        patch.multiple(
            read_red_names,
            _idle=Mock(return_value=True),
            safe_occupied_indices=Mock(return_value=(0,)),
            _left_slots=Mock(return_value=points),
            selection_hits=Mock(return_value=()),
            _targets=Mock(return_value=(0,)),
            _read_one=Mock(return_value=(read_red_names._ReadStatus.CONTINUE, '黄玉')),
        ),
    ):
        names = read_red_names.inspect_warehouse(ctx, 1)
    assert names == ('黄玉',)
    # 首次双帧采样之间应有短间隔。
    assert call(read_red_names._FIRST_PAIR_GAP_SECONDS) in sleep_mock.call_args_list

    # 进节点前手停 / 未进入有效读名扫描时，绝不把原账本分类计数覆写为「无/未识别」和「关注物品：无」。
    config = Mock(
        read_red_names=True,
        watched_red_names=['黄玉'],
        auto_clean_warehouse=False,
        sell_mode=DEFAULT_SELL_MODE,
    )
    app_ctx = _active_ctx()
    app = BagelApp(app_ctx, config, Mock())
    app._stats.start_round(1)
    app._stats.set_outcome(stats.OUTCOME_SUCCESS)
    app._stats.set_items([stats.BagelItemRecord('贵重物品', 'Z', 1)])
    app._record_auction_settlement = Mock()
    with patch('bagel.app.BagelSettleWarehouse') as create:
        op = create.return_value
        op.execute.return_value = OperationResult(False, '人工结束')
        op.red_names = None
        op.red_names_attempted = False
        op.pre_deposit_screenshot = None
        op.sale_confirmed = False
        app._settle_warehouse()
    assert app._stats.current.red_names is None
    assert app._stats.finish_task()
    lines = app._stats.summary_lines(rally=False)
    assert '红色物品：贵重物品 ×1' in lines
    assert not any(line.startswith('关注物品') for line in lines)


def test_inspect_warehouse_checks_safe_slots_upfront_even_when_pending_nonempty() -> None:
    """安全箱状态不明时统一前置跳过，无论 pending 是否为空。"""
    base = _blank_frame()
    ctx = _active_ctx([(1.0, base), (2.0, base)])
    with patch.multiple(
        read_red_names,
        _idle=Mock(return_value=True),
        safe_occupied_indices=Mock(return_value=None),
        _left_slots=Mock(side_effect=AssertionError('不应在安全箱不明时扫描左栏')),
    ):
        assert read_red_names.inspect_warehouse(ctx, 1) is None


def test_restore_real_branches_success_retry_fluctuation_interrupt_and_block() -> None:
    """直接测试 _restore 真实分支（正常关闭、二次点击成功、容量波动、失焦/暂停、残留硬阻断）。"""
    base = _blank_frame()
    points = read_red_names.WAREHOUSE_SAFE_CENTERS[:1]

    # 1) 正常关闭：第 1 帧开着 -> 点 1 次关闭 -> 连续 2 帧关闭 -> 仅调用 1 次容量 OCR 即恢复。
    frames = [(2.0, base), (3.0, base), (4.0, base)]
    ctx = _active_ctx(frames)
    attempt: dict = {}
    with (
        patch.object(read_red_names.time, 'sleep'),
        patch.object(read_red_names, 'card_top', side_effect=[200, None, None]),
        patch.object(read_red_names, 'selection_hits', side_effect=[(0,), (), ()]),
        patch.object(read_red_names, '_target', return_value=True),
        patch.object(read_red_names, '_capacity_ready', return_value=True) as cap,
    ):
        state, sample = read_red_names._restore(ctx, base, points, 0, 1.0, read_red_names.time.monotonic() + 5, attempt)
    assert state is read_red_names._RestoreState.RESTORED
    assert sample is not None and sample[0] == 4.0
    assert ctx.controller.click.call_count == 1
    assert cap.call_count == 1
    assert attempt['复核'] == '已恢复'

    # 2) 首次点击未关、第二次点击成功关闭。
    frames = [(2.0, base), (3.0, base), (4.0, base), (5.0, base)]
    ctx = _active_ctx(frames)
    attempt = {}
    with (
        patch.object(read_red_names.time, 'sleep'),
        patch.object(read_red_names, 'card_top', side_effect=[200, 200, None, None]),
        patch.object(read_red_names, 'selection_hits', side_effect=[(0,), (0,), (), ()]),
        patch.object(read_red_names, '_target', return_value=True),
        patch.object(read_red_names, '_capacity_ready', return_value=True),
    ):
        state, sample = read_red_names._restore(ctx, base, points, 0, 1.0, read_red_names.time.monotonic() + 5, attempt)
    assert state is read_red_names._RestoreState.RESTORED
    assert ctx.controller.click.call_count == 2
    assert attempt['关闭次数'] == 2

    # 3) 容量单帧 OCR 波动不清空关闭计数，也不触发硬停机。
    frames = [(2.0, base), (3.0, base), (4.0, base), (5.0, base)]
    ctx = _active_ctx(frames)
    attempt = {}
    with (
        patch.object(read_red_names.time, 'sleep'),
        patch.object(read_red_names, 'card_top', side_effect=[200, None, None, None]),
        patch.object(read_red_names, 'selection_hits', side_effect=[(0,), (), (), ()]),
        patch.object(read_red_names, '_target', return_value=True),
        patch.object(read_red_names, '_capacity_ready', side_effect=[False, True]) as cap,
    ):
        state, sample = read_red_names._restore(ctx, base, points, 0, 1.0, read_red_names.time.monotonic() + 5, attempt)
    assert state is read_red_names._RestoreState.RESTORED
    assert sample is not None and sample[0] == 5.0
    assert cap.call_count == 2

    # 4) 暂停/失焦返回 INTERRUPTED，绝不返回 BLOCKED 触发硬停机。
    ctx = _active_ctx([(2.0, base)])
    ctx.controller.game_win.is_win_active = False
    attempt = {}
    with patch.object(read_red_names.time, 'sleep'):
        state, sample = read_red_names._restore(ctx, base, points, 0, 1.0, read_red_names.time.monotonic() + 5, attempt)
    assert state is read_red_names._RestoreState.INTERRUPTED
    assert sample is None
    ctx.controller.click.assert_not_called()

    # 5) 浮层持续残留、2 次关闭点击仍无效 -> 返回 BLOCKED 硬阻断。
    frames = [(float(i), base) for i in range(2, 20)]
    ctx = _active_ctx(frames)
    attempt = {}
    with (
        patch.object(read_red_names.time, 'sleep'),
        patch.object(read_red_names, 'card_top', return_value=200),
        patch.object(read_red_names, 'selection_hits', return_value=(0,)),
    ):
        state, sample = read_red_names._restore(ctx, base, points, 0, 1.0, read_red_names.time.monotonic() + 5, attempt)
    assert state is read_red_names._RestoreState.BLOCKED
    assert sample is None
    assert ctx.controller.click.call_count == 2


def test_settle_active_close_fallback_and_card_top_exception_guard() -> None:
    """结算节点主动关闭残留浮层最多 2 次，仍不关再停机；card_top 异常不崩。"""
    ctx = _active_ctx()
    op = settle.BagelSettleWarehouse(ctx, False, sell_mode=DEFAULT_SELL_MODE, red_name_attempt=1)
    op.pre_deposit_screenshot = _blank_frame()
    op.last_screenshot = _blank_frame()
    op._warehouse_ready = Mock(return_value=True)
    op._close_settle_notice = Mock(return_value=None)
    op.red_names = ()

    # 前两次检测到浮层打开 -> 主动点 Point(800, 898) 并等待；第 3 次仍打开 -> 硬停机。
    with patch.object(settle, 'card_top', return_value=210):
        r1 = op.sell_new_items()
        r2 = op.sell_new_items()
        r3 = op.sell_new_items()
    assert not r1.is_success and not r1.is_fail
    assert not r2.is_success and not r2.is_fail
    assert r3.is_fail
    assert '仍未关闭' in r3.status
    assert [(c.args[0].tuple(), c.kwargs) for c in ctx.controller.click.call_args_list] == [
        ((800, 898), {'press_time': 0.08}),
        ((800, 898), {'press_time': 0.08}),
    ]

    # 若第 1 次点击后浮层已关 -> 重置计数并顺利继续。
    ctx2 = _active_ctx()
    op2 = settle.BagelSettleWarehouse(ctx2, False, sell_mode=DEFAULT_SELL_MODE, red_name_attempt=1)
    op2.pre_deposit_screenshot = _blank_frame()
    op2.last_screenshot = _blank_frame()
    op2._warehouse_ready = Mock(return_value=True)
    op2._close_settle_notice = Mock(return_value=None)
    op2.red_names = ()
    with patch.object(settle, 'card_top', side_effect=[210, None]):
        first = op2.sell_new_items()
        assert not first.is_success and not first.is_fail
        assert op2.sell_new_items().is_success
    assert ctx2.controller.click.call_count == 1

    # card_top 抛异常时记录警告、不崩溃。
    ctx3 = _active_ctx()
    op3 = settle.BagelSettleWarehouse(ctx3, False, sell_mode=DEFAULT_SELL_MODE, red_name_attempt=1)
    op3.pre_deposit_screenshot = _blank_frame()
    op3.last_screenshot = _blank_frame()
    op3._warehouse_ready = Mock(return_value=True)
    op3._close_settle_notice = Mock(return_value=None)
    op3.red_names = ()
    with patch.object(settle, 'card_top', side_effect=RuntimeError('bad shape')):
        assert op3.sell_new_items().is_success


def test_prune_red_name_failures_age_count_size_and_io_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实文件系统验证超期、超对数、超体积清理与 IO 异常容错。"""
    ctx = Mock()
    ctx.get_plugin_data_dir.return_value = tmp_path
    folder = red_name_diag.red_name_failure_dir(ctx)
    folder.mkdir(parents=True, exist_ok=True)
    now = 1_700_000_000.0

    def create_pair(stem: str, age_days: float, size: int) -> tuple[Path, Path]:
        j = folder / f'{stem}.json'
        p = folder / f'{stem}.png'
        j.write_bytes(b'{' + b' ' * max(0, size // 2 - 2) + b'}')
        p.write_bytes(b'x' * (size - j.stat().st_size))
        mtime = now - age_days * 86400
        os.utime(j, (mtime, mtime))
        os.utime(p, (mtime, mtime))
        return j, p

    # 无关文件绝不误删。
    unrelated = folder / 'notes.txt'
    unrelated.write_text('keep', encoding='utf-8')

    old_j, old_p = create_pair('20261201_000001_000001_r1_267_897', age_days=10, size=100)
    keep1_j, keep1_p = create_pair('20261229_000001_000001_r2_267_897', age_days=2, size=100)
    keep2_j, keep2_p = create_pair('20261230_000001_000001_r3_267_897', age_days=1, size=100)
    red_name_diag.prune_red_name_failures(ctx, now=now)
    assert not old_j.exists() and not old_p.exists()
    assert keep1_j.exists() and keep1_p.exists()
    assert keep2_j.exists() and keep2_p.exists()
    assert unrelated.exists()

    # 超对数上限：仅保留最新 2 对。
    keep3_j, keep3_p = create_pair('20261230_120000_000001_r4_267_897', age_days=0.5, size=100)
    monkeypatch.setattr(red_name_diag, 'MAX_FAILURE_PAIRS', 2)
    red_name_diag.prune_red_name_failures(ctx, now=now)
    assert not keep1_j.exists() and not keep1_p.exists()
    assert keep2_j.exists() and keep3_j.exists()

    # 超体积上限：仅保留最新 1 对。
    monkeypatch.setattr(red_name_diag, 'MAX_TOTAL_BYTES', 120)
    red_name_diag.prune_red_name_failures(ctx, now=now)
    assert not keep2_j.exists() and not keep2_p.exists()
    assert keep3_j.exists() and keep3_p.exists()
    assert unrelated.exists()

    # 删除遇 OSError 不抛异常。
    monkeypatch.setattr(red_name_diag, 'MAX_TOTAL_BYTES', 1)
    with patch.object(Path, 'unlink', side_effect=OSError('locked')):
        red_name_diag.prune_red_name_failures(ctx, now=now)
    assert keep3_j.exists()


def test_interrupted_or_unconfirmed_click_skips_diagnostic_save(tmp_path: Path) -> None:
    """点击失败、暂停或窗口失焦中断时不落盘诊断；真实前台识别失败时才落盘。"""
    base = _blank_frame()
    points = read_red_names.WAREHOUSE_SAFE_CENTERS[:1]

    # 1) 点击返回 False 不写盘。
    ctx1 = _active_ctx()
    ctx1.get_plugin_data_dir.return_value = tmp_path
    ctx1.controller.click.return_value = False
    status, name = read_red_names._read_one(
        ctx1, (1.0, base), points, 0, read_red_names.time.monotonic() + 5, 1,
    )
    assert status is read_red_names._ReadStatus.STOP_READING and name is None
    assert not red_name_diag.red_name_failure_dir(ctx1).exists()

    # 2) 观察期间窗口失焦中断 -> 不写盘且不阻断结算。
    ctx2 = _active_ctx()
    ctx2.get_plugin_data_dir.return_value = tmp_path

    def lose_focus(_sec: float) -> None:
        ctx2.controller.game_win.is_win_active = False

    with patch.object(read_red_names.time, 'sleep', side_effect=lose_focus):
        status, name = read_red_names._read_one(
            ctx2, (1.0, base), points, 0, read_red_names.time.monotonic() + 5, 2,
        )
    assert status is read_red_names._ReadStatus.STOP_READING and name is None
    assert not red_name_diag.red_name_failure_dir(ctx2).exists()

    # 3) 真实前台识别失败（两轮均未读出且均恢复正常）-> 写入诊断目录 red_name_failures。
    ctx3 = _active_ctx()
    ctx3.get_plugin_data_dir.return_value = tmp_path
    with (
        patch.object(read_red_names.time, 'sleep'),
        patch.object(read_red_names, '_idle', return_value=True),
        patch.object(read_red_names, '_fresh', return_value=(2.0, base)),
        patch.object(read_red_names, '_same_page', return_value=True),
        patch.object(read_red_names, 'card_top', return_value=None),
        patch.object(read_red_names, 'selection_hits', return_value=()),
        patch.object(read_red_names, '_targets', return_value=(0,)),
        patch.object(read_red_names, '_observe', return_value=(2.0, None, True, False)),
        patch.object(
            read_red_names,
            '_restore',
            return_value=(read_red_names._RestoreState.RESTORED, (3.0, base)),
        ),
    ):
        status, name = read_red_names._read_one(
            ctx3, (1.0, base), points, 0, read_red_names.time.monotonic() + 10, 3,
        )
    assert status is read_red_names._ReadStatus.CONTINUE and name is None
    saved_jsons = list(red_name_diag.red_name_failure_dir(ctx3).glob('*.json'))
    assert len(saved_jsons) == 1


def test_left_slots_excludes_event_backpack_and_keeps_all_backpack_slots() -> None:
    """实测仓库截图排除活动背包区段，且不漏检高 117px 的背包格。"""
    deposit_path = _REPO_ROOT / 'docs' / 'materials' / 'screens' / 'warehouse_after_deposit.webp'
    settle_path = _REPO_ROOT / 'docs' / 'materials' / 'screens' / 'warehouse_after_settle.webp'
    prepare_path = _REPO_ROOT / 'docs' / 'materials' / 'screens' / 'prepare_cleared.webp'

    deposit_img = cv2.cvtColor(cv2.imread(str(deposit_path)), cv2.COLOR_BGR2RGB)
    cutoff_deposit = read_red_names._event_backpack_top(deposit_img)
    assert cutoff_deposit is not None and 660 <= cutoff_deposit <= 670
    deposit_slots = read_red_names._left_slots(deposit_img)
    # 5 安全箱 + 完整 20 格背包（含原先漏检的 (475, 476) 与 (371, 596)），不含活动背包下方任何格。
    assert len(deposit_slots) == 25
    assert all(p.y < cutoff_deposit for p in deposit_slots[5:])
    assert any(p.x == 475 and abs(p.y - 475) <= 2 for p in deposit_slots[5:])
    assert any(p.x == 371 and abs(p.y - 596) <= 2 for p in deposit_slots[5:])

    # prepare_cleared.webp 中「活动背包」上移至 y=585，其 5 个完整格位于 cy=694，应全部被截断排除。
    prepare_img = cv2.cvtColor(cv2.imread(str(prepare_path)), cv2.COLOR_BGR2RGB)
    cutoff_prepare = read_red_names._event_backpack_top(prepare_img)
    assert cutoff_prepare is not None and 580 <= cutoff_prepare <= 590
    prepare_slots = read_red_names._left_slots(prepare_img)
    assert all(p.y < cutoff_prepare for p in prepare_slots[5:])
    assert not any(p.y >= 650 for p in prepare_slots[5:])

    # warehouse_after_settle.webp 无活动背包露头：保留 5 安全箱 + 1 撤离奖励 + 18 背包格。
    settle_img = cv2.cvtColor(cv2.imread(str(settle_path)), cv2.COLOR_BGR2RGB)
    assert read_red_names._event_backpack_top(settle_img) is None
    settle_slots = read_red_names._left_slots(settle_img)
    assert len(settle_slots) == 24
    assert settle_slots[5].tuple() == (267, 230)

    # 即使去掉青色倒计时图标，只要 OCR 识别到「活动背包」标题栏也能准确截断。
    no_badge = prepare_img.copy()
    no_badge[580:630, 700:845] = 0
    ctx = _active_ctx()
    ctx.ocr_service.get_ocr_result_list.return_value = [
        SimpleNamespace(data='活动背包', x=10, y=10, h=20, confidence=0.99),
    ]
    ocr_slots = read_red_names._left_slots(no_badge, ctx=ctx)
    assert not any(p.y >= 650 for p in ocr_slots[5:])


def test_red_valuables_json_contract_and_pure_stdlib_loader() -> None:
    """契约单测：3 字段单行对象 JSON、86 件基线、6 档价位、地图分布、严格校验与纯标准库加载。"""
    text = RED_VALUABLES_PATH.read_text(encoding='utf-8')
    assert text.endswith('\n')
    lines = text.splitlines()
    assert len(lines) == 88 and lines[0] == '[' and lines[-1] == ']'

    raw = json.loads(text)
    assert isinstance(raw, list) and len(raw) == 86
    for idx, entry in enumerate(raw):
        assert type(entry) is dict and tuple(entry.keys()) == ('name', 'value', 'map')
        name, value, mapped = entry['name'], entry['value'], entry['map']
        assert type(name) is str and name and name == name.strip() and '\n' not in name
        assert type(value) is int and value > 0
        assert type(mapped) is str and mapped in ALLOWED_RED_VALUABLE_MAPS
        assert lines[idx + 1].strip().rstrip(',') == json.dumps(entry, ensure_ascii=False)

    # 校验 86 条固定顺序、价值非增序、去重、归一化零碰撞、6 档价位与地图分布。
    names = [entry['name'] for entry in raw]
    assert names == list(_EXPECTED_RED_NAMES)
    values = [entry['value'] for entry in raw]
    assert all(prev >= curr for prev, curr in zip(values, values[1:], strict=False))
    assert values == [3000000] + [1000000] * 5 + [666666] + [500000] * 19 + [300000] * 25 + [200000] * 35
    assert len(set(names)) == len(names)
    keys = [normalize_red_name(name) for name in names]
    assert all(keys) and len(set(keys)) == len(names)
    assert {entry['value'] for entry in raw} == {3000000, 1000000, 666666, 500000, 300000, 200000}
    assert dict(Counter(entry['map'] for entry in raw)) == {
        '城郊幻境': 27,
        '雅努斯幻境': 23,
        '黑水基地': 20,
        '': 15,
        '拉力': 1,
    }

    forbidden = ('存盘', '高速合成盘', '蓝图', '骸影', '未知贵重物品')
    assert not any(word in name for name in names for word in forbidden)

    items = load_red_valuables()
    assert len(items) == 86
    assert all(isinstance(item, RedValuable) for item in items)
    assert items == tuple(RedValuable(e['name'], e['value'], e['map']) for e in raw)
    assert load_red_valuable_names() == tuple(names)

    # 同价位允许按语义套系顺序而非字典序排列。
    assert _validate_red_valuables([
        {'name': '稳定萝卜', 'value': 500000, 'map': ''},
        {'name': '摆件·古怪萝卜', 'value': 500000, 'map': '城郊幻境'},
    ])

    # 校验异常输入严格拦截：bool 价值、非法地图、多字段/缺字段、零/负价值、重名、价值倒挂。
    for bad in (
        [],
        [{'name': '黄玉', 'value': True, 'map': '雅努斯幻境'}],
        [{'name': '黄玉', 'value': 0, 'map': '雅努斯幻境'}],
        [{'name': '黄玉', 'value': 200000, 'map': '未知地图'}],
        [{'name': '黄玉', 'value': 200000, 'map': '', 'extra': 1}],
        [{'name': '黄玉', 'value': 200000}],
        [
            {'name': '黄玉', 'value': 200000, 'map': '雅努斯幻境'},
            {'name': '黄玉', 'value': 200000, 'map': '雅努斯幻境'},
        ],
        [
            {'name': '黄玉', 'value': 200000, 'map': '雅努斯幻境'},
            {'name': '红宝石', 'value': 500000, 'map': '城郊幻境'},
        ],
    ):
        with pytest.raises(ValueError):
            _validate_red_valuables(bad)

    # 验证 bagel/red_valuables.py 绝不导入 cv2 或 numpy。
    source = Path(red_valuables.__file__).read_text(encoding='utf-8')
    tree = ast.parse(source)
    imported = {
        alias.name for node in ast.walk(tree)
        if isinstance(node, ast.Import) for alias in node.names
    } | {
        node.module for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert not any(mod.startswith(('cv2', 'numpy')) for mod in imported)

    # watched_red_names getter 遇到已下线旧名时不报错，仅返回当前有效交集。
    values = {'watched_red_names': ['已下线旧物品', '黄玉', 123, '天青碧玉', '黄玉']}
    cfg = object.__new__(BagelConfig)
    cfg.get = values.get
    assert cfg.watched_red_names == ['天青碧玉', '黄玉']


def test_red_valuables_semantic_groups_and_radish_split() -> None:
    """同价值套系连续聚集，50 万两萝卜拆开归入单件区不再相邻绑定。"""
    names = list(load_red_valuable_names())

    def contiguous(group: tuple[str, ...]) -> bool:
        positions = [names.index(name) for name in group]
        return positions == list(range(positions[0], positions[0] + len(group)))

    assert contiguous(('红烧牛肉布摆件', '香菇炖鸡布摆件', '酸菜布摆件', '鲜虾鱼板布摆件'))
    assert contiguous(('天青碧玉', '月牙金玉', '玄墨黑玉', '羊脂白玉'))
    assert contiguous(('红宝石', '祖母绿', '海蓝宝石', '黄玉'))
    assert contiguous(('调频电视', '闭路电视'))
    assert contiguous(('挂钟·安眠骑士', '挂饰·百兽之王'))
    assert contiguous(('封存资料·以骸机械', '封存资料·帕帕戈', '封存资料·绝密', '封存资料·黑水基地'))
    assert contiguous(('焦点相机·暗夜快门', '焦点相机·朱明满堂', '焦点相机·海滨丽影', '焦点相机·采青踏春'))
    assert contiguous(('辉瓷盘摆件·孤芳自赏', '辉瓷盘摆件·空谷幽兰', '辉瓷盘摆件·傲雪凌霜', '辉瓷盘摆件·清正有节'))

    # 50 万档「摆件·古怪萝卜」与「稳定萝卜」已拆开，中间隔着单件「星徽骑士变身器·雷欧」。
    assert names.index('摆件·古怪萝卜') == 21
    assert names.index('星徽骑士变身器·雷欧') == 22
    assert names.index('稳定萝卜') == 23


def test_config_validate_warns_on_invalid_or_unknown_watched_names_without_blocking() -> None:
    """watched_red_names 格式异常或含未知旧名时仅打 warning，不阻断启动。"""
    from bagel.config import STRATEGY_DEFAULTS

    def make_cfg(raw_watched) -> BagelConfig:
        store = dict(STRATEGY_DEFAULTS)
        store.update({
            'mode': 'run',
            'map': '雅努斯幻境',
            'difficulty': '高危',
            'watched_red_names': raw_watched,
        })
        cfg = object.__new__(BagelConfig)
        cfg.get = store.get
        cfg.update = store.__setitem__
        return cfg

    with patch('bagel.config.log.warning') as warn:
        make_cfg(['黄玉', '已下线旧物品']).validate()
        assert warn.call_count == 1
        assert '未收录' in warn.call_args.args[0]

    with patch('bagel.config.log.warning') as warn:
        make_cfg('not-a-list').validate()
        assert warn.call_count == 1
        assert '字符串列表' in warn.call_args.args[0]


def test_watch_dialog_search_select_all_and_account_switch_guard() -> None:
    """offscreen Qt 实测 _WatchDialog 同价值分组、套系顺序、筛选隐藏空组、保留隐藏已选项与切账号守卫。"""
    from PySide6.QtWidgets import QApplication, QWidget

    from bagel.gui.setting_interface import (
        _KEY_NAMES,
        BagelSettingInterface,
        _WatchDialog,
    )

    assert _KEY_NAMES['read_red_names'] == '出红记录与提醒'

    app = QApplication.instance() or QApplication(['bagel-test', '-platform', 'offscreen'])
    assert app is not None

    parent = QWidget()
    parent.resize(960, 720)
    dialog = _WatchDialog(parent, ['黄玉'])
    try:
        assert dialog.title_label.text() == '关注列表'
        expected_order = list(_EXPECTED_RED_NAMES)
        assert list(dialog.boxes.keys()) == expected_order
        items = load_red_valuables()
        assert [item.name for item in items] == expected_order

        # 按相同价值严格分组，标题括号内为当前可见件数，组内仅含同价值物品。
        assert list(dialog.groups.keys()) == [3000000, 1000000, 666666, 500000, 300000, 200000]
        assert [group.title.text() for group in dialog.groups.values()] == [
            '300万（1）', '100万（5）', '666,666（1）', '50万（19）', '30万（25）', '20万（35）',
        ]
        for value, group in dialog.groups.items():
            expected_in_group = [item.name for item in items if item.value == value]
            assert [item.name for item in group.items] == expected_in_group
            assert list(group.rows.keys()) == expected_in_group
            assert all(group.rows[name].item.value == value for name in expected_in_group)
            assert all(group.rows[name].parent() is group for name in expected_in_group)
            assert group.visible_count == len(expected_in_group)
        # 不同价值分组各自持有独立网格，绝不同行混排。
        assert len({id(group.grid) for group in dialog.groups.values()}) == len(dialog.groups)

        # 单条仅展示名称与简明地图标签（无前缀点号，保留物品名自带中点），悬停提示完整名称、精确价值与地图。
        assert dialog._rows['纯金冰淇淋'].meta.text() == '通用'
        assert dialog._rows['金摆件·招财纳福'].meta.text() == '拉力'
        assert dialog._rows['挂饰「血蝉」'].meta.text() == '城郊幻境'
        assert dialog._rows['天青碧玉'].meta.text() == '黑水基地'
        assert all(
            row.meta.text() == row.map_label and not row.meta.text().startswith('·')
            for row in dialog._rows.values()
        )
        assert all(row.box.text() == row.item.name for row in dialog._rows.values())
        assert dialog._rows['金摆件·王下一桶'].box.text() == '金摆件·王下一桶'
        assert dialog._rows['月夜密语·柔声面纱'].box.text() == '月夜密语·柔声面纱'
        ice_tip = '纯金冰淇淋\n价值：3,000,000\n地图：通用'
        assert dialog._rows['纯金冰淇淋'].toolTip() == ice_tip
        assert dialog._rows['纯金冰淇淋'].box.toolTip() == ice_tip
        assert dialog._rows['纯金冰淇淋'].meta.toolTip() == ice_tip
        barrel_tip = '金摆件·王下一桶\n价值：666,666\n地图：通用'
        assert dialog._rows['金摆件·王下一桶'].box.toolTip() == barrel_tip
        assert dialog._rows['金摆件·王下一桶'].meta.text() == '通用'

        assert dialog.selected() == ['黄玉']
        assert dialog.selected_names() == ['黄玉']
        assert dialog.count.text() == '已关注 1 / 86'

        # 地图筛选精确匹配各图数量，空价位分组自动隐藏，切筛选时隐藏已选项「黄玉」完整保留。
        for filter_key, expected_count in (
            ('all', 86),
            ('城郊幻境', 27),
            ('雅努斯幻境', 23),
            ('黑水基地', 20),
            ('拉力', 1),
            ('通用', 15),
        ):
            dialog.set_map_filter(filter_key)
            visible = [name for name, box in dialog.boxes.items() if not box.isHidden()]
            assert len(visible) == expected_count
            visible_set = set(visible)
            visible_by_value = Counter(item.value for item in items if item.name in visible_set)
            for value, group in dialog.groups.items():
                count = visible_by_value.get(value, 0)
                assert group.visible_count == count
                assert group.title.text() == f'{_VALUE_LABELS[value]}（{count}）'
                assert group.isHidden() == (count == 0)
            assert dialog.selected() == ['黄玉']
            if expected_count < 86:
                assert dialog.count.text() == f'已关注 1 / 86（当前显示 {expected_count} 项）'
            else:
                assert dialog.count.text() == '已关注 1 / 86'

        # 在「拉力」筛选下全选/清空仅作用于当前可见项，不误清隐藏已选项「黄玉」。
        dialog.set_map_filter('拉力')
        assert not dialog.groups[1000000].isHidden()
        assert dialog.groups[1000000].title.text() == '100万（1）'
        assert all(
            group.isHidden() for value, group in dialog.groups.items() if value != 1000000
        )
        dialog.select_visible_button.click()
        assert dialog.selected() == ['金摆件·招财纳福', '黄玉']
        assert dialog.selected_names() == ['金摆件·招财纳福', '黄玉']
        assert dialog.count.text() == '已关注 2 / 86（当前显示 1 项）'
        dialog.clear_visible_button.click()
        assert dialog.selected() == ['黄玉']
        assert dialog.count.text() == '已关注 1 / 86（当前显示 1 项）'

        # 切回「全部」，搜索兼容名称归一化、多词 AND 以及按地图名匹配，且同步隐藏空组。
        dialog.set_map_filter('all')
        dialog.search.setText('星徽 黑洞')
        visible = [name for name, box in dialog.boxes.items() if not box.isHidden()]
        assert visible == ['星徽骑士变身器·？黑洞？']
        assert dialog.empty.isHidden()
        assert not dialog.groups[300000].isHidden()
        assert dialog.groups[300000].title.text() == '30万（1）'
        assert all(
            group.isHidden() for value, group in dialog.groups.items() if value != 300000
        )

        dialog.search.setText('黑水 相机')
        visible = [name for name, box in dialog.boxes.items() if not box.isHidden()]
        assert len(visible) == 4 and all('焦点相机' in name for name in visible)
        assert not dialog.groups[200000].isHidden()
        assert dialog.groups[200000].title.text() == '20万（4）'
        assert all(
            group.isHidden() for value, group in dialog.groups.items() if value != 200000
        )

        dialog.search.setText('通用 冰淇淋')
        visible = [name for name, box in dialog.boxes.items() if not box.isHidden()]
        assert visible == ['纯金冰淇淋']
        assert not dialog.groups[3000000].isHidden()
        assert dialog.groups[3000000].title.text() == '300万（1）'
        assert all(
            group.isHidden() for value, group in dialog.groups.items() if value != 3000000
        )

        # 地图筛选与搜索叠加过滤，全部价位无匹配时所有分组隐藏并给出空结果提示。
        dialog.set_map_filter('城郊幻境')
        assert not dialog.empty.isHidden()
        assert all(group.isHidden() for group in dialog.groups.values())
        assert dialog.count.text() == '已关注 1 / 86（当前显示 0 项）'

        # 搜索 + 地图清空后全选、再清空；分组标题件数恢复全量。
        dialog.set_map_filter('all')
        dialog.search.setText('')
        assert dialog.empty.isHidden()
        assert [group.title.text() for group in dialog.groups.values()] == [
            '300万（1）', '100万（5）', '666,666（1）', '50万（19）', '30万（25）', '20万（35）',
        ]
        dialog.select_visible_button.click()
        assert dialog.selected() == expected_order
        assert dialog.count.text() == '已关注 86 / 86'
        dialog.clear_visible_button.click()
        assert dialog.selected() == []
        assert dialog.count.text() == '已关注 0 / 86'
        dialog.boxes['天青碧玉'].setChecked(True)
        assert dialog.selected() == ['天青碧玉']
        assert dialog.selected_names() == ['天青碧玉']
    finally:
        dialog.deleteLater()
        parent.deleteLater()

    # 切账号/应用组守卫：弹窗打开期间 self.config 变更时，确认保存不得写回旧 config。
    old_cfg = Mock(watched_red_names=['黄玉'])
    new_cfg = Mock(watched_red_names=[])
    fake_page = SimpleNamespace(
        config=old_cfg,
        _config_loaded=True,
        window=Mock(return_value=None),
        _refresh_summaries=Mock(),
    )

    class _SwitchingDialog:
        def __init__(self, _parent, _names):
            pass

        def exec(self) -> bool:
            fake_page.config = new_cfg
            return True

        def selected_names(self) -> list[str]:
            return ['天青碧玉']

        def deleteLater(self) -> None:
            pass

    with patch('bagel.gui.setting_interface._WatchDialog', _SwitchingDialog):
        BagelSettingInterface._edit_watched_names(fake_page)
    assert old_cfg.watched_red_names == ['黄玉']
    assert new_cfg.watched_red_names == []
    fake_page._refresh_summaries.assert_not_called()

    # 校验主设置页「出红记录与提醒」行标题、副标题、关注列表按钮文字与开关双态提示。
    page = BagelSettingInterface(Mock())
    try:
        page._init_layout()
        names_card = page.watch_button.parent()
        assert names_card.titleLabel.text() == '出红记录与提醒'
        assert names_card.contentLabel.text() == '记录本局带出的红色贵重物品，命中关注单独提醒。'
        assert page.watch_button.text() == '关注列表'

        page.config = SimpleNamespace(
            watched_red_names=[],
            read_red_names=False,
            auto_clean_warehouse=True,
            auto_craft_disk=False,
            clean_mode='default',
            is_warehouse_sell=False,
            sell_interval=5,
            blueprint_priority=True,
            skip_low_yield=False,
            max_consecutive_failures=5,
            low_priority_mode='default',
            low_priority_items={},
            active_low_priority_items={},
        )
        page._modified = Mock(return_value=0)
        page._low_priority_summary = Mock(return_value='默认')
        page._refresh_summaries()
        assert page.watch_button.text() == '关注列表'
        assert page.watch_button.toolTip() == '开启出红记录与提醒后，获得所选物品会单独提醒。'

        page.config.read_red_names = True
        page.config.watched_red_names = ['黄玉', '天青碧玉']
        page._refresh_summaries()
        assert page.watch_button.text() == '关注列表（2）'
        assert page.watch_button.toolTip() == '选择获得时单独提醒的物品。'
    finally:
        page.deleteLater()


def test_mixed_scanned_and_unscanned_rounds_preserve_order_and_placeholders() -> None:
    """混合已读名与未读名局时按入场顺序汇总，未读名局按账本红贵重物品件数补占位。"""
    # 1) 已扫描空 -> 未扫描带红（仅红色贵重物品补占位，非贵重红物不进入名单占位）。
    scanned_then_unscanned = stats.BagelRunStats()
    scanned_then_unscanned.start_round(1)
    scanned_then_unscanned.set_outcome(stats.OUTCOME_SUCCESS)
    scanned_then_unscanned.current.set_red_names(())
    scanned_then_unscanned.finish_round()
    scanned_then_unscanned.start_round(2)
    scanned_then_unscanned.set_outcome(stats.OUTCOME_FAILED)
    scanned_then_unscanned.set_items([
        stats.BagelItemRecord('贵重物品', 'Z', 1),
        stats.BagelItemRecord('蓝图', 'Z', 1),
        stats.BagelItemRecord('贵重物品', 'S', 1),
    ])
    assert scanned_then_unscanned.finish_task()
    lines = scanned_then_unscanned.summary_lines(rally=False)
    assert '红色物品：未识别' in lines
    assert '关注物品：无' in lines
    assert scanned_then_unscanned.red_names == ['未识别']
    assert scanned_then_unscanned.red_totals == {'贵重物品': 1, '蓝图': 1}

    # 2) 未扫描带红 -> 已扫描空：未扫描局出现在首次扫描局之前也必须保留占位。
    unscanned_then_scanned = stats.BagelRunStats()
    unscanned_then_scanned.start_round(1)
    unscanned_then_scanned.set_outcome(stats.OUTCOME_FAILED)
    unscanned_then_scanned.set_items([
        stats.BagelItemRecord('贵重物品', 'Z', None),
        stats.BagelItemRecord('贵重物品', 'Z', 1),
    ])
    unscanned_then_scanned.finish_round()
    assert unscanned_then_scanned.red_names is None
    unscanned_then_scanned.start_round(2)
    unscanned_then_scanned.set_outcome(stats.OUTCOME_SUCCESS)
    unscanned_then_scanned.current.set_red_names(())
    assert unscanned_then_scanned.finish_task()
    lines = unscanned_then_scanned.summary_lines(rally=False)
    assert '红色物品：未识别 / 未识别' in lines
    assert '关注物品：无' in lines
    assert unscanned_then_scanned.red_names == ['未识别', '未识别']

    # 3) 混合带红：严格按入场顺序交替保留占位与实读名称，关注汇总仅计实读命中。
    mixed = stats.BagelRunStats()
    mixed.start_round(1)
    mixed.set_outcome(stats.OUTCOME_FAILED)
    mixed.set_items([stats.BagelItemRecord('贵重物品', 'Z', 1)])
    mixed.finish_round()
    mixed.start_round(2)
    mixed.set_outcome(stats.OUTCOME_SUCCESS)
    mixed.current.set_red_names(('黄玉',), ('黄玉',))
    mixed.finish_round()
    mixed.start_round(3)
    mixed.set_outcome(stats.OUTCOME_FAILED)
    mixed.set_items([
        stats.BagelItemRecord('贵重物品', 'Z', 1),
        stats.BagelItemRecord('战术道具', 'Z', 1),
    ])
    mixed.finish_round()
    mixed.start_round(4)
    mixed.set_outcome(stats.OUTCOME_SUCCESS)
    mixed.current.set_red_names(('天青碧玉',), ('黄玉',))
    assert mixed.finish_task()
    lines = mixed.summary_lines(rally=False)
    assert '红色物品：未识别 / 黄玉 / 未识别 / 天青碧玉' in lines
    assert '关注物品：黄玉' in lines

    # 4) 手动停止路径：前局已扫描空，后局带红中途手停未进结算，任务总结不丢红物。
    app = _watch_app('off')
    app.config.mode = 'run'
    app.config.map_name = '黑水基地'
    app.config.run_difficulty = '高危'
    app.ctx.notify_config.get_app_lifecycle_mode.return_value = 'finish_only'
    app._stats.start_round(1)
    app._stats.set_outcome(stats.OUTCOME_SUCCESS)
    app._stats.current.set_red_names((), app.config.watched_red_names)
    app._stats.finish_round()
    app._stats.start_round(2)
    app._stats.set_items([stats.BagelItemRecord('贵重物品', 'Z', 1)])
    app.ctx.run_context.is_context_stop = True
    app._finish_stats(OperationResult(False, '手动停止'))
    message = app.ctx.push_service.push_async.call_args.kwargs['content']
    assert '已停止：手动停止' in message
    assert message.splitlines()[-2:] == ['红色物品：未识别', '关注物品：无']

    # 5) 全部局均未进入名单模式时，继续回退分类计数且不输出关注行。
    all_unscanned = stats.BagelRunStats()
    all_unscanned.start_round(1)
    all_unscanned.set_outcome(stats.OUTCOME_SUCCESS)
    all_unscanned.set_items([stats.BagelItemRecord('贵重物品', 'Z', 1)])
    all_unscanned.finish_round()
    all_unscanned.start_round(2)
    all_unscanned.set_outcome(stats.OUTCOME_FAILED)
    all_unscanned.set_items([stats.BagelItemRecord('贵重物品', 'Z', 1)])
    assert all_unscanned.finish_task()
    lines = all_unscanned.summary_lines(rally=False)
    assert '红色物品：贵重物品 ×2' in lines
    assert not any(line.startswith('关注物品') for line in lines)


def test_red_names_attempted_deferred_until_scan_starts_and_pause_guard() -> None:
    """未通过前置核验或暂停时不置位扫描并保留原分类计数；开始有效扫描后中断仍正确占位。"""
    base = _blank_frame()
    points = read_red_names.WAREHOUSE_SAFE_CENTERS[:2]

    def _run_settle_once(
        ctx: Mock,
        patches: dict[str, object],
        *,
        paused: bool = False,
    ) -> tuple[settle.BagelSettleWarehouse, stats.BagelRunStats]:
        if paused:
            ctx.run_context.is_context_running = False
            ctx.run_context.is_context_pause = True
        else:
            ctx.run_context.is_context_pause = False
        config = Mock(
            read_red_names=True,
            watched_red_names=['黄玉'],
            auto_clean_warehouse=False,
            sell_mode=DEFAULT_SELL_MODE,
        )
        app = BagelApp(ctx, config, Mock())
        app._stats.start_round(1)
        app._stats.set_outcome(stats.OUTCOME_SUCCESS)
        app._stats.set_items([stats.BagelItemRecord('贵重物品', 'Z', 1)])
        app._record_auction_settlement = Mock()
        op = settle.BagelSettleWarehouse(ctx, False, sell_mode=DEFAULT_SELL_MODE, red_name_attempt=1)
        op.last_screenshot = base
        op._warehouse_ready = Mock(return_value=True)
        op._close_settle_notice = Mock(return_value=None)

        def _fake_execute() -> OperationResult:
            with ExitStack() as stack:
                stack.enter_context(patch.object(read_red_names.time, 'sleep'))
                if patches:
                    stack.enter_context(patch.multiple(read_red_names, **patches))
                op.sell_new_items()
            return OperationResult(True, '已入仓')

        op.execute = _fake_execute
        with patch('bagel.app.BagelSettleWarehouse', return_value=op):
            app._settle_warehouse()
        return op, app._stats

    # 1) 前置未就绪、安全箱不明、已有选框、二次采样未稳、用户暂停均未开始有效扫描，不覆盖原分类计数。
    precheck_cases = (
        ('not_idle', _active_ctx([(1.0, base)]), {'_idle': Mock(return_value=False)}, False),
        (
            'safe_unknown',
            _active_ctx([(1.0, base)]),
            {'_idle': Mock(return_value=True), 'safe_occupied_indices': Mock(return_value=None)},
            False,
        ),
        (
            'selection_exists',
            _active_ctx([(1.0, base)]),
            {
                '_idle': Mock(return_value=True),
                'safe_occupied_indices': Mock(return_value=(0,)),
                '_left_slots': Mock(return_value=points),
                'selection_hits': Mock(return_value=(0,)),
            },
            False,
        ),
        (
            'unstable_second_frame',
            _active_ctx([(1.0, base), (2.0, base)]),
            {
                '_idle': Mock(return_value=True),
                'safe_occupied_indices': Mock(return_value=(0,)),
                '_left_slots': Mock(return_value=points),
                'selection_hits': Mock(return_value=()),
                '_targets': Mock(return_value=(0,)),
                '_same_page': Mock(return_value=False),
            },
            False,
        ),
        ('paused_before_scan', _active_ctx([(1.0, base)]), {}, True),
    )
    for _case_name, ctx, patches, paused in precheck_cases:
        op, book = _run_settle_once(ctx, patches, paused=paused)
        assert op.red_names is None
        assert op.red_names_attempted is False
        assert book.current.red_names is None
        assert book.finish_task()
        lines = book.summary_lines(rally=False)
        assert '红色物品：贵重物品 ×1' in lines
        assert not any(line.startswith('关注物品') for line in lines)

    # 2) 已通过全部前置检查并开始有效扫描后，扫描循环中途抛异常且未停止/未暂停 -> 正确回退占位。
    ctx_err = _active_ctx([(1.0, base), (2.0, base), (3.0, base)])
    op_err, book_err = _run_settle_once(
        ctx_err,
        {
            '_idle': Mock(return_value=True),
            'safe_occupied_indices': Mock(return_value=(0,)),
            '_left_slots': Mock(return_value=points),
            'selection_hits': Mock(return_value=()),
            '_targets': Mock(return_value=(0,)),
            '_same_page': Mock(return_value=True),
            'card_top': Mock(return_value=None),
            '_read_one': Mock(side_effect=RuntimeError('意外中断')),
        },
    )
    assert op_err.red_names is None
    assert op_err.red_names_attempted is True
    assert book_err.current.red_names == ('未识别',)
    assert book_err.finish_task()
    err_lines = book_err.summary_lines(rally=False)
    assert '红色物品：未识别' in err_lines
    assert '关注物品：无' in err_lines

    # 3) 即使已开始有效扫描后异常退出，若上下文已处于暂停态，app.py finally 仍不覆盖原分类计数。
    ctx_paused = _active_ctx([(1.0, base), (2.0, base), (3.0, base)])
    ctx_paused.run_context.is_context_pause = False

    def _pause_and_raise(*_args, **_kwargs):
        ctx_paused.run_context.is_context_pause = True
        ctx_paused.run_context.is_context_running = False
        raise RuntimeError('暂停中断')

    op_paused, book_paused = _run_settle_once(
        ctx_paused,
        {
            '_idle': Mock(return_value=True),
            'safe_occupied_indices': Mock(return_value=(0,)),
            '_left_slots': Mock(return_value=points),
            'selection_hits': Mock(return_value=()),
            '_targets': Mock(return_value=(0,)),
            '_same_page': Mock(return_value=True),
            'card_top': Mock(return_value=None),
            '_read_one': Mock(side_effect=_pause_and_raise),
        },
    )
    assert op_paused.red_names is None
    assert op_paused.red_names_attempted is True
    assert book_paused.current.red_names is None
    assert book_paused.finish_task()
    paused_lines = book_paused.summary_lines(rally=False)
    assert '红色物品：贵重物品 ×1' in paused_lines
    assert not any(line.startswith('关注物品') for line in paused_lines)

    # 4) 真正开始扫描后第 1 格读出名称、第 2 格中断 -> 保留已读名称与剩余占位。
    ctx_partial = _active_ctx([(1.0, base), (2.0, base), (3.0, base), (4.0, base)])
    op_partial, book_partial = _run_settle_once(
        ctx_partial,
        {
            '_idle': Mock(return_value=True),
            'safe_occupied_indices': Mock(return_value=(0, 1)),
            '_left_slots': Mock(return_value=points),
            'selection_hits': Mock(return_value=()),
            '_targets': Mock(return_value=(0, 1)),
            '_same_page': Mock(return_value=True),
            'card_top': Mock(return_value=None),
            '_read_one': Mock(side_effect=[
                (read_red_names._ReadStatus.CONTINUE, '黄玉'),
                (read_red_names._ReadStatus.STOP_READING, None),
            ]),
        },
    )
    assert op_partial.red_names_attempted is True
    assert op_partial.red_names == ('黄玉', '未识别')
    assert book_partial.current.red_names == ('黄玉', '未识别')
    assert book_partial.current.watch_hits == ('黄玉',)
    assert book_partial.finish_task()
    partial_lines = book_partial.summary_lines(rally=False)
    assert '红色物品：黄玉 / 未识别' in partial_lines
    assert '关注物品：黄玉' in partial_lines
