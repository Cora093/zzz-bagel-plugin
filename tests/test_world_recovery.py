"""自动返回大世界不得把暂离、局内退出、已结束的结算混为一谈。"""

from __future__ import annotations

from unittest.mock import Mock

import numpy as np
import pytest
from one_dragon.base.operation import operation as framework
from one_dragon.utils import cv2_utils

from bagel.defs import PLUGIN_DIR
from bagel.factory import BagelFactory
from bagel.operation import settle, store_carried
from bagel.operation import world_recovery as recovery
from bagel.operation.world_recovery import BagelWorldRecovery, Scene

from .sale_frames import sale_frame


@pytest.fixture
def op(monkeypatch: pytest.MonkeyPatch) -> BagelWorldRecovery:
    ctx = Mock()
    ctx.controller.background_mode = False
    ctx.run_context.is_context_running = True
    ctx.run_context.is_context_pause = False
    ctx.run_context.is_context_stop = False
    monkeypatch.setattr(recovery, 'is_foreground', lambda hwnd: True)
    obj = BagelWorldRecovery(ctx)
    obj._has = Mock(return_value=False)
    obj.last_screenshot = object()
    obj.last_screenshot_time = 100.0
    monkeypatch.setattr(recovery, 'time', Mock(time=lambda: obj.last_screenshot_time))
    return obj


def _frame(op: BagelWorldRecovery, scene: Scene, *, advance: float = 1.0):
    op.last_screenshot_time += advance
    op._observe = Mock(return_value=scene)
    return op.recover()


def _stable(op: BagelWorldRecovery, scene: Scene):
    _frame(op, scene)
    return _frame(op, scene)


def test_claim_only_recognised_bagel_frames(op, monkeypatch):
    factory = BagelFactory(op.ctx)
    monkeypatch.setattr(recovery, 'ensure_screens', Mock())
    for scene in (Scene.UNKNOWN, Scene.WORLD, Scene.PAUSE, Scene.KEEP, Scene.LOSS, Scene.HUD, Scene.BLOCKED):
        monkeypatch.setattr(BagelWorldRecovery, '_observe', lambda self, s=scene: s)
        assert (factory.create_world_recovery(op.last_screenshot) is not None) == (
            scene not in (Scene.UNKNOWN, Scene.WORLD)
        )
    assert not op.ctx.controller.method_calls


def test_even_with_visible_extraction_prompt_pause_directly(op, monkeypatch):
    monkeypatch.setattr(recovery.screen_utils, 'is_target_screen', Mock(return_value=False))
    op._raid_hud = Mock(return_value=True)
    op._words = Mock(return_value=['撤离'])
    assert op._observe() == Scene.HUD
    _stable(op, Scene.HUD)
    op.ctx.controller.interact.assert_not_called()
    op.ctx.controller.btn_press.assert_called_once_with('esc', press_time=0.1)


@pytest.mark.parametrize('name', ['hud_spawn', 'hud_interact_weapon_box'])
def test_ordinary_battle_has_same_timer_but_no_backpack(op, monkeypatch, name):
    screen = cv2_utils.read_image(str(PLUGIN_DIR.parent / 'docs/materials/screens' / f'{name}.webp'))
    assert screen is not None
    op.last_screenshot = screen
    op._has = Mock(side_effect=lambda area, *_: area == '按键-普通攻击')
    monkeypatch.setattr(recovery, 'read_area', Mock(return_value='00:03.05'))
    assert op._raid_hud()
    # 只去掉背包图案。普通战斗也可能有完全一致的秒表和攻击图标。
    op.last_screenshot = screen.copy()
    op.last_screenshot[340:420, 1730:1820] = 0
    assert not op._raid_hud()


def test_pause_then_keep_and_verify_world(op):
    _stable(op, Scene.PANEL)
    _stable(op, Scene.PANEL)
    op.ctx.controller.btn_press.assert_called_once_with('esc', press_time=0.1)
    op.ctx.controller.btn_press.reset_mock()
    _stable(op, Scene.HUD)
    _stable(op, Scene.HUD)
    op.ctx.controller.btn_press.assert_called_once_with('esc', press_time=0.1)
    _stable(op, Scene.PAUSE)
    _stable(op, Scene.KEEP)
    _stable(op, Scene.KEEP)
    _stable(op, Scene.PAUSE)
    assert _clicks(op) == [(1401, 1034), (1141, 667)]
    assert not _frame(op, Scene.UNKNOWN).is_success
    assert _stable(op, Scene.WORLD).is_success


