"""贝果路线编辑器：本机 HTTP + SSE 服务与系统默认浏览器会话控制器。

网页在系统默认浏览器中运行，负责显示底图、出生点、路线与节点草稿并收集用户操作；
本模块不依赖 ``QtWebEngine`` / ``QtWebChannel``，仅通过 ``LocalWebServer`` 暴露本机
JSON REST 与 SSE 实时推送接口，由 Qt 主线程执行路线存储、录制、试跑、定位与悬浮窗同步。
"""

from __future__ import annotations

from contextlib import suppress
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe
from threading import Event, Lock
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from one_dragon.utils.log_utils import log
from PySide6.QtCore import (
    QCoreApplication,
    QObject,
    QRect,
    QThread,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication
from qfluentwidgets import isDarkTheme, qconfig

from ..defs import MAPS, PLUGIN_DIR
from ..route import route_edit, route_pack
from ..route.map_markers import map_markers
from ..route.route_model import (
    POINT_KINDS,
    SEGMENT_ROOM,
    BagelKeycardRoom,
    BagelKeycardTag,
    BagelRoutePoint,
    BagelRouteRef,
    BagelSpawnPoint,
)
from ..route.route_recorder import (
    BagelPointRecorder,
    is_foreground,
)
from ..route.route_schema import digest
from ..route.route_store import (
    BagelRouteConfigError,
    BagelRouteStore,
    serialized,
)
from .local_web_server import EventSubscription, LocalWebServer
from .record_overlay import BagelRecordOverlay
from .run_overlay import BagelRunOverlay
from .trial_session import POLL_MS, StaleTrialRequest, TrialSession

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext

OVERLAY_INTERVAL_MS: int = 150
"""悬浮窗跟随游戏窗口位置与显隐的刷新间隔（毫秒）。"""

UNDO_KEY_LABEL: str = '退格'
"""删除键在界面上的显示名。"""

COMMAND_TIMEOUT_SECONDS: float = 15.0
"""普通同步命令等待 Qt 主线程执行的超时（秒）。"""

LOCATE_TIMEOUT_SECONDS: float = 30.0
"""单次定位等待游戏窗口切换与小地图识别完成的超时（秒）。"""

_DATA_MUTATING_CMDS: frozenset[str] = frozenset({
    'save',
    'activate',
    'activate_keycard',
    'create',
    'copy',
    'rename',
    'delete',
    'extract_segment', 'save_chain', 'detach_segment', 'import_pack',
})
"""会改变磁盘路线或开启选择的命令集合，成功后触发 ``data_changed``。"""

_SHARED_EDITORS: WeakKeyDictionary[Any, BagelRouteEditor] = WeakKeyDictionary()
"""按上下文复用的编辑器会话表，避免重复打开时起多个服务或冲突录制。"""


class _PendingCall:
    """HTTP 工作线程向 Qt 主线程投递一次命令并等待结果的同步载体。"""

    def __init__(self, cmd: str, args: dict[str, Any], generation: int = 0) -> None:
        self.generation = generation
        self.cmd: str = cmd
        self.args: dict[str, Any] = args
        self._event: Event = Event()
        self._lock: Lock = Lock()
        self._result: dict[str, Any] | None = None

    @property
    def is_done(self) -> bool:
        """命令是否已有最终结果。"""
        return self._event.is_set()

    def finish(self, result: dict[str, Any]) -> bool:
        """写入最终结果并唤醒等待线程；返回本次结果是否被接收。"""
        with self._lock:
            if self._event.is_set():
                return False
            self._result = result
            self._event.set()
            return True

    def wait(self, timeout: float) -> dict[str, Any] | None:
        """等待结果返回；超时返回 None。"""
        if not self._event.wait(timeout):
            return None
        return self._result


class BagelRouteEditor(QObject):
    """路线编辑器会话控制器：托管本机 HTTP/SSE 服务、后台线程与游戏悬浮窗。"""

    data_changed = Signal()
    """路线或开启选择发生持久化变化时发出，供设置页实时刷新启动检查。"""

    status_changed = Signal(str)
    """状态文字变化时发出。"""

    _dispatch_signal = Signal(object)
    """把来自 HTTP 工作线程的 ``_PendingCall`` 投递到 Qt 主线程。"""

    def __init__(self, ctx: ZContext, parent: QObject | None = None) -> None:
        """
        Args:
            ctx: 已初始化的运行上下文，录制、试跑与定位复用其控制器与配置。
            parent: Qt 父对象。
        """
        super().__init__(parent)
        self.ctx: ZContext = ctx
        self._store = BagelRouteStore(self.ctx)
        self._generation = 0
        self._pending_saves: dict[str, str] = {}
        self.recorder: BagelPointRecorder | None = None
        self.thread: Any = None
        self.test_thread: Any = None
        self._trial: TrialSession | None = None
        self._trial_timer = QTimer(self)
        self._trial_timer.setInterval(POLL_MS)
        self._trial_timer.timeout.connect(self._check_trial)
        self.locate_thread: Any = None
        self.track_thread: Any = None
        """地图工具栏「定位」开关打开时的持续定位线程。"""
        self.overlay: BagelRecordOverlay | None = None
        self.run_overlay: BagelRunOverlay | None = None
        self._web_server: LocalWebServer | None = None
        self._state_lock: Lock = Lock()
        self._pending_lock: Lock = Lock()
        self._pending_calls: set[_PendingCall] = set()
        self._locate_call: _PendingCall | None = None
        self._closing: bool = False
        self._closed: bool = False
        self._quit_connected: bool = False
        self._status: str = '就绪'
        self._status_error: bool = False
        self._recording_name: str = ''
        self._live_points: list[dict[str, Any]] = []
        self._live_position: dict[str, Any] | None = None
        self._located: dict[str, Any] | None = None
        self._shown_layer: str | None = None
        self._layer_origins: dict[str, tuple[int, int]] = _layer_origins()
        self._overlay_timer: QTimer = QTimer(self)
        self._overlay_timer.setInterval(OVERLAY_INTERVAL_MS)
        self._overlay_timer.timeout.connect(self._sync_overlay)
        self._run_overlay_timer: QTimer = QTimer(self)
        self._run_overlay_timer.setInterval(OVERLAY_INTERVAL_MS)
        self._run_overlay_timer.timeout.connect(self._sync_run_overlay)
        self._dispatch_signal.connect(self._run_dispatched)
        self._close_timer: QTimer = QTimer(self)
        self._close_timer.setInterval(50)
        self._close_timer.timeout.connect(self._retry_close)
        self._theme = 'dark' if isDarkTheme() else 'light'
        self._theme_connection = qconfig.themeChanged.connect(self._on_theme_changed)

        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._on_app_about_to_quit)
            self._quit_connected = True

    @property
    def store(self) -> BagelRouteStore:
        return self._store

    @store.setter
    @serialized
    def store(self, store: BagelRouteStore) -> None:
        if store.settings_path == self._store.settings_path:
            return
        self._store = store
        self._generation += 1
        self._pending_saves.clear()
        self._cancel_pending_calls('路线配置已切换，请重试')

    @property
    def url(self) -> str | None:
        """当前运行中的带令牌首页地址；未启动或已关闭时为 None。"""
        if self._web_server is None or self._web_server.is_closed:
            return None
        return self._web_server.index_url

    @property
    def is_running(self) -> bool:
        """本机 HTTP 服务是否处于运行中。"""
        return self._web_server is not None and not self._web_server.is_closed

    @property
    def is_closed(self) -> bool:
        """会话是否已关闭。"""
        return self._closed

    def start(self) -> str:
        """启动或复用本机 HTTP + SSE 服务并返回带令牌的首页地址。

        Returns:
            形如 ``http://127.0.0.1:<port>/?token=<token>`` 的地址。

        Raises:
            RuntimeError: 会话已关闭时抛出。
            OSError: 绑定回环端口失败时抛出。
        """
        if self._closing or self._closed:
            raise RuntimeError('路线编辑器会话已关闭')
        if self._web_server is not None and not self._web_server.is_closed:
            return self._web_server.index_url
        self._web_server = LocalWebServer(
            PLUGIN_DIR,
            state_provider=self.get_state_snapshot,
            theme_provider=self._current_theme,
            command_handler=self.execute_command,
            event_subscriber=self._subscribe_events,
        )
        # 日志只记录不含令牌的基础地址，避免用户反馈贴日志时泄露会话令牌。
        log.info('贝果路线编辑器本机服务已启动：%s', self._web_server.base_url)
        return self._web_server.index_url

    def open_in_browser(self) -> bool:
        """确保本机服务已启动并用系统默认浏览器打开编辑器页面。

        Returns:
            系统默认浏览器调起是否成功。
        """
        url = self.start()
        opened = bool(QDesktopServices.openUrl(QUrl(url)))
        if not opened:
            log.warning('调用系统默认浏览器打开路线编辑器失败：%s', self._web_server.base_url if self._web_server else '')
        return opened

    def _on_app_about_to_quit(self) -> None:
        """主程序退出前停止服务与所有后台任务，避免进程残留或崩溃。"""
        self.close(wait_ms=None)

    def _retry_close(self) -> None:
        """事件循环继续运行时，等待慢任务退出再完成关闭。"""
        self.close(wait_ms=0)

    def close(self, wait_ms: int | None = 5000) -> bool:
        """停止服务并等待后台线程；只有全部退出后才完成清理，可重复调用。

        Args:
            wait_ms: 单线程等待上限（毫秒）；None 表示退出主程序时等到线程结束。

        Returns:
            是否已完成关闭；超时返回 False，并在事件循环中继续等待。
        """
        if self._closed:
            return True
        if not self._closing:
            self._closing = True
            QObject.disconnect(self._theme_connection)
            self._cancel_pending_calls('正在关闭编辑器')
            self._pending_saves.clear()
            self._trial_timer.stop()
            if self._trial:
                self._trial.finish('stopped', '编辑器服务已关闭，试跑已停止')
            self._stop_web_server()
            self._overlay_timer.stop()
            self._run_overlay_timer.stop()
            if self.recorder is not None:
                self.recorder.request_stop()
            if self.test_thread is not None:
                self.test_thread.stop()
            self._stop_track()

        pending = False
        for attr in ('thread', 'test_thread', 'locate_thread', 'track_thread'):
            worker = getattr(self, attr)
            if worker is not None:
                with suppress(RuntimeError):
                    if worker.isRunning():
                        finished = worker.wait() if wait_ms is None else worker.wait(wait_ms)
                        if not finished:
                            pending = True
                            continue
                setattr(self, attr, None)

        if pending:
            if not self._close_timer.isActive():
                self._close_timer.start()
            return False

        self._close_timer.stop()
        self._closed = True
        self._unregister_shared()
        if self._quit_connected:
            self._quit_connected = False
            app = QCoreApplication.instance()
            if app is not None:
                with suppress(RuntimeError, TypeError):
                    app.aboutToQuit.disconnect(self._on_app_about_to_quit)
        self.recorder = None
        self._locate_call = None
        if self.overlay is not None:
            with suppress(RuntimeError):
                self.overlay.hide()
                self.overlay.close()
                self.overlay.deleteLater()
            self.overlay = None
        if self.run_overlay is not None:
            with suppress(RuntimeError):
                self.run_overlay.hide()
                self.run_overlay.close()
                self.run_overlay.deleteLater()
            self.run_overlay = None
        return True

    def _unregister_shared(self) -> None:
        """从上下文复用表中移除自己。"""
        with suppress(TypeError, KeyError):
            if _SHARED_EDITORS.get(self.ctx) is self:
                del _SHARED_EDITORS[self.ctx]

    def _stop_web_server(self) -> None:
        """停止本机 HTTP 服务。"""
        if self._web_server is not None:
            self._web_server.close()
            self._web_server = None

    def _cancel_pending_calls(self, message: str) -> None:
        """立刻结束所有仍在等待结果的 HTTP 请求，避免阻塞停机。"""
        with self._pending_lock:
            pending = list(self._pending_calls)
            self._pending_calls.clear()
        locate_call = self._locate_call
        self._locate_call = None
        if locate_call is not None:
            pending.append(locate_call)
        for item in pending:
            item.finish({'ok': False, 'message': message, 'data': None})

    # ---------- 状态与事件广播 ----------

    def _current_theme(self) -> str:
        """首页请求只读缓存，避免 HTTP 线程访问 Qt 或加载路线目录。"""
        with self._state_lock:
            return self._theme

    @Slot()
    def _on_theme_changed(self) -> None:
        """自动模式的信号参数仍是 AUTO，在 Qt 线程读取已生效的主题。"""
        if self._closing:
            return
        theme = 'dark' if isDarkTheme() else 'light'
        with self._state_lock:
            if theme == self._theme:
                return
            self._theme = theme
        self._publish('theme', {'theme': theme})

    def _subscribe_events(self) -> EventSubscription | None:
        """在 Qt 主线程中建立订阅和快照，与录制、定位及路线变更串行执行。"""
        result = self.execute_command('_subscribe_events', {})
        if not result['ok']:
            raise RuntimeError(result['message'])
        return result['data']

    def _publish(self, event: str, data: Any) -> None:
        """向所有已连接的浏览器页面广播一条 SSE 事件。"""
        if self._web_server is not None and not self._web_server.is_closed:
            self._web_server.publish(event, data)

    def _set_status(self, message: str, *, error: bool = False) -> None:
        """更新当前状态文字并同步给已连接的浏览器页面。"""
        with self._state_lock:
            self._status = message
            self._status_error = error
        self.status_changed.emit(message)
        self._publish('status', {'message': message, 'error': error})

    def _build_catalog_payload(self) -> tuple[dict[str, Any], str | None]:
        """读取出生点、房间、路线与开启状态。

        配置损坏时仍返回出生点与路线供查看，开启状态全为关闭，并附带错误提示文字。
        """
        problems: dict[str, str] = {}
        room_problems: dict[str, str] = {}
        rooms: list[BagelKeycardRoom] = []
        chains, anchors = [], {}
        warning: str | None = None
        try:
            catalog = self.store.load_catalog()
            spawns = catalog.spawns
            rooms = catalog.rooms
            routes = catalog.all_routes()
            chains, anchors = catalog.chains, catalog.anchors
            active = {route.ref for route in routes if catalog.is_active(route)}
            for spawn in spawns:
                problem = catalog.selection_problem(spawn.spawn_id)
                if problem is not None:
                    problems[spawn.spawn_id] = problem
            for room in rooms:
                problem = catalog.keycard_problem(room.room_id)
                if problem is not None:
                    room_problems[room.room_id] = problem
            if catalog.errors:
                warning = '；'.join(catalog.errors)
        except BagelRouteConfigError as error:
            log.error('读取贝果路线配置失败：%s', error)
            warning = f'路线配置无法使用：{error}'
            try:
                spawns = self.store.load_spawns()
            except BagelRouteConfigError:
                spawns = []
            try:
                rooms = self.store.load_rooms()
            except BagelRouteConfigError:
                rooms = []
            try:
                assets = self.store.load_assets()
                routes = assets.all_routes()
                chains, anchors = assets.chains, assets.anchors
                warning = '；'.join([warning, *assets.errors])
            except (BagelRouteConfigError, OSError, ValueError, TypeError):
                routes = []
            active = set()
        payload = {
            'spawns': [
                dict(spawn.to_json(), problem=problems.get(spawn.spawn_id, ''))
                for spawn in spawns
            ],
            'rooms': [
                dict(room.to_json(), problem=room_problems.get(room.room_id, ''))
                for room in rooms
            ],
            'routes': [route.to_json(route.ref in active) for route in routes],
            'chains': chains,
            'anchors': anchors,
        }
        return payload, warning

    def get_state_snapshot(self) -> dict[str, Any]:
        """生成编辑器完整当前状态，供 ``GET /api/state`` 与 SSE 初始同步使用。"""
        catalog_payload, warning = self._build_catalog_payload()
        with self._state_lock:
            theme = self._theme
            status = warning if warning is not None else self._status
            status_error = True if warning is not None else self._status_error
            recording = self.recorder is not None
            recording_name = self._recording_name if recording else ''
            live_points = list(self._live_points) if recording else []
            live_position = dict(self._live_position) if recording and self._live_position else None
            trial = self.test_thread is not None
            tracking = self.track_thread is not None
            located = dict(self._located) if self._located is not None else None
        return {
            **catalog_payload,
            'theme': theme,
            'status': status,
            'status_error': status_error,
            'recording': recording,
            'recording_name': recording_name,
            'live_points': live_points,
            'live_position': live_position,
            'trial': trial,
            'trial_status': self._trial.snapshot() if self._trial else {'phase': 'idle'},
            'tracking': tracking,
            'located': located,
            'key_hints': _key_hints(),
        }

    def _push_data(self) -> dict[str, Any]:
        """重新读取目录并通过 SSE 广播给浏览器，同时返回目录字典。"""
        payload, warning = self._build_catalog_payload()
        if warning is not None:
            self._set_status(warning, error=True)
        self._publish('data', payload)
        return payload

    # ---------- 命令调度 ----------

    def execute_command(self, cmd: str, args: dict[str, Any]) -> dict[str, Any]:
        """执行一条来自浏览器的命令；跨线程调用时自动切到 Qt 主线程执行。

        Args:
            cmd: 命令名，如 ``save``、``create``、``record``、``locate``。
            args: 命令参数字典。

        Returns:
            形如 ``{'ok': bool, 'message': str, 'data': Any, ...}`` 的响应字典。
        """
        if self._closing or self._closed:
            return {'ok': False, 'message': '正在关闭编辑器', 'data': None}
        call_obj = _PendingCall(cmd, args, self._generation)
        if QCoreApplication.instance() is None or QThread.currentThread() == super().thread():
            self._handle_command_on_qt(call_obj)
            if call_obj.is_done:
                return call_obj.wait(0.0) or {'ok': False, 'message': '命令未返回结果', 'data': None}
            return {'ok': True, 'message': '正在执行', 'data': None}

        with self._pending_lock:
            if self._closing or self._closed:
                return {'ok': False, 'message': '正在关闭编辑器', 'data': None}
            self._pending_calls.add(call_obj)
        try:
            self._dispatch_signal.emit(call_obj)
            timeout = LOCATE_TIMEOUT_SECONDS if cmd == 'locate' else COMMAND_TIMEOUT_SECONDS
            result = call_obj.wait(timeout)
            if result is None:
                # 先标记结束，阻止 Qt 主线程解阻后继续执行已经超时的陈旧命令。
                timeout_result = {'ok': False, 'message': '命令执行超时，请重试', 'data': None}
                call_obj.finish(timeout_result)
                return call_obj.wait(0.0) or timeout_result
            return result
        finally:
            with self._pending_lock:
                self._pending_calls.discard(call_obj)

    def _run_dispatched(self, call_obj: object) -> None:
        """Qt 主线程槽：执行由 HTTP 工作线程投递过来的命令。"""
        if not isinstance(call_obj, _PendingCall):
            return
        if call_obj.is_done:
            return
        if self._closing or self._closed:
            call_obj.finish({'ok': False, 'message': '正在关闭编辑器', 'data': None})
            return
        self._handle_command_on_qt(call_obj)

    def _busy_reason(self) -> str | None:
        """录制、试跑、定位进行中时拒绝会改变数据或占用游戏的命令。"""
        if self._closing or self._closed:
            return '正在关闭编辑器'
        if self.recorder is not None:
            return '正在录制，请先停止录制'
        if self.test_thread is not None:
            return '正在试跑，请等试跑结束'
        if self.locate_thread is not None:
            return '定位还在进行'
        return None

    def _handle_command_on_qt(self, call_obj: _PendingCall) -> None:
        """在 Qt 主线程上校验并执行单条命令，确保异常路径也会立刻唤醒等待方。"""
        try:
            self._execute_command_on_qt(call_obj)
        except Exception as error:
            log.error('贝果路线编辑器命令 %s 发生未预期异常', call_obj.cmd, exc_info=True)
            if self._locate_call is call_obj:
                self._locate_call = None
                self.locate_thread = None
            message = f'内部错误：{error}'
            with suppress(Exception):
                self._set_status(message, error=True)
            call_obj.finish({'ok': False, 'message': message, 'data': None})

    def _execute_command_on_qt(self, call_obj: _PendingCall) -> None:
        """在 Qt 主线程上执行单条已派发的命令。"""
        if call_obj.generation != self._generation:
            call_obj.finish({'ok': False, 'message': '路线配置已切换，请重试', 'data': None})
            return
        cmd = call_obj.cmd
        args = call_obj.args
        if cmd == '_subscribe_events':
            server = self._web_server
            subscription = None if server is None else server.subscribe_events()
            accepted = call_obj.finish({'ok': True, 'data': subscription})
            if not accepted and subscription is not None and server is not None:
                server.unsubscribe_events(subscription)
            return
        if cmd == 'copy_text':
            text = str(args.get('text') or '')
            app = QApplication.instance()
            if isinstance(app, QApplication):
                app.clipboard().setText(text)
            message = f'已复制 {text}'
            self._set_status(message)
            call_obj.finish({'ok': True, 'message': message, 'data': None})
            return
        if cmd == 'track_stop':
            self._stop_track()
            self._set_status('正在停止定位')
            call_obj.finish({'ok': True, 'message': '正在停止定位', 'data': None})
            return
        if cmd == 'record_stop':
            ok, message = self._stop_recording()
            call_obj.finish({'ok': ok, 'message': message, 'data': None})
            return
        if cmd == 'test_stop':
            if args.get('run_id') and (not self._trial or args['run_id'] != self._trial.run_id):
                call_obj.finish({'ok': False, 'message': '试跑已结束', 'data': None})
                return
            ok, message = self._stop_test()
            call_obj.finish({'ok': ok, 'message': message, 'data': None})
            return

        if cmd in ('trial_status', 'trial_confirm', 'trial_heartbeat'):
            try:
                trial = self._trial
                if cmd != 'trial_status' and not trial:
                    raise ValueError('当前没有试跑')
                if cmd == 'trial_heartbeat':
                    trial.heartbeat(args['run_id'])
                if cmd == 'trial_confirm':
                    trial.confirm(args['run_id'], args['request_id'], args['confirmed'])
                    if not args['confirmed']:
                        self._stop_test()
                data = trial.snapshot() if trial else {'phase': 'idle'}
                call_obj.finish({'ok': True, 'message': '', 'data': data})
            except StaleTrialRequest as error:
                call_obj.finish({'ok': False, 'message': str(error), 'data': {'stale': True}})
            except (ValueError, KeyError) as error:
                call_obj.finish({'ok': False, 'message': str(error), 'data': None})
            return

        if cmd in ('map_markers', 'impact', 'export_pack', 'preview_pack'):
            try:
                data = self._read_asset(cmd, args)
                call_obj.finish({'ok': True, 'message': '', 'data': data})
            except (BagelRouteConfigError, ValueError, KeyError, TypeError, OSError) as error:
                call_obj.finish({'ok': False, 'message': str(error), 'data': None})
            return

        busy = self._busy_reason()
        if busy is not None:
            self._set_status(busy, error=True)
            call_obj.finish({'ok': False, 'message': busy, 'data': None})
            return
        if self.track_thread is not None and cmd in ('record', 'test', 'locate', 'track_start'):
            message = '正在持续定位，请先停止定位'
            self._set_status(message, error=True)
            call_obj.finish({'ok': False, 'message': message, 'data': None})
            return

        if cmd == 'locate':
            self._start_locate(call_obj)
            return

        handlers = {
            'save': self._cmd_save,
            'activate': self._cmd_activate,
            'activate_keycard': self._cmd_activate_keycard,
            'create': self._cmd_create,
            'extract_segment': self._cmd_extract,
            'save_chain': lambda args: ('已保存多段路线', route_edit.save_chain(self.store, args)),
            'detach_segment': self._cmd_detach,
            'import_pack': self._cmd_import,
            'copy': self._cmd_copy,
            'rename': self._cmd_rename,
            'delete': self._cmd_delete,
            'record': self._cmd_record,
            'test': self._cmd_test,
            'track_start': self._cmd_track_start,
        }
        handler = handlers.get(cmd)
        if handler is None:
            message = f'不支持的命令：{cmd}'
            self._set_status(message, error=True)
            call_obj.finish({'ok': False, 'message': message, 'data': None})
            return

        try:
            message, data = handler(args)
        except (BagelRouteConfigError, ValueError, KeyError, TypeError) as error:
            log.warning('贝果路线编辑器命令 %s 失败：%s', cmd, error)
            snapshot = self._push_data()
            error_text = str(error)
            self._set_status(error_text, error=True)
            call_obj.finish({
                'ok': False,
                'message': error_text,
                'data': None,
                'snapshot': snapshot,
            })
            return

        snapshot = self._push_data()
        if message:
            self._set_status(message)
        if cmd in _DATA_MUTATING_CMDS and message:
            self.data_changed.emit()
        call_obj.finish({
            'ok': True,
            'message': message,
            'data': data,
            'snapshot': snapshot,
        })

    def _read_asset(self, cmd: str, args: dict) -> Any:
        if cmd == 'map_markers':
            return map_markers(self.store, args.get('map'))
        if cmd == 'impact':
            return route_edit.affected_routes(self.store, BagelRouteRef.from_json(args['ref']))
        if cmd == 'preview_pack':
            return route_pack.preview_pack(self.store, args['raw'])
        raw = route_pack.export_pack(
            self.store, [BagelRouteRef.from_json(item) for item in args['refs']],
            pack_id=args['pack_id'], name=args['name'], author=args.get('author', ''),
            summary=args.get('summary', ''), version=args.get('version', '1.0.0'),
        )
        return {'filename': args['pack_id'] + '.bagelpack.json', 'raw': raw}

    @serialized
    def _cmd_import(self, args: dict) -> tuple[str, dict]:
        preview = route_pack.preview_pack(self.store, args['raw'])
        if preview['conflicts'] and not args.get('conflict'):
            return '', dict(preview, needs_choice=True)
        result = route_pack.import_pack(self.store, args['raw'], conflict=args.get('conflict', 'rename'))
        return '已导入路线包', {
            'needs_choice': False,
            'imported': [r.to_dict() for r in result.imported],
            'overwritten': [r.to_dict() for r in result.overwritten],
            'skipped': [r.to_dict() for r in result.skipped],
        }

    def _cmd_extract(self, args: dict) -> tuple[str, dict]:
        result = route_edit.extract_segment(
            self.store, BagelRouteRef.from_json(args['ref']), args['start_idx'], args['end_idx'],
            args['name'], args.get('link', False), args.get('chain_name'),
        )
        return '已截取共用路段', result

    def _cmd_detach(self, args: dict) -> tuple[str, dict]:
        ref = route_edit.detach_segment(self.store, BagelRouteRef.from_json(args['ref']),
                                        BagelRouteRef.from_json(args['segment']))
        return '已改用独立副本', ref

    def _save_revision(
        self, ref: BagelRouteRef, points: list[BagelRoutePoint], affected: list[dict], session: str
    ) -> str:
        refs = {ref}
        dependencies = self.store.load_assets().chain_dependencies
        for item in affected:
            other = BagelRouteRef.from_dict(item['ref'])
            if other.kind == 'chain':
                refs.update(dependencies[other].segments)
            else:
                refs.add(other)
        paths = {self.store._route_path(item) for item in refs}
        paths.add(self.store.chains_path)
        revisions = {
            str(path): [path.stat().st_mtime_ns, sha256(path.read_bytes()).hexdigest()]
            if path.exists() else None
            for path in paths
        }
        return digest({
            'session': session,
            'generation': self._generation,
            'ref': ref.to_dict(),
            'points': [point.to_dict() for point in points],
            'affected': affected,
            'files': revisions,
        })

    @serialized
    def _cmd_save(self, args: dict[str, Any]) -> tuple[str, Any]:
        """核对并消费一次性确认，和写入共用存储锁。"""
        raw = args['points']
        if not isinstance(raw, list):
            raise ValueError('点位不是数组')
        points = [BagelRoutePoint.from_dict(item) for item in raw]
        route_id = str(args['route_id'])
        ref = BagelRouteRef('custom', route_id)
        confirming = args.get('confirm_impact') is True
        token = args.get('impact_token')
        expected = None
        if confirming and isinstance(token, str):
            expected = self._pending_saves.pop(token, None)
        affected = route_edit.affected_routes(self.store, ref)
        if affected:
            revision = self._save_revision(ref, points, affected, str(args.get('edit_session', '')))
            if expected != revision:
                # 取消对话框或关闭标签页后没有确认请求，限制保留数量。
                if len(self._pending_saves) >= 128:
                    del self._pending_saves[next(iter(self._pending_saves))]
                token = token_urlsafe(24)
                self._pending_saves[token] = revision
                return '', {
                    'needs_confirmation': True,
                    'affected': affected,
                    'impact_token': token,
                }
        elif confirming:
            raise ValueError('关联路线已变化，请重新保存')
        route = self.store.save_custom_route(route_id, points)
        log.info('贝果路线「%s」已保存 %s 点', route.name, len(points))
        return f'已保存「{route.name}」· {len(points)} 点', None

    def _cmd_activate(self, args: dict[str, Any]) -> tuple[str, Any]:
        """设置出生点当前开启的路线；ref 为 null 表示关闭。"""
        spawn_id = str(args['spawn_id'])
        ref = None if args.get('ref') is None else BagelRouteRef.from_json(args['ref'])
        self.store.set_active_route(spawn_id, ref)
        catalog = self.store.load_catalog()
        spawn = catalog.spawn(spawn_id)
        name = spawn.name if spawn is not None else spawn_id
        if ref is None:
            log.info('贝果出生点 %s 已关闭全部路线', name)
            return f'{name}已关闭路线，抽到时退出重开', None
        route = catalog.route(ref)
        log.info('贝果出生点 %s 开启路线 %s', name, ref)
        return f'{name}已开启「{route.name if route else ref.route_id}」', None

    def _cmd_activate_keycard(self, args: dict[str, Any]) -> tuple[str, Any]:
        """设置房间的开房卡开启选择：spawn_id 为 null 表示房间段，否则为该出生点的入口段。"""
        room_id = str(args['room_id'])
        spawn_id = None if args.get('spawn_id') is None else str(args['spawn_id'])
        ref = None if args.get('ref') is None else BagelRouteRef.from_json(args['ref'])
        self.store.set_keycard_route(room_id, spawn_id, ref)
        catalog = self.store.load_catalog()
        room = catalog.room(room_id)
        room_name = room.name if room is not None else room_id
        spawn = catalog.spawn(spawn_id) if spawn_id is not None else None
        where = (
            f'{room_name}的房间段'
            if spawn_id is None
            else f'{spawn.name if spawn else spawn_id}去{room_name}的入口段'
        )
        log.info('贝果开房卡 %s 设为 %s', where, ref)
        if ref is None:
            return f'已关闭{where}', None
        route = catalog.route(ref)
        return f'{where}已开启「{route.name if route else ref.route_id}」', None

    def _cmd_create(self, args: dict[str, Any]) -> tuple[str, Any]:
        """新增一条自定义路线，首点取出生点坐标；房间段取房间入口坐标。"""
        if 'role' in args:
            result = route_edit.create_route(self.store, args)
            return ('' if result['draft'] else '已新增路线'), result
        route = self.store.create_custom_route(
            str(args['name']),
            str(args.get('spawn_id') or ''),
            activate=bool(args.get('activate')),
            keycard=_keycard_arg(args),
        )
        log.info('贝果新增自定义路线「%s」（%s）', route.name, route.ref)
        return f'已新增「{route.name}」', route.ref.to_json()

    def _cmd_copy(self, args: dict[str, Any]) -> tuple[str, Any]:
        """复制路线为新的自定义路线，副本关闭。"""
        source = BagelRouteRef.from_json(args['ref'])
        route = self.store.copy_route(source, str(args['name']))
        log.info('贝果路线 %s 已复制为「%s」（%s）', source, route.name, route.ref)
        return f'已复制为「{route.name}」，副本未开启', route.ref.to_json()

    def _cmd_rename(self, args: dict[str, Any]) -> tuple[str, Any]:
        """修改自定义路线的显示名称。"""
        route = self.store.rename_custom_route(str(args['route_id']), str(args['name']))
        log.info('贝果路线 %s 改名为「%s」', route.ref, route.name)
        return f'已改名为「{route.name}」', None

    def _cmd_delete(self, args: dict[str, Any]) -> tuple[str, Any]:
        """删除自定义路线；开启中的先关闭。"""
        route_id = str(args['route_id'])
        self.store.delete_custom_route(route_id)
        log.info('贝果自定义路线 %s 已删除', route_id)
        return '已删除路线', None

    def _cmd_record(self, args: dict[str, Any]) -> tuple[str, Any]:
        """开始录制一条自定义路线；房间段的首点对齐房间入口，其余对齐出生点。"""
        name = str(args['name']).strip()
        catalog = self.store.load_catalog()
        keycard = _keycard_arg(args)
        spawn: BagelSpawnPoint | None
        if keycard is not None and keycard.segment == SEGMENT_ROOM:
            room = catalog.room(keycard.room_id)
            if room is None:
                raise ValueError('请选择房间')
            spawn = room.as_spawn()
        else:
            spawn = catalog.spawn(str(args.get('spawn_id') or ''))
            if spawn is None:
                raise ValueError('请选择出生点')
            if keycard is not None and catalog.room(keycard.room_id) is None:
                raise ValueError('请选择房间')
        if not name:
            raise ValueError('路线名称不能为空')
        if any(route.name == name for route in catalog.routes):
            raise ValueError(f'已经有同名路线：{name}')
        self._start_recording(name, spawn, bool(args.get('activate')), keycard)
        return f'正在准备录制「{name}」', None

    def _cmd_test(self, args: dict[str, Any]) -> tuple[str, Any]:
        """试跑一条路线；关闭的路线也可以试跑。"""
        ref = BagelRouteRef.from_json(args['ref'])
        # 先按试跑方式读一遍：入口段要接得上房间段，问题在这里直接报给网页。
        route = self.store.trial_route(ref)
        self._start_test(ref)
        return f'正在切到游戏，准备试跑「{route.name}」', self._trial.snapshot()

    def _cmd_track_start(self, args: dict[str, Any]) -> tuple[str, Any]:
        """打开地图工具栏的「定位」开关：切到游戏持续定位，坐标推给网页显示。"""
        self._start_track()
        return '正在切到游戏定位…', None

    # ---------- 持续定位 ----------

    def _start_track(self) -> None:
        """启动持续定位线程。"""
        from .locate_thread import BagelTrackThread

        thread = BagelTrackThread(self.ctx, self)
        self.track_thread = thread
        thread.status_changed.connect(self._set_status)
        thread.position_changed.connect(self._on_track_position)
        thread.done.connect(self._on_track_done)
        thread.finished.connect(self._clear_track_thread)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _stop_track(self) -> None:
        """请求停止持续定位；线程退出后由 ``_on_track_done`` 通知网页。"""
        if self.track_thread is not None:
            self.track_thread.stop()

    def _on_track_position(self, layer_name: str, global_xy: object) -> None:
        """把一次定位结果推给网页。"""
        if self._closed:
            return
        if isinstance(global_xy, tuple):
            xy = [round(global_xy[0]), round(global_xy[1])]
            with self._state_lock:
                self._located = {'layer': layer_name, 'x': xy[0], 'y': xy[1]}
            self._publish('located', {'layer': layer_name, 'xy': xy})

    def _on_track_done(self, ok: bool, message: str) -> None:
        """持续定位结束：通知网页把开关复原。"""
        if self._closed:
            return
        self._set_status(message, error=not ok)
        self._publish('track_stopped', {'ok': ok, 'message': message})

    def _clear_track_thread(self) -> None:
        """持续定位线程结束后放开引用。"""
        self.track_thread = None

    # ---------- 单次定位 ----------

    def _start_locate(self, call_obj: _PendingCall) -> None:
        """切到游戏定位一次，完成后回复发起定位的 HTTP 请求。"""
        from .locate_thread import BagelLocateThread

        args = call_obj.args
        map_id = args.get('map_id')
        if args.get('ref'):
            route = self.store.load_route(BagelRouteRef.from_json(args['ref']))
            if map_id and route.map_id != map_id:
                call_obj.finish({'ok': False, 'message': '路线与当前地图不符', 'data': None})
                return
            map_id = route.map_id
        if map_id not in MAPS:
            call_obj.finish({'ok': False, 'message': '请先选择路线地图', 'data': None})
            return
        thread = BagelLocateThread(self.ctx, self)
        thread.map_id = map_id
        self.locate_thread = thread
        self._locate_call = call_obj
        thread.status_changed.connect(self._set_status)
        thread.done.connect(self._on_locate_done)
        thread.finished.connect(self._clear_locate_thread)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _clear_locate_thread(self) -> None:
        """定位线程结束后放开引用；若未正常回报结果则兜底结束等待中的请求。"""
        self.locate_thread = None
        if self._locate_call is not None:
            call_obj = self._locate_call
            self._locate_call = None
            call_obj.finish({'ok': False, 'message': '定位未返回结果', 'data': None})

    def _on_locate_done(
        self, ok: bool, message: str, layer_name: str, global_xy: object,
    ) -> None:
        """把单次定位结果回传给等待中的 HTTP 请求。"""
        if self._closed:
            return
        data = None
        if ok and self.locate_thread and layer_name.partition('/')[0] != self.locate_thread.map_id:
            message = f'定位结果与路线地图{self.locate_thread.map_id}不符，未修改节点'
        elif ok and isinstance(global_xy, tuple):
            data = {'layer': layer_name, 'x': round(global_xy[0]), 'y': round(global_xy[1])}
        call_obj = self._locate_call
        self._locate_call = None
        result = {'ok': data is not None, 'message': message, 'data': data}
        if call_obj is not None and call_obj.finish(result):
            self._set_status(message, error=data is None)

    # ---------- 试跑 ----------

    def _start_test(self, ref: BagelRouteRef) -> None:
        """在游戏里试跑一条路线：角色站在绑定出生点附近，按节点顺序走一遍。"""
        from .route_test_thread import BagelRouteTestThread

        thread = BagelRouteTestThread(self.ctx, ref, self)
        self._trial = TrialSession(self._publish, ref.to_dict())
        thread.session = self._trial
        thread.store = self.store
        self._trial_timer.start()
        self.test_thread = thread
        thread.status_changed.connect(self._on_trial_status)
        thread.overlay_state.connect(self._on_run_state)
        thread.done.connect(self._on_test_done)
        thread.finished.connect(self._clear_test_thread)
        thread.finished.connect(thread.deleteLater)
        self._publish('busy', {'trial': True, 'recording': self.recorder is not None})
        thread.start()

    def _on_trial_status(self, message: str) -> None:
        if self._trial:
            self._trial.log(message)
        self._set_status(message)

    def _check_trial(self) -> None:
        # 为下一轮检查和实际停键各留一个轮询周期。
        if self._trial and self._trial.expired(margin=2 * POLL_MS / 1000):
            self._trial.finish('disconnected', '页面已失联，已停止试跑')
            self._stop_test()

    def _stop_test(self) -> tuple[bool, str]:
        """请求停止正在进行的试跑。"""
        if self.test_thread is None:
            return False, '当前没有正在进行的试跑'
        if self._trial:
            self._trial.finish('stopped', '已停止试跑')
        self.test_thread.stop()
        message = '正在停止试跑…'
        self._set_status(message)
        return True, message

    def _on_run_state(self, snapshot: object) -> None:
        """试跑状态同步到执行态悬浮窗；None 表示收起。"""
        if self._closed:
            return
        if snapshot is None:
            # 先停跟随计时器：计时器发现游戏在前台会重新显示悬浮窗。
            self._run_overlay_timer.stop()
            if self.run_overlay is not None:
                self.run_overlay.hide()
            return
        if not isinstance(snapshot, dict):
            return
        if self._trial:
            self._trial.progress(int(snapshot.get('cursor') or 0), len(snapshot.get('points') or []))
        if self.run_overlay is None:
            self.run_overlay = BagelRunOverlay()
        if not self._run_overlay_timer.isActive():
            self._run_overlay_timer.start()
        from .route_test_thread import decision_lines

        self.run_overlay.set_lines(decision_lines(snapshot))
        layer = str(snapshot.get('layer') or '')
        layer_image = snapshot.get('layer_image')
        if layer and isinstance(layer_image, Path):
            self.run_overlay.set_layer(layer, layer_image)
        position = snapshot.get('position')
        if isinstance(position, tuple) and len(position) == 2:
            self.run_overlay.set_position(position)
        else:
            self.run_overlay.set_position(None)
        self.run_overlay.set_route(
            list(snapshot.get('points') or []), int(snapshot.get('cursor') or 0),
        )
        self.run_overlay.show()

    def _sync_run_overlay(self) -> None:
        """执行态悬浮窗跟随游戏窗口位置与显隐。"""
        overlay = self.run_overlay
        if overlay is None:
            return
        overlay.set_game_rect(_game_window_rect(self.ctx))

    def _on_test_done(self, success: bool, message: str) -> None:
        """试跑结束显示结论。"""
        if self._trial:
            self._trial.finish('completed' if success else 'failed', message)
        if self._closed:
            return
        self._set_status(message, error=not success)
        log.info('贝果路线试跑结束：%s', message)

    def _clear_test_thread(self) -> None:
        """线程退出后清引用，允许再次试跑。"""
        self._trial_timer.stop()
        if self._trial:
            self._trial.finish('stopped', '试跑线程已退出')
        self.test_thread = None
        if not self._closed:
            self._publish('busy', {'trial': False, 'recording': self.recorder is not None})

    # ---------- 录制 ----------

    def _start_recording(
        self,
        name: str,
        spawn: BagelSpawnPoint,
        activate: bool,
        keycard: BagelKeycardTag | None = None,
    ) -> None:
        """开始录制；停止后保存为自定义路线。"""
        store, generation = self.store, self._generation
        recorder = BagelPointRecorder(
            self.ctx,
            name,
            spawn,
            activate=activate,
            store=store,
            is_current=lambda: self.store is store and self._generation == generation,
            keycard=keycard,
            on_point=self._on_point,
            on_undo=self._on_undo,
            on_status=self._set_status,
            on_layer=self._on_layer,
            on_position=self._on_position,
        )
        self.recorder = recorder
        with self._state_lock:
            self._recording_name = name
            self._live_points = []
            self._live_position = None
        self._publish('recording_started', {'name': name})
        self.overlay = BagelRecordOverlay()
        self.overlay.set_lines(['定位中...'])
        self.overlay.set_recording(True)
        self._overlay_timer.start()

        from .record_thread import BagelRecordThread

        self.thread = BagelRecordThread(recorder, self)
        self.thread.point_ready.connect(self._on_point)
        self.thread.undo_happened.connect(self._on_undo)
        self.thread.status_changed.connect(self._set_status)
        self.thread.layer_changed.connect(self._on_layer)
        self.thread.position_changed.connect(self._on_position)
        self.thread.angles_changed.connect(self._on_angles)
        self.thread.stats_changed.connect(self._on_stats)
        self.thread.done.connect(self._on_recording_done)
        self.thread.finished.connect(self.thread.deleteLater)
        self.thread.start()

    def _stop_recording(self) -> tuple[bool, str]:
        """请求停止录制，保存由录制线程收尾。"""
        if self.recorder is None:
            return False, '当前没有正在进行的录制'
        message = '正在停止并保存…'
        self._set_status(message)
        self.recorder.request_stop()
        return True, message

    def _on_point(self, point: BagelRoutePoint) -> None:
        """把一个点推给网页，同时画到悬浮窗上。"""
        if self._closed:
            return
        data = point.to_editor()
        with self._state_lock:
            self._live_points.append(data)
        self._publish('point_added', {'point': data})
        if self.overlay is not None:
            layer = self._layer_origins.get(point.layer)
            if layer is not None:
                self.overlay.add_point(
                    (point.x - layer[0], point.y - layer[1]), point.kind,
                )

    def _on_undo(self) -> None:
        """删掉上一个点后让网页同步移除，悬浮窗按剩余点重画。"""
        if self._closed:
            return
        with self._state_lock:
            if self._live_points:
                self._live_points.pop()
        self._publish('point_popped', {})
        if self.overlay is not None and self.recorder is not None:
            self.overlay.clear_points()
            for point in self.recorder.route.points:
                layer = self._layer_origins.get(point.layer)
                if layer is not None:
                    self.overlay.add_point(
                        (point.x - layer[0], point.y - layer[1]), point.kind,
                    )

    def _on_layer(self, layer_name: str, image_path: Path) -> None:
        """命中层变化：记下层名、让悬浮窗换底图。"""
        if self._closed:
            return
        self._shown_layer = layer_name
        if self.overlay is not None:
            self.overlay.set_layer(layer_name, image_path)
            self.overlay.clear_points()
            if self.recorder is not None:
                for point in self.recorder.route.points:
                    origin = self._layer_origins.get(point.layer)
                    if origin is not None and point.layer == layer_name:
                        self.overlay.add_point(
                            (point.x - origin[0], point.y - origin[1]), point.kind,
                        )
        log.info('贝果路线录制命中分层 %s（%s）', layer_name, image_path.name)

    def _on_position(self, local_xy: tuple[float, float] | None) -> None:
        """把当前位置推给网页与悬浮窗；层名用最近一次命中层。"""
        if self._closed:
            return
        if self.overlay is not None:
            self.overlay.set_position(local_xy)
        if local_xy is None:
            with self._state_lock:
                self._live_position = None
            self._publish('position', {'layer': None, 'local_xy': None})
            return
        pos = {'layer': self._shown_layer, 'local_xy': [round(local_xy[0], 1), round(local_xy[1], 1)]}
        with self._state_lock:
            self._live_position = pos
        self._publish('position', pos)

    def _on_angles(self, sector: float | None, marker: float | None) -> None:
        """把朝向推给悬浮窗的罗盘。"""
        if self._closed:
            return
        if self.overlay is not None:
            self.overlay.set_angles(sector, marker)

    def _on_stats(self, stats: dict[str, Any]) -> None:
        """按插件原样拼出悬浮窗的定位详情行。"""
        if self._closed or self.overlay is None:
            return
        center = stats.get('center')
        score = stats.get('score')
        layer = stats.get('layer')
        if center is None or score is None or layer is None:
            self.overlay.set_lines([
                '未找到匹配地图',
                f'定位 {stats.get("locate_ms", 0.0):.1f}ms',
            ])
            return
        sector = self.overlay.sector_angle
        marker = self.overlay.marker_angle
        self.overlay.set_lines([
            f'{layer}  ({center[0]}, {center[1]})',
            f'扇形 {_fmt_angle(sector)}  菱形 {_fmt_angle(marker)}',
            f'匹配分 {score:.3f}  {stats.get("fps", 0.0):.0f} FPS',
            f'单帧最大偏移 {stats.get("step_max", 0.0):.0f}px'
            f'/{stats.get("window_span", 0.0):.2f}s',
            f'延迟 {stats.get("total_ms", 0.0):.0f}ms'
            f'  定位 {stats.get("locate_ms", 0.0):.1f}ms'
            f'  朝向 {stats.get("angle_ms", 0.0):.1f}ms',
        ])

    def _sync_overlay(self) -> None:
        """把悬浮窗贴到游戏窗口上；游戏不在前台就隐藏。"""
        if self.overlay is None:
            return
        self.overlay.set_game_rect(_game_window_rect(self.ctx))

    def _on_recording_done(self, success: bool, message: str) -> None:
        """收尾：撤掉悬浮窗、刷新数据并通知网页选中新路线。"""
        sender = self.sender()
        if self._closed or (sender is not None and sender is not self.thread):
            return
        self._overlay_timer.stop()
        if self.overlay is not None:
            self.overlay.hide()
            self.overlay.deleteLater()
            self.overlay = None
        if self.thread is not None:
            self.thread.wait()
        self.thread = None
        saved = self.recorder.saved_route if self.recorder is not None else None
        current = self.recorder is not None and self.recorder.is_current()
        if saved and not current:
            message = f'已保存「{saved.name}」，路线配置已切换'
        self.recorder = None
        with self._state_lock:
            self._recording_name = ''
            self._live_points = []
            self._live_position = None
        self._set_status(message, error=not success)
        self._push_data()
        self._publish(
            'recording_stopped',
            {
                'select': saved.ref.to_json() if saved is not None and current else None,
                'message': message,
                'ok': success,
            },
        )
        if saved is not None:
            self.data_changed.emit()
            log.info(
                '贝果路线录制保存为「%s」（%s），%s 点',
                saved.name, saved.ref, len(saved.points),
            )
        else:
            log.info('贝果路线录制未保存：%s', message)


