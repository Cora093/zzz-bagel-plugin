"""迷宫存盘识别与入箱优先级测试。

覆盖实机三帧正例（数据机箱结果格、局内安全箱、结算仓库安全箱）、同帧竞拍金卡反例、
69 格既有样本零误判、模板逐像素重建，以及局内仅认 S 级常规迷宫存盘（排除 Z 级提权）。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from one_dragon.base.geometry.point import Point
from one_dragon.utils import cv2_utils

from bagel.defs import DEFAULT_LOW_PRIORITY_ITEMS, LOW_PRIORITY_TYPES
from bagel.vision.item_vision import (
    ACTION_SWAP,
    ITEM_TYPE_BLUEPRINT,
    ITEM_TYPE_CURRENCY,
    ITEM_TYPE_EVENT,
    ITEM_TYPE_MATERIAL,
    ITEM_TYPE_MAZE_DISK,
    ITEM_TYPE_OTHER,
    ITEM_TYPE_SPECIAL_REWARD,
    ITEM_TYPE_TACTIC,
    MAZE_DISK_PICKUP_QUALITIES,
    STACKABLE_TYPES,
    TYPE_RANK,
    BagelSlotMark,
    choose_store_action,
    identify_quality,
    identify_type,
    inspect_occupied,
    is_low_priority,
    is_strictly_better,
    plan_store_moves,
)

REPO_DIR = Path(__file__).resolve().parents[1]
SAMPLES_DIR = REPO_DIR / 'docs' / 'materials' / 'item_badges'
BADGE_PATH = REPO_DIR / 'bagel' / 'assets' / 'game_data' / 'bagel' / 'item_badges' / 'maze_disk.png'
CELL_CENTER = Point(65, 70)


def _mark(index: int, quality: str, item_type: str) -> BagelSlotMark:
    return BagelSlotMark(index, Point(0, 0), quality, item_type)


def _sample_cells() -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    strip = cv2_utils.read_image(str(SAMPLES_DIR / 'maze_disk_samples.webp'))
    assert strip is not None and strip.shape == (130, 520, 3)
    return (
        strip[:, 0:130],
        strip[:, 130:260],
        strip[:, 260:390],
        strip[:, 390:520],
    )


def test_maze_disk_template_matches_archived_source_pixel_for_pixel() -> None:
    """正式 24×24 角标模板与归档结算仓库安全箱格内裁区逐像素一致。"""
    strip = cv2_utils.read_image(str(SAMPLES_DIR / 'maze_disk_samples.webp'))
    tmpl = cv2_utils.read_image(str(BADGE_PATH))
    assert strip is not None and tmpl is not None
    assert tmpl.shape == (24, 24, 3)
    assert np.array_equal(tmpl, strip[10:34, 275:299])


def test_maze_disk_recognized_on_all_three_real_1080p_frames_and_rejects_auction_gold() -> None:
    """三帧实机 S 级常规迷宫存盘全部命中；同帧竞拍金卡（三点角标）不误判。"""
    r3_disk, s4_disk, ws4_disk, s3_gold = _sample_cells()

    for label, cell in (
        ('数据机箱结果第 4 格', r3_disk),
        ('局内安全箱第 5 格', s4_disk),
        ('结算仓库安全箱第 5 格', ws4_disk),
    ):
        assert identify_quality(cell, CELL_CENTER) == 'S', label
        assert identify_type(cell, CELL_CENTER) == ITEM_TYPE_MAZE_DISK, label
        marks = inspect_occupied(cell, (CELL_CENTER,), indices=(0,))
        assert len(marks) == 1, label
        assert marks[0].quality == 'S' and marks[0].item_type == ITEM_TYPE_MAZE_DISK, label

    # 同帧局内安全箱第 4 格：S 级竞拍金卡（三点角标）不得命中迷宫存盘
    assert identify_quality(s3_gold, CELL_CENTER) == 'S'
    assert identify_type(s3_gold, CELL_CENTER) == ITEM_TYPE_EVENT


def test_maze_disk_excludes_z_and_other_non_s_qualities_from_pickup_elevation() -> None:
    """迷宫存盘仅有 S/Z 两种且仅 S 局内拾取（Z 为局外三合一）；非 S 品质不纳入局内识别与提权。"""
    assert set(MAZE_DISK_PICKUP_QUALITIES) == {'S'}
    _, _, ws4_disk, _ = _sample_cells()

    # 保持真实 24×24 存盘角标不动，仅将左右品质色带改为 Z 品质红底
    z_disk_cell = ws4_disk.copy()
    z_disk_cell[42:90, 29:35] = (220, 45, 45)
    z_disk_cell[42:90, 95:101] = (220, 45, 45)
    assert identify_quality(z_disk_cell, CELL_CENTER) == 'Z'
    assert identify_type(z_disk_cell, CELL_CENTER) == ITEM_TYPE_OTHER
    marks = inspect_occupied(z_disk_cell, (CELL_CENTER,), indices=(0,))
    assert len(marks) == 1 and marks[0].quality == 'Z' and marks[0].item_type == ITEM_TYPE_OTHER

    # 显式传入非 S 品质时同样回退为「其他」
    for non_s in ('Z', 'A', 'B', 'C', '?'):
        assert identify_type(ws4_disk, CELL_CENTER, quality=non_s) == ITEM_TYPE_OTHER

    # 即便直接构造 Z 级迷宫存盘标记，也不享受局内提权，不会换出 Z 贵重物品
    z_disk = _mark(0, 'Z', ITEM_TYPE_MAZE_DISK)
    z_valuable = _mark(1, 'Z', '贵重物品')
    z_reward = _mark(2, 'Z', ITEM_TYPE_SPECIAL_REWARD)
    assert z_disk.type_rank == TYPE_RANK[ITEM_TYPE_OTHER]
    assert is_strictly_better(z_valuable, z_disk, blueprint_priority=True)
    assert is_strictly_better(z_reward, z_disk, blueprint_priority=True)
    assert not is_strictly_better(z_disk, z_valuable, blueprint_priority=True)
    assert choose_store_action([z_disk], [z_valuable], safe_empty=(), blueprint_priority=True) is None
    assert plan_store_moves([z_disk], [z_valuable], safe_empty=(), blueprint_priority=True, quantity=lambda _m: 1) == []


def test_maze_disk_priority_above_valuable_below_blueprint_and_special_reward() -> None:
    """S 级常规迷宫存盘同品质高于贵重物品，低于蓝图与特殊奖励。"""
    chain_bp_on = [
        _mark(0, 'C', ITEM_TYPE_BLUEPRINT),
        _mark(1, 'Z', ITEM_TYPE_SPECIAL_REWARD),
        _mark(2, 'Z', '贵重物品'),
        _mark(3, 'S', ITEM_TYPE_SPECIAL_REWARD),
        _mark(4, 'S', ITEM_TYPE_MAZE_DISK),
        _mark(5, 'S', '贵重物品'),
        _mark(6, 'S', '门禁卡'),
        _mark(7, 'S', '战术棱镜'),
        _mark(8, 'S', '装备'),
        _mark(9, 'S', ITEM_TYPE_TACTIC),
        _mark(10, 'S', ITEM_TYPE_OTHER),
        _mark(11, 'Z', ITEM_TYPE_MATERIAL),
        _mark(12, 'S', ITEM_TYPE_MATERIAL),
        _mark(13, 'Z', ITEM_TYPE_CURRENCY),
    ]
    for higher, lower in zip(chain_bp_on, chain_bp_on[1:], strict=False):
        assert is_strictly_better(higher, lower, blueprint_priority=True), (higher, lower)
        assert not is_strictly_better(lower, higher, blueprint_priority=True), (lower, higher)

    # 关闭蓝图优先时，S 品质仍满足 特殊奖励 > 迷宫存盘 > 贵重物品 > 蓝图
    chain_bp_off = [
        _mark(0, 'Z', ITEM_TYPE_SPECIAL_REWARD),
        _mark(1, 'Z', '贵重物品'),
        _mark(2, 'S', ITEM_TYPE_SPECIAL_REWARD),
        _mark(3, 'S', ITEM_TYPE_MAZE_DISK),
        _mark(4, 'S', '贵重物品'),
        _mark(5, 'S', ITEM_TYPE_BLUEPRINT),
    ]
    for higher, lower in zip(chain_bp_off, chain_bp_off[1:], strict=False):
        assert is_strictly_better(higher, lower, blueprint_priority=False), (higher, lower)


def test_maze_disk_swaps_out_same_quality_valuable_but_not_blueprint_or_special_reward() -> None:
    """满箱时 S 常规迷宫存盘换出 S 贵重物品；不换出 S 特殊奖励、Z 贵重物品或任何蓝图。"""
    s_disk = _mark(0, 'S', ITEM_TYPE_MAZE_DISK)
    safes = [
        _mark(0, 'S', ITEM_TYPE_SPECIAL_REWARD),
        _mark(1, 'S', '贵重物品'),
        _mark(2, 'Z', '贵重物品'),
    ]
    choice = choose_store_action([s_disk], safes, safe_empty=(), blueprint_priority=True)
    assert choice is not None and choice.kind == ACTION_SWAP and choice.dest_index == 1

    protected_safes = [
        _mark(0, 'C', ITEM_TYPE_BLUEPRINT),
        _mark(1, 'S', ITEM_TYPE_SPECIAL_REWARD),
        _mark(2, 'Z', '贵重物品'),
    ]
    assert choose_store_action([s_disk], protected_safes, safe_empty=(), blueprint_priority=True) is None

    moves = plan_store_moves(
        backpack=[s_disk],
        safes=safes,
        safe_empty=(),
        blueprint_priority=True,
        quantity=lambda _m: 1,
    )
    assert len(moves) == 1 and moves[0].kind == ACTION_SWAP and moves[0].dest_index == 1


def test_maze_disk_not_low_priority_and_not_stackable() -> None:
    """迷宫存盘不在低优先级可选类型中，也不纳入可叠放类型。"""
    assert ITEM_TYPE_MAZE_DISK not in LOW_PRIORITY_TYPES
    assert ITEM_TYPE_MAZE_DISK not in STACKABLE_TYPES
    assert not is_low_priority(_mark(0, 'S', ITEM_TYPE_MAZE_DISK), DEFAULT_LOW_PRIORITY_ITEMS)

    from bagel.config import _check_low_priority_items

    with pytest.raises(ValueError, match='不在可选范围'):
        _check_low_priority_items({ITEM_TYPE_MAZE_DISK: ('S',)})


def test_maze_disk_and_event_badges_zero_false_positives_on_quality_samples() -> None:
    """69 格既有物品样本图册中不应有任何格被误判为迷宫存盘或活动物品。"""
    sheet = cv2_utils.read_image(str(SAMPLES_DIR / 'quality_samples.webp'))
    assert sheet is not None
    meta = json.loads((SAMPLES_DIR / 'quality_samples.json').read_text(encoding='utf-8'))
    samples = meta['samples'] if isinstance(meta, dict) and 'samples' in meta else meta
    assert len(samples) == 69
    for sample in samples:
        x1, y1, x2, y2 = sample['atlas_rect']
        cell = sheet[y1:y2, x1:x2]
        assert identify_type(cell, CELL_CENTER) not in (ITEM_TYPE_MAZE_DISK, ITEM_TYPE_EVENT), sample
