"""小地图镜头朝向识别。

流程：
1. 先 H 滤黄、再 S 滑窗求镜头朝向：圆心用几何中心 (100, 100)，
   即角色位置，不再检测菱形；H 14~26、V ≤ 219 先拦掉
   白天蓝底，门内每圈 360 点取 S 剖面，117 点宽的楔子滑一圈，
   楔内 S 和最大的位置即朝向；并列最高时取连续并列段的中点，
   起点到中线加 (117 - 1) / 2 度。先取 23、28 两圈，
   差 3 度内直接平均收；否则按甜点区顺序加圈，出现 3 圈互差 4 度内即平均收。
   黄底上门约等于直通，退化成纯 S；白天门把蓝底拦掉才不偏。
2. 背景污染时换严门重读：已取各圈楔外得分占全圈的平均比例超过
   0.2，说明黄门放进了大片背景（例如仓储二层的黄色海报），
   改用 H 21~26 的严门重算一遍。严门的楔外比例更低、且与黄门读数相差
   超过 15 度时才考虑采用。拉闸图标的光环叠到采样圈时，保留离图标方向较远的读数。

角度约定：正右为 0，逆时针增加，取值 0~360。

本模块是插件 plugins/map_overlay 朝向算法的独立移植，两边不共享代码。
"""

from __future__ import annotations

import math
from functools import lru_cache

import cv2
import numpy as np
from cv2.typing import MatLike

from .template import load_template

SECTOR_CENTER_OFFSET: tuple[float, float] = (0.0, 0.0)
"""镜头圆心相对几何中心的偏移。201 图几何中心 (100, 100)，直接使用。"""

SECTOR_WEDGE_WIDTH: float = 117.0
"""滑窗楔宽。5 张样本张角 115~119，均值 117；扇形角宽固定，只转中线。"""

SECTOR_STEP_DEGREE: float = 1.0
"""滑窗采样步长。2 度版有张贴线到 2.8 度，1 度压到 1.3，耗时一样。"""

SECTOR_RING_ORDER: list[int] = [23, 28, 24, 30, 22, 26, 25, 27, 29, 31, 32, 33]
"""渐进取圈顺序。22~33 是甜点区（单圈最大 3.3 度内）；34 及外圈崩到 30 度以上，
21 内圈散，不进。先取前两圈，不稳再往后加。"""

SECTOR_YELLOW_H_MIN: float = 14.0
"""黄门下限。扇形 24，黄底 21~23 也在门内（门在黄底上约等于直通）；
白天蓝底 100 直接拦掉。"""

SECTOR_YELLOW_H_MAX: float = 26.0
"""黄门上限。朝向素材 50 张里扇区在采样圈上的像素色相都在 14~25。

黑水基地的小地图图标带一圈黄绿色光环，色相 29~34；上限 34 时光环整圈进门，
扇区转到图标附近就被拉偏，读数在两个方向之间跳。上限压到 26 把光环拦掉。"""

SECTOR_VALUE_MAX: int = 219
"""门内亮度上限。扇区是半透明叠色，朝向素材 50 张采样圈上的扇区像素亮度都低于 220；
图标本体是不透明的亮黄色，亮度到 255。拦掉高亮像素，图标只剩描边还在门内。"""

SECTOR_STRICT_H_MIN: float = 21.0
"""严门下限。扇区（含叠在黄色海报上的部分）色相 20~25；仓储二层黄色海报 16~19，
落在黄门内、严门外。只在背景污染时启用：部分背景上的扇区色相会降到 12~19，
平时用严门会丢扇区。"""

SECTOR_CLUTTER_RATIO: float = 0.2
"""背景污染线：已取各圈楔外得分占全圈的平均比例超过它才换严门。
仓储二层海报帧多在 0.4 以上，宽门读错的最低 0.24；朝向基准 50 张中只有
yellowbg_234 约 0.204 越线，由 ``SECTOR_STRICT_MIN_GAP`` 挡住不换门。"""

