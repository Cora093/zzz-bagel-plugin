"""大地图配准：把贝果画布坐标映射到游戏大地图界面的屏幕坐标。

大地图界面里，可行走区域画成深色块，形状和贝果底图的实心区域一致。
这里把两者当作二值图做配准：先在缩小的图上按缩放比例整体搜索，再用 ECC 精修；
大地图被拖动或缩放后，用上一帧的结果做初值，逐帧追踪；追踪接不上（拖得太快）时，
重新比较各楼层的形状和覆盖率。

画布按 ``(map_id, floor)`` 建索引：雅努斯幻境与城郊幻境为单层（``floor=''``），
黑水基地按能源层、实验层、阿塔庄园分别拼接底图。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import cv2
import numpy as np
from PIL import Image

from .marker_data import layer_placements

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from cv2.typing import MatLike

    from ..vision.map_locator import MapLocator

CanvasKey = tuple[str, str]
"""画布键 ``(map_id, floor)``；单层地图的 ``floor`` 为空字符串。"""

SCREEN_WIDTH: int = 1920
SCREEN_HEIGHT: int = 1080

# TODO(live-verify): 核对黑水基地局内大地图三层楼层切换控件的位置，必要时补充进 UI_RECTS。
UI_RECTS: tuple[tuple[int, int, int, int], ...] = (
    (0, 0, 1920, 110),
    (50, 110, 490, 285),
    (175, 285, 370, 320),
    (1385, 110, 1865, 970),
    (1555, 970, 1700, 1020),
    (705, 985, 1220, 1060),
    (50, 870, 250, 980),
    (1740, 980, 1860, 1065),
)
"""大地图界面里固定不动的面板与按键提示（1080p：左、上、右、下），兼容键鼠与手柄界面，不参与配准也不画点位。"""

# TODO(live-verify): 核对黑水基地局内大地图「图例」按钮蓝色圆的位置是否与雅努斯/城郊一致。
OPEN_PROBES: tuple[tuple[int, int, int, int], ...] = (
    (1540, 28, 1590, 72),  # 键鼠界面
    (1470, 28, 1520, 72),  # 手柄界面
)
"""「图例」按钮上蓝色圆所在区域（1080p），只有大地图界面才有。"""

OPEN_MIN_RATIO: float = 0.15
"""探测区域里蓝色像素占比达到它才认为大地图已打开（大地图实测约 0.35，其他画面为 0）。"""

# TODO(live-verify): 实机核对黑水基地大地图可行走区灰度阈值、缩放范围与 ECC 接受门槛，
# 并确认黑水局内大地图是否按整层（能源层/实验层/阿塔庄园）统一显示。
DARK_THRESHOLD: int = 110
"""大地图里灰度低于它的像素算作可行走区域。"""

FINE_FACTOR: float = 0.25
"""ECC 精修用的缩小倍数。"""

COARSE_FACTOR: float = 0.0625
"""整体搜索用的缩小倍数。"""

SCALE_MIN: float = 0.55
SCALE_MAX: float = 4.2
SCALE_STEP: float = 1.08
"""整体搜索的缩放范围和步长（大地图像素 / 画布像素），覆盖大地图缩放条全程。"""

STATIC_DIFF_THRESHOLD: float = 0.002
"""有效区域内暗区变化占比低于它时认为地图未移动，直接沿用上一帧结果。"""

SEARCH_SECONDS = 3.0
SEARCH_CANDIDATES: int = 8
"""整体搜索后保留几个候选交给 ECC 精修。"""

MIN_SOLID_RATIO: float = 0.05
"""整体搜索时，窗口里底图实心像素至少占模板暗区的这个比例，否则分数不可信。"""

BLUR_SIGMA: float = 2.0
"""二值图的高斯模糊，加宽 ECC 的收敛范围。"""

ECC_ITERATIONS: int = 40
ECC_EPSILON: float = 1e-4
ECC_PASSES: int = 2
"""ECC 最多连跑几轮：一轮没收敛到位时，用上一轮结果接着精修。"""

ACCEPT_SCORE: float = 0.6
"""整体搜索后，ECC 相关系数达到它才接受（样例实测 0.83~0.88，错位时约 0.55）。"""

TRACK_SCORE: float = 0.7
"""沿用上一帧结果追踪时更严：地图被拖快时 ECC 可能收敛到错位的局部最优，分数在 0.6 左右。"""

MAX_SKEW: float = 1.12
"""仿射变换两个方向缩放的最大比值，超过说明配准跑偏。"""


@dataclass(frozen=True)
class CanvasLayerSpec:
    """参与大地图实心底图拼接的单层规格。"""

    map_id: str
    image_path: Path
    origin: tuple[int, int]
    floor: str = ''


@dataclass(frozen=True)
class BigMapPose:
    """画布坐标到大地图屏幕坐标（1080p）的变换：``x' = a*x + b*y + tx``，``y' = c*x + d*y + ty``。"""

    map_id: str
    """配准命中的贝果地图标识。"""

    matrix: tuple[float, float, float, float, float, float]
    """``(a, b, tx, c, d, ty)``。"""

    score: float = 0.0
    """ECC 相关系数。"""

    timestamp: float = field(default_factory=time.monotonic, compare=False)
    """截图时刻（``time.monotonic`` 秒）。"""

    floor: str = ''
    """配准命中的楼层名（黑水基地为 ``能源层``/``实验层``/``阿塔庄园``，单层地图为空字符串）。"""

    @property
    def canvas_key(self) -> CanvasKey:
        """配准命中的画布键 ``(map_id, floor)``。"""
        return (self.map_id, self.floor)

    @property
    def scale(self) -> float:
        """大地图像素 / 画布像素。"""
        a, b, _, c, d, _ = self.matrix
        return float(abs(a * d - b * c) ** 0.5)

    def project(self, x: float, y: float) -> tuple[float, float]:
        """画布坐标换成 1080p 屏幕坐标。"""
        a, b, tx, c, d, ty = self.matrix
        return a * x + b * y + tx, c * x + d * y + ty


def is_big_map_open(screen_rgb: MatLike) -> bool:
    """判断当前画面是不是局内大地图：看「图例」按钮上的蓝色圆（兼容键鼠与手柄界面）。"""
    if screen_rgb.ndim != 3:
        return False
    for left, top, right, bottom in OPEN_PROBES:
        patch = screen_rgb[top:bottom, left:right]
        if patch.size == 0:
            continue
        red, green, blue = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
        blue_mask = (red < 90) & (green > 120) & (blue > 180)
        if float(blue_mask.mean()) >= OPEN_MIN_RATIO:
            return True
    return False


def build_canvas_masks(
    layers: Iterable[
        CanvasLayerSpec
        | tuple[str, Path, tuple[int, int]]
        | tuple[str, Path, tuple[int, int], str]
    ],
    *, cancelled: Callable[[], bool] = lambda: False,
) -> dict[CanvasKey, MatLike]:
    """把每张地图各楼层的分层底图按偏移合成实心区域图。

    Args:
        layers: ``CanvasLayerSpec``，或 ``(map_id, path, origin[, floor])`` 元组。

    Returns:
        ``(map_id, floor) -> float32`` 的 0/1 实心图。
    """
    placed: dict[CanvasKey, list[tuple[MatLike, tuple[int, int]]]] = {}
    for item in layers:
        if cancelled():
            return {}
        if isinstance(item, CanvasLayerSpec):
            key: CanvasKey = (item.map_id, item.floor)
            path = item.image_path
            origin = item.origin
        elif len(item) == 4:
            map_id, path, origin, floor = item
            key = (map_id, floor)
        else:
            map_id, path, origin = item
            key = (map_id, '')
        alpha = np.array(Image.open(path).convert('RGBA'))[:, :, 3]
        placed.setdefault(key, []).append((alpha > 128, origin))

    masks: dict[CanvasKey, MatLike] = {}
    for key, items in placed.items():
        width = max(origin[0] + solid.shape[1] for solid, origin in items)
        height = max(origin[1] + solid.shape[0] for solid, origin in items)
        canvas = np.zeros((height, width), np.float32)
        for solid, (ox, oy) in items:
            region = canvas[oy:oy + solid.shape[0], ox:ox + solid.shape[1]]
            np.maximum(region, solid.astype(np.float32), out=region)
        masks[key] = canvas
    return masks


def build_canvas_masks_from_locators(
    locators: Sequence[MapLocator], *, cancelled: Callable[[], bool] = lambda: False,
) -> dict[CanvasKey, MatLike]:
    """按与玩家和标记相同的偏移拼接各层底图。"""
    placements = layer_placements()
    layers = (
        CanvasLayerSpec(item.map_id, item.image_path, placements[item.name].project(*item.origin), item.floor)
        for item in locators
    )
    return build_canvas_masks(layers, cancelled=cancelled)


def _valid_mask(factor: float) -> MatLike:
    """界面面板以外的区域，uint8，255 表示可用。"""
    mask = np.full((round(SCREEN_HEIGHT * factor), round(SCREEN_WIDTH * factor)), 255, np.uint8)
    for left, top, right, bottom in UI_RECTS:
        mask[round(top * factor):round(bottom * factor), round(left * factor):round(right * factor)] = 0
    return mask


@dataclass(frozen=True)
class _CoarseTemplate:
    """整体搜索用的模板：缩小后的大地图暗区（面板置 0）。"""

    dark: MatLike

    energy: float
    """暗区像素的平方和，余弦相似度的分母要用。"""

    inv_sqrt_energy: float
    """``1 / sqrt(energy)``，避免每次匹配重复开方。"""

    @staticmethod
    def build(coarse_dark: MatLike, coarse_valid_f32: MatLike) -> _CoarseTemplate | None:
        """暗区全被面板盖住或画面里没有暗区时返回 None。"""
        dark = coarse_dark * coarse_valid_f32
        energy = float((dark * dark).sum())
        if energy <= 0:
            return None
        return _CoarseTemplate(dark, energy, 1.0 / (energy ** 0.5))


@dataclass(frozen=True)
class _CoarseScaleEntry:
    """某张画布在固定缩放比例下的预计算粗匹配数据。"""

    scale: float
    padded: MatLike
    window: MatLike
    inv_sqrt_window: MatLike


class BigMapRegistrar:
    """把大地图截图配准到 ``(map_id, floor)`` 统一画布。

    构造时预计算多尺度粗匹配模板，追踪状态由调用方用 ``previous`` 传入。
    """

    def __init__(
        self, canvases: dict[CanvasKey, MatLike], *, cancelled: Callable[[], bool] = lambda: False,
    ) -> None:
        """
        Args:
            canvases: ``build_canvas_masks`` 或 ``build_canvas_masks_from_locators`` 的结果。
        """
        self._cancelled = cancelled
        self._deadline = float('inf')
        self._fine_canvas: dict[CanvasKey, MatLike] = {}
        for key, canvas in canvases.items():
            if cancelled():
                break
            small = cv2.resize(canvas, None, fx=FINE_FACTOR, fy=FINE_FACTOR, interpolation=cv2.INTER_AREA)
            self._fine_canvas[key] = cv2.GaussianBlur(small, (0, 0), BLUR_SIGMA)
        self._canvases: dict[CanvasKey, MatLike] = canvases
        self._fine_valid: MatLike = _valid_mask(FINE_FACTOR)
        self._fine_valid_bool: MatLike = self._fine_valid > 0
        self._coarse_valid_f32: MatLike = (_valid_mask(COARSE_FACTOR) > 0).astype(np.float32)
        self._scales: list[float] = []
        scale = SCALE_MIN
        while scale <= SCALE_MAX:
            self._scales.append(scale)
            scale *= SCALE_STEP

        # 面板掩码固定不变，每个 (画布键, 缩放) 的 padded 底图与窗口能量只需在构造时算一次
        th, tw = self._coarse_valid_f32.shape
        self._coarse_entries: dict[CanvasKey, list[_CoarseScaleEntry]] = {}
        for key, canvas in canvases.items():
            if cancelled():
                break
            entries: list[_CoarseScaleEntry] = []
            for s in self._scales:
                if cancelled():
                    break
                factor = s * COARSE_FACTOR
                scaled = cv2.resize(canvas, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
                padded = np.zeros((scaled.shape[0] + 2 * th, scaled.shape[1] + 2 * tw), np.float32)
                padded[th:th + scaled.shape[0], tw:tw + scaled.shape[1]] = scaled
                window = cv2.matchTemplate(padded * padded, self._coarse_valid_f32, cv2.TM_CCORR)
                inv_sqrt_window = (1.0 / np.sqrt(np.maximum(window, 1e-3))).astype(np.float32)
                entries.append(_CoarseScaleEntry(s, padded, window, inv_sqrt_window))
            self._coarse_entries[key] = entries

        self._last_fine: MatLike | None = None
        self._last_pose: BigMapPose | None = None

    @property
    def canvas_keys(self) -> list[CanvasKey]:
        """已加载底图的 ``(map_id, floor)`` 键列表。"""
        return list(self._canvases)

    @property
    def map_ids(self) -> list[str]:
        """已加载底图的地图标识（去重并保持顺序）。"""
        return list(dict.fromkeys(map_id for map_id, _ in self._canvases))

    def register(
        self,
        screen_rgb: MatLike,
        previous: BigMapPose | None = None,
        hint_key: CanvasKey | None = None,
        hint_map_id: str | None = None,
    ) -> BigMapPose | None:
        """配准一帧大地图截图。

        Args:
            screen_rgb: 1080p 的 RGB 截图。
            previous: 上一帧的结果；给了就先用它做初值追踪，失败再整体搜索。
            hint_key: 优先尝试的 ``(map_id, floor)``（例如打开大地图前小地图定位到的楼层）。
            hint_map_id: 优先尝试的地图标识，在 ``hint_key`` 未提供时生效。

        Returns:
            画布到屏幕的变换；认不出来时为 None。
        """
        timestamp = time.monotonic()
        self._deadline = timestamp + SEARCH_SECONDS
        if self._expired():
            return None
        gray = cv2.cvtColor(screen_rgb, cv2.COLOR_RGB2GRAY)
        fine = self._dark_map(gray, FINE_FACTOR)
        change = 1.0
        if previous is not None and previous is self._last_pose and self._last_fine is not None:
            delta = cv2.absdiff(fine, self._last_fine)
            change = np.count_nonzero(delta[self._fine_valid_bool]) / self._area
            if change < STATIC_DIFF_THRESHOLD and timestamp - self._registered < 1.0:
                self._last_pose = _stamp(previous, timestamp)
                return self._last_pose

        blurred = cv2.GaussianBlur(fine, (0, 0), BLUR_SIGMA)
        if previous is not None and change < 0.25:
            pose = self._refine(previous.canvas_key, blurred, previous.matrix, TRACK_SCORE, passes=1)
            if pose is not None and self._continuous(previous, pose):
                return self._remember(fine, _stamp(pose, timestamp))

        coarse = self._dark_map(gray, COARSE_FACTOR)
        template = _CoarseTemplate.build(coarse, self._coarse_valid_f32)
        self._last_fine = None
        self._last_pose = None
        if template is None:
            return None
        preferred = previous.canvas_key if previous else hint_key
        preferred_map = preferred[0] if preferred else hint_map_id
        keys = sorted(self._coarse_entries, key=lambda k: (k != preferred, k[0] != preferred_map))
        choices = {key: self._search(key, template) for key in keys}
        # 先比较每层的首选，再分轮补选，避免一张图耗尽全部时间。
        scores: dict[CanvasKey, tuple[float, BigMapPose]] = {}
        for rank in range(SEARCH_CANDIDATES):
            for key, candidates in choices.items():
                if self._expired():
                    return None
                if rank >= len(candidates) or (key in scores and scores[key][0] >= 0.88):
                    continue
                pose = self._refine(key, blurred, candidates[rank], ACCEPT_SCORE)
                if pose is None:
                    continue
                coverage = self._coverage(pose, fine)
                if coverage < 0.40:
                    continue
                confidence = 0.7 * pose.score + 0.3 * coverage
                if key not in scores or confidence > scores[key][0]:
                    scores[key] = confidence, pose
            if scores and max(v[0] for v in scores.values()) >= 0.91:
                break
        ranking = sorted(scores.values(), key=lambda v: v[0], reverse=True)
        if not ranking or self._expired() or ranking[0][0] < ACCEPT_SCORE:
            return None
        if len(ranking) > 1 and ranking[0][0] - ranking[1][0] < 0.045:
            return None
        return self._remember(fine, _stamp(ranking[0][1], timestamp))

    def _expired(self) -> bool:
        return self._cancelled() or time.monotonic() >= self._deadline

    @staticmethod
    def _continuous(previous: BigMapPose, pose: BigMapPose) -> bool:
        return (
            abs(pose.scale / previous.scale - 1) < 0.06
            and abs(pose.matrix[2] - previous.matrix[2]) < 60
            and abs(pose.matrix[5] - previous.matrix[5]) < 60
        )

    def _coverage(self, pose: BigMapPose, fine: MatLike) -> float:
        """双向比较有效区域内的重叠，避免局部小块匹配抢占整层。"""
        matrix = np.array(pose.matrix, np.float32).reshape(2, 3)
        matrix[:, 2] *= FINE_FACTOR
        warped = cv2.warpAffine(self._fine_canvas[pose.canvas_key], matrix, fine.shape[::-1])
        visible = (warped > 0.5) & self._fine_valid_bool
        actual = (fine > 0) & self._fine_valid_bool
        return 2 * np.count_nonzero(visible & actual) / max(1, np.count_nonzero(visible) + np.count_nonzero(actual))

    def _remember(self, fine: MatLike, pose: BigMapPose) -> BigMapPose:
        """缓存本帧结果，下一帧画面静止时跳过 ECC。"""
        self._registered = time.monotonic()
        self._area = max(1, np.count_nonzero(fine[self._fine_valid_bool]))
        self._last_fine = fine
        self._last_pose = pose
        return pose

    @staticmethod
    def _dark_map(gray: MatLike, factor: float) -> MatLike:
        """缩小后取暗色区域，去掉零星噪点。"""
        small = cv2.resize(gray, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
        dark = (small < DARK_THRESHOLD).astype(np.uint8)
        if factor == FINE_FACTOR:
            dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        return dark.astype(np.float32)

    @staticmethod
    def _match_entry(entry: _CoarseScaleEntry, template: _CoarseTemplate) -> tuple[float, float, float]:
        """用预计算的粗匹配数据找平移，返回（余弦相似度，画布到屏幕的 tx，ty）。"""
        th, tw = template.dark.shape
        overlap = cv2.matchTemplate(entry.padded, template.dark, cv2.TM_CCORR)
        score = overlap * entry.inv_sqrt_window * template.inv_sqrt_energy
        score[entry.window < MIN_SOLID_RATIO * template.energy] = 0
        _, best, _, loc = cv2.minMaxLoc(score)
        return float(best), -(loc[0] - tw) / COARSE_FACTOR, -(loc[1] - th) / COARSE_FACTOR

    def _search(
        self, key: CanvasKey, template: _CoarseTemplate,
    ) -> list[tuple[float, float, float, float, float, float]]:
        """优先尝试缩放或位置不同的候选，最后再补相邻档位。"""
        candidates = []
        for entry in self._coarse_entries[key]:
            if self._expired():
                return []
            score, tx, ty = self._match_entry(entry, template)
            candidates.append((score, (entry.scale, 0.0, tx, 0.0, entry.scale, ty)))
        selected, nearby = [], []
        for _, matrix in sorted(candidates, reverse=True):
            if any(abs(matrix[0] / m[0] - 1) < 0.1 and abs(matrix[2] - m[2]) < 48
                   and abs(matrix[5] - m[5]) < 48 for m in selected):
                nearby.append(matrix)
            else:
                selected.append(matrix)
        return (selected + nearby)[:SEARCH_CANDIDATES]

    def _refine(
        self,
        key: CanvasKey,
        fine_blurred: MatLike,
        matrix: tuple[float, float, float, float, float, float],
        min_score: float,
        passes: int = ECC_PASSES,
    ) -> BigMapPose | None:
        """用 ECC 把初值精修到亚像素；跑偏或相关系数不够 ``min_score`` 时返回 None。

        模板是缩小后的底图，输入是模糊后的大地图暗区，所以 ECC 的变换直接就是画布到屏幕。
        界面面板用输入掩码排除。
        """
        a, b, tx, c, d, ty = matrix
        # 屏幕、画布都缩小到 FINE_FACTOR，线性部分不变，平移跟着屏幕缩小
        warp = np.array([[a, b, tx * FINE_FACTOR], [c, d, ty * FINE_FACTOR]], np.float32)
        criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, ECC_ITERATIONS, ECC_EPSILON)
        score = -1.0
        for _ in range(passes):
            if self._expired():
                return None
            try:
                new_score, warp = cv2.findTransformECC(
                    self._fine_canvas[key], fine_blurred, warp, cv2.MOTION_AFFINE, criteria,
                    self._fine_valid, 5,
                )
            except cv2.error:
                return None
            improved = new_score - score
            score = float(new_score)
            if improved < 1e-3:
                break
        if score < min_score:
            return None
        a, b, tx, c, d, ty = (float(v) for v in warp.reshape(-1))
        col_x = (a * a + c * c) ** 0.5
        col_y = (b * b + d * d) ** 0.5
        if col_x <= 0 or col_y <= 0 or max(col_x / col_y, col_y / col_x) > MAX_SKEW:
            return None
        if a <= 0 or d <= 0 or a * d <= b * c or abs(b) > 0.08 * d or abs(c) > 0.08 * a:
            return None
        if abs(a * b + c * d) > 0.06 * col_x * col_y:
            return None
        scale = (a * d - b * c) ** 0.5
        if not SCALE_MIN * 0.8 <= scale <= SCALE_MAX * 1.2:
            return None
        map_id, floor = key
        return BigMapPose(
            map_id, (a, b, tx / FINE_FACTOR, c, d, ty / FINE_FACTOR), float(score), floor=floor,
        )


def _stamp(pose: BigMapPose, timestamp: float) -> BigMapPose:
    """把截图时刻写进结果。"""
    return BigMapPose(pose.map_id, pose.matrix, pose.score, timestamp, floor=pose.floor)
