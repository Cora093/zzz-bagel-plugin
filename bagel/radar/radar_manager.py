"""雷达管理器：统一管理定位线程、浮层窗口和点位数据，设置页与应用都通过它控制。"""

from __future__ import annotations

import contextlib
import threading
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import TYPE_CHECKING, Any

from one_dragon.utils.log_utils import log
from PySide6.QtCore import QCoreApplication, QObject, Qt, QThread, Signal

from ..route.route_recorder import MINIMAP_AREA
from ..screens import ensure_screens
from .bigmap_window import BigMapWindow
from .marker_data import TreasurePoint, load_points
from .radar_thread import RadarTrackThread, automation_active, is_game_window_available
from .radar_window import RadarWindow
from .settings import RadarSettings

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext

THREAD_STOP_WAIT_MS: int = 3000
WINDOW_MISSING_START_WARNING: str = (
    '未检测到绝区零游戏窗口，请先启动游戏；雷达已保持开启，待检测到游戏窗口后会自动开始定位。'
)
WINDOW_MISSING_RUNTIME_WARNING: str = (
    '游戏窗口已关闭或无法检测到，雷达已暂停，待游戏重新启动后会自动恢复定位。'
)


def _coerce_settings(settings: RadarSettings | Any) -> RadarSettings:
    """兼容传入 ``RadarSettings`` 或带 ``to_settings()`` 方法的配置对象。"""
    if isinstance(settings, RadarSettings):
        return settings
    converter = getattr(settings, 'to_settings', None)
    if callable(converter):
        converted = converter()
        if isinstance(converted, RadarSettings):
            return converted
    raise TypeError(f'期望 RadarSettings 或支持 to_settings() 的配置对象，实际收到 {type(settings).__name__}')


class RadarState(Enum):
    STOPPED = auto()
    STARTING = auto()
    RUNNING = auto()
    STOPPING = auto()


class RadarStopError(RuntimeError):
    """自动任务无法确认雷达已交还截图控制权。"""


@dataclass
class _StopRequest:
    generation: int
    done: threading.Event = field(default_factory=threading.Event)
    error: Exception | None = None


@contextlib.contextmanager
def automatic_session():
    """从申请停机到自动任务收尾，暂停期间也保留占用。"""
    global _automatic_count
    with _manager_lock:
        _automatic_count += 1
    try:
        yield
    finally:
        with _manager_lock:
            _automatic_count -= 1


