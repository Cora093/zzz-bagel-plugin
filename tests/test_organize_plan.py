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
_BACKPACK_CELL: Point = Point(360, 556)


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


def test_plan_store_moves_single_read_count_rank_and_fill_order() -> None:
    """计划每格最多读一次、同档按件数优先换入并保留未知件数格、先对换再从后往前填空。"""
    # #120 现场：件数误读只换一次，每格只读一次
    steps, reads = plan(
        [slot(1, 'A')],
        [slot(0, 'S', True), slot(4, 'A', True)],
        [],
        {(_BACKPACK_Y, 1): 11, (_SAFE_Y, 4): 2},
    )
    assert steps == [(ACTION_SWAP, 1, 4)]
    assert set(reads.values()) == {1}

    # 同档按件数取前几换出最少的两格；未知件数格保留不换出
    steps, _ = plan(
        [slot(0, 'A'), slot(1, 'A'), slot(2, 'A')],
        [slot(0, 'A', True), slot(1, 'A', True), slot(2, 'A', True)],
        [],
        {(_BACKPACK_Y, 0): 3, (_BACKPACK_Y, 1): 7, (_BACKPACK_Y, 2): 5, (_SAFE_Y, 0): 4, (_SAFE_Y, 1): 1},
    )
    assert steps == [(ACTION_SWAP, 1, 1), (ACTION_SWAP, 2, 0)]

    # 先对换再按背包从后往前填空
    steps, _ = plan([slot(0, 'S'), slot(3, 'A'), slot(5, 'Z')], [slot(0, 'B', True)], [1, 2], {})
    assert steps == [(ACTION_SWAP, 3, 0), (ACTION_FILL, 5, 1), (ACTION_FILL, 0, 2)]


def test_is_low_priority_by_chosen_qualities() -> None:
    """低优先级只拦该类型选中的品质，可以不连续；未知品质和名单外类型不拦。"""
    blacklist = {ITEM_TYPE_MATERIAL: ('C', 'S')}
    assert is_low_priority(slot(0, 'S'), blacklist)
    assert is_low_priority(slot(0, 'C'), blacklist)
    assert not is_low_priority(slot(0, 'A'), blacklist)
    assert not is_low_priority(slot(0, '?'), blacklist)
    assert not is_low_priority(slot(0, 'C', item_type='装备'), blacklist)


def organize_op(monkeypatch: pytest.MonkeyPatch, frames: dict[int, dict[Point, int]]) -> BagelOrganizeBackpack:
    """只跑「逐件换入安全箱」：背包格 2 是 A 材料；安全箱满，格 1 是 A 材料，其余是 S 材料。"""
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
    monkeypatch.setattr(organize_backpack, 'choose_stack_action', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(organize_backpack, 'read_quantity',
                        lambda _ctx, screen, center: frames[int(screen[0, 0, 0])].get(center))
    return op


def show(op: BagelOrganizeBackpack, frame: int) -> None:
    """换上一帧新截图。"""
    op.last_screenshot = np.full((1080, 1920, 3), frame, np.uint8)


def test_quantity_swap_recheck_single_and_two_digit(monkeypatch: pytest.MonkeyPatch) -> None:
    """按件数对换先等新帧复核：个位数需 1 次一致，两位数需连续 2 次一致，不一致即跳过不拖。"""
    safe = SAFE_SLOT_CENTERS[0]
    cases = (
        ('个位不一致跳过', {1: {_BACKPACK_CELL: 11, safe: 2}, 2: {_BACKPACK_CELL: 1, safe: 2}}, False),
        ('个位一致对换', {1: {_BACKPACK_CELL: 4, safe: 2}, 2: {_BACKPACK_CELL: 4, safe: 2}}, True),
        (
            '两位第二次不一致跳过',
            {1: {_BACKPACK_CELL: 11, safe: 2}, 2: {_BACKPACK_CELL: 11, safe: 2}, 3: {_BACKPACK_CELL: 1, safe: 2}},
            False,
        ),
        (
            '两位连续一致对换',
            {1: {_BACKPACK_CELL: 12, safe: 2}, 2: {_BACKPACK_CELL: 12, safe: 2}, 3: {_BACKPACK_CELL: 12, safe: 2}},
            True,
        ),
    )
    for label, frames, should_drag in cases:
        op = organize_op(monkeypatch, frames)
        for idx in range(1, len(frames)):
            show(op, idx)
            assert op.store_next().result == OperationRoundResultEnum.WAIT, (label, idx)
            op.ctx.controller.drag_to.assert_not_called()
        show(op, len(frames))
        final = op.store_next()
        if should_drag:
            assert final.is_success and final.status == '已拖拽一件', label
            op.ctx.controller.drag_to.assert_called_once()
        else:
            assert final.is_success and final.status == op.STATUS_DONE, label
            op.ctx.controller.drag_to.assert_not_called()


def test_quantity_swap_skips_non_stackable_at_same_level(monkeypatch: pytest.MonkeyPatch) -> None:
    """同档最差格不可叠放时，仍在该档可叠放的格子里比件数。"""
    from bagel.vision.item_vision import ITEM_TYPE_TACTIC, TYPE_RANK

    monkeypatch.setitem(TYPE_RANK, '不可叠放', TYPE_RANK[ITEM_TYPE_TACTIC])
    steps, reads = plan(
        [slot(0, 'S', item_type=ITEM_TYPE_TACTIC)],
        [slot(0, 'S', True, '不可叠放'), slot(1, 'S', True, ITEM_TYPE_TACTIC)],
        [], {(_BACKPACK_Y, 0): 4, (_SAFE_Y, 1): 2},
    )
    assert steps == [(ACTION_SWAP, 0, 1)]
    assert reads == {(_BACKPACK_Y, 0): 1, (_SAFE_Y, 1): 1}
