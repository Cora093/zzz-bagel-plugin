"""出货格数与延迟非空登记：区分短时光效与真实揭示。"""

import numpy as np
from one_dragon.base.geometry.point import Point

from bagel.vision.item_vision import ITEM_TYPE_OTHER, BagelSlotMark
from bagel.vision.search_progress import BagelSearchProgress
from bagel.vision.slots import (
    SLOT_EMPTY,
    SLOT_ITEM,
    SLOT_LOADING,
    SLOT_REVEALING,
    result_slot_state,
    slot_state,
)


def test_output_count_waits_for_all_slots_settled() -> None:
    progress = BagelSearchProgress()
    progress.observe([SLOT_LOADING, SLOT_LOADING, SLOT_EMPTY, None], 1.0, 0.0)
    assert progress.output_count() is None
    progress.observe([SLOT_LOADING, SLOT_ITEM, SLOT_EMPTY, None], 2.0, 0.1)
    assert progress.output_count() is None
    progress.observe([SLOT_LOADING, SLOT_ITEM, SLOT_EMPTY, SLOT_EMPTY], 3.0, 0.2)
    assert progress.output_count() is None
    progress.observe([SLOT_ITEM, SLOT_ITEM, SLOT_EMPTY, SLOT_EMPTY], 4.0, 0.3)
    assert progress.output_count() == 2


def test_late_active_flare_blocks_briefly_while_sustained_upgrades() -> None:
    """登记后短时光效仅暂挡收尾并在两帧读空后解除；持续非空满 0.5 秒则升级为必须揭示。"""
    flare = BagelSearchProgress()
    flare.observe([SLOT_EMPTY, SLOT_LOADING, SLOT_EMPTY], 10.00, 0.00)
    flare.observe([SLOT_EMPTY, SLOT_REVEALING, SLOT_EMPTY], 10.12, 0.12)
    assert 2 not in flare.required
    for stamp in (10.24, 10.36, 10.50):
        flare.observe([SLOT_EMPTY, SLOT_ITEM, SLOT_REVEALING], stamp, stamp - 10.0)
        assert 2 in flare.pending and 2 not in flare.required
    flare.observe([SLOT_EMPTY, SLOT_ITEM, SLOT_EMPTY], 10.62, 0.62)
    assert 2 in flare.pending
    flare.observe([SLOT_EMPTY, SLOT_ITEM, SLOT_EMPTY], 10.74, 0.74)
    assert 2 not in flare.pending and 2 not in flare.required

    sustained = BagelSearchProgress()
    sustained.observe([SLOT_EMPTY, SLOT_EMPTY], 1.00, 0.00)
    sustained.observe([SLOT_EMPTY, SLOT_EMPTY], 1.12, 0.12)
    sustained.observe([SLOT_EMPTY, SLOT_REVEALING], 1.24, 0.24)
    sustained.observe([SLOT_EMPTY, SLOT_REVEALING], 1.60, 0.60)
    assert 1 not in sustained.required
    sustained.observe([SLOT_EMPTY, SLOT_REVEALING], 1.74, 0.74)
    assert 1 in sustained.required


def _registered_progress(count: int = 2) -> BagelSearchProgress:
    progress = BagelSearchProgress()
    progress.observe([SLOT_ITEM] * count, 1.00, 0.00)
    progress.observe([SLOT_ITEM] * count, 1.12, 0.12)
    return progress


def _step(progress: BagelSearchProgress, stamp: float, marks: list[BagelSlotMark]) -> list[BagelSlotMark]:
    progress.observe([SLOT_ITEM] * len(progress.states), stamp, stamp - 1.0)
    return progress.ready_items(marks, stamp - 1.0)


def _mark(index: int, quality: str, item_type: str) -> BagelSlotMark:
    return BagelSlotMark(index=index, center=Point(0, 0), quality=quality, item_type=item_type)


def test_badge_confirmation_known_vs_unmatched_and_flicker() -> None:
    """已识别类型两帧确认；未匹配角标需稳定 1.5 秒确认，期间品质摆动重新计时。"""
    known = _registered_progress(1)
    assert _step(known, 1.24, [_mark(0, 'S', '材料')]) == []
    assert [mark.index for mark in _step(known, 1.36, [_mark(0, 'S', '材料')])] == [0]

    stable = _registered_progress(1)
    other = _mark(0, 'S', ITEM_TYPE_OTHER)
    for stamp in (1.24, 1.60, 2.00, 2.40, 2.70):
        assert _step(stable, stamp, [other]) == [] and 0 in stable.pending
    assert [mark.index for mark in _step(stable, 2.80, [other])] == [0]
    assert 0 not in stable.pending

    flicker = _registered_progress(1)
    assert _step(flicker, 1.24, [_mark(0, 'S', ITEM_TYPE_OTHER)]) == []
    assert _step(flicker, 1.80, [_mark(0, '?', ITEM_TYPE_OTHER)]) == []
    assert _step(flicker, 2.60, [_mark(0, 'S', ITEM_TYPE_OTHER)]) == []
    assert _step(flicker, 3.50, [_mark(0, 'S', ITEM_TYPE_OTHER)]) == []
    assert _step(flicker, 4.20, [_mark(0, 'S', ITEM_TYPE_OTHER)]) != []


def _slot_screen(bottom_peak: int, center_high_contrast: bool) -> tuple[np.ndarray, Point]:
    """构造单格合成画面，精确控制底部采样框峰值与中心区域纹理方差。"""
    screen = np.full((160, 160, 3), 30, dtype=np.uint8)
    center = Point(80, 80)
    if center_high_contrast:
        screen[48:80, 48:112] = 180
    screen[center.y + 36, center.x] = bottom_peak
    return screen, center


def test_result_slot_state_thresholds() -> None:
    """底部方框峰值达到 220 即判有物品，覆盖缩放或偏暗导致的浅灰数字「1」；219 仍留在揭示中。"""
    loading_screen, center = _slot_screen(39, center_high_contrast=False)
    assert slot_state(loading_screen, center) == SLOT_LOADING
    assert result_slot_state(loading_screen, center) == SLOT_LOADING

    empty_screen, center = _slot_screen(60, center_high_contrast=False)
    assert slot_state(empty_screen, center) == SLOT_EMPTY
    assert result_slot_state(empty_screen, center) == SLOT_EMPTY

    revealing_screen, center = _slot_screen(219, center_high_contrast=True)
    assert slot_state(revealing_screen, center) == SLOT_EMPTY
    assert result_slot_state(revealing_screen, center) == SLOT_REVEALING

    for peak in (220, 238, 255):
        item_screen, center = _slot_screen(peak, center_high_contrast=True)
        assert slot_state(item_screen, center) == SLOT_ITEM
        assert result_slot_state(item_screen, center) == SLOT_ITEM