SECTOR_STRICT_MIN_GAP: float = 15.0
"""严门采用线（度）：越过污染线后，严门与黄门读数相差超过它才采用严门。

5 张海报素材两者相差 31~162 度。图标或暖色背景让污染度越线时，两者多数只差
几度，这时严门丢掉的扇区像素比拦掉的背景更多，读数反而更差，保留黄门读数；
yellowbg_234 差 6 度。录屏帧上取 10~20 度时误差超过 16 度的帧数相同，25 度会漏掉一张
黄门偏 30 度、两者差 21 度的帧，10 度会让一张图标帧从 1.5 度变成 12.8 度。
海报只把黄门拉偏十几度的帧仍用黄门读数。"""

SECTOR_TWO_DIFF: float = 3.0
"""两圈稳定线：差它以内直接平均收。人工误差红线 3 度。"""

SECTOR_GROUP_DEGREE: float = 4.0
"""稳定组半径：3 圈互差它以内即收敛取平均。"""

SWITCH_HALO_RADIUS = 29
"""黑水基地拉闸图标光环半径，超出采样圈的不参与方向选择。"""

SWITCH_MIN_SCORE = 0.8
"""只认带双闪电的电池图标。图标被光效遮住、无法确认时沿用原判断。"""


def _angle_delta(first: float, second: float) -> float:
    """两角度的有符号差，收到 (-180, 180]。"""
    return (first - second + 180.0) % 360.0 - 180.0


def _circular_mean(angles: list[float]) -> float:
    """方向矢量平均，避免 0/360 接缝被拉偏。"""
    sum_x = float(sum(math.cos(math.radians(a)) for a in angles))
    sum_y = float(sum(math.sin(math.radians(a)) for a in angles))
    return math.degrees(math.atan2(sum_y, sum_x)) % 360.0


@lru_cache(maxsize=64)
def _ring_pixels(
    height: int, width: int, center_x: float, center_y: float, radius: float,
) -> tuple[np.ndarray, np.ndarray]:
    """缓存各采样角对应的像素下标，主线与转向线程共用。"""
    degs = np.arange(0.0, 360.0, SECTOR_STEP_DEGREE)
    radians = np.deg2rad(degs)
    cosines, sines = np.cos(radians), np.sin(radians)
    xs = np.clip(
        np.round(center_x + radius * cosines).astype(np.int32), 0, width - 1)
    ys = np.clip(
        np.round(center_y - radius * sines).astype(np.int32), 0, height - 1)
    return ys, xs


def _ring_estimate(
    field: np.ndarray, center_x: float, center_y: float, radius: float,
) -> tuple[float, float | None]:
    """单圈估计：该圈黄门内 S 剖面上楔内和最大的中线。

    多个起点并列最高时，取包含第一个最大值的连续并列段的中点；
    全圈同分时没有可用方向，退回第一个起点。

    Args:
        field: 黄门内 S（门外已置零）。
        center_x: 固定圆心 x。
        center_y: 固定圆心 y。
        radius: 采样半径。

    Returns:
        (该圈估计的朝向, 楔外得分占全圈的比例)。全圈得分为 0 时比例为 None。
    """
    ys, xs = _ring_pixels(*field.shape[:2], center_x, center_y, radius)
    count = len(xs)
    profile = field[ys, xs].astype(np.float64)
    window = int(round(SECTOR_WEDGE_WIDTH / SECTOR_STEP_DEGREE))
    extended = np.concatenate([profile, profile[:window]])
    cumsum = np.empty(len(extended) + 1, np.float64)
    cumsum[0] = 0.0
    np.cumsum(extended, out=cumsum[1:])
    sums = cumsum[window:window + count] - cumsum[:count]
    index = int(np.argmax(sums))
    # 楔子比该圈黄色宽时，相邻多个起点都能罩全黄色、得分并列。
    # 取第一个会让读数整体偏小，改取连续并列段的圆周中点。
    # 得分是整数相加，可以直接比较相等。
    is_top = sums == sums[index]
    start = end = index
    if not is_top.all():
        while is_top[(start - 1) % count]:
            start -= 1
        while is_top[(end + 1) % count]:
            end += 1
    middle = (start + end) / 2
    # window 个点首尾只跨 window - 1 个步长，中线离起点 (window - 1) / 2 个步长。
    angle = float(((middle + (window - 1) / 2) * SECTOR_STEP_DEGREE) % 360.0)
    total = float(profile.sum())
    outside = (total - float(sums[index])) / total if total > 0.0 else None
    return angle, outside


