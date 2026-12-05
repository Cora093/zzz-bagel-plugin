"""有效窗口表在出生点、底图边缘和非标准裁图上的定位回归。"""

import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from bagel.vision.map_locator import (
    ACCEPT_SCORE,
    CENTER_SOLID_MARGIN,
    MIN_WINDOW_ENERGY,
    NEAR_RADIUS,
    MapLocator,
    MultiMapLocator,
    _valid_windows,
    load_map_locators,
)


def test_recorded_spawn_coordinates() -> None:
    """五张出生画面的全层搜索和随后局部追踪都应回到已知位置。"""
    directory = Path(__file__).resolve().parents[1] / 'docs/materials/spawn_points'
    layers = load_map_locators(map_id='雅努斯幻境')
    for record in json.loads((directory / 'positions.json').read_text(encoding='utf-8')):
        expected = record['hits'][0]
        with Image.open(directory / record['frame']) as image:
            minimap = np.asarray(image.convert('RGB'))[206:407, 1533:1734]
        locator = MultiMapLocator(layers)
        for _ in range(2):
            hit = locator.locate(minimap)
            assert hit is not None
            assert (hit[0].name, hit[2]) == (expected['layer'], tuple(expected['center']))


def test_blackwater_spawn_minimaps() -> None:
    """黑水实录中导航点较亮，五个出生点在全图搜索中仍应匹配自己的分块。"""
    directory = Path(__file__).resolve().parents[1] / 'docs/materials/spawn_points'
    layers = load_map_locators()
    for name, layer, center in (
        ('maintenance_tops', 'Layer01_2', (300, 399)),
        ('maintenance_sewer', 'Layer01_1', (407, 193)),
        ('maintenance_tops_live', 'Layer01_2', (298, 399)),
        ('warehouse_sw_live', 'Layer01_1', (254, 574)),
        ('maintenance_d23', 'Layer01_1', (373, 211)),
        ('warehouse_ne', 'Layer01_1', (349, 485)),
        ('warehouse_sw', 'Layer01_1', (254, 574)),
    ):
        with Image.open(directory / f'blackwater_{name}.webp') as image:
            minimap = np.asarray(image.convert('RGB'))
        hit = MultiMapLocator(layers).locate(minimap)
        assert hit is not None, name
        assert hit[0].name == f'黑水基地/{layer}', name
        assert np.linalg.norm(np.subtract(hit[2], center)) <= 2, name


@pytest.mark.parametrize(('name', 'center'), [
    ('blackwater_sewer_exit_bright_1', (337, 246)),
    ('blackwater_sewer_exit_bright_2', (335, 244)),
    ('blackwater_sewer_exit_bright_3', (336, 246)),
])
def test_blackwater_bright_background_keeps_tracking(name: str, center: tuple[int, int]) -> None:
    """下水道出梯后镜头对着浅色钢墙，半透明背景透出大片灰色；去掉粗块后仍应在当前层追踪上。"""
    directory = Path(__file__).resolve().parents[1] / 'docs/materials/minimap_locate'
    with Image.open(directory / f'{name}.webp') as image:
        minimap = np.asarray(image.convert('RGB'))
    layer = next(item for item in load_map_locators(map_id='黑水基地') if item.name == '黑水基地/Layer01_3')
    hit = layer.locate(minimap, center, NEAR_RADIUS)
    assert hit is not None
    assert hit[0] >= ACCEPT_SCORE, hit
    assert np.linalg.norm(np.subtract(hit[1], center)) <= 3, hit


def _spawn_anchors(prefix: str, difficulty: str | None = None) -> list[tuple[str, tuple[int, int], int]]:
    """按出生点清单生成限定搜索的锚点：所选地图、该难度会出现的出生点，半径取各点的识别半径。"""
    import yaml

    root = Path(__file__).resolve().parents[1]
    spawns = yaml.safe_load((root / 'bagel/assets/game_data/bagel/spawn_points.yml').read_text(encoding='utf-8'))
    return [
        (item['layer'], (item['x'], item['y']), item['radius'])
        for item in spawns['spawn_points']
        if item['layer'].startswith(prefix)
        and (difficulty is None or difficulty in (item.get('difficulties') or [difficulty]))
    ]


