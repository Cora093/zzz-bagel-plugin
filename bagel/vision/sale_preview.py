"""本局安全箱逐格出售的规划、点选核验与出售确认弹窗 1 对 1 核对。

所有图像处理函数按框架统一约定使用 RGB 1080p 截图。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from itertools import permutations
from typing import TYPE_CHECKING

import cv2
import numpy as np
from one_dragon.base.geometry.point import Point

from ..defs import ITEM_QUALITIES, SELL_DISK
from .item_vision import (
    ITEM_TYPE_MAZE_DISK,
    QUALITY_UNKNOWN,
    STACK_ICON_HALF,
    BagelSlotMark,
    icon_patch,
    identify_badge,
    identify_quality,
)
from .slots import WAREHOUSE_SAFE_CENTERS, inspect_safe_slots, slot_occupied

if TYPE_CHECKING:
    from cv2.typing import MatLike

# 「确认出售以下道具」弹窗 2×7 网格格心（1080p 游戏坐标）。
# 卡片外框约 114×130，列距约 131.3、行距 147；由 docs/materials/screens/sell_confirm.webp 实测标定。
_PREVIEW_XS: tuple[int, ...] = (566, 698, 829, 960, 1091, 1222, 1354)
_PREVIEW_YS: tuple[int, ...] = (512, 659)
PREVIEW_CENTERS: tuple[Point, ...] = tuple(Point(x, y) for y in _PREVIEW_YS for x in _PREVIEW_XS)

# 确认弹窗卡片约比安全箱大 17%，左右品质底色带外移至 ±40..46 以避开中央物品图案。
_PREVIEW_QUALITY_REGIONS: tuple[tuple[int, int, int, int], ...] = (
    (-46, -32, -40, 22),
    (40, -32, 46, 22),
)
_PREVIEW_QUALITY_S_MIN: float = 40.0
_PREVIEW_QUALITY_V_MIN: float = 40.0

# 确认弹窗图标搜索窗半边长与缩放档位：源格安全箱 97×116、弹窗 114×130（比例约 0.85）。
PREVIEW_WINDOW_HALF: int = 44
_PREVIEW_SCALES: tuple[float, ...] = (0.76, 0.80, 0.84, 0.88, 0.92, 0.96)
PREVIEW_ICON_MATCH_MIN: float = 0.60
"""确认弹窗图标按三通道最低相关度核对。部分 S 级贵重物品约每 1.5 秒循环一次动画，
同一物品在不同动画相位也可能低于阈值，仅在数量和品质一致时等待图标恢复。
"""

# 空圈外沿会周期性变色。只采样勾号所在的 12×12 圈心，避开外沿和卡面动画。
_SELECT_RING_BOX: tuple[int, int, int, int] = (31, -54, 43, -42)
SELECT_CHANGE_MIN: float = 12.0
"""点选前后右上角勾选圈区域平均像素差阈值；未变化接近 0，勾选后圆心填充变化远大于该值。"""


@dataclass(frozen=True)
class PlannedSaleSlot:
    """待出售的一格本局安全箱物品快照。"""

    index: int
    """安全箱槽位下标（0 起，对应 ``WAREHOUSE_SAFE_CENTERS``）；入仓前安全箱快照取值。"""
    center: Point
    """该安全箱槽位 1080p 格心。"""
    quality: str
    """识别到的品质（C/B/A/S/Z）。"""
    item_type: str
    """识别到的物品类型（``SELL_TYPES`` 内）。"""
    icon: MatLike | None
    """安全箱格心图标裁剪（RGB），用于确认出售弹窗 1 对 1 核对。"""


@dataclass(frozen=True)
class PreviewVerifyResult:
    """确认出售弹窗的核对结论。"""

    ok: bool
    reason: str
    preview_count: int
    min_score: float = 0.0
    icon_mismatch: bool = False
    """数量和各品质件数均一致，只有图标未通过一一匹配。"""


def is_sellable(mark: BagelSlotMark, sell_items: Mapping[str, Collection[str]]) -> bool:
    """判断一格物品是否命中本局出售范围；未认出类型或品质的物品一律保留。"""
    return (
        mark.quality in ITEM_QUALITIES.get(mark.item_type, ())
        and mark.quality in sell_items.get(mark.item_type, ())
    )


def plan_safe_sale(
    screen: MatLike,
    sell_items: Mapping[str, Collection[str]],
) -> tuple[tuple[int, ...], tuple[PlannedSaleSlot, ...]] | None:
    """扫描结算仓库安全箱，返回 ``(已占用下标, 待售格快照)``；安全箱状态不明返回 None。

    Args:
        screen: 结算仓库整屏截图，RGB 1080p。
        sell_items: 允许出售的 ``{物品类型: 品质集合}``。
    """
    slots_state = inspect_safe_slots(screen, WAREHOUSE_SAFE_CENTERS)
    if slots_state is None:
        return None
    if not slots_state.occupied or not sell_items:
        return slots_state.occupied, ()
    planned: list[PlannedSaleSlot] = []
    for index in slots_state.occupied:
        center = WAREHOUSE_SAFE_CENTERS[index]
        # 出售设置的「数据存盘」对应迷宫存盘角标。此处按结算品质筛选，不改变局内拾取优先级。
        badge = identify_badge(screen, center)
        item_type = SELL_DISK if badge == ITEM_TYPE_MAZE_DISK else badge
        mark = BagelSlotMark(index, center, identify_quality(screen, center), item_type)
        if not is_sellable(mark, sell_items):
            continue
        planned.append(PlannedSaleSlot(
            index=mark.index,
            center=mark.center,
            quality=mark.quality,
            item_type=mark.item_type,
            icon=icon_patch(screen, mark.center, STACK_ICON_HALF),
        ))
    return slots_state.occupied, tuple(planned)


def safe_slot_select_patch(screen: MatLike, center: Point) -> MatLike | None:
    """裁出批量出售态下格子右上角勾选圈区域（RGB）；越界返回 None。"""
    left, top, right, bottom = _SELECT_RING_BOX
    x1, y1 = int(center.x) + left, int(center.y) + top
    x2, y2 = int(center.x) + right, int(center.y) + bottom
    if x1 < 0 or y1 < 0 or x2 > screen.shape[1] or y2 > screen.shape[0]:
        return None
    return screen[y1:y2, x1:x2]


def selection_patch_changed(
    before: MatLike,
    after: MatLike,
    center: Point,
    min_diff: float = SELECT_CHANGE_MIN,
) -> bool:
    """对比进入出售态基准帧与当前帧的勾选圈区域，判断该格是否已切换选中态。"""
    first = safe_slot_select_patch(before, center)
    second = safe_slot_select_patch(after, center)
    if first is None or second is None or first.shape != second.shape:
        return False
    diff = float(np.mean(np.abs(first.astype(np.float32) - second.astype(np.float32))))
    return diff >= min_diff


def identify_preview_quality(screen: MatLike, center: Point) -> str:
    """读取「确认出售以下道具」弹窗卡片的品质（Z/S/A/B/C），对不上返回 ``?``。

    Args:
        screen: 确认弹窗整屏截图，RGB 1080p。
        center: 弹窗槽位格心。
    """
    regions: list[MatLike] = []
    for left, top, right, bottom in _PREVIEW_QUALITY_REGIONS:
        x1, y1 = int(center.x) + left, int(center.y) + top
        x2, y2 = int(center.x) + right, int(center.y) + bottom
        if x1 < 0 or y1 < 0 or x2 > screen.shape[1] or y2 > screen.shape[0]:
            return QUALITY_UNKNOWN
        regions.append(screen[y1:y2, x1:x2])
    hsv = cv2.cvtColor(np.concatenate(regions, axis=1), cv2.COLOR_RGB2HSV)
    hue, sat, value = (float(item) for item in np.median(hsv.reshape(-1, 3), axis=0))
    if sat < _PREVIEW_QUALITY_S_MIN or value < _PREVIEW_QUALITY_V_MIN:
        return QUALITY_UNKNOWN
    if hue <= 12 or hue >= 165:
        return 'Z'
    if 16 <= hue <= 42:
        return 'S'
    if 120 <= hue <= 160:
        return 'A'
    if 90 <= hue <= 119:
        return 'B'
    if 50 <= hue <= 85:
        return 'C'
    return QUALITY_UNKNOWN


def preview_icon_match_score(source_icon: MatLike | None, preview_window: MatLike | None) -> float:
    """安全箱图标与确认弹窗大卡图标的相关度，三通道单独比对取最差通道。

    Args:
        source_icon: 安全箱源格图标裁剪（RGB）。
        preview_window: 确认弹窗槽位搜索窗（RGB）。
    """
    if source_icon is None or preview_window is None or source_icon.size == 0 or preview_window.size == 0:
        return -1.0
    item = source_icon.astype(np.float32)
    window = preview_window.astype(np.float32)
    if any(float(np.std(item[:, :, channel])) < 1.0 for channel in range(3)):
        return -1.0
    best = -1.0
    for scale in _PREVIEW_SCALES:
        size = (
            max(item.shape[1], round(window.shape[1] * scale)),
            max(item.shape[0], round(window.shape[0] * scale)),
        )
        scaled = cv2.resize(window, size, interpolation=cv2.INTER_AREA)
        # 三个通道必须在同一位置、同一缩放档匹配，避免拼出实际不存在的图标。
        scores = [
            cv2.matchTemplate(scaled[:, :, channel], item[:, :, channel], cv2.TM_CCOEFF_NORMED)
            for channel in range(3)
        ]
        best = max(best, float(np.minimum.reduce(scores).max()))
    return best


def verify_sale_preview(
    screen: MatLike,
    planned: Sequence[PlannedSaleSlot],
    min_icon_score: float = PREVIEW_ICON_MATCH_MIN,
) -> PreviewVerifyResult:
    """核对「确认出售以下道具」弹窗中的物品是否与本局计划出售格 1 对 1 一致。

    数量不等、任一品质不符、或找不到满足图标阈值的 1 对 1 匹配时均拒绝确认出售。

    Args:
        screen: 确认弹窗整屏截图，RGB 1080p。
        planned: 本局计划出售的安全箱物品快照（最多 5 件，全部落在弹窗首排）。
        min_icon_score: 图标三通道最低相关度阈值。
    """
    if not 1 <= len(planned) <= len(WAREHOUSE_SAFE_CENTERS):
        return PreviewVerifyResult(False, '计划出售清单数量无效', 0)
    if screen is None or screen.shape != (1080, 1920, 3):
        return PreviewVerifyResult(False, '确认弹窗截图尺寸无效', 0)
    occupied = [center for center in PREVIEW_CENTERS if slot_occupied(screen, center)]
    if len(occupied) != len(planned):
        return PreviewVerifyResult(
            False,
            f'确认弹窗物品数不符（预期 {len(planned)}，实测 {len(occupied)}）',
            len(occupied),
        )
    qualities = [identify_preview_quality(screen, center) for center in occupied]
    expected = [slot.quality for slot in planned]
    if sorted(qualities) != sorted(expected):
        return PreviewVerifyResult(
            False,
            f'确认弹窗物品品质不符（预期 {"、".join(expected)}，实测 {"、".join(qualities)}）',
            len(occupied),
        )
    windows = [icon_patch(screen, center, PREVIEW_WINDOW_HALF) for center in occupied]
    count = len(planned)
    scores: list[list[float]] = [[-1.0] * count for _ in range(count)]
    for src_idx, slot in enumerate(planned):
        for dst_idx in range(count):
            if qualities[dst_idx] != slot.quality:
                continue
            scores[src_idx][dst_idx] = preview_icon_match_score(slot.icon, windows[dst_idx])

    best_min = -1.0
    for assignment in permutations(range(count)):
        pair_min = min(scores[src_idx][dst_idx] for src_idx, dst_idx in enumerate(assignment))
        if pair_min > best_min:
            best_min = pair_min
    if best_min < min_icon_score:
        return PreviewVerifyResult(
            False,
            f'确认弹窗物品图标不符（最低图标匹配 {best_min:.2f}）',
            len(occupied),
            best_min,
            icon_mismatch=True,
        )
    return PreviewVerifyResult(True, '确认弹窗 1 对 1 核对通过', len(occupied), best_min)
