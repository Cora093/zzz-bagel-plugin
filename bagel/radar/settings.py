"""雷达显示参数快照与默认值定义，供 ``bagel.radar`` 与 ``bagel.config`` 共用。"""

from __future__ import annotations

from dataclasses import dataclass

from .duke_data import DEFAULT_SHOW_KINDS, KIND_STYLES

RADAR_OPACITY_MIN: int = 20
RADAR_OPACITY_MAX: int = 100
DEFAULT_RADAR_OPACITY: int = 100

FOOTPRINT_RADIUS_MIN: int = 3
FOOTPRINT_RADIUS_MAX: int = 20
DEFAULT_FOOTPRINT_RADIUS: int = 8

FOOTPRINT_OPACITY_MIN: int = 5
FOOTPRINT_OPACITY_MAX: int = 100
DEFAULT_FOOTPRINT_OPACITY: int = 30

DEFAULT_HIDE_FROM_CAPTURE: bool = False
DEFAULT_FOOTPRINT_ENABLED: bool = True
DEFAULT_BIG_MAP_ENABLED: bool = True

RADAR_CONFIG_DEFAULTS: dict[str, object] = {
    'radar_opacity': DEFAULT_RADAR_OPACITY,
    'radar_show_kinds': list(DEFAULT_SHOW_KINDS),
    'radar_hide_from_capture': DEFAULT_HIDE_FROM_CAPTURE,
    'radar_footprint_enabled': DEFAULT_FOOTPRINT_ENABLED,
    'radar_footprint_radius': DEFAULT_FOOTPRINT_RADIUS,
    'radar_footprint_opacity': DEFAULT_FOOTPRINT_OPACITY,
    'radar_big_map_enabled': DEFAULT_BIG_MAP_ENABLED,
}
"""雷达相关配置项的键名与默认值，供 ``BagelConfig`` 复用。"""


def clamp_radar_int(value: object, default: int, minimum: int, maximum: int) -> int:
    """把配置里的整数钳位到合法区间，布尔或非整数回退到默认值。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(minimum, min(maximum, value))


def normalize_radar_kinds(value: object) -> list[str]:
    """过滤并去重点位类型列表，保留已知类型与原顺序；非序列回退到默认集合。"""
    if not isinstance(value, (list, tuple, set, frozenset)):
        return list(DEFAULT_SHOW_KINDS)
    seen: set[str] = set()
    result: list[str] = []
    for item in value:
        if isinstance(item, str) and item in KIND_STYLES and item not in seen:
            seen.add(item)
            result.append(item)
    return result


@dataclass(frozen=True)
class RadarSettings:
    """标注显示参数的只读快照，在配置、管理线程与浮层窗口之间传递。"""

    opacity: int = DEFAULT_RADAR_OPACITY
    """标注整体不透明度，百分比（20–100）。"""

    kinds: frozenset[str] = frozenset(DEFAULT_SHOW_KINDS)
    """显示的点位类型键集合。"""

    hide_from_capture: bool = DEFAULT_HIDE_FROM_CAPTURE
    """是否把浮层排除在截图之外。"""

    footprint_enabled: bool = DEFAULT_FOOTPRINT_ENABLED
    """是否记录足迹，把走近过的点位变淡。"""

    footprint_radius: int = DEFAULT_FOOTPRINT_RADIUS
    """与点位的距离不超过它（贝果画布像素）才算走近过。"""

    footprint_opacity: int = DEFAULT_FOOTPRINT_OPACITY
    """走近过的点位相对正常点位的不透明度，百分比（5–100）。"""

    big_map_enabled: bool = DEFAULT_BIG_MAP_ENABLED
    """是否在局内大地图上标注点位。"""

    @classmethod
    def default(cls) -> RadarSettings:
        """返回默认雷达设置快照。"""
        return cls()
