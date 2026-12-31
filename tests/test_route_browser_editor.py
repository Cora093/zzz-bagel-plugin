"""本机 HTTP + 系统默认浏览器路线编辑器的单元测试。

验证：
- 插件与编辑器完全不依赖 ``PySide6.QtWebEngine*`` / ``PySide6.QtWebChannel``。
- ``LocalWebServer`` 仅绑定 ``127.0.0.1`` 随机端口，静态白名单、令牌、Host、Origin、
  Sec-Fetch-Site 防护和 SSE 非阻塞停机均生效。
- ``BagelRouteEditor`` 通过真实 HTTP + SSE 覆盖路线增删改查、开启切换、单次/持续定位、
  录制、试跑、剪贴板、复用启动、系统浏览器打开、设置页联动与退出清理。
"""

from __future__ import annotations

import ast
import http.client
import json
import os
import queue
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch
from urllib.parse import quote

import pytest
from one_dragon.utils import os_utils
from PySide6.QtCore import (
    QObject,
    QThread,
    QUrl,
    Signal,
)
from PySide6.QtGui import QDesktopServices
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication

# 独立运行时也先导入界面，再创建 QApplication 和启动 HTTP 线程。
from bagel.gui.setting_interface import BagelSettingInterface

REPO_DIR = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_DIR / 'bagel'


@pytest.fixture(autouse=True)
def _short_server_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """只缩短本文件内 HTTP 服务的停机轮询，仍走真实监听、请求和 shutdown。"""
    from bagel.gui.local_web_server import _BagelHTTPServer

    serve = _BagelHTTPServer.serve_forever

    def serve_requests(server, poll_interval: float) -> None:
        serve(server, poll_interval=min(0.005, poll_interval))

    monkeypatch.setattr(_BagelHTTPServer, 'serve_forever', serve_requests)


@pytest.fixture(scope='module')
def qt_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(['bagel-browser-editor-test', '-platform', 'offscreen'])
    assert isinstance(app, QApplication)
    return app


@pytest.fixture
def isolated_ctx(
    empty_work_dir: Path, monkeypatch: pytest.MonkeyPatch, map_layers, route_yaml,
) -> Iterator[Any]:
    """每个用例独占插件数据和编辑器会话，仅读取已解码的底图。"""
    from bagel.gui.route_web_editor import close_all_route_editors
    from bagel.vision import map_locator

    monkeypatch.setattr(map_locator, 'load_map_locators', lambda: list(map_layers))
    ctx = Mock()
    ctx.get_plugin_data_dir.return_value = empty_work_dir / 'plugin_data' / 'bagel'
    ctx.controller = None
    try:
        yield ctx
    finally:
        close_all_route_editors()


@pytest.fixture
def guard_editor(qt_app, isolated_ctx):
    from bagel.gui.route_web_editor import BagelRouteEditor

    editor = BagelRouteEditor(isolated_ctx)
    try:
        yield editor
    finally:
        editor.close()


@pytest.mark.parametrize('switch_back', [True, False])
def test_editor_guard_queue(guard_editor, switch_back, monkeypatch):
    from bagel.config import BagelConfig

    editor = guard_editor
    a = editor.store.for_config(BagelConfig(0, 'alpha'))
    b = editor.store.for_config(BagelConfig(1, 'alpha'))
    editor.store = a
    spawn = 'janus_video_store'
    before = [store.load_catalog().active_ref(spawn) for store in (a, b)]
    pending = queue.Queue()
    monkeypatch.setattr(editor, '_dispatch_signal', Mock(emit=pending.put))
    results = []
    worker = threading.Thread(target=lambda: results.append(
        editor.execute_command('activate', {'spawn_id': spawn, 'ref': None})
    ))
    worker.start()
    call = pending.get(timeout=3)
    editor.store = b
    if switch_back:
        editor.store = a
    editor._run_dispatched(call)
    worker.join(3)
    assert not results[0]['ok'] and '配置' in results[0]['message']
    assert before == [store.load_catalog().active_ref(spawn) for store in (a, b)]


@pytest.mark.usefixtures('controls_only')
@pytest.mark.parametrize('switch', ['none', 'group', 'account', 'back', 'disabled', 'reenter'])
def test_editor_guard_recording(guard_editor, switch, monkeypatch):
    from bagel.config import BagelConfig
    from bagel.gui import record_thread, route_web_editor
    from bagel.route import route_recorder
    from bagel.route.route_model import BagelRouteRef

    editor = guard_editor
    editor.ctx.controller = Mock()
    a = editor.store.for_config(BagelConfig(0, 'alpha'))
    config = BagelConfig(1, 'alpha')
    b = editor.store.for_config(config)
    group = editor.store.for_config(BagelConfig(1, 'beta'))
    editor.store = b
    if switch == 'reenter':
        editor.ctx.run_context.get_config.return_value = config
        page = BagelSettingInterface(editor.ctx)
        page.on_interface_shown()
        page._route_editor = editor
        monkeypatch.setattr(type(editor), 'is_running', property(lambda _: True))
        editor.store = page.route_settings.manager.store
    default = BagelRouteRef('default', '录像店-默认')
    route = b.load_route(default)
    spawn = b.load_catalog().spawn(route.spawn_id)
    monkeypatch.setattr(route_web_editor, 'BagelRecordOverlay', Mock())
    monkeypatch.setattr(record_thread.BagelRecordThread, 'start', lambda self: None)
    monkeypatch.setattr(route_recorder, 'load_map_locators', lambda: [])
    monkeypatch.setattr(route_recorder, 'MultiMapLocator', Mock(return_value=Mock(locators=[])))
    monkeypatch.setattr(route_recorder, 'wait_foreground', lambda *_: True)
    editor._start_recording('账号录制', spawn, switch != 'disabled')
    recorder = editor.recorder
    monkeypatch.setattr(recorder, '_start_key_listener', lambda _: None)

    def sample(*_):
        recorder.route.points = list(route.points)
        if switch == 'group':
            editor.store = group
        if switch in ('account', 'back'):
            editor.store = a
        if switch == 'back':
            editor.store = b
        if switch == 'reenter':
            page.on_interface_shown()
            assert recorder.is_current()
        return '结束'

    monkeypatch.setattr(recorder, '_sample_loop', sample)
    recorder.run()
    published = Mock()
    monkeypatch.setattr(editor, '_publish', published)
    editor._on_recording_done(True, '结束')
    assert recorder.failure is None
    saved = recorder.saved_route.ref
    assert b.load_route(saved).name == '账号录制'
    assert a.load_catalog().active_ref(route.spawn_id) == default
    assert group.load_catalog().active_ref(route.spawn_id) == default
    expected = saved if switch in ('none', 'reenter') else default
    assert b.load_catalog().active_ref(route.spawn_id) == expected
    if switch in ('group', 'account', 'back'):
        assert published.call_args.args[1]['select'] is None


@pytest.mark.parametrize('change', ['replay', 'target', 'neighbor', 'chain', 'session', 'binding'])
def test_editor_guard_confirmation(guard_editor, change):
    from bagel.config import BagelConfig

    from .test_route_v3 import make_chain

    editor = guard_editor
    store = editor.store.for_config(BagelConfig(0, 'alpha'))
    editor.store = store
    _, _, first, last = make_chain(store)

    def request(x):
        points = [point.to_dict() for point in first.points]
        points[-1]['x'] = x
        args = {'points': points, 'route_id': first.route_id, 'edit_session': 'page'}
        _, preview = editor._cmd_save(args)
        return dict(args, confirm_impact=True, impact_token=preview['impact_token'])

    old = request(850)
    paths = {
        'target': store._route_path(first.ref),
        'neighbor': store._route_path(last.ref),
        'chain': store.chains_path,
    }
    if change == 'replay':
        assert editor._cmd_save(old)[1] is None
        assert editor._cmd_save(request(853))[1] is None
        assert store.load_route(last.ref).points[0].x == 853
    elif change == 'session':
        old['edit_session'] = 'other'
    elif change == 'binding':
        editor.store = store.for_config(BagelConfig(1, 'alpha'))
        editor.store = store
    else:
        path = paths[change]
        path.write_bytes(path.read_bytes() + b'\n')
    before = [path.read_bytes() for path in paths.values()]
    _, result = editor._cmd_save(old)
    assert result and result['needs_confirmation']
    assert before == [path.read_bytes() for path in paths.values()]


def test_editor_guard_shared_segments(guard_editor):
    from .test_route_v3 import make_chain

    store = guard_editor.store
    anchors, _, first, last = make_chain(store)
    store.save_chains(anchors, [])
    points = [point.to_dict() for point in first.points]
    points[-1]['x'] = 853
    paths = [store._route_path(first.ref), store._route_path(last.ref), store.chains_path]
    before = [path.read_bytes() for path in paths]
    _, result = guard_editor._cmd_save({
        'route_id': first.route_id, 'points': points, 'confirm_impact': False,
    })
    assert result and result['affected'][0]['ref'] == last.ref.to_dict()
    assert before == [path.read_bytes() for path in paths]


