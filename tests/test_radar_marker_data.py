"""内置静态地图参考点位、定位线程和管理器测试。"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from one_dragon.base.geometry.rectangle import Rect
from PIL import Image
from PySide6.QtCore import QObject, QPointF, Signal
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from bagel.radar import marker_data
from bagel.radar.bigmap_registration import (
    build_canvas_masks_from_locators,
)
from bagel.radar.marker_data import (
    DEFAULT_SHOW_KINDS,
    KIND_GROUPS,
    KIND_STYLES,
    load_points,
)
from bagel.radar.markers import (
    STYLE_BADGE,
    STYLE_ROTATING,
    SUPPORTED_KINDS,
    SUPPORTED_SHAPES,
    clear_marker_cache,
    draw_marker,
    get_marker_pixmap,
    marker_cache_size,
    render_marker_image,
)
from bagel.radar.radar_manager import (
    RadarManager,
    is_game_window_available,
    stop_radar_if_running,
)
from bagel.radar.radar_thread import (
    RadarTrackThread,
    locator_hit_to_frame,
)
from bagel.radar.settings import (
    DEFAULT_RADAR_OPACITY,
    RADAR_OPACITY_MAX,
    RADAR_OPACITY_MIN,
    RadarSettings,
    clamp_radar_int,
    normalize_radar_kinds,
)

REPO_DIR = Path(__file__).resolve().parents[1]

REMOVED_LEGACY_KINDS = frozenset(f'legacy_unknown_kind_{i}' for i in range(12))


def _qimage_rgba_bytes(image: QImage) -> tuple[bytes, int]:
    """返回 RGBA8888 原始字节与非透明像素数量，用于渲染可见性与视觉哈希断言。"""
    converted = image.convertToFormat(QImage.Format.Format_RGBA8888)
    raw = bytes(converted.constBits())
    arr = np.frombuffer(raw, dtype=np.uint8).reshape(converted.height(), converted.width(), 4)
    visible_pixels = int(np.count_nonzero(arr[:, :, 3] > 0))
    return raw, visible_pixels


def test_shared_markers_match_layers_and_positions(map_layers, empty_work_dir: Path) -> None:
    """逐点核对三份地图资产、有效区、楼层、玩家投影和大地图掩膜。"""
    directory = REPO_DIR / 'bagel/data/map_markers'
    assert not directory.with_suffix('.json').exists()
    points = load_points()
    assert {file.name for file in directory.iterdir()} == {f'{name}.json' for name in points}
    assert {key: len(items) for key, items in points.items()} == {
        '雅努斯幻境': 240, '城郊幻境': 186, '黑水基地': 302,
    }
    assert Counter(p.floor for p in points['黑水基地']) == {'能源层': 124, '实验层': 147, '阿塔庄园': 31}
    assert sum(p.kind == 'electronic' and p.random_spawn for p in points['黑水基地']) == 48
    nearby_cases = {(p.x, p.y) for p in points['雅努斯幻境'] if p.kind == 'briefcase'}
    assert (814, 451) in nearby_cases and (817, 449) not in nearby_cases
    janus_safes = {(p.layer, p.x, p.y): p.random_spawn for p in points['雅努斯幻境'] if p.kind == 'electronic'}
    assert ('雅努斯幻境/Custom3_2', 263, 504) not in janus_safes
    assert janus_safes[('雅努斯幻境/Custom', 942, 357)] is False
    nearby_safes = {
        (p.x, p.y) for p in points['城郊幻境']
        if p.kind == 'electronic' and p.layer == '城郊幻境/Custom2_2'
    }
    assert not nearby_safes
    by_id = {p.point_id: p for items in points.values() for p in items}
    assert len(by_id) == 728
    assert len({(p.layer, p.x, p.y) for p in by_id.values()}) == 728
    assert Counter(p.kind for p in by_id.values()) == {
        'electronic': 170, 'mechanical': 72, 'gear': 12, 'briefcase': 65, 'data_chassis': 27,
        'server_rack': 11, 'workstation': 38, 'trash': 32, 'medical': 14,
        'crates': 287,
    }
    assert {map_id: sum(p.kind == 'crates' for p in items) for map_id, items in points.items()} == {
        '城郊幻境': 90, '雅努斯幻境': 98, '黑水基地': 99,
    }
    assert not any(p.kind == 'luggage' for p in by_id.values())
    assert {p.kind for p in by_id.values()} == set(KIND_STYLES)
    assert sum(p.kind in DEFAULT_SHOW_KINDS for p in by_id.values()) == 395
    assert {key: sum(p.random_spawn for p in items) for key, items in points.items()} == {
        '雅努斯幻境': 55, '城郊幻境': 32, '黑水基地': 63,
    }
    layers = {layer.name: layer for layer in map_layers}
    assert {p.layer for p in by_id.values()} <= set(layers)
    assert len({p.layer for p in by_id.values()}) == 27
    masks = build_canvas_masks_from_locators(map_layers)
    alpha = {name: Image.open(layer.image_path).convert('RGBA').getchannel('A') for name, layer in layers.items()}
    # 校验每个点的类别、状态和原图层坐标，防止总数相同的误改漏检。
    expected = {
        '城郊幻境': '113bdefad25b76c5195f61391b73bc6f4ae7cacac786a3f0fd0cc9e16d7e0a59',
        '雅努斯幻境': '45a93430ae4b9b5d4f7bbb95770e58871226b98bf386e35c2ce23fb31eab9691',
        '黑水基地': '4e3b4947f6a76b30491caddbebdef4da70fa757ae6b4b9804345fa6ccaae1af7',
    }
    for map_id, loaded in points.items():
        items = json.loads((directory / f'{map_id}.json').read_text(encoding='utf-8'))
        rows = sorted([i['layer'], i['kind'], i['status'], i['x'], i['y']] for i in items)
        payload = json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        assert hashlib.sha256(payload).hexdigest() == expected[map_id]
        assert [i['layer'] for i in items] == sorted(i['layer'] for i in items)
        for item, point in zip(items, loaded, strict=True):
            assert set(item) == {'kind', 'status', 'layer', 'x', 'y'}
            assert type(item['x']) is int and type(item['y']) is int
            assert item['status'] in {'normal', 'rotating'}
            layer = layers[item['layer']]
            assert layer.map_id == map_id
            assert (point.kind, point.label, point.layer) == (item['kind'], KIND_STYLES[item['kind']].label, layer.name)
            assert point.point_id == f'{layer.name}|{point.kind}|{point.x}|{point.y}'
            assert point.random_spawn == (item['status'] == 'rotating')
            assert point.floor == layer.floor
            if KIND_STYLES[point.kind].blackwater_only:
                assert layer.map_id == '黑水基地'
            x, y = item['x'], item['y']
            local = x - layer.origin[0], y - layer.origin[1]
            assert 0 <= local[0] < layer.width and 0 <= local[1] < layer.height
            assert alpha[layer.name].getpixel(local) > 128
            frame = locator_hit_to_frame(layer, (x, y), 1.0)
            assert frame.position == (point.x, point.y)
            assert masks[frame.map_id, frame.floor][point.y, point.x] == 1


@pytest.mark.parametrize('fields', [{'status': 'unknown'}, {'status': []}, {}])
def test_load_points_rejects_invalid_status(tmp_path: Path, monkeypatch, fields: dict) -> None:
    directory = tmp_path / 'data' / 'map_markers'
    directory.mkdir(parents=True)
    monkeypatch.setattr(marker_data, 'PLUGIN_DIR', tmp_path)
    monkeypatch.setattr(marker_data, 'MAPS', ('雅努斯幻境',))
    item = {'layer': '雅努斯幻境/Custom', 'kind': 'briefcase', 'x': 784, 'y': 81, **fields}
    (directory / '雅努斯幻境.json').write_text(json.dumps([item]), encoding='utf-8')

    with pytest.raises(ValueError, match='雅努斯幻境.*第 1 条.*status.*normal.*rotating'):
        load_points()


def test_kind_styles_integrity_and_marker_rendering() -> None:
    """全部 10 类点位元数据自洽，图标在 14px/28px 离屏渲染可见、互异且缓存命中。"""
    section_keys = {key for key, _ in KIND_GROUPS}
    hex_color = re.compile(r'^#[0-9A-Fa-f]{6}$')

    assert len(KIND_STYLES) == 10
    assert section_keys == {'chest', 'container'}
    assert Counter(s.group for s in KIND_STYLES.values()) == {'chest': 7, 'container': 3}
    assert 'facility' not in section_keys
    assert set(KIND_STYLES) == SUPPORTED_KINDS
    assert set(KIND_STYLES).isdisjoint(REMOVED_LEGACY_KINDS)
    assert sum(style.blackwater_only for style in KIND_STYLES.values()) == 3

    for key, style in KIND_STYLES.items():
        assert style.key == key
        assert style.label
        assert hex_color.match(style.color), f'{key}: {style.color}'
        assert style.shape in SUPPORTED_SHAPES, f'{key}: {style.shape}'
        assert style.group in section_keys, f'{key}: {style.group}'

    # 默认开启 7 类高价值容器
    assert set(DEFAULT_SHOW_KINDS) == {
        'electronic', 'mechanical', 'gear', 'briefcase',
        'data_chassis', 'server_rack', 'workstation',
    }
    assert all(KIND_STYLES[k].default_enabled for k in DEFAULT_SHOW_KINDS)

    # 各类在 14 px 与 28 px 下离屏渲染，有可见非透明像素且视觉哈希互不相同
    for size_px in (14, 28):
        hashes: dict[str, str] = {}
        for kind in KIND_STYLES:
            normal_img = render_marker_image(kind, float(size_px), dpr=1.0, dashed=False)
            raw_normal, vis_normal = _qimage_rgba_bytes(normal_img)
            assert vis_normal >= size_px * 4, f'{kind}@{size_px}px 可见像素过少: {vis_normal}'
            digest = hashlib.sha256(raw_normal).hexdigest()
            assert digest not in hashes.values(), f'{kind}@{size_px}px 与其他类别视觉哈希冲突'
            hashes[kind] = digest

            rot_img = render_marker_image(kind, float(size_px), dpr=1.0, dashed=True)
            raw_rot, vis_rot = _qimage_rgba_bytes(rot_img)
            assert vis_rot > vis_normal
            assert hashlib.sha256(raw_rot).hexdigest() != digest

    # 电子保险箱方案 B（实机三灯还原版）在 28 px 下同时包含炽红屏/灯条、纯白芯、亮银护框与电光蓝指示点
    elec_img = render_marker_image('electronic', 28.0, dpr=2.0, dashed=False).convertToFormat(
        QImage.Format.Format_RGBA8888,
    )
    elec_arr = np.frombuffer(bytes(elec_img.constBits()), dtype=np.uint8).reshape(
        elec_img.height(), elec_img.width(), 4,
    )
    elec_opaque = elec_arr[elec_arr[:, :, 3] > 200]
    assert np.any((elec_opaque[:, 0] > 230) & (elec_opaque[:, 1] < 90) & (elec_opaque[:, 2] < 120))  # 炽红屏/灯条
    assert np.any((elec_opaque[:, 0] > 245) & (elec_opaque[:, 1] > 245) & (elec_opaque[:, 2] > 245))  # 纯白核心
    assert np.any((elec_opaque[:, 0] < 90) & (elec_opaque[:, 1] > 190) & (elec_opaque[:, 2] > 230))  # 右上电光蓝点

    # 武备箱方案 C（极简高对比白箱）在 28 px 下包含冷白箱体、左右琥珀金护边与顶中粗红灯条，且无旧版顶置提柄
    gear_img = render_marker_image('gear', 28.0, dpr=2.0, dashed=False).convertToFormat(
        QImage.Format.Format_RGBA8888,
    )
    gear_arr = np.frombuffer(bytes(gear_img.constBits()), dtype=np.uint8).reshape(
        gear_img.height(), gear_img.width(), 4,
    )
    gear_opaque = gear_arr[gear_arr[:, :, 3] > 200]
    assert np.any((gear_opaque[:, 0] > 230) & (gear_opaque[:, 1] > 235) & (gear_opaque[:, 2] > 240))  # 冷白主体
    assert np.any(
        (gear_opaque[:, 0] > 220) & (gear_opaque[:, 1] >= 140)
        & (gear_opaque[:, 1] <= 190) & (gear_opaque[:, 2] < 70),
    )  # 琥珀金护边
    red_ys, _ = np.where(
        (gear_arr[:, :, 3] > 200) & (gear_arr[:, :, 0] > 230)
        & (gear_arr[:, :, 1] < 60) & (gear_arr[:, :, 2] < 90),
    )
    assert red_ys.size > 0 and float(red_ys.mean()) < gear_img.height() / 2.0  # 顶中鲜红警示灯条
    mid = gear_img.width() // 2
    px_per_unit = (28.0 / 24.0) * gear_img.devicePixelRatio()
    assert int(gear_arr[mid - round(9.0 * px_per_unit), mid + round(3.8 * px_per_unit), 3]) == 0  # 无旧提柄

    # 实际 QPainter + QPixmap 缓存渲染（14px / 28px / 轮换 / 图例卡片）
    _ensure_qapp()
    clear_marker_cache()
    pm_14_a = get_marker_pixmap('electronic', 14.0, dpr=1.0, dashed=False)
    pm_14_b = get_marker_pixmap('electronic', 14.0, dpr=1.0, dashed=False)
    pm_14_rot = get_marker_pixmap('electronic', 14.0, dpr=1.0, dashed=True)
    pm_28_badge = get_marker_pixmap('electronic', 28.0, dpr=2.0, style_flags=STYLE_BADGE)
    assert pm_14_a is pm_14_b
    assert pm_14_rot is not pm_14_a
    assert pm_28_badge is not pm_14_a
    assert not pm_14_a.isNull() and not pm_14_rot.isNull() and not pm_28_badge.isNull()
    assert marker_cache_size() == 3

    for size_px in (14.0, 28.0):
        pm_hashes: set[str] = set()
        for kind in KIND_STYLES:
            pm = get_marker_pixmap(kind, size_px, dpr=1.0, dashed=False)
            assert not pm.isNull()
            raw, vis = _qimage_rgba_bytes(pm.toImage())
            assert vis > 0
            pm_hashes.add(hashlib.sha256(raw).hexdigest())
        assert len(pm_hashes) == 10

    # 直接通过 draw_marker 在离屏画布绘制全部 10 类（含轮换分支）
    canvas = QImage(64, 64, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(0)
    painter = QPainter(canvas)
    try:
        for idx, kind in enumerate(KIND_STYLES):
            draw_marker(
                painter, kind, QPointF(32.0, 32.0), 14.0,
                dashed=(idx % 2 == 1),
            )
    finally:
        painter.end()
    _, canvas_vis = _qimage_rgba_bytes(canvas)
    assert canvas_vis > 0

    for bad_kind in ('nonexistent_kind', 'luggage', *sorted(REMOVED_LEGACY_KINDS)):
        with pytest.raises(ValueError, match='未知的标记类型'):
            render_marker_image(bad_kind, 14.0)
        with pytest.raises(ValueError, match='未知的标记类型'):
            get_marker_pixmap(bad_kind, 14.0, style_flags=STYLE_ROTATING)


def test_settings_clamping_and_manager_safety_helpers() -> None:
    """设置钳位、点位列表清洗、游戏窗口检测与零副作用停机均行为正确。"""
    assert clamp_radar_int(150, DEFAULT_RADAR_OPACITY, RADAR_OPACITY_MIN, RADAR_OPACITY_MAX) == 100
    assert clamp_radar_int(5, DEFAULT_RADAR_OPACITY, RADAR_OPACITY_MIN, RADAR_OPACITY_MAX) == 20
    assert clamp_radar_int(True, DEFAULT_RADAR_OPACITY, RADAR_OPACITY_MIN, RADAR_OPACITY_MAX) == 100
    assert clamp_radar_int('bad', DEFAULT_RADAR_OPACITY, RADAR_OPACITY_MIN, RADAR_OPACITY_MAX) == 100

    assert normalize_radar_kinds(['electronic', 'bad', 'electronic', 'data_chassis']) == [
        'electronic', 'data_chassis',
    ]
    # 已移除的 12 类旧配置 key 静默过滤，绝不抛异常也不回显
    legacy_mix = [
        'electronic', *sorted(REMOVED_LEGACY_KINDS), 'cabinet', 'legacy_unknown_kind_0',
    ]
    assert normalize_radar_kinds(legacy_mix) == ['electronic', 'crates']
    assert normalize_radar_kinds(['cabinet', 'gear', 'crates']) == ['crates', 'gear']
    assert normalize_radar_kinds(['luggage', 'gear', 'crates']) == ['crates', 'gear']
    assert normalize_radar_kinds(['cabinet', 'luggage', 'crates']) == ['crates']
    assert normalize_radar_kinds(['cabinet', *KIND_STYLES]) == ['crates', *list(KIND_STYLES)[:-1]]
    assert normalize_radar_kinds(['luggage', *KIND_STYLES]) == ['crates', *list(KIND_STYLES)[:-1]]
    assert normalize_radar_kinds(sorted(REMOVED_LEGACY_KINDS)) == []
    assert normalize_radar_kinds(None) == list(DEFAULT_SHOW_KINDS)
    assert RadarSettings.default().kinds == frozenset(DEFAULT_SHOW_KINDS)

    # 无 controller 或窗口未就绪时返回 False；refresh_win 能恢复检测到窗口
    assert is_game_window_available(SimpleNamespace(controller=None)) is False
    assert is_game_window_available(SimpleNamespace(controller=SimpleNamespace(is_game_window_ready=True))) is True

    state = {'ready': False, 'refreshed': 0}

    class _StubWin:
        def refresh_win(self) -> None:
            state['refreshed'] += 1
            state['ready'] = True

    class _StubController:
        game_win = _StubWin()

        @property
        def is_game_window_ready(self) -> bool:
            return state['ready']

    assert is_game_window_available(SimpleNamespace(controller=_StubController())) is True
    assert state['refreshed'] == 1

    # 未启动雷达时 stop_radar_if_running 零副作用返回 False
    assert stop_radar_if_running(None) is False


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        return QApplication(['bagel-radar-core-test', '-platform', 'offscreen'])
    assert isinstance(app, QApplication)
    return app


def test_radar_thread_window_recovery_and_no_cold_start_flash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """线程冷启缺窗口不闪绿、早停不白建配准器、窗口恢复到非贝果画面能正常解除缺窗口状态。"""
    _ensure_qapp()
    registrar_built = {'count': 0}

    class _StubLocator:
        def __init__(self, locators: object, *, cancelled) -> None:
            _ = locators

        def locate(self, crop: object) -> None:
            _ = crop
            return None

    class _StubRegistrar:
        def __init__(self, canvases: object) -> None:
            _ = canvases
            registrar_built['count'] += 1

    monkeypatch.setattr('bagel.radar.radar_thread.load_map_locators', lambda: ['stub'])
    monkeypatch.setattr('bagel.radar.radar_thread.MultiMapLocator', _StubLocator)
    monkeypatch.setattr('bagel.radar.radar_thread.build_canvas_masks_from_locators', lambda _loc: {})
    monkeypatch.setattr('bagel.radar.radar_thread.BigMapRegistrar', _StubRegistrar)
    monkeypatch.setattr('bagel.radar.radar_thread.is_big_map_open', lambda _img: False)
    monkeypatch.setattr('bagel.radar.radar_thread.IDLE_INTERVAL', 0.005)
    monkeypatch.setattr('bagel.radar.radar_thread.PAUSED_INTERVAL', 0.005)
    monkeypatch.setattr('bagel.radar.radar_thread.SEARCH_INTERVAL', 0.005)

    # 1. 阶段推进：缺窗口 -> 后台暂停 -> 前台非贝果画面（必须切回「等待进入贝果地图」）
    phase = {'step': 0}
    statuses: list[str] = []
    avail_events: list[bool] = []
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    class _GameWin:
        @property
        def is_win_active(self) -> bool:
            return phase['step'] >= 2

    class _Controller:
        game_win = _GameWin()

        @property
        def is_game_window_ready(self) -> bool:
            return phase['step'] >= 1

        def get_screenshot(self) -> np.ndarray:
            return frame

    area = SimpleNamespace(pc_rect=Rect(1533, 206, 1734, 407))
    ctx = SimpleNamespace(
        screen_loader=SimpleNamespace(get_area=lambda *_a: area),
        controller=_Controller(),
    )
    thread = RadarTrackThread(ctx, big_map_enabled=False)

    def _on_status(text: str) -> None:
        statuses.append(text)
        if text == '未检测到游戏窗口，请先启动绝区零':
            phase['step'] = 1
        elif text == '游戏不在前台，已暂停':
            phase['step'] = 2
        elif text == '等待进入贝果地图':
            thread.stop()

    thread.status_changed.connect(_on_status)
    thread.window_availability_changed.connect(avail_events.append)
    thread._track()

    assert registrar_built['count'] == 0
    assert statuses == [
        '未检测到游戏窗口，请先启动绝区零',
        '游戏不在前台，已暂停',
        '等待进入贝果地图',
    ]
    assert avail_events == [False, True]

    # 2. 缺窗口直接恢复到前台非贝果画面（不经过后台暂停）同样解除缺窗口状态
    phase2 = {'ready': False}
    statuses2: list[str] = []

    class _DirectController:
        game_win = SimpleNamespace(is_win_active=True)

        @property
        def is_game_window_ready(self) -> bool:
            return phase2['ready']

        def get_screenshot(self) -> np.ndarray:
            return frame

    ctx2 = SimpleNamespace(
        screen_loader=SimpleNamespace(get_area=lambda *_a: area),
        controller=_DirectController(),
    )
    thread2 = RadarTrackThread(ctx2, big_map_enabled=False)

    def _on_status2(text: str) -> None:
        statuses2.append(text)
        if text == '未检测到游戏窗口，请先启动绝区零':
            phase2['ready'] = True
        elif text == '等待进入贝果地图':
            thread2.stop()

    thread2.status_changed.connect(_on_status2)
    thread2._track()
    assert statuses2 == ['未检测到游戏窗口，请先启动绝区零', '等待进入贝果地图']

    # 3. 加载期间收到 stop() 提前退出，不构造 BigMapRegistrar 也不发出状态
    built_before = registrar_built['count']
    early_statuses: list[str] = []
    thread3 = RadarTrackThread(ctx2, big_map_enabled=False)
    thread3.status_changed.connect(early_statuses.append)

    def _load_and_stop() -> list[str]:
        thread3.stop()
        return ['stub']

    monkeypatch.setattr('bagel.radar.radar_thread.load_map_locators', _load_and_stop)
    thread3._track()
    assert registrar_built['count'] == built_before
    assert early_statuses == []


def test_radar_manager_stop_race_timeout_and_crash_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """stop() 屏蔽迟到线程信号与超时安全销毁，线程异常退出自动清理浮层并复位运行态。"""
    app = _ensure_qapp()
    area = SimpleNamespace(pc_rect=Rect(1533, 206, 1734, 407))
    ctx = SimpleNamespace(
        controller=SimpleNamespace(is_game_window_ready=True),
        screen_loader=SimpleNamespace(get_area=lambda *_a: area),
    )

    class _FakeWindow:
        def __init__(self, *_a: object, **_kw: object) -> None:
            self.stopped = False
            self.deleted = False
            self.footprints = object()

        def set_points(self, _pts: object) -> None:
            return None

        def set_frame(self, _frame: object) -> None:
            return None

        def set_pose(self, _pose: object) -> None:
            return None

        def set_big_map_open(self, _open: bool) -> None:
            return None

        def start(self) -> None:
            return None

        def stop(self) -> None:
            self.stopped = True

        def deleteLater(self) -> None:
            self.deleted = True

    class _FakeThread(QObject):
        session_reset = Signal()
        frame_ready = Signal(object)
        big_map_ready = Signal(object)
        big_map_open_changed = Signal(bool)
        status_changed = Signal(str)
        window_availability_changed = Signal(bool)
        finished = Signal()

        def __init__(
            self, _ctx: object, _big_map: bool, parent: QObject | None = None,
            *, wait_ok: bool = True,
        ) -> None:
            super().__init__(parent)
            self._wait_ok = wait_ok
            self.stopped = False
            self.deleted = False
            self.still_running = not wait_ok

        def start(self) -> None:
            return None

        def stop(self) -> None:
            self.stopped = True

        def wait(self, _ms: int = 0) -> bool:
            return self._wait_ok

        def isRunning(self) -> bool:
            return self.still_running

        def deleteLater(self) -> None:
            self.deleted = True

    created_threads: list[_FakeThread] = []
    created_windows: list[_FakeWindow] = []
    wait_mode = {'ok': True}

    def _make_window(*a: object, **kw: object) -> _FakeWindow:
        w = _FakeWindow(*a, **kw)
        created_windows.append(w)
        return w

    def _make_thread(c: object, bm: bool, p: QObject | None = None) -> _FakeThread:
        t = _FakeThread(c, bm, p, wait_ok=wait_mode['ok'])
        created_threads.append(t)
        return t

    monkeypatch.setattr('bagel.radar.radar_manager.ensure_screens', lambda _sl: False)
    monkeypatch.setattr('bagel.radar.radar_manager.RadarWindow', _make_window)
    monkeypatch.setattr('bagel.radar.radar_manager.BigMapWindow', _make_window)
    monkeypatch.setattr('bagel.radar.radar_manager.RadarTrackThread', _make_thread)

    mgr = RadarManager(ctx)
    warnings: list[str] = []
    running_events: list[bool] = []
    mgr.window_missing_warning.connect(warnings.append)
    mgr.running_changed.connect(running_events.append)

    # 1. stop() 断开信号且屏蔽迟到的线程状态与窗口缺失事件
    mgr.start(RadarSettings.default())
    t1 = created_threads[-1]
    mgr.stop()
    t1.status_changed.emit('等待进入贝果地图')
    t1.window_availability_changed.emit(False)
    mgr._on_thread_status('迟到的直接调用')
    app.processEvents()
    assert mgr.is_running is False
    assert mgr.status == '雷达未启动'
    assert warnings == []
    assert t1.deleted is True

    # 2. wait() 超时且线程仍在跑时，不立即 deleteLater，等 finished 后才释放
    wait_mode['ok'] = False
    mgr.start(RadarSettings.default())
    t2 = created_threads[-1]
    mgr.stop()
    assert t2.stopped is True
    assert t2.deleted is False
    assert t2.parent() is mgr and mgr.is_running
    assert not mgr.start(RadarSettings.default())
    assert mgr._thread is t2
    t2.still_running = False
    t2.finished.emit()
    app.processEvents()
    assert t2.deleted is True

    # 3. 线程异常退出时自动释放浮层、复位运行状态，并保留错误文案
    wait_mode['ok'] = True
    created_windows.clear()
    running_events.clear()
    mgr.start(RadarSettings.default())
    t3 = created_threads[-1]
    w_radar, w_big = created_windows[-2], created_windows[-1]
    t3.status_changed.emit('定位线程异常退出，详见日志')
    t3.finished.emit()
    app.processEvents()
    assert mgr.is_running is False
    assert running_events == [True, False]
    assert w_radar.stopped and w_radar.deleted
    assert w_big.stopped and w_big.deleted
    assert mgr._window is None and mgr._big_map_window is None and mgr._thread is None
    assert '定位线程异常退出，详见日志' in mgr.status
