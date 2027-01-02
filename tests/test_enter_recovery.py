"""贝果独立启动只可暂离遗留局，已经结算的调查仍正常转存。"""

from __future__ import annotations

from unittest.mock import Mock

import numpy as np
import pytest
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.utils import cv2_utils

from bagel.defs import PLUGIN_DIR
from bagel.operation import enter as module
from bagel.operation import go_back
from bagel.operation import operation as common
from bagel.operation.claim_auction_coin import BagelClaimAuctionCoin
from bagel.operation.enter import BagelEnter
from bagel.operation.exit import BagelExit
from bagel.operation.wait_warehouse import BagelWaitWarehouse
from bagel.operation.world_recovery import BagelWorldRecovery, Scene


@pytest.fixture
def entry(monkeypatch: pytest.MonkeyPatch) -> BagelEnter:
    op = BagelEnter(Mock(), allow_clear_loadout=True, prepare_shortcut_entry=True, claim_daily_auction_coin=True)
    op.ctx.run_context.is_context_running = True
    op.ctx.run_context.is_context_pause = False
    op.ctx.run_context.is_context_stop = False
    op.need_check_game_win = False
    op._init_network()
    op._current_node = op._node_map['恢复启动贝果局']
    op.last_screenshot = np.zeros((1080, 1920, 3), dtype=np.uint8)
    op._has = Mock(return_value=False)
    op._at_main_page = Mock(return_value=False)
    op.screenshot = Mock()
    op.round_by_click_area = Mock(return_value=op.round_success())
    op.round_by_find_and_click_area = Mock(return_value=op.round_success())
    op._click_guarded_text = Mock(return_value=None)
    monkeypatch.setattr(BagelWorldRecovery, 'execute', Mock(return_value=OperationResult(True, '已返回大世界')))
    monkeypatch.setattr(BagelExit, 'execute', Mock(return_value=OperationResult(True, '已退出')))
    monkeypatch.setattr(BagelWaitWarehouse, 'execute', Mock(return_value=OperationResult(True, '已到结算仓库')))
    monkeypatch.setattr(BagelClaimAuctionCoin, 'execute', Mock(return_value=OperationResult(True)))
    return op


@pytest.mark.parametrize('scene', [Scene.HUD, Scene.PANEL, Scene.PAUSE, Scene.KEEP, Scene.LOSS, Scene.BLOCKED])
def test_unfinished_raid_never_reenters_or_counts_as_success(entry, monkeypatch, scene):
    monkeypatch.setattr(BagelWorldRecovery, 'identify', Mock(return_value=scene))
    result = entry.recover_start()
    assert result.is_fail and '停止' in result.status
    assert entry._get_next_node(result) is None
    assert entry.out_of_raid_retry_failure(OperationResult(False, result.status)) is None
    BagelWorldRecovery.execute.assert_called_once_with()
    BagelWaitWarehouse.execute.assert_not_called()
    entry.round_by_click_area.assert_not_called()
    entry.round_by_find_and_click_area.assert_not_called()


def test_recovery_failure_keeps_original_reason(entry, monkeypatch):
    monkeypatch.setattr(BagelWorldRecovery, 'identify', Mock(return_value=Scene.KEEP))
    BagelWorldRecovery.execute.return_value = OperationResult(False, '无法确认暂离会保留背包')
    result = entry.recover_start()
    assert result.is_fail and result.status == '无法确认暂离会保留背包'
    assert entry._get_next_node(result) is None


@pytest.mark.parametrize('scene', [Scene.KEEP, Scene.COIN])
@pytest.mark.parametrize('outcome', ['人工结束', '未知结果', '额外数据'])
def test_unexpected_child_result_stops_before_warehouse(entry, monkeypatch, scene, outcome):
    monkeypatch.setattr(BagelWorldRecovery, 'identify', Mock(return_value=scene))
    child = BagelWorldRecovery if scene == Scene.KEEP else BagelWaitWarehouse
    expected = '已返回大世界' if scene == Scene.KEEP else '已到结算仓库'
    child.execute.return_value = (OperationResult(True, expected, data={}) if outcome == '额外数据'
                                  else OperationResult(True, outcome))
    result = entry.recover_start()
    assert result.is_fail and entry._get_next_node(result) is None
    if outcome == '人工结束':
        assert result.status == '人工结束'
    else:
        assert '未知' in result.status
    BagelExit.execute.assert_not_called()
    entry.ctx.controller.click.assert_not_called()