def _clicks(op):
    return [(args[0].x, args[0].y) for args, _ in op.ctx.controller.click.call_args_list]


def test_exit_warning_only_cancels(op):
    _stable(op, Scene.LOSS)
    assert _clicks(op) == [(827, 648)]
    _stable(op, Scene.PAUSE)
    assert _clicks(op)[-1] == (1401, 1034)


def test_unconfirmed_temporary_leave_never_clicks(op):
    _stable(op, Scene.BLOCKED)
    _stable(op, Scene.UNKNOWN)
    op.ctx.controller.click.assert_not_called()
    op.ctx.controller.btn_press.assert_not_called()


def test_temp_confirmation_requires_positive_statement_in_one_box(op):
    good = '暂离后仍会保留当前空洞状态和背包内物资（版本更新时会自动结算当前调查），在哨站也能够以失败撤离'
    for text, expected in [
        ([good], Scene.KEEP), (['保留当前空洞状态和', '背包内物资'], Scene.BLOCKED),
        (['退出后仅保留安全箱内物资，其他物资将全部丢失'], Scene.BLOCKED),
        (['暂离后不会保留当前空洞状态和背包内物资'], Scene.BLOCKED),
        ([good, '物资将丢失'], Scene.BLOCKED),
    ]:
        op._words = Mock(side_effect=lambda rect, words=text: {
            recovery.TITLE: ['暂离提示'], recovery.DESCRIPTION: words, recovery.CONFIRM: ['确认'],
            recovery.CANCEL: ['取消'],
        }.get(rect, []))
        assert op._dialog() == expected


def test_no_stale_click_or_input_after_pause(op, monkeypatch):
    _frame(op, Scene.KEEP)
    _frame(op, Scene.KEEP, advance=0)
    op.ctx.controller.click.assert_not_called()
    op.ctx.run_context.is_context_pause = True
    _frame(op, Scene.KEEP)
    op.ctx.run_context.is_context_pause = False
    _frame(op, Scene.KEEP)
    op.ctx.controller.click.assert_not_called()
    monkeypatch.setattr(recovery, 'is_foreground', lambda hwnd: False)
    assert _frame(op, Scene.KEEP).is_fail
    op.ctx.controller.click.assert_not_called()


def test_interrupted_ocr_discards_decision(op):
    _frame(op, Scene.KEEP)

    def interrupted():
        op.handle_pause()
        return Scene.KEEP

    op._observe = interrupted
    op.last_screenshot_time += 1
    op.recover()
    op.ctx.controller.click.assert_not_called()


def test_suspension_has_no_retry_even_when_screen_regresses(op):
    _stable(op, Scene.KEEP)
    _stable(op, Scene.HUD)
    _stable(op, Scene.LOSS)
    _stable(op, Scene.RESULT)
    assert _clicks(op) == [(1141, 667)]
    op.ctx.controller.btn_press.assert_not_called()
    op.ctx.controller.interact.assert_not_called()


@pytest.mark.parametrize(('title', 'body', 'leave', 'expected'), [
    ([], ['退出后仅保留安全箱内物资，其他物资将全部丢失'], [], Scene.BLOCKED),
    ([], ['保留当前空洞状态和背包内物资'], [], Scene.BLOCKED),
    (['暂离提'], ['暂离后仍会保留当前空洞状态和背包内物资'], [], Scene.BLOCKED),
    ([], [], ['暂离'], Scene.BLOCKED),
    ([], [], ['7暂离'], Scene.BLOCKED),
    (['暂离提示', '是否确认退出战斗？'], ['暂离后仍会保留当前空洞状态和背包内物资'], [], Scene.BLOCKED),
    (['是否确认退出战斗？'], ['退出后仅保留安全箱内物资，其他物资将全部丢失'], [], Scene.LOSS),
    (['是否确认退出战斗？'], ['退出后挑战失败'], [], Scene.UNKNOWN),
])
def test_weak_evidence_blocks_generic_exit(op, monkeypatch, title, body, leave, expected):
    monkeypatch.setattr(recovery.screen_utils, 'is_target_screen', Mock(return_value=False))
    op._raid_hud = Mock(return_value=False)
    op._words = Mock(side_effect=lambda rect: {
        recovery.TITLE: title, recovery.DESCRIPTION: body, recovery.LEAVE: leave,
        recovery.CANCEL: ['取消'], recovery.CONFIRM: ['确认'],
    }.get(rect, []))
    assert op._observe() == expected


