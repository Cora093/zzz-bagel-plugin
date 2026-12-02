"""整理背包一次算出计划：每个安全箱格最多拖一次，件数读错也不来回换（#120）。"""

from collections import Counter
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from one_dragon.base.geometry.point import Point
from one_dragon.base.operation.operation_round_result import OperationRoundResultEnum

from bagel.operation import organize_backpack
from bagel.operation.organize_backpack import BagelOrganizeBackpack
from bagel.vision.item_vision import (
    ACTION_FILL,
    ACTION_SWAP,
    ITEM_TYPE_MATERIAL,
    BagelSlotMark,
    is_low_priority,
    plan_store_moves,
)
from bagel.vision.slots import SAFE_SLOT_CENTERS

_BACKPACK_Y: int = 0
_SAFE_Y: int = 1


def slot(index: int, quality: str, in_safe: bool = False, item_type: str = ITEM_TYPE_MATERIAL) -> BagelSlotMark:
    """格心纵坐标区分背包和安全箱，件数表按（纵坐标, 下标）取。"""
    return BagelSlotMark(index, Point(0, _SAFE_Y if in_safe else _BACKPACK_Y), quality, item_type)


def plan(
    backpack: list[BagelSlotMark],
    safes: list[BagelSlotMark],
    empty: list[int],
    counts: dict[tuple[int, int], int],
) -> tuple[list[tuple[str, int, int]], Counter]:
    """返回（计划步骤, 每格读件数次数）。"""
    reads: Counter = Counter()

    def quantity(mark: BagelSlotMark) -> int | None:
        key = (mark.center.y, mark.index)
        reads[key] += 1
        return counts.get(key)

    steps = plan_store_moves(backpack, safes, empty, True, quantity)
    return [(step.kind, step.source_index, step.dest_index) for step in steps], reads


def test_misread_count_swaps_once() -> None:
    """#120 现场：背包那件 1 件读成 11，换进箱后读回 1；计划只换一次，每格只读一次。"""
    steps, reads = plan(
        [slot(1, 'A')],
        [slot(0, 'S', True), slot(4, 'A', True)],
        [],
        {(_BACKPACK_Y, 1): 11, (_SAFE_Y, 4): 2},
    )
    assert steps == [(ACTION_SWAP, 1, 4)]
    assert set(reads.values()) == {1}


def test_top_items_by_count_and_unknown_kept() -> None:
    """同档按件数取前几：最多的两件换掉最少的两格；读不出件数的箱内格不换出。"""
    steps, _ = plan(
        [slot(0, 'A'), slot(1, 'A'), slot(2, 'A')],
        [slot(0, 'A', True), slot(1, 'A', True), slot(2, 'A', True)],
        [],
        {(_BACKPACK_Y, 0): 3, (_BACKPACK_Y, 1): 7, (_BACKPACK_Y, 2): 5, (_SAFE_Y, 0): 4, (_SAFE_Y, 1): 1},
    )
    assert steps == [(ACTION_SWAP, 1, 1), (ACTION_SWAP, 2, 0)]


def test_swaps_first_then_fills_from_back() -> None:
    """先对换，再按背包格从后往前填空；最好的两件填空，第三件按优先级换掉箱内最差一格。"""
    steps, _ = plan(
        [slot(0, 'S'), slot(3, 'A'), slot(5, 'Z')],
        [slot(0, 'B', True)],
        [1, 2],
        {},
    )
    assert steps == [(ACTION_SWAP, 3, 0), (ACTION_FILL, 5, 1), (ACTION_FILL, 0, 2)]


def test_is_low_priority_by_chosen_qualities() -> None:
    """低优先级只拦该类型选中的品质，可以不连续；未知品质和名单外类型不拦。"""
    blacklist = {ITEM_TYPE_MATERIAL: ('C', 'S')}
    assert is_low_priority(slot(0, 'S'), blacklist)
    assert is_low_priority(slot(0, 'C'), blacklist)
    assert not is_low_priority(slot(0, 'A'), blacklist)
    assert not is_low_priority(slot(0, '?'), blacklist)
    assert not is_low_priority(slot(0, 'C', item_type='装备'), blacklist)



_BACKPACK_CELL: Point = Point(360, 556)
"""背包格 2 的格心。"""