@pytest.mark.parametrize(('area', 'scene'), [('提示', Scene.LOSS), ('按键-普通攻击', Scene.UNKNOWN)])
def test_previous_loss_confirmation_path_is_never_used(entry, monkeypatch, area, scene):
    entry._has = Mock(side_effect=lambda label, *_: label == area)
    monkeypatch.setattr(BagelWorldRecovery, 'identify', Mock(return_value=scene))
    monkeypatch.setattr(module, 'read_area', Mock(return_value='00:03.05'))
    result = entry.recover_start()
    BagelExit.execute.assert_not_called()
    assert result.is_fail
    assert BagelWorldRecovery.execute.call_count == int(scene == Scene.LOSS)


@pytest.mark.parametrize('scene', [Scene.RESULT, Scene.COIN, Scene.MATERIAL, Scene.WAREHOUSE, Scene.PREPARE, Scene.MAP])
def test_finished_raid_and_safe_preparation_keep_existing_entry_path(entry, monkeypatch, scene):
    monkeypatch.setattr(BagelWorldRecovery, 'identify', Mock(return_value=scene))
    result = entry.recover_start()
    assert result.is_success and entry._get_next_node(result).cn == '处理启动仓库'
    BagelWorldRecovery.execute.assert_not_called()
    assert BagelWaitWarehouse.execute.call_count == int(scene in (Scene.RESULT, Scene.COIN, Scene.MATERIAL))
    if scene == Scene.RESULT:
        assert entry._click_guarded_text.call_args.args[1:3] == ('贝果-结算', '继续')


def test_standalone_reward_prompt_without_capacity_proof_must_stop(entry, monkeypatch):
    monkeypatch.setattr(BagelWorldRecovery, 'identify', Mock(return_value=Scene.REWARD))
    result = entry.recover_start()
    assert result.is_fail and '仓库' in result.status
    assert entry._get_next_node(result) is None
    assert entry.out_of_raid_retry_failure(OperationResult(False, result.status)) is None
    entry._click_guarded_text.assert_not_called()
    entry.ctx.controller.click.assert_not_called()
    BagelWaitWarehouse.execute.assert_not_called()
    BagelExit.execute.assert_not_called()


@pytest.mark.parametrize(('focused', 'age', 'paused', 'allowed'), [
    (True, 0.4, False, True), (False, 0.4, False, False),
    (True, 2.1, False, False), (True, 0.4, True, False),
])
def test_start_click_rechecks_after_ocr(entry, monkeypatch, focused, age, paused, allowed):
    monkeypatch.setattr(module, 'is_foreground', lambda hwnd: focused)
    monkeypatch.setattr(module, 'time', Mock(time=lambda: 100.0))
    entry.last_screenshot_time = 100.0 - age
    if paused:
        entry.handle_pause()
    assert (entry._check_start_click() is None) is allowed


@pytest.mark.parametrize('node', ['恢复启动贝果局', '打开贝果主页面', '领取每日竞拍硬币', '打开贝果选图'])
def test_suspended_investigation_blocks_both_shortcut_and_direct_entry(entry, monkeypatch, node):
    monkeypatch.setattr(BagelWorldRecovery, 'identify', Mock(return_value=Scene.HUB))
    monkeypatch.setattr(module, 'read_area', Mock(return_value='前往空洞进行中'))
    entry._at_main_page.return_value = True
    entry._current_node = entry._node_map[node]
    result = entry._current_node.op_method(entry)
    assert result.is_fail and '进行中' in result.status
    assert entry._get_next_node(result) is None
    assert entry.out_of_raid_retry_failure(OperationResult(False, result.status)) is None
    BagelClaimAuctionCoin.execute.assert_not_called()
    entry.round_by_click_area.assert_not_called()
    entry.round_by_find_and_click_area.assert_not_called()
    entry._click_guarded_text.assert_not_called()