def test_only_partial_exit_warning_is_enough_to_stop(op):
    op._words = Mock(return_value=[])
    op._has = Mock(side_effect=lambda area, screen: screen == '贝果-退出确认' and area == '提示')
    assert op._dialog() == Scene.BLOCKED


@pytest.mark.parametrize(('area', 'expected'), [
    ('贝果-竞拍卡转化提示', Scene.COIN),
    ('贝果-拟态单质提示', Scene.MATERIAL),
    ('撤离奖励标题', Scene.REWARD),
])
def test_settlement_dialog_precedes_visible_warehouse(op, monkeypatch, area, expected):
    monkeypatch.setattr(recovery.screen_utils, 'is_target_screen', Mock(return_value=False))
    op._raid_hud = Mock(return_value=False)
    op._words = Mock(return_value=[])
    op._has = Mock(side_effect=lambda label, screen=None: (
        label in ('返回研究站', '放入仓库', '撤离奖励说明') or label == area or screen == area
    ))
    assert op._observe() == expected


@pytest.mark.parametrize(('words', 'timer', 'expected'), [
    (['7', '暂离'], ['01:28'], Scene.PAUSE),
    (['暂离', '退出'], ['24:50'], Scene.BLOCKED),
    ([], ['824:58'], Scene.BLOCKED),
    (['重新开始'], [], Scene.UNKNOWN),
])
def test_distinguish_pause_from_regular_battle(op, monkeypatch, words, timer, expected):
    monkeypatch.setattr(recovery.screen_utils, 'is_target_screen', Mock(return_value=False))
    op._raid_hud = Mock(return_value=False)
    op._has = Mock(side_effect=lambda area, *_: area == '按钮-退出战斗')
    op._words = Mock(side_effect=lambda rect: {
        recovery.LEAVE: words, (1230, 16, 1426, 85): timer, (980, 1000, 1180, 1069): ['脱离卡死'],
    }.get(rect, []))
    assert op._observe() == expected


@pytest.mark.parametrize(('cancel', 'confirm', 'expected'), [
    (['X', '取消'], ['e', '确认'], Scene.KEEP),
    (['取消'], ['确认', '放弃'], Scene.BLOCKED),
    (['取消', '确认'], ['确认'], Scene.BLOCKED),
    (['取消'], ['确认', '确认'], Scene.BLOCKED),
])
def test_buttons_must_have_one_unambiguous_label(op, cancel, confirm, expected):
    op._words = Mock(side_effect=lambda rect: {
        recovery.TITLE: ['暂离提示'], recovery.DESCRIPTION: ['暂离后仍会保留当前空洞状态和背包内物资'],
        recovery.CANCEL: cancel, recovery.CONFIRM: confirm,
    }.get(rect, []))
    assert op._dialog() == expected


@pytest.mark.parametrize('stamps', [(102.0,), (101.0, 102.0)])
def test_pause_during_capture_invalidates_first_vote(op, stamps):
    def capture():
        op.handle_pause()
        return 101.0, object()

    op.ctx.controller.screenshot.side_effect = capture
    op._observe = Mock(return_value=Scene.KEEP)
    op.screenshot()
    op.recover()
    # 中断时的截图可能被控制器再次返回，时间戳未推进的图不能投票。
    op.ctx.controller.screenshot.side_effect = [(stamp, object()) for stamp in (*stamps, 103.0)]
    for _ in stamps:
        op.screenshot()
        op.recover()
    op.ctx.controller.click.assert_not_called()
    op.screenshot()
    op.recover()
    op.ctx.controller.click.assert_called_once()


def test_ocr_older_than_limit_never_clicks(op, monkeypatch):
    _frame(op, Scene.KEEP)
    monkeypatch.setattr(recovery, 'time', Mock(time=lambda: op.last_screenshot_time + 2.1))
    _frame(op, Scene.KEEP)
    op.ctx.controller.click.assert_not_called()


def test_stopping_during_ocr_prevents_confirmation(op):
    _frame(op, Scene.KEEP)

    def stop():
        op.ctx.run_context.is_context_stop = True
        return Scene.KEEP

    op.last_screenshot_time += 1
    op._observe = stop
    assert op.recover().is_fail
    op.ctx.controller.click.assert_not_called()


def test_wait_for_new_screenshot_if_paused_during_ocr(op):
    _frame(op, Scene.KEEP)

    def pause():
        op.ctx.run_context.is_context_pause = True
        return Scene.KEEP

    op.last_screenshot_time += 1
    op._observe = pause
    assert not op.recover().is_fail
    op.ctx.run_context.is_context_pause = False
    _frame(op, Scene.KEEP)
    op.ctx.controller.click.assert_not_called()


