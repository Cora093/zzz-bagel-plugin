"""镜头朝向识别在朝向素材上的回归。"""

import json
from functools import cache
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from bagel.vision.minimap_angle import analyze

DIRECTORY = Path(__file__).resolve().parents[1] / 'docs/materials/minimap_heading'
FRAMES: list[dict] = json.loads((DIRECTORY / 'frames.json').read_text(encoding='utf-8'))
KNOWN_MISREADS = {'none_elevator_fade.webp'}
"""文档「已知限制」里记录的误读图，本测试不要求它返回 None。"""


@cache
def _load_rgb(file: str) -> np.ndarray:
    with Image.open(DIRECTORY / file) as image:
        return np.asarray(image.convert('RGB'))


def _read(file: str) -> float | None:
    return analyze(_load_rgb(file))[2]


def _error(angle: float, reference: float) -> float:
    return abs((angle - reference + 180.0) % 360.0 - 180.0)


def test_fitted_references_keep_baseline() -> None:
    """50 张拟合参考图的平均误差和最大误差均须满足原有上限。"""
    errors = []
    for record in FRAMES:
        if record['reference'] is None or 'fit' not in record:
            continue
        angle = _read(record['file'])
        assert angle is not None, record['file']
        errors.append(_error(angle, record['reference']))
    assert len(errors) == 50
    assert float(np.mean(errors)) <= 1.25
    assert max(errors) <= 7.8


def test_yellow_poster_background() -> None:
    """黄色海报整片落进黄门时，换严门后仍读到扇区方向。参考方向是估计值，留 10 度余量。"""
    posters = [r for r in FRAMES if r['scene'] == 'poster']
    assert posters
    for record in posters:
        angle = _read(record['file'])
        assert angle is not None, record['file']
        assert _error(angle, record['reference']) <= 10.0, record['file']


def test_no_minimap_and_outer_yellow_gate() -> None:
    """没有小地图的画面读不到朝向；只有采样圈外有黄时保留零分投票，整图无黄才返回 None。"""
    empty_frames = [r for r in FRAMES if r['reference'] is None and r['file'] not in KNOWN_MISREADS]
    assert empty_frames
    for record in empty_frames:
        assert _read(record['file']) is None, record['file']

    assert analyze(np.empty((0, 0, 3), np.uint8))[2] is None
    screen = np.zeros((201, 201, 3), np.uint8)
    assert analyze(screen)[2] is None
    screen[0, 0] = (200, 160, 0)  # 色相 24、亮度 200，在黄门内
    assert analyze(screen)[2] is not None


HALO_ICON_FILE = 'haloicon_057.webp'
HALO_ICON_CENTER: tuple[int, int] = (118, 116)
"""``haloicon_057`` 里图标光环的圆心（裁剪图坐标），距角色约 24 像素。"""

HALO_ICON_RADIUS = 29
"""光环外径，取图标时只看这个圆内。"""


def _halo_icon_pixels() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """从 ``haloicon_057`` 抠出图标和光环像素，返回相对光环圆心的偏移与颜色。"""
    rgb = _load_rgb(HALO_ICON_FILE)
    cx, cy = HALO_ICON_CENTER
    radius = HALO_ICON_RADIUS
    patch = rgb[cy - radius:cy + radius + 1, cx - radius:cx + radius + 1]
    hue = np.asarray(Image.fromarray(patch).convert('HSV'))[:, :, 0].astype(float) * 180 / 255
    dy, dx = np.mgrid[-radius:radius + 1, -radius:radius + 1]
    inside = dx ** 2 + dy ** 2 <= radius ** 2
    core = (np.abs(dx) <= 11) & (np.abs(dy) <= 10)
    yellow = (hue >= 14) & (hue <= 34)
    near_player = np.hypot(dx + cx - 100, dy + cy - 100) <= 14
    cone = (dx < -8) & (dy < -8)
    take = inside & (core | yellow) & ~near_player & ~cone
    return dx[take], dy[take], patch[take]


def _with_halo_icon(rgb: np.ndarray, direction: float, icon: tuple[np.ndarray, np.ndarray, np.ndarray]) -> np.ndarray:
    """把图标贴到角色的 ``direction`` 方向上，与角色距离同原图。"""
    dx, dy, colors = icon
    distance = float(np.hypot(HALO_ICON_CENTER[0] - 100, HALO_ICON_CENTER[1] - 100))
    cx = int(round(100 + distance * np.cos(np.radians(direction))))
    cy = int(round(100 - distance * np.sin(np.radians(direction))))
    out = rgb.copy()
    ys, xs = dy + cy, dx + cx
    ok = (ys >= 0) & (ys < rgb.shape[0]) & (xs >= 0) & (xs < rgb.shape[1])
    out[ys[ok], xs[ok]] = colors[ok]
    return out


def test_halo_icon_beside_sector_does_not_pull_heading() -> None:
    """原图带光环图标及贴到 50 张参考图的 8 个侧/后方位时，均不把读数拉偏。"""
    halo_angle = _read(HALO_ICON_FILE)
    assert halo_angle is not None and _error(halo_angle, 57) <= 10.0

    icon = _halo_icon_pixels()
    fitted = [r for r in FRAMES if r['reference'] is not None and 'fit' in r]
    for offset in range(75, 286, 30):
        errors = []
        for record in fitted:
            angle = analyze(_with_halo_icon(_load_rgb(record['file']), record['reference'] + offset, icon))[2]
            errors.append(180.0 if angle is None else _error(angle, record['reference']))
        assert float(np.percentile(errors, 90)) <= 12.0, offset