def test_suspended_badge_blocks_reentry_even_if_ocr_misses_text(entry, monkeypatch):
    entry._at_main_page.return_value = True
    entry.last_screenshot[915:938, 1388:1476] = (230, 199, 87)
    monkeypatch.setattr(module, 'read_area', Mock(return_value='前往空洞'))
    assert entry.open_map().is_fail
    entry.round_by_find_and_click_area.assert_not_called()
    entry._click_guarded_text.assert_not_called()


def test_standard_hub_still_opens_selection(entry, monkeypatch):
    entry.last_screenshot = cv2_utils.read_image(str(PLUGIN_DIR.parent / 'docs/materials/screens/hub_main.webp'))
    assert entry.last_screenshot is not None
    entry._at_main_page.return_value = True
    monkeypatch.setattr(module, 'read_area', Mock(return_value='前往空洞'))
    assert not entry.open_map().is_fail
    entry._click_guarded_text.assert_called_once()
    assert entry._click_guarded_text.call_args.args[1:3] == ('贝果计划-主页面', '前往空洞')


@pytest.fixture
def map_entry(entry, monkeypatch):
    """走真实截图与点击前复核，只替换画面来源、OCR、键鼠和时钟。"""
    del entry.screenshot, entry._click_guarded_text
    entry._current_node = entry._node_map['打开贝果选图']
    entry._at_main_page.return_value = True
    entry.update_screen_after_operation = Mock()
    entry.ctx.screen_loader.get_area.return_value = Mock(text='前往空洞', lcs_percent=1.0)
    entry.ctx.ocr_service.get_ocr_result_list.return_value = [Mock(data='前往空洞')]
    entry.ctx.controller.screenshot.side_effect = [(stamp, entry.last_screenshot) for stamp in (99.4, 99.6, 99.8)]
    monkeypatch.setattr(module, 'read_area', Mock(return_value='前往空洞'))
    monkeypatch.setattr(module, 'is_foreground', lambda hwnd: True)
    monkeypatch.setattr(module, 'time', Mock(time=lambda: 100.0))
    monkeypatch.setattr(common, 'time', Mock())
    return entry


@pytest.mark.parametrize('step', ['传送', '领币'])
def test_pause_before_map_allows_fresh_hub_but_requires_difficulty_recheck(map_entry, monkeypatch, step):
    op = map_entry

    def pause_in_child(*_):
        op.handle_pause()
        op.handle_resume()
        return OperationResult(True, BagelClaimAuctionCoin.STATUS_CLAIMED if step == '领币' else None)

    if step == '传送':
        monkeypatch.setattr(module, 'Transport', Mock())
        monkeypatch.setattr(module, 'execute_foreign_operation', pause_in_child)
        assert op.transport_for_shortcut().is_success
    else:
        BagelClaimAuctionCoin.execute.side_effect = pause_in_child
        assert op.claim_daily_auction_coin_step().is_success
    op.screenshot()
    assert not op.open_map().is_fail
    op.ctx.controller.click.assert_called_once()
    assert op._resume_check
    op._map_state = Mock(return_value='ok')
    assert op.choose_difficulty().is_success
    assert not op._resume_check


@pytest.mark.parametrize('step', ['截图', 'OCR'])
def test_pause_interleaved_with_map_detection_discards_only_current_frame(map_entry, step):
    op = map_entry

    def interrupted(*args, **kwargs):
        op.handle_pause()
        op.handle_resume()
        return (99.4, op.last_screenshot) if step == '截图' else [Mock(data='前往空洞')]

    interrupt = op.ctx.controller.screenshot if step == '截图' else op.ctx.ocr_service.get_ocr_result_list
    interrupt.side_effect = interrupted
    op.screenshot()
    assert not op.open_map().is_fail
    op.ctx.controller.click.assert_not_called()
    interrupt.side_effect = None
    op.ctx.controller.screenshot.side_effect = [(99.8, op.last_screenshot)]
    op.screenshot()
    assert not op.open_map().is_fail
    op.ctx.controller.click.assert_called_once()
    assert op._resume_check


