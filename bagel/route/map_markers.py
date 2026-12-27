"""内置静态地图参考点位。每次读取均返回独立的数据。"""

import json

from ..defs import MAPS, PLUGIN_DIR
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
    if map_id not in MAPS:
        raise ValueError('请选择已支持的地图')
    path = PLUGIN_DIR / 'data' / 'map_markers' / f'{map_id}.json'
    markers = json.loads(path.read_bytes())
    for index, marker in enumerate(markers, 1):
        if not isinstance(marker, dict) or marker.get('status') not in ('normal', 'rotating'):
            raise ValueError(f'{map_id}第 {index} 个参考点的 status 必须为 normal 或 rotating')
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
