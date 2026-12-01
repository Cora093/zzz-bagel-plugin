"""电子保险箱光圈解锁：完成条件是提示消失，点按数不是出口。"""

from unittest.mock import Mock, call

import numpy as np
import pytest
from one_dragon.base.operation.operation_round_result import OperationRoundResultEnum

from bagel.defs import INTERACT_TAP_SECONDS
from bagel.operation import unlock_safe
from bagel.operation.unlock_safe import BagelUnlockSafe


@pytest.fixture
def op(monkeypatch: pytest.MonkeyPatch) -> BagelUnlockSafe:
    ctx = Mock()
    result = BagelUnlockSafe(ctx)
    result.last_screenshot = np.zeros((1, 1, 3), np.uint8)
    result.areas = set()
    monkeypatch.setattr(result, 'is_bagel_result', lambda: False)
    monkeypatch.setattr(
        result, 'round_by_find_area',
        lambda _screen, _screen_name, area: Mock(is_success=area in result.areas),
    )
    return result


def show_ring(monkeypatch: pytest.MonkeyPatch, ring: tuple[str, float] | None) -> None:
    monkeypatch.setattr(unlock_safe, 'unlock_ring', lambda _screen: ring)


def test_prompt_gone_hands_over_to_search_wait_even_before_search_state(op: BagelUnlockSafe) -> None:
    """进度条满后面板切入：提示已消失、标题可见但搜查状态还没出现，不判失败。"""
    op.hits_done = 3
    op.areas = {'电子保险箱标题', '搜查安全箱'}
    result = op.timing_hits()
    assert result.is_success
    assert result.status == BagelUnlockSafe.STATUS_UNLOCKED


def test_prompt_gone_without_panel_is_left_to_search_wait(op: BagelUnlockSafe) -> None:
    """过渡帧什么都认不出时也不在此处判失败，由等待节点复核后再判。"""
    result = op.timing_hits()
    assert result.is_success
    assert result.status == BagelUnlockSafe.STATUS_UNLOCKED
    assert not result.is_fail


def test_reappearing_prompt_resumes_same_ring_sequence(op: BagelUnlockSafe, monkeypatch: pytest.MonkeyPatch) -> None:
    """漏一帧后，提示和标题同时恢复时立即处理当前光圈，随后继续时序点按。"""
    op._init_network()
    op._current_node = op._node_map['时序点按解锁']
    result = op.timing_hits()
    op._current_node = op._get_next_node(result)
    assert op._current_node.cn == '等待电子保险箱搜查面板'
    op.areas = {'大保险解锁提示', '电子保险箱标题'}
    show_ring(monkeypatch, ('红', 200))
    recovered = op.wait_search()
    assert op._get_next_node(recovered).cn == '时序点按解锁'
    assert op.hits_done == 1
    op.timing_hits()
    assert op.hits_done == 1


def test_search_wait_still_fails_after_confirmed_return_to_hud(op: BagelUnlockSafe) -> None:
    """回到局内 HUD 持续 0.5 秒才判解锁被打断。"""
    op.areas = {'按键-普通攻击'}
    op.last_screenshot_time = 100.0
    assert op.wait_search().result == OperationRoundResultEnum.WAIT
    op.last_screenshot_time = 100.5
    result = op.wait_search()
    assert result.is_fail
    assert result.status == '解锁被打断，已返回局内'


def test_keeps_pressing_after_required_hits_while_prompt_remains(
    op: BagelUnlockSafe, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """点满 4 次进度条仍未满：提示还在就继续点按，不提前结束。"""
    op.areas = {'大保险解锁提示'}
    op.hits_done = 4
    show_ring(monkeypatch, ('黄', 200))
    result = op.timing_hits()
    assert result.result == OperationRoundResultEnum.WAIT
    assert op.hits_done == 5
    assert op.ctx.controller.interact.call_args_list == [
        call(press=True, press_time=INTERACT_TAP_SECONDS, release=True),
    ]


@pytest.mark.parametrize(('rings', 'hits'), [
    pytest.param([('红', 125), ('红', 197), ('红', 235), None], 1, id='入口截图已过小圈'),
    pytest.param([('红', 200)], 1, id='入口截图已在命中范围'),
    pytest.param([('红', 190), ('红', 210), ('红', 235), None, ('黄', 140), ('黄', 200), ('黄', 235)], 2, id='每圈只点一次'),
    pytest.param([('红', 200), None, ('黄', 230)], 1, id='首见已超范围放过'),
    pytest.param([('黄', 151), ('黄', 163), ('黄', 168), ('红', 170), ('黄', 169)], 0, id='低于185不早按'),
    pytest.param([('黄', 186), ('红', 170), ('黄', 169), ('黄', 172), ('红', 175)], 1, id='停住混红与闪烁帧不连按'),
    pytest.param([('黄', 190), ('黄', 95), ('黄', 192)], 2, id='无空帧时小圈可重新上膛'),
])
def test_ring_presses(
    op: BagelUnlockSafe, monkeypatch: pytest.MonkeyPatch, rings: list[tuple[str, float] | None], hits: int,
) -> None:
    """首圈与界面同时出现，不要求先看到小圈；之后每圈只在命中范围内点一次。"""
    op.areas = {'大保险解锁提示'}
    for ring in rings:
        show_ring(monkeypatch, ring)
        op.timing_hits()
    assert op.hits_done == hits