def _field_estimate(
    field: np.ndarray, center_x: float, center_y: float,
) -> tuple[float, float]:
    """在一张门内 S 图上按甜点区顺序取圈，两圈起步、差异大加圈到稳定组。

    Args:
        field: 门内 S（门外已置零），至少有一个正值。
        center_x: 固定圆心 x。
        center_y: 固定圆心 y。

    Returns:
        (镜头朝向, 已取各圈楔外比例的平均)。已取的圈全为 0 分时比例记 0。
    """
    values: list[float] = []
    outsides: list[float] = []
    angle: float | None = None
    for radius in SECTOR_RING_ORDER:
        value, outside = _ring_estimate(field, center_x, center_y, float(radius))
        values.append(value)
        if outside is not None:
            outsides.append(outside)
        if len(values) == 2:
            if abs(_angle_delta(values[0], values[1])) <= SECTOR_TWO_DIFF:
                angle = _circular_mean(values)
                break
        elif len(values) >= 3:
            for cand in values:
                members = [
                    v for v in values
                    if abs(_angle_delta(v, cand)) <= SECTOR_GROUP_DEGREE
                ]
                if len(members) >= 3:
                    angle = _circular_mean(members)
                    break
            if angle is not None:
                break
    if angle is None:
        angle = _circular_mean(values)
    clutter = float(np.mean(outsides)) if outsides else 0.0
    return angle, clutter