def acquire_route_editor(ctx: ZContext) -> BagelRouteEditor:
    """获取或创建绑定在 ``ctx`` 上的共享路线编辑器会话。

    重复点击「打开路线编辑器」或从不同设置页入口打开时，复用同一服务与会话，
    避免同时拉起多个监听端口或冲突的录制任务。

    Args:
        ctx: 运行上下文。

    Returns:
        未关闭的 ``BagelRouteEditor`` 实例。
    """
    existing = _SHARED_EDITORS.get(ctx)
    if existing is not None and not existing.is_closed:
        return existing
    editor = BagelRouteEditor(ctx)
    with suppress(TypeError):
        _SHARED_EDITORS[ctx] = editor
    return editor


def close_all_route_editors() -> None:
    """关闭全部缓存的共享编辑器会话，供测试或退出清理调用。"""
    for editor in list(_SHARED_EDITORS.values()):
        editor.close(wait_ms=None)


def _key_hints() -> list[dict[str, str]]:
    """网页按节点类型给键位提示与画布统一配色。"""
    hints = [
        {'key': key, 'kind': kind, 'label': label}
        for key, (kind, label) in POINT_KINDS.items()
    ]
    hints.append({'key': UNDO_KEY_LABEL, 'kind': '', 'label': '删上一个点'})
    return hints


