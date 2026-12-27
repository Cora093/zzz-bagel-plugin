"""离线纯路线分享包。校验通过后只提交自定义路线、锚点和流程链。"""

import json
import math
import re
from copy import deepcopy

from ..defs import PLUGIN_DIR
from .route_chains import validate_graph
from .route_model import ROUTE_NAME_LIMIT, BagelRoute, BagelRouteRef
from .route_presets import PRIVATE_KEYS, STRATEGIES, reject_keys
from .route_schema import CUSTOM_ID_PATTERN, canonical, digest, envelope, fields
from .route_store import BagelRouteCatalog, BagelRouteStore, serialized

MAX_PACK_BYTES = 4 * 1024 * 1024
APP_VERSION = json.loads((PLUGIN_DIR / 'plugin.json').read_bytes())['version']
FORBIDDEN = (
    PRIVATE_KEYS
    | STRATEGIES
    | {
        'strategy_defaults',
        'auto_buy_keycard',
        'presets',
        'active_preset_id',
        'free_mode_snapshot',
        'enabled_refs',
        'keycard_rooms',
        'active_routes',
        'keycard_routes',
        'keycard_room',
        'route_settings',
        'difficulty',
        'map',
        'rally_run_maps',
        'rally_keycard_maps',
    }
)


def _version(value: str) -> tuple[int, ...]:
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', value):
        raise ValueError('版本号不合法')
    return tuple(map(int, value.split('.')))


def _unique(pairs: list) -> dict:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError('JSON 键重复')
    return data


def _reject_constant(value: str) -> None:
    raise ValueError(f'非法 JSON 常量：{value}')


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError('路线包浮点数溢出')
    return number


def _mode(routes: list[BagelRoute]) -> str:
    modes = {r.mode for r in routes}
    return modes.pop() if len(modes) == 1 else 'mixed'


def _validate(data: dict, catalog: BagelRouteCatalog) -> BagelRouteCatalog:
    reject_keys(data, FORBIDDEN)
    envelope(
        data,
        1,
        {
            'format',
            'route_schema_version',
            'app_min_version',
            'version',
            'hash',
            'map_ids',
            'mode',
            'payload',
        },
        pack=True,
    )
    if (
        data['format'] != 'bagel-route-pack'
        or type(data['route_schema_version']) is not int
        or data['route_schema_version'] != 3
    ):
        raise ValueError('不支持的路线包格式')
    _version(data['version'])
    if _version(data['app_min_version']) > _version(APP_VERSION):
        raise ValueError('插件版本过低')
    payload = data['payload']
    fields(payload, {'routes', 'anchors', 'chains'})
    if not all(isinstance(v, list) for v in payload.values()) or not payload['routes']:
        raise ValueError('路线包内容无效')
    if digest(payload) != data['hash']:
        raise ValueError('路线包摘要不一致')
    assets = BagelRouteCatalog(
        catalog.spawns, [], {}, rooms=catalog.rooms, chains=payload['chains']
    )
    for item in payload['anchors']:
        fields(
            item, {'id', 'name', 'x', 'y', 'map_id', 'layer'}, {'note', 'extensions'}
        )
        if item['id'] in assets.anchors:
            raise ValueError('锚点重复')
        assets.anchors[item['id']] = {k: v for k, v in item.items() if k != 'id'}
    defaults = {r.route_id for r in catalog.routes if r.source == 'default'}
    ids = set()
    for raw in payload['routes']:
        if not isinstance(raw, dict) or raw.get('schema_version') != 3:
            raise ValueError('包内路线必须为 v3')
        source = 'default' if raw.get('id') in defaults else 'custom'
        route = BagelRoute.from_dict(raw, source)
        if source == 'custom' and not CUSTOM_ID_PATTERN.fullmatch(route.route_id):
            raise ValueError('自定义路线标识不合法')
        if route.route_id in ids:
            raise ValueError('包内路线标识重复')
        ids.add(route.route_id)
        assets.routes.append(route)
    if not isinstance(data['map_ids'], list):
        raise ValueError('地图清单必须为数组')
    if data['mode'] != _mode(assets.routes) or sorted(data['map_ids']) != sorted(
        {r.map_id for r in assets.routes}
    ):
        raise ValueError('路线包地图或模式不匹配')
    used = {k for r in assets.routes for k in r.anchors.values()}
    if assets.anchors.keys() - used:
        raise ValueError('包含无关锚点')
    validate_graph(assets, include_all=True)
    for route in assets.routes:
        if route.mode == 'keycard' and not route.keycard and route.role != 'segment':
            linked = any(
                route.ref.to_dict() in chain['segments']
                and any(
                    assets.route(BagelRouteRef.from_dict(ref)).is_room_segment
                    for ref in chain['segments']
                )
                for chain in assets.chains
            )
            if not linked:
                raise ValueError('开房卡路线未绑定登记房间')
    return assets


