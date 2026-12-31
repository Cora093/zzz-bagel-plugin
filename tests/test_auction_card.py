"""拍卖大亨竞拍金卡周上限、局内收尾与结算提示。"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from one_dragon.base.config.game_account_config import GameAccountConfig
from one_dragon.base.geometry.point import Point
from one_dragon.base.operation.application_run_record import AppRunRecordPeriod
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.utils import cv2_utils, os_utils

from bagel import app as bagel_app
from bagel.operation.deposit import BagelDeposit
from bagel.operation.exit import BagelExit
from bagel.operation.organize_backpack import BagelOrganizeBackpack
from bagel.operation.settle import BagelSettleWarehouse
from bagel.operation.store import BagelStoreSafe, record_safe_items
from bagel.operation.wait_warehouse import BagelWaitWarehouse
from bagel.run_record import BagelRunRecord
from bagel.vision.item_vision import (
    ACTION_FILL,
    ACTION_SWAP,
    ITEM_TYPE_CURRENCY,
    ITEM_TYPE_EVENT,
    ITEM_TYPE_MATERIAL,
    TYPE_RANK,
    BagelSlotMark,
    choose_store_action,
    is_auction_gold_card,
    is_low_priority,
    is_strictly_better,
    plan_store_moves,
)
from bagel.vision.slots import SAFE_SLOT_CENTERS

NOTICE = '贝果-竞拍卡转化提示'
MIMIC = '贝果-拟态单质提示'
GOLD = BagelSlotMark(0, Point(0, 0), 'S', ITEM_TYPE_EVENT)


@pytest.mark.parametrize(('region', 'offset'), [
    ('cn', 4), ('cn_b', 4), ('asia', 4), ('twhkmo', 4), ('us', -9), ('eu', -3),
])
def test_week_boundary(empty_work_dir, monkeypatch, region, offset):
    """真实调用主程序的时区换算，冻结各区服当地的周日与周一。"""
    account = GameAccountConfig(1)
    account.game_region = region
    assert account.game_refresh_hour_offset == offset
    record = BagelRunRecord(1, account.game_refresh_hour_offset)
    assert record.record_period == AppRunRecordPeriod.DAILY
    server = timezone(timedelta(hours=offset + 4))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz)

    monkeypatch.setattr(os_utils.datetime, 'datetime', Clock)
    for day, hour, minute, monday in (
        (20, 3, 59, '20261214'), (20, 4, 0, '20261214'),
        (21, 3, 59, '20261214'), (21, 4, 0, '20261221'),
    ):
        instant = datetime(2026, 12, day, hour, minute, tzinfo=server)
        assert record.current_week() == monday
        assert os_utils.get_sunday_dt(record.get_current_dt()) == os_utils.add_dt_offset(monday, 6)


def test_auction_streak_persistence_and_account_isolation(empty_work_dir, monkeypatch):
    day = '20261219'
    monkeypatch.setattr(BagelRunRecord, 'get_current_dt', lambda self: day)
    record = BagelRunRecord(1, 4)
    record.mark_auction_coin_claimed()
    assert record.record_auction_card_miss() == 1
    assert not record.is_auction_card_capped()
    assert record.record_auction_card_miss() == 2
    assert record.is_auction_card_capped()
    assert record.is_auction_coin_claimed_today
    other = BagelRunRecord(2, 4)
    assert not other.is_auction_card_capped() and other.auction_card_miss_streak == 0
    record = BagelRunRecord(1, 4)
    assert record.is_auction_card_capped()
    day = '20261220'
    record.check_and_update_status()
    assert record.is_auction_card_capped() and not record.is_auction_coin_claimed_today
    day = '20261221'
    assert not record.is_auction_card_capped()
    assert record.record_auction_card_miss() == 1
    assert record.auction_card_miss_week == day
    record.record_auction_card_notice_seen()
    assert record.record_auction_card_miss() == 1
    assert record.record_auction_card_miss() == 2
    record.record_auction_card_notice_seen()
    record = BagelRunRecord(1, 4)
    assert not record.is_auction_card_capped()
    assert record.auction_card_cap_week == '' and record.auction_card_miss_streak == 0


def test_gold_priority_and_empty_only():
    assert is_auction_gold_card(GOLD)
    assert GOLD.priority() == (1, 4, 0)
    assert GOLD.priority(auction_card_capped=True) == (-1, 0, 0)
    assert not is_low_priority(GOLD, {})
    assert is_low_priority(GOLD, {}, True)
    assert not is_low_priority(GOLD, None, True)
    for quality in ('Z', 'A', 'B', 'C', '?'):
        mark = BagelSlotMark(1, GOLD.center, quality, ITEM_TYPE_EVENT)
        assert not is_auction_gold_card(mark)
        assert mark.priority() == mark.priority(auction_card_capped=True)
        assert not is_low_priority(mark, {}, True)
    material = BagelSlotMark(1, GOLD.center, '?', ITEM_TYPE_MATERIAL)
    assert choose_store_action([GOLD], [material], []).kind == ACTION_SWAP
    for kind in TYPE_RANK:
        normal = BagelSlotMark(1, GOLD.center, '?', kind)
        assert choose_store_action([GOLD], [normal], [], auction_card_capped=True) is None
        assert not plan_store_moves([GOLD], [normal], [], True, lambda _: None, True)
        if kind == ITEM_TYPE_CURRENCY:
            assert is_strictly_better(GOLD, normal, auction_card_capped=True)
            continue
        assert is_strictly_better(normal, GOLD, auction_card_capped=True)
        assert choose_store_action([normal], [GOLD], [], auction_card_capped=True).kind == ACTION_SWAP
        moves = plan_store_moves([normal], [GOLD], [], True, lambda _: None, True)
        assert len(moves) == 1 and moves[0].kind == ACTION_SWAP
    assert choose_store_action([GOLD, material], [], [1], auction_card_capped=True).mark == material
    assert choose_store_action([GOLD], [], [1], auction_card_capped=True).kind == ACTION_FILL
    moves = plan_store_moves([GOLD, material], [], [1, 2], True, lambda _: None, True)
    assert [(m.mark, m.dest_index) for m in moves] == [(material, 1), (GOLD, 2)]


def test_safe_scan_without_ledger_and_unfinished_organize(monkeypatch):
    path = Path(__file__).resolve().parents[1] / 'docs/materials/item_badges/maze_disk_samples.webp'
    strip = cv2_utils.read_image(str(path))
    screen = np.zeros((1080, 1920, 3), np.uint8)
    assert record_safe_items(Mock(), screen, None) is None
    for center in SAFE_SLOT_CENTERS:
        screen[828:958, center.x - 50:center.x + 50] = strip[:, 145:245]
    assert record_safe_items(Mock(), screen, None) is False
    screen[828:958, 512:612] = strip[:, 405:505]
    assert record_safe_items(Mock(), screen, None) is True
    store = BagelStoreSafe(Mock())
    store.last_screenshot = screen
    store._search_progress = Mock(registered=True, pending=False, confirmed=())
    monkeypatch.setattr(store, '_check_collection_deadline', lambda: None)
    store.last_screenshot_time = 1
    store._finish_collection(store.STATUS_DONE)
    assert store.carried_auction_gold_card is None
    store.last_screenshot_time = 2
    assert store._finish_collection(store.STATUS_DONE).is_success
    assert store.carried_auction_gold_card is True
    op = BagelOrganizeBackpack(Mock(), in_search_panel=True)
    op.last_screenshot = screen
    monkeypatch.setattr(op, 'screenshot', Mock())
    monkeypatch.setattr(op, 'is_bagel_result', lambda: False)
    monkeypatch.setattr(op, '_backpack_open', lambda: True)
    op._previous_round_result = op.round_success(op.STATUS_DONE)
    assert op.close_backpack().is_success and op.carried_auction_gold_card
    op._pending_source = 0
    assert op.close_backpack().is_success and op.carried_auction_gold_card is None


def test_wait_both_notices_and_exit(monkeypatch):
    wait = BagelWaitWarehouse(Mock())
    monkeypatch.setattr(wait, 'round_by_find_and_click_area', Mock(return_value=wait.round_success()))
    for stamp, current in enumerate((MIMIC, NOTICE, None, None, None)):
        wait.last_screenshot_time = stamp
        monkeypatch.setattr(wait, '_has', lambda area, name, screen=current: name == (screen or '贝果-仓库'))
        result = wait.wait_warehouse()
        assert wait.saw_auction_notice == (stamp >= 1)
        assert result.is_success == (stamp == 4)

    def observed(child):
        child.saw_auction_notice = wait.saw_auction_notice
        return OperationResult(True, result.status)

    monkeypatch.setattr(BagelWaitWarehouse, 'execute', observed)
    exit_op = BagelExit(Mock())
    assert exit_op.wait_warehouse().is_success
    assert exit_op.saw_auction_notice and exit_op.warehouse_confirmed
    for op in (BagelSettleWarehouse(Mock(), False), BagelDeposit(Mock())):
        monkeypatch.setattr(op, '_settle_notice', lambda: MIMIC)
        assert op._close_settle_notice() is not None and op.saw_auction_notice


@pytest.mark.parametrize('late', [True, False])
def test_exit_skips_miss_when_already_in_warehouse(monkeypatch, late):
    op = BagelExit(Mock())
    monkeypatch.setattr(op, '_settle_notice', lambda: None)
    monkeypatch.setattr(op, '_at_settle_warehouse', lambda: True)
    monkeypatch.setattr(op, 'is_bagel_result', lambda: False)
    monkeypatch.setattr(BagelWaitWarehouse, 'execute', lambda self: OperationResult(True, '已到结算仓库'))
    assert (op.open_menu() if late else op.wait_result()).is_success
    assert op.wait_warehouse().is_success
    assert op.warehouse_confirmed is not late


def test_transient_notice_on_handoff_and_failed_wait(monkeypatch):
    monkeypatch.setattr(BagelWaitWarehouse, 'execute', lambda self: OperationResult(False, '超时'))
    for node in ('open_menu', 'wait_result'):
        op = BagelExit(Mock())
        monkeypatch.setattr(op, 'is_bagel_result', lambda: False)
        monkeypatch.setattr(op, '_settle_notice', lambda: NOTICE)
        assert getattr(op, node)().is_success
        assert op.wait_warehouse().is_fail and op.saw_auction_notice and not op.warehouse_confirmed
    settle = BagelSettleWarehouse(Mock(), False)
    monkeypatch.setattr(settle, '_settle_notice', lambda: NOTICE)
    assert settle._close_settle_notice().is_fail and settle.saw_auction_notice

    def late(deposit):
        deposit.saw_auction_notice = True
        return OperationResult(False, '入仓失败')

    monkeypatch.setattr(BagelDeposit, 'execute', late)
    settle = BagelSettleWarehouse(Mock(), False)
    assert not settle._deposit().success and settle.saw_auction_notice


@pytest.mark.parametrize('case', [
    '完整', '未知', '无卡', '暂停', '停止', '接管', '退出失败', '未确认仓库', '结算失败', '跨周',
    '启动转存', '退出提示', '结算提示', '退出失败有提示', '结算失败有提示',
])
def test_app_auction_settlement(monkeypatch, case):
    record = Mock()
    record.current_week.return_value = '20261214'
    ctx = Mock()
    ctx.run_context.is_context_running = case != '停止'
    ctx.run_context.inputs_taken = case == '接管'
    app = bagel_app.BagelApp(ctx, Mock(sell_mode='safe', auto_clean_warehouse=False), record)
    app._carried_auction_gold_card = {'未知': None, '无卡': False}.get(case, True)
    exit_op = BagelExit(ctx)
    exit_op.saw_auction_notice = case in ('退出提示', '退出失败有提示')
    exit_op.warehouse_confirmed = case != '未确认仓库'
    exit_op.execute = Mock(return_value=OperationResult(not case.startswith('退出失败'), '已到结算仓库'))
    monkeypatch.setattr(bagel_app, 'BagelExit', lambda _: exit_op)
    result = app._exit_to_warehouse()
    if case == '暂停':
        monkeypatch.setattr(bagel_app, 'release_flow_inputs', Mock())
        app.handle_pause()
        app.handle_resume()
    if case == '跨周':
        record.current_week.return_value = '20261221'
    if result.success:
        op = BagelSettleWarehouse(ctx, False, starting=case == '启动转存')
        op.saw_auction_notice = case in ('结算提示', '结算失败有提示', '启动转存')
        op.execute = Mock(return_value=OperationResult(not case.startswith('结算失败'), '已入仓并清空安全箱', {}))
        monkeypatch.setattr(bagel_app, 'BagelSettleWarehouse', lambda *args, **kwargs: op)
        app._settle_warehouse()
        app._record_auction_settlement(op, True)  # 同一次退出不能重复累计，失败也不能补计。
    assert record.record_auction_card_miss.call_count == int(case == '完整')
    assert record.record_auction_card_notice_seen.call_count == int('提示' in case)


def test_app_refreshes_priority_on_entry_and_rechecks_on_exit(monkeypatch):
    record = Mock()
    record.is_auction_card_capped.return_value = True
    app = bagel_app.BagelApp(Mock(), Mock(is_keycard=False, map_name='黑水基地'), record)
    monkeypatch.setattr(app, 'screenshot', Mock())
    enter = Mock(auction_coin_claimed=False)
    enter.execute.return_value = OperationResult(True, f'已进入{app._entry_map_name()}{app.config.run_difficulty}')
    monkeypatch.setattr(bagel_app, 'BagelEnter', Mock(return_value=enter))
    assert app.enter().is_success
    app._map_layers = []
    walker = Mock(
        routes=[], spawn=None, containers=[], keycard_room_id=None, last_screenshot=None,
        carried_auction_gold_card=True, needs_backpack_organize=True,
    )
    walker.execute.return_value = OperationResult(True, '已完成')
    factory = Mock(return_value=walker, STATUS_DONE='已完成')
    monkeypatch.setattr(bagel_app, 'BagelRouteWalker', factory)
    assert app.run_flow().is_success
    assert factory.call_args.kwargs['auction_card_capped'] is True
    assert app._carried_auction_gold_card is True
    organizer = Mock(carried_auction_gold_card=True)
    organizer.execute.return_value = OperationResult(False, '无法完成整理')
    organize = Mock(return_value=organizer)
    monkeypatch.setattr(bagel_app, 'BagelOrganizeBackpack', organize)
    monkeypatch.setattr(bagel_app, 'release_flow_inputs', Mock())
    monkeypatch.setattr(app, '_record_round_income', Mock())
    monkeypatch.setattr(app, '_exit_to_warehouse', Mock(return_value=OperationResult(True, '退出')))
    assert app.exit_after_success().is_success
    app._exit_to_warehouse.assert_called_once()
    assert organize.call_args.kwargs['auction_card_capped'] is True
    assert app._carried_auction_gold_card is None
    record.is_auction_card_capped.return_value = False
    monkeypatch.setattr(app, 'round_by_find_area', Mock(return_value=Mock(is_success=False)))
    assert app.enter().is_success
    assert app.run_flow().is_success
    assert factory.call_args.kwargs['auction_card_capped'] is False
