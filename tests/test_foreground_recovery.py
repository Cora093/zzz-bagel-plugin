"""前台失焦恢复与电子保险箱失焦透传（issue #278）。"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import Mock, call

import numpy as np
import pytest
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.base.operation.operation_round_result import OperationRoundResultEnum

from bagel import app as bagel_app
from bagel.operation import unlock_safe
from bagel.operation.operation import BagelOperation, BagelRecoverableFailure
from bagel.route import route_walker, window_focus
from bagel.route.input_worker import BagelInputWorker
from bagel.route.route_walker import BagelRouteWalker
from bagel.vision.prompt_list import PromptRow

from .prompt_frames import ObservedFrame

GAME_HWND = 4242
OTHER_HWND = 0x200
SELF_HWND = 0x300
SELF_PID = 7777


class FakeClock:
    """可推进的假时钟；每次 sleep 后触发回调，用来模拟窗口切回或任务停止。"""

    def __init__(self, start: float = 100.0) -> None:
        self.now: float = start
        self.sleeps: list[float] = []
        self.on_sleep = None

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now

    def perf_counter(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep(self)


class FakeLog:
    """记录格式化后的日志消息，避免依赖全局 logger 的输出端。"""

    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def _add(self, level: str, message: str, *args: object, **_kwargs: object) -> None:
        text = message % args if args else message
        self.messages.append((level, text))

    def debug(self, message: str, *args: object, **kwargs: object) -> None:
        self._add('DEBUG', message, *args, **kwargs)

    def info(self, message: str, *args: object, **kwargs: object) -> None:
        self._add('INFO', message, *args, **kwargs)

    def warning(self, message: str, *args: object, **kwargs: object) -> None:
        self._add('WARNING', message, *args, **kwargs)

    def error(self, message: str, *args: object, **kwargs: object) -> None:
        self._add('ERROR', message, *args, **kwargs)

    def texts(self, level: str | None = None) -> list[str]:
        return [text for name, text in self.messages if level is None or name == level]


@dataclass
class FocusState:
    """模拟当前前台窗口、自身 PID 与窗口信息，并记录拉回动作。"""

    foreground_hwnd: int = GAME_HWND
    self_pid: int = SELF_PID
    windows: dict[int, tuple[int, str, str]] = field(default_factory=dict)
    iconic: set[int] = field(default_factory=set)
    active_calls: list[int] = field(default_factory=list)
    restore_calls: list[int] = field(default_factory=list)
    force_calls: list[int] = field(default_factory=list)
    release_calls: list[object] = field(default_factory=list)
    on_active = None
    on_force = None

    def __post_init__(self) -> None:
        self.windows.setdefault(GAME_HWND, (5555, '绝区零', 'ZenlessZoneZero.exe'))
        self.windows.setdefault(OTHER_HWND, (6666, '记事本', 'notepad.exe'))
        self.windows.setdefault(SELF_HWND, (self.self_pid, '一条龙', 'OneDragon.exe'))

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(route_walker, 'is_foreground', self.is_foreground)
        monkeypatch.setattr(route_walker, 'get_foreground_hwnd', lambda: self.foreground_hwnd)
        monkeypatch.setattr(
            route_walker, 'get_window_pid',
            lambda hwnd: self.windows.get(hwnd, (0, 'unknown', 'unknown'))[0],
        )
        monkeypatch.setattr(
            route_walker, 'get_window_title',
            lambda hwnd: self.windows.get(hwnd, (0, 'unknown', 'unknown'))[1],
        )
        monkeypatch.setattr(
            route_walker, 'get_window_process_name',
            lambda pid: next(
                (proc for _hwnd, (win_pid, _title, proc) in self.windows.items() if win_pid == pid),
                'unknown',
            ),
        )
        monkeypatch.setattr(route_walker, 'current_process_id', lambda: self.self_pid)
        monkeypatch.setattr(route_walker, 'is_window_iconic', lambda hwnd: hwnd in self.iconic)
        monkeypatch.setattr(route_walker, 'restore_window', self.restore)
        monkeypatch.setattr(route_walker, 'force_foreground_window', self.force)
        monkeypatch.setattr(route_walker, 'release_flow_inputs', self.release)

    def is_foreground(self, hwnd: int) -> bool:
        return int(hwnd) == self.foreground_hwnd

    def active(self) -> bool:
        self.active_calls.append(self.foreground_hwnd)
        if self.on_active is not None:
            self.on_active()
        return True

    def restore(self, hwnd: int) -> None:
        self.restore_calls.append(int(hwnd))
        self.iconic.discard(int(hwnd))

    def force(self, hwnd: int, guard=None) -> None:
        self.force_calls.append(int(hwnd))
        if self.on_force is not None:
            self.on_force()

    def release(self, ctx: object, **kwargs: object) -> None:
        self.release_calls.append((ctx, kwargs))


@dataclass
class Env:
    walker: BagelRouteWalker
    worker: Mock
    ctx: Mock
    clock: FakeClock
    focus: FocusState
    fake_log: FakeLog


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Env:
    clock = FakeClock()
    fake_log = FakeLog()
    monkeypatch.setattr(route_walker, 'log', fake_log)
    focus = FocusState()
    monkeypatch.setattr(route_walker, 'BagelRouteStore', Mock())
    monkeypatch.setattr(route_walker, 'load_map_locators', Mock(return_value=[Mock()]))
    monkeypatch.setattr(route_walker, 'time', clock)
    monkeypatch.setattr(BagelOperation, '_after_round_wait', Mock())
    ctx = Mock()
    ctx.controller.game_config.turn_dx = 1.0
    ctx.controller.game_win.get_hwnd.return_value = GAME_HWND
    ctx.controller.game_win.active.side_effect = focus.active
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_context_pause = False
    ctx.run_context.is_context_running = True
    worker = Mock(spec_set=BagelInputWorker)
    worker.instant_idle = True
    monkeypatch.setattr(route_walker, 'BagelInputWorker', Mock(return_value=worker))
    focus.install(monkeypatch)
    walker = BagelRouteWalker(ctx)
    # DEBUG 下截图统计会查询游戏进程，避免把模拟窗口句柄传给系统。
    monkeypatch.setattr(walker.capture_stats, '_cpu_times', Mock(return_value=(0.0, None)))
    walker.last_screenshot = np.zeros((1, 1, 3), np.uint8)
    walker.last_screenshot_time = 99.0
    return Env(walker, worker, ctx, clock, focus, fake_log)


def test_none_hwnd_keeps_foreground_compatible(env: Env) -> None:
    """拿不到游戏窗口句柄时按前台处理，避免误停或消耗拉回次数。"""
    env.ctx.controller.game_win.get_hwnd.return_value = None
    env.focus.foreground_hwnd = OTHER_HWND
    assert env.walker._foreground_gate() is None
    assert env.walker.refocus_count == 0
    assert env.worker.cancel_pending_inputs.call_count == 0


def test_execute_one_round_stops_on_self_window_without_running_node(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """每轮检查遇到一条龙自身窗口时直接停机，不执行节点也不调用拉回。"""
    parent = Mock()
    monkeypatch.setattr(BagelOperation, '_execute_one_round', parent)
    finish_round = Mock()
    monkeypatch.setattr(env.walker.capture_stats, 'finish_round', finish_round)
    env.focus.foreground_hwnd = SELF_HWND

    result = env.walker._execute_one_round()

    assert result.is_fail
    assert result.status == BagelRouteWalker.STATUS_NOT_FOREGROUND
    assert env.walker.decision == '游戏不在前台 · 已停止'
    parent.assert_not_called()
    assert env.focus.active_calls == []
    assert finish_round.call_args_list == [call('其他', close=True)]


def test_wait_within_two_seconds_resets_old_state_without_counting_refocus(env: Env) -> None:
    """失焦先全停输入；2 秒内自行回前台不拉回、不计次数，旧选行与旧帧作废。"""
    walker, worker, focus, clock = env.walker, env.worker, env.focus, env.clock
    focus.foreground_hwnd = OTHER_HWND
    walker.prompt_frame = object()
    walker._text_regions[('贝果-局内', '调查收益')] = (np.zeros((1, 1, 3), np.uint8), True)
    walker.scanned_rows.add(('pickup', '某物品', 1))
    walker.selection.stamp = 50.0
    walker.selection.stable = True
    walker.selection.previous = PromptRow(555, 'pickup', '某物品')
    walker.small_step_since = 10.0
    walker.card_lost_since = 11.0
    walker.cleanup_since = 12.0
    walker.slow_stuck_since = ((0.0, 0.0), 13.0)
    walker.locate_miss_since = 14.0
    walker.angle_miss_since = 15.0
    clock.on_sleep = lambda cur: setattr(focus, 'foreground_hwnd', GAME_HWND) \
        if cur.now >= 100.3 else None

    result = walker._foreground_gate()

    assert result is not None
    assert result.result == OperationRoundResultEnum.WAIT
    assert result.status == '游戏回到前台，按新画面重新观察'
    assert walker.refocus_count == 0
    assert focus.active_calls == []
    assert focus.force_calls == []
    worker.cancel_pending_inputs.assert_called_once_with()
    assert len(focus.release_calls) == 1
    assert 0.3 <= sum(clock.sleeps) < 2.0
    assert all(0 < value <= route_walker.FOREGROUND_POLL_SECONDS for value in clock.sleeps)
    assert walker.prompt_frame is None
    assert walker._text_regions == {}
    assert walker.scanned_rows == set()
    assert walker.selection.stable is False
    assert walker.selection.previous is None
    assert walker.selection.stamp == walker.last_input_frame
    assert walker.last_input_frame >= 100.3
    assert walker.small_step_since is None
    assert walker.card_lost_since is None
    assert walker.cleanup_since is None
    assert walker.slow_stuck_since is None
    assert walker.locate_miss_since is None
    assert walker.angle_miss_since is None
    worker.set_turn_paused.assert_called_with(False)
    assert walker.foreground_stop_reason is None


def test_self_window_is_not_refocused_and_stop_log_has_window_info(env: Env) -> None:
    """2 秒后前台是一条龙自身进程窗口：0 次拉回直接停机并记录窗口信息。"""
    walker, focus, clock, fake_log = env.walker, env.focus, env.clock, env.fake_log
    focus.foreground_hwnd = SELF_HWND

    result = walker._foreground_gate()

    assert result is not None and result.is_fail
    assert result.status == BagelRouteWalker.STATUS_NOT_FOREGROUND
    assert walker.decision == '游戏不在前台 · 已停止'
    assert walker.refocus_count == 0
    assert focus.active_calls == []
    assert focus.force_calls == []
    assert clock.now == pytest.approx(102.0, abs=1e-6)
    assert walker.foreground_stop_reason == 'self_window'
    assert walker.foreground_stop_window['hwnd'] == SELF_HWND
    assert walker.foreground_stop_window['title'] == '一条龙'
    assert walker.foreground_stop_window['process'] == 'OneDragon.exe'
    warnings = fake_log.texts('WARNING')
    assert any(
        'self_window' in text and '0/3' in text and '0x300' in text
        and '一条龙' in text and 'OneDragon.exe' in text
        for text in warnings
    )


def test_external_window_allows_three_refocus_per_raid_and_new_raid_resets(env: Env) -> None:
    """外部窗口每隔 2 秒分层拉回，单局 3 次上限；第 4 次直接停机，新开一局从 0 计。"""
    walker, worker, focus, fake_log = env.walker, env.worker, env.focus, env.fake_log
    focus.on_active = lambda: setattr(focus, 'foreground_hwnd', GAME_HWND)

    for expected in (1, 2, 3):
        focus.foreground_hwnd = OTHER_HWND
        result = walker._foreground_gate()
        assert result is not None and result.result == OperationRoundResultEnum.WAIT
        assert walker.refocus_count == expected
        assert len(focus.active_calls) == expected
        assert walker.foreground_stop_reason is None

    focus.foreground_hwnd = OTHER_HWND
    active_before = len(focus.active_calls)
    result = walker._foreground_gate()

    assert result is not None and result.is_fail
    assert result.status == BagelRouteWalker.STATUS_NOT_FOREGROUND
    assert walker.refocus_count == 3
    assert len(focus.active_calls) == active_before
    assert walker.foreground_stop_reason == 'refocus_limit_reached'
    assert any(
        'refocus_limit_reached' in text and '3/3' in text
        for text in fake_log.texts('WARNING')
    )

    # 新开一局：新的执行器重新从 0 计，整次任务不设跨局上限。
    second = BagelRouteWalker(env.ctx)
    second.last_screenshot = np.zeros((1, 1, 3), np.uint8)
    focus.foreground_hwnd = OTHER_HWND
    result = second._foreground_gate()
    assert result is not None and result.result == OperationRoundResultEnum.WAIT
    assert second.refocus_count == 1
    assert walker.refocus_count == 3
    worker.cancel_pending_inputs.assert_called()


def test_active_true_but_not_foreground_falls_back_to_attach_and_failure_stops_immediately(
    env: Env,
) -> None:
    """active() 返回 True 不算成功；二次核实仍失焦时用第二层兜底，失败立刻停机。"""
    walker, focus, fake_log = env.walker, env.focus, env.fake_log
    focus.foreground_hwnd = OTHER_HWND
    focus.iconic.add(GAME_HWND)
    # active 只是返回 True，不改变真实前台窗口。
    focus.on_active = None

    result = walker._foreground_gate()

    assert result is not None and result.is_fail
    assert result.status == BagelRouteWalker.STATUS_NOT_FOREGROUND
    assert focus.restore_calls == [GAME_HWND]
    assert len(focus.active_calls) == 1
    assert focus.force_calls == [GAME_HWND]
    assert walker.refocus_count == 1
    assert walker.foreground_stop_reason == 'refocus_failed'
    assert any(
        'refocus_failed' in text and '1/3' in text and '0x200' in text
        for text in fake_log.texts('WARNING')
    )


def test_second_layer_attach_fallback_success_after_active_claim(env: Env) -> None:
    """第一层 active() 未真正切回时，第二层拉回有效即算成功。"""
    walker, focus = env.walker, env.focus
    focus.foreground_hwnd = OTHER_HWND
    focus.on_force = lambda: setattr(focus, 'foreground_hwnd', GAME_HWND)

    result = walker._foreground_gate()

    assert result is not None and result.result == OperationRoundResultEnum.WAIT
    assert len(focus.active_calls) == 1
    assert focus.force_calls == [GAME_HWND]
    assert walker.refocus_count == 1
    assert walker.foreground_stop_reason is None


def test_stop_or_pause_interrupts_wait_and_confirm_without_hard_sleep(env: Env) -> None:
    """静等与拉回确认都按短间隔响应停止/暂停，不硬睡满等待时长。"""
    walker, ctx, focus, clock = env.walker, env.ctx, env.focus, env.clock
    focus.foreground_hwnd = OTHER_HWND
    clock.on_sleep = lambda cur: setattr(ctx.run_context, 'is_context_pause', True) \
        if cur.now >= 100.15 else None

    result = walker._foreground_gate()

    assert result is not None and result.result == OperationRoundResultEnum.WAIT
    assert result.status == '游戏失焦恢复已中止，等待任务状态'
    assert clock.now == pytest.approx(100.2, abs=0.05)
    assert walker.refocus_count == 0
    assert focus.active_calls == []
    assert focus.force_calls == []

    # 恢复运行后模拟确认阶段收到停止信号：拉回尝试已计数，但不继续等待确认。
    ctx.run_context.is_context_pause = False
    ctx.run_context.is_context_stop = False
    clock.now = 200.0
    clock.sleeps.clear()
    clock.on_sleep = None

    def stop_on_active() -> None:
        ctx.run_context.is_context_stop = True

    focus.on_active = stop_on_active

    result = walker._foreground_gate()

    assert result is not None and result.result == OperationRoundResultEnum.WAIT
    assert result.status == '游戏失焦恢复已中止，等待任务状态'
    assert walker.refocus_count == 1
    assert clock.now == pytest.approx(202.0, abs=1e-6)
    assert walker.foreground_stop_reason is None


@pytest.mark.parametrize('change', ['stop', 'pause', 'self'])
def test_active_interrupt_prevents_force(env: Env, change: str) -> None:
    env.focus.foreground_hwnd = OTHER_HWND

    def interrupt():
        if change == 'self':
            env.focus.foreground_hwnd = SELF_HWND
        else:
            setattr(env.ctx.run_context, f'is_context_{change}', True)

    env.focus.on_active = interrupt
    env.focus.on_force = lambda: setattr(env.focus, 'foreground_hwnd', GAME_HWND)
    result = env.walker._foreground_gate()
    assert env.focus.force_calls == []
    assert env.walker.refocus_count == 1
    if change == 'self':
        assert result.is_fail and result.status == env.walker.STATUS_NOT_FOREGROUND
        assert env.walker.foreground_stop_reason == 'self_window'
    else:
        assert result.result == OperationRoundResultEnum.WAIT
    assert env.clock.now == pytest.approx(102)


def test_paused_foreground_still_blocks_input(env: Env) -> None:
    env.ctx.run_context.is_context_pause = True
    result = env.walker._foreground_gate()
    assert result is not None and result.result == OperationRoundResultEnum.WAIT


@pytest.mark.parametrize('node', ['enter_unlock', 'wait_unlock_ui', 'timing_hits', 'wait_search'])
@pytest.mark.parametrize('scene', ['old', 'new_child', 'self', 'during_ring', 'recovered'])
def test_unlock_nodes_guard_prompt_and_ring_input(
    env: Env, monkeypatch: pytest.MonkeyPatch, node: str, scene: str,
) -> None:
    """由真实路线构造子操作，在节点入口和光圈识别结束时分别制造失焦。"""
    def ring(_screen):
        if scene == 'during_ring':
            env.focus.foreground_hwnd = SELF_HWND
        return '红', 190

    def execute(op):
        op.last_screenshot = env.walker.last_screenshot
        op.last_screenshot_time = 99 if scene in ('old', 'new_child') else 104
        if scene != 'new_child':
            op.recovery.last_input_frame = 102
        op._has = Mock(side_effect=lambda area, *_: area == '大保险解锁提示')
        op.is_bagel_result = Mock(return_value=False)
        if scene == 'self':
            env.focus.foreground_hwnd = SELF_HWND
        if scene == 'recovered':
            env.focus.foreground_hwnd = OTHER_HWND
            env.focus.on_active = lambda: setattr(env.focus, 'foreground_hwnd', GAME_HWND)
        result = getattr(op, node)()
        env.ctx.controller.interact.assert_not_called()
        assert op.hits_done == 0 and op.ring_armed
        if scene != 'during_ring':
            op._has.assert_not_called()
        if scene in ('old', 'new_child', 'recovered'):
            assert result.result == OperationRoundResultEnum.WAIT
            if scene == 'recovered':
                assert op.recovery.last_input_frame == env.walker.last_input_frame == 104
                assert getattr(op, node)().result == OperationRoundResultEnum.WAIT
                op.last_screenshot_time = 105
                getattr(op, node)()
                env.ctx.controller.interact.assert_called_once()
            return OperationResult(True, unlock_safe.BagelUnlockSafe.STATUS_UNLOCKED)
        assert result.is_fail and result.status == env.walker.STATUS_NOT_FOREGROUND
        return OperationResult(False, result.status, result.data)

    monkeypatch.setattr(unlock_safe, 'unlock_ring', ring)
    monkeypatch.setattr(unlock_safe.BagelUnlockSafe, 'execute', execute)
    if scene == 'new_child':
        env.focus.foreground_hwnd = OTHER_HWND
        env.focus.on_active = lambda: setattr(env.focus, 'foreground_hwnd', GAME_HWND)
        assert env.walker._foreground_gate().result == OperationRoundResultEnum.WAIT
    result = env.walker._run_unlock_safe()
    if scene in ('self', 'during_ring'):
        assert result.is_fail and result.status == env.walker.STATUS_NOT_FOREGROUND
        assert result.data is None


def test_focus_logs_redact_title_and_count_attempts(env: Env) -> None:
    env.focus.foreground_hwnd = OTHER_HWND
    title = 'Editor - ' + '\\'.join(['C:', 'Users', 'Example', 'private folder', 'tax.txt']) + '\r\nEditor'
    env.focus.windows[OTHER_HWND] = (6666, title, 'editor.exe')
    assert env.walker._foreground_gate().is_fail
    for level in ('INFO', 'WARNING'):
        messages = [text for text in env.fake_log.texts(level) if '0x200' in text]
        assert len(messages) == 1
        message = messages[0]
        assert 'editor.exe' in message and 'tax.txt' in message
        assert all(s not in message for s in ('C:', 'Users', 'Example', 'private', '\r', '\n'))
    assert '本局已尝试 1/3 次' in env.fake_log.texts('WARNING')[-1]


def test_route_waits_for_shutdown_before_parent_cleanup(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.worker.shutdown.side_effect = [False, True]
    order = Mock()
    order.attach_mock(env.worker.shutdown, 'shutdown')
    monkeypatch.setattr(BagelOperation, 'after_operation_done', order.parent_cleanup)
    result = OperationResult(True)
    env.walker.after_operation_done(result)
    assert order.mock_calls == [call.shutdown(), call.shutdown(timeout=None), call.parent_cleanup(result)]


def test_recovery_preserves_card_verification_and_elevator_budget(env: Env) -> None:
    walker = env.walker
    walker.card_retried = True
    walker.card_verify_since = walker.card_released_at = 99.9
    walker.card_spent_since = 99.95
    walker.elevator_near_since = 91.0
    walker.elevator_minimap_since = 99.0
    env.focus.foreground_hwnd = OTHER_HWND
    env.focus.on_active = lambda: setattr(env.focus, 'foreground_hwnd', GAME_HWND)
    assert walker._foreground_gate().result == OperationRoundResultEnum.WAIT
    assert env.clock.now == pytest.approx(102)
    walker._card_entry = Mock(return_value=(555, '刷卡'))
    walker._prompts = Mock(return_value=SimpleNamespace(center=555))
    now = walker._route_time()
    assert walker._verify_card_swipe(now).result == OperationRoundResultEnum.WAIT
    assert walker.card_retried and walker.card_verify_since == walker.card_released_at
    assert now - walker.card_spent_since == pytest.approx(0.05)
    assert now - walker.elevator_minimap_since == pytest.approx(1)
    assert walker._elevator_enter_timeout(now) is None
    assert walker._elevator_enter_timeout(now + 1) is not None


def test_ready_and_prepare_safe_open_abort_without_using_old_frame(env: Env) -> None:
    """节点内选行检查遇到失焦：恢复后返回等待，不在旧帧上继续发输入。"""
    walker, worker, focus = env.walker, env.worker, env.focus
    focus.on_active = lambda: setattr(focus, 'foreground_hwnd', GAME_HWND)
    focus.foreground_hwnd = OTHER_HWND
    frame = Mock()
    frame.selected = PromptRow(555, 'pickup', '某物品')

    assert walker._ready(frame) is False
    blocked = walker._take_foreground_interrupt()
    assert blocked is not None and blocked.result == OperationRoundResultEnum.WAIT
    assert walker.refocus_count == 1
    assert walker.selection.stable is False
    assert walker.prompt_frame is None
    assert worker.tap_interact.call_count == 0

    # 电子保险箱开箱前检查同样走统一恢复；恢复成功时子操作收到等待结果。
    focus.foreground_hwnd = OTHER_HWND
    op = Mock()
    op.last_screenshot = None
    op._text_regions = {('贝果-局内', '调查收益'): (np.zeros((1, 1, 3), np.uint8), True)}
    op.recovery = SimpleNamespace(last_input_frame=None)
    waiting = walker._prepare_safe_open(op)
    assert waiting is not None and waiting.result == OperationRoundResultEnum.WAIT
    assert waiting.status == '游戏回到前台，按新画面重新观察'
    assert op._text_regions == {}
    assert op.recovery.last_input_frame == walker.last_input_frame
    assert walker.refocus_count == 2


def test_prepare_safe_open_failure_passes_not_foreground_through_run_unlock_safe(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_prepare_safe_open 失焦停机后，_run_unlock_safe 必须透传非可恢复失败。"""
    walker, focus = env.walker, env.focus
    focus.foreground_hwnd = SELF_HWND

    class FakeUnlockSafe:
        def __init__(self, ctx: object, prepare_open=None, check_foreground=None) -> None:
            self.ctx = ctx
            self.prepare_open = prepare_open
            self.last_screenshot = None
            self.last_screenshot_time = 0.0

        def execute(self) -> OperationResult:
            blocked = self.prepare_open(self)
            return OperationResult(False, blocked.status, blocked.data)

    monkeypatch.setattr(route_walker, 'BagelUnlockSafe', FakeUnlockSafe)

    result = walker._run_unlock_safe()

    assert result.result == OperationRoundResultEnum.FAIL
    assert result.status == BagelRouteWalker.STATUS_NOT_FOREGROUND
    assert not isinstance(result.data, BagelRecoverableFailure)
    assert result.data is None
    assert walker.refocus_count == 0
    assert walker.foreground_stop_reason == 'self_window'