@pytest.mark.parametrize('missing', [True, False])
def test_editor_guard_broken_chain(guard_editor, missing):
    from bagel.route.route_model import BagelRouteRef
    from bagel.route.route_pack import export_pack, import_pack
    from bagel.route.route_store import BagelRouteConfigError

    from .test_route_v3 import make_chain

    store = guard_editor.store
    anchors, chain, first, last = make_chain(store)
    ref = BagelRouteRef('custom', 'chain', 'chain')
    raw = export_pack(store, [ref], pack_id='test', name='测试')
    copies = import_pack(store, raw)
    assets = store.load_assets()
    anchors = assets.anchors
    valid = assets.chains[1]
    chain = assets.chains[0]
    store.set_active_route(first.spawn_id, ref)
    path = store._route_path(last.ref)
    if missing:
        path.unlink()
    else:
        path.write_bytes(b'{')
    for catalog in (store.load_assets(), store.load_catalog()):
        assert catalog.resolve(ref) is None and catalog.chains == [valid]
        assert any('chain' in error and 'custom_b' in error for error in catalog.errors)
    with pytest.raises(BagelRouteConfigError):
        store.active_route(first.spawn_id)
    payload, warning = guard_editor._build_catalog_payload()
    assert 'chain' in warning and payload['chains'] == [valid]
    assert any(item['route_id'] == '录像店-默认' for item in payload['routes'])
    with pytest.raises(BagelRouteConfigError):
        store.save_chains(anchors, [valid], [last])
    store.save_chains(anchors, [dict(valid, name='修改有效链')])
    assert store.load_assets().chains[0]['name'] == '修改有效链'
    anchors[copies.anchor_id_map['mid']]['x'] = 859
    store.save_chains(anchors, store.load_assets().chains)
    assert store.load_route(copies.id_map[last.ref]).points[0].x == 859
    assert store.load_assets().unavailable_chains == [chain]
    assert not path.exists() if missing else path.read_bytes() == b'{'


@pytest.mark.parametrize('missing', [False, True])
def test_broken_chain_confirmation(guard_editor, missing):
    from bagel.route.route_model import BagelRouteRef

    from .test_route_v3 import make_chain

    store = guard_editor.store
    _, _, first, last = make_chain(store)
    ref = BagelRouteRef('custom', 'chain', 'chain')
    store.set_active_route(first.spawn_id, ref)
    path = store._route_path(last.ref)
    original = path.read_bytes()
    if missing:
        path.unlink()
    else:
        path.write_bytes(b'{')
    paths = [store.settings_path, store.chains_path, store._route_path(first.ref)]
    before = [p.read_bytes() for p in paths]
    points = [p.to_dict() for p in first.points]
    points[0]['x'] += 1
    args = {'route_id': first.route_id, 'points': points, 'confirm_impact': False}
    _, result = guard_editor._cmd_save(args)
    assert result and result['needs_confirmation']
    assert ref.to_dict() in [item['ref'] for item in result['affected']]
    assert [p.read_bytes() for p in paths] == before
    assert not path.exists() if missing else path.read_bytes() == b'{'
    path.write_bytes(original)
    assert store.active_route(first.spawn_id).points[0] == first.points[0]
    _, again = guard_editor._cmd_save(dict(args, confirm_impact=True, impact_token=result['impact_token']))
    assert again and again['needs_confirmation']


def test_stale_trial_rejection(guard_editor, monkeypatch):
    from bagel.gui.trial_session import TrialSession

    trial = TrialSession(Mock(), {})
    stop = Mock()
    monkeypatch.setattr(guard_editor, '_trial', trial)
    monkeypatch.setattr(guard_editor, '_stop_test', stop)
    result = guard_editor.execute_command('trial_confirm', {
        'run_id': trial.run_id, 'request_id': 'old', 'confirmed': False,
    })
    assert not result['ok'] and result['data'] == {'stale': True}
    assert trial.can_input()
    stop.assert_not_called()


def test_isolated_trial(guard_editor, monkeypatch):
    from bagel.gui.route_test_thread import BagelRouteTestThread
    from bagel.route.route_model import BagelRouteRef
    from bagel.route.route_store import BagelRouteConfigError

    from .test_route_v3 import make_chain

    store = guard_editor.store
    _, _, first, _ = make_chain(store)
    path = store._route_path(first.ref)
    data = json.loads(path.read_bytes())
    data['points'][-1]['x'] += 7
    path.write_text(json.dumps(data), encoding='utf-8')
    start = Mock()
    monkeypatch.setattr(BagelRouteTestThread, 'start', start)
    for ref in (BagelRouteRef('custom', 'chain', 'chain'), first.ref):
        assert store.load_assets().resolve(ref) is None
        result = guard_editor.execute_command('test', {'ref': ref.to_dict()})
        assert not result['ok'] and ref.route_id in result['message']
        with pytest.raises(BagelRouteConfigError):
            store.trial_route(ref)
    start.assert_not_called()


@pytest.mark.parametrize('self_loop', [True, False])
def test_isolated_cycle(guard_editor, self_loop):
    from bagel.route.route_model import BagelRouteRef
    from bagel.route.route_pack import export_pack, import_pack

    from .test_route_v3 import make_chain

    store = guard_editor.store
    _, _, first, last = make_chain(store)
    ref = BagelRouteRef('custom', 'chain', 'chain')
    default = BagelRouteRef('default', '录像店-默认')
    copies = import_pack(store, export_pack(store, [ref], pack_id='copy', name='独立链'))
    path = store._route_path(last.ref)
    data = json.loads(path.read_bytes())
    data['anchors']['end'] = 'mid' if self_loop else first.anchors['start']
    data['points'][-1]['x'] = 842 if self_loop else 822
    path.write_text(json.dumps(data), encoding='utf-8')
    for catalog in (store.load_assets(), store.load_catalog()):
        assert catalog.resolve(ref) is None and catalog.resolve(last.ref) is None
        assert bool(catalog.resolve(first.ref)) == self_loop
        assert catalog.resolve(default) and catalog.resolve(copies.id_map[ref])
        assert any('环路' in error and last.route_id in error for error in catalog.errors)
    payload, warning = guard_editor._build_catalog_payload()
    assert '环路' in warning and payload['chains'] == catalog.chains
    assert any(item['route_id'] == default.route_id for item in payload['routes'])


class _LocalConnection(http.client.HTTPConnection):
    """把小请求的头和正文一次发出，避免服务提前拒绝后客户端仍在发送正文。"""

    def endheaders(self, message_body: bytes | None = None, *, encode_chunked: bool = False) -> None:
        if message_body is None:
            super().endheaders()
            return
        # 仍由标准库编码完整请求。Windows 上分两次发送可能在读取 403 前收到连接重置。
        request = bytearray()
        with patch.object(self, 'send', request.extend):
            super().endheaders(message_body, encode_chunked=encode_chunked)
        self.send(request)


