"""DUKE 宝箱点位：拉取、缓存，并换算到贝果统一画布坐标。

点位来自 https://dukezzz.com/ ，运行时拉取到本机缓存，不随插件分发：
- 雅努斯幻境 / 城郊幻境（@KELZERO 原图转录）：归一化图像坐标 → DUKE 配准仿射反算世界
  (X, Z) → 最小二乘缩放平移换算到贝果画布坐标（单层，``floor=''``）。
- 黑水基地（3.4 客户端配置 ``research/darkwater-3.4.json``）：直接提供 Unity 世界坐标
  ``(X, Y, Z)``。按 9 张分层的 Y 高度与包围盒匹配唯一分层后，投影到该楼层的统一
  ``(+X, -Z)`` 画布（``2.4 px/m``），消除 ``layers.json`` 中黑水分层 ``origin_y``
  方向与图内 ``-Z`` 相反导致的跨层跳变。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import requests

from ..defs import MAP_BLACKWATER, MAP_JANUS, MAP_OUTSKIRTS, get_plugin_data_dir

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext

DUKE_SITE: str = 'https://dukezzz.com'
FETCH_TIMEOUT: float = 15.0
RANDOM_STATUS: str = 'random_source'
"""DUKE 点位 ``status`` 里表示「原图明确有问号随机标记」的取值。"""

BLACKWATER_CANVAS_SCALE: float = 2.4
"""黑水基地贝果底图的统一比例尺（贝果画布像素 / 游戏世界米；Unity 原始 10 px/m × 0.24）。"""

BLACKWATER_FLOORS: tuple[str, ...] = ('能源层', '实验层', '阿塔庄园')
"""黑水基地三层楼层名，顺序与 ``layers.json`` 一致。"""

KIND_GROUPS: tuple[tuple[str, str], ...] = (
    ('chest', '高价值容器'),
    ('container', '其他容器'),
    ('door', '门禁与通道'),
    ('enemy', '敌人与首领'),
    ('facility', '设施与导航'),
)
"""点位分组 ``(group_key, 中文组名)``，供设置页与图例分组展示。"""


@dataclass(frozen=True)
class KindStyle:
    """一类点位的显示样式与归属元数据。"""

    key: str
    """配置与渲染使用的唯一类型键。"""

    label: str
    """界面展示的中文名称。"""

    color: str
    """填充色（十六进制 RGB）。"""

    shape: str
    """标记形状名，见 ``markers.marker_path``；颜色相近的类型靠形状区分。"""

    group: str
    """所属分组键，见 ``KIND_GROUPS``。"""

    default_enabled: bool
    """默认是否开启显示。"""

    blackwater_only: bool = False
    """是否仅在黑水基地出现；界面据此附加 ``[黑水]`` 提示。"""

    @property
    def default_on(self) -> bool:
        """与旧字段名保持兼容的别名。"""
        return self.default_enabled


_KIND_STYLE_LIST: tuple[KindStyle, ...] = (
    # 高价值容器（默认开启）
    KindStyle('electronic', '电子保险箱', '#3FA9FF', 'diamond', 'chest', True, False),
    KindStyle('mechanical', '机械保险箱', '#FFD400', 'square', 'chest', True, False),
    KindStyle('gear', '武备箱', '#FF5A4D', 'triangle', 'chest', True, False),
    KindStyle('briefcase', '公文包', '#FF6AD5', 'circle', 'chest', True, False),
    KindStyle('data_chassis', '数据机箱', '#47D7FF', 'pentagon', 'chest', True, True),
    KindStyle('server_rack', '存盘机柜', '#9F86FF', 'pill', 'chest', True, True),
    KindStyle('workstation', '工程电脑', '#68E5FF', 'shield', 'chest', True, True),
    KindStyle('dw_spooky', '古怪卜卜箱', '#FFA74A', 'star4', 'chest', True, True),
    KindStyle('peril_cache', '危境秘藏', '#FF7E5F', 'diamond_dot', 'chest', True, True),
    # 其他容器（默认关闭）
    KindStyle('medical', '医疗箱', '#4CE08A', 'cross', 'container', False, False),
    KindStyle('trash', '垃圾桶', '#B8B8B8', 'ring', 'container', False, False),
    KindStyle('luggage', '提包与行李箱', '#F5BD72', 'circle', 'container', False, True),
    KindStyle('cabinet', '文件/储物柜', '#A8DD9D', 'square', 'container', False, True),
    KindStyle('crates', '箱类容器', '#E4A887', 'triangle_down', 'container', False, True),
    KindStyle('container', '助战物资', '#A4B3D9', 'ring', 'container', False, True),
    KindStyle('collectie', '小拾遗', '#FFE69A', 'dot', 'container', False, True),
    # 门禁与通道（默认关闭）
    KindStyle('keyroom', '门禁房', '#B77CFF', 'hexagon', 'door', False, False),
    KindStyle('door_reader', '刷卡处', '#E3D66B', 'hexagon', 'door', False, True),
    KindStyle('door_keyed', '刷卡关联门', '#EEDC90', 'pentagon', 'door', False, True),
    KindStyle('door_breakable', '可破坏门', '#EEAA7C', 'chevron', 'door', False, True),
    KindStyle('door', '通道门', '#C79A7A', 'pill', 'door', False, True),
    # 敌人与首领（默认关闭）
    KindStyle('enemy', '敌人', '#FF4D4D', 'x', 'enemy', False, False),
    KindStyle('boss_encounter', '首领与强敌', '#FF9F43', 'star', 'enemy', False, True),
    KindStyle('boss_contract', '委托目标', '#54A0FF', 'shield', 'enemy', False, True),
    KindStyle('boss_reward', '赭石碎片怪', '#FF6B9D', 'diamond_dot', 'enemy', False, True),
    KindStyle('hound_den', '猎犬巢穴', '#FB829E', 'x', 'enemy', False, True),
    # 设施与导航（默认关闭）
    KindStyle('portal', '传送门', '#3DE0D0', 'star', 'facility', False, False),
    KindStyle('elevator', '电梯与升降台', '#67E8FE', 'chevron', 'facility', False, True),
    KindStyle('spawn', '出生点', '#B9F17A', 'flag', 'facility', False, True),
    KindStyle('exit', '撤离锚点', '#5EF2A8', 'triangle', 'facility', False, True),
    KindStyle('power', '总控电闸', '#EBCC70', 'bolt', 'facility', False, True),
    KindStyle('black_market', '邦布黑市', '#FFCF62', 'pentagon', 'facility', False, True),
    KindStyle('med_pod', '紧急医疗舱', '#75EFBD', 'cross', 'facility', False, True),
    KindStyle('fissure', '跨区裂隙', '#62D6CF', 'ring', 'facility', False, True),
    KindStyle('encounter_rift', '未知裂隙·奇遇', '#BF9CFF', 'star4', 'facility', False, True),
    KindStyle('event_beacon', '事件信标', '#85C6FF', 'flag', 'facility', False, True),
    KindStyle('laser_grid', '激光电网', '#FF7175', 'octagon', 'facility', False, True),
)

KIND_STYLES: dict[str, KindStyle] = {style.key: style for style in _KIND_STYLE_LIST}
"""DUKE 点位类型键 → 显示样式。"""

DEFAULT_SHOW_KINDS: tuple[str, ...] = tuple(
    style.key for style in _KIND_STYLE_LIST if style.default_enabled
)
"""默认开启的高价值点位类型。"""

DEFAULT_KINDS: list[str] = list(DEFAULT_SHOW_KINDS)
"""默认开启点位类型的列表形式。"""

_DARKWATER_CONTAINER_NAMES: dict[str, str] = {
    '电子保险箱': 'electronic',
    '机械保险箱': 'mechanical',
    '公文包': 'briefcase',
    '武备箱': 'gear',
    '古怪卜卜箱': 'dw_spooky',
}
"""黑水 ``kind='container'`` 且未给 ``containerSubtype`` 时按中文名区分的类型映射。"""

_DARKWATER_DOOR_SUBTYPES: dict[str, str] = {
    'reader': 'door_reader',
    'keyed': 'door_keyed',
    'breakable': 'door_breakable',
    'other': 'door',
}


@dataclass(frozen=True)
class BlackwaterLayer:
    """黑水基地单个分层的世界坐标标定参数。

    参数取自 DUKE ``research/darkwater-minimap-3.4.json`` 并与游戏客户端解包
    ``Map3D_Stage_Zenkov1_3_Layer*_Info`` 核对一致（``min_y/max_y = (CenterY ± SizeY/2) / 1.5``）。
    """

    layer_id: str
    """DUKE 分层标识，如 ``layer01-1``。"""

    bagel_layer_name: str
    """贝果 ``MapLocator.name``，如 ``黑水基地/Layer01_1``。"""

    floor: str
    """所属楼层名，如 ``能源层``。"""

    width: int
    """Unity 原始小地图纹理宽（像素）。"""

    height: int
    """Unity 原始小地图纹理高（像素）。"""

    scale: float
    """Unity 原始小地图比例尺（像素 / 米）。"""

    center_x: float
    """分层纹理中心对应的游戏世界 X。"""

    center_z: float
    """分层纹理中心对应的游戏世界 Z。"""

    min_y: float
    """该分层有效世界高度下界。"""

    max_y: float
    """该分层有效世界高度上界。"""

    @property
    def world_x_min(self) -> float:
        """纹理左边界（``u = 0``）对应的世界 X。"""
        return self.center_x - self.width / (2.0 * self.scale)

    @property
    def world_x_max(self) -> float:
        """纹理右边界（``u = 1``）对应的世界 X。"""
        return self.center_x + self.width / (2.0 * self.scale)

    @property
    def world_z_min(self) -> float:
        """纹理下边界（``v = 1``）对应的世界 Z。"""
        return self.center_z - self.height / (2.0 * self.scale)

    @property
    def world_z_max(self) -> float:
        """纹理上边界（``v = 0``）对应的世界 Z。"""
        return self.center_z + self.height / (2.0 * self.scale)

    def project_normalized(self, wx: float, wz: float) -> tuple[float, float]:
        """世界 ``(X, Z)`` → 分层纹理归一化坐标 ``(u, v)``（``+X`` 向右、``-Z`` 向下）。"""
        u = 0.5 + (wx - self.center_x) * self.scale / self.width
        v = 0.5 - (wz - self.center_z) * self.scale / self.height
        return u, v

    def unproject_normalized(self, u: float, v: float) -> tuple[float, float]:
        """分层纹理归一化坐标 ``(u, v)`` → 世界 ``(X, Z)``。"""
        wx = self.center_x + (u - 0.5) * self.width / self.scale
        wz = self.center_z - (v - 0.5) * self.height / self.scale
        return wx, wz

    def contains(self, wx: float, wy: float, wz: float) -> bool:
        """判断世界坐标 ``(X, Y, Z)`` 是否落在本分层高度和平面范围内。"""
        if wy < self.min_y or wy > self.max_y:
            return False
        u, v = self.project_normalized(wx, wz)
        return 0.0 <= u <= 1.0 and 0.0 <= v <= 1.0


BLACKWATER_LAYERS: tuple[BlackwaterLayer, ...] = (
    BlackwaterLayer(
        layer_id='layer01-1',
        bagel_layer_name=f'{MAP_BLACKWATER}/Layer01_1',
        floor='能源层',
        width=1384,
        height=2248,
        scale=10.0,
        center_x=23.30207,
        center_z=6.0690155,
        min_y=7.290445966666666,
        max_y=23.15857443333333,
    ),
    BlackwaterLayer(
        layer_id='layer01-2',
        bagel_layer_name=f'{MAP_BLACKWATER}/Layer01_2',
        floor='能源层',
        width=420,
        height=420,
        scale=10.0,
        center_x=52.0775375,
        center_z=33.5428429,
        min_y=2.8756752733333335,
        max_y=7.135210606666666,
    ),
    BlackwaterLayer(
        layer_id='layer01-3',
        bagel_layer_name=f'{MAP_BLACKWATER}/Layer01_3',
        floor='能源层',
        width=1200,
        height=800,
        scale=10.0,
        center_x=14.0754623,
        center_z=-28.5780716,
        min_y=29.386850933333335,
        max_y=35.83748893333333,
    ),
    BlackwaterLayer(
        layer_id='layer01-4',
        bagel_layer_name=f'{MAP_BLACKWATER}/Layer01_4',
        floor='能源层',
        width=1200,
        height=800,
        scale=10.0,
        center_x=14.0754623,
        center_z=-28.5780716,
        min_y=26.535549146666664,
        max_y=29.184421519999997,
    ),
    BlackwaterLayer(
        layer_id='layer02-1',
        bagel_layer_name=f'{MAP_BLACKWATER}/Layer02_1',
        floor='实验层',
        width=2104,
        height=3360,
        scale=10.0,
        center_x=20.4392242,
        center_z=135.891708,
        min_y=445.4660822333333,
        max_y=459.60418443333333,
    ),
    BlackwaterLayer(
        layer_id='layer02-2',
        bagel_layer_name=f'{MAP_BLACKWATER}/Layer02_2',
        floor='实验层',
        width=2548,
        height=2292,
        scale=10.0,
        center_x=66.88309,
        center_z=101.275131,
        min_y=465.8508472666667,
        max_y=475.9506194,
    ),
    BlackwaterLayer(
        layer_id='layer02-3',
        bagel_layer_name=f'{MAP_BLACKWATER}/Layer02_3',
        floor='实验层',
        width=432,
        height=1076,
        scale=10.0,
        center_x=-9.14419,
        center_z=-74.84859,
        min_y=483.83538243333334,
        max_y=491.6880842333333,
    ),
    BlackwaterLayer(
        layer_id='layer03-1',
        bagel_layer_name=f'{MAP_BLACKWATER}/Layer03_1',
        floor='阿塔庄园',
        width=388,
        height=440,
        scale=10.0,
        center_x=7.81419754,
        center_z=-42.9800873,
        min_y=1108.4415680666668,
        max_y=1117.2700186,
    ),
    BlackwaterLayer(
        layer_id='layer03-2',
        bagel_layer_name=f'{MAP_BLACKWATER}/Layer03_2',
        floor='阿塔庄园',
        width=808,
        height=1332,
        scale=10.0,
        center_x=-8.426664,
        center_z=-7.435074,
        min_y=1128.1975916,
        max_y=1139.3055017333334,
    ),
)

BLACKWATER_LAYERS_BY_ID: dict[str, BlackwaterLayer] = {
    layer.layer_id: layer for layer in BLACKWATER_LAYERS
}
BLACKWATER_LAYERS_BY_BAGEL_NAME: dict[str, BlackwaterLayer] = {
    layer.bagel_layer_name: layer for layer in BLACKWATER_LAYERS
}

BLACKWATER_FLOOR_ORIGINS: dict[str, tuple[float, float]] = {
    floor: (
        min(layer.world_x_min for layer in BLACKWATER_LAYERS if layer.floor == floor),
        max(layer.world_z_max for layer in BLACKWATER_LAYERS if layer.floor == floor),
    )
    for floor in BLACKWATER_FLOORS
}
"""黑水各楼层统一 ``(+X, -Z)`` 画布的左上角世界基准 ``(world_x_min, world_z_max)``。"""


def match_blackwater_layer(wx: float, wy: float, wz: float) -> BlackwaterLayer | None:
    """按世界坐标 ``(X, Y, Z)`` 匹配唯一黑水分层；匹配不到或不唯一时返回 None。"""
    matched = [layer for layer in BLACKWATER_LAYERS if layer.contains(wx, wy, wz)]
    return matched[0] if len(matched) == 1 else None


def world_to_floor_canvas(floor: str, wx: float, wz: float) -> tuple[float, float]:
    """把黑水世界坐标 ``(X, Z)`` 换算到该楼层的统一 ``(+X, -Z)`` 画布像素坐标。

    Args:
        floor: 楼层名（``能源层``、``实验层`` 或 ``阿塔庄园``）。
        wx: 游戏世界 X。
        wz: 游戏世界 Z。

    Returns:
        统一楼层画布坐标 ``(fx, fy)``（比例尺 2.4 px/m，北朝上）。

    Raises:
        KeyError: 未知楼层名。
    """
    x_min, z_max = BLACKWATER_FLOOR_ORIGINS[floor]
    return (
        (wx - x_min) * BLACKWATER_CANVAS_SCALE,
        (z_max - wz) * BLACKWATER_CANVAS_SCALE,
    )


def blackwater_layer_floor_origin(layer_name: str) -> tuple[float, float]:
    """返回黑水分层底图左上角在所属楼层统一 ``(+X, -Z)`` 画布上的精确偏移。

    供大地图配准按真实世界几何拼接单层底图，避免直接使用 ``layers.json`` 中
    与图内 ``-Z`` 反向的 ``origin_y``。

    Args:
        layer_name: 贝果分层名（如 ``黑水基地/Layer01_1``）或 DUKE 分层 ID（如 ``layer01-1``）。
    """
    layer = _resolve_blackwater_layer(layer_name)
    return world_to_floor_canvas(layer.floor, layer.world_x_min, layer.world_z_max)


def world_to_layer_canvas(
    layer_name: str,
    wx: float,
    wz: float,
    bagel_origin: tuple[int, int],
    bagel_size: tuple[int, int],
) -> tuple[float, float]:
    """把黑水世界坐标 ``(X, Z)`` 换算到指定分层在 ``layers.json`` 下的全局画布坐标。

    Args:
        layer_name: 贝果分层名或 DUKE 分层 ID。
        wx: 游戏世界 X。
        wz: 游戏世界 Z。
        bagel_origin: 该分层在 ``layers.json`` 中的 ``origin``。
        bagel_size: 该分层底图 PNG 的 ``(width, height)``。
    """
    layer = _resolve_blackwater_layer(layer_name)
    u, v = layer.project_normalized(wx, wz)
    return bagel_origin[0] + u * bagel_size[0], bagel_origin[1] + v * bagel_size[1]


def layer_canvas_to_floor_canvas(
    layer_name: str,
    cx: float,
    cy: float,
    bagel_origin: tuple[int, int],
    bagel_size: tuple[int, int],
) -> tuple[float, float]:
    """把贝果 ``MapLocator`` 输出的黑水单层坐标转换成所属楼层的统一画布坐标。

    黑水各分层 PNG 均保持原生 ``(+X, -Z)`` 朝向，但 ``layers.json`` 的 ``origin_y`` 按
    ``+Z`` 累加，导致同楼层子分层在原始坐标下存在 132–167px 纵向断层；
    经本函数反算世界坐标并投影到楼层统一画布后，同楼层移动连续无跳变。

    Args:
        layer_name: 命中的贝果分层名（如 ``黑水基地/Layer01_2``）。
        cx: ``MapLocator`` 返回的全局 X。
        cy: ``MapLocator`` 返回的全局 Y。
        bagel_origin: 命中分层的 ``origin``。
        bagel_size: 命中分层底图 PNG 的 ``(width, height)``。
    """
    layer = _resolve_blackwater_layer(layer_name)
    width, height = bagel_size
    if width <= 0 or height <= 0:
        raise ValueError(f'分层底图尺寸无效：{bagel_size}')
    u = (cx - bagel_origin[0]) / width
    v = (cy - bagel_origin[1]) / height
    wx, wz = layer.unproject_normalized(u, v)
    return world_to_floor_canvas(layer.floor, wx, wz)


def _resolve_blackwater_layer(layer_name: str) -> BlackwaterLayer:
    """按贝果分层名或 DUKE 分层 ID 查找黑水分层定义。"""
    layer = BLACKWATER_LAYERS_BY_BAGEL_NAME.get(layer_name)
    if layer is None:
        layer = BLACKWATER_LAYERS_BY_ID.get(layer_name)
    if layer is None:
        raise KeyError(f'未知的黑水分层：{layer_name}')
    return layer


def classify_darkwater_kind(point: dict[str, object]) -> str | None:
    """把 DUKE ``darkwater-3.4.json`` 单条点位映射到 ``KIND_STYLES`` 的键。"""
    kind = point.get('kind')
    if not isinstance(kind, str):
        return None
    if kind == 'container':
        subtype = point.get('containerSubtype')
        if isinstance(subtype, str) and subtype in KIND_STYLES:
            return subtype
        name = point.get('name')
        if isinstance(name, str) and name in _DARKWATER_CONTAINER_NAMES:
            return _DARKWATER_CONTAINER_NAMES[name]
        return 'container'
    if kind == 'door':
        door_subtype = point.get('doorSubtype')
        if isinstance(door_subtype, str) and door_subtype in _DARKWATER_DOOR_SUBTYPES:
            return _DARKWATER_DOOR_SUBTYPES[door_subtype]
        return 'door'
    if kind == 'facility':
        facility_subtype = point.get('facilitySubtype')
        if isinstance(facility_subtype, str) and facility_subtype in KIND_STYLES:
            return facility_subtype
        return None
    return kind if kind in KIND_STYLES else None


@dataclass(frozen=True)
class DukeMap:
    """一张 DUKE 地图的数据来源与坐标配准。"""

    key: str
    """DUKE 地图标识（``janus`` / ``suburbs`` / ``darkwater``）。"""

    name: str
    """显示名。"""

    bagel_map_id: str
    """贝果定位器里的地图标识。"""

    url_path: str
    """相对 ``DUKE_SITE`` 的数据文件 URL 路径。"""

    cache_filename: str
    """本机缓存文件名（位于 ``plugin_data/bagel/radar/`` 下）。"""

    legacy_cache_filename: str | None = None
    """旧版独立插件 ``plugin_data/bagel_overlay/`` 下的兼容缓存文件名。"""

    format_kind: str = 'normalized'
    """数据格式：``normalized``（归一化图像坐标）或 ``darkwater_world``（黑水三维世界坐标）。"""

    image_size: tuple[int, int] | None = None
    """配准所用原图的宽高（像素），仅 ``normalized`` 格式使用。"""

    world_to_image: tuple[tuple[float, float, float], tuple[float, float, float]] | None = None
    """世界 (X, Z) → 原图像素 (u, v) 的仿射，按行 ``(a, b, t)``：``u = a·X + b·Z + t``。"""

    world_to_canvas: tuple[float, float, float, float] | None = None
    """世界 (X, Z) → 贝果画布 (x, y) 的缩放平移 ``(sx, tx, sz, tz)``。"""

    @property
    def url(self) -> str:
        """DUKE 点位数据地址。"""
        return f'{DUKE_SITE}/{self.url_path}'

    def normalized_to_canvas(self, normalized: np.ndarray) -> np.ndarray:
        """把 DUKE 的归一化坐标换成贝果画布坐标。

        Args:
            normalized: 形状 (N, 2) 的归一化坐标。

        Returns:
            形状 (N, 2) 的贝果画布坐标。
        """
        if (
            self.image_size is None
            or self.world_to_image is None
            or self.world_to_canvas is None
        ):
            raise ValueError(f'{self.name}不使用归一化图像坐标配准')
        image_xy = normalized * np.array(self.image_size, dtype=float)
        matrix = np.array([row[:2] for row in self.world_to_image], dtype=float)
        offset = np.array([row[2] for row in self.world_to_image], dtype=float)
        world = np.linalg.solve(matrix, (image_xy - offset).T).T
        sx, tx, sz, tz = self.world_to_canvas
        return np.column_stack((sx * world[:, 0] + tx, sz * world[:, 1] + tz))


DUKE_MAPS: tuple[DukeMap, ...] = (
    DukeMap(
        key='janus',
        name=MAP_JANUS,
        bagel_map_id=MAP_JANUS,
        url_path='janus-data.json',
        cache_filename='janus-data.json',
        legacy_cache_filename='janus-data.json',
        format_kind='normalized',
        image_size=(1500, 1512),
        world_to_image=(
            (-2.1167685759379835, -0.02489785362324428, 884.9193273801764),
            (0.005920175279045361, 2.126554214922346, 507.9738792467287),
        ),
        world_to_canvas=(-2.4081, 550.7, 2.4081, 511.1),
    ),
    DukeMap(
        key='suburbs',
        name=MAP_OUTSKIRTS,
        bagel_map_id=MAP_OUTSKIRTS,
        url_path='suburbs-data.json',
        cache_filename='suburbs-data.json',
        legacy_cache_filename='suburbs-data.json',
        format_kind='normalized',
        image_size=(1675, 1323),
        world_to_image=(
            (-2.6063301098316622, 0.03294800223918346, 779.6598982797223),
            (-0.01100160131403886, 2.617877588709577, 762.8942973589567),
        ),
        world_to_canvas=(-2.4049, 605.1, 2.4049, 531.9),
    ),
    DukeMap(
        key='darkwater',
        name=MAP_BLACKWATER,
        bagel_map_id=MAP_BLACKWATER,
        url_path='research/darkwater-3.4.json',
        cache_filename='darkwater-3.4.json',
        legacy_cache_filename=None,
        format_kind='darkwater_world',
    ),
)
"""支持的地图。城郊的 DUKE 配准只是估计值，个别区域偏差可达数十像素。"""

DUKE_MAPS_BY_KEY: dict[str, DukeMap] = {item.key: item for item in DUKE_MAPS}
DUKE_MAPS_BY_MAP_ID: dict[str, DukeMap] = {
    item.bagel_map_id: item for item in DUKE_MAPS
}


@dataclass(frozen=True)
class TreasurePoint:
    """一个已换算到统一画布坐标的点位。"""

    point_id: str
    kind: str
    label: str
    x: float
    y: float
    random_spawn: bool = False
    """DUKE 原图把它标成随机（带问号）的点位；其余（固定、未知、有前置条件）都当固定。"""

    floor: str = ''
    """所属楼层名（黑水基地为 ``能源层``/``实验层``/``阿塔庄园``，单层地图为空字符串）。"""

    layer: str = ''
    """所属贝果分层名（如 ``黑水基地/Layer01_1``）；单层地图为空字符串。"""


def parse_points(duke_map: DukeMap, data: dict) -> list[TreasurePoint]:
    """把 DUKE 数据文件的内容解析成统一画布坐标点位。

    Args:
        duke_map: 数据所属地图。
        data: DUKE 数据文件解析后的内容。

    Returns:
        点位列表；没有可用点位时为空列表。

    Raises:
        ValueError: 数据里没有 ``points`` 列表或格式未知。
    """
    all_points = data.get('points') if isinstance(data, dict) else None
    if not isinstance(all_points, list):
        raise ValueError(f'{duke_map.name}的数据格式不对，缺少 points 列表')
    if duke_map.format_kind == 'darkwater_world':
        return _parse_darkwater_points(all_points)
    if duke_map.format_kind == 'normalized':
        return _parse_normalized_points(duke_map, all_points)
    raise ValueError(f'未知的 DUKE 数据格式：{duke_map.format_kind}')


def _parse_normalized_points(
    duke_map: DukeMap, all_points: list[object],
) -> list[TreasurePoint]:
    """解析雅努斯 / 城郊的归一化图像坐标点位。"""
    raw_points = [
        point for point in all_points
        if isinstance(point, dict)
        and point.get('type') in KIND_STYLES
        and 'x' in point
        and 'y' in point
    ]
    if not raw_points:
        return []
    normalized = np.array(
        [[point['x'], point['y']] for point in raw_points], dtype=float,
    )
    canvas = duke_map.normalized_to_canvas(normalized)
    return [
        TreasurePoint(
            point_id=str(point.get('id', '')),
            kind=str(point['type']),
            label=str(point.get('label', '')),
            x=float(x),
            y=float(y),
            random_spawn=point.get('status') == RANDOM_STATUS,
        )
        for point, (x, y) in zip(raw_points, canvas, strict=True)
    ]


def _parse_darkwater_points(all_points: list[object]) -> list[TreasurePoint]:
    """解析黑水基地 3.4 三维世界坐标点位并投影到各楼层统一画布。"""
    result: list[TreasurePoint] = []
    for point in all_points:
        if not isinstance(point, dict):
            continue
        kind = classify_darkwater_kind(point)
        if kind is None:
            continue
        world = point.get('world')
        if not isinstance(world, dict):
            continue
        try:
            wx = float(world['x'])
            wy = float(world['y'])
            wz = float(world['z'])
        except (KeyError, TypeError, ValueError):
            continue
        layer = match_blackwater_layer(wx, wy, wz)
        if layer is None:
            continue
        fx, fy = world_to_floor_canvas(layer.floor, wx, wz)
        result.append(
            TreasurePoint(
                point_id=str(point.get('id', '')),
                kind=kind,
                label=str(point.get('name', '')),
                x=float(fx),
                y=float(fy),
                random_spawn=point.get('status') == RANDOM_STATUS,
                floor=layer.floor,
                layer=layer.bagel_layer_name,
            )
        )
    return result


def radar_data_dir(ctx: ZContext) -> Path:
    """雷达点位缓存目录：``plugin_data/bagel/radar/``。"""
    return get_plugin_data_dir(ctx) / 'radar'


def legacy_overlay_data_dir(ctx: ZContext) -> Path:
    """旧版独立插件 ``bagel_overlay`` 的缓存目录，用于兼容读取已有缓存。"""
    return get_plugin_data_dir(ctx).parent / 'bagel_overlay'


def cache_file(data_dir: Path, duke_map: DukeMap) -> Path:
    """本机缓存文件路径。"""
    return data_dir / duke_map.cache_filename


def resolve_cache_file(
    data_dir: Path, duke_map: DukeMap, legacy_dir: Path | None = None,
) -> Path | None:
    """查找可读的缓存文件；优先新目录，不存在时回退读取旧版 ``bagel_overlay`` 目录。"""
    primary = cache_file(data_dir, duke_map)
    if primary.is_file():
        return primary
    if legacy_dir is not None and duke_map.legacy_cache_filename:
        fallback = legacy_dir / duke_map.legacy_cache_filename
        if fallback.is_file():
            return fallback
    return None


def load_cached_points(
    data_dir: Path, duke_map: DukeMap, legacy_dir: Path | None = None,
) -> list[TreasurePoint]:
    """读缓存；没有缓存时返回空列表。"""
    file = resolve_cache_file(data_dir, duke_map, legacy_dir)
    if file is None:
        return []
    return parse_points(duke_map, json.loads(file.read_text(encoding='utf-8')))


def cache_updated_at(
    data_dir: Path, duke_map: DukeMap, legacy_dir: Path | None = None,
) -> datetime | None:
    """缓存文件的更新时间；没有缓存时为 None。"""
    file = resolve_cache_file(data_dir, duke_map, legacy_dir)
    if file is None:
        return None
    return datetime.fromtimestamp(file.stat().st_mtime)


def download_points(
    data_dir: Path, duke_map: DukeMap, proxy: str | None = None,
) -> list[TreasurePoint]:
    """从 DUKE 拉取最新点位并原子覆盖缓存。

    先解析再写文件，拉到坏数据时不会冲掉旧缓存。

    Args:
        data_dir: 缓存目录。
        duke_map: 要拉取的地图。
        proxy: 代理地址，None 表示不额外指定。

    Returns:
        解析后的点位列表。

    Raises:
        requests.RequestException: 网络失败。
        ValueError: 拉到的数据里没有可用点位。
    """
    proxies = {'http': proxy, 'https': proxy} if proxy else None
    response = requests.get(duke_map.url, timeout=FETCH_TIMEOUT, proxies=proxies)
    response.raise_for_status()
    data = response.json()
    points = parse_points(duke_map, data)
    if not points:
        raise ValueError(f'{duke_map.name}的点位数据为空')

    data_dir.mkdir(parents=True, exist_ok=True)
    file = cache_file(data_dir, duke_map)
    temp_file = file.with_suffix('.tmp')
    temp_file.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    temp_file.replace(file)
    return points