def organize_op(monkeypatch: pytest.MonkeyPatch, frames: dict[int, dict[Point, int]]) -> BagelOrganizeBackpack:
    """只跑「逐件换入安全箱」：背包格 2 是 A 材料；安全箱满，格 1 是 A 材料，其余是 S 材料。

    截图左上角像素值当帧号，``frames`` 按帧号给出各格心读到的件数，模拟逐帧不同的 OCR 结果。
    """
    op = BagelOrganizeBackpack(Mock(), in_search_panel=True)
    op._centers = (Point(259, 556), _BACKPACK_CELL)
    backpack = [BagelSlotMark(1, _BACKPACK_CELL, 'A', ITEM_TYPE_MATERIAL)]
    safes = [BagelSlotMark(0, SAFE_SLOT_CENTERS[0], 'A', ITEM_TYPE_MATERIAL)]
    safes += [BagelSlotMark(i, SAFE_SLOT_CENTERS[i], 'S', ITEM_TYPE_MATERIAL) for i in range(1, 5)]
    monkeypatch.setattr(op, '_backpack_open', lambda: True)
    monkeypatch.setattr(op, '_backpack_marks', lambda: backpack)
    monkeypatch.setattr(organize_backpack, 'inspect_safe_slots',
                        lambda _screen: SimpleNamespace(occupied=(0, 1, 2, 3, 4), empty=()))
    monkeypatch.setattr(organize_backpack, 'inspect_occupied', lambda *_args: safes)
    monkeypatch.setattr(organize_backpack, 'choose_stack_action', lambda *_args: None)
    monkeypatch.setattr(organize_backpack, 'read_quantity',
                        lambda _ctx, screen, center: frames[int(screen[0, 0, 0])].get(center))
    return op


def show(op: BagelOrganizeBackpack, frame: int) -> None:
    """换上一帧新截图。"""
    op.last_screenshot = np.full((1080, 1920, 3), frame, np.uint8)


def test_quantity_swap_skipped_when_recheck_differs(monkeypatch: pytest.MonkeyPatch) -> None:
    """计划那一帧把背包的 1 读成 11：先等新一帧复核，读回 1 就跳过对换，不拖拽。"""
    safe = SAFE_SLOT_CENTERS[0]
    op = organize_op(monkeypatch, {1: {_BACKPACK_CELL: 11, safe: 2}, 2: {_BACKPACK_CELL: 1, safe: 2}})
    show(op, 1)
    assert op.store_next().result == OperationRoundResultEnum.WAIT
    show(op, 2)
    done = op.store_next()
    assert done.is_success and done.status == op.STATUS_DONE
    op.ctx.controller.drag_to.assert_not_called()


def test_quantity_swap_done_when_recheck_matches(monkeypatch: pytest.MonkeyPatch) -> None:
    """两帧件数一致（4 > 2）才按件数对换。"""
    safe = SAFE_SLOT_CENTERS[0]
    op = organize_op(monkeypatch, {1: {_BACKPACK_CELL: 4, safe: 2}, 2: {_BACKPACK_CELL: 4, safe: 2}})
    show(op, 1)
    assert op.store_next().result == OperationRoundResultEnum.WAIT
    op.ctx.controller.drag_to.assert_not_called()
    show(op, 2)
    dragged = op.store_next()
    assert dragged.is_success and dragged.status == '已拖拽一件'
    op.ctx.controller.drag_to.assert_called_once()


def test_two_digit_quantity_rechecked_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    """读数有两位数：第一次复核仍读 11 也不拖，再取一帧；第三帧读回 1 就跳过对换。"""
    safe = SAFE_SLOT_CENTERS[0]
    misread = {_BACKPACK_CELL: 11, safe: 2}
    op = organize_op(monkeypatch, {1: misread, 2: misread, 3: {_BACKPACK_CELL: 1, safe: 2}})
    show(op, 1)
    assert op.store_next().result == OperationRoundResultEnum.WAIT
    show(op, 2)
    assert op.store_next().result == OperationRoundResultEnum.WAIT
    show(op, 3)
    done = op.store_next()
    assert done.is_success and done.status == op.STATUS_DONE
    op.ctx.controller.drag_to.assert_not_called()


def test_two_digit_quantity_swapped_after_two_matches(monkeypatch: pytest.MonkeyPatch) -> None:
    """读数有两位数且连续两次新帧复核都一致（12 > 2），第三帧才对换。"""
    safe = SAFE_SLOT_CENTERS[0]
    counts = {_BACKPACK_CELL: 12, safe: 2}
    op = organize_op(monkeypatch, {1: counts, 2: counts, 3: counts})
    show(op, 1)
    assert op.store_next().result == OperationRoundResultEnum.WAIT
    show(op, 2)
    assert op.store_next().result == OperationRoundResultEnum.WAIT
    op.ctx.controller.drag_to.assert_not_called()
    show(op, 3)
    dragged = op.store_next()
    assert dragged.is_success and dragged.status == '已拖拽一件'
    op.ctx.controller.drag_to.assert_called_once()
