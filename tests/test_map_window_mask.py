"""有效窗口表在出生点、底图边缘和非标准裁图上的定位回归。"""

import json
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from pathlib import Path

import cv2
import numpy as np
import yaml
from PIL import Image

from bagel.route.route_walker import ELEVATOR_EXIT_RELOCATE_RADIUS
from bagel.vision.map_locator import (
    ACCEPT_SCORE,
    CENTER_SOLID_MARGIN,
    LONG_MISS_SECONDS,
    MIN_WINDOW_ENERGY,
    NEAR_RADIUS,
    MapLocator,
    MultiMapLocator,
    _valid_windows,
)

ROOT = Path(__file__).resolve().parents[1]


@cache
def _spawns_data() -> list[dict]:
    return yaml.safe_load((ROOT / 'bagel/assets/game_data/bagel/spawn_points.yml').read_text(encoding='utf-8'))['spawn_points']


def _spawn_anchors(prefix: str, difficulty: str | None = None) -> list[tuple[str, tuple[int, int], int]]:
    """按出生点清单生成限定搜索的锚点：所选地图、该难度会出现的普通出生点，半径取各点的识别半径。"""
    return [
        (item['layer'], (item['x'], item['y']), item['radius'])
        for item in _spawns_data()
        if item['layer'].startswith(prefix)
        and not item.get('rally_only', False)
        and (difficulty is None or difficulty in (item.get('difficulties') or [difficulty]))
    ]


def test_global_search_and_local_tracking(map_layers: tuple[MapLocator, ...]) -> None:
    """雅努斯出生画面全层搜索与局部追踪回归；黑水实录多分层全图搜索命中正确分块。"""
    directory = ROOT / 'docs/materials/spawn_points'
    janus_layers = [layer for layer in map_layers if layer.map_id == '雅努斯幻境']
    records = json.loads((directory / 'positions.json').read_text(encoding='utf-8'))

    # 抽代表性出生点（常规中心区 + 北侧贴边区），验证全层搜索后切入局部追踪仍一致
    def check_janus(record: dict) -> None:
        expected = record['hits'][0]
        with Image.open(directory / record['frame']) as image:
            minimap = np.asarray(image.convert('RGB'))[206:407, 1533:1734]
        locator = MultiMapLocator(janus_layers)
        for _ in range(2):
            hit = locator.locate(minimap)
            assert hit is not None
            assert (hit[0].name, hit[2]) == (expected['layer'], tuple(expected['center']))

    # 黑水实录代表样本：覆盖 Layer01_2（高亮 live）与 Layer01_1（下水道与西南仓储 live）
    all_layers = list(map_layers)
    blackwater = (
        ('maintenance_tops_live', 'Layer01_2', (298, 399)),
        ('maintenance_sewer', 'Layer01_1', (407, 193)),
        ('warehouse_sw_live', 'Layer01_1', (254, 574)),
    )

    def check_blackwater(case: tuple[str, str, tuple[int, int]]) -> None:
        name, layer, center = case
        with Image.open(directory / f'blackwater_{name}.webp') as image:
            minimap = np.asarray(image.convert('RGB'))
        hit = MultiMapLocator(all_layers).locate(minimap)
        assert hit is not None, name
        assert hit[0].name == f'黑水基地/{layer}', name
        assert np.linalg.norm(np.subtract(hit[2], center)) <= 2, name

    # 各帧只读底图，每帧独享追踪状态。同一帧的首次搜索与后续追踪仍串行。
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [pool.submit(check_janus, record) for record in (records[0], records[-1])]
        results.extend(pool.submit(check_blackwater, case) for case in blackwater)
        for result in results:
            result.result()


