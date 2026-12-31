"""内置静态地图参考点位。每次读取均返回独立的数据。"""

import json

from ..defs import MAPS, PLUGIN_DIR
from .route_chains import registered_layers
from .route_store import BagelRouteStore

CHESTS = (
    ('electronic', '电子保险箱'),
    ('mechanical', '机械保险箱'),
    ('gear', '武备箱'),
    ('briefcase', '公文包'),
    ('data_chassis', '数据机箱'),
    ('server_rack', '存盘机柜'),
    ('workstation', '工程电脑'),
)
CONTAINERS = (
    ('trash', '垃圾桶'),
    ('medical', '医疗站'),
    ('luggage', '行李箱与提包'),
    ('cabinet', '文件柜'),
    ('crates', '箱柜容器'),
)


def map_markers(store: BagelRouteStore, map_id: str) -> dict:
    if not isinstance(map_id, str) or map_id not in MAPS:
        raise ValueError('请选择已支持的地图')
    path = PLUGIN_DIR / 'data' / 'map_markers' / f'{map_id}.json'
    markers = json.loads(path.read_bytes())
    if not isinstance(markers, list):
        raise ValueError(f'{map_id}参考点清单必须为数组')
    layers = registered_layers()
    kinds = {kind for kind, _ in (*CHESTS, *CONTAINERS)}
    expected = {'kind', 'layer', 'status', 'x', 'y'}
    for index, marker in enumerate(markers, 1):
        if (
            not isinstance(marker, dict)
            or not isinstance(marker.get('status'), str)
            or marker['status'] not in ('normal', 'rotating')
        ):
            raise ValueError(f'{map_id}第 {index} 个参考点的 status 必须为 normal 或 rotating')
        if set(marker) != expected:
            missing = sorted(expected - set(marker))
            extra = sorted(set(marker) - expected)
            raise ValueError(
                f'{map_id}第 {index} 个参考点字段必须是 kind、layer、status、x、y，'
                f'缺少 {missing} 或多出 {extra}'
            )
        if not isinstance(marker['kind'], str) or marker['kind'] not in kinds:
            raise ValueError(f'{map_id}第 {index} 个参考点的 kind 未登记：{marker["kind"]}')
        for axis in ('x', 'y'):
            value = marker[axis]
            if type(value) is not int or not -4000 <= value <= 4000:
                raise ValueError(f'{map_id}第 {index} 个参考点的 {axis} 必须为有效整数')
        layer = marker['layer']
        if (
            not isinstance(layer, str)
            or layer not in layers
            or not layer.startswith(f'{map_id}/')
        ):
            raise ValueError(f'{map_id}第 {index} 个参考点的 layer 未登记：{layer}')
    groups = []
    for key, name, items in [
        ('chest', '高价值容器', CHESTS),
        ('container', '其他容器', CONTAINERS),
    ]:
        kinds = [
            {
                'id': kind,
                'name': label,
                'blackwater_only': kind
                in ('data_chassis', 'server_rack', 'workstation'),
            }
            for kind, label in items
        ]
        groups.append({'id': key, 'name': name, 'kinds': kinds})
    return {
        'map_id': map_id,
        'groups': groups,
        'default_kinds': [kind for kind, _ in CHESTS],
        'markers': markers,
        'spawns': [spawn.to_json() for spawn in store.load_spawns()],
    }
