"""镜头朝向识别在朝向素材上的回归。"""

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from bagel.vision.minimap_angle import analyze

DIRECTORY = Path(__file__).resolve().parents[1] / 'docs/materials/minimap_heading'
FRAMES: list[dict] = json.loads((DIRECTORY / 'frames.json').read_text(encoding='utf-8'))
KNOWN_MISREADS = {'none_elevator_fade.webp'}
"""文档「已知限制」里记录的误读图，本测试不要求它返回 None。"""


def _read(file: str) -> float | None:
    with Image.open(DIRECTORY / file) as image:
        return analyze(np.asarray(image.convert('RGB')))[2]


def _error(angle: float, reference: float) -> float:
    return abs((angle - reference + 180.0) % 360.0 - 180.0)


def test_fitted_references_keep_baseline() -> None:
    """有拟合参考方向的 50 张图与换严门前一致：yellowbg_234 越过污染线，但两门读数差不到 15 度，不换门。"""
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


@pytest.mark.parametrize(
    'record', [r for r in FRAMES if r['scene'] == 'poster'], ids=lambda r: r['file'],
)
def test_yellow_poster_background(record: dict) -> None:
    """黄色海报整片落进黄门时，换严门后仍读到扇区方向。参考方向是估计值，留 10 度余量。"""
    angle = _read(record['file'])
    assert angle is not None
    assert _error(angle, record['reference']) <= 10.0


@pytest.mark.parametrize(
    'record',
    [r for r in FRAMES if r['reference'] is None and r['file'] not in KNOWN_MISREADS],
    ids=lambda r: r['file'],
)
def test_no_minimap_returns_none(record: dict) -> None:
    """没有小地图的画面读不到朝向。"""
    assert _read(record['file']) is None

def test_only_outer_yellow_retains_full_image_gate() -> None:
    """只有采样圈外有黄时保留原有的零分投票；整张图无黄才是无方向。"""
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
    """从 ``haloicon_057`` 抠出图标和光环像素，返回相对光环圆心的偏移与颜色。

    取图标本体的方框（含黑描边）和圆内通过 H 14~34 的像素；去掉角色箭头附近
    和左上方扇区所在的部分，只留图标与光环。
    """
    with Image.open(DIRECTORY / HALO_ICON_FILE) as image:
        rgb = np.asarray(image.convert('RGB'))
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


def test_halo_icon_frame() -> None:
    """黑水基地带光环的图标旁，扇区方向仍读对。参考方向是估计值，留 10 度余量。"""
    angle = _read(HALO_ICON_FILE)
    assert angle is not None
    assert _error(angle, 57) <= 10.0


def test_halo_icon_beside_sector_does_not_pull_heading() -> None:
    """图标在扇区侧面或后方时不把读数拉过去。

    把 ``haloicon_057`` 的图标贴到 50 张拟合参考图上，放在偏离参考方向 75~285 度的 8 个方位。
    黄门上限 34、不限亮度时，各方位误差 90 分位最高约 67 度；现在不超过 12 度。
    图标压在扇区边缘（偏离 45 度以内）时会挖掉一块扇区，误差仍可能到 20 度，见文档已知限制。
    """
    icon = _halo_icon_pixels()
    fitted = [r for r in FRAMES if r['reference'] is not None and 'fit' in r]
    for offset in range(75, 286, 30):
        errors = []
        for record in fitted:
            with Image.open(DIRECTORY / record['file']) as image:
                rgb = np.asarray(image.convert('RGB'))
            angle = analyze(_with_halo_icon(rgb, record['reference'] + offset, icon))[2]
            errors.append(180.0 if angle is None else _error(angle, record['reference']))
        assert float(np.percentile(errors, 90)) <= 12.0, offset