def test_blackwater_bright_background_keeps_tracking(map_layers: tuple[MapLocator, ...]) -> None:
    """下水道出梯后镜头对着浅色钢墙，半透明背景透出大片灰色；去掉粗块后仍应在当前层追踪上。"""
    directory = ROOT / 'docs/materials/minimap_locate'
    layer = next(item for item in map_layers if item.name == '黑水基地/Layer01_3')
    for name, center in (
        ('blackwater_sewer_exit_bright_1', (337, 246)),
        ('blackwater_sewer_exit_bright_2', (335, 244)),
        ('blackwater_sewer_exit_bright_3', (336, 246)),
    ):
        with Image.open(directory / f'{name}.webp') as image:
            minimap = np.asarray(image.convert('RGB'))
        hit = layer.locate(minimap, center, NEAR_RADIUS)
        assert hit is not None, name
        assert hit[0] >= ACCEPT_SCORE, (name, hit)
        assert np.linalg.norm(np.subtract(hit[1], center)) <= 3, (name, hit)


def test_blackwater_elevator_exit_relocates_from_wrong_layer(map_layers: tuple[MapLocator, ...]) -> None:
    """D23 出梯后追踪锁在 Layer01_2 时仍能过追踪门槛；在下一点所在层附近限定搜索才能换回 Layer01_3。"""
    with Image.open(ROOT / 'docs/materials/minimap_locate/blackwater_d23_exit_wrong_layer.webp') as image:
        minimap = np.asarray(image.convert('RGB'))
    locator = MultiMapLocator([layer for layer in map_layers if layer.map_id == '黑水基地'])
    wrong = locator.locate_at(minimap, [('黑水基地/Layer01_2', (365, 364), NEAR_RADIUS)])
    assert wrong is not None and wrong[0].name == '黑水基地/Layer01_2'
    tracked = locator.locate(minimap)
    assert tracked is not None and tracked[0].name == '黑水基地/Layer01_2'

    hit = locator.locate_at(minimap, [('黑水基地/Layer01_3', (334, 244), ELEVATOR_EXIT_RELOCATE_RADIUS)])
    assert hit is not None and hit[0].name == '黑水基地/Layer01_3'
    assert np.linalg.norm(np.subtract(hit[2], (332, 229))) <= 3, hit
    tracked = locator.locate(minimap)
    assert tracked is not None and tracked[0].name == '黑水基地/Layer01_3'


def test_outskirts_relocates_near_last_position(map_layers: tuple[MapLocator, ...]) -> None:
    """城郊两层重叠时，小地图上的图标不应挡住巴哈姆特仓库东侧的重新定位。"""
    directory = ROOT / 'docs/materials/minimap_locate'
    with Image.open(directory / 'outskirts_bahamut_east.webp') as image:
        minimap = np.asarray(image.convert('RGB'))
    locator = MultiMapLocator(list(map_layers))
    locator.lock_map('城郊幻境')
    # 日志只记了上次坐标，模拟此前跟踪到同一位置的另一层，且已进入全层搜索。
    overlap = next(i for i, layer in enumerate(map_layers) if layer.name == '城郊幻境/Custom1_1')
    locator._accept(overlap, (1.0, (1093, 718)))
    locator._last_hit_time -= LONG_MISS_SECONDS

    hit = locator.locate(minimap)
    assert hit is not None
    assert hit[0].name == '城郊幻境/05_1_0'
    assert np.linalg.norm(np.subtract(hit[2], (1093, 718))) <= 3
    tracked = locator.locate(minimap)
    assert tracked is not None and tracked[0] is hit[0] and tracked[2] == hit[2]


def test_outskirts_recovery_rejects_distant_or_covered_map(map_layers: tuple[MapLocator, ...]) -> None:
    """不能用远处的墙线或遮住小地图的解锁弹窗恢复移动。"""
    directory = ROOT / 'docs/materials'
    locator = MultiMapLocator(list(map_layers))
    locator.lock_map('城郊幻境')
    with Image.open(directory / 'minimap_locate/outskirts_bahamut_east.webp') as image:
        assert locator.locate(np.asarray(image.convert('RGB'))) is None  # 没有上次坐标
    previous = next(i for i, layer in enumerate(map_layers) if layer.name == '城郊幻境/Custom4')
    locator._accept(previous, (1.0, (1098, 208)))
    locator._last_hit_time -= LONG_MISS_SECONDS
    for path in ('minimap_locate/outskirts_bahamut_east.webp', 'keycard/minimap_unlock_covered.webp'):
        with Image.open(directory / path) as image:
            assert locator.locate(np.asarray(image.convert('RGB'))) is None


