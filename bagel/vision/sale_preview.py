"""本局安全箱与撤离奖励的出售规划、点选核验与确认弹窗 1 对 1 核对。

所有图像处理函数按框架统一约定使用 RGB 1080p 截图。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING

import cv2
import numpy as np
from one_dragon.base.geometry.point import Point
from scipy.optimize import linear_sum_assignment

from ..defs import ITEM_QUALITIES, SELL_DISK
from .item_vision import (
    ITEM_TYPE_MAZE_DISK,
    QUALITY_UNKNOWN,
    STACK_ICON_HALF,
    STACKABLE_TYPES,
    BagelSlotMark,
    icon_patch,
    identify_badge,
    identify_quality,
)
from .screen import read_area
from .slots import (
    WAREHOUSE_REWARD_CENTERS,
    WAREHOUSE_SAFE_CENTERS,
    inspect_safe_slots,
    safe_occupied_indices,
    slot_occupied,
)

if TYPE_CHECKING:
    from cv2.typing import MatLike
    from zzz_od.context.zzz_context import ZContext

# 本局格下标固定，空格、锁定格和售后消失的奖励栏均不改变其他格的编号。
SALE_CENTERS = WAREHOUSE_SAFE_CENTERS + WAREHOUSE_REWARD_CENTERS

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
    """待出售的一格本局物品快照。"""

    index: int
    """对应 ``SALE_CENTERS``，安全箱 0–4，撤离奖励 5–9。"""
    center: Point
    """该槽位的 1080p 格心。"""
    quality: str
    """识别到的品质（C/B/A/S/Z）。"""
    item_type: str
    """识别到的物品类型（``SELL_TYPES`` 内）。"""
    icon: MatLike | None
    """格心图标裁剪（RGB），用于确认出售弹窗 1 对 1 核对。"""
    quantity: MatLike | None = None
    """可叠放物品的数量字形，缺失时不能通过弹窗核对。"""

    @property
    def label(self) -> str:
        """两栏各自从第 1 格开始显示。"""
        if self.index < len(WAREHOUSE_SAFE_CENTERS):
            return f'安全箱格 {self.index + 1}'
        return f'撤离奖励格 {self.index - len(WAREHOUSE_SAFE_CENTERS) + 1}'


@dataclass(frozen=True)
class PreviewVerifyResult:
    """确认出售弹窗的核对结论。"""

    ok: bool
    reason: str
    preview_count: int
    min_score: float = 0.0
    icon_mismatch: bool = False
    """数量和品质可以一一配对，图标仍需等待动画。"""


def is_sellable(mark: BagelSlotMark, sell_items: Mapping[str, Collection[str]]) -> bool:
    """判断一格物品是否命中本局出售范围；未认出类型或品质的物品一律保留。"""
    # 自定义 Z 品质只适用于安全箱。特殊奖励与未知类型不在可售类型表中。
    if mark.index >= len(WAREHOUSE_SAFE_CENTERS) and mark.quality == 'Z':
        return False
    return (
        mark.quality in ITEM_QUALITIES.get(mark.item_type, ())
        and mark.quality in sell_items.get(mark.item_type, ())
    )


def reward_occupied_indices(ctx: ZContext, screen: MatLike) -> tuple[int, ...] | None:
    """只在首行标题明确为撤离奖励时读上排。售后须认出背包上移才能按整栏消失处理。"""
    title = ''.join(read_area(ctx, screen, '贝果-仓库', '左栏首行标题').split()).casefold()
    if title.startswith(('背包', 'backpack')):
        return ()
    if title not in ('撤离奖励', 'extractionrewards', 'evacuationrewards'):
        return None
    row = inspect_safe_slots(screen, WAREHOUSE_REWARD_CENTERS)
    if row is None or row.locked:
        return None
    return tuple(len(WAREHOUSE_SAFE_CENTERS) + index for index in row.occupied)


def sale_occupied_indices(ctx: ZContext, screen: MatLike) -> tuple[int, ...] | None:
    """合并两栏已占用格，任一栏状态不明都不能据此出售。"""
    safe = safe_occupied_indices(screen)
    if safe is None:
        return None
    rewards = reward_occupied_indices(ctx, screen)
    return None if rewards is None else safe + rewards


def _quantity_glyph(screen: MatLike, center: Point, offset: int) -> MatLike | None:
    """两处数量字号相同。按白字重心对齐，保留多位数字间距和抗锯齿灰度。"""
    x, y = int(center.x), int(center.y) + offset
    patch = screen[y - 9:y + 10, x - 36:x + 36]
    if patch.shape != (19, 72, 3):
        return None
    ink = patch.min(axis=2)
    ink[ink < 55] = 0
    left, _, width, height = cv2.boundingRect(ink)
    if not (5 <= width <= 40 and 11 <= height <= 16 and abs(left + width / 2 - 36) <= 3):
        return None
    moments = cv2.moments(ink)
    dx = 36 - moments['m10'] / moments['m00']
    dy = 10 - moments['m01'] / moments['m00']
    shift = np.array([[1.0, 0.0, dx], [0.0, 1.0, dy]])
    return cv2.warpAffine(ink.astype(np.float32), shift, (72, 21))


def _same_quantity(source: MatLike | None, target: MatLike | None) -> bool:
    """逐块比较笔画，避免十位相同掩盖个位变化。"""
    if source is None or target is None:
        return False
    # 51 格实拍材料交叉比对，同数字最大差约 28，不同数字最小差约 81。
    return float(np.abs(cv2.blur(source - target, (4, 4))).max()) < 50


def plan_safe_sale(
    ctx: ZContext,
    screen: MatLike,
    sell_items: Mapping[str, Collection[str]],
) -> tuple[tuple[int, ...], tuple[PlannedSaleSlot, ...]] | None:
    """扫描结算仓库两栏，返回 ``(已占用下标, 待售格快照)``，状态不明返回 None。

    Args:
        ctx: 读取左栏首行标题的运行上下文。
        screen: 结算仓库整屏截图，RGB 1080p。
        sell_items: 允许出售的 ``{物品类型: 品质集合}``。
    """
    occupied = sale_occupied_indices(ctx, screen)
    if occupied is None:
        return None
    planned: list[PlannedSaleSlot] = []
    for index in occupied:
        center = SALE_CENTERS[index]
        # 出售设置的「数据存盘」对应迷宫存盘角标。此处按结算品质筛选，不改变局内拾取优先级。
        badge = identify_badge(screen, center)
        item_type = SELL_DISK if badge == ITEM_TYPE_MAZE_DISK else badge
        mark = BagelSlotMark(index, center, identify_quality(screen, center), item_type)
        if not is_sellable(mark, sell_items):
            continue
        quantity = None
        if item_type in STACKABLE_TYPES:
            quantity = _quantity_glyph(screen, center, 38)
            if quantity is None:
                return None
        planned.append(PlannedSaleSlot(
            index=mark.index,
            center=mark.center,
            quality=mark.quality,
            item_type=mark.item_type,
            icon=icon_patch(screen, mark.center, STACK_ICON_HALF),
            quantity=quantity,
        ))
    return occupied, tuple(planned)


def safe_slot_select_patch(screen: MatLike, center: Point) -> MatLike | None:
    """裁出批量出售态下格子右上角勾选圈区域（RGB）；越界返回 None。"""
    left, top, right, bottom = _SELECT_RING_BOX
    # 实拍两排圈心分别在 y=183、849，相对格心上移 47、48 像素。
    if center.y == WAREHOUSE_REWARD_CENTERS[0].y:
        top += 1
        bottom += 1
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


def preview_icon_match_score(
    source_icon: MatLike | None, preview_window: MatLike | None, animated: bool = False,
) -> float:
    """本局物品与确认弹窗大卡图标的相关度，三通道单独比对取最差通道。

    Args:
        source_icon: 本局源格图标裁剪（RGB）。
        preview_window: 确认弹窗槽位搜索窗（RGB）。
        animated: S、Z 级贵重物品的局部图案会移动，只核对整体色偏。
    """
    if source_icon is None or preview_window is None or source_icon.size == 0 or preview_window.size == 0:
        return -1.0
    item = source_icon.astype(np.float32)
    window = preview_window.astype(np.float32)
    if any(float(np.std(item[:, :, channel])) < 1.0 for channel in range(3)):
        return -1.0
    best = -1.0
    aligned = None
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
        _, score, _, (x, y) = cv2.minMaxLoc(np.minimum.reduce(scores))
        if score > best:
            best = score
            aligned = scaled[y:y + item.shape[0], x:x + item.shape[1]]
    if aligned is not None and best > 0:
        # 相关度会消去各通道均值。只在最佳位置复核原色，避免同形异色的罐装材料混淆。
        delta = item - aligned
        if np.abs(delta.mean(axis=(0, 1))).max() > (25 if animated else 20):
            return 0.0
        if not animated:
            chroma = delta.max(axis=2) - delta.min(axis=2)
            if cv2.blur(chroma, (16, 16)).max() > 65:
                return 0.0
    return best


def _best_min_score(scores: np.ndarray) -> float:
    """二分能完整配对的最高分界，保留原先最大化最低分的语义，复杂度 O(n³ log n)。"""
    levels = np.unique(scores)
    low, high = 0, len(levels)
    while low + 1 < high:
        mid = (low + high) // 2
        # 低于分界的边代价为 1，其余为 0。只有总代价为 0 才能让每一对都达标。
        below = scores < levels[mid]
        rows, cols = linear_sum_assignment(below)
        if below[rows, cols].any():
            high = mid
        else:
            low = mid
    return float(levels[low])


def verify_sale_preview(
    screen: MatLike,
    planned: Sequence[PlannedSaleSlot],
    min_icon_score: float = PREVIEW_ICON_MATCH_MIN,
) -> PreviewVerifyResult:
    """核对「确认出售以下道具」弹窗中的物品是否与本局计划出售格 1 对 1 一致。

    数量不等、任一品质不符、或找不到满足图标阈值的 1 对 1 匹配时均拒绝确认出售。

    Args:
        screen: 确认弹窗整屏截图，RGB 1080p。
        planned: 本局实际最多 10 格，核对器支持弹窗两排共 14 格。
        min_icon_score: 图标三通道最低相关度阈值。
    """
    if not 1 <= len(planned) <= len(PREVIEW_CENTERS):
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
    quantities = [_quantity_glyph(screen, center, 49) for center in occupied]

    def score_row(slot: PlannedSaleSlot) -> list[float]:
        # 品质、数量和图标必须属于同一对格子，不能各自打乱后独立核对。
        animated = slot.item_type == '贵重物品' and slot.quality in ('S', 'Z')
        row = []
        for quality, window, quantity in zip(qualities, windows, quantities, strict=True):
            if quality != slot.quality or (
                slot.item_type in STACKABLE_TYPES and not _same_quantity(slot.quantity, quantity)
            ):
                row.append(-1.0)
            else:
                # 负值只标记品质或数量不能配对。动画相位造成的低分仍可等待后续帧。
                row.append(max(0.0, preview_icon_match_score(slot.icon, window, animated)))
        return row

    if len(planned) <= len(WAREHOUSE_SAFE_CENTERS):
        scores = [score_row(slot) for slot in planned]
    else:
        # 大清单的耗时主要在 OpenCV 多尺度比对。各行只读同一帧，不跨帧复用分数。
        with ThreadPoolExecutor(max_workers=8) as pool:
            scores = list(pool.map(score_row, planned))
    best_min = _best_min_score(np.asarray(scores))
    if best_min <= 0 or best_min < min_icon_score:
        return PreviewVerifyResult(
            False,
            '确认弹窗物品或数量与计划不符',
            len(occupied),
            best_min,
            icon_mismatch=best_min >= 0,
        )
    return PreviewVerifyResult(True, '确认弹窗物品核对通过', len(occupied), best_min)
