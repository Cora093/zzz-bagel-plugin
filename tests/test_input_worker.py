"""前进线程的短按节拍：用真实线程和记录按键时刻的假控制器检查停顿下限。"""

import threading
import time
from collections.abc import Iterator
from unittest.mock import Mock, call

import pytest

from bagel.route import input_worker
from bagel.route.input_worker import BagelInputWorker


class _Keys:
    """只记录 W 的按下和松开时刻。"""

    def __init__(self) -> None:
        self.events: list[tuple[str, float]] = []

    def move_w(self, press: bool = False, release: bool = False) -> None:
        self.events.append(('down' if press else 'up', time.time()))

    def rests(self) -> list[float]:
        """每次松开到下一次按下的间隔。"""
        return [b[1] - a[1] for a, b in zip(self.events, self.events[1:], strict=False)
                if a[0] == 'up' and b[0] == 'down']


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> tuple[BagelInputWorker, _Keys]:
    # 缩短测试时钟下的一步，仍记录真实按键、放键时刻并检查停顿下限。
    monkeypatch.setattr(input_worker, 'STEP_REST_SECONDS', 0.02)
    monkeypatch.setattr(input_worker, 'SLEEP_SLICE', 0.002)
    keys = _Keys()
    ctx = Mock()
    ctx.controller.move_w = keys.move_w
    monkeypatch.setattr(input_worker._TurnWorker, '_loop', lambda self: None)
    result = BagelInputWorker(ctx)
    yield result, keys
    result.shutdown()