def _switch_direction(rgb: MatLike, center_x: float, center_y: float) -> float | None:
    """只在两种读数有分歧时定位拉闸图标，不用光环颜色代替图标。"""
    try:
        template = load_template('minimap_switch')
    except (OSError, cv2.error):
        return None
    if template is None:
        return None
    raw, _ = template
    if raw.ndim != 3 or raw.shape[2] != 3 or raw.dtype != rgb.dtype:
        return None
    height, width = raw.shape[:2]
    reach = max(SECTOR_RING_ORDER) + SWITCH_HALO_RADIUS
    left = max(0, int(center_x) - reach - width // 2)
    top = max(0, int(center_y) - reach - height // 2)
    area = rgb[top:int(center_y) + reach + height // 2 + 1, left:int(center_x) + reach + width // 2 + 1]
    if area.shape[0] < height or area.shape[1] < width:
        return None
    scores = cv2.matchTemplate(
        cv2.cvtColor(area, cv2.COLOR_RGB2GRAY), cv2.cvtColor(raw, cv2.COLOR_RGB2GRAY), cv2.TM_CCOEFF_NORMED,
    )
    _, score, _, (x, y) = cv2.minMaxLoc(scores)
    if score < SWITCH_MIN_SCORE:
        return None
    dx = left + x + width // 2 - center_x
    dy = center_y - (top + y + height // 2)
    if not 0 < math.hypot(dx, dy) <= reach:
        return None
    return math.degrees(math.atan2(dy, dx)) % 360.0


def _sector_angle(
    rgb: MatLike, center_x: float, center_y: float,
) -> float | None:
    """先 H 滤黄、再 S 滑窗求镜头朝向；背景污染时换严门重读。

    白天蓝底 S 高（r28 圈 60~150 度均值约 154），纯 S 滑窗被宽蓝底淹掉，
    指到 84~119 度；先过 H 14~26 黄门，蓝底直接拦掉，r23 回到 2.5 度。
    黄底上门约等于直通（扇形 24、黄底 21~23），退化成纯 S，之前 5 张的
    1.3 度还在。门内只看 S，不看 V：黄底 5 张上 V 门版有张偏 12 度。
    r28 北半截常被墙切掉、单圈往南偏（299.5），靠多圈投票纠回 2.5。

    仓储二层的黄色海报色相 16~19，整片落在黄门内，楔子会去罩海报，
    读数在几十到上百度之间跳。这时楔外得分占比高，换 H 21~26 严门
    把海报拦掉。严门的楔外占比更低、且读数与黄门相差超过 15 度才考虑换门。
    拉闸图标也能让严门的得分集中，但会偏向图标，此时保留离图标更远的读数。

    Args:
        rgb: 小地图 RGB 图，正方形。
        center_x: 固定圆心 x。
        center_y: 圆心 y。

    Returns:
        镜头朝向角度；门内全空（小地图消失）时返回 None。
    """
    height, width = rgb.shape[:2]
    radius = max(SECTOR_RING_ORDER) + 1
    left, top = max(0, int(center_x - radius)), max(0, int(center_y - radius))
    right, bottom = min(width, int(center_x + radius) + 1), min(height, int(center_y + radius) + 1)
    central = np.s_[top:bottom, left:right]
    hsv = cv2.cvtColor(rgb[central], cv2.COLOR_RGB2HSV)

    def score_field(lower: float) -> np.ndarray | None:
        # 只有采样圈读分值，整图的“是否完全无黄”另有语义：圈外有黄时
        # 须保留原来的零分投票。因此中心没有黄时仍核对整张小地图。
        mask = cv2.inRange(hsv, (lower, 1, 0), (SECTOR_YELLOW_H_MAX, 255, SECTOR_VALUE_MAX))
        if cv2.countNonZero(mask) == 0:
            entire = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
            if cv2.countNonZero(cv2.inRange(entire, (lower, 1, 0), (SECTOR_YELLOW_H_MAX, 255, SECTOR_VALUE_MAX))) == 0:
                return None
        field = np.zeros((height, width), np.uint8)
        cv2.bitwise_and(hsv[:, :, 1], mask, dst=field[central])
        return field

    field = score_field(SECTOR_YELLOW_H_MIN)
    if field is None:
        return None
    try:
        angle, clutter = _field_estimate(field, center_x, center_y)
        if clutter <= SECTOR_CLUTTER_RATIO:
            return angle
        strict = score_field(SECTOR_STRICT_H_MIN)
        if strict is None:
            return angle
        strict_angle, strict_clutter = _field_estimate(strict, center_x, center_y)
        if strict_clutter < clutter and abs(_angle_delta(strict_angle, angle)) > SECTOR_STRICT_MIN_GAP:
            direction = _switch_direction(rgb, center_x, center_y)
            if (direction is not None
                    and abs(_angle_delta(angle, direction)) > abs(_angle_delta(strict_angle, direction))):
                return angle
            return strict_angle
        return angle
    except Exception:
        return None


def analyze(
    rgb: MatLike,
) -> tuple[float | None, float | None, float | None, float, tuple[float, float]]:
    """只算镜头朝向与固定圆心，不再检测菱形。

    圆心即角色位置，直接用几何中心。返回保持 5 元组，
    角色朝向两项恒为 None、半径恒为 0.0，调用方解包不用改。

    Args:
        rgb: 小地图 RGB 图，正方形。

    Returns:
        (None, None, 镜头朝向, 0.0, 圆心)。
        扫不到可信扇形时镜头朝向为 None。圆心为几何中心。
    """
    height, width = rgb.shape[:2]
    geo_x, geo_y = (width - 1) / 2, (height - 1) / 2
    center_x = geo_x + SECTOR_CENTER_OFFSET[0]
    center_y = geo_y + SECTOR_CENTER_OFFSET[1]
    center = (center_x, center_y)

    sector_value = _sector_angle(rgb, center_x, center_y)
    return None, None, sector_value, 0.0, center
