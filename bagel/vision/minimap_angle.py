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
   超过 15 度时才采用；差得少说明黄门本来就没被拉偏，保留黄门读数。
3. 按移动顶点模型联合校验扇区内部和两条边：粗读数双边暖色阶跃已清晰时直接保留；
   否则在遮挡感知的边线与核心联合打分中校正单侧遮挡，未校正时再用双边暖色阶跃
   补救近中心遮挡与暖色背景偏移。

角度约定：正右为 0，逆时针增加，取值 0~360。

本模块是插件 plugins/map_overlay 朝向算法的独立移植，两边不共享代码。
"""

from __future__ import annotations

import math
from functools import lru_cache

import cv2
import numpy as np
from cv2.typing import MatLike

SECTOR_CENTER_OFFSET: tuple[float, float] = (0.0, 0.0)
"""镜头圆心相对几何中心的偏移。201 图几何中心 (100, 100)，直接使用。"""

SECTOR_WEDGE_WIDTH: float = 117.0
"""滑窗楔宽。5 张样本张角 115~119，均值 117；扇形角宽固定，只转中线。"""

SECTOR_STEP_DEGREE: float = 1.0
"""滑窗采样步长。2 度版有张贴线到 2.8 度，1 度压到 1.3，耗时一样。"""

SECTOR_RING_ORDER: list[int] = [23, 28, 24, 30, 22, 26, 25, 27, 29, 31, 32, 33]
"""渐进取圈顺序。22~33 是甜点区（单圈最大 3.3 度内）；34 及外圈崩到 30 度以上，
21 内圈散，不进。先取前两圈，不稳再往后加。"""
if len(SECTOR_RING_ORDER) * 2 >= 32:
    raise ValueError("扇区采样圈过多，低 5 位证据和会进位到遮挡计数")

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

_SEARCH = 36
"""在滑窗读数两侧各搜索 36 度，覆盖单侧大面积或近中心遮挡造成的中线偏移。"""

_CORE = 30
"""核心半宽（度），与两边各留约 23 度余量。"""

_EDGE = 6
"""边界内外各取 6 度（约 3 像素），覆盖锯齿过渡。"""

_APEX_OFFSET_X = -0.08
_APEX_OFFSET_Y = -0.72
_APEX_SHIFT = 2.83
_HALF_ANGLE = math.radians(58.35)
"""docs/heading.md 的移动顶点几何：人物位置偏移、顶点前移量与半张角。"""

_RAY_CLIP = 32.0
"""双边暖色阶跃的单点限幅，约为 8 位动态范围的 1/8，防止局部强边支配整条射线。"""

_RAY_DISTANCES = range(16, 48, 3)
"""避开中心箭头并延伸至 46 像素，近中心遮挡后仍能采到外段边线。"""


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
    height: int, width: int, center_x: float, center_y: float,
    left: int, top: int, crop_width: int, radius: float,
) -> tuple[np.ndarray, int, int]:
    """缓存裁剪区内的圆周滑窗展开下标，保持与全图取整逐像素一致。"""
    radians = np.deg2rad(np.arange(0.0, 360.0, SECTOR_STEP_DEGREE))
    xs = np.clip(np.round(center_x + radius * np.cos(radians)).astype(np.intp), 0, width - 1) - left
    ys = np.clip(np.round(center_y - radius * np.sin(radians)).astype(np.intp), 0, height - 1) - top
    flat = ys * crop_width + xs
    window = int(round(SECTOR_WEDGE_WIDTH / SECTOR_STEP_DEGREE))
    indices = np.concatenate((flat, flat[:window]))
    indices.flags.writeable = False
    return indices, len(flat), window


def _ring_estimate(
    flat_field: np.ndarray, height: int, width: int,
    center_x: float, center_y: float, left: int, top: int, crop_width: int, radius: float,
) -> tuple[float, float | None]:
    """单圈估计：该圈黄门内 S 剖面上楔内和最大的中线，并列取连续段中点。"""
    indices, count, window = _ring_pixels(
        height, width, center_x, center_y, left, top, crop_width, radius)
    cumsum = cv2.integral(flat_field[indices][None, :])[1]
    sums = cumsum[window:window + count] - cumsum[:count]
    index = int(sums.argmax())
    top_score = int(sums[index])
    start = end = index
    if top_score != int(sums.min()):
        while sums[(start - 1) % count] == top_score:
            start -= 1
        while sums[(end + 1) % count] == top_score:
            end += 1
    middle = (start + end) / 2
    angle = float(((middle + (window - 1) / 2) * SECTOR_STEP_DEGREE) % 360.0)
    total = int(cumsum[count])
    outside = (total - top_score) / total if total > 0 else None
    return angle, outside


def _field_estimate(
    field: np.ndarray, height: int, width: int,
    center_x: float, center_y: float, left: int, top: int,
) -> tuple[float, float]:
    """在中心裁剪门内 S 图上按甜点区顺序取圈，两圈起步、差异大加圈到稳定组。"""
    crop_width = field.shape[1]
    flat = field.ravel()
    values: list[float] = []
    outsides: list[float] = []
    angle: float | None = None
    for radius in SECTOR_RING_ORDER:
        value, outside = _ring_estimate(
            flat, height, width, center_x, center_y, left, top, crop_width, float(radius))
        values.append(value)
        if outside is not None:
            outsides.append(outside)
        if len(values) == 2:
            if abs(_angle_delta(values[0], values[1])) <= SECTOR_TWO_DIFF:
                angle = _circular_mean(values)
                break
        elif len(values) >= 3:
            for cand in values:
                members = [v for v in values if abs(_angle_delta(v, cand)) <= SECTOR_GROUP_DEGREE]
                if len(members) >= 3:
                    angle = _circular_mean(members)
                    break
            if angle is not None:
                break
    if angle is None:
        angle = _circular_mean(values)
    clutter = sum(outsides) / len(outsides) if outsides else 0.0
    return angle, clutter


@lru_cache(maxsize=8)
def _sector_pixels(height: int, width: int, cx: float, cy: float) -> np.ndarray:
    """以拟合人物位置为圆心，把各圈左边、右边、核心对齐到同一候选朝向。"""
    radii = np.asarray(SECTOR_RING_ORDER)[:, None]
    # 顶点沿朝向前移，圈上看到的半张角随半径变化。
    half = _HALF_ANGLE - np.arcsin(_APEX_SHIFT * math.sin(_HALF_ANGLE) / radii)
    padding = _SEARCH + _CORE
    theta = np.deg2rad(np.arange(-padding, 360 + padding))
    angles = theta + np.stack((half, -half, np.zeros_like(half)))
    xs = np.rint(cx + _APEX_OFFSET_X + radii * np.cos(angles)).astype(np.intp)
    ys = np.rint(cy + _APEX_OFFSET_Y - radii * np.sin(angles)).astype(np.intp)
    indices = np.clip(ys, 0, height - 1) * width + np.clip(xs, 0, width - 1)
    indices.flags.writeable = False
    return indices


@lru_cache(maxsize=4)
def _ray_maps(center_x: float, center_y: float) -> tuple[np.ndarray, np.ndarray]:
    """按移动顶点模型缓存双边射线内外 ±1 像素采样映射，供暖色阶跃校验复用。"""
    theta = np.deg2rad(np.arange(360))[:, None, None, None]
    apex_x = center_x + _APEX_OFFSET_X + _APEX_SHIFT * np.cos(theta)
    apex_y = center_y + _APEX_OFFSET_Y - _APEX_SHIFT * np.sin(theta)
    side = np.array([-1, 1])[None, :, None, None]
    ray = theta + side * _HALF_ANGLE
    distance = np.asarray(_RAY_DISTANCES)[:, None]
    tangent = side * np.array([-1, 1])
    x = apex_x + distance * np.cos(ray) - tangent * np.sin(ray)
    y = apex_y - distance * np.sin(ray) - tangent * np.cos(ray)
    maps = cv2.convertMaps(
        x.reshape(len(theta), -1).astype(np.float32),
        y.reshape(len(theta), -1).astype(np.float32),
        cv2.CV_16SC2,
    )
    for array in maps:
        array.flags.writeable = False
    return maps


def _ray_warmth(
    rgb: MatLike, pixel_map: np.ndarray, weight_map: np.ndarray, rows: slice,
) -> tuple[np.ndarray, np.ndarray]:
    """按顺时针侧、逆时针侧的顺序返回右、左边线的限幅暖色阶跃均值。"""
    samples = cv2.remap(rgb[:, :, :3], pixel_map[rows], weight_map[rows], cv2.INTER_LINEAR)
    rgb_f = samples.astype(np.float32)
    # (R+G)/2 - B 消去灰白墙线共模亮度，在暖色底图上仍保留扇区叠加色度阶跃。
    warm = (rgb_f[:, :, 0] + rgb_f[:, :, 1]) * 0.5 - rgb_f[:, :, 2]
    step = warm[:, ::2] - warm[:, 1::2]
    valid = cv2.inRange(samples, (0, 0, 0), (SECTOR_VALUE_MAX,) * 3)
    step[(valid[:, ::2] & valid[:, 1::2]) == 0] = 0
    clipped = np.clip(step, -_RAY_CLIP, _RAY_CLIP)
    right, left = clipped.reshape(len(samples), 2, -1).mean(axis=2).T
    return right, left


def _refine_sector(
    rgb: MatLike, hsv: np.ndarray, yellow: np.ndarray,
    center_x: float, center_y: float, cx: float, cy: float, angle: float,
) -> float:
    """用移动顶点双边暖色阶跃与遮挡感知联合打分校正偏角。"""
    center = round(angle) % 360
    pixel_map: np.ndarray | None = None
    weight_map: np.ndarray | None = None
    coarse_ray_mean = math.inf
    if min(rgb.shape[:2]) >= 101:
        pixel_map, weight_map = _ray_maps(center_x, center_y)
        ray_r, ray_l = _ray_warmth(rgb, pixel_map, weight_map, slice(center, center + 1))
        coarse_ray_mean = 0.5 * (float(ray_r[0]) + float(ray_l[0]))
        # 粗读数左右边线均已有清晰暖色阶跃，直接保留原亚度读数。
        if min(ray_r[0], ray_l[0]) >= _RAY_CLIP / 3:
            return angle

    # 高亮黄和偏绿的黄可能是图标。排除低饱和灰，避免把普通地图纹理算作遮挡。
    warm = cv2.inRange(hsv, (SECTOR_YELLOW_H_MIN, 64, 0), (40, 255, 255))
    occluded = cv2.subtract(warm, yellow)
    pixels = _sector_pixels(*yellow.shape, cx, cy)
    indices = pixels[:, :, center:center + 2 * (_SEARCH + _CORE)]

    # 单次 uint8 位打包采样：低位存证据（黄门=2，遮挡=1，其余=0），bit5 存遮挡(1)。
    # 12 圈累加和上限 24 < 32，不向高位进位，一次聚集同时得到证据与遮挡前缀和。
    packed = (yellow & 2) | (occluded & 33)
    counts = packed.ravel()[indices].sum(axis=1, dtype=np.int32)
    evidence = np.zeros((3, counts.shape[1] + 1), dtype=np.int32)
    np.cumsum(counts & 31, axis=1, out=evidence[:, 1:])
    noise = np.zeros((2, counts.shape[1] + 1), dtype=np.int32)
    np.cumsum(counts[:2] >> 5, axis=1, out=noise[:, 1:])
    inv_rings = 1.0 / len(SECTOR_RING_ORDER)

    def band(sums: np.ndarray, start: int, stop: int) -> np.ndarray:
        first, last = _CORE + start, _CORE + stop
        return (sums[..., last:last + 2 * _SEARCH] - sums[..., first:first + 2 * _SEARCH]) * (
            inv_rings / (stop - start)
        )

    before, after = band(evidence[:2], -_EDGE, 0), band(evidence[:2], 0, _EDGE)
    left, right = before[0] - after[0], after[1] - before[1]
    clutter_l, clutter_r = band(noise, -3 * _EDGE, 3 * _EDGE)
    core = band(evidence[2], -_CORE, _CORE) - 1.0
    best = int(np.argmax((1.0 - clutter_l) * left + (1.0 - clutter_r) * right + core))
    refined = (center - _SEARCH + best + 0.5) % 360
    delta = abs(_angle_delta(refined, angle))
    coarse_idx = round(_angle_delta(angle, center) + _SEARCH - 0.5)

    # 小幅纠偏（3~6 度）仅在粗读数原边线已失稳时放行，避免干净帧抖动。
    if delta > SECTOR_TWO_DIFF and core[best] > 0.5 and not (
        delta <= _EDGE and max(left[coarse_idx], right[coarse_idx]) >= 0.6
    ):
        gap = clutter_l[best] - clutter_r[best]
        clean, dirty_c, clean_c = (
            (right[best], clutter_l[best], clutter_r[best])
            if gap > 0 else (left[best], clutter_r[best], clutter_l[best])
        )
        support = clean if abs(gap) > 1 / 3 else min(left[best], right[best])
        # 暗环很窄，遮挡差可能不足 1/3。仅在核心纯、对侧阶跃强且几乎无遮挡时放行。
        if support > 1.0 or (core[best] > 0.7 and clean > 1.6 and dirty_c > 0.18 and clean_c < 0.05):
            return refined

    # 图标可能把粗读数拉出局部搜索区。全周按双边总阶跃选峰，允许强单边补偿遮挡。
    if pixel_map is None or weight_map is None:
        return angle
    weak = coarse_ray_mean < _RAY_CLIP / 4
    if weak or (coarse_ray_mean < _RAY_CLIP / 3 and max(clutter_l.max(), clutter_r.max()) > 1 / 3):
        ray_r, ray_l = _ray_warmth(rgb, pixel_map, weight_map, slice(None))
        total = ray_r + ray_l
        # 总分接近时优先选有一条清晰边的方向，强侧多计一个采样点的权重。
        stronger = np.maximum(ray_r, ray_l)
        peak = int((total + stronger / len(_RAY_DISTANCES)).argmax())
        delta = abs(_angle_delta(peak, angle))
        # 粗读数尚有边线支持时，仅补救超出局部搜索区的大偏移。
        if delta > (SECTOR_TWO_DIFF if weak else _SEARCH):
            core_indices = pixels[2, :, peak + _SEARCH:peak + _SEARCH + 2 * _CORE]
            # 两侧各有强峰却指向不同方向时，不能只靠一侧选峰。
            one_edge = min(ray_r.max(), ray_l.max()) < 0.6 * _RAY_CLIP < stronger[peak]
            # 地图纹理也可能有强边，核心至少要有四分之一满分的暖色证据。
            if (total[peak] > _RAY_CLIP or one_edge) and (packed.ravel()[core_indices] & 3).mean() > 0.5:
                return float(peak)

    return angle


def _sector_angle(
    rgb: MatLike, center_x: float, center_y: float,
) -> float | None:
    """用黄门内的多圈饱和度估计朝向，必要时换严门，再校验扇区边线。"""
    height, width = rgb.shape[:2]
    if not height or not width or rgb.dtype != np.uint8 or rgb.ndim != 3 or rgb.shape[2] not in (3, 4):
        return None
    radius = max(SECTOR_RING_ORDER) + 1
    left, top = max(0, int(center_x - radius)), max(0, int(center_y - radius))
    right, bottom = min(width, int(center_x + radius) + 1), min(height, int(center_y + radius) + 1)
    central = np.s_[top:bottom, left:right]
    hsv = cv2.cvtColor(rgb[central], cv2.COLOR_RGB2HSV)

    def score_field(lower: float) -> tuple[np.ndarray, np.ndarray] | None:
        # 只有采样圈读分值，整图的“是否完全无黄”另有语义：圈外有黄时
        # 须保留原来的零分投票。因此中心没有黄时仍核对整张小地图。
        mask = cv2.inRange(hsv, (lower, 1, 0), (SECTOR_YELLOW_H_MAX, 255, SECTOR_VALUE_MAX))
        if cv2.countNonZero(mask) == 0:
            entire = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
            if cv2.countNonZero(cv2.inRange(entire, (lower, 1, 0), (SECTOR_YELLOW_H_MAX, 255, SECTOR_VALUE_MAX))) == 0:
                return None
        return cv2.bitwise_and(cv2.extractChannel(hsv, 1), mask), mask

    scored = score_field(SECTOR_YELLOW_H_MIN)
    if scored is None:
        return None
    field, mask = scored
    try:
        angle, clutter = _field_estimate(field, height, width, center_x, center_y, left, top)
        if clutter > SECTOR_CLUTTER_RATIO:
            strict = score_field(SECTOR_STRICT_H_MIN)
            if strict is not None:
                strict_field, strict_mask = strict
                strict_angle, strict_clutter = _field_estimate(
                    strict_field, height, width, center_x, center_y, left, top)
                if strict_clutter < clutter and abs(_angle_delta(strict_angle, angle)) > SECTOR_STRICT_MIN_GAP:
                    angle, mask = strict_angle, strict_mask
        if min(hsv.shape[:2]) < 2 * radius + 1:
            return angle
        return _refine_sector(rgb, hsv, mask, center_x, center_y, center_x - left, center_y - top, angle)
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
