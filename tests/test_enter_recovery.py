"""贝果独立启动只可暂离遗留局，已经结算的调查仍正常转存。"""

from __future__ import annotations

from unittest.mock import Mock

import numpy as np
import pytest
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.utils import cv2_utils

from bagel.defs import PLUGIN_DIR
from bagel.operation import enter as module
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


def test_reward_acknowledgement_is_limited_to_one_click(entry, monkeypatch):
    monkeypatch.setattr(BagelWorldRecovery, 'identify', Mock(return_value=Scene.REWARD))
    assert not entry.recover_start().is_success
    entry.node_clicked = True
    assert not entry.recover_start().is_success
    entry._click_guarded_text.assert_called_once()
    assert entry._click_guarded_text.call_args.args[1:3] == ('贝果-仓库', '撤离奖励确认')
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