def test_warehouse_sale_cannot_be_ignored_after_deposit(op, monkeypatch):
    op._stored = True
    monkeypatch.setattr(recovery, 'warehouse_sale_state', Mock(return_value='取消出售'))
    op._click_guarded_text = Mock(return_value=None)
    assert _stable(op, Scene.WAREHOUSE).is_fail
    op._click_guarded_text.assert_not_called()


@pytest.mark.parametrize(('header', 'title', 'allowed'), [
    ('全部(280/280)', '撤离奖励', False),
    ('全部(279/280)', '撤离奖励', True),
    ('材料(20/280)', '撤离奖励', False),
    ('', '撤离奖励', False),
    ('全部(279/280)', '', False),
    ('全部(280/280)', '背包(0/20)', True),
])
def test_reward_only_needs_verified_space_before_leaving(op, monkeypatch, header, title, allowed):
    # 保留归档图里的撤离奖励，只把安全箱替换成已清空的实拍画面。
    frame = sale_frame('warehouse_after_settle')
    empty = sale_frame('warehouse_after_deposit')
    frame[830:960] = empty[830:960]
    op.last_screenshot = empty if title.startswith('背包') else frame
    op._stored = True
    op._click_guarded_text = Mock(return_value=None)
    op.ctx.ocr_service.get_ocr_result_list.return_value = [Mock(data=title, x=0, y=0)]
    monkeypatch.setattr(recovery, 'warehouse_sale_state', Mock(return_value=None))
    monkeypatch.setattr(store_carried, 'read_carried_backpack', Mock(return_value=(0, 20)))
    monkeypatch.setattr(settle.BagelSettleWarehouse, '_warehouse_ready', lambda _: True)
    monkeypatch.setattr(settle.BagelSettleWarehouse, 'execute', Mock(side_effect=AssertionError))
    monkeypatch.setattr(settle.screen, 'read_area', Mock(return_value=header))
    for _ in range(10):
        result = _stable(op, Scene.WAREHOUSE)
        if result.is_fail or op._click_guarded_text.called:
            break
    if allowed:
        assert op._click_guarded_text.call_args.args[1:3] == ('贝果-仓库', '返回研究站')
        popup = _stable(op, Scene.REWARD)
        if title == '撤离奖励':
            assert op._click_guarded_text.call_args.args[1:3] == ('贝果-仓库', '撤离奖励确认')
        else:
            assert popup.is_fail
            op._click_guarded_text.assert_called_once()
    else:
        op._click_guarded_text.assert_not_called()
        assert result.is_fail
        if header == '全部(280/280)':
            assert '空位不足' in result.status


@pytest.mark.parametrize('stored', [False, True])
def test_reward_prompt_alone_never_confirms_transfer(op, stored):
    op._stored = stored
    op._click_guarded_text = Mock(return_value=None)
    assert _stable(op, Scene.REWARD).is_fail
    op._click_guarded_text.assert_not_called()


@pytest.mark.parametrize('event', ['暂停恢复', '仅恢复通知', '重新执行', '返回入口', '点击未发送'])
def test_reward_authorization_expires_before_confirmation(op, monkeypatch, event):
    """奖励确认只属于刚刚核对过的结算仓库。"""
    op._stored = True
    monkeypatch.setattr(recovery, 'warehouse_sale_state', Mock(return_value=None))
    monkeypatch.setattr(recovery, 'carried_is_empty', Mock(return_value=True))
    check = Mock()
    check.verify_warehouse_capacity.return_value = op.round_success(data={'reward_reserve': 1})
    monkeypatch.setattr(recovery, 'BagelSettleWarehouse', Mock(return_value=check))
    blocked = op.round_retry('未找到 返回研究站') if event == '点击未发送' else None
    op._click_guarded_text = Mock(return_value=blocked)
    _stable(op, Scene.WAREHOUSE)
    op._click_guarded_text.assert_called_once()
    assert op._click_guarded_text.call_args.args[1:3] == ('贝果-仓库', '返回研究站')
    if event == '暂停恢复':
        op.handle_pause()
        op.handle_resume()
    elif event == '仅恢复通知':
        # 暂停通知送达前就恢复时，宿主会跳过暂停回调。
        op.handle_resume()
    elif event == '重新执行':
        monkeypatch.setattr(recovery.BagelOperation, 'handle_init', Mock())
        op.handle_init()
    elif event == '返回入口':
        op.round_by_click_area = Mock(return_value=op.round_success())
        _stable(op, Scene.HUB)
        op.round_by_click_area.assert_called_once()
    assert _stable(op, Scene.REWARD).is_fail
    op._click_guarded_text.assert_called_once()