def test_blackwater_spawn_anchored_search() -> None:
    """在登记出生点附近比较：实机仓储区右上角全层搜索会落到别的分块，限定搜索应认回自己的出生点。"""
    directory = Path(__file__).resolve().parents[1] / 'docs/materials/spawn_points'
    anchors = _spawn_anchors('黑水基地/')
    hard = _spawn_anchors('黑水基地/', '困难')
    assert len(anchors) == 5 and len(hard) == 3
    layers = load_map_locators()
    for name, center in (
        ('maintenance_tops', (299, 399)),
        ('maintenance_tops_live', (299, 399)),
        ('maintenance_sewer', (407, 193)),
        ('maintenance_d23', (373, 211)),
        ('warehouse_ne', (349, 485)),
        ('warehouse_ne_live', (349, 485)),
        ('warehouse_sw', (253, 574)),
        ('warehouse_sw_live', (253, 574)),
    ):
        with Image.open(directory / f'blackwater_{name}.webp') as image:
            minimap = np.asarray(image.convert('RGB'))
        for candidates in (anchors, hard) if name.startswith('maintenance') else (anchors,):
            hit = MultiMapLocator(layers).locate_at(minimap, candidates)
            assert hit is not None, name
            assert np.linalg.norm(np.subtract(hit[2], center)) <= 3, name

    with Image.open(directory / 'blackwater_warehouse_ne_live.webp') as image:
        minimap = np.asarray(image.convert('RGB'))
    # 圆心限定在底图有效区后，全层搜索不再误锁到其他分块；限定出生点搜索仍能认回自己。
    hit = MultiMapLocator(layers).locate(minimap)
    assert hit is None or np.linalg.norm(np.subtract(hit[2], (349, 485))) <= 3

    record = json.loads((directory / 'positions.json').read_text(encoding='utf-8'))[0]
    with Image.open(directory / record['frame']) as image:
        janus = np.asarray(image.convert('RGB'))[206:407, 1533:1734]
    assert MultiMapLocator(layers).locate_at(janus, anchors) is None


def test_janus_spawn_anchored_search() -> None:
    """雅努斯五张出生画面在全部登记出生点附近比较时，都应认回自己的位置。"""
    directory = Path(__file__).resolve().parents[1] / 'docs/materials/spawn_points'
    anchors = _spawn_anchors('雅努斯幻境/')
    layers = load_map_locators(map_id='雅努斯幻境')
    for record in json.loads((directory / 'positions.json').read_text(encoding='utf-8')):
        expected = record['hits'][0]
        with Image.open(directory / record['frame']) as image:
            minimap = np.asarray(image.convert('RGB'))[206:407, 1533:1734]
        hit = MultiMapLocator(layers).locate_at(minimap, anchors)
        assert hit is not None, record['frame']
        assert hit[0].name == expected['layer'], record['frame']
        assert np.linalg.norm(np.subtract(hit[2], expected['center'])) <= 2, record['frame']


def test_spawn_baseline_anchored_search() -> None:
    """三张地图每个登记出生点的实机小地图，在本局会出现的出生点附近比较时，都应认回自己。"""
    import yaml

    root = Path(__file__).resolve().parents[1]
    directory = root / 'docs/materials/spawn_points/baseline'
    spawns = {
        item['id']: item
        for item in yaml.safe_load(
            (root / 'bagel/assets/game_data/bagel/spawn_points.yml').read_text(encoding='utf-8')
        )['spawn_points']
    }
    index = json.loads((directory / 'index.json').read_text(encoding='utf-8'))
    assert {record['spawn_id'] for record in index} == set(spawns)
    layers: dict[str, list[MapLocator]] = {}
    for record in index:
        spawn = spawns[record['spawn_id']]
        map_id = spawn['layer'].split('/')[0]
        layers.setdefault(map_id, load_map_locators(map_id=map_id))
        with Image.open(directory / record['file']) as image:
            minimap = np.asarray(image.convert('RGB'))
        for difficulty in (None, *(spawn.get('difficulties') or ())):
            anchors = _spawn_anchors(f'{map_id}/', difficulty)
            hit = MultiMapLocator(layers[map_id]).locate_at(minimap, anchors)
            assert hit is not None, (record['file'], difficulty)
            assert hit[0].name == spawn['layer'], (record['file'], difficulty)
            assert np.linalg.norm(np.subtract(hit[2], (spawn['x'], spawn['y']))) <= 2, (record['file'], difficulty)
        if record['global_search'] != 'correct':
            # 旧版无圆心掩码时全层搜索会误锁到 Layer02_1 空白处，加掩码后应不再跨层误锁。
            hit = MultiMapLocator(layers[map_id]).locate(minimap)
            assert hit is None or (
                hit[0].name == spawn['layer']
                and np.linalg.norm(np.subtract(hit[2], (spawn['x'], spawn['y']))) <= 3
            ), (record['file'], hit)