class RadarManager(QObject):
    """雷达的唯一入口。

    Qt 对象只能在主线程使用：设置页直接调用；应用运行在工作线程里，
    通过 ``request_start`` / ``request_stop`` 信号转到主线程。
    """

    running_changed = Signal(bool)
    """雷达是否在运行。"""

    status_changed = Signal(str)
    """状态文案。"""

    window_missing_warning = Signal(str)
    """启动时或运行期间检测不到游戏窗口时发出，供界面弹出提示。"""

    request_start = Signal(object)
    """从任意线程请求启动，参数是 ``RadarSettings``（或提供 ``to_settings()`` 的配置对象）。"""

    request_stop = Signal()
    """从任意线程请求停止雷达。"""

    _request_stop_sync = Signal(object)

    def __init__(self, ctx: ZContext) -> None:
        """
        Args:
            ctx: 运行上下文。
        """
        super().__init__()
        app = QCoreApplication.instance()
        if app is not None:
            main_thread = app.thread()
            if self.thread() is not main_thread:
                self.moveToThread(main_thread)

        self._ctx: ZContext = ctx
        self._points: dict[str, list[TreasurePoint]] = {}
        self._window: RadarWindow | None = None
        self._big_map_window: BigMapWindow | None = None
        self._thread: RadarTrackThread | None = None
        self.state = RadarState.STOPPED
        self._owner: tuple[int, str] | None = None
        self._generation = 0
        self._pending: _StopRequest | None = None
        self._status: str = '雷达未启动'
        self._warned_missing_window: bool = False

        self.request_start.connect(self.start, Qt.ConnectionType.QueuedConnection)
        self.request_stop.connect(self.stop, Qt.ConnectionType.QueuedConnection)
        self._request_stop_sync.connect(self._on_stop_sync, Qt.ConnectionType.QueuedConnection)
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    @property
    def is_running(self) -> bool:
        """雷达是否在运行。"""
        return self.state is not RadarState.STOPPED

    @property
    def status(self) -> str:
        """最近一次状态文案。"""
        return self._status

    def bind(self, owner: tuple[int, str] | None) -> None:
        """切换账号或应用组时撤销原任务，原账号重载设置时保留本局。"""
        if owner != self._owner:
            self.stop()
            self._owner = owner

    def start(self, settings: RadarSettings | Any) -> bool:
        resolved = _coerce_settings(settings)
        with _manager_lock:
            if _automatic_count or automation_active(self._ctx):
                self._set_status('自动任务进行中，结束后可开启雷达')
                return False
            if self.state is RadarState.RUNNING:
                self.update_settings(resolved)
                return True
            if self.state is not RadarState.STOPPED:
                return False
            self._generation += 1
            self.state = RadarState.STARTING
        try:
            ensure_screens(self._ctx.screen_loader)
            area = self._ctx.screen_loader.get_area(*MINIMAP_AREA)
            if area is None:
                self._finish()
                self._set_status('缺少贝果的小地图区域定义，请确认贝果画面已加载')
                return False
            self._points = load_points()
            window_ready = is_game_window_available(self._ctx)
            self._warned_missing_window = not window_ready
            self._window = RadarWindow(self._ctx, resolved, area.pc_rect)
            self._window.set_points(self._points)
            self._big_map_window = BigMapWindow(self._ctx, resolved, self._window.footprints)
            self._big_map_window.set_points(self._points)
            thread = RadarTrackThread(self._ctx, resolved.big_map_enabled, self)
            self._thread = thread
            thread.frame_ready.connect(self._on_frame)
            thread.big_map_ready.connect(self._on_pose)
            thread.big_map_open_changed.connect(self._on_map_open)
            thread.session_reset.connect(self._on_reset)
            thread.status_changed.connect(self._on_thread_status)
            thread.window_availability_changed.connect(self._on_window_availability_changed)
            thread.finished.connect(self._on_thread_finished)
            self._window.start()
            self._big_map_window.start()
            thread.start()
        except Exception:
            self.stop()
            raise
        self.state = RadarState.RUNNING
        self.running_changed.emit(True)
        if window_ready:
            self._set_status('雷达已启动，正在加载贝果地图')
        else:
            self._set_status('未检测到游戏窗口，请先启动绝区零')
            self.window_missing_warning.emit(WINDOW_MISSING_START_WARNING)
        return True

    def _current(self) -> bool:
        return self.state is RadarState.RUNNING and self._thread is not None and self.sender() is self._thread

    def _on_frame(self, frame: object) -> None:
        if self._current():
            self._window.set_frame(frame)

    def _on_pose(self, pose: object) -> None:
        if self._current():
            self._big_map_window.set_pose(pose)

    def _on_map_open(self, opened: bool) -> None:
        if self._current():
            self._window.set_big_map_open(opened)

    def _on_reset(self) -> None:
        if self._current():
            self._window.set_frame(None)
            self._big_map_window.set_pose(None)
            self.clear_footprints()

    def stop(self, *, wait_ms: int = 0) -> bool:
        """页面停机不阻塞事件循环，自动任务和退出流程可等待线程收尾。"""
        if self.state is RadarState.STOPPED:
            return True
        thread = self._thread
        if self.state is not RadarState.STOPPING:
            self.state = RadarState.STOPPING
            self._set_status('雷达正在停止')
            for window in (self._window, self._big_map_window):
                if window is not None:
                    window.stop()
            if thread is not None:
                thread.stop()
        if thread is not None and not thread.wait(wait_ms) and thread.isRunning():
            return False
        self._finish()
        return True

    def shutdown(self) -> None:
        """退出后没有事件循环可用，必须在这里等工作线程真正结束。"""
        if not self.stop():
            self._thread.wait()
            self._finish()

    def _on_thread_finished(self) -> None:
        if self._thread is None or self.sender() is not self._thread:
            return
        # finished 发出时仍可能在执行线程局部对象的析构。
        self._thread.wait()
        self._finish()

    def _finish(self) -> None:
        stopping = self.state is RadarState.STOPPING
        for window in (self._window, self._big_map_window):
            if window is not None:
                if not stopping:
                    window.stop()
                window.deleteLater()
        if self._thread is not None:
            self._thread.deleteLater()
        self._thread = self._window = self._big_map_window = None
        self._warned_missing_window = False
        with _manager_lock:
            self.state = RadarState.STOPPED
            if self._pending is not None:
                self._pending.done.set()
                self._pending = None
        if stopping:
            self._set_status('雷达未启动')
        self.running_changed.emit(False)

    def update_settings(self, settings: RadarSettings | Any) -> None:
        """把设置推给正在运行的浮层和线程。"""
        resolved = _coerce_settings(settings)
        if self._window is not None:
            self._window.apply_settings(resolved)
        if self._big_map_window is not None:
            self._big_map_window.apply_settings(resolved)
        if self._thread is not None:
            self._thread.set_big_map_enabled(resolved.big_map_enabled)

    apply_settings = update_settings

    def clear_footprints(self) -> None:
        """清空足迹；雷达没运行时本来就没有足迹。"""
        if self._window is not None:
            self._window.clear_footprints()

        if self._big_map_window is not None:
            self._big_map_window.update()

    def _on_stop_sync(self, request: _StopRequest) -> None:
        if request.generation != self._generation or request is not self._pending:
            return
        try:
            self.stop()
        except Exception as exc:
            with _manager_lock:
                request.error = exc
                request.done.set()
                self._pending = None
            log.exception('雷达停止失败')

    def _on_window_availability_changed(self, available: bool) -> None:
        """运行期间窗口出现或消失时更新告警去重状态。"""
        if not self._current():
            return
        if available:
            self._warned_missing_window = False
            return
        if not self._warned_missing_window:
            self._warned_missing_window = True
            self.window_missing_warning.emit(WINDOW_MISSING_RUNTIME_WARNING)

    def _on_thread_status(self, text: str) -> None:
        """接收定位线程状态；已停机后忽略迟到的排队信号。"""
        if not self._current():
            return
        self._set_status(text)

    def _set_status(self, text: str) -> None:
        """记录并通知状态变化。"""
        if text != self._status:
            self._status = text
            self.status_changed.emit(text)