def test_spawn_baseline_anchored_search(map_layers: tuple[MapLocator, ...]) -> None:
    """三张地图全部登记出生点在锚定搜索下认回自己；异常图全层不误锁；跨地图锚点拒绝误配。"""
    directory = ROOT / 'docs/materials/spawn_points/baseline'
    spawns = {item['id']: item for item in _spawns_data()}
    regular_spawns = {sid for sid, item in spawns.items() if not item.get('rally_only', False)}
    index = json.loads((directory / 'index.json').read_text(encoding='utf-8'))
    assert {record['spawn_id'] for record in index} == regular_spawns
    assert len(_spawn_anchors('黑水基地/')) == 5 and len(_spawn_anchors('黑水基地/', '困难')) == 3

    def check_spawn(record: dict) -> None:
        spawn = spawns[record['spawn_id']]
        map_id = spawn['layer'].split('/')[0]
        layers = [layer for layer in map_layers if layer.map_id == map_id]
        with Image.open(directory / record['file']) as image:
            minimap = np.asarray(image.convert('RGB'))
        for difficulty in (None, *(spawn.get('difficulties') or ())):
            anchors = _spawn_anchors(f'{map_id}/', difficulty)
            hit = MultiMapLocator(layers).locate_at(minimap, anchors)
            assert hit is not None, (record['file'], difficulty)
            assert hit[0].name == spawn['layer'], (record['file'], difficulty)
            assert np.linalg.norm(np.subtract(hit[2], (spawn['x'], spawn['y']))) <= 2, (record['file'], difficulty)
        if record['global_search'] != 'correct':
            # 加圆心掩码后不再跨层误锁到 Layer02_1 空白处。
            hit = MultiMapLocator(layers).locate(minimap)
            assert hit is None or (
                hit[0].name == spawn['layer']
                and np.linalg.norm(np.subtract(hit[2], (spawn['x'], spawn['y']))) <= 3
            ), (record['file'], hit)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(check_spawn, index))

    # 跨地图反例：雅努斯小地图在黑水锚点下必须返回 None
    with Image.open(directory / 'janus_video_store.webp') as image:
        janus = np.asarray(image.convert('RGB'))
    assert MultiMapLocator(list(map_layers)).locate_at(janus, _spawn_anchors('黑水基地/')) is None


def test_valid_windows_matches_brute_force() -> None:
    """逐窗口计算方差，核对分批边界两侧的有效性。"""
    texture = np.zeros((96, 36), np.float32)
    texture[70:80, 16:28] = np.random.default_rng(3).normal(size=(10, 12))
    windows = np.lib.stride_tricks.sliding_window_view(texture.astype(np.float64), (21, 17))
    expected = windows.var(axis=(2, 3)) * 21 * 17 > MIN_WINDOW_ENERGY
    np.testing.assert_array_equal(_valid_windows(texture, 21, 17), expected)


