"""镜头朝向识别在朝向素材上的回归。"""

import json
from functools import cache
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from bagel.vision import minimap_angle
from bagel.vision.minimap_angle import analyze

from .tools import dataset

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


@pytest.mark.parametrize(('file', 'offset'), [
    ('pink_282.webp', 180),  # 严门几乎指向背后的拉闸图标
    ('misc_324.webp', 210),  # 严门比宽门更杂，不能仅按与图标的夹角换门
])
def test_switch_icon_must_not_steal_heading(file: str, offset: int) -> None:
    reference = next(row['reference'] for row in FRAMES if row['file'] == file)
    mixed = _with_halo_icon(_load_rgb(file), reference + offset, _halo_icon_pixels())
    angle = analyze(mixed)[2]
    assert angle is not None and _error(angle, reference) < 12, angle


def test_missing_switch_template_keeps_strict_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    """资源缺失时仍能按原规则排除黄海报。"""
    poster = _load_rgb('poster_085.webp')
    baseline = analyze(poster)
    assert baseline[2] is not None and _error(baseline[2], 85) <= 10
    monkeypatch.setattr(minimap_angle, 'load_template', lambda _: None)
    assert analyze(poster) == baseline


def test_far_icon_and_clean_sector_do_not_change_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    poster = _load_rgb('poster_085.webp')
    distant = poster.copy()
    distant[89:112, 153:178] = _load_rgb(HALO_ICON_FILE)[105:128, 106:131]
    assert minimap_angle._switch_direction(distant, 100, 100) is None
    assert analyze(distant) == analyze(poster)
    calls = []
    monkeypatch.setattr(minimap_angle, 'load_template', calls.append)
    assert _read('open_270.webp') is not None
    assert calls == []


@pytest.mark.parametrize(('sample', 'reference'), [(75, 42), (80, 46), (85, 43), (86, 42)])
def test_heading_leaving_blackwater_safe(sample: int, reference: int) -> None:
    """黑水基地定位难例，按可见的扇区两边目估中线，给出 15 度余量。"""
    folder = dataset.dataset_dir('minimap')
    if folder is None:
        pytest.skip('未下载 minimap 评测集：运行 python tests/tools/dataset.py download minimap')
    with Image.open(folder / 'frames' / f'locate-{sample:05d}.webp') as image:
        angle = analyze(np.asarray(image.convert('RGB')))[2]
    assert angle is not None and _error(angle, reference) < 15, angle