_manager: RadarManager | None = None
_manager_lock = threading.RLock()
_automatic_count = 0


def get_radar_manager(ctx: ZContext) -> RadarManager:
    """取全局唯一的雷达管理器，首次调用时创建（任意线程均可）。"""
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = RadarManager(ctx)
        return _manager


def stop_radar_if_running(ctx: ZContext | None = None) -> bool:
    """若宝箱雷达正在运行则安全停止；从未启动或未运行时零副作用直接返回 False。

    供自动跑刀入口（``BagelApp``）在开始截图/操作前调用，避免雷达浮层干扰自动定位。
    支持从主线程或工作线程安全调用。

    Args:
        ctx: 可选运行上下文（保留参数位以兼容调用方传参，不会触发延迟创建）。

    Returns:
        确实停止了正在运行的雷达时返回 True；否则返回 False。
    """
    with _manager_lock:
        manager = _manager
        if manager is None or not manager.is_running:
            return False
        on_main = QThread.currentThread() is manager.thread()
        if not on_main:
            if manager._pending is None:
                manager._pending = _StopRequest(manager._generation)
                manager._request_stop_sync.emit(manager._pending)
            request = manager._pending
    if on_main:
        try:
            stopped = manager.stop(wait_ms=THREAD_STOP_WAIT_MS)
        except Exception as exc:
            raise RadarStopError('雷达停止失败，自动任务已取消') from exc
    else:
        stopped = request.done.wait(THREAD_STOP_WAIT_MS / 1000)
        if stopped and request.error is not None:
            raise RadarStopError('雷达停止失败，自动任务已取消') from request.error
    if not stopped:
        raise RadarStopError('等待雷达停止超时，自动任务已取消')
    return True