def _read_pack(
    store: BagelRouteStore, raw: bytes | str
) -> tuple[BagelRouteCatalog, dict[str, str]]:
    if isinstance(raw, str):
        raw = raw.encode('utf-8')
    if not isinstance(raw, bytes) or len(raw) > MAX_PACK_BYTES:
        raise ValueError('路线包过大或格式无效')
    try:
        data = json.loads(
            raw.decode('utf-8'),
            object_pairs_hook=_unique,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
        assets = _validate(data, store.load_assets())
        return assets, {'pack_id': data['id'], 'version': data['version']}
    except (
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
        OverflowError,
    ) as error:
        raise ValueError('路线包数据无效') from error


def validate_pack(store: BagelRouteStore, raw: bytes | str) -> BagelRouteCatalog:
    assets, _ = _read_pack(store, raw)
    return assets


@serialized
def export_pack(
    store: BagelRouteStore,
    refs: list[BagelRouteRef],
    *,
    pack_id: str,
    name: str,
    version: str = '1.0.0',
    author: str = '',
    summary: str = '',
) -> str:
    catalog = store.load_catalog(read_only=True)
    selected = set(refs)
    routes = {r.ref: r for r in catalog.routes}
    chains = {BagelRouteRef('custom', c['id'], 'chain'): c for c in catalog.chains}
    if not selected or selected - routes.keys() - chains.keys():
        raise ValueError('未选择有效路线')
    included = []
    for ref, chain in sorted(chains.items(), key=lambda pair: pair[0].route_id):
        if ref in selected:
            included.append(chain)
            selected.update(BagelRouteRef.from_dict(item) for item in chain['segments'])
    # 完整房卡链已自带室内段，单独选择入口或只到门前的链才需要补齐。
    for ref in refs:
        route = catalog.resolve(ref)
        if not route.is_entry_segment:
            continue
        room_id = route.keycard.room_id
        indoor = catalog.keycard_selection(room_id).room
        room = catalog.room(room_id)
        if not indoor and room and room.initial_room_route:
            indoor = BagelRouteRef('default', room.initial_room_route)
        part = routes.get(indoor)
        if not part or not part.is_room_segment or part.keycard.room_id != room_id or catalog.segment_problem(part):
            raise ValueError(f'房间 {room_id} 缺少有效室内段')
        selected.add(indoor)
    parts = sorted(
        (routes[r] for r in selected if r in routes), key=lambda r: r.route_id
    )
    keys = {k for part in parts for k in part.anchors.values() if k in catalog.anchors}
    payload = {
        'routes': [r.to_dict() for r in parts],
        'chains': included,
        'anchors': [dict(catalog.anchors[key], id=key) for key in sorted(keys)],
    }
    data = {
        'schema_version': 1,
        'id': pack_id,
        'name': name,
        'requires': [],
        'meta': {'author': author, 'summary': summary, 'cloud': {}},
        'extensions': {},
        'format': 'bagel-route-pack',
        'route_schema_version': 3,
        'app_min_version': APP_VERSION,
        'version': version,
        'hash': digest(payload),
        'map_ids': sorted({r.map_id for r in parts}),
        'mode': _mode(parts),
        'payload': payload,
    }
    result = canonical(data)
    validate_pack(store, result)
    return result


def _new_name(name: str, used: set[str], limit: int = 128) -> str:
    index = 1
    while True:
        suffix = f'_{index}'
        candidate = name[: limit - len(suffix)] + suffix
        if candidate not in used:
            return candidate
        index += 1


@serialized
def preview_pack(store: BagelRouteStore, raw: bytes | str) -> dict:
    incoming = validate_pack(store, raw)
    catalog = store.load_assets()
    conflicts = []
    for kind, new, old in (
        (
            'route',
            [r.to_dict() for r in incoming.routes],
            [r.to_dict() for r in catalog.routes],
        ),
        ('chain', incoming.chains, catalog.chains),
        (
            'anchor',
            [dict(v, id=k) for k, v in incoming.anchors.items()],
            [dict(v, id=k) for k, v in catalog.anchors.items()],
        ),
    ):
        for item in new:
            for existing in old:
                keys = [key for key in ('id', 'name') if item[key] == existing[key]]
                if keys:
                    conflicts.append(
                        {
                            'kind': kind,
                            'id': item['id'],
                            'name': item['name'],
                            'existing_id': existing['id'],
                            'existing_name': existing['name'],
                            'keys': keys,
                        }
                    )
    data = json.loads(raw)
    return {
        **{key: value for key, value in data.items() if key != 'payload'},
        'conflicts': conflicts,
    }


class ImportResult(list[BagelRouteRef]):
    """列表兼容旧调用方，按写入顺序包含新增和覆盖的引用。"""

    def __init__(self) -> None:
        super().__init__()
        self.imported: list[BagelRouteRef] = []
        self.skipped: list[BagelRouteRef] = []
        self.overwritten: list[BagelRouteRef] = []
        self.id_map: dict[BagelRouteRef, BagelRouteRef] = {}
        self.anchor_id_map: dict[str, str] = {}

    def record(
        self,
        original: BagelRouteRef,
        target: BagelRouteRef,
        *,
        skip: bool = False,
        overwrite: bool = False,
    ) -> None:
        self.id_map[original] = target
        if skip:
            self.skipped.append(original)
            return
        self.append(target)
        if overwrite:
            self.overwritten.append(target)
        else:
            self.imported.append(target)


@serialized
def import_pack(
    store: BagelRouteStore, raw: bytes | str, *, conflict: str = 'rename'
) -> ImportResult:
    if conflict not in ('rename', 'skip', 'overwrite'):
        raise ValueError('不支持的冲突处理方式')
    incoming, source = _read_pack(store, raw)
    result = ImportResult()
    catalog = store.load_assets()
    anchors = deepcopy(catalog.anchors)
    rename = result.anchor_id_map
    for key, anchor in incoming.anchors.items():
        target = key
        if key in anchors:
            if conflict == 'skip':
                if anchor != anchors[key]:
                    raise ValueError('同名锚点位置或内容不同，无法复用')
                rename[key] = key
                continue
            if conflict == 'rename':
                target = _new_name(key, set(anchors) | incoming.anchors.keys())
        anchors[target] = anchor
        rename[key] = target
    existing = {r.route_id: r for r in catalog.routes}
    names = {r.name: r for r in catalog.routes}
    pending = []
    for route in incoming.routes:
        original = route.ref
        route.anchors = {
            side: rename.get(key, key) for side, key in route.anchors.items()
        }
        match = existing.get(route.route_id) or names.get(route.name)
        if match and conflict == 'skip':
            result.record(original, match.ref, skip=True)
            continue
        overwrite = (
            match is not None and conflict == 'overwrite' and match.source == 'custom'
        )
        if overwrite:
            route.route_id = match.route_id
            if route.name in names and names[route.name].route_id != route.route_id:
                raise ValueError('路线名称与另一条路线冲突')
        else:
            if match or route.source == 'default':
                route.route_id = store._new_custom_id()
            if route.name in names:
                route.name = _new_name(route.name, set(names), ROUTE_NAME_LIMIT)
        route.source = 'custom'
        route.meta['source'] = source.copy()
        existing[route.route_id] = route
        names[route.name] = route
        result.record(original, route.ref, overwrite=overwrite)
        pending.append(route)
    chains = {c['id']: c for c in catalog.chains}
    for chain in incoming.chains:
        key = chain['id']
        original = BagelRouteRef('custom', key, 'chain')
        names_used = {c['name']: c['id'] for c in chains.values()}
        name_match = names_used.get(chain['name'])
        if name_match:
            if conflict == 'rename':
                chain['name'] = _new_name(
                    chain['name'], set(names_used), ROUTE_NAME_LIMIT
                )
            elif key in chains and key != name_match:
                raise ValueError('流程链名称与另一条路线冲突')
            else:
                key = name_match
        if key in chains:
            if conflict == 'skip':
                result.record(
                    original, BagelRouteRef('custom', key, 'chain'), skip=True
                )
                continue
            if conflict == 'rename':
                key = _new_name(key, set(chains))
            elif (chain['map_id'], chain['mode'], chain['anchors']['start']) != (
                chains[key]['map_id'],
                chains[key]['mode'],
                chains[key]['anchors']['start'],
            ):
                raise ValueError('覆盖流程链不能改变地图、模式或起点')
        chain['id'] = key
        chain.setdefault('meta', {})['source'] = source.copy()
        chain['anchors'] = {
            side: rename.get(k, k) for side, k in chain['anchors'].items()
        }
        chain['segments'] = [
            result.id_map[BagelRouteRef.from_dict(item)].to_dict()
            for item in chain['segments']
        ]
        result.record(
            original, BagelRouteRef('custom', key, 'chain'), overwrite=key in chains
        )
        chains[key] = chain
    if result:
        store.save_chains(anchors, list(chains.values()), pending)
    return result