def test_foreground_window_info_degrades_to_unknown_on_errors(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """读取抢焦窗口标题或进程名异常时降级为 unknown，不向外抛异常。"""
    for name in ('get_window_title', 'get_window_process_name', 'get_window_pid'):
        monkeypatch.setattr(
            route_walker, name,
            Mock(side_effect=RuntimeError('权限不足')),
        )
    info = env.walker._foreground_window_info()
    assert info == {'hwnd': 0, 'pid': 0, 'title': 'unknown', 'process': 'unknown'}


def test_execute_one_round_recovers_then_uses_next_round_without_extra_refocus(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """失焦恢复返回等待；下一轮前台正常时只执行父类轮次，不重复拉回。"""
    walker, focus = env.walker, env.focus
    parent = Mock(return_value=walker.round_success('测试节点', wait=0))
    monkeypatch.setattr(BagelOperation, '_execute_one_round', parent)
    focus.on_active = lambda: setattr(focus, 'foreground_hwnd', GAME_HWND)
    focus.foreground_hwnd = OTHER_HWND

    first = walker._execute_one_round()

    assert first.result == OperationRoundResultEnum.WAIT
    assert walker.refocus_count == 1
    parent.assert_not_called()

    second = walker._execute_one_round()

    assert second.result == OperationRoundResultEnum.SUCCESS
    assert second.status == '测试节点'
    assert walker.refocus_count == 1
    parent.assert_called_once()


def test_window_focus_helpers_default_and_attach_detach(monkeypatch: pytest.MonkeyPatch) -> None:
    """Win32 封装异常时安全降级；AttachThreadInput 无论成败都在 finally 解除。"""
    class BrokenUser32:
        def __getattr__(self, _name: str) -> object:
            raise RuntimeError('不可用')

    monkeypatch.setattr(window_focus, '_user32', lambda: BrokenUser32())
    monkeypatch.setattr(window_focus, '_kernel32', lambda: BrokenUser32())
    assert window_focus.get_foreground_hwnd() == 0
    assert window_focus.get_window_pid(1) == 0
    assert window_focus.get_window_title(1) == ''
    assert window_focus.is_window_iconic(1) is False
    assert window_focus.get_window_process_name(0) == 'unknown'
    window_focus.restore_window(1)
    window_focus.force_foreground_window(1)

    class FakeUser32:
        def __init__(self) -> None:
            self.attach_calls: list[tuple[int, int, bool]] = []

        def GetForegroundWindow(self) -> int:
            return 0x100

        def GetWindowThreadProcessId(self, _hwnd: int, _pid: object) -> int:
            return 111

        def AttachThreadInput(self, fg_tid: int, cur_tid: int, attach: bool) -> int:
            self.attach_calls.append((fg_tid, cur_tid, attach))
            return 1

        def BringWindowToTop(self, _hwnd: int) -> int:
            return 1

        def SetForegroundWindow(self, _hwnd: int) -> int:
            raise OSError('拒绝')

    class FakeKernel32:
        def GetCurrentThreadId(self) -> int:
            return 222

    fake_user32 = FakeUser32()
    monkeypatch.setattr(window_focus, '_user32', lambda: fake_user32)
    monkeypatch.setattr(window_focus, '_kernel32', lambda: FakeKernel32())
    window_focus.force_foreground_window(GAME_HWND)
    assert fake_user32.attach_calls == [(111, 222, True), (111, 222, False)]


def test_pause_after_attach_detaches_without_activating(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """挂接线程输入期间暂停，必须解除挂接并跳过置顶。"""
    env.focus.foreground_hwnd = OTHER_HWND
    user32, kernel32 = Mock(), Mock()
    user32.GetForegroundWindow.return_value = OTHER_HWND
    user32.GetWindowThreadProcessId.return_value = 111
    kernel32.GetCurrentThreadId.return_value = 222

    def attach(_foreground, _current, attaching):
        if attaching:
            env.ctx.run_context.is_context_pause = True
        return True

    user32.AttachThreadInput.side_effect = attach
    monkeypatch.setattr(window_focus, '_user32', lambda: user32)
    monkeypatch.setattr(window_focus, '_kernel32', lambda: kernel32)
    monkeypatch.setattr(route_walker, 'force_foreground_window', window_focus.force_foreground_window)
    assert env.walker._foreground_gate().result == OperationRoundResultEnum.WAIT
    assert user32.AttachThreadInput.call_args_list == [call(111, 222, True), call(111, 222, False)]
    user32.BringWindowToTop.assert_not_called()
    user32.SetForegroundWindow.assert_not_called()


def test_paused_context_cancels_before_releasing_inputs_or_waiting(env: Env) -> None:
    """已暂停时失焦检查直接交回等待，不松键、不写失焦日志、不耗静等时间。"""
    walker, ctx, focus, clock = env.walker, env.ctx, env.focus, env.clock
    focus.foreground_hwnd = OTHER_HWND
    ctx.run_context.is_context_pause = True

    result = walker._foreground_gate()

    assert result is not None and result.result == OperationRoundResultEnum.WAIT
    assert result.status == '游戏失焦恢复已中止，等待任务状态'
    assert clock.now == pytest.approx(100.0)
    assert clock.sleeps == []
    env.worker.cancel_pending_inputs.assert_not_called()
    assert focus.release_calls == []
    assert not any('贝果失焦' in text for text in env.fake_log.texts())


def test_pause_hooks_freeze_route_time_and_exclude_pause_from_timeout(env: Env) -> None:
    """暂停钩子冻结路线时钟；恢复后暂停时长既不进静等也不进业务超时。"""
    walker, clock = env.walker, env.clock
    assert walker._route_time() == pytest.approx(100.0)
    clock.now = 101.0
    walker.handle_pause()
    assert walker._route_time() == pytest.approx(101.0)
    clock.now = 111.0
    assert walker._route_time() == pytest.approx(101.0)
    walker.handle_resume()
    clock.now = 112.0
    assert walker._route_time() == pytest.approx(102.0)
    marker = 101.0
    assert walker._route_time() - marker == pytest.approx(1.0)
    assert walker._route_time() - marker < route_walker.SELECT_TIMEOUT


def test_pause_hook_during_lost_focus_wait_freezes_route_time_and_timeout(env: Env) -> None:
    """失焦静等中触发暂停钩子：立即中止 2 秒静等，暂停时长不计入业务超时。"""
    walker, ctx, focus, clock = env.walker, env.ctx, env.focus, env.clock
    focus.foreground_hwnd = OTHER_HWND
    baseline = walker._route_time()
    walker.scanned_rows.add(('pickup', '旧选行', 1))
    walker.small_step_since = 90
    walker.card_verify_since = 99
    paused: list[float] = []

    def on_sleep(cur: FakeClock) -> None:
        if cur.now >= 100.15 and not paused:
            paused.append(cur.now)
            ctx.run_context.is_context_pause = True
            walker.handle_pause()

    clock.on_sleep = on_sleep
    result = walker._foreground_gate()

    assert result is not None and result.result == OperationRoundResultEnum.WAIT
    assert result.status == '游戏失焦恢复已中止，等待任务状态'
    assert paused and clock.now == pytest.approx(100.2, abs=0.05)
    assert clock.now < 102.0
    frozen = walker._route_time()
    assert frozen == pytest.approx(100.2, abs=0.05)
    clock.now = 130.2
    assert walker._route_time() == pytest.approx(frozen)
    focus.foreground_hwnd = GAME_HWND
    ctx.run_context.is_context_pause = False
    walker.handle_resume()
    clock.now = 131.2
    elapsed = walker._route_time() - baseline
    assert elapsed == pytest.approx(1.2, abs=0.05)
    assert elapsed < route_walker.SELECT_TIMEOUT
    result = walker._foreground_gate()
    assert result is not None and result.result == OperationRoundResultEnum.WAIT
    assert not walker.scanned_rows and walker.small_step_since is None
    assert walker.last_input_frame == clock.now
    assert walker.foreground_recovery_serial == 1
    assert walker._route_time() - walker.card_verify_since == pytest.approx(1)
    assert walker._foreground_gate() is None
    assert walker.foreground_recovery_serial == 1 and walker.refocus_count == 0


def test_prepare_safe_open_after_recovery_rejects_old_frame_until_new_frame_stable(env: Env) -> None:
    """失焦恢复后旧时间戳帧被拒绝，新帧连续两帧稳定才允许进入开箱输入。"""
    walker, worker, focus, clock = env.walker, env.worker, env.focus, env.clock
    focus.on_active = lambda: setattr(focus, 'foreground_hwnd', GAME_HWND)
    focus.foreground_hwnd = OTHER_HWND
    op = Mock()
    op.last_screenshot = None
    op._text_regions = {('贝果-局内', '调查收益'): (np.zeros((1, 1, 3), np.uint8), True)}
    op.recovery = SimpleNamespace(last_input_frame=None)
    row = PromptRow(634, 'electronic_safe', '电子保险箱')

    waiting = walker._prepare_safe_open(op)
    assert waiting is not None and waiting.result == OperationRoundResultEnum.WAIT
    assert op._text_regions == {}
    assert op.recovery.last_input_frame == walker.last_input_frame
    assert walker.refocus_count == 1

    def show(stamp: float) -> None:
        op.last_screenshot = walker.last_screenshot
        op.last_screenshot_time = stamp
        walker.last_screenshot_time = stamp
        walker.prompt_frame = ObservedFrame(stamp, row)

    # 恢复前旧时间戳（不超过恢复后的 last_input_frame）必须被拒绝。
    show(walker.last_input_frame)
    old = walker._prepare_safe_open(op)
    assert old is not None and old.result == OperationRoundResultEnum.WAIT
    assert old.status == '等待选中行稳定'
    # 新帧第一帧只建立基线，仍等待稳定。
    base = walker.last_input_frame
    clock.now = base + 0.5
    show(base + 0.5)
    first = walker._prepare_safe_open(op)
    assert first is not None and first.result == OperationRoundResultEnum.WAIT
    assert first.status == '等待选中行稳定'
    # 新帧连续第二帧才接受。
    clock.now = base + 0.6
    show(base + 0.6)
    accepted = walker._prepare_safe_open(op)
    assert accepted is None, (accepted.status, accepted.result)
    assert walker.selection.stable is False
    worker.scroll_prompt.assert_not_called()


def test_prepare_safe_open_refocus_during_ready_clears_regions_and_syncs_frame(env: Env) -> None:
    """进入 _prepare_safe_open 时在前台，_prepare_interaction → _ready 才失焦：经代次清缓存。"""
    walker, worker, focus, clock = env.walker, env.worker, env.focus, env.clock
    focus.on_active = lambda: setattr(focus, 'foreground_hwnd', GAME_HWND)
    focus.foreground_hwnd = GAME_HWND
    clock.now = 100.0
    op = Mock()
    op.last_screenshot = None
    op._text_regions = {('贝果-局内', '调查收益'): (np.zeros((1, 1, 3), np.uint8), True)}
    op.recovery = SimpleNamespace(last_input_frame=None)
    walker.last_screenshot_time = 100.0
    walker.prompt_frame = ObservedFrame(100.0, PromptRow(634, 'electronic_safe', '电子保险箱'))
    worker.stop_forward.side_effect = lambda: setattr(focus, 'foreground_hwnd', OTHER_HWND)

    waiting = walker._prepare_safe_open(op)

    assert waiting is not None and waiting.result == OperationRoundResultEnum.WAIT
    assert waiting.status == '游戏回到前台，按新画面重新观察'
    assert walker.refocus_count == 1
    assert op._text_regions == {}
    assert op.recovery.last_input_frame == walker.last_input_frame
    assert walker._foreground_interrupt is None
    worker.tap_interact.assert_not_called()


def test_app_run_flow_passes_not_foreground_through_without_defeat_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实 BagelApp.run_flow 收到失焦停机结果时不计失败、不命中失败局退出边。"""
    ctx = Mock()
    config = Mock()
    app = bagel_app.BagelApp(ctx, config, Mock())
    app._init_network()
    app._map_layers = ['layer']
    app._entry_map = '测试地图'

    class NotForegroundWalker:
        ledger = None
        carried_auction_gold_card = None
        survey_value = 0
        spawn = None
        routes: list[object] = []
        cursor = 0
        containers: list[object] = []
        safe_capacity = None
        last_map_id = None
        card_swiped = False
        card_observed_count = None
        keycard_room_id = None
        pickup_presses = 0
        needs_backpack_organize = False
        search_interrupted = False
        fail_image_path = None
        last_screenshot = None

        def execute(self) -> OperationResult:
            return OperationResult(False, BagelRouteWalker.STATUS_NOT_FOREGROUND)

        def remember_turn_ratio(self) -> None:
            pass

    monkeypatch.setattr(bagel_app, 'collect_round_garbage', Mock())
    monkeypatch.setattr(
        bagel_app, 'BagelRouteWalker',
        Mock(
            return_value=NotForegroundWalker(),
            STATUS_CONFIG_INVALID=BagelRouteWalker.STATUS_CONFIG_INVALID,
            STATUS_NOT_FOREGROUND=BagelRouteWalker.STATUS_NOT_FOREGROUND,
        ),
    )
    monkeypatch.setattr(app, 'exit_after_defeat', Mock(side_effect=AssertionError('不应进失败局退出')))

    result = app.run_flow()

    assert result.result == OperationRoundResultEnum.FAIL
    assert result.status == BagelRouteWalker.STATUS_NOT_FOREGROUND
    assert app.consecutive_failures == 0
    app._current_node = app._node_map['执行局内流程']
    assert app._get_next_node(result) is None
    defeat = app.round_fail(BagelOperation.STATUS_ROUND_FAILED)
    assert app._get_next_node(defeat).cn == '失败局退出'


def test_window_focus_load_libs_uses_private_win_dll_and_64bit_signatures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_load_libs 使用私有 WinDLL 并配置 64 位句柄签名，不污染全局 ctypes.windll。"""
    if not hasattr(ctypes, 'WinDLL'):
        pytest.skip('非 Windows 环境')
    monkeypatch.setattr(window_focus, '_USER32', None)
    monkeypatch.setattr(window_focus, '_KERNEL32', None)
    user32, kernel32 = window_focus._load_libs()
    from ctypes import wintypes

    assert user32 is not getattr(ctypes.windll, 'user32', None)
    assert kernel32 is not getattr(ctypes.windll, 'kernel32', None)
    assert user32.GetForegroundWindow.argtypes == []
    assert user32.GetForegroundWindow.restype is wintypes.HWND
    assert user32.GetWindowThreadProcessId.argtypes == [
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD),
    ]
    assert user32.GetWindowThreadProcessId.restype is wintypes.DWORD
    assert user32.GetWindowTextLengthW.argtypes == [wintypes.HWND]
    assert user32.GetWindowTextLengthW.restype is ctypes.c_int
    assert user32.GetWindowTextW.argtypes == [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    assert user32.GetWindowTextW.restype is ctypes.c_int
    assert user32.IsIconic.argtypes == [wintypes.HWND]
    assert user32.IsIconic.restype is wintypes.BOOL
    assert user32.ShowWindow.argtypes == [wintypes.HWND, ctypes.c_int]
    assert user32.ShowWindow.restype is wintypes.BOOL
    assert user32.AttachThreadInput.argtypes == [
        wintypes.DWORD, wintypes.DWORD, wintypes.BOOL,
    ]
    assert user32.AttachThreadInput.restype is wintypes.BOOL
    assert user32.BringWindowToTop.argtypes == [wintypes.HWND]
    assert user32.BringWindowToTop.restype is wintypes.BOOL
    assert user32.SetForegroundWindow.argtypes == [wintypes.HWND]
    assert user32.SetForegroundWindow.restype is wintypes.BOOL
    assert kernel32.GetCurrentThreadId.argtypes == []
    assert kernel32.GetCurrentThreadId.restype is wintypes.DWORD
    assert kernel32.OpenProcess.argtypes == [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    assert kernel32.OpenProcess.restype is wintypes.HANDLE
    assert kernel32.QueryFullProcessImageNameW.argtypes == [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    ]
    assert kernel32.QueryFullProcessImageNameW.restype is wintypes.BOOL
    assert kernel32.CloseHandle.argtypes == [wintypes.HANDLE]
    assert kernel32.CloseHandle.restype is wintypes.BOOL


def test_window_focus_load_libs_uses_private_windll_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """加载库只调用私有 WinDLL(use_last_error=True)，不触碰全局 ctypes.windll。"""
    if not hasattr(ctypes, 'WinDLL'):
        pytest.skip('非 Windows 环境')
    calls: list[tuple[str, dict[str, object]]] = []

    class FakeFunc:
        argtypes = None
        restype = None

    class FakeLib:
        def __getattr__(self, _name: str) -> FakeFunc:
            return FakeFunc()

    def fake_windll(name: str, **kwargs: object) -> FakeLib:
        calls.append((name, kwargs))
        return FakeLib()

    class PoisonWindll:
        def __getattr__(self, name: str) -> object:
            raise AssertionError(f'不应访问全局 ctypes.windll.{name}')

    monkeypatch.setattr(ctypes, 'WinDLL', fake_windll)
    monkeypatch.setattr(ctypes, 'windll', PoisonWindll())
    monkeypatch.setattr(window_focus, '_USER32', None)
    monkeypatch.setattr(window_focus, '_KERNEL32', None)

    user32, kernel32 = window_focus._load_libs()

    assert isinstance(user32, FakeLib)
    assert isinstance(kernel32, FakeLib)
    assert calls == [
        ('user32', {'use_last_error': True}),
        ('kernel32', {'use_last_error': True}),
    ]


def test_force_foreground_skips_detach_when_attach_thread_input_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AttachThreadInput 返回 0 时不算挂接成功，finally 不无效解绑。"""
    class FakeUser32:
        def __init__(self) -> None:
            self.attach_calls: list[tuple[int, int, bool]] = []

        def GetForegroundWindow(self) -> int:
            return 0x100

        def GetWindowThreadProcessId(self, _hwnd: int, _pid: object) -> int:
            return 111

        def AttachThreadInput(self, fg_tid: int, cur_tid: int, attach: bool) -> int:
            self.attach_calls.append((fg_tid, cur_tid, attach))
            return 0

        def BringWindowToTop(self, _hwnd: int) -> int:
            return 1

        def SetForegroundWindow(self, _hwnd: int) -> int:
            return 1

    class FakeKernel32:
        def GetCurrentThreadId(self) -> int:
            return 222

    fake_user32 = FakeUser32()
    monkeypatch.setattr(window_focus, '_user32', lambda: fake_user32)
    monkeypatch.setattr(window_focus, '_kernel32', lambda: FakeKernel32())
    window_focus.force_foreground_window(GAME_HWND)
    assert fake_user32.attach_calls == [(111, 222, True)]


def test_window_focus_process_name_and_unknown_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """进程名优先用 QueryFullProcessImageNameW；打不开进程时降级 unknown。"""
    class FakeKernel32:
        def __init__(self) -> None:
            self.closed: list[int] = []

        def OpenProcess(self, _access: int, _inherit: bool, _pid: int) -> int:
            return 77

        def QueryFullProcessImageNameW(
            self, _handle: object, _flags: object, buffer: object, _size: object,
        ) -> int:
            buffer.value = 'C' + ':/Games/绝区零/game.exe'
            return 1

        def CloseHandle(self, handle: int) -> int:
            self.closed.append(handle)
            return 1

    kernel = FakeKernel32()
    monkeypatch.setattr(window_focus, '_kernel32', lambda: kernel)
    assert window_focus.get_window_process_name(1234) == 'game.exe'
    assert kernel.closed == [77]

    class DeniedKernel32:
        def OpenProcess(self, _access: int, _inherit: bool, _pid: int) -> int:
            return 0

    monkeypatch.setattr(window_focus, '_kernel32', lambda: DeniedKernel32())
    # 不存在的 PID：psutil 也读不到时优雅降级。
    assert window_focus.get_window_process_name(2_000_000_000) == 'unknown'