def _sector_geometry(heading: int) -> tuple[float, np.ndarray, np.ndarray, np.ndarray]:
    """按拟合顶点生成理想扇区和相对坐标。"""
    y, x = np.mgrid[:201, :201]
    theta = np.radians(heading)
    dx = x - 99.92 - 2.83 * np.cos(theta)
    dy = 99.28 - y - 2.83 * np.sin(theta)
    delta = (np.degrees(np.arctan2(dy, dx)) - heading + 180) % 360 - 180
    sector = (np.abs(delta) <= 58.35) & (np.hypot(dx, dy) <= 45)
    return theta, dx, dy, sector


def test_sector_with_one_obscured_edge() -> None:
    """转动扇区，在左、右边线上分别覆盖高亮图标，包含跨过 0 度的方向。"""
    for heading in range(0, 360, 30):
        theta, dx, dy, sector = _sector_geometry(heading)
        for side in (-1, 1):
            rgb = np.zeros((201, 201, 3), np.uint8)
            rgb[sector] = (120, 96, 32)
            edge = theta + side * np.radians(58.35)
            icon = np.hypot(dx - 25 * np.cos(edge), dy - 25 * np.sin(edge)) <= 15
            rgb[icon] = (250, 255, 28)
            angle = analyze(rgb)[2]
            assert angle is not None and _error(angle, heading) <= 3, (heading, side, angle)


def test_sector_near_center_and_dark_ring_occlusion() -> None:
    """近中心亮圈遮挡内圈、低亮暗环压边时仍能稳健校正。"""
    for heading in range(0, 360, 45):
        theta, dx, dy, sector = _sector_geometry(heading)
        for side in (-1, 1):
            # 1) 近中心亮圈（距中心 13 像素、偏离中线 35 度），外段边线仍清晰。
            rgb = np.zeros((201, 201, 3), np.uint8)
            rgb[sector] = (120, 96, 32)
            near = theta + side * np.radians(35)
            d_near = np.hypot(dx - 13 * np.cos(near), dy - 13 * np.sin(near))
            rgb[d_near <= 13] = (255, 235, 22)
            angle = analyze(rgb)[2]
            assert angle is not None and _error(angle, heading) <= 3, ('near', heading, side, angle)

            # 2) 低亮暗环（暗描边 + 低亮金环 + 暗内芯）压在单侧边线上。
            rgb = np.zeros((201, 201, 3), np.uint8)
            rgb[sector] = (120, 96, 32)
            edge = theta + side * np.radians(53)
            d_ring = np.hypot(dx - 25 * np.cos(edge), dy - 25 * np.sin(edge))
            rgb[d_ring <= 16] = (12, 15, 14)
            rgb[d_ring <= 13] = (157, 130, 28)
            rgb[d_ring <= 10] = (40, 39, 29)
            angle = analyze(rgb)[2]
            assert angle is not None and _error(angle, heading) <= 3, ('dark_ring', heading, side, angle)


def test_warm_background_with_obscured_inner_sector() -> None:
    """底色和扇区都在黄门内，近中心遮挡拉偏滑窗，外段仍有色度差。"""
    for heading in range(0, 360, 45):
        theta, dx, dy, sector = _sector_geometry(heading)
        for side in (-1, 1):
            rgb = np.full((201, 201, 3), (90, 78, 50), np.uint8)
            rgb[sector] = (155, 132, 52)
            near = theta + side * np.radians(35)
            rgb[np.hypot(dx - 13 * np.cos(near), dy - 13 * np.sin(near)) <= 13] = (255, 235, 22)
            angle = analyze(rgb)[2]
            assert angle is not None and _error(angle, heading) <= 3, (heading, side, angle)


def test_thin_ring_on_one_edge_without_outer_rays() -> None:
    """灰芯窄环只遮一侧，裁到 99 像素使外延射线无法参与纠偏。"""
    for heading in range(0, 360, 45):
        theta, dx, dy, sector = _sector_geometry(heading)
        for side in (-1, 1):
            rgb = np.zeros((201, 201, 3), np.uint8)
            rgb[sector] = (120, 96, 32)
            edge = theta + side * np.radians(53)
            radius = np.hypot(dx - 25 * np.cos(edge), dy - 25 * np.sin(edge))
            rgb[radius <= 13] = (18, 18, 18)
            rgb[radius <= 10] = (155, 165, 38)
            rgb[radius <= 7] = (35, 35, 35)
            angle = analyze(rgb[51:150, 51:150])[2]
            assert angle is not None and _error(angle, heading) <= 3, (heading, side, angle)


@pytest.mark.parametrize('file', [
    'redbg_296.webp',  # 光环遮挡严重，粗读数仍有部分边线支持。
    'pink_282.webp',  # 一侧边线完全被盖住，只剩对侧强边。
])
def test_halo_icon_pulls_heading_beyond_local_search(file: str) -> None:
    """图标压在扇区左缘，滑窗读数偏出局部搜索范围时仍能找回朝向。"""
    reference = next(row['reference'] for row in FRAMES if row['file'] == file)
    rgb = _with_halo_icon(_load_rgb(file), reference + 45, _halo_icon_pixels())
    angle = analyze(rgb)[2]
    assert angle is not None and _error(angle, reference) <= 3, angle


def test_strong_background_edges_without_yellow_core() -> None:
    """后方橙红色背景有两条强边，但内部缺少扇区黄色，不能取代正前方的暗扇区。"""
    rgb = np.zeros((201, 201, 3), np.uint8)
    rgb[_sector_geometry(0)[3]] = (30, 24, 18)
    rgb[_sector_geometry(180)[3]] = (150, 45, 10)
    angle = analyze(rgb)[2]
    assert angle is not None and _error(angle, 0) <= 3, angle