def test_valid_windows_matches_brute_force() -> None:
    """逐窗口计算方差，核对分批边界两侧的有效性。"""
    texture = np.zeros((96, 36), np.float32)
    texture[70:80, 16:28] = np.random.default_rng(3).normal(size=(10, 12))
    windows = np.lib.stride_tricks.sliding_window_view(texture.astype(np.float64), (21, 17))
    expected = windows.var(axis=(2, 3)) * 21 * 17 > MIN_WINDOW_ENERGY
    np.testing.assert_array_equal(_valid_windows(texture, 21, 17), expected)


@pytest.mark.parametrize(('height', 'width'), [(201, 201), (85, 110)])
def test_search_matches_integral_reference(tmp_path: Path, height: int, width: int) -> None:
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
    total = (sums[height:, width:] - sums[:-height, width:]
             - sums[height:, :-width] + sums[:-height, :-width])
    energy = (squares[height:, width:] - squares[:-height, width:]
              - squares[height:, :-width] + squares[:-height, :-width])
    valid = energy - total * total / (height * width) > MIN_WINDOW_ENERGY
    cy, cx = height // 2, width // 2
    valid &= locator._allowed_center[cy:cy + valid.shape[0], cx:cx + valid.shape[1]]
    # 将候选窗口左上角换为地图上的圆心坐标。
    dx = locator.origin[0] + width // 2 - locator._pad
    dy = locator.origin[1] + height // 2 - locator._pad
    for top, left in [(110, 110), (60, 30), (300, 250)]:
        query = base[top:top + height, left:left + width].copy()
        # 左上角这个单点，201×201 能覆盖纹理，85×110 完全落在补边内。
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


def test_center_must_stay_near_solid_map(tmp_path: Path) -> None:
    """圆心超出底图不透明区外扩边界时不参与匹配，避免黑水小房间在它层空白处出假高分。"""
    rng = np.random.default_rng(7)
    pixels = np.zeros((240, 240, 4), np.uint8)
    # 只在右半块画实心纹理；左半块 (x < 120) 全透明。
    pixels[:, 120:, 3] = 255
    pixels[:, 120:, :3] = rng.integers(256, size=(240, 120, 3), dtype=np.uint8)
    path = tmp_path / 'half.png'
    Image.fromarray(pixels).save(path)
    locator = MapLocator('半图', path, origin=(0, 0))
    # 取圆心在透明区 x = 120 - CENTER_SOLID_MARGIN - 5 处的窗口（窗口右半仍含大量纹理）。
    void_x = 120 - CENTER_SOLID_MARGIN - 5
    void_y = 120
    lx = void_x + locator._pad
    ly = void_y + locator._pad
    query = locator._texture[ly - 100:ly + 101, lx - 100:lx + 101].copy()
    assert locator.search_with_texture(query, (void_x, void_y), radius=0) is None
    # 圆心在实心边缘外扩范围内仍可命中。
    edge_x = 120 - CENTER_SOLID_MARGIN
    lx_edge = edge_x + locator._pad
    query_edge = locator._texture[ly - 100:ly + 101, lx_edge - 100:lx_edge + 101].copy()
    hit_edge = locator.search_with_texture(query_edge, (edge_x, void_y), radius=0)
    assert hit_edge is not None and hit_edge[1] == (edge_x, void_y)

    # 黑水 Layer01_3 西侧透明空白 (102, 264)（距实心 16px）已从有效圆心表中剔除，
    # 而南侧电梯出梯位 (141, 212)（距实心 11px）仍在允许范围内。
    layer13 = next(layer for layer in load_map_locators(map_id='黑水基地') if layer.name == '黑水基地/Layer01_3')
    for gx, gy, allowed in ((102, 264, False), (141, 212, True)):
        lx = gx - layer13.origin[0] + layer13._pad
        ly = gy - layer13.origin[1] + layer13._pad
        assert bool(layer13._allowed_center[ly, lx]) is allowed, (gx, gy)