@pytest.mark.parametrize('paused', [True, False])
def test_warehouse_recheck_counts_running_time_only(op, monkeypatch, paused):
    """首次容量模糊后，暂停不占复核期限，正常运行超时则不能点击。"""
    op._stored = True
    op._current_node_start_time = op.last_screenshot_time
    op._click_guarded_text = Mock(return_value=None)
    monkeypatch.setattr(framework, 'time', recovery.time)
    monkeypatch.setattr(recovery, 'warehouse_sale_state', Mock(return_value=None))
    monkeypatch.setattr(recovery, 'carried_is_empty', Mock(return_value=True))
    monkeypatch.setattr(settle.BagelSettleWarehouse, '_warehouse_ready', lambda _: True)
    monkeypatch.setattr(settle, 'safe_occupied_indices', Mock(return_value=()))
    monkeypatch.setattr(settle, 'reward_occupied_indices', Mock(return_value=(0,)))
    monkeypatch.setattr(settle.screen, 'read_area', Mock(side_effect=['', '全部(279/280)']))
    assert not _stable(op, Scene.WAREHOUSE).is_fail
    op._click_guarded_text.assert_not_called()
    if paused:
        op.ctx.run_context.is_context_running = False
        op._on_pause()
    op.last_screenshot_time += 6
    if paused:
        op.ctx.run_context.is_context_running = True
        op._on_resume()
    result = _stable(op, Scene.WAREHOUSE)
    assert result.is_fail is not paused
    assert op._click_guarded_text.called is paused


@pytest.mark.parametrize(('backpack', 'safe', 'empty'), [
    ((0, 20), (), True), ((4, 20), (), False), ((0, 20), (1,), False),
    (None, (), False), ((0, 20), None, False),
])
def test_confirm_both_containers_empty(op, monkeypatch, backpack, safe, empty):
    monkeypatch.setattr(store_carried, 'read_carried_backpack', Mock(return_value=backpack))
    slots = None if safe is None else Mock(occupied=safe)
    monkeypatch.setattr(store_carried, 'inspect_safe_slots', Mock(return_value=slots))
    assert store_carried.carried_is_empty(op.ctx, op.last_screenshot) is empty


@pytest.mark.parametrize(('stamp', 'focus', 'clicks', 'startup'), [
    (100.0, True, 0, ''), (101.0, False, 0, ''), (101.0, True, 1, ''),
    (101.0, True, 0, '暂停'), (101.0, True, 0, '恢复'), (101.0, True, 0, '停止'),
    (101.0, False, 0, '正常'), (101.0, True, 1, '正常'),
])
def test_recovery_deposit_requires_new_frame_and_focus(op, monkeypatch, stamp, focus, clicks, startup):
    store = store_carried.BagelStoreCarried(
        op.ctx, startup=bool(startup), return_on_remaining=bool(startup), allow_input=None if startup else lambda: focus,
    )

    def interrupt(*_):
        if startup == '暂停':
            store.handle_pause()
            store.handle_resume()
        if startup == '恢复':
            store.handle_resume()
        if startup == '停止':
            op.ctx.run_context.is_context_running = False

    monkeypatch.setattr(store_carried, 'log', Mock(info=interrupt))
    monkeypatch.setattr(store_carried, 'is_foreground', lambda hwnd: focus)
    store.last_screenshot = np.zeros((2, 2, 3), dtype=np.uint8)
    store.last_screenshot_time = 100.0
    monkeypatch.setattr(store_carried, 'time', Mock(time=lambda: 101.0))
    monkeypatch.setattr(store_carried, 'warehouse_sale_state', Mock(return_value=None))
    monkeypatch.setattr(store_carried, 'read_carried_backpack', Mock(return_value=(2, 20)))
    monkeypatch.setattr(store_carried, 'read_area', Mock(return_value='1/100'))
    monkeypatch.setattr(store_carried, 'inspect_safe_slots', Mock(return_value=Mock(occupied=())))
    store.round_by_find_area = Mock(return_value=Mock(is_success=True))
    store.round_by_click_area = Mock(return_value=Mock(is_success=True))
    store.store_next()
    store.last_screenshot_time = stamp
    store.store_next()
    assert store.round_by_click_area.call_count == clicks
