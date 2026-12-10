"""整理背包一次算出计划：每个安全箱格最多拖一次，件数读错也不来回换（#120）。"""

import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from one_dragon.base.geometry.point import Point
from one_dragon.base.operation.operation_round_result import OperationRoundResultEnum
from one_dragon.utils import cv2_utils

from bagel.defs import (
    AUCTION_CARD_OFF,
    AUCTION_CARD_PURPLE_MATERIAL,
    AUCTION_CARD_SKIP,
    DEFAULT_LOW_PRIORITY_ITEMS,
)
from bagel.operation import organize_backpack
from bagel.operation.organize_backpack import BagelOrganizeBackpack
from bagel.vision.item_vision import (
    ACTION_FILL,
    ACTION_SWAP,
    ITEM_TYPE_EVENT,
    ITEM_TYPE_MATERIAL,
    BagelSlotMark,
    choose_store_action,
    identify_type,
    is_auction_gold_card,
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
    monkeypatch.setattr(organize_backpack, 'choose_stack_action', lambda *_args: None)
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


def test_auction_gold_card_priority_modes() -> None:
    """竞拍金卡三档模式：关闭保持原优先级、不拾取仅填余空且不换出箱内物、同紫材料跟紫材料排序与低优先级。"""
    card = slot(0, 'S', item_type=ITEM_TYPE_EVENT)
    a_event = slot(9, 'A', item_type=ITEM_TYPE_EVENT)
    a_val = slot(1, 'A', item_type='贵重物品')
    c_equip = slot(2, 'C', item_type='装备')
    s_mat = slot(3, 'S', item_type=ITEM_TYPE_MATERIAL)
    a_mat = slot(4, 'A', item_type=ITEM_TYPE_MATERIAL)
    b_mat = slot(5, 'B', item_type=ITEM_TYPE_MATERIAL)
    c_mat = slot(6, 'C', item_type=ITEM_TYPE_MATERIAL)
    u_mat = slot(7, '?', item_type=ITEM_TYPE_MATERIAL)

    assert is_auction_gold_card(card)
    assert not is_auction_gold_card(a_event)
    assert not is_auction_gold_card(s_mat)

    # 关闭：保持原本 S 非材料优先级
    assert card.priority(True, AUCTION_CARD_OFF) == (1, 4, 0)
    assert card.priority(True, AUCTION_CARD_OFF) > a_val.priority(True, AUCTION_CARD_OFF)
    assert not is_low_priority(card, DEFAULT_LOW_PRIORITY_ITEMS, AUCTION_CARD_OFF)
    choice = choose_store_action([card], [a_val], [], True, auction_card_priority=AUCTION_CARD_OFF)
    assert choice is not None and choice.kind == ACTION_SWAP

    # 不拾取：中途一律跳过；最终排序最低，先填其它物品，仅余空位时放入，绝不对换，且任意普通物可换出
    assert is_low_priority(card, {}, AUCTION_CARD_SKIP)
    assert card.priority(True, AUCTION_CARD_SKIP) < u_mat.priority(True, AUCTION_CARD_SKIP)
    choice = choose_store_action([card, c_mat], [], [0], True, auction_card_priority=AUCTION_CARD_SKIP)
    assert choice is not None and choice.kind == ACTION_FILL and choice.source_index == c_mat.index
    choice = choose_store_action([card], [c_mat], [1], True, auction_card_priority=AUCTION_CARD_SKIP)
    assert choice is not None and choice.kind == ACTION_FILL and choice.source_index == card.index
    assert choose_store_action([card], [c_mat], [], True, auction_card_priority=AUCTION_CARD_SKIP) is None
    choice = choose_store_action([c_mat], [card], [], True, auction_card_priority=AUCTION_CARD_SKIP)
    assert choice is not None and choice.kind == ACTION_SWAP and choice.source_index == c_mat.index

    steps_one_empty = plan_store_moves(
        [slot(0, 'S', item_type=ITEM_TYPE_EVENT), slot(1, 'C')],
        [slot(0, 'B', in_safe=True)],
        [1],
        True,
        lambda _m: 1,
        AUCTION_CARD_SKIP,
    )
    assert [(s.kind, s.source_index, s.dest_index) for s in steps_one_empty] == [(ACTION_FILL, 1, 1)]
    steps_two_empty = plan_store_moves(
        [slot(0, 'S', item_type=ITEM_TYPE_EVENT), slot(1, 'C')],
        [slot(0, 'B', in_safe=True)],
        [1, 2],
        True,
        lambda _m: 1,
        AUCTION_CARD_SKIP,
    )
    assert [(s.kind, s.source_index, s.dest_index) for s in steps_two_empty] == [
        (ACTION_FILL, 1, 1),
        (ACTION_FILL, 0, 2),
    ]
    steps_evict = plan_store_moves(
        [slot(0, 'C')],
        [slot(0, 'S', in_safe=True, item_type=ITEM_TYPE_EVENT)],
        [],
        True,
        lambda _m: 1,
        AUCTION_CARD_SKIP,
    )
    assert [(s.kind, s.source_index, s.dest_index) for s in steps_evict] == [(ACTION_SWAP, 0, 0)]

    # 与紫色材料相同优先级：排序等同 A 材料，中途低优先级跟随「材料」的 A 品质
    assert card.priority(True, AUCTION_CARD_PURPLE_MATERIAL) == a_mat.priority(True, AUCTION_CARD_PURPLE_MATERIAL)
    assert card.priority(True, AUCTION_CARD_PURPLE_MATERIAL) > b_mat.priority(True, AUCTION_CARD_PURPLE_MATERIAL)
    assert card.priority(True, AUCTION_CARD_PURPLE_MATERIAL) < s_mat.priority(True, AUCTION_CARD_PURPLE_MATERIAL)
    assert card.priority(True, AUCTION_CARD_PURPLE_MATERIAL) < c_equip.priority(True, AUCTION_CARD_PURPLE_MATERIAL)
    assert is_low_priority(card, DEFAULT_LOW_PRIORITY_ITEMS, AUCTION_CARD_PURPLE_MATERIAL)
    assert not is_low_priority(card, {ITEM_TYPE_MATERIAL: ('C', 'B')}, AUCTION_CARD_PURPLE_MATERIAL)

    choice = choose_store_action([card], [b_mat], [], True, auction_card_priority=AUCTION_CARD_PURPLE_MATERIAL)
    assert choice is not None and choice.kind == ACTION_SWAP
    assert choose_store_action([card], [a_mat], [], True, auction_card_priority=AUCTION_CARD_PURPLE_MATERIAL) is None
    assert (
        choose_store_action(
            [a_mat], [card], [], True, quantity=lambda _m: 5, auction_card_priority=AUCTION_CARD_PURPLE_MATERIAL,
        )
        is None
    )
    choice = choose_store_action([c_equip], [card], [], True, auction_card_priority=AUCTION_CARD_PURPLE_MATERIAL)
    assert choice is not None and choice.kind == ACTION_SWAP

    # 安全箱里同时有竞拍金卡和 A 材料时，件数更多的 A 材料仍能换掉箱内件数更少的 A 材料
    counts = {(_BACKPACK_Y, 0): 5, (_SAFE_Y, 1): 2}
    steps_tie = plan_store_moves(
        [slot(0, 'A')],
        [slot(0, 'S', in_safe=True, item_type=ITEM_TYPE_EVENT), slot(1, 'A', in_safe=True)],
        [],
        True,
        lambda m: counts.get((m.center.y, m.index)),
        AUCTION_CARD_PURPLE_MATERIAL,
    )
    assert [(s.kind, s.source_index, s.dest_index) for s in steps_tie] == [(ACTION_SWAP, 0, 1)]


def test_event_badge_template_has_no_false_positives() -> None:
    """新增的活动物品角标模板能识别自身，且不会把归档品质样本中的任何常规物品误判为活动物品。"""
    repo = Path(__file__).resolve().parents[1]
    qs_dir = repo / 'docs' / 'materials' / 'item_badges'
    qs_img = cv2_utils.read_image(str(qs_dir / 'quality_samples.webp'))
    assert qs_img is not None
    meta = json.loads((qs_dir / 'quality_samples.json').read_text(encoding='utf-8'))
    for item in meta['samples']:
        x1, y1, x2, y2 = item['atlas_rect']
        assert identify_type(qs_img[y1:y2, x1:x2], Point(65, 70)) != ITEM_TYPE_EVENT, item
