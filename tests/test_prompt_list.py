"""用仓库内的实机裁剪图测识别，用可控帧序列测选行。"""

from concurrent.futures import ThreadPoolExecutor
from functools import cache
from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
import pytest
from one_dragon.base.geometry.rectangle import Rect

from bagel.vision.prompt_list import (
    PromptFrame,
    PromptRow,
    PromptSelection,
    _container_kind,
    highlight_center,
)

from .prompt_frames import ObservedFrame


@cache
def _archived_screen_cached(name: str) -> np.ndarray:
    path = Path(__file__).resolve().parents[1] / 'docs' / 'materials' / 'keycard' / f'{name}.webp'
    crop = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    screen = np.zeros((1080, 1920, 3), np.uint8)
    screen[430:760, 1260:1650] = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
    screen.setflags(write=False)
    return screen


def archived_screen(name: str) -> np.ndarray:
    """将归档裁剪图放回原来的 1080p 坐标。"""
    return _archived_screen_cached(name)


def test_archived_highlight_and_uniqueness() -> None:
    """归档帧高亮中心定位准确；双高亮或单侧缺边时返回 None。"""
    for name, expected_y in (
        ('prompt_aligned', 595),
        ('prompt_holding', 595),
        ('prompt_pickup_over_safe', 555),
        ('prompt_pickup_over_box', 515),
        ('prompt_searched', 675),
        ('prompt_done_zero', None),
        ('prompt_pickup_above', None),
    ):
        center = highlight_center(archived_screen(name))
        if expected_y is None:
            assert center is None, name
        else:
            assert center == pytest.approx(expected_y, abs=2), name

    screen = archived_screen('prompt_aligned').copy()
    screen[430:530] = screen[545:645].copy()
    assert highlight_center(screen) is None
    screen[:, 1610:] = 0
    assert highlight_center(screen) is None


def test_visible_rows_use_real_icons_and_row_text() -> None:
    """结合实机图标模板与行文字读出可见行类型与选中行。"""
    cases = (
        ('prompt_aligned', {595: '汽车旅馆二层1/1'}, ['card_reader']),
        ('prompt_searched', {675: '公文包'}, ['searched']),
        ('prompt_pickup_over_safe', {555: '诡异药粉', 634: '机械保险'}, ['pickup', 'mechanical_safe']),
        ('prompt_pickup_over_box', {515: '诡异药粉', 594: '纳米纤维×3', 672: '公文包'}, ['pickup', 'pickup', 'box']),
    )
    for name, labels, kinds in cases:
        ctx = Mock()
        ctx.screen_loader.get_area.return_value.pc_rect = Rect(1324, 430, 1640, 760)

        def read_crop(*, image: np.ndarray, rect: Rect, row_labels: dict[int, str] = labels) -> list[Mock]:
            return [Mock(data=text) for y, text in row_labels.items() if rect.y1 < y < rect.y2]

        ctx.ocr_service.get_ocr_result_list.side_effect = read_crop
        frame = PromptFrame(ctx, archived_screen(name), 1)
        assert [row.kind for row in frame.rows] == kinds, name
        assert [row.text for row in frame.rows] == list(labels.values()), name
        assert frame.selected in frame.rows, name


def test_row_icon_lookup_matches_full_area_scan() -> None:
    """在 _read 会查的行上，按行只扫图标列的结论须与整区扫描一致（覆盖三类图标与无高亮情形）。"""
    # 每种图标保留一帧正例，另测无高亮帧；每帧都在中心及上下两行做对照。
    cases = (
        ('prompt_aligned', 'card_key_icon'),
        ('prompt_done_zero', 'card_key_icon'),
        ('prompt_pickup_over_box', 'interact_icon'),
        ('prompt_searched', 'searched_icon'),
    )

    def compare(case: tuple[str, str]) -> None:
        name, icon = case
        ctx = Mock()
        ctx.screen_loader.get_area.return_value.pc_rect = Rect(1324, 430, 1640, 760)
        screen = archived_screen(name)
        full, near = PromptFrame(ctx, screen, 1), PromptFrame(ctx, screen, 1)
        center = full.center or 595
        matches = full.icons(icon)
        assert matches, (name, icon)
        for y in (round(center + k * 78.5) for k in (-2, -1, 0, 1, 2)):
            assert near.icon_near(icon, y) == any(abs(y - iy) <= 12 for iy in matches), (name, icon, y)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(compare, cases))


def test_selection_stability_and_input_invalidation() -> None:
    """两帧同项且在时间窗内才判稳；发送输入后失效该时刻及之前的帧。"""
    cases = (
        (PromptRow(559, 'pickup', '纳米纤维×4'), 1.5, True),
        (PromptRow(560, 'pickup', '纳米纤维×4'), 0.1, False),
        (PromptRow(555, 'pickup', '纳米纤维×4'), 1.51, False),
        (PromptRow(555, 'pickup', '纳米纤维×3'), 0.1, False),
        (PromptRow(555, 'searched', '纳米纤维×4'), 0.1, False),
        (None, 0.1, False),
    )
    for row, elapsed, stable in cases:
        selection = PromptSelection()
        first = ObservedFrame(10, PromptRow(555, 'pickup', '纳米纤维×4'))
        assert not selection.observe(first)
        assert not selection.observe(first)
        assert selection.observe(ObservedFrame(10 + elapsed, row)) is stable, (row, elapsed)

    selection = PromptSelection()
    box = PromptRow(595, 'box', '公文包')
    assert not selection.observe(ObservedFrame(1, box))
    assert selection.observe(ObservedFrame(1.1, box))
    selection.reset(1.3)
    for stamp in (1.1, 1.3, 1.4):
        assert not selection.observe(ObservedFrame(stamp, box))
    assert selection.observe(ObservedFrame(1.5, box))


def test_scroll_one_step_and_container_kind_classification() -> None:
    """按目标类型一步滚动选行，仅满窗时向下探测隐藏行；数据机箱归类为机械保险箱。"""
    for text, expected in (
        ('数据机箱', 'mechanical_safe'),
        ('数据机', 'mechanical_safe'),
        ('据机箱', 'mechanical_safe'),
        ('机械保险箱', 'mechanical_safe'),
        ('电子保险箱', 'electronic_safe'),
        ('板条箱', 'box'),
        ('工具箱', 'box'),
        ('武备箱', 'box'),
        ('单开门', 'door'),
        ('诡异药粉', 'unknown'),
    ):
        assert _container_kind(text) == expected, text

    upper = PromptRow(515, 'mechanical_safe', '机械保险箱')
    middle = PromptRow(595, 'searched', '公文包')
    lower = PromptRow(675, 'electronic_safe', '电子保险箱')
    frame = ObservedFrame(1, middle, upper, lower)
    assert frame.step_toward('mechanical_safe') == -1
    assert frame.step_toward('electronic_safe') == 1
    assert frame.step_toward('card_reader') == 1
    assert ObservedFrame(2, lower, middle).step_toward('card_reader') is None
    assert ObservedFrame(3, lower).step_toward('electronic_safe') == 0
    assert ObservedFrame(4, PromptRow(675, 'box', '')).step_toward('box') is None

    crate = PromptRow(555, _container_kind('板条箱'), '板条箱')
    chassis = PromptRow(635, _container_kind('数据机箱'), '数据机箱')
    assert ObservedFrame(5, crate, chassis).step_toward('mechanical_safe') == 1
    assert ObservedFrame(6, chassis, crate).step_toward('mechanical_safe') == 0
