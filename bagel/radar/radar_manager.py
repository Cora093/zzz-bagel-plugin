"""雷达管理器：统一管理定位线程、浮层窗口和点位数据，设置页与应用都通过它控制。"""

from __future__ import annotations

import contextlib
import threading
from datetime import datetime
from typing import TYPE_CHECKING, Any

import requests
from one_dragon.utils.log_utils import log
from PySide6.QtCore import QCoreApplication, QObject, Qt, QThread, Signal

from ..route.route_recorder import MINIMAP_AREA
from ..screens import ensure_screens
from .bigmap_window import BigMapWindow
from .duke_data import (
    DUKE_MAPS,
    DukeMap,
    TreasurePoint,
    cache_updated_at,
    download_points,
    legacy_overlay_data_dir,
    load_cached_points,
    radar_data_dir,
)
from .radar_thread import RadarTrackThread, is_game_window_available
from .radar_window import RadarWindow
from .settings import RadarSettings

if TYPE_CHECKING:
    from pathlib import Path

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


class RadarManager(QObject):
    """雷达的唯一入口。

    Qt 对象只能在主线程使用：设置页直接调用；应用运行在工作线程里，
    通过 ``request_start`` / ``request_stop`` 信号转到主线程。
    """

    running_changed = Signal(bool)
    """雷达是否在运行。"""

    status_changed = Signal(str)
    """状态文案。"""

    data_changed = Signal(dict)
    """点位数据刷新结束，字典含 ``ok``、``message``、``failures``、``counts``、``summary``。"""

    window_missing_warning = Signal(str)
    """启动时或运行期间检测不到游戏窗口时发出，供界面弹出提示。"""

    request_start = Signal(object)
    """从任意线程请求启动，参数是 ``RadarSettings``（或提供 ``to_settings()`` 的配置对象）。"""

    request_stop = Signal()
    """从任意线程请求停止雷达。"""

    _request_stop_sync = Signal(object)
    _refresh_done = Signal(list)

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
        self._running: bool = False
        self._refreshing: bool = False
        self._status: str = '雷达未启动'
        self._warned_missing_window: bool = False

        self.request_start.connect(self.start, Qt.ConnectionType.QueuedConnection)
        self.request_stop.connect(self.stop, Qt.ConnectionType.QueuedConnection)
        self._request_stop_sync.connect(self._on_stop_sync, Qt.ConnectionType.QueuedConnection)
        self._refresh_done.connect(self._on_refresh_done, Qt.ConnectionType.QueuedConnection)
        if app is not None:
            app.aboutToQuit.connect(self.stop)

    @property
    def is_running(self) -> bool:
        """雷达是否在运行。"""
        return self._running

    @property
    def is_refreshing(self) -> bool:
        """是否正在拉取点位数据。"""
        return self._refreshing

    @property
    def status(self) -> str:
        """最近一次状态文案。"""
        return self._status

    @property
    def data_dir(self) -> Path:
        """点位缓存目录（``plugin_data/bagel/radar/``）。"""
        return radar_data_dir(self._ctx)

    @property
    def legacy_data_dir(self) -> Path:
        """旧版独立插件 ``bagel_overlay`` 的缓存目录，只做兼容读取。"""
        return legacy_overlay_data_dir(self._ctx)

    def map_data_status(self) -> dict[str, tuple[int, datetime | None]]:
        """返回各地图缓存状态：``map_id -> (点位数, 更新时间)``。"""
        result: dict[str, tuple[int, datetime | None]] = {}
        for duke_map in DUKE_MAPS:
            updated = cache_updated_at(self.data_dir, duke_map, self.legacy_data_dir)
            count = len(self._read_cache(duke_map)) if updated is not None else 0
            result[duke_map.bagel_map_id] = (count, updated)
        return result

    def data_summary(self) -> str:
        """缓存里各地图点位数量和更新时间，给设置页显示。"""
        parts: list[str] = []
        for duke_map in DUKE_MAPS:
            updated = cache_updated_at(self.data_dir, duke_map, self.legacy_data_dir)
            if updated is None:
                parts.append(f'{duke_map.name}：无缓存')
                continue
            count = len(self._read_cache(duke_map))
            parts.append(
                f'{duke_map.name}：{count} 个点，更新于 {updated:%Y-%m-%d %H:%M}'
            )
        return '；'.join(parts)

    def start(self, settings: RadarSettings | Any) -> None:
        """启动雷达；已经在运行时只刷新设置。必须在主线程调用。"""
        resolved = _coerce_settings(settings)
        if self._running:
            self.update_settings(resolved)
            return

        # 贝果的画面定义是注入式的，可能被其他插件重载冲掉，用前先确认
        ensure_screens(self._ctx.screen_loader)
        area = self._ctx.screen_loader.get_area(*MINIMAP_AREA)
        if area is None:
            self._set_status('缺少贝果的小地图区域定义，请确认贝果画面已加载')
            return
        self._reload_points()

        window_ready = is_game_window_available(self._ctx)
        self._warned_missing_window = not window_ready

        self._window = RadarWindow(self._ctx, resolved, area.pc_rect)
        self._window.set_points(self._points)
        self._big_map_window = BigMapWindow(self._ctx, resolved, self._window.footprints)
        self._big_map_window.set_points(self._points)
        self._thread = RadarTrackThread(self._ctx, resolved.big_map_enabled, self)
        self._thread.frame_ready.connect(self._window.set_frame)
        self._thread.big_map_ready.connect(self._big_map_window.set_pose)
        self._thread.big_map_open_changed.connect(self._window.set_big_map_open)
        self._thread.status_changed.connect(self._on_thread_status)
        self._thread.window_availability_changed.connect(self._on_window_availability_changed)
        self._thread.finished.connect(self._on_thread_finished)
        self._thread.start()
        self._window.start()
        self._big_map_window.start()

        self._running = True
        self.running_changed.emit(True)
        if window_ready:
            self._set_running_status('雷达已启动，正在加载贝果地图')
        else:
            self._set_running_status('未检测到游戏窗口，请先启动绝区零')
            self.window_missing_warning.emit(WINDOW_MISSING_START_WARNING)

    def stop(self) -> None:
        """停止雷达并释放窗口和线程。必须在主线程调用。"""
        if not self._running:
            return
        self._running = False
        self._warned_missing_window = False
        thread = self._thread
        self._thread = None
        if thread is not None:
            self._disconnect_thread(thread)
            thread.stop()
            finished = thread.wait(THREAD_STOP_WAIT_MS)
            if finished or not thread.isRunning():
                thread.deleteLater()
            else:
                log.warning(
                    '雷达定位线程在 %d ms 内未退出，改为结束后延迟销毁',
                    THREAD_STOP_WAIT_MS,
                )
                thread.setParent(None)
                thread.finished.connect(thread.deleteLater)
        self._release_windows()
        self._set_status('雷达未启动')
        self.running_changed.emit(False)

    def _release_windows(self) -> None:
        """停止并销毁雷达和大地图浮层窗口。"""
        for window in (self._window, self._big_map_window):
            if window is not None:
                window.stop()
                window.deleteLater()
        self._window = None
        self._big_map_window = None

    def _disconnect_thread(self, thread: RadarTrackThread) -> None:
        """安全断开定位线程的全部信号，防止迟到的排队事件在停机后回写状态。"""
        pairs: list[tuple[Any, Any]] = [
            (thread.status_changed, self._on_thread_status),
            (thread.window_availability_changed, self._on_window_availability_changed),
            (thread.finished, self._on_thread_finished),
        ]
        if self._window is not None:
            pairs.append((thread.frame_ready, self._window.set_frame))
            pairs.append((thread.big_map_open_changed, self._window.set_big_map_open))
        if self._big_map_window is not None:
            pairs.append((thread.big_map_ready, self._big_map_window.set_pose))
        for signal, slot in pairs:
            with contextlib.suppress(RuntimeError, TypeError):
                signal.disconnect(slot)

    def _on_thread_finished(self) -> None:
        """定位线程非主动退出（异常或缺少画面定义）时清理浮层并复位运行状态，保留错误文案。"""
        if not self._running:
            return
        sender = self.sender()
        if sender is not None and sender is not self._thread:
            return
        self._running = False
        self._warned_missing_window = False
        thread = self._thread
        self._thread = None
        if thread is not None:
            self._disconnect_thread(thread)
            thread.deleteLater()
        self._release_windows()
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

    def set_preview(self, preview: bool) -> None:
        """预览模式：没定位时也画出小地图范围的轮廓，方便确认标注和小地图是否对齐。"""
        if self._window is not None:
            self._window.set_preview(preview)

    def clear_footprints(self) -> None:
        """清空足迹；雷达没运行时本来就没有足迹。"""
        if self._window is not None:
            self._window.clear_footprints()

    def refresh_data(self) -> None:
        """后台拉取全部地图的点位；结果通过 ``data_changed`` 通知。"""
        if self._refreshing:
            return
        self._refreshing = True
        env = getattr(self._ctx, 'env_config', None)
        proxy: str | None = None
        if env is not None and env.is_personal_proxy and env.personal_proxy:
            proxy = env.personal_proxy
            if '://' not in proxy:
                proxy = f'http://{proxy}'
        threading.Thread(
            target=self._download_all,
            args=(self.data_dir, proxy),
            name='bagel-radar-refresh',
            daemon=True,
        ).start()

    def _on_stop_sync(self, done: threading.Event) -> None:
        """主线程槽：执行停止并唤醒等待中的调用线程。"""
        try:
            self.stop()
        finally:
            done.set()

    def _on_window_availability_changed(self, available: bool) -> None:
        """运行期间窗口出现或消失时更新告警去重状态。"""
        if not self._running:
            return
        if available:
            self._warned_missing_window = False
            return
        if not self._warned_missing_window:
            self._warned_missing_window = True
            self.window_missing_warning.emit(WINDOW_MISSING_RUNTIME_WARNING)

    def _download_all(self, data_dir: Path, proxy: str | None) -> None:
        """工作线程：逐张地图拉取，失败的保留旧缓存。"""
        failures: list[str] = []
        for duke_map in DUKE_MAPS:
            try:
                download_points(data_dir, duke_map, proxy)
            except (requests.RequestException, ValueError) as error:
                log.error(f'拉取{duke_map.name}点位失败', exc_info=True)
                failures.append(f'{duke_map.name}：{error}')
        self._refresh_done.emit(failures)

    def _on_refresh_done(self, failures: list[str]) -> None:
        """主线程：重新读缓存并通知界面。"""
        self._refreshing = False
        self._reload_points()
        if self._window is not None:
            self._window.set_points(self._points)
        if self._big_map_window is not None:
            self._big_map_window.set_points(self._points)
        counts = {map_id: len(points) for map_id, points in self._points.items()}
        if failures:
            message = '部分地图拉取失败，已保留旧缓存：' + '；'.join(failures)
        else:
            message = '点位数据已更新'
        self.data_changed.emit({
            'ok': not failures,
            'message': message,
            'failures': list(failures),
            'counts': counts,
            'summary': self.data_summary(),
        })

    def _read_cache(self, duke_map: DukeMap) -> list[TreasurePoint]:
        """读一张地图的缓存；文件损坏时按没有缓存处理。"""
        try:
            return load_cached_points(self.data_dir, duke_map, self.legacy_data_dir)
        except (OSError, ValueError):
            log.error(f'读取{duke_map.name}点位缓存失败', exc_info=True)
            return []

    def _reload_points(self) -> None:
        """从缓存重新读入所有地图的点位。"""
        self._points = {
            duke_map.bagel_map_id: self._read_cache(duke_map)
            for duke_map in DUKE_MAPS
        }

    def _set_running_status(self, text: str) -> None:
        """展示运行期状态；没有点位数据时补一句提醒，免得雷达上什么都没有却不知道原因。"""
        has_points = any(self._points.values())
        self._set_status(text if has_points else f'{text}；没有点位数据，请先刷新点位数据')

    def _on_thread_status(self, text: str) -> None:
        """接收定位线程状态；已停机后忽略迟到的排队信号。"""
        if not self._running:
            return
        self._set_running_status(text)

    def _set_status(self, text: str) -> None:
        """记录并通知状态变化。"""
        if text != self._status:
            self._status = text
            self.status_changed.emit(text)


_manager: RadarManager | None = None
_manager_lock: threading.Lock = threading.Lock()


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
    _ = ctx
    with _manager_lock:
        manager = _manager
    if manager is None or not manager.is_running:
        return False

    if QThread.currentThread() is manager.thread():
        manager.stop()
        return True

    done = threading.Event()
    manager._request_stop_sync.emit(done)
    if not done.wait(timeout=THREAD_STOP_WAIT_MS / 1000.0 + 1.0):
        # 无事件循环场景下的兜底异步请求，避免死锁
        manager.request_stop.emit()
    return True
