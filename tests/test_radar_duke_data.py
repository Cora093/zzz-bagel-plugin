"""DUKE 点位解析、黑水多楼层坐标换算、标记形状、缓存与安全停机单测。"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
import yaml
from one_dragon.base.geometry.rectangle import Rect
from PIL import Image
from PySide6.QtCore import QObject, QPointF, Signal
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

REPO_DIR = Path(__file__).resolve().parents[1]
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from bagel.radar.duke_data import (  # noqa: E402
    BLACKWATER_FLOORS,
    BLACKWATER_LAYERS,
    DEFAULT_SHOW_KINDS,
    DUKE_MAPS_BY_KEY,
    KIND_GROUPS,
    KIND_STYLES,
    blackwater_layer_floor_origin,
    cache_file,
    cache_updated_at,
    download_points,
    layer_canvas_to_floor_canvas,
    load_cached_points,
    parse_points,
    world_to_floor_canvas,
    world_to_layer_canvas,
)
from bagel.radar.markers import SUPPORTED_SHAPES, draw_marker, marker_path  # noqa: E402
from bagel.radar.radar_manager import (  # noqa: E402
    RadarManager,
    is_game_window_available,
    stop_radar_if_running,
)
from bagel.radar.radar_thread import RadarTrackThread  # noqa: E402
from bagel.radar.settings import (  # noqa: E402
    DEFAULT_RADAR_OPACITY,
    RADAR_OPACITY_MAX,
    RADAR_OPACITY_MIN,
    RadarSettings,
    clamp_radar_int,
    normalize_radar_kinds,
)

FIXTURE_DARKWATER = Path(__file__).resolve().parent / 'fixtures' / 'darkwater_3_4_points.json'
ASSETS_DIR = REPO_DIR / 'bagel' / 'assets' / 'game_data'


def _load_darkwater_fixture() -> dict:
    return json.loads(FIXTURE_DARKWATER.read_text(encoding='utf-8'))


def _blackwater_bagel_layers() -> dict[str, tuple[tuple[int, int], tuple[int, int]]]:
    """读取黑水基地 9 张分层在 ``layers.json`` 中的 ``(origin, (width, height))``。"""
    map_dir = ASSETS_DIR / 'map_locator'
    data = json.loads((map_dir / 'layers.json').read_text(encoding='utf-8'))
    result: dict[str, tuple[tuple[int, int], tuple[int, int]]] = {}
    for layer in data['layers']:
        if layer['map_id'] != '黑水基地':
            continue
        name = f"{layer['map_id']}/{layer['name']}"
        origin = (int(layer['origin'][0]), int(layer['origin'][1]))
        size = Image.open(map_dir / layer['image']).size
        result[name] = (origin, size)
    return result


def test_kind_styles_integrity_and_marker_rendering() -> None:
    """全部 37 类点位元数据自洽，且每种形状都能被 QPainterPath 正常绘制。"""
    group_keys = {key for key, _ in KIND_GROUPS}
    hex_color = re.compile(r'^#[0-9A-Fa-f]{6}$')

    general_keys = {
        'electronic', 'mechanical', 'gear', 'briefcase',
        'medical', 'trash', 'keyroom', 'portal', 'enemy',
    }
    assert len(KIND_STYLES) == 37
    assert {k for k, s in KIND_STYLES.items() if not s.blackwater_only} == general_keys
    assert sum(1 for s in KIND_STYLES.values() if s.blackwater_only) == 28

    for key, style in KIND_STYLES.items():
        assert style.key == key
        assert style.label
        assert hex_color.match(style.color), f'{key}: {style.color}'
        assert style.shape in SUPPORTED_SHAPES, f'{key}: {style.shape}'
        assert style.group in group_keys, f'{key}: {style.group}'
        path = marker_path(style.shape)
        assert not path.isEmpty(), f'{key}({style.shape}) 路径为空'

    # 默认开启包含原 4 类高价值箱 + 5 类黑水高价值容器/秘藏
    assert set(DEFAULT_SHOW_KINDS) == {
        'electronic', 'mechanical', 'gear', 'briefcase',
        'data_chassis', 'server_rack', 'workstation', 'dw_spooky', 'peril_cache',
    }
    assert all(KIND_STYLES[k].default_enabled for k in DEFAULT_SHOW_KINDS)

    # 实际离屏绘制一次，确保所有形状与实/虚线分支无异常
    image = QImage(64, 64, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    try:
        for idx, style in enumerate(KIND_STYLES.values()):
            draw_marker(
                painter, style.shape, style.color, QPointF(32.0, 32.0),
                dashed=(idx % 2 == 1),
            )
    finally:
        painter.end()

    with pytest.raises(ValueError, match='未知的标记形状'):
        marker_path('nonexistent_shape')


def test_parse_janus_and_suburbs_points() -> None:
    """雅努斯与城郊归一化坐标解析保留原算法、随机标记与空楼层。"""
    janus_map = DUKE_MAPS_BY_KEY['janus']
    suburbs_map = DUKE_MAPS_BY_KEY['suburbs']

    janus_payload = {
        'points': [
            {'id': 'J-E01', 'type': 'electronic', 'label': '电子箱', 'x': 0.607673, 'y': 0.063843, 'status': 'random_source'},
            {'id': 'J-M01', 'type': 'mechanical', 'label': '机械箱', 'x': 0.5, 'y': 0.5, 'status': 'fixed_source'},
            {'id': 'J-IGN', 'type': 'unknown_type', 'label': '忽略', 'x': 0.5, 'y': 0.5},
        ],
    }
    janus_pts = parse_points(janus_map, janus_payload)
    assert len(janus_pts) == 2
    assert janus_pts[0].point_id == 'J-E01'
    assert janus_pts[0].random_spawn is True
    assert janus_pts[0].floor == '' and janus_pts[0].layer == ''
    assert janus_pts[1].random_spawn is False

    suburbs_payload = {
        'points': [
            {'id': 'S-E01', 'type': 'electronic', 'label': '城郊电子箱', 'x': 0.668333, 'y': 0.186006, 'status': 'random_source'},
        ],
    }
    suburbs_pts = parse_points(suburbs_map, suburbs_payload)
    assert len(suburbs_pts) == 1
    assert suburbs_pts[0].floor == ''
    assert 0.0 < suburbs_pts[0].x < 1600.0
    assert 0.0 < suburbs_pts[0].y < 1200.0

    with pytest.raises(ValueError, match='缺少 points 列表'):
        parse_points(janus_map, {})


def test_parse_darkwater_full_613_points_zero_drops() -> None:
    """黑水 3.4 全部 613 个真实点位均可唯一归层并映射到 KIND_STYLES，零静默丢弃。"""
    darkwater_map = DUKE_MAPS_BY_KEY['darkwater']
    raw = _load_darkwater_fixture()
    assert len(raw['points']) == 613

    points = parse_points(darkwater_map, raw)
    assert len(points) == 613

    floors = Counter(p.floor for p in points)
    assert set(floors) == set(BLACKWATER_FLOORS)
    assert floors['能源层'] == 241
    assert floors['实验层'] == 323
    assert floors['阿塔庄园'] == 49

    layers = Counter(p.layer for p in points)
    assert set(layers) == {layer.bagel_layer_name for layer in BLACKWATER_LAYERS}
    assert layers['黑水基地/Layer01_1'] == 183
    assert layers['黑水基地/Layer01_2'] == 21
    assert layers['黑水基地/Layer01_3'] == 24
    assert layers['黑水基地/Layer01_4'] == 13
    assert layers['黑水基地/Layer02_1'] == 159
    assert layers['黑水基地/Layer02_2'] == 156
    assert layers['黑水基地/Layer02_3'] == 8
    assert layers['黑水基地/Layer03_1'] == 12
    assert layers['黑水基地/Layer03_2'] == 37

    kinds = Counter(p.kind for p in points)
    assert all(kind in KIND_STYLES for kind in kinds)
    assert kinds['electronic'] == 100
    assert kinds['mechanical'] == 26
    assert kinds['data_chassis'] == 28
    assert kinds['server_rack'] == 13
    assert kinds['workstation'] == 39
    assert kinds['peril_cache'] == 12
    assert kinds['door_reader'] == 9
    assert kinds['door_keyed'] == 9
    assert kinds['door_breakable'] == 64
    assert kinds['door'] == 11
    assert kinds['boss_reward'] == 21
    assert kinds['elevator'] == 19
    assert kinds['spawn'] == 5
    assert kinds['exit'] == 11


def test_blackwater_projection_matches_real_spawns_and_sample_routes() -> None:
    """黑水世界坐标离线投影与 spawn_points.yml 5 个出生点及实录路线容器误差 <= 7px。"""
    raw = _load_darkwater_fixture()
    bagel_layers = _blackwater_bagel_layers()

    # 1. 对照 spawn_points.yml 的全部 5 个黑水出生点
    spawns_yml = yaml.safe_load((ASSETS_DIR / 'bagel' / 'spawn_points.yml').read_text(encoding='utf-8'))
    bw_spawns = [s for s in spawns_yml['spawn_points'] if s['layer'].startswith('黑水基地/')]
    assert len(bw_spawns) == 5

    duke_spawns = [p for p in raw['points'] if p['kind'] == 'spawn']
    assert len(duke_spawns) == 5

    projected_spawns: list[tuple[str, float, float]] = []
    for p in duke_spawns:
        w = p['world']
        # 先解析出归属层，再用 world_to_layer_canvas 投到 layers.json 坐标系对照
        parsed = parse_points(DUKE_MAPS_BY_KEY['darkwater'], {'points': [p]})[0]
        origin, size = bagel_layers[parsed.layer]
        lx, ly = world_to_layer_canvas(parsed.layer, w['x'], w['z'], origin, size)
        projected_spawns.append((parsed.layer, lx, ly))

        # 往返可逆性：world_to_layer_canvas -> layer_canvas_to_floor_canvas == world_to_floor_canvas
        fx_rt, fy_rt = layer_canvas_to_floor_canvas(parsed.layer, lx, ly, origin, size)
        fx_direct, fy_direct = world_to_floor_canvas(parsed.floor, w['x'], w['z'])
        assert abs(fx_rt - fx_direct) < 1e-6
        assert abs(fy_rt - fy_direct) < 1e-6

    for sp in bw_spawns:
        same_layer = [(lx, ly) for lname, lx, ly in projected_spawns if lname == sp['layer']]
        assert same_layer, f"缺少分层 {sp['layer']} 的 DUKE 出生点"
        min_dist = min(((lx - sp['x']) ** 2 + (ly - sp['y']) ** 2) ** 0.5 for lx, ly in same_layer)
        assert min_dist <= 4.0, f"{sp['id']} 偏移过大：{min_dist:.2f}px"

    # 2. 对照实录路线中的跨分层容器与电梯（覆盖 Layer01_1 / Layer01_3 / Layer01_4）
    all_parsed = parse_points(DUKE_MAPS_BY_KEY['darkwater'], raw)
    by_id = {p['id']: p for p in raw['points']}
    route_checks = [
        ('黑水基地/Layer01_1', 260, 380, '173200026:202'),  # 武备箱
        ('黑水基地/Layer01_1', 143, 383, '173200071:201'),  # 移动升降台 A
        ('黑水基地/Layer01_1', 335, 397, '173200083:201'),  # 移动升降台 C
        ('黑水基地/Layer01_3', 212, 252, '173200041:202'),  # 电子保险箱
        ('黑水基地/Layer01_4', 225, 226, '173200041:205'),  # 数据机箱
    ]
    parsed_by_id = {p.point_id: p for p in all_parsed}
    for layer_name, rx, ry, pid in route_checks:
        assert parsed_by_id[pid].layer == layer_name
        w = by_id[pid]['world']
        origin, size = bagel_layers[layer_name]
        lx, ly = world_to_layer_canvas(layer_name, w['x'], w['z'], origin, size)
        dist = ((lx - rx) ** 2 + (ly - ry) ** 2) ** 0.5
        assert dist <= 7.0, f'{pid} ({layer_name}) 偏差 {dist:.2f}px > 7px'


def test_blackwater_unified_floor_canvas_eliminates_layer_y_seam() -> None:
    """统一楼层画布消除 layers.json 中 Layer01_2 <-> Layer01_1 的 139px 纵向断层。"""
    bagel_layers = _blackwater_bagel_layers()

    # 来自 设备检修站 TOPS-默认.sample.route.json 的实录跨层步进
    o2, s2 = bagel_layers['黑水基地/Layer01_2']
    o1, s1 = bagel_layers['黑水基地/Layer01_1']
    p_l2 = layer_canvas_to_floor_canvas('黑水基地/Layer01_2', 339.0, 363.0, o2, s2)
    p_l1 = layer_canvas_to_floor_canvas('黑水基地/Layer01_1', 339.0, 224.0, o1, s1)
    unified_step = ((p_l1[0] - p_l2[0]) ** 2 + (p_l1[1] - p_l2[1]) ** 2) ** 0.5
    assert unified_step < 10.0

    # 来自 仓储区右上角-默认.sample.route.json 的实录升降台跨层步进（原始跳变 153px）
    o3, s3 = bagel_layers['黑水基地/Layer01_3']
    p_bottom = layer_canvas_to_floor_canvas('黑水基地/Layer01_1', 143.0, 383.0, o1, s1)
    p_top = layer_canvas_to_floor_canvas('黑水基地/Layer01_3', 141.0, 230.0, o3, s3)
    elev_step = ((p_top[0] - p_bottom[0]) ** 2 + (p_top[1] - p_bottom[1]) ** 2) ** 0.5
    assert elev_step < 16.0

    # 所有楼层真实原点非负，且每层至少有一张底图紧贴画布左/上边
    for floor in BLACKWATER_FLOORS:
        origins = [
            blackwater_layer_floor_origin(layer.bagel_layer_name)
            for layer in BLACKWATER_LAYERS
            if layer.floor == floor
        ]
        assert all(ox >= -1e-6 and oy >= -1e-6 for ox, oy in origins)
        assert min(ox for ox, _ in origins) == pytest.approx(0.0, abs=1e-6)
        assert min(oy for _, oy in origins) == pytest.approx(0.0, abs=1e-6)


def test_cache_legacy_fallback_and_atomic_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """新缓存目录为空时兼容回退读取 bagel_overlay 旧缓存；下载失败不破坏已有缓存。"""
    data_dir = tmp_path / 'plugin_data' / 'bagel' / 'radar'
    legacy_dir = tmp_path / 'plugin_data' / 'bagel_overlay'
    legacy_dir.mkdir(parents=True)

    janus_map = DUKE_MAPS_BY_KEY['janus']
    darkwater_map = DUKE_MAPS_BY_KEY['darkwater']
    sample_janus = {
        'points': [
            {'id': 'J-E01', 'type': 'electronic', 'label': '旧缓存点', 'x': 0.5, 'y': 0.5},
        ],
    }
    (legacy_dir / 'janus-data.json').write_text(json.dumps(sample_janus), encoding='utf-8')

    # 无新缓存时读取 legacy
    assert cache_updated_at(data_dir, janus_map, legacy_dir) is not None
    loaded = load_cached_points(data_dir, janus_map, legacy_dir)
    assert [p.point_id for p in loaded] == ['J-E01']
    # 黑水没有旧缓存
    assert load_cached_points(data_dir, darkwater_map, legacy_dir) == []
    assert cache_updated_at(data_dir, darkwater_map, legacy_dir) is None

    # 模拟下载成功写新目录，优先新缓存
    new_janus = {
        'points': [
            {'id': 'J-E99', 'type': 'electronic', 'label': '新缓存点', 'x': 0.4, 'y': 0.6},
        ],
    }
    ok_resp = Mock()
    ok_resp.json.return_value = new_janus
    ok_resp.raise_for_status.return_value = None
    monkeypatch.setattr('bagel.radar.duke_data.requests.get', lambda *a, **kw: ok_resp)
    downloaded = download_points(data_dir, janus_map)
    assert [p.point_id for p in downloaded] == ['J-E99']
    assert cache_file(data_dir, janus_map).is_file()
    assert not cache_file(data_dir, janus_map).with_suffix('.tmp').exists()
    assert [p.point_id for p in load_cached_points(data_dir, janus_map, legacy_dir)] == ['J-E99']

    # 拉到坏数据时抛 ValueError 且不覆盖已存在的新缓存
    bad_resp = Mock()
    bad_resp.json.return_value = {'points': []}
    bad_resp.raise_for_status.return_value = None
    monkeypatch.setattr('bagel.radar.duke_data.requests.get', lambda *a, **kw: bad_resp)
    with pytest.raises(ValueError, match='为空'):
        download_points(data_dir, janus_map)
    assert [p.point_id for p in load_cached_points(data_dir, janus_map, legacy_dir)] == ['J-E99']


def test_settings_clamping_and_manager_safety_helpers() -> None:
    """设置钳位、点位列表清洗、游戏窗口检测与零副作用停机均行为正确。"""
    assert clamp_radar_int(150, DEFAULT_RADAR_OPACITY, RADAR_OPACITY_MIN, RADAR_OPACITY_MAX) == 100
    assert clamp_radar_int(5, DEFAULT_RADAR_OPACITY, RADAR_OPACITY_MIN, RADAR_OPACITY_MAX) == 20
    assert clamp_radar_int(True, DEFAULT_RADAR_OPACITY, RADAR_OPACITY_MIN, RADAR_OPACITY_MAX) == 100
    assert clamp_radar_int('bad', DEFAULT_RADAR_OPACITY, RADAR_OPACITY_MIN, RADAR_OPACITY_MAX) == 100

    assert normalize_radar_kinds(['electronic', 'bad', 'electronic', 'data_chassis']) == [
        'electronic', 'data_chassis',
    ]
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
        def __init__(self, locators: object) -> None:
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """stop() 屏蔽迟到线程信号与超时安全销毁，线程异常退出自动清理浮层并复位运行态。"""
    app = _ensure_qapp()
    area = SimpleNamespace(pc_rect=Rect(1533, 206, 1734, 407))
    ctx = SimpleNamespace(
        controller=SimpleNamespace(is_game_window_ready=True),
        screen_loader=SimpleNamespace(get_area=lambda *_a: area),
        get_plugin_data_dir=lambda app_id: tmp_path / 'plugin_data' / app_id,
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

        def wait(self, _ms: int) -> bool:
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
    assert t2.parent() is None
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