def test_search_matches_integral_reference(tmp_path: Path) -> None:
    """对照旧积分图的坐标和分数，包括贴边、纯色补边和非标准窗口。"""
    rng = np.random.default_rng(17)
    pixels = np.zeros((320, 360, 4), np.uint8)
    pixels[:, :250, 3] = 255
    pixels[:80, :80, :3] = rng.integers(256, size=(80, 80, 3), dtype=np.uint8)
    pixels[200:, 150:240, :3] = rng.integers(256, size=(120, 90, 3), dtype=np.uint8)
    path = tmp_path / 'layer.png'
    Image.fromarray(pixels).save(path)
    locator = MapLocator('测试层', path, origin=(70, 90))
    base = locator._texture
    sums, squares = cv2.integral2(base, sdepth=cv2.CV_64F, sqdepth=cv2.CV_64F)
    for height, width in ((201, 201), (85, 110)):
        total = (sums[height:, width:] - sums[:-height, width:]
                 - sums[height:, :-width] + sums[:-height, :-width])
        energy = (squares[height:, width:] - squares[:-height, width:]
                  - squares[height:, :-width] + squares[:-height, :-width])
        valid = energy - total * total / (height * width) > MIN_WINDOW_ENERGY
        cy, cx = height // 2, width // 2
        valid &= locator._allowed_center[cy:cy + valid.shape[0], cx:cx + valid.shape[1]]
        dx = locator.origin[0] + width // 2 - locator._pad
        dy = locator.origin[1] + height // 2 - locator._pad
        for top, left in [(110, 110), (60, 30), (300, 250)]:
            query = base[top:top + height, left:left + width].copy()
            for x, y, radius in [(0, 0, 0), (0, 0, None), (30, 60, 80), (250, 300, 10)]:
                if radius is None:
                    center = None
                    x1, y1, x2, y2 = 0, 0, valid.shape[1], valid.shape[0]
                else:
                    center = (x + dx, y + dy)
                    x1, y1 = max(0, x - radius), max(0, y - radius)
                    x2, y2 = min(valid.shape[1], x + radius + 1), min(valid.shape[0], y + radius + 1)
                region = base[y1:y2 + height - 1, x1:x2 + width - 1]
                scores = cv2.matchTemplate(region, query, cv2.TM_CCOEFF_NORMED)
                scores[~valid[y1:y2, x1:x2] | ~np.isfinite(scores)] = -np.inf
                _, score, _, point = cv2.minMaxLoc(scores)
                expected = (score, (point[0] + x1 + dx, point[1] + y1 + dy)) if np.isfinite(score) else None
                assert locator.search_with_texture(query, center, radius) == expected


def test_center_must_stay_near_solid_map(tmp_path: Path, map_layers: tuple[MapLocator, ...]) -> None:
    """圆心超出底图不透明区外扩边界时不参与匹配，避免黑水小房间在它层空白处出假高分。"""
    rng = np.random.default_rng(7)
    pixels = np.zeros((240, 240, 4), np.uint8)
    pixels[:, 120:, 3] = 255
    pixels[:, 120:, :3] = rng.integers(256, size=(240, 120, 3), dtype=np.uint8)
    path = tmp_path / 'half.png'
    Image.fromarray(pixels).save(path)
    locator = MapLocator('半图', path, origin=(0, 0))
    void_x = 120 - CENTER_SOLID_MARGIN - 5
    void_y = 120
    lx, ly = void_x + locator._pad, void_y + locator._pad
    query = locator._texture[ly - 100:ly + 101, lx - 100:lx + 101].copy()
    assert locator.search_with_texture(query, (void_x, void_y), radius=0) is None

    edge_x = 120 - CENTER_SOLID_MARGIN
    lx_edge = edge_x + locator._pad
    query_edge = locator._texture[ly - 100:ly + 101, lx_edge - 100:lx_edge + 101].copy()
    hit_edge = locator.search_with_texture(query_edge, (edge_x, void_y), radius=0)
    assert hit_edge is not None and hit_edge[1] == (edge_x, void_y)

    layer13 = next(layer for layer in map_layers if layer.name == '黑水基地/Layer01_3')
    for gx, gy, allowed in ((102, 264, False), (141, 212, True)):
        lx = gx - layer13.origin[0] + layer13._pad
        ly = gy - layer13.origin[1] + layer13._pad
        assert bool(layer13._allowed_center[ly, lx]) is allowed, (gx, gy)
