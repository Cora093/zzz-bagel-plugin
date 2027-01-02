"""大地图按 (map_id, floor) 建画布、黑水北朝上 拼接、配准与 MapLocator.floor 单测。"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from bagel.radar.bigmap_registration import (
    OPEN_PROBES,
    SCREEN_HEIGHT,
    SCREEN_WIDTH,
    BigMapRegistrar,
    build_canvas_masks_from_locators,
    is_big_map_open,
)
from bagel.radar.marker_data import layer_placements, load_points
from bagel.radar.radar_thread import locator_hit_to_frame
from bagel.vision.map_locator import load_map_locators

REPO_DIR = Path(__file__).resolve().parents[1]


def _synthesize_bigmap_screen(
    canvas: np.ndarray, scale: float, tx: float, ty: float, *, with_probe: bool = True,
) -> np.ndarray:
    """按给定缩放平移合成一张 1080p RGB 大地图截图（深色可行走区 + 浅灰背景）。"""
    warp = np.array([[scale, 0.0, tx], [0.0, scale, ty]], dtype=np.float32)
    warped = cv2.warpAffine(
        canvas, warp, (SCREEN_WIDTH, SCREEN_HEIGHT), flags=cv2.INTER_LINEAR,
    )
    screen = np.full((SCREEN_HEIGHT, SCREEN_WIDTH, 3), 215, dtype=np.uint8)
    screen[warped > 0.5] = (45, 48, 54)
    if with_probe:
        left, top, right, bottom = OPEN_PROBES[0]
        screen[top:bottom, left:right] = (30, 160, 240)
    return screen


def test_map_locator_loads_floor_for_all_32_layers() -> None:
    """load_map_locators 正确暴露全部 32 层的 floor 字段且兼容单层地图。"""
    locators = load_map_locators()
    assert len(locators) == 32

    janus = [item for item in locators if item.map_id == '雅努斯幻境']
    suburbs = [item for item in locators if item.map_id == '城郊幻境']
    blackwater = [item for item in locators if item.map_id == '黑水基地']
    assert len(janus) == 10 and all(item.floor == '' for item in janus)
    assert len(suburbs) == 13 and all(item.floor == '' for item in suburbs)
    assert len(blackwater) == 9

    by_name = {item.name: item for item in blackwater}
    for i in range(1, 5):
        assert by_name[f'黑水基地/Layer01_{i}'].floor == '能源层'
    for i in range(1, 4):
        assert by_name[f'黑水基地/Layer02_{i}'].floor == '实验层'
    for i in range(1, 3):
        assert by_name[f'黑水基地/Layer03_{i}'].floor == '阿塔庄园'

    # locator_hit_to_frame 对黑水转换到统一楼层画布，对雅努斯透传原始坐标
    j_hit = janus[0]
    j_frame = locator_hit_to_frame(j_hit, (822, 348), 10.0)
    assert (j_frame.map_id, j_frame.floor, j_frame.layer, j_frame.position) == (
        '雅努斯幻境', '', j_hit.name, (822.0, 348.0),
    )

    bw_hit = by_name['黑水基地/Layer01_2']
    bw_frame = locator_hit_to_frame(bw_hit, (299, 399), 12.0)
    assert bw_frame.map_id == '黑水基地'
    assert bw_frame.floor == '能源层'
    assert bw_frame.layer == '黑水基地/Layer01_2'
    # TOPS 出生点在能源层统一画布上落在北半区（y ≈ 214），不再落到反转后的 399
    assert 190.0 < bw_frame.position[0] < 230.0
    assert 190.0 < bw_frame.position[1] < 240.0


def test_build_canvas_masks_separates_blackwater_floors_with_north_up_origins() -> None:
    """build_canvas_masks_from_locators 输出 5 张 (map_id, floor) 画布，黑水按真实北朝上坐标拼接。"""
    locators = load_map_locators()
    canvases = build_canvas_masks_from_locators(locators)

    expected_keys = {
        ('雅努斯幻境', ''),
        ('城郊幻境', ''),
        ('黑水基地', '能源层'),
        ('黑水基地', '实验层'),
        ('黑水基地', '阿塔庄园'),
    }
    assert set(canvases) == expected_keys
    for key, mask in canvases.items():
        assert mask.dtype == np.float32
        assert float(mask.sum()) > 1000.0, f'{key} 实心区域过小'

    # 校验黑水三层画布尺寸与北朝上 相对排布（Layer01_2 在 Layer01_3 北侧，而非 layers.json 中的南侧）
    assert canvases[('黑水基地', '能源层')].shape == (540, 332)
    assert canvases[('黑水基地', '实验层')].shape == (1038, 670)
    assert canvases[('黑水基地', '阿塔庄园')].shape == (320, 194)

    placements = layer_placements()
    positions = {item.name: placements[item.name].project(*item.origin) for item in locators}
    assert positions['黑水基地/Layer01_1'] == (0, 0)
    assert positions['黑水基地/Layer01_2'] == (185, 154)
    assert positions['黑水基地/Layer01_3'] == (0, 258)
    assert positions['黑水基地/Layer02_1'] == (0, 0)
    assert positions['黑水基地/Layer02_2'] == (58, 211)
    assert positions['黑水基地/Layer02_3'] == (130, 780)


def test_bigmap_registration_on_synthetic_blackwater_floor() -> None:
    """在合成的黑水「能源层」1080p 大地图上，能识别开启、配准命中能源层并把点位准确投影。"""
    bw_locators = load_map_locators(map_id='黑水基地')
    canvases = build_canvas_masks_from_locators(bw_locators)
    registrar = BigMapRegistrar(canvases)
    assert set(registrar.canvas_keys) == {('黑水基地', floor) for floor in ('能源层', '实验层', '阿塔庄园')}
    assert registrar.map_ids == ['黑水基地']

    energy_canvas = canvases[('黑水基地', '能源层')]
    true_scale, true_tx, true_ty = 1.5, 660.0, 140.0
    screen = _synthesize_bigmap_screen(energy_canvas, true_scale, true_tx, true_ty, with_probe=True)
    assert is_big_map_open(screen) is True
    assert is_big_map_open(_synthesize_bigmap_screen(energy_canvas, true_scale, true_tx, true_ty, with_probe=False)) is False

    pose = registrar.register(screen, hint_key=('黑水基地', '能源层'))
    assert pose is not None
    assert pose.map_id == '黑水基地'
    assert pose.floor == '能源层'
    assert pose.score >= 0.85

    # 用能源层全部标记核对投影误差。
    energy_pts = [p for p in load_points()['黑水基地'] if p.floor == '能源层']
    assert len(energy_pts) == 124
    errors = []
    for pt in energy_pts:
        px, py = pose.project(pt.x, pt.y)
        gx, gy = true_scale * pt.x + true_tx, true_scale * pt.y + true_ty
        errors.append(((px - gx) ** 2 + (py - gy) ** 2) ** 0.5)
    assert max(errors) < 5.0

    # 静止帧走快速缓存路径，小幅平移走追踪路径
    pose_static = registrar.register(screen, previous=pose)
    assert pose_static is not None and pose_static.canvas_key == ('黑水基地', '能源层')

    panned = _synthesize_bigmap_screen(energy_canvas, true_scale, true_tx + 18.0, true_ty - 12.0)
    pose_panned = registrar.register(panned, previous=pose_static)
    assert pose_panned is not None
    assert pose_panned.canvas_key == ('黑水基地', '能源层')
    px2, py2 = pose_panned.project(150.0, 250.0)
    gx2, gy2 = true_scale * 150.0 + (true_tx + 18.0), true_scale * 250.0 + (true_ty - 12.0)
    assert ((px2 - gx2) ** 2 + (py2 - gy2) ** 2) ** 0.5 < 5.0


def test_floor_transitions_and_slow_pan(map_layers) -> None:
    """连续走完三个楼层间的六种切换，再逐像素拖动小面积楼层。"""
    canvases = build_canvas_masks_from_locators(map_layers)
    registrar = BigMapRegistrar(canvases)
    pose = None
    for floor in ('阿塔庄园', '能源层', '实验层', '阿塔庄园', '实验层', '能源层', '阿塔庄园'):
        key = ('黑水基地', floor)
        canvas = canvases[key]
        tx, ty = round(890 - canvas.shape[1] * 0.75), round(550 - canvas.shape[0] * 0.75)
        screen = _synthesize_bigmap_screen(canvas, 1.5, tx, ty)
        pose = registrar.register(screen, pose)
        assert pose is not None and pose.canvas_key == key
        np.testing.assert_allclose(pose.project(100, 150), (tx + 150, ty + 225), atol=4)
    for dx in range(1, 33):
        screen = _synthesize_bigmap_screen(canvas, 1.5, tx + dx, ty)
        pose = registrar.register(screen, pose)
        assert pose is not None and pose.canvas_key == key
    pose = registrar.register(screen, pose)
    assert pose is not None
    np.testing.assert_allclose(pose.project(100, 150), (tx + 182, ty + 225), atol=3)


def test_real_opening_screen_and_ambiguous_layers(map_layers) -> None:
    canvases = build_canvas_masks_from_locators(map_layers)
    screen = cv2.imdecode(np.fromfile(REPO_DIR / 'docs/materials/screens/hud_big_map.webp', np.uint8), 1)
    rgb = cv2.cvtColor(screen, cv2.COLOR_BGR2RGB)
    assert is_big_map_open(rgb)
    pose = BigMapRegistrar(canvases).register(rgb)
    assert pose is not None and pose.map_id == '雅努斯幻境' and pose.score > 0.8
    canvas = canvases['黑水基地', '能源层']
    same = {('黑水基地', floor): canvas for floor in ('能源层', '实验层')}
    sample = _synthesize_bigmap_screen(canvas, 1.5, 660, 140)
    assert BigMapRegistrar(same).register(sample) is None
    cancelled = BigMapRegistrar(canvases, cancelled=lambda: True)
    assert not cancelled._coarse_entries
    assert cancelled.register(rgb) is None