def _wait(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, '等待超时'
        time.sleep(0.002)


def _build_worker(
    monkeypatch: pytest.MonkeyPatch, controller: object, *,
    real_turn: bool = False, trust_initial_ratio: bool = False,
) -> BagelInputWorker:
    """用真实通道线程构造输入线程；测试只看输入顺序与取消边界。"""
    monkeypatch.setattr(input_worker, 'SLEEP_SLICE', 0.002)
    monkeypatch.setattr(input_worker, 'STEP_REST_SECONDS', 0.02)
    if not real_turn:
        monkeypatch.setattr(input_worker._TurnWorker, '_loop', lambda self: None)
    ctx = Mock()
    ctx.controller = controller
    return BagelInputWorker(ctx, trust_initial_ratio=trust_initial_ratio)


def test_cancel_invalidates_dequeued_f_before_waiting_for_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """首段鼠标输入卡住时，已出队的旧 F 也必须失效。"""
    controller = Mock()
    worker = _build_worker(monkeypatch, controller)
    turn_entered, allow_turn = threading.Event(), threading.Event()
    dequeued, allow_f = threading.Event(), threading.Event()
    cancelling = threading.Event()
    turn = worker._turn_worker
    pause = turn.set_paused

    def block_turn(_angle):
        turn_entered.set()
        assert allow_turn.wait(10)

    def delayed_f(command):
        dequeued.set()
        assert allow_f.wait(10)
        worker._run_instant(command)

    def observe_pause(paused):
        cancelling.set()
        pause(paused)

    controller.turn_by_angle_diff.side_effect = block_turn
    monkeypatch.setattr(worker._instant_channel, '_handler', delayed_f)
    monkeypatch.setattr(turn, 'set_paused', observe_pause)
    worker.submit_turn(150)
    dispatch = threading.Thread(target=turn._dispatch_turn, args=(150, 2, None, turn._epoch))
    cancel = threading.Thread(target=worker.cancel_pending_inputs)
    try:
        dispatch.start()
        assert turn_entered.wait(5)
        worker.hold_interact()
        assert dequeued.wait(5)
        cancel.start()
        assert cancelling.wait(5)
        allow_f.set()
        _wait(lambda: worker.instant_idle)
        controller.interact.assert_not_called()
        assert worker._cancel_event.is_set()
    finally:
        allow_f.set()
        allow_turn.set()
        dispatch.join(5)
        if cancel.ident is not None:
            cancel.join(5)
        worker.shutdown()
    assert not dispatch.is_alive() and not cancel.is_alive()
    controller.turn_by_angle_diff.assert_called_once()


@pytest.mark.parametrize('blocked_key', ['w', 's'])
def test_release_rejects_concurrent_f_and_forward(monkeypatch: pytest.MonkeyPatch, blocked_key: str) -> None:
    """全量松 W 时投递 F，或同步松 S 时请求 W，都不能在松键后补按。"""
    controller = Mock()
    worker = _build_worker(monkeypatch, controller)
    releasing, proceed = threading.Event(), threading.Event()

    def block_release(press=False, release=False):
        if release:
            releasing.set()
            assert proceed.wait(10)

    getattr(controller, f'move_{blocked_key}').side_effect = block_release
    release = threading.Thread(target=worker.release_all)
    try:
        if blocked_key == 's':
            worker.hold_backward()
            _wait(lambda: worker._backward_down)
        release.start()
        assert releasing.wait(5)
        if blocked_key == 'w':
            worker.hold_interact()
        elif worker.hold_forward():
            _wait(lambda: worker._forward_down)
        proceed.set()
        release.join(5)
        assert not release.is_alive()
        _wait(lambda: worker.instant_idle)
        assert controller.interact.call_args_list == [call(release=True)]
        assert call(press=True) not in controller.move_w.call_args_list
        assert not worker._forward_down and not worker._forward_want
        assert not worker._backward_down and not worker._backward_want
    finally:
        proceed.set()
        worker.shutdown()


def test_shutdown_timeout_releases_after_delayed_press(monkeypatch: pytest.MonkeyPatch) -> None:
    """控制器在真正按下前卡住，超时后仍由原通道完成最后一次松键。"""
    controller = Mock()
    logger = Mock()
    monkeypatch.setattr(input_worker, 'log', logger)
    worker = _build_worker(monkeypatch, controller)
    pressing, proceed = threading.Event(), threading.Event()
    events = []

    def interact(press=False, release=False):
        if press:
            pressing.set()
            assert proceed.wait(10)
        events.append('DOWN' if press else 'UP')

    controller.interact.side_effect = interact
    try:
        worker.hold_interact()
        assert pressing.wait(5)
        stopped = worker.shutdown()
        retry = worker.shutdown()
        assert worker._instant_channel._thread.is_alive()
        proceed.set()
        worker._instant_channel._thread.join(5)
        finished = worker.shutdown()
        assert events == ['DOWN', 'UP']
        assert stopped is False and retry is False and finished is True
        assert any('超时' in args[0] for args, _ in logger.error.call_args_list)
    finally:
        proceed.set()
        worker.shutdown()


def test_shutdown_timeout_includes_turn_dispatch_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """转向首段阻塞时，停机能按总期限返回，按键也能先松开。"""
    controller = Mock()
    entered, proceed, released = threading.Event(), threading.Event(), threading.Event()

    def block_turn(_angle):
        entered.set()
        assert proceed.wait(10)

    controller.turn_by_angle_diff.side_effect = block_turn
    controller.interact.side_effect = lambda release: released.set()
    monkeypatch.setattr(input_worker._HeadingFeed, 'remaining', lambda *args: 0.0)
    worker = _build_worker(monkeypatch, controller, real_turn=True, trust_initial_ratio=True)
    worker._turn_worker._sampler = Mock(return_value=0.0)
    try:
        worker.submit_turn(150)
        assert entered.wait(5)
        assert worker.shutdown(timeout=0.1) is False
        assert released.wait(5)
        assert worker._turn_worker._thread.is_alive()
        proceed.set()
        assert worker.shutdown(timeout=5) is True
        controller.turn_by_angle_diff.assert_called_once()
    finally:
        proceed.set()
        worker.shutdown()


def test_cancel_pending_inputs_waits_for_inflight_hold_interact_and_releases_f(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HOLD_INTERACT 在途时取消必须等它退出再松 F，不能在松键后补按。"""
    class Controller:
        def __init__(self) -> None:
            self.events: list[tuple[str, bool]] = []
            self.press_entered = threading.Event()
            self.allow_press = threading.Event()

        def interact(self, press: bool = False, release: bool = False) -> None:
            if press:
                self.press_entered.set()
                assert self.allow_press.wait(10)
            self.events.append(('interact', bool(press)))

        def move_w(self, press: bool = False, release: bool = False) -> None:
            pass

        def move_s(self, press: bool = False, release: bool = False) -> None:
            pass

        def move_a(self, press: bool = False, release: bool = False) -> None:
            pass

        def move_d(self, press: bool = False, release: bool = False) -> None:
            pass

    controller = Controller()
    worker = _build_worker(monkeypatch, controller)
    try:
        worker.hold_interact()
        assert controller.press_entered.wait(5)
        cancel = threading.Thread(target=worker.cancel_pending_inputs)
        cancel.start()
        assert worker._cancel_event.wait(5)
        assert cancel.is_alive(), '取消必须先等待在途的按下动作退出'
        assert controller.events == [], '在途按下未完成前不应提前松键'
        controller.allow_press.set()
        cancel.join(timeout=5)
        assert not cancel.is_alive()
        assert controller.events[0] == ('interact', True)
        assert controller.events[-1] == ('interact', False)
    finally:
        controller.allow_press.set()
        worker.shutdown()


def test_cancel_aborts_waiting_tap_interact_without_later_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TAP_INTERACT 按住等待时取消会立即松 F，松键后不再产生任何输入。"""
    class Controller:
        def __init__(self) -> None:
            self.events: list[tuple[str, bool]] = []
            self.pressed = threading.Event()

        def interact(self, press: bool = False, release: bool = False) -> None:
            self.events.append(('interact', bool(press)))
            if press:
                self.pressed.set()

        def move_w(self, press: bool = False, release: bool = False) -> None:
            self.events.append(('w', press))

        def move_s(self, press: bool = False, release: bool = False) -> None:
            self.events.append(('s', press))

        def move_a(self, press: bool = False, release: bool = False) -> None:
            self.events.append(('a', press))

        def move_d(self, press: bool = False, release: bool = False) -> None:
            self.events.append(('d', press))

    controller = Controller()
    worker = _build_worker(monkeypatch, controller)
    try:
        worker.tap_interact(duration=30)
        worker.side_step(1, duration=0.25)
        assert controller.pressed.wait(5)
        cancel = threading.Thread(target=worker.cancel_pending_inputs)
        cancel.start()
        cancel.join(5)
        assert not cancel.is_alive()
        _wait(lambda: worker.instant_idle)
        assert [key for key, pressed in controller.events if pressed] == ['interact']
        assert controller.events[-1] == ('interact', False)
    finally:
        worker.shutdown()


def test_cancel_aborts_waiting_side_step_without_later_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SIDE_STEP 侧移等待时取消会立即松方向键，松键后不再产生任何按键。"""
    class Controller:
        def __init__(self) -> None:
            self.events: list[tuple[str, bool]] = []
            self.pressed = threading.Event()

        def move_d(self, press: bool = False, release: bool = False) -> None:
            self.events.append(('d', bool(press)))
            if press:
                self.pressed.set()

        def move_a(self, press: bool = False, release: bool = False) -> None:
            self.events.append(('a', bool(press)))

        def interact(self, press: bool = False, release: bool = False) -> None:
            pass

        def move_w(self, press: bool = False, release: bool = False) -> None:
            pass

        def move_s(self, press: bool = False, release: bool = False) -> None:
            pass

    controller = Controller()
    worker = _build_worker(monkeypatch, controller)
    try:
        worker.side_step(1, duration=30)
        assert controller.pressed.wait(5)
        cancel = threading.Thread(target=worker.cancel_pending_inputs)
        cancel.start()
        cancel.join(5)
        assert not cancel.is_alive()
        _wait(lambda: worker.instant_idle)
        assert [key for key, pressed in controller.events if pressed] == ['d']
        assert controller.events[-1] == ('d', False)
    finally:
        worker.shutdown()


def test_cancel_waits_for_inflight_tap_center_and_drops_queued_click(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TAP_CENTER 点击在途时取消等待完成并清掉排队的侧移，不提前松键返回。"""
    class Controller:
        def __init__(self) -> None:
            self.events: list[tuple[str, float]] = []
            self.click_entered = threading.Event()
            self.allow_click = threading.Event()

        def click(self, _point: object, press_time: float = 0.0) -> None:
            self.click_entered.set()
            assert self.allow_click.wait(10)
            self.events.append(('click', press_time))

        def move_d(self, press: bool = False, release: bool = False) -> None:
            if press:
                self.events.append(('d', 1.0))

        def move_a(self, press: bool = False, release: bool = False) -> None:
            if press:
                self.events.append(('a', 1.0))

        def interact(self, press: bool = False, release: bool = False) -> None:
            pass

        def move_w(self, press: bool = False, release: bool = False) -> None:
            pass

        def move_s(self, press: bool = False, release: bool = False) -> None:
            pass

    controller = Controller()
    worker = _build_worker(monkeypatch, controller)
    try:
        worker.tap_center(duration=0.08)
        worker.side_step(1, duration=0.2)
        assert controller.click_entered.wait(5)
        cancel = threading.Thread(target=worker.cancel_pending_inputs)
        cancel.start()
        assert worker._cancel_event.wait(5)
        assert cancel.is_alive(), '点击在途时取消必须等点击退出后再松键'
        controller.allow_click.set()
        cancel.join(timeout=5)
        assert not cancel.is_alive()
        _wait(lambda: worker.instant_idle)
        assert controller.events == [('click', 0.08)]
    finally:
        controller.allow_click.set()
        worker.shutdown()


def test_cancel_stops_inflight_chunked_turn_before_next_chunk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_TurnWorker 分段转向在途时取消，等首段退出并作废旧代次，不再发第二段。"""
    monkeypatch.setattr(input_worker._HeadingFeed, 'remaining', lambda *args: 0.0)
    monkeypatch.setattr(input_worker, 'TURN_SAMPLE_INTERVAL', 0.002)
    monkeypatch.setattr(input_worker, 'TURN_POST_TURN_QUIET', 0.0)
    monkeypatch.setattr(input_worker, 'TURN_CHUNK_INTERVAL', 0.03)

    class Controller:
        def __init__(self) -> None:
            self.turns: list[float] = []
            self.turn_entered = threading.Event()
            self.allow_turn = threading.Event()

        def turn_by_angle_diff(self, angle: float) -> None:
            self.turns.append(angle)
            self.turn_entered.set()
            assert self.allow_turn.wait(10)

        def interact(self, press: bool = False, release: bool = False) -> None:
            pass

        def move_w(self, press: bool = False, release: bool = False) -> None:
            pass

        def move_s(self, press: bool = False, release: bool = False) -> None:
            pass

        def move_a(self, press: bool = False, release: bool = False) -> None:
            pass

        def move_d(self, press: bool = False, release: bool = False) -> None:
            pass

    controller = Controller()
    worker = _build_worker(monkeypatch, controller, real_turn=True, trust_initial_ratio=True)
    worker._turn_worker._sampler = Mock(return_value=0.0)
    try:
        worker._turn_enabled = True
        worker.submit_turn(150.0)
        assert controller.turn_entered.wait(5)
        cancel = threading.Thread(target=worker.cancel_pending_inputs)
        cancel.start()
        assert worker._cancel_event.wait(5)
        assert cancel.is_alive(), '转向段在途时取消必须等该段退出'
        controller.allow_turn.set()
        cancel.join(timeout=5)
        assert not cancel.is_alive()
        assert worker._turn_worker._paused
        assert controller.turns == [75.0]
    finally:
        controller.allow_turn.set()
        worker.shutdown()


def test_release_all_syncs_forward_and_backward_ledger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取消/暂停松键时同步归还 W/S 账本，下一次持续前进仍能重新按下。"""
    monkeypatch.setattr(input_worker, 'SLEEP_SLICE', 0.1)
    monkeypatch.setattr(input_worker, 'STEP_REST_SECONDS', 0.01)
    monkeypatch.setattr(input_worker._TurnWorker, '_loop', lambda self: None)

    class Controller:
        def __init__(self) -> None:
            self.lock = threading.Lock()
            self.events: list[tuple[str, bool]] = []

        def record(self, name: str, press: bool) -> None:
            with self.lock:
                self.events.append((name, press))

        def move_w(self, press: bool = False, release: bool = False) -> None:
            self.record('w', press)

        def move_s(self, press: bool = False, release: bool = False) -> None:
            self.record('s', press)

        def move_a(self, press: bool = False, release: bool = False) -> None:
            pass

        def move_d(self, press: bool = False, release: bool = False) -> None:
            pass

        def interact(self, press: bool = False, release: bool = False) -> None:
            pass

        def count_down(self, name: str) -> int:
            with self.lock:
                return sum(1 for key, pressed in self.events if key == name and pressed)

    controller = Controller()
    ctx = Mock()
    ctx.controller = controller
    worker = BagelInputWorker(ctx)
    try:
        worker.hold_forward()
        worker.hold_backward()
        _wait(lambda: worker._forward_down and worker._backward_down)
        worker.cancel_pending_inputs()
        with worker._forward_lock:
            assert worker._forward_want is False
            assert worker._forward_down is False
            assert worker._forward_pressed_at is None
        with worker._backward_lock:
            assert worker._backward_want is False
            assert worker._backward_down is False
        assert ('w', False) in controller.events
        assert ('s', False) in controller.events
        before = controller.count_down('w')
        assert not worker.hold_forward()
        assert not worker.step_forward(0.1)
        worker.hold_backward()
        worker.hold_interact()
        assert not worker._backward_want and worker.instant_idle
        worker.set_turn_paused(False)
        worker.hold_forward()
        _wait(lambda: controller.count_down('w') > before)
    finally:
        worker.shutdown()


def test_forward_steps_and_hold_transition_keep_rest(worker: tuple[BagelInputWorker, _Keys]) -> None:
    """持续前进切短按以及连续短按，每次松键后都等停顿满才再次按下。"""
    w, keys = worker
    w.hold_forward()
    _wait(lambda: w.forward_held_seconds() is not None)
    for _ in range(2):
        _wait(lambda: not w.forward_step_active())
        assert w.step_forward(0.01)
    _wait(lambda: not w.forward_step_active())
    assert [e[0] for e in keys.events] == ['down', 'up'] * 3
    rests = keys.rests()
    assert len(rests) == 2
    assert min(rests) >= input_worker.STEP_REST_SECONDS


def test_cancel_pending_inputs_clears_turn_queue_and_held_keys(
    worker: tuple[BagelInputWorker, _Keys],
) -> None:
    """失焦取消接口同时作废转向目标、排队即时动作、前进后退并松开按键。"""
    w, keys = worker
    w._turn_enabled = True
    w._turn_worker.submit(30.0)
    with w._instant_channel._lock:
        w._instant_channel._queue.append(input_worker._Command(input_worker.SIDE_STEP, duration=0.2))
    with w._forward_lock:
        w._forward_want = True
    with w._backward_lock:
        w._backward_want = True
    w._action_epoch = 0

    w.cancel_pending_inputs()

    assert w._turn_worker._paused is True
    assert w._turn_worker._target is None
    assert w._turn_enabled is False
    with w._instant_channel._lock:
        assert not w._instant_channel._queue
    with w._forward_lock:
        assert w._forward_want is False
    with w._backward_lock:
        assert w._backward_want is False
    assert w._action_epoch == 1
    assert keys.events[-1][0] == 'up'
    w.set_turn_paused(False)
    assert w._turn_worker._paused is False


@pytest.fixture
def independent_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    """这些用例只提供独立采样器。主线样本的等待、回退和过期有专门的节拍测试。"""
    monkeypatch.setattr(input_worker._HeadingFeed, 'remaining', lambda *args: 0.0)


@pytest.mark.usefixtures('independent_turns')
def test_trusted_initial_ratio_lifts_warmup_cap_and_chunks_large_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """无记忆首局受 45 度热身限幅；跨局可信起步值放开上限，<=120 度单段直发，>120 度拆两段连发。"""
    monkeypatch.setattr(input_worker, 'TURN_SAMPLE_INTERVAL', 0.002)
    monkeypatch.setattr(input_worker, 'TURN_CHUNK_INTERVAL', 0.0)
    monkeypatch.setattr(input_worker, 'TURN_POST_TURN_QUIET', 10.0)

    mem = input_worker.TurnRatioMemory()
    assert not mem.trusted
    mem.absorb(1.5, input_worker.TURN_HINT_MIN_SAMPLES, -19.0)
    assert mem.trusted and mem.hint == 1.5

    cold_sent: list[float] = []
    cold = input_worker._TurnWorker(cold_sent.append, lambda: 0.0, initial_ratio=1.0, trust_initial_ratio=False)
    try:
        cold.submit(150.0)
        _wait(lambda: len(cold_sent) >= 1)
        assert cold_sent == [pytest.approx(45.0)]
    finally:
        cold.stop()

    mid_sent: list[float] = []
    mid = input_worker._TurnWorker(
        mid_sent.append, lambda: 0.0, initial_ratio=mem.hint, trust_initial_ratio=mem.trusted,
    )
    try:
        mid.submit(110.0)
        _wait(lambda: len(mid_sent) >= 1)
        assert mid_sent == [pytest.approx(110.0 / 1.5)]
    finally:
        mid.stop()

    warm_sent: list[float] = []
    warm = input_worker._TurnWorker(
        warm_sent.append, lambda: 0.0, initial_ratio=mem.hint, trust_initial_ratio=mem.trusted,
    )
    try:
        warm.submit(150.0)
        _wait(lambda: len(warm_sent) >= 2)
        assert len(warm_sent) == 2
        assert sum(warm_sent) == pytest.approx(100.0)
    finally:
        warm.stop()


@pytest.mark.usefixtures('independent_turns')
def test_idle_turn_worker_finishes_calibration_and_wakes_with_fresh_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取消目标后采完上一笔，空闲时停采，新目标重新取三帧。"""
    monkeypatch.setattr(input_worker, 'TURN_SAMPLE_INTERVAL', 0.004)
    monkeypatch.setattr(input_worker, 'TURN_POST_TURN_QUIET', 0.02)
    sampler = Mock(return_value=0.0)
    sent = Mock()
    worker = input_worker._TurnWorker(sent, sampler)
    try:
        time.sleep(0.04)
        sampler.assert_not_called()
        worker.submit(30.0)
        _wait(lambda: sent.called)
        worker.submit(None)
        sampler.return_value = 30.0
        _wait(lambda: worker.turn_samples == 1 and not worker._history)
        before = sampler.call_count
        sent.side_effect = lambda _: worker.submit(None)
        worker.submit(60.0)
        _wait(lambda: sent.call_count == 2)
        assert sampler.call_count - before >= input_worker.TURN_STABLE_FRAMES
    finally:
        worker.stop()
    assert not worker._thread.is_alive()


@pytest.mark.usefixtures('independent_turns')
def test_cancelled_turn_stops_sampling_when_minimap_is_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    """下发后面板挡住小地图，撤销目标后只等到校准期限。"""
    monkeypatch.setattr(input_worker, 'TURN_SAMPLE_INTERVAL', 0.004)
    monkeypatch.setattr(input_worker, 'TURN_POST_TURN_QUIET', 0.0)
    monkeypatch.setattr(input_worker, 'TURN_SETTLE_GRACE', 0.04)
    monkeypatch.setattr(input_worker, 'TURN_STILL_TIMEOUT', 0.06)
    sampler = Mock(return_value=0.0)

    def open_panel(_: float) -> None:
        sampler.return_value = None
        worker.submit(None)

    worker = input_worker._TurnWorker(open_panel, sampler)
    try:
        worker.submit(30.0)
        _wait(lambda: sampler.return_value is None)
        # 下发前已写入 _pending，转为 None 只能来自到期丢弃。
        _wait(lambda: worker._pending is None)
        count = sampler.call_count
        time.sleep(0.06)
        assert sampler.call_count == count
        assert worker.turn_samples == 0
    finally:
        worker.stop()


def test_expired_turn_target_sleeps_even_without_heading(monkeypatch: pytest.MonkeyPatch) -> None:
    """朝向一直读不到时也应回收过期目标，并可从休眠直接停止。"""
    monkeypatch.setattr(input_worker, 'TURN_SAMPLE_INTERVAL', 0.004)
    # 留出首次等待主线样本的 50 毫秒，让此用例仍能覆盖补采失败后回收目标。
    monkeypatch.setattr(input_worker, 'TURN_TARGET_FRESH_SECONDS', 0.15)
    sampler = Mock(return_value=None)
    worker = input_worker._TurnWorker(Mock(), sampler)
    try:
        worker.submit(45.0)
        _wait(lambda: worker._target is None)
        count = sampler.call_count
        time.sleep(0.04)
        assert count > 0 and sampler.call_count == count
    finally:
        worker.stop()
    assert not worker._thread.is_alive()


def test_chunked_sample_isolated_and_prior_plus_outlier_guard_protect_ratio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """拆段样本不写单段峰值箱；跨局先验权重防早局噪声劫持；偶发离群值忽略、连续 3 次放行。"""
    monkeypatch.setattr(input_worker._TurnWorker, '_loop', lambda self: None)
    tw = input_worker._TurnWorker(
        lambda _: None, lambda: 0.0, initial_ratio=1.5, trust_initial_ratio=True,
    )
    try:
        # 拆 2 段样本（倍率 1.7）：只消费放行，不污染单段比例，也不计入 turn_samples
        tw._pending = 80.0
        tw._pending_chunks = 2
        tw._anchor = 0.0
        assert tw._learn(0.0, 80.0, 136.0) is True
        assert tw.turn_ratio == pytest.approx(1.5)
        assert tw.turn_samples == 0

        # 跨局先验权重 3 票：2 个略偏高样本（1.90，在 1.5*1.4=2.1 内）仍不撼动 1.5
        for _ in range(2):
            tw._pending = 40.0
            tw._pending_chunks = 1
            tw._anchor = 0.0
            assert tw._learn(0.0, 40.0, 76.0) is True
        assert tw.turn_ratio == pytest.approx(1.5)
        assert tw.turn_samples == 2

        # 偶发离群样本（3.0 > 1.5*1.4=2.1）连续 2 次均被忽略，正常样本到达后清零离群计数
        for _ in range(2):
            tw._pending = 20.0
            tw._pending_chunks = 1
            tw._anchor = 0.0
            assert tw._learn(0.0, 20.0, 60.0) is True
        assert tw.turn_samples == 2
        tw._pending = 40.0
        tw._pending_chunks = 1
        tw._anchor = 0.0
        assert tw._learn(0.0, 40.0, 60.0) is True
        assert tw._outlier_streak == 0
        assert tw.turn_samples == 3
        assert tw._peak_count == input_worker.TURN_RATIO_PRIOR_WEIGHT + 1

        # 真实灵敏度变化到 2.5：前 2 次带外样本拦截，第 3 次起连续放行，累计超过先验（4 票）后切到 2.5
        for _ in range(6):
            tw._pending = 20.0
            tw._pending_chunks = 1
            tw._anchor = 0.0
            assert tw._learn(0.0, 20.0, 50.0) is True
        assert tw.turn_ratio == pytest.approx(1.5)
        tw._pending = 20.0
        tw._pending_chunks = 1
        tw._anchor = 0.0
        assert tw._learn(0.0, 20.0, 50.0) is True
        assert tw.turn_ratio == pytest.approx(2.5)
    finally:
        tw.stop()


def test_small_turn_releases_without_still_timeout_and_big_target_preempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """<8 度微调需有 >=0.5 度变化或满 0.4 秒宽限才放行；>=8 度转向宽限后遇 >=45 度新目标抢先放行。"""
    monkeypatch.setattr(input_worker._TurnWorker, '_loop', lambda self: None)
    now = [100.0]
    monkeypatch.setattr(input_worker.time, 'perf_counter', lambda: now[0])
    tw = input_worker._TurnWorker(lambda _: None, lambda: 0.0)
    try:
        # <8 度小微调：宽限内画面未动仍等待，避免转稳前提前补转；满 0.4 秒宽限或已有变化即放行
        tw._pending = 3.0
        tw._pending_at = 100.0
        tw._anchor = 10.0
        now[0] = 100.2
        assert tw._learn(10.0, 3.0, 10.0) is False
        assert tw._learn(10.0, 3.0, 11.0) is True
        assert tw._pending is None

        tw._pending = 3.0
        tw._pending_at = 100.0
        tw._anchor = 10.0
        now[0] = 100.45
        assert tw._learn(10.0, 3.0, 10.0) is True
        assert tw._pending is None

        # >=8 度转向：宽限内仍等待；宽限过后无大目标进静止计时，遇 >=45 度新目标立刻放行
        tw._pending = 12.0
        tw._pending_at = 100.0
        tw._anchor = 10.0
        tw._target = 15.0
        now[0] = 100.2
        assert tw._learn(10.0, 12.0, 10.0) is False
        now[0] = 100.5
        assert tw._learn(10.0, 12.0, 10.0) is False
        assert tw._still_since == 100.5
        tw._target = 100.0
        assert tw._learn(10.0, 12.0, 10.0) is True
        assert tw._pending is None
    finally:
        tw.stop()


def test_heading_feed_packet_order_and_threshold() -> None:
    feed = input_worker._HeadingFeed()
    sample = input_worker.HeadingSample
    assert feed.remaining(1.01, 1.0) == pytest.approx(0.04)
    feed.publish(sample(2.0, 7))
    assert feed.take(2.001) == (None, '拒收静默期')
    feed.publish(sample(2.04, 8))
    assert feed.take(2.04) == (sample(2.04, 8), None)
    feed.publish(sample(2.04, 8))
    assert feed.take(0) == (None, '拒收重复')
    assert feed.threshold == pytest.approx(0.08)
    for index in range(21):
        feed.publish(sample(3 + index * 0.2, 0))
    assert feed.threshold == 0.15
    for index in range(21):
        feed.publish(sample(8 + index * 0.01, 0))
    assert feed.threshold == 0.05


def test_idle_preserves_slow_main_cadence(monkeypatch: pytest.MonkeyPatch) -> None:
    """70 毫秒节拍在空闲后仍等 140 毫秒。旧图和空闲时长均不参与新一段判稳或测速。"""
    monkeypatch.setattr(input_worker.threading.Thread, 'start', lambda self: None)
    now = [100.0]
    monkeypatch.setattr(input_worker, 'time', Mock(perf_counter=lambda: now[0]))
    draw = Mock(return_value=0.0)
    worker = input_worker._TurnWorker(Mock(), draw)
    worker._wake = Mock()

    def steps() -> Iterator[None]:
        for stamp in (100.0, 100.07, 100.14):
            now[0] = stamp
            worker.submit(0.0, sample=input_worker.HeadingSample(stamp, 0.0))
            yield
        now[0] = 100.15
        worker.submit(None)
        yield
        assert not worker._history
        now[0] = 105.0
        worker.submit(0.0, sample=input_worker.HeadingSample(100.14, 90.0))
        yield
        assert not worker._history
        now[0] = 105.055
        worker.submit(0.0)
        yield
        now[0] = 105.07
        worker.submit(0.0, sample=input_worker.HeadingSample(now[0], 0.0))
        yield
        assert list(worker._history) == [0.0]
        assert list(worker._feed.intervals) == pytest.approx([0.07, 0.07])
        now[0] = 105.209
        yield
        draw.assert_not_called()
        now[0] = 105.211
        yield
        draw.assert_called_once()
        worker._stopping = True
        yield

    schedule = steps()
    worker._wake.wait.side_effect = lambda _: next(schedule)
    worker._loop()


def test_worker_uses_shared_samples_then_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """模拟事件唤醒。补采期间送到的旧帧，以及静默期开始采集的帧，都不能用于校准。"""
    monkeypatch.setattr(input_worker.threading.Thread, 'start', lambda self: None)
    now = [100.0]
    monkeypatch.setattr(input_worker, 'time', Mock(perf_counter=lambda: now[0]))
    draw = Mock()
    sent = Mock()
    stats = Mock()
    worker = input_worker._TurnWorker(sent, draw, stats=stats)
    wake = Mock()
    worker._wake = wake

    def submit(stamp: float) -> None:
        worker.submit(45.0, sample=input_worker.HeadingSample(stamp, 0.0))

    def draw_frame() -> float | None:
        if draw.call_count == 1:
            submit(100.025)
            now[0] = 100.08
            return 0.0
        if draw.call_count == 2:
            submit(100.37)
            now[0] = 100.40
        return None

    draw.side_effect = draw_frame

    def steps() -> Iterator[None]:
        submit(100.0)
        yield
        assert list(worker._history) == [0.0]
        now[0] = 100.01
        submit(100.0)
        yield
        assert list(worker._history) == [0.0]
        now[0] = 100.02
        submit(100.02)
        yield
        draw.assert_not_called()
        now[0] = 100.071
        yield
        draw.assert_called_once()
        sent.assert_called_once()
        now[0] = 100.39
        yield
        assert stats.record.call_args_list.count(call('拒收旧样本')) == 1
        # 第二次补采开始时，送来一份静默期内开始的主线截图。
        assert draw.call_count == 2
        now[0] = 100.401
        yield
        assert call('拒收静默期') in stats.record.call_args_list
        assert not worker._history
        worker._stopping = True
        yield

    script = steps()
    wake.wait.side_effect = lambda _: next(script)
    worker._loop()


def test_inflight_capture_invalidated_on_pause_or_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    """第三次读数即将判稳时暂停或停止，即使截图随后成功也不能下发。"""
    monkeypatch.setattr(input_worker.threading.Thread, 'start', lambda self: None)
    for stop in (False, True):
        now = [100.0]
        monkeypatch.setattr(input_worker, 'time', Mock(perf_counter=lambda cur=now: cur[0]))
        sent = Mock()
        sampler = Mock()
        worker = input_worker._TurnWorker(sent, sampler)
        monkeypatch.setattr(worker._thread, 'join', lambda timeout: None)
        worker.submit(90.0)
        worker._history.extend([0.0, 0.0])
        now[0] += 0.06

        def capture(is_stop: bool = stop, cur_worker=worker) -> float:
            if is_stop:
                cur_worker.stop()
            else:
                cur_worker.set_paused(True)
                cur_worker.submit(90.0)
                assert cur_worker._target is None
                cur_worker.set_paused(False)
                cur_worker.submit(90.0, sample=input_worker.HeadingSample(100.0, 0.0))
                assert cur_worker._target is None
            return 0.0

        sampler.side_effect = capture
        worker._wake = Mock()
        worker._wake.wait.side_effect = lambda _, cur_worker=worker, cur_sampler=sampler: (
            cur_worker.stop() if cur_sampler.called else None
        )
        worker._loop()
        sampler.assert_called_once()
        sent.assert_not_called()
        assert not worker._history