def _request(
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    host_header: str | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = _LocalConnection('127.0.0.1', port, timeout=5.0)
    try:
        req_headers = dict(headers or {})
        conn.putrequest(method, path, skip_host=host_header is not None)
        if host_header is not None:
            conn.putheader('Host', host_header)
        if body is not None and 'Content-Length' not in req_headers:
            req_headers['Content-Length'] = str(len(body))
        for key, value in req_headers.items():
            conn.putheader(key, value)
        conn.endheaders(body)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, data
    finally:
        conn.close()


def _run_http_with_qt(app: QApplication, fn: Callable[[], Any]) -> Any:
    """在工作线程执行阻塞 HTTP 调用，同时在主线程泵 Qt 事件队列。"""
    box: dict[str, Any] = {}
    def _worker() -> None:
        try:
            box['value'] = fn()
        except BaseException as exc:  # pragma: no cover - 透传测试断言异常
            box['error'] = exc

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    deadline = time.monotonic() + 10
    while worker.is_alive():
        if time.monotonic() >= deadline:
            raise TimeoutError('等待 HTTP + Qt 调度超时')
        app.processEvents()
        worker.join(timeout=0.001)
    app.processEvents()
    if 'error' in box:
        raise box['error']
    return box['value']


def _read_sse_event(resp: http.client.HTTPResponse) -> tuple[str, dict[str, Any]]:
    """从打开的 SSE 响应流里读取下一条完整事件。"""
    event_name = 'message'
    data_lines: list[str] = []
    while True:
        raw = resp.readline()
        if not raw:
            raise EOFError('SSE 连接已关闭')
        line = raw.decode('utf-8').rstrip('\r\n')
        if not line:
            if data_lines:
                return event_name, json.loads('\n'.join(data_lines))
            event_name = 'message'
            continue
        if line.startswith(':'):
            continue
        if line.startswith('event:'):
            event_name = line[len('event:'):].strip()
        elif line.startswith('data:'):
            data_lines.append(line[len('data:'):].strip())


def test_editor_close_retains_slow_worker_until_finished(
    qt_app: QApplication, isolated_ctx: Any,
) -> None:
    """真正等到线程超时，释放后由 Qt 定时器完成关闭。"""
    from bagel.gui.route_web_editor import acquire_route_editor

    waits: list[int] = []
    ready = threading.Event()
    release = threading.Event()

    class _SlowLocateThread(QThread):
        def wait(self, msecs: int | None = None) -> bool:
            if msecs is None:
                return super().wait()
            if not release.is_set():
                waits.append(msecs)
                msecs = min(msecs, 1)
            return super().wait(msecs)

        def run(self) -> None:
            ready.set()
            release.wait(timeout=10.0)

    editor = acquire_route_editor(isolated_ctx)
    worker = _SlowLocateThread(editor)
    editor.locate_thread = worker
    worker.start()
    try:
        assert ready.wait(timeout=3.0)
        assert editor.close() is False
        assert waits == [5000]  # 核对默认参数，真正的 QThread.wait 只需等到一次超时。
        assert worker.isRunning()
        assert editor.locate_thread is worker
        assert not editor.is_closed
        assert editor._quit_connected
        assert acquire_route_editor(isolated_ctx) is editor
        assert editor.close(wait_ms=0) is False
        with pytest.raises(RuntimeError):
            editor.start()
        assert not editor.execute_command('copy', {'text': '禁止关闭时执行'})['ok']

        release.set()
        assert worker.wait(3000)
        assert QSignalSpy(editor._close_timer.timeout).wait(3000)
        assert editor.is_closed
        assert not worker.isRunning()
        assert editor.locate_thread is None
        assert not editor._quit_connected
        assert not editor._close_timer.isActive()
        assert editor.close() is True
        assert acquire_route_editor(isolated_ctx) is not editor
    finally:
        release.set()
        worker.wait()
        editor.close(wait_ms=None)


def test_app_quit_finishes_pending_close_without_event_loop(
    qt_app: QApplication, isolated_ctx: Any,
) -> None:
    """退出事件循环前同步等完超时遗留的线程，不依赖后续定时器回调。"""
    from bagel.gui.route_web_editor import acquire_route_editor

    release = threading.Event()

    class _PendingLocateThread(QThread):
        def run(self) -> None:
            release.wait(timeout=10.0)

        def wait(self, *args) -> bool:
            # 仅在退出钩子开始同步等待后放行，不依赖定时器和线程调度的先后。
            if not args:
                release.set()
            return super().wait(*args)

    editor = acquire_route_editor(isolated_ctx)
    worker = _PendingLocateThread(editor)
    editor.locate_thread = worker
    worker.start()
    try:
        assert editor.close(wait_ms=0) is False
        editor._on_app_about_to_quit()
        assert release.is_set()
        assert not worker.isRunning()
        assert editor.is_closed
        assert editor.locate_thread is None
        assert not editor._quit_connected
    finally:
        release.set()
        worker.wait()
        editor.close(wait_ms=None)


@pytest.mark.parametrize('event_name', ['point_added', 'point_popped'])
def test_sse_reconnect_filters_snapshot_events_during_concurrent_publish(event_name: str) -> None:
    """重连时快照已包含的增删点不重放，并发发布的后续事件仍按序送达。"""
    from bagel.gui.local_web_server import LocalWebServer

    points = [{'x': index, 'y': index} for index in range(3)]
    snapshot_entered = threading.Event()
    publisher_ready = threading.Event()

    def _state() -> dict[str, Any]:
        if event_name == 'point_added':
            point = {'x': len(points), 'y': len(points)}
            points.append(point)
            server.publish(event_name, point)
        else:
            points.pop()
            server.publish(event_name, {})
        snapshot_entered.set()
        assert publisher_ready.wait(timeout=2.0)
        return {'live_points': list(points)}

    server = LocalWebServer(plugin_dir=PLUGIN_DIR, state_provider=_state)
    try:
        for attempt in range(3):
            snapshot_entered.clear()
            publisher_ready.clear()

            def _publish_after_snapshot(current_attempt: int) -> None:
                if snapshot_entered.wait(timeout=2.0):
                    publisher_ready.set()
                    server.publish('status', {'attempt': current_attempt})

            publisher = threading.Thread(target=_publish_after_snapshot, args=(attempt,))
            publisher.start()
            conn = http.client.HTTPConnection('127.0.0.1', server.port, timeout=3.0)
            try:
                conn.request('GET', f'/api/events?token={server.token}')
                response = conn.getresponse()
                assert response.status == 200
                assert _read_sse_event(response) == ('state', {'live_points': points})
                assert _read_sse_event(response) == ('status', {'attempt': attempt})
                server.publish('point_added', {'x': 100, 'y': 100})
                assert _read_sse_event(response) == ('point_added', {'x': 100, 'y': 100})
            finally:
                conn.close()
                publisher.join(timeout=3.0)
                assert not publisher.is_alive()
    finally:
        server.close()


def test_editor_sse_snapshot_runs_on_qt_thread(
    qt_app: QApplication, isolated_ctx: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP 请求线程不读取录制状态，首次连接和重连均在 Qt 主线程建立快照。"""
    from bagel.gui.route_web_editor import acquire_route_editor

    editor = acquire_route_editor(isolated_ctx)
    snapshot_threads: list[QThread] = []

    def _state() -> dict[str, Any]:
        snapshot_threads.append(QThread.currentThread())
        return {'live_points': []}

    monkeypatch.setattr(editor, 'get_state_snapshot', _state)
    editor.start()
    server = editor._web_server
    assert server is not None
    try:
        for _attempt in range(2):
            conn = http.client.HTTPConnection('127.0.0.1', server.port, timeout=3.0)
            try:
                conn.request('GET', f'/api/events?token={server.token}')
                response = _run_http_with_qt(qt_app, conn.getresponse)
                assert response.status == 200
                assert _read_sse_event(response) == ('state', {'live_points': []})
            finally:
                conn.close()
        assert snapshot_threads == [qt_app.thread(), qt_app.thread()]
    finally:
        editor.close(wait_ms=None)


@pytest.mark.parametrize('initial', ['light', 'dark'])
def test_editor_follows_effective_theme(
    qt_app: QApplication, isolated_ctx: Any, monkeypatch: pytest.MonkeyPatch, initial: str,
) -> None:
    """首屏、快照和增量事件使用相同亮暗值，自动模式只推送实际变化。"""
    from qfluentwidgets.common import config

    from bagel.gui import route_web_editor

    settings = config.QConfig()
    settings.theme = config.Theme(initial.title())
    monkeypatch.setattr(config, 'qconfig', settings)
    monkeypatch.setattr(route_web_editor, 'qconfig', settings)
    editor = route_web_editor.acquire_route_editor(isolated_ctx)
    editor.start()
    server = editor._web_server
    assert server is not None

    def check_page(theme: str) -> None:
        status, _, page = _request(server.port, 'GET', f'/?token={server.token}')
        assert status == 200
        assert f'data-theme="{theme}"'.encode() in page.split(b'<head>')[0]
        status, _, data = _request(server.port, 'GET', f'/api/state?token={server.token}')
        assert status == 200
        assert json.loads(data)['theme'] == theme

    check_page(initial)
    subscription = server.subscribe_events()
    assert subscription is not None
    events, snapshot, _ = subscription
    assert json.loads(snapshot.split('data: ')[1])['theme'] == initial
    other = 'light' if initial == 'dark' else 'dark'
    for effective in (initial, other, other, initial):
        with patch.object(config.darkdetect, 'theme', return_value=effective.title()):
            settings.theme = config.Theme.AUTO
        settings.themeChanged.emit(config.Theme.AUTO)
    for expected in (other, initial):
        _, frame = events.get_nowait()
        assert 'event: theme\n' in frame
        assert json.loads(frame.split('data: ')[1]) == {'theme': expected}
    assert events.empty()

    # 后台线程发出的变化要等 Qt 事件循环处理后才广播。
    settings.theme = config.Theme(other.title())
    worker = threading.Thread(target=settings.themeChanged.emit, args=(settings.theme,))
    worker.start()
    worker.join(timeout=2)
    assert not worker.is_alive()
    assert events.empty()
    qt_app.processEvents()
    _, frame = events.get_nowait()
    assert json.loads(frame.split('data: ')[1]) == {'theme': other}
    check_page(other)
    assert editor._theme_connection
    assert editor.close()
    assert not editor._theme_connection
    settings.themeChanged.emit(config.Theme.AUTO)


def test_no_qtwebengine_or_webchannel_imports() -> None:
    """检查直接导入和网页引用，插件的实际导入由 test_modules_importable 覆盖。"""
    forbidden_modules = (
        'PySide6.QtWebEngineCore',
        'PySide6.QtWebEngineWidgets',
        'PySide6.QtWebChannel',
    )
    offenders: list[str] = []
    for py_file in sorted(PLUGIN_DIR.rglob('*.py')):
        source = py_file.read_text(encoding='utf-8')
        if 'QtWeb' not in source:
            continue
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if any(alias.name.startswith(mod) for mod in forbidden_modules):
                        offenders.append(f'{py_file.name}: import {alias.name}')
            elif isinstance(node, ast.ImportFrom) and node.module:
                if any(
                    name.startswith(forbidden_modules)
                    for name in (node.module, *(f'{node.module}.{alias.name}' for alias in node.names))
                ):
                    offenders.append(f'{py_file.name}: from {node.module}')
    assert offenders == []

    html = (PLUGIN_DIR / 'web' / 'index.html').read_text(encoding='utf-8')
    assert 'qwebchannel.js' not in html
    assert 'QWebChannel' not in html
    assert 'bagelBridge' not in html


def test_local_web_server_static_and_allowlist() -> None:
    """首页与白名单地图资源可读取，越界与非白名单路径一律返回 404。"""
    from bagel.gui.local_web_server import LocalWebServer

    server = LocalWebServer(PLUGIN_DIR)
    try:
        assert server.host == '127.0.0.1'
        assert server.port > 0
        assert server.index_url == f'http://127.0.0.1:{server.port}/?token={server.token}'

        status, headers, body = _request(server.port, 'GET', f'/?token={server.token}')
        assert status == 200
        assert headers['content-type'].startswith('text/html')
        assert headers['cache-control'] == 'no-store'
        assert headers['x-content-type-options'] == 'nosniff'
        assert headers['cross-origin-resource-policy'] == 'same-origin'
        assert headers['referrer-policy'] == 'no-referrer'
        assert '贝果路线编辑器' in body.decode('utf-8')
        assert b'type="module" src="/web/js/main.js"' in body
        for url, mime in [('/web/js/main.js', 'text/javascript'), ('/web/css/editor.css', 'text/css')]:
            status, headers, body = _request(server.port, 'GET', url)
            assert status == 200 and body
            assert headers['content-type'] == f'{mime}; charset=utf-8'

        status, headers, body = _request(
            server.port, 'GET', '/assets/game_data/map_locator/layers.json',
        )
        assert status == 200
        assert headers['content-type'].startswith('application/json')
        layers_json = json.loads(body.decode('utf-8'))
        assert isinstance(layers_json.get('layers'), list) and layers_json['layers']

        first_image = layers_json['layers'][0]['image']
        status, headers, img_bytes = _request(
            server.port, 'GET', f'/assets/game_data/map_locator/{quote(first_image)}',
        )
        assert status == 200
        assert len(img_bytes) > 0

        for blocked in (
            '/web/js/../../config.py',
            '/web/js/%2e%2e/%2e%2e/config.py',
            '/web/css/..%5c..%5cconfig.py',
            '/assets/game_data/bagel/layers/../keycard_rooms.yml',
            '/const.py',
            '/bagel/const.py',
            '/assets/cover.webp',
            '/../README.md',
            '/%2e%2e/README.md',
            '/assets/game_data/map_locator/../../const.py',
            '/assets/game_data/map_locator/..\\const.py',
        ):
            code, _, _ = _request(server.port, 'GET', blocked)
            assert code == 404, blocked
    finally:
        server.close()
        server.close()  # 重复关闭不抛异常
    assert server.is_closed


def test_disconnect_only_closes_matching_stream(tmp_path: Path) -> None:
    from bagel.gui.local_web_server import LocalWebServer

    layers = tmp_path / 'assets/game_data/bagel/layers'
    layers.mkdir(parents=True)
    (layers / 'icons.svg').write_text('<svg/>')
    server = LocalWebServer(tmp_path)
    conn = http.client.HTTPConnection(server.host, server.port, timeout=3)
    try:
        status, headers, _ = _request(server.port, 'GET', '/assets/game_data/bagel/layers/icons.svg')
        assert status == 200 and headers['content-type'] == 'image/svg+xml; charset=utf-8'
        conn.request('GET', f'/api/events?client=one&token={server.token}')
        response = conn.getresponse()
        _read_sse_event(response)
        path = '/api/client/disconnect?client=one'
        assert _request(server.port, 'POST', path)[0] == 403
        assert _request(server.port, 'POST', f'/api/client/disconnect?client=two&token={server.token}')[0] == 200
        assert len(server._subscribers) == 1
        assert _request(server.port, 'POST', f'{path}&token={server.token}')[0] == 200
        assert not server._subscribers and not response.read()
    finally:
        conn.close()
        server.close()


def test_local_web_server_security_guards() -> None:
    """令牌校验、跨源 Origin、Sec-Fetch-Site、伪造 Host、预检与非法请求体均被拦截。"""
    from bagel.gui.local_web_server import TOKEN_HEADER, LocalWebServer

    seen: list[tuple[str, dict[str, Any]]] = []

    def _handler(cmd: str, args: dict[str, Any]) -> dict[str, Any]:
        seen.append((cmd, args))
        return {'ok': True, 'message': 'ok', 'data': {'cmd': cmd}}

    server = LocalWebServer(
        PLUGIN_DIR,
        state_provider=lambda: {'status': '就绪', 'routes': []},
        command_handler=_handler,
        token='secret-session-token',
    )
    try:
        # 缺令牌 / 错令牌 -> 403
        assert _request(server.port, 'GET', '/api/state')[0] == 403
        assert _request(server.port, 'GET', '/api/state?token=wrong')[0] == 403
        assert _request(server.port, 'GET', '/api/events')[0] == 403
        assert _request(server.port, 'POST', '/api/routes', body=b'{}')[0] == 403
        assert _request(
            server.port, 'POST', '/api/routes', body=b'{}',
            headers={TOKEN_HEADER: 'wrong'},
        )[0] == 403

        # 正确令牌（请求头 / 查询参数）-> 200
        code, _, data = _request(
            server.port, 'GET', '/api/state', headers={TOKEN_HEADER: server.token},
        )
        assert code == 200 and json.loads(data)['status'] == '就绪'
        code, _, _ = _request(server.port, 'GET', f'/api/state?token={server.token}')
        assert code == 200

        # 跨源 Origin / 不同本机端口 / cross-site 即使带正确令牌也拒绝
        for bad_headers in (
            {TOKEN_HEADER: server.token, 'Origin': 'https://evil.example'},
            {TOKEN_HEADER: server.token, 'Origin': 'http://127.0.0.1:9999'},
            {TOKEN_HEADER: server.token, 'Origin': 'null'},
            {TOKEN_HEADER: server.token, 'Sec-Fetch-Site': 'cross-site'},
            {TOKEN_HEADER: server.token, 'Sec-Fetch-Site': 'same-site'},
        ):
            assert _request(
                server.port, 'POST', '/api/routes', body=b'{}', headers=bad_headers,
            )[0] == 403, bad_headers

        # 同源 Origin + same-origin 放行
        code, _, data = _request(
            server.port, 'POST', '/api/routes',
            body=json.dumps({'name': '测试'}).encode('utf-8'),
            headers={
                TOKEN_HEADER: server.token,
                'Origin': server.base_url,
                'Sec-Fetch-Site': 'same-origin',
            },
        )
        assert code == 200 and json.loads(data)['ok'] is True
        assert seen == [('create', {'name': '测试'})]

        # 伪造 Host（DNS 重绑定）对静态页和 API 均拒绝
        assert _request(
            server.port, 'GET', '/', host_header=f'evil.example:{server.port}',
        )[0] == 403
        assert _request(
            server.port, 'GET', f'/api/state?token={server.token}',
            host_header=f'evil.example:{server.port}',
        )[0] == 403

        # OPTIONS 预检拒绝且不带 CORS 头
        code, headers, _ = _request(
            server.port, 'OPTIONS', '/api/routes',
            headers={'Origin': 'https://evil.example'},
        )
        assert code == 403
        assert 'access-control-allow-origin' not in headers

        # 非法 JSON / 非对象 JSON -> 400，未知接口 -> 404
        assert _request(
            server.port, 'POST', '/api/routes', body=b'{bad',
            headers={TOKEN_HEADER: server.token},
        )[0] == 400
        assert _request(
            server.port, 'POST', '/api/routes', body=b'[1,2]',
            headers={TOKEN_HEADER: server.token},
        )[0] == 400
        assert _request(
            server.port, 'POST', '/api/not-exists', body=b'{}',
            headers={TOKEN_HEADER: server.token},
        )[0] == 404
        assert _request(
            server.port, 'GET', '/api/not-exists',
            headers={TOKEN_HEADER: server.token},
        )[0] == 404
    finally:
        server.close()


def test_local_web_server_sse_and_non_hanging_shutdown() -> None:
    """SSE 连接立即收到初始 state、实时收到 publish 推送，且有活跃连接时关服不卡死。"""
    from bagel.gui.local_web_server import LocalWebServer

    server = LocalWebServer(
        PLUGIN_DIR,
        state_provider=lambda: {'status': '准备就绪', 'routes': []},
    )
    conn = http.client.HTTPConnection('127.0.0.1', server.port, timeout=3.0)
    try:
        conn.request('GET', f'/api/events?token={server.token}')
        resp = conn.getresponse()
        assert resp.status == 200
        assert resp.getheader('Content-Type', '').startswith('text/event-stream')

        event_name, payload = _read_sse_event(resp)
        assert event_name == 'state'
        assert payload['status'] == '准备就绪'

        server.publish('status', {'message': '定位完成'})
        event_name, payload = _read_sse_event(resp)
        assert event_name == 'status'
        assert payload == {'message': '定位完成'}

        server.close()
        assert server.is_closed and not server._thread.is_alive()

        event_name, payload = _read_sse_event(resp)
        assert event_name == 'server_closing'
        assert '关闭' in payload['message']
    finally:
        conn.close()
        server.close()


def test_editor_http_route_crud_and_sse(qt_app: QApplication, isolated_ctx: Any) -> None:
    """通过真实 HTTP + SSE 走通创建、保存、只读保护、改名、复制、开启、开房卡切换、删除与剪贴板。"""
    from bagel.gui.local_web_server import TOKEN_HEADER
    from bagel.gui.route_web_editor import BagelRouteEditor

    editor = BagelRouteEditor(isolated_ctx)
    changed_count = 0

    def _on_changed() -> None:
        nonlocal changed_count
        changed_count += 1

    editor.data_changed.connect(_on_changed)
    try:
        editor.start()
        assert editor._web_server is not None
        port = editor._web_server.port
        token = editor._web_server.token
        auth = {TOKEN_HEADER: token, 'Content-Type': 'application/json'}

        # GET /api/state 返回完整目录与打点键位提示
        code, _, raw = _run_http_with_qt(
            qt_app, lambda: _request(port, 'GET', '/api/state', headers={TOKEN_HEADER: token}),
        )
        assert code == 200
        state = json.loads(raw)
        assert state['ok'] is True
        assert state['spawns'] and state['routes'] and state['key_hints']
        spawn = state['spawns'][0]
        default_route = next(r for r in state['routes'] if r['source'] == 'default')

        # 打开 SSE 订阅并用后台线程持续消费，避免大目录多次广播填满回环缓冲区
        sse_conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3.0)
        sse_conn.request('GET', f'/api/events?token={token}')
        sse_resp = _run_http_with_qt(qt_app, sse_conn.getresponse)
        assert sse_resp.status == 200
        init_event, init_data = _read_sse_event(sse_resp)
        assert init_event == 'state' and init_data['spawns']
        seen_events: list[str] = []

        def _drain_sse() -> None:
            while True:
                try:
                    ev_name, _ = _read_sse_event(sse_resp)
                    seen_events.append(ev_name)
                except (EOFError, OSError):
                    return

        sse_reader = threading.Thread(target=_drain_sse, daemon=True)
        sse_reader.start()

        def _post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
            status, _, data = _run_http_with_qt(
                qt_app,
                lambda: _request(
                    port, 'POST', path,
                    body=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                    headers=auth,
                ),
            )
            assert status == 200
            return json.loads(data)

        # 新增自定义路线
        created = _post('/api/routes', {
            'name': '浏览器测试路线',
            'spawn_id': spawn['spawn_id'],
            'activate': False,
            'keycard': None,
        })
        assert created['ok'] is True
        route_ref = created['data']
        assert route_ref['source'] == 'custom'
        assert any(r['route_id'] == route_ref['route_id'] for r in created['snapshot']['routes'])

        # 保存节点
        saved_points = [
            {'x': spawn['x'], 'y': spawn['y'], 'layer': spawn['layer'], 'kind': 'beacon'},
            {'x': spawn['x'] + 20, 'y': spawn['y'] + 10, 'layer': spawn['layer'], 'kind': 'box'},
        ]
        save_res = _post('/api/routes/save', {
            'route_id': route_ref['route_id'],
            'points': saved_points,
        })
        assert save_res['ok'] is True
        saved_route = next(
            r for r in save_res['snapshot']['routes'] if r['route_id'] == route_ref['route_id']
        )
        assert len(saved_route['points']) == 2

        # 默认路线只读保护仍生效
        readonly_res = _post('/api/routes/save', {
            'route_id': default_route['route_id'],
            'points': default_route['points'],
        })
        assert readonly_res['ok'] is False

        # 改名
        rename_res = _post('/api/routes/rename', {
            'route_id': route_ref['route_id'],
            'name': '浏览器测试路线-新名',
        })
        assert rename_res['ok'] is True
        assert any(r['name'] == '浏览器测试路线-新名' for r in rename_res['snapshot']['routes'])

        # 复制
        copy_res = _post('/api/routes/copy', {
            'ref': route_ref,
            'name': '浏览器测试路线-副本',
        })
        assert copy_res['ok'] is True
        copy_ref = copy_res['data']
        assert copy_ref['route_id'] != route_ref['route_id']

        # 开启与关闭跑刀路线
        act_res = _post('/api/routes/activate', {
            'spawn_id': spawn['spawn_id'],
            'ref': route_ref,
        })
        assert act_res['ok'] is True
        assert next(
            r for r in act_res['snapshot']['routes'] if r['route_id'] == route_ref['route_id']
        )['active'] is True
        off_res = _post('/api/routes/activate', {
            'spawn_id': spawn['spawn_id'],
            'ref': None,
        })
        assert off_res['ok'] is True

        # 开房卡房间段开关
        room_seg = next(
            r for r in state['routes']
            if r.get('keycard') and r['keycard'].get('segment') == 'room'
        )
        kc_off = _post('/api/routes/activate-keycard', {
            'room_id': room_seg['keycard']['room'],
            'spawn_id': None,
            'ref': None,
        })
        assert kc_off['ok'] is True
        kc_on = _post('/api/routes/activate-keycard', {
            'room_id': room_seg['keycard']['room'],
            'spawn_id': None,
            'ref': {'source': room_seg['source'], 'route_id': room_seg['route_id']},
        })
        assert kc_on['ok'] is True

        # 删除两条测试自定义路线
        assert _post('/api/routes/delete', {'route_id': route_ref['route_id']})['ok'] is True
        del_copy = _post('/api/routes/delete', {'route_id': copy_ref['route_id']})
        assert del_copy['ok'] is True
        assert not any(r['route_id'] == copy_ref['route_id'] for r in del_copy['snapshot']['routes'])

        # 剪贴板接口
        clip = _post('/api/clipboard', {'text': '(100, 200) 雅努斯幻境/Layer01'})
        assert clip['ok'] is True
        assert qt_app.clipboard().text() == '(100, 200) 雅努斯幻境/Layer01'

        # data_changed 信号已触发，且 SSE 收到了实时 data 推送
        assert changed_count >= 7
        editor.close()
        sse_reader.join(timeout=2.0)
        assert 'data' in seen_events
        assert 'server_closing' in seen_events
        sse_conn.close()
    finally:
        editor.close()


def test_editor_asset_services(qt_app, isolated_ctx):
    from urllib.parse import quote

    from bagel.gui.local_web_server import TOKEN_HEADER
    from bagel.gui.route_web_editor import BagelRouteEditor

    editor = BagelRouteEditor(isolated_ctx)
    editor.start()
    server = editor._web_server
    headers = {TOKEN_HEADER: server.token, 'Content-Type': 'application/json'}

    def request(path, payload=None):
        body = json.dumps(payload).encode() if payload is not None else None
        method = 'GET' if body is None else 'POST'
        status, _, raw = _run_http_with_qt(
            qt_app, lambda: _request(server.port, method, '/api/' + path, body=body, headers=headers),
        )
        assert status == 200
        return json.loads(raw)

    def post(path, payload):
        response = request(path, payload)
        assert response['ok'], response['message']
        return response['data']

    try:
        assert request('trial/status')['data']['phase'] == 'idle'
        points = request('map-markers?map=' + quote('雅努斯幻境'))['data']
        assert len(points['markers']) == 255 and len(points['spawns']) == 18
        assert sum(p['kind'] == 'crates' for p in points['markers']) == 78
        assert len(points['default_kinds']) == 7
        assert [len(group['kinds']) for group in points['groups']] == [7, 4]
        assert not request('map-markers?map=unknown')['ok']
        state = request('state')
        source = next(r for r in state['routes'] if r['route_id'] == '录像店-默认')
        create = {'name': '自定起点', 'map_id': source['map_id'], 'role': 'segment'}
        assert post('routes', create)['points'] == []
        saved = post('routes', dict(create, points=source['points'][:3]))
        assert saved['ref']['source'] == 'custom'
        result = post('routes/extract-segment', {
            'ref': source['ref'], 'start_idx': 1, 'end_idx': 3, 'name': '截取', 'link': True,
        })
        chain = request('state')['chains'][0]
        assert post('routes/impact', {'ref': result['ref']})[0]['ref'] == result['chain']
        segment = next(r for r in request('state')['routes'] if r['ref'] == result['ref'])
        segment['points'][1]['note'] = '联动测试'
        save = {'route_id': segment['route_id'], 'points': segment['points']}
        first = request('routes/save', save)
        assert first['ok'] and first['data']['needs_confirmation']
        token = first['data']['impact_token']
        assert token
        before = next(r for r in request('state')['routes'] if r['ref'] == result['ref'])
        assert before['points'][1].get('note') != '联动测试'
        forged = request('routes/save', dict(save, confirm_impact=True))
        assert forged['ok'] and forged['data']['needs_confirmation']
        wrong = request('routes/save', dict(save, confirm_impact=True, impact_token='bad'))
        assert wrong['ok'] and wrong['data']['needs_confirmation']
        still = next(r for r in request('state')['routes'] if r['ref'] == result['ref'])
        assert still['points'][1].get('note') != '联动测试'
        post('routes/save', dict(save, confirm_impact=True, impact_token=token))
        after = next(r for r in request('state')['routes'] if r['ref'] == result['chain'])
        assert after['points'][2]['note'] == '联动测试'
        edit = {'name': '分段路线', 'ref': result['chain'], 'segments': chain['segments']}
        assert post('chains/save', edit) == result['chain']
        assert not request('chains/save', dict(edit, segments=chain['segments'][1:]))['ok']
        pack = post('packs/export', {'refs': [result['chain']], 'pack_id': 'demo', 'name': '示例'})
        assert pack['filename'] == 'demo.bagelpack.json'
        raw = {'raw': pack['raw']}
        assert post('packs/preview', raw)['conflicts']
        assert post('packs/import', raw)['needs_choice']
        assert len(request('state')['chains']) == 1
        assert len(post('packs/import', dict(raw, conflict='rename'))['imported']) == 4
        delete = {'route_id': result['ref']['id']}
        assert not request('routes/delete', delete)['ok']
        post('chains/detach', {'ref': result['chain'], 'segment': result['ref']})
        post('routes/delete', delete)
    finally:
        editor.close()


def test_janus_locate_excludes_blackwater(qt_app, isolated_ctx, monkeypatch):
    from bagel.gui import locate_thread

    janus = Mock(map_id='雅努斯幻境')
    janus.name = '雅努斯幻境/Custom'
    blackwater = Mock(map_id='黑水基地')
    isolated_ctx.controller = Mock()
    monkeypatch.setattr(locate_thread, '_game_target', lambda ctx: (1, None))
    monkeypatch.setattr(locate_thread, 'wait_foreground', lambda *args: True)
    load = Mock(side_effect=lambda map_id=None: [janus] if map_id == janus.map_id else [blackwater, janus])
    monkeypatch.setattr(locate_thread, 'load_map_locators', load)
    search = Mock()
    search.locate.return_value = (janus, 0.95, (34, 56))
    factory = Mock(return_value=search)
    monkeypatch.setattr(locate_thread, 'MultiMapLocator', factory)
    worker = locate_thread.BagelLocateThread(isolated_ctx)
    worker.map_id = janus.map_id
    worker._crop = Mock(return_value=object())
    done = Mock()
    worker.done.connect(done)
    worker._locate_once()
    load.assert_called_once_with(map_id=janus.map_id)
    factory.assert_called_once_with([janus])
    search.lock_map.assert_called_once_with(janus.map_id)
    assert done.call_args.args[2] == janus.name


def test_late_locate_result_cannot_publish_success(qt_app: QApplication, isolated_ctx: Any) -> None:
    """超时已结束请求，迟到的定位回调不能再广播成功。"""
    from bagel.gui.route_web_editor import BagelRouteEditor, _PendingCall

    editor = BagelRouteEditor(isolated_ctx)
    try:
        call = _PendingCall('locate', {})
        editor._locate_call = call
        timeout = {'ok': False, 'message': '命令执行超时，请重试', 'data': None}
        assert call.finish(timeout)
        with patch.object(editor, '_set_status') as status:
            editor._on_locate_done(True, '定位成功', '雅努斯幻境/Layer01', (123, 456))
            status.assert_not_called()
        assert editor._locate_call is None
        assert call.wait(0) == timeout
    finally:
        editor.close()


def test_editor_can_repair_active_route_with_foreign_point(qt_app: QApplication, isolated_ctx: Any) -> None:
    """升级前已开启的跨图路线仍随编辑器目录下发，修正后可继续使用。"""
    from bagel.gui.route_web_editor import BagelRouteEditor

    editor = BagelRouteEditor(isolated_ctx)
    try:
        store = editor.store
        spawn = store.load_spawns()[0]
        route = store.create_custom_route('旧路线', spawn.spawn_id, activate=True)
        data = route.to_dict()
        data['points'].append(dict(data['points'][0], layer='其他地图/分层'))
        path = store.custom_dir / f'{route.route_id}.route.json'
        path.write_text(json.dumps(data), encoding='utf-8')

        snapshot = editor.get_state_snapshot()
        saved = next(r for r in snapshot['routes'] if r['route_id'] == route.route_id)
        assert saved['points'] == [dict(route.points[0].to_editor(), layer=point['layer']) for point in data['points']]
        binding = next(s for s in snapshot['spawns'] if s['spawn_id'] == spawn.spawn_id)
        assert '第 2 点' in binding['problem']
        store.save_custom_route(route.route_id, route.points)
        assert store.active_route(spawn.spawn_id).points == route.points
    finally:
        editor.close()


def test_editor_locate_track_record_and_trial_flows(
    qt_app: QApplication, isolated_ctx: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证单次定位、持续定位、录制与试跑接口的实时 SSE 推送与互斥保护。"""
    from bagel.gui import (
        locate_thread,
        record_thread,
        route_test_thread,
        route_web_editor,
    )
    from bagel.gui.local_web_server import TOKEN_HEADER
    from bagel.route.route_model import BEACON, BagelRoutePoint

    class _FakeLocateThread(QThread):
        status_changed = Signal(str)
        done = Signal(bool, str, str, object)

        def __init__(self, ctx: Any, parent: QObject | None = None) -> None:
            super().__init__(parent)
            self._running = False

        def isRunning(self) -> bool:  # noqa: N802
            return self._running

        def start(self) -> None:  # type: ignore[override]
            self._running = True
            self.status_changed.emit('正在切到游戏定位')
            self.done.emit(True, '命中', '雅努斯幻境/Layer01', (123.4, 456.6))
            self._running = False
            self.finished.emit()

    class _FakeTrackThread(QThread):
        status_changed = Signal(str)
        position_changed = Signal(str, object)
        done = Signal(bool, str)

        def __init__(self, ctx: Any, parent: QObject | None = None) -> None:
            super().__init__(parent)
            self._running = False
            self.stop_called = False

        def isRunning(self) -> bool:  # noqa: N802
            return self._running

        def start(self) -> None:  # type: ignore[override]
            self._running = True
            self.position_changed.emit('雅努斯幻境/Layer01', (321.2, 654.8))

        def stop(self) -> None:
            self.stop_called = True
            self._running = False
            self.done.emit(True, '定位已停止')
            self.finished.emit()

    class _FakeOverlay:
        sector_angle: float | None = None
        marker_angle: float | None = None

        def set_lines(self, lines: list[str]) -> None:
            pass

        def set_recording(self, active: bool) -> None:
            pass

        def add_point(self, xy: tuple[int, int], kind: str) -> None:
            pass

        def clear_points(self) -> None:
            pass

        def set_layer(self, name: str, path: Path) -> None:
            pass

        def set_position(self, xy: Any) -> None:
            pass

        def set_angles(self, s: Any, m: Any) -> None:
            pass

        def set_game_rect(self, rect: Any) -> None:
            pass

        def hide(self) -> None:
            pass

        def close(self) -> None:
            pass

        def deleteLater(self) -> None:  # noqa: N802
            pass

    class _FakeRecordThread(QThread):
        point_ready = Signal(object)
        undo_happened = Signal()
        status_changed = Signal(str)
        layer_changed = Signal(str, object)
        position_changed = Signal(object)
        angles_changed = Signal(object, object)
        stats_changed = Signal(object)
        done = Signal(bool, str)

        def __init__(self, recorder: Any, parent: QObject | None = None) -> None:
            super().__init__(parent)
            self.recorder = recorder
            self._running = False
            self._orig_request_stop = recorder.request_stop
            recorder.request_stop = self._on_request_stop

        def isRunning(self) -> bool:  # noqa: N802
            return self._running

        def wait(self, msecs: int = 0) -> bool:  # type: ignore[override]
            return True

        def start(self) -> None:  # type: ignore[override]
            self._running = True
            pt = BagelRoutePoint(100, 200, '雅努斯幻境/Layer01', BEACON)
            self.recorder.route.points.append(pt)
            self.point_ready.emit(pt)
            self.position_changed.emit((12.3, 45.6))

        def _on_request_stop(self) -> None:
            self._orig_request_stop()
            self._running = False
            self.done.emit(True, '录制已停止，未生成路线文件')
            self.finished.emit()

    class _FakeTestThread(QThread):
        status_changed = Signal(str)
        overlay_state = Signal(object)
        done = Signal(bool, str)

        def __init__(self, ctx: Any, route_ref: Any, parent: QObject | None = None) -> None:
            super().__init__(parent)
            self._running = False

        def isRunning(self) -> bool:  # noqa: N802
            return self._running

        def start(self) -> None:  # type: ignore[override]
            self._running = True
            self.status_changed.emit('试跑中')

        def stop(self) -> None:
            self._running = False
            self.done.emit(False, '已手动停止试跑')
            self.finished.emit()

    monkeypatch.setattr(locate_thread, 'BagelLocateThread', _FakeLocateThread)
    monkeypatch.setattr(locate_thread, 'BagelTrackThread', _FakeTrackThread)
    monkeypatch.setattr(record_thread, 'BagelRecordThread', _FakeRecordThread)
    monkeypatch.setattr(route_test_thread, 'BagelRouteTestThread', _FakeTestThread)
    monkeypatch.setattr(route_web_editor, 'BagelRecordOverlay', _FakeOverlay)

    editor = route_web_editor.BagelRouteEditor(isolated_ctx)
    try:
        editor.start()
        assert editor._web_server is not None
        port = editor._web_server.port
        token = editor._web_server.token
        auth = {TOKEN_HEADER: token, 'Content-Type': 'application/json'}

        sse_conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3.0)
        sse_conn.request('GET', f'/api/events?token={token}')
        sse_resp = _run_http_with_qt(qt_app, sse_conn.getresponse)
        init_event, init_state = _read_sse_event(sse_resp)
        assert init_event == 'state'
        spawn = init_state['spawns'][0]
        sample_route = init_state['routes'][0]
        events: list[str] = []

        def _drain_sse() -> None:
            while True:
                try:
                    ev_name, _ = _read_sse_event(sse_resp)
                    events.append(ev_name)
                except (EOFError, OSError):
                    return

        sse_reader = threading.Thread(target=_drain_sse, daemon=True)
        sse_reader.start()

        def _post(path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
            status, _, data = _run_http_with_qt(
                qt_app,
                lambda: _request(
                    port, 'POST', path,
                    body=json.dumps(payload or {}, ensure_ascii=False).encode('utf-8'),
                    headers=auth,
                ),
            )
            assert status == 200
            return json.loads(data)

        # 1. 单次定位
        assert not _post('/api/locate')['ok']
        loc = _post('/api/locate', {'map_id': '雅努斯幻境'})
        assert loc['ok'] is True
        assert loc['data'] == {'layer': '雅努斯幻境/Layer01', 'x': 123, 'y': 457}

        # 2. 持续定位 + 互斥保护 + 停止
        assert _post('/api/track/start')['ok'] is True
        blocked = _post('/api/locate')
        assert blocked['ok'] is False and '持续定位' in blocked['message']
        assert _post('/api/track/stop')['ok'] is True

        # 3. 录制 + 录制中状态查询 + 互斥保护 + 停止
        rec = _post('/api/record/start', {
            'name': '录制测试',
            'spawn_id': spawn['spawn_id'],
            'activate': False,
            'keycard': None,
        })
        assert rec['ok'] is True
        code, _, raw_state = _run_http_with_qt(
            qt_app, lambda: _request(port, 'GET', '/api/state', headers={TOKEN_HEADER: token}),
        )
        assert code == 200
        live_state = json.loads(raw_state)
        assert live_state['recording'] is True
        assert len(live_state['live_points']) == 1
        assert _post('/api/routes', {'name': '冲突', 'spawn_id': spawn['spawn_id']})['ok'] is False
        assert _post('/api/record/stop')['ok'] is True

        # 4. 试跑 + 互斥保护 + 停止
        trial = _post('/api/trial/start', {
            'ref': {'source': sample_route['source'], 'route_id': sample_route['route_id']},
        })
        assert trial['ok'] is True
        run = {'run_id': trial['data']['run_id']}
        assert _post('/api/trial/heartbeat', run)['data']['phase'] == 'running'
        assert not _post('/api/trial/confirm', dict(run, request_id='old', confirmed=True))['ok']
        assert _post('/api/routes', {'name': '冲突', 'spawn_id': spawn['spawn_id']})['ok'] is False
        assert _post('/api/trial/stop', run)['ok'] is True
        assert editor._trial.snapshot()['phase'] == 'stopped'
        assert not _post('/api/trial/heartbeat', run)['ok']
        assert _post('/api/trial/start', {'ref': sample_route['ref']})['ok']
        assert editor._trial_timer.interval() <= 150
        trial = editor._trial
        started = trial._deadline - 1.5
        while editor.test_thread is not None and time.monotonic() - started < 1.5:
            qt_app.processEvents()
            time.sleep(0.001)
        assert time.monotonic() - started <= 1.5
        assert editor._trial.snapshot()['phase'] == 'disconnected'
        assert editor.test_thread is None
        assert not _post('/api/trial/heartbeat', {'run_id': trial.run_id})['ok']

        # 关闭服务并确认 SSE 后台消费线程收到全部预期事件
        editor.close()
        sse_reader.join(timeout=2.0)
        for expected in (
            'located',
            'track_stopped',
            'recording_started',
            'point_added',
            'recording_stopped',
            'busy',
            'server_closing',
        ):
            assert expected in events, f'缺少 SSE 事件 {expected}，实际收到：{events}'
        sse_conn.close()
    finally:
        editor.close()


@pytest.mark.usefixtures('controls_only')
def test_lifecycle_reuse_browser_open_and_setting_interface(
    qt_app: QApplication, isolated_ctx: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重复打开复用同一端口，集成启动器下也提供入口，调起默认浏览器，退出清理无挂起。"""
    from PySide6.QtCore import QEvent

    from bagel.config import BagelConfig
    from bagel.gui.route_web_editor import acquire_route_editor

    opened_urls: list[QUrl] = []
    monkeypatch.setattr(
        QDesktopServices, 'openUrl', staticmethod(lambda url: opened_urls.append(url) or True),
    )
    # 模拟 PyInstaller 集成启动器（run_in_exe() == True）
    monkeypatch.setattr(os_utils, 'run_in_exe', lambda: True)

    config = BagelConfig(0, 'test_group')
    isolated_ctx.run_context.get_config.return_value = config
    page = BagelSettingInterface(isolated_ctx)
    page.on_interface_shown()
    qt_app.processEvents()
    qt_app.processEvents()

    assert page.editor_button.isEnabled()

    # 第一次与第二次点击复用同一个本机服务地址与端口
    page.editor_button.click()
    page.editor_button.click()
    assert len(opened_urls) == 2
    assert opened_urls[0].toString() == opened_urls[1].toString()
    url_str = opened_urls[0].toString()
    assert url_str.startswith('http://127.0.0.1:')
    assert '?token=' in url_str

    editor = acquire_route_editor(isolated_ctx)
    assert editor.is_running and editor.url == url_str

    # 路线变更信号自动触发设置页刷新
    refresh_calls: list[bool] = []
    monkeypatch.setattr(page, '_refresh_status', lambda: refresh_calls.append(True))
    editor.data_changed.emit()
    qt_app.processEvents()
    assert refresh_calls == [True]

    # 模拟程序退出（aboutToQuit 钩子）干净关闭运行中的线程与服务，下次获取重建新会话
    stopped = threading.Event()

    class _DummyWorker:
        def __init__(self) -> None:
            self.wait_called = False

        def isRunning(self) -> bool:  # noqa: N802
            return not stopped.is_set()

        def stop(self) -> None:
            stopped.set()

        def wait(self, msecs: int = 0) -> bool:
            self.wait_called = True
            return True

    dummy_worker = _DummyWorker()
    editor.test_thread = dummy_worker
    editor._on_app_about_to_quit()
    assert stopped.is_set()
    assert editor.test_thread is None
    assert editor.is_closed and not editor.is_running
    new_editor = acquire_route_editor(isolated_ctx)
    assert new_editor is not editor

    # 浏览器调起失败时把完整地址复制到剪贴板并弹窗提示
    shown_boxes: list[str] = []

    class _FakeMessageBox:
        def __init__(self, title: str, content: str, parent: Any = None) -> None:
            shown_boxes.append(f'{title}:{content}')

        def exec(self) -> int:
            return 1

    monkeypatch.setattr(QDesktopServices, 'openUrl', staticmethod(lambda _url: False))
    monkeypatch.setattr('bagel.gui.setting_interface.MessageBox', _FakeMessageBox)
    page._open_route_editor()
    assert shown_boxes and new_editor.url is not None
    assert new_editor.url in shown_boxes[0]
    assert qt_app.clipboard().text() == new_editor.url
    new_editor.close()
    page.close()
    page.deleteLater()
    qt_app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_http11_keepalive_chunked_negative_length_and_state_error() -> None:
    """验证被拒 POST 关闭连接不串流、拒绝 chunked 与负 Content-Length，以及状态回调异常返回 500。"""
    from bagel.gui.local_web_server import TOKEN_HEADER, LocalWebServer

    called: list[str] = []
    state_should_fail = False

    def _state() -> dict[str, Any]:
        if state_should_fail:
            raise RuntimeError('磁盘不可读')
        return {'status': '就绪', 'routes': []}

    def _cmd(cmd: str, _args: dict[str, Any]) -> dict[str, Any]:
        called.append(cmd)
        return {'ok': True, 'message': 'ok', 'data': None}

    server = LocalWebServer(
        PLUGIN_DIR, state_provider=_state, command_handler=_cmd, token='tok-http11',
    )
    try:
        # 1. 带请求体的被拒 POST 必须带 Connection: close；同连接后续请求不得触发 501 串流
        conn = _LocalConnection('127.0.0.1', server.port, timeout=3.0)
        try:
            conn.request(
                'POST',
                '/api/routes',
                body=b'{"name":"x"}',
                headers={TOKEN_HEADER: 'wrong', 'Content-Type': 'application/json'},
            )
            resp1 = conn.getresponse()
            resp1.read()
            assert resp1.status == 403
            assert (resp1.getheader('Connection') or '').lower() == 'close'
            # HTTPConnection 看到 Connection: close 后会自动重建新连接并正常拿到 200
            conn.request('GET', '/api/state', headers={TOKEN_HEADER: server.token})
            resp2 = conn.getresponse()
            body2 = resp2.read()
            assert resp2.status == 200
            assert json.loads(body2)['ok'] is True
        finally:
            conn.close()

        # 2. Transfer-Encoding: chunked 的 POST 必须返回 400 + Connection: close，且不得执行命令
        code, headers, _ = _request(
            server.port,
            'POST',
            '/api/routes',
            body=b'2\r\n{}\r\n0\r\n\r\n',
            headers={
                TOKEN_HEADER: server.token,
                'Transfer-Encoding': 'chunked',
            },
        )
        assert code == 400
        assert headers.get('connection', '').lower() == 'close'
        assert called == []

        # 3. 负 Content-Length 返回 400（而非 413）并关闭连接
        code, headers, _ = _request(
            server.port,
            'POST',
            '/api/routes',
            headers={
                TOKEN_HEADER: server.token,
                'Content-Length': '-5',
            },
        )
        assert code == 400
        assert headers.get('connection', '').lower() == 'close'
        assert called == []

        # 4. _read_state 抛异常时 /api/state 和 /api/events 均返回 500 JSON
        state_should_fail = True
        code, _, raw = _request(
            server.port, 'GET', '/api/state', headers={TOKEN_HEADER: server.token},
        )
        assert code == 500 and '磁盘不可读' in json.loads(raw)['message']
        code, _, raw = _request(
            server.port, 'GET', f'/api/events?token={server.token}',
        )
        assert code == 500 and '磁盘不可读' in json.loads(raw)['message']

        # 5. _enqueue 遇到 queue.Full 后并发消费导致 get_nowait() 抛 Empty 时不得丢弃消息
        class _RacyQueue:
            def __init__(self) -> None:
                self.items: list[str | None] = []
                self._first = True

            def put_nowait(self, item: str | None) -> None:
                if self._first:
                    self._first = False
                    raise queue.Full
                self.items.append(item)

            def get_nowait(self) -> str | None:
                raise queue.Empty

        racy = _RacyQueue()
        server._enqueue(racy, None)  # type: ignore[arg-type]
        assert racy.items == [None]
    finally:
        server.close()


def test_qt_dispatch_timeout_cancellation_and_unexpected_exception(
    qt_app: QApplication, isolated_ctx: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """超时命令在主线程恢复后不得被延迟执行；未预期异常立刻返回错误且 SSE 状态标红。"""
    from bagel.gui import route_web_editor
    from bagel.gui.local_web_server import TOKEN_HEADER

    editor = route_web_editor.BagelRouteEditor(isolated_ctx)
    try:
        editor.start()
        assert editor._web_server is not None
        port = editor._web_server.port
        token = editor._web_server.token
        auth = {TOKEN_HEADER: token, 'Content-Type': 'application/json'}
        spawn = editor.store.load_spawns()[0]

        # 1. 不泵 Qt 事件队列让跨线程命令超时，再泵事件，确认陈旧的 create 没有落盘
        monkeypatch.setattr(route_web_editor, 'COMMAND_TIMEOUT_SECONDS', 0.05)
        result_box: dict[str, Any] = {}

        def _invoke_timeout() -> None:
            result_box['res'] = editor.execute_command(
                'create',
                {'name': '不应落盘的超时路线', 'spawn_id': spawn.spawn_id, 'activate': False},
            )

        t = threading.Thread(target=_invoke_timeout, daemon=True)
        t.start()
        t.join(timeout=2.0)
        assert not t.is_alive()
        assert result_box['res']['ok'] is False
        assert '超时' in result_box['res']['message']

        qt_app.processEvents()
        qt_app.processEvents()
        assert not any(r.name == '不应落盘的超时路线' for r in editor.store.load_routes()[0])

        # 2. store 抛未预期 OSError 时 HTTP 立即返回错误（不卡满超时）且 SSE status 带 error=True
        monkeypatch.setattr(route_web_editor, 'COMMAND_TIMEOUT_SECONDS', 5.0)
        sse_conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3.0)
        sse_conn.request('GET', f'/api/events?token={token}')
        sse_resp = _run_http_with_qt(qt_app, sse_conn.getresponse)
        _read_sse_event(sse_resp)  # 初始 state
        status_events: list[dict[str, Any]] = []

        def _drain() -> None:
            while True:
                try:
                    ev, payload = _read_sse_event(sse_resp)
                    if ev == 'status':
                        status_events.append(payload)
                except (EOFError, OSError):
                    return

        reader = threading.Thread(target=_drain, daemon=True)
        reader.start()

        def _boom(*_args: Any, **_kwargs: Any) -> Any:
            raise OSError('模拟磁盘故障')

        monkeypatch.setattr(editor.store, 'create_custom_route', _boom)
        status_code, _, raw = _run_http_with_qt(
            qt_app,
            lambda: _request(
                port,
                'POST',
                '/api/routes',
                body=json.dumps(
                    {'name': '异常路线', 'spawn_id': spawn.spawn_id}, ensure_ascii=False,
                ).encode('utf-8'),
                headers=auth,
            ),
        )
        assert status_code == 200
        body = json.loads(raw)
        assert body['ok'] is False and '模拟磁盘故障' in body['message']

        editor.close()
        reader.join(timeout=2.0)
        sse_conn.close()
        assert any(ev.get('error') is True and '模拟磁盘故障' in ev.get('message', '') for ev in status_events)
    finally:
        editor.close()


def test_resolve_request_blocks_intra_root_symlink_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """白名单子目录内的符号链接指向插件目录内非白名单文件时，必须被拦截返回 None。"""
    from bagel.gui.local_web_server import resolve_request

    (tmp_path / 'web').mkdir()
    (tmp_path / 'web' / 'index.html').write_text('<html/>', encoding='utf-8')
    map_dir = tmp_path / 'assets' / 'game_data' / 'map_locator'
    map_dir.mkdir(parents=True)
    ok_file = map_dir / 'layers.json'
    ok_file.write_text('{"layers": []}', encoding='utf-8')
    secret = tmp_path / 'const.py'
    secret.write_text('APP_ID = "bagel"\n', encoding='utf-8')

    assert resolve_request(tmp_path, '/assets/game_data/map_locator/layers.json') == ok_file.resolve()

    escape_link = map_dir / 'escape.png'
    try:
        os.symlink(secret, escape_link)
    except OSError:
        # 无符号链接权限的 Windows 环境：模拟 resolve() 解析到插件内白名单外文件
        escape_link.write_bytes(b'placeholder')
        orig_resolve = Path.resolve

        def _fake_resolve(self: Path, strict: bool = False) -> Path:
            if self.name == 'escape.png':
                return orig_resolve(secret, strict=strict)
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, 'resolve', _fake_resolve)

    assert resolve_request(tmp_path, '/assets/game_data/map_locator/escape.png') is None
