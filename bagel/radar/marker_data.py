"""内置静态地图参考点位与雷达楼层画布。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache

from PIL import Image

from ..defs import MAP_BLACKWATER, MAPS, PLUGIN_DIR
from ..vision.map_locator import default_layer_dir

KIND_GROUPS = (
    ('chest', '高价值容器'),
    ('container', '其他容器'),
)


@dataclass(frozen=True)
class KindStyle:
    key: str
    label: str
    color: str
    group: str
    blackwater_only: bool = False

    @property
    def shape(self) -> str:
        return self.key

    @property
    def default_enabled(self) -> bool:
        return self.group == 'chest'


@dataclass(frozen=True)
class TreasurePoint:
    """雷达使用楼层画布坐标，保留原图层名供足迹区分上下重叠区域。"""

    kind: str
    x: int
    y: int
    random_spawn: bool = False
    floor: str = ''
    layer: str = ''

    @property
    def label(self) -> str:
        return KIND_STYLES[self.kind].label

    @property
    def point_id(self) -> str:
        """图层名已含地图名，投影在同一图层内仅做平移。"""
        return f'{self.layer}|{self.kind}|{self.x}|{self.y}'


_STYLES = (
    KindStyle('electronic', '电子保险箱', '#38D8FF', 'chest'),
    KindStyle('mechanical', '机械保险箱', '#E0603C', 'chest'),
    KindStyle('gear', '武备箱', '#FF9E2C', 'chest'),
    KindStyle('briefcase', '公文包', '#B8763C', 'chest'),
    KindStyle('data_chassis', '数据机箱', '#33D9EB', 'chest', blackwater_only=True),
    KindStyle('server_rack', '存盘机柜', '#6B7BFF', 'chest', blackwater_only=True),
    KindStyle('workstation', '工程电脑', '#4BE8FF', 'chest', blackwater_only=True),
    KindStyle('trash', '垃圾桶', '#2C7EFF', 'container'),
    KindStyle('medical', '医疗站', '#EB3B49', 'container'),
    KindStyle('luggage', '行李箱与提包', '#B83753', 'container'),
    KindStyle('crates', '普通箱柜', '#C4935A', 'container'),
)
KIND_STYLES = {style.key: style for style in _STYLES}
DEFAULT_SHOW_KINDS = tuple(key for key, style in KIND_STYLES.items() if style.default_enabled)


@dataclass(frozen=True)
class LayerPlacement:
    map_id: str
    floor: str
    dx: int = 0
    dy: int = 0

    def project(self, x: int, y: int) -> tuple[int, int]:
        """从路线编辑器的地图画布平移到雷达的楼层画布。"""
        return x + self.dx, y + self.dy


@cache
def layer_placements() -> dict[str, LayerPlacement]:
    """黑水各图层的纵向偏移朝上，图内像素朝下。按楼层将图层底边对齐到北朝上的画布。"""
    directory = default_layer_dir()
    layers = json.loads((directory / 'layers.json').read_text(encoding='utf-8'))['layers']
    result = {}
    floors: dict[str, list[tuple[str, int, int, int]]] = {}
    for item in layers:
        map_id = item['map_id']
        name = f"{map_id}/{item['name']}"
        if map_id != MAP_BLACKWATER:
            result[name] = LayerPlacement(map_id, '')
            continue
        x, y = item['origin']
        with Image.open(directory / item['image']) as image:
            floors.setdefault(item['floor'], []).append((name, x, y, image.height))

    for floor, parts in floors.items():
        left = min(x for _, x, _, _ in parts)
        north = max(y + height for _, _, y, height in parts)
        for name, _, y, height in parts:
            top = north - (y + height)
            result[name] = LayerPlacement(MAP_BLACKWATER, floor, -left, top - y)
    return result


def load_points() -> dict[str, list[TreasurePoint]]:
    """按地图整理内置静态地图参考点位。"""
    placements = layer_placements()
    result: dict[str, list[TreasurePoint]] = {}
    directory = PLUGIN_DIR / 'data' / 'map_markers'
    for map_id in MAPS:
        items = json.loads((directory / f'{map_id}.json').read_text(encoding='utf-8'))
        result[map_id] = []
        for index, item in enumerate(items, start=1):
            status = item.get('status')
            if status not in ('normal', 'rotating'):
                raise ValueError(f'{map_id}.json 第 {index} 条点位的 status 无效：{status!r}，仅允许 normal 或 rotating')
            layer = item['layer']
            placement = placements[layer]
            x, y = placement.project(item['x'], item['y'])
            result[map_id].append(TreasurePoint(
                item['kind'], x, y, random_spawn=status == 'rotating',
                floor=placement.floor, layer=layer,
            ))
    return result
