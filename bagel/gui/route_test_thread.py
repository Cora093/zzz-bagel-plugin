"""在编辑器里试跑一条路线：切到游戏，按打点顺序走一遍，不衔接其他路线。

这是给路线本身做的自检工具，不参与正式跑图，也不改变正式运行的开启选择：
正式跑图由 BagelApp 调起同样的 BagelRouteWalker 并衔接结算。关闭的路线也可以
试跑，但角色必须站在该路线绑定的出生点。

试跑期间挂一个执行态悬浮窗，显示自绘小地图、当前决策与路线进度。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from copy import copy
from pathlib import Path
from threading import Event, Lock
from typing import TYPE_CHECKING, Any

from one_dragon.base.operation.application.application_run_context import (
    ApplicationRunContextStateEventEnum,
)
from one_dragon.utils.log_utils import log
from PySide6.QtCore import QThread, Signal, SignalInstance

from ..operation.operation import (
    BagelRecoverableFailure,
    foreground_input_mode,
    register_release_at_exit,
)
from ..route.route_model import BagelRouteRef
from ..route.route_recorder import GAME_FOREGROUND_TIMEOUT, wait_foreground
from ..route.route_walker import BagelRouteWalker
from ..vision.map_locator import load_map_locators
from .run_overlay import KIND_LABELS

if TYPE_CHECKING:
    from one_dragon.base.operation.application.application_run_context import (
        ApplicationRunContext,
    )
    from one_dragon.base.operation.context_event_bus import ContextEventItem
    from one_dragon.base.operation.operation_base import OperationResult
    from PySide6.QtCore import QObject
    from zzz_od.context.zzz_context import ZContext

STATE_INTERVAL: float = 0.25
"""向悬浮窗推送状态的间隔（秒）。"""


class _TrialRunState:
    """把外部停止和正式任务接手固定为本次试跑的终点，供执行器及其子操作共用。"""

    def __init__(self, shared: ApplicationRunContext) -> None:
        self.shared: ApplicationRunContext = shared
        self.stopped: Event = Event()
        self._transferred: bool = False

    def __getattr__(self, name: str) -> Any:
        """通知与应用信息仍由主框架管理。"""
        return getattr(self.shared, name)

    def on_stop(self, _event: ContextEventItem) -> None:
        self.stopped.set()

    @property
    def inputs_taken(self) -> bool:
        """停止后共享上下文重新启动，或正式应用已接手时，不再碰游戏输入。"""
        if self.shared.current_application is not None:
            self.stopped.set()
        if self.stopped.is_set() and not self.shared.is_context_stop:
            self._transferred = True
        return self._transferred

    @property
    def is_context_stop(self) -> bool:
        if self.shared.is_context_stop or self.shared.current_application is not None:
            self.stopped.set()
        return self.stopped.is_set()

    @property
    def is_context_pause(self) -> bool:
        return not self.is_context_stop and self.shared.is_context_pause

    @property
    def is_context_running(self) -> bool:
        return not self.is_context_stop and self.shared.is_context_running


class _TrialController:
    """转发游戏控制器调用。已取出的定时动作在松键时也重新核对运行权。"""

    def __init__(self, controller: Any, state: _TrialRunState, session=None) -> None:
        self._controller: Any = controller
        self._state: _TrialRunState = state
        self._session = session

    @property
    def is_moving(self) -> bool:
        return self._controller.is_moving

    @is_moving.setter
    def is_moving(self, value: bool) -> None:
        if not self._state.inputs_taken:
            self._controller.is_moving = value

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._controller, name)
        if not callable(value) or name in ('screenshot', 'get_screenshot'):
            return value

        def call(*args: Any, **kwargs: Any) -> Any:
            if self._session and not kwargs.get('release') and not self._session.can_input():
                return None
            if self._state.is_context_stop and (self._state.inputs_taken or not kwargs.get('release')):
                return None
            return value(*args, **kwargs)

        return call


class BagelRouteTestThread(QThread):
    """把一次路线试跑放到后台线程，避免卡住编辑器界面。"""

    status_changed = Signal(str)
    """当前阶段文案。"""

    overlay_state = Signal(object)
    """推给悬浮窗的状态字典；None 表示收起悬浮窗。"""

    done = Signal(bool, str)
    """(是否成功, 结论文案)。"""

    def __init__(
        self, ctx: ZContext, route_ref: BagelRouteRef, parent: QObject | None = None,
    ) -> None:
        """
        Args:
            ctx: 运行上下文。
            route_ref: 要试跑的路线。
            parent: Qt 父对象。
        """
        super().__init__(parent)
        self.ctx: ZContext = ctx
        self.route_ref: BagelRouteRef = route_ref
        self._stop_requested: Event = Event()
        self.session = None
        self.store = None
        self._run_lock: Lock = Lock()
        self._owns_run: bool = False
        """本线程是否已取得共享运行状态；只有取得后，停止试跑才能结束运行状态。"""
        self._state: _TrialRunState = _TrialRunState(ctx.run_context)

    def run(self) -> None:
        """切到游戏后执行一次路线，结束后恢复空闲状态。"""
        try:
            if self._stop_requested.is_set():
                self.done.emit(False, '已手动停止试跑')
                return
            if self.ctx.controller is None or not self.ctx.controller.is_game_window_ready:
                self.done.emit(False, '游戏窗口未就绪，未开始试跑')
                return
            self._state.event_bus.listen_event(ApplicationRunContextStateEventEnum.STOP, self._state.on_stop)
            shared = self.ctx.run_context
            if shared.current_application is not None or not shared.start_running():
                self.done.emit(False, '当前有其他功能在运行，请先结束它再试跑')
                return
            with self._run_lock:
                self._owns_run = True
            if not self._activate_game():
                self.done.emit(False, '游戏窗口未切到前台，未开始试跑')
                return
            self.status_changed.emit('正在载入地图，准备试跑')
            layers = load_map_locators()
            if self._stop_requested.is_set() or self._state.is_context_stop:
                self.done.emit(False, '已手动停止试跑')
                return
            register_release_at_exit(self.ctx)  # 进程退出钩子使用主上下文，不保留试跑临时视图。
            trial_ctx = copy(self.ctx)
            trial_ctx.run_context = self._state
            trial_ctx.controller = _TrialController(self.ctx.controller, self._state, self.session)
            walker = BagelRouteWalker(trial_ctx, route_ref=self.route_ref, map_layers=layers, store=self.store)
            walker.confirm_action = lambda kind: self._confirm_action(kind, walker.confirmation_current)
            result = self._run_with_state(walker, {item.name: item.image_path for item in layers})
            stopped = self._state.is_context_stop
        except ValueError as error:
            self.done.emit(False, str(error))
            return
        except Exception as error:
            log.error('贝果路线试跑异常', exc_info=True)
            self.done.emit(False, f'试跑异常：{error}')
            return
        finally:
            self.overlay_state.emit(None)
            self._restore_idle()
            self._state.event_bus.unlisten_all_event(self._state)

        if stopped or self._stop_requested.is_set() or result.status == '人工结束':
            self.done.emit(False, '已手动停止试跑')
            return
        if result.success and result.status == BagelRouteWalker.STATUS_DONE and result.data is None:
            points = len(walker.routes[0].points) if walker.routes else 0
            self.done.emit(True, f'试跑完成，{points} 点走完：{result.status}')
            return
        reason = result.data.reason if isinstance(result.data, BagelRecoverableFailure) else result.data
        detail = f'：{reason}' if isinstance(reason, str) and reason else ''
        self.done.emit(False, f'试跑失败：{result.status}{detail}')

    def _run_with_state(self, walker: BagelRouteWalker, layer_images: dict[str, Path]) -> OperationResult:
        """跑执行器，同时按固定间隔把状态推给悬浮窗。

        execute() 是阻塞调用，所以状态推送放在一个旁路线程里，
        靠停止事件退出，避免往主循环里插轮询。
        """
        reporter = _StateReporter(
            walker, self.overlay_state, layer_images, self._stop_requested,
        )
        reporter.start()
        try:
            with foreground_input_mode(self.ctx):
                return walker.execute()
        finally:
            reporter.request_stop()
            reporter.wait()

    def _confirm_action(self, kind: str, current: Callable[[], bool]) -> bool | None:
        def stopped() -> bool:
            return self._stop_requested.is_set() or self._state.is_context_stop

        answer = self.session.request(kind, stopped, current) if self.session else False
        if answer is False:
            self._stop_requested.set()
            return False
        if answer is None or not current():
            return None
        return self._activate_game() and not stopped() and self.session.can_input()

    def stop(self) -> None:
        """请求停止试跑；未取得运行状态时只设停止标记，不影响其他功能的运行。"""
        self._stop_requested.set()
        self._restore_idle()

    def _activate_game(self) -> bool:
        """把游戏窗口切到前台并等它真的在前台。"""
        if self._stop_requested.is_set() or self._state.is_context_stop:
            return False
        controller = self.ctx.controller
        game_win = controller.game_win
        hwnd = game_win.get_hwnd()
        if hwnd is None or not controller.is_game_window_ready:
            return False
        controller.active_window()
        return wait_foreground(hwnd, GAME_FOREGROUND_TIMEOUT, self._stop_requested)

    def _restore_idle(self) -> None:
        """只有取得运行权的一次试跑能松键并停止共享上下文，手动停止与自然结束只清理一次。"""
        with self._run_lock:
            if not self._owns_run:
                return
            self._owns_run = False
        if self._state.is_context_stop:
            return
        try:
            self.ctx.controller.stop_moving_forward()
        except Exception:
            log.error('试跑收尾松开前进键失败', exc_info=True)
        # 松键可能阻塞，期间正式应用可能已经接手。
        if not self._state.is_context_stop:
            self.ctx.run_context.stop_running()


class _StateReporter(QThread):
    """按固定间隔把执行器状态整理成悬浮窗要的字段。"""

    def __init__(
        self, walker: BagelRouteWalker, signal: SignalInstance, layer_images: dict[str, Path],
        stop: Event,
    ) -> None:
        """
        Args:
            walker: 正在执行的路线执行器。
            signal: 向外发状态的 Qt 信号。
            layer_images: 分层名到层底图路径。
            stop: 试跑的停止事件。
        """
        super().__init__()
        self.walker: BagelRouteWalker = walker
        self.signal: SignalInstance = signal
        self.layer_images: dict[str, Path] = layer_images
        self.stop_event: Event = stop
        self._stop: Event = Event()

    def request_stop(self) -> None:
        """请求退出旁路线程。"""
        self._stop.set()

    def run(self) -> None:
        """循环推送状态直到被要求停止。"""
        while not self._stop.is_set() and not self.stop_event.is_set():
            try:
                snapshot = self.walker.state_snapshot()
            except Exception:
                log.error('读取执行状态失败', exc_info=True)
                return
            snapshot['layer_image'] = self.layer_images.get(str(snapshot.get('layer', '')))
            self.signal.emit(snapshot)
            time.sleep(STATE_INTERVAL)


def decision_lines(snapshot: dict[str, object]) -> list[str]:
    """把状态快照整理成悬浮窗的文本行。

    Args:
        snapshot: 执行器给出的状态字典。

    Returns:
        逐行文本：节点、状态、路线进度、当前目标。
    """
    cursor = int(snapshot.get('cursor') or 0)
    total = int(snapshot.get('total') or 0)
    route_name = str(snapshot.get('route_name') or snapshot.get('route_id') or '')
    points = snapshot.get('points') or []
    # 决策文字是「节点 · 状态」，状态里也可能带「·」，只按第一个拆成两行。
    node, _, status = str(snapshot.get('decision') or '准备中').partition(' · ')
    lines = [f'节点 {node}', f'状态 {status or "—"}']
    lines.append(f'路线 {route_name} · {cursor}/{total}' if route_name else '路线 识别出生点中')
    distance = snapshot.get('distance')
    distance_text = '—' if distance is None else f'{float(distance):.0f}px'
    if 0 <= cursor < len(points):
        kind = points[cursor][0]
        lines.append(f'目标 {KIND_LABELS.get(kind, kind)}（{distance_text}）')
    else:
        lines.append(f'目标 —（{distance_text}）')
    return lines