def _fmt_angle(value: float | None) -> str:
    """朝向角度的显示格式，识别不出时显示 --。"""
    return '--' if value is None else f'{value:.0f}°'


def _layer_origins() -> dict[str, tuple[int, int]]:
    """读出各层的画布偏移，用于把全局坐标换算成层内坐标。"""
    try:
        from ..vision.map_locator import load_map_locators

        return {
            locator.name: locator.origin for locator in load_map_locators()
        }
    except (OSError, ValueError) as error:
        log.warning('读取分层偏移失败，悬浮窗不画点：%s', error)
        return {}


def _game_window_rect(ctx: ZContext) -> QRect | None:
    """取游戏窗口矩形；窗口不在前台时返回 None，让悬浮窗隐藏。"""
    controller = ctx.controller
    if controller is None:
        return None
    game_win = controller.game_win
    hwnd = game_win.get_hwnd()
    if hwnd is None or not is_foreground(hwnd):
        return None
    rect = game_win.win_rect
    if rect is None:
        return None
    return QRect(rect.x1, rect.y1, rect.width, rect.height)


def _keycard_arg(args: dict[str, Any]) -> BagelKeycardTag | None:
    """从命令参数取开房卡段标记；没有或为 null 表示跑刀路线。"""
    raw = args.get('keycard')
    return None if raw is None else BagelKeycardTag.from_json(raw)