def test_repeated_frame_after_pause_is_not_new_evidence(map_entry):
    op = map_entry
    op.ctx.controller.screenshot.side_effect = [(stamp, op.last_screenshot) for stamp in (99.4, 99.4, 99.8)]
    op.screenshot()
    op.handle_pause()
    op.handle_resume()
    op.screenshot()
    assert not op.open_map().is_fail
    op.ctx.controller.click.assert_not_called()
    op.screenshot()
    assert not op.open_map().is_fail
    op.ctx.controller.click.assert_called_once()


def test_resume_event_alone_invalidates_interrupted_screenshot(map_entry):
    op = map_entry
    op.screenshot()
    op.handle_resume()
    assert not op.open_map().is_fail
    op.ctx.controller.click.assert_not_called()
    op.screenshot()
    assert not op.open_map().is_fail
    op.ctx.controller.click.assert_called_once()
    assert op._resume_check


def test_pause_during_difficulty_check_does_not_authorize_preparation(map_entry):
    op = map_entry
    op.screenshot()

    def interrupted():
        op.handle_pause()
        op.handle_resume()
        return 'ok'

    op._map_state = interrupted
    assert not op.choose_difficulty().is_success
    assert op._resume_check
    op.ctx.controller.click.assert_not_called()


@pytest.mark.parametrize('interrupt', ['无奖励', '未返回', '已暂停', '超时', '正常'])
def test_starting_reward_requires_uninterrupted_verified_return(map_entry, monkeypatch, interrupt):
    op = map_entry
    op.screenshot()
    op._has = lambda name, _: name in ('放入仓库', '返回研究站')
    monkeypatch.setattr(module, 'warehouse_sale_state', lambda *_: None)
    monkeypatch.setattr(go_back, 'warehouse_sale_state', lambda *_: None)
    monkeypatch.setattr(module, 'read_carried_backpack', lambda *_: 0)
    monkeypatch.setattr(module, 'read_area', lambda *_: '全部(270/280)')
    stored = OperationResult(True, '安全箱已空', data={'reward_reserve': int(interrupt != '无奖励')})
    monkeypatch.setattr(module.BagelSettleWarehouse, 'execute', lambda _: stored)

    def run_return(child):
        child._has = lambda *_: True
        child.last_screenshot = op.last_screenshot
        child.last_screenshot_time = 99.9
        child.round_by_find_and_click_area = Mock(return_value=child.round_success())
        actions = []

        def guarded(_image, _screen, area, check):
            if area == '撤离奖励确认' and interrupt == '已暂停':
                op.handle_pause()
                op.handle_resume()
            if area == '撤离奖励确认' and interrupt == '超时':
                child.operation_start_time = 1.0
            error = check()
            if error is None:
                actions.append(area)
            return error

        child._click_guarded_text = guarded
        if interrupt != '未返回':
            assert child.return_station().is_success
        child.last_screenshot_time = 100.2
        monkeypatch.setattr(module, 'time', Mock(time=lambda: 100.3))
        result = child.wait_entry()
        assert result.is_fail == (interrupt != '正常')
        assert actions.count('撤离奖励确认') == int(interrupt == '正常')
        child.round_by_find_and_click_area.assert_not_called()
        if result.is_fail:
            return OperationResult(False, result.status)
        assert result.status == '等待撤离奖励提示关闭'
        child._at_reward = lambda: False
        child._arrival_status = lambda: '已返回贝果入口'
        arrived = child.wait_entry()
        return OperationResult(arrived.is_success, arrived.status)

    monkeypatch.setattr(module.BagelReturn, 'execute', run_return)
    assert op.handle_starting_warehouse().is_success == (interrupt == '正常')


def test_map_click_checks_timeout_after_ocr(map_entry):
    op = map_entry
    op.screenshot()
    op.operation_start_time = 1.0
    assert op.open_map().is_fail
    op.ctx.controller.click.assert_not_called()
