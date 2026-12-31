"""离线纯路线分享包。校验通过后只提交自定义路线、锚点和流程链。"""

import json
import math
import re
from copy import deepcopy

from ..defs import PLUGIN_DIR
from .route_chains import validate_graph
from .route_model import (
    ROUTE_NAME_LIMIT,
    BagelRoute,
    BagelRouteRef,
    validate_route_name,
)
from .route_presets import PRIVATE_KEYS, STRATEGIES, reject_keys
from .route_schema import CUSTOM_ID_PATTERN, canonical, digest, envelope, fields
from .route_store import (
    BagelRouteCatalog,
    BagelRouteConfigError,
    BagelRouteStore,
    serialized,
)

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
    for chain in payload['chains']:
        if not isinstance(chain, dict):
            raise ValueError('路线包流程链必须为对象')
        chain['name'] = validate_route_name(chain.get('name'))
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
    try:
        catalog = store.load_catalog(read_only=True)
    except (BagelRouteConfigError, ValueError, TypeError, OSError):
        catalog = store.load_assets()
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


def _load_active_catalog(
    store: BagelRouteStore,
) -> tuple[BagelRouteCatalog | None, str]:
    try:
        return store.load_catalog(read_only=True), ''
    except (BagelRouteConfigError, ValueError, TypeError, OSError) as error:
        return None, str(error)


def _route_match(route: BagelRoute, catalog: BagelRouteCatalog) -> BagelRoute | None:
    by_id = next(
        (item for item in reversed(catalog.routes) if item.route_id == route.route_id),
        None,
    )
    if by_id is not None:
        return by_id
    return next(
        (item for item in reversed(catalog.routes) if item.name == route.name),
        None,
    )


def _chain_by_id(chains: list[dict], key: str) -> dict | None:
    return next((chain for chain in chains if chain['id'] == key), None)


def _chain_by_name(chains: list[dict], name: str) -> dict | None:
    return next(
        (chain for chain in reversed(chains) if chain['name'] == name),
        None,
    )


def _cross_type_conflicts(
    incoming: BagelRouteCatalog, catalog: BagelRouteCatalog
) -> dict[BagelRouteRef, dict]:
    routes = {route.name: route.ref for route in catalog.routes}
    chains = {
        chain['name']: BagelRouteRef('custom', chain['id'], 'chain')
        for chain in catalog.chains
    }
    conflicts = {}

    def add(ref: BagelRouteRef, name: str, existing: BagelRouteRef, reason: str) -> None:
        conflicts[ref] = {
            'kind': ref.kind,
            'id': ref.route_id,
            'name': name,
            'existing_kind': existing.kind,
            'existing_id': existing.route_id,
            'existing_name': name,
            'keys': ['name'],
            'reason': reason,
        }

    for route in incoming.routes:
        if route.name in chains:
            add(
                route.ref, route.name, chains[route.name],
                f'路线名称「{route.name}」与已有流程链重名，无法覆盖',
            )
    for chain in incoming.chains:
        name = chain['name']
        if name in routes:
            ref = BagelRouteRef('custom', chain['id'], 'chain')
            add(ref, name, routes[name], f'流程链名称「{name}」与已有路线重名，无法覆盖')
    return conflicts


def _pack_impact(
    incoming: BagelRouteCatalog,
    catalog: BagelRouteCatalog,
    active_catalog: BagelRouteCatalog | None,
) -> dict:
    """评估按覆盖方式导入时会改动的包外资产和当前启用选择。"""
    route_matches = {}
    matched_route_refs = set()
    for route in incoming.routes:
        match = _route_match(route, catalog)
        if match is not None:
            route_matches[route.ref] = match
            if match.source == 'custom':
                matched_route_refs.add(match.ref)
    chain_matches = {}
    matched_chain_refs = set()
    for chain in incoming.chains:
        match = _chain_by_id(catalog.chains, chain['id']) or _chain_by_name(
            catalog.chains, chain['name']
        )
        if match is not None:
            chain_matches[chain['id']] = match
            matched_chain_refs.add(BagelRouteRef('custom', match['id'], 'chain'))
    overwritten_anchors = {
        key: value for key, value in incoming.anchors.items() if key in catalog.anchors
    }
    anchor_names = {
        key: str(catalog.anchors[key].get('name', key))
        for key in overwritten_anchors
    }
    affected_external_routes = []
    external_route_refs = set()
    for route in catalog.routes:
        if route.ref in matched_route_refs:
            continue
        shared = set(route.anchors.values()) & overwritten_anchors.keys()
        if shared:
            names = '、'.join(sorted(anchor_names[key] for key in shared))
            affected_external_routes.append(
                {
                    'kind': 'route',
                    'id': route.route_id,
                    'name': route.name,
                    'ref': route.ref.to_dict(),
                    'anchors': sorted(shared),
                    'reason': f'共享锚点「{names}」会被覆盖',
                }
            )
            external_route_refs.add(route.ref)
    for chain in catalog.chains:
        ref = BagelRouteRef('custom', chain['id'], 'chain')
        if ref in matched_chain_refs:
            continue
        segments = {
            BagelRouteRef.from_dict(item)
            for item in chain.get('segments', [])
            if isinstance(item, dict)
        }
        shared = set(chain.get('anchors', {}).values()) & overwritten_anchors.keys()
        if segments & (matched_route_refs | external_route_refs) or shared:
            reasons = []
            if segments & matched_route_refs:
                reasons.append('引用的路线会被覆盖')
            if segments & external_route_refs:
                reasons.append('引用的路线会随共享锚点改动')
            if shared:
                names = '、'.join(sorted(anchor_names[key] for key in shared))
                reasons.append(f'共享锚点「{names}」会被覆盖')
            affected_external_routes.append(
                {
                    'kind': 'chain',
                    'id': chain['id'],
                    'name': chain['name'],
                    'ref': ref.to_dict(),
                    'reason': '，'.join(reasons),
                }
            )
    affected_active = []
    seen_active = set()

    def add_active(
        kind: str,
        item_id: str,
        name: str,
        ref: BagelRouteRef,
        reason: str,
        where: str,
    ) -> None:
        key = (kind, item_id)
        if key in seen_active:
            return
        seen_active.add(key)
        affected_active.append(
            {
                'kind': kind,
                'id': item_id,
                'name': name,
                'ref': ref.to_dict(),
                'reason': reason,
                'where': where,
            }
        )

    if active_catalog is not None:
        active_places: dict[BagelRouteRef, str] = {}
        for spawn_id, ref in active_catalog.active.items():
            if ref is None:
                continue
            spawn = active_catalog.spawn(spawn_id)
            active_places[ref] = (
                f'出生点「{spawn.name if spawn is not None else spawn_id}」'
            )
        for room_id, selection in active_catalog.keycard.items():
            room = active_catalog.room(room_id)
            room_name = room.name if room is not None else room_id
            if selection.room is not None:
                active_places[selection.room] = f'房间「{room_name}」的房间段'
            for spawn_id, ref in selection.entries.items():
                if ref is None:
                    continue
                spawn = active_catalog.spawn(spawn_id)
                spawn_name = spawn.name if spawn is not None else spawn_id
                active_places[ref] = f'出生点「{spawn_name}」去「{room_name}」的入口段'
        for route in incoming.routes:
            match = route_matches.get(route.ref)
            if (
                match is not None
                and match.source == 'custom'
                and match.ref in active_places
            ):
                add_active(
                    'route',
                    match.route_id,
                    match.name,
                    match.ref,
                    '覆盖会改动当前已启用的路线',
                    active_places[match.ref],
                )
        for chain in incoming.chains:
            match = chain_matches.get(chain['id'])
            if match is None:
                continue
            ref = BagelRouteRef('custom', match['id'], 'chain')
            if ref in active_places:
                add_active(
                    'chain',
                    match['id'],
                    match['name'],
                    ref,
                    '覆盖会改动当前已启用的流程链',
                    active_places[ref],
                )
        for route in catalog.routes:
            if route.ref in matched_route_refs:
                continue
            shared = set(route.anchors.values()) & overwritten_anchors.keys()
            if shared and route.ref in active_places:
                names = '、'.join(sorted(anchor_names[key] for key in shared))
                add_active(
                    'route',
                    route.route_id,
                    route.name,
                    route.ref,
                    f'覆盖共享锚点「{names}」会改动当前已启用的路线',
                    active_places[route.ref],
                )
        for chain in catalog.chains:
            cref = BagelRouteRef('custom', chain['id'], 'chain')
            if cref not in active_places:
                continue
            segments = {
                BagelRouteRef.from_dict(item)
                for item in chain.get('segments', [])
                if isinstance(item, dict)
            }
            shared = set(chain.get('anchors', {}).values()) & overwritten_anchors.keys()
            if segments & (matched_route_refs | external_route_refs) or shared:
                add_active(
                    'chain',
                    chain['id'],
                    chain['name'],
                    cref,
                    '覆盖会改动当前已启用的流程链',
                    active_places[cref],
                )
    return {
        'affected_active': affected_active,
        'affected_external_routes': affected_external_routes,
    }


def _check_overwrite_allowed(impact: dict) -> None:
    active = impact['affected_active']
    external = impact['affected_external_routes']
    if not active and not external:
        return
    active_names = '、'.join(item['name'] for item in active)
    external_names = '、'.join(item['name'] for item in external)
    if active and external:
        message = (
            f'覆盖操作会影响当前已启用的路线（{active_names}）'
            f'和包外共享路线（{external_names}）'
        )
    elif active:
        message = f'覆盖操作会影响当前已启用的路线（{active_names}）'
    else:
        message = f'覆盖操作会影响包外共享路线（{external_names}）'
    raise ValueError(f'{message}，请改选「另存副本」或「跳过」')


@serialized
def preview_pack(store: BagelRouteStore, raw: bytes | str) -> dict:
    incoming = validate_pack(store, raw)
    catalog = store.load_assets()
    active_catalog, active_error = _load_active_catalog(store)
    impact = _pack_impact(incoming, catalog, active_catalog)
    conflicts = list(_cross_type_conflicts(incoming, catalog).values())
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
        'needs_choice': bool(conflicts),
        **impact,
        'active_error': active_error,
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
    cross_type = _cross_type_conflicts(incoming, catalog)
    if conflict == 'overwrite':
        if cross_type:
            raise ValueError(next(iter(cross_type.values()))['reason'])
        active_catalog, _ = _load_active_catalog(store)
        _check_overwrite_allowed(_pack_impact(incoming, catalog, active_catalog))
    anchors = deepcopy(catalog.anchors)
    existing_anchor_keys = set(catalog.anchors)
    anchors_plan = {}
    for key in incoming.anchors:
        if key in existing_anchor_keys and conflict == 'rename':
            anchors_plan[key] = _new_name(
                key, existing_anchor_keys | set(incoming.anchors)
            )
        else:
            anchors_plan[key] = key
    result.anchor_id_map.update(anchors_plan)
    using_anchors = set()
    existing = {r.route_id: r for r in catalog.routes}
    used_names: dict[str, tuple[str, BagelRouteRef]] = {}
    for r in catalog.routes:
        used_names[r.name] = ('route', r.ref)
    for c in catalog.chains:
        used_names[c['name']] = (
            'chain',
            BagelRouteRef('custom', c['id'], 'chain'),
        )
    pending = []
    for route in incoming.routes:
        original = route.ref
        if conflict == 'skip' and original in cross_type:
            # 跨类型重名没有可复用的同类引用，不能把流程链当作路段。
            result.skipped.append(original)
            continue
        route_anchor_keys = set(route.anchors.values()) & set(incoming.anchors)
        match = _route_match(route, catalog)
        if match is not None and conflict == 'skip':
            result.record(original, match.ref, skip=True)
            continue
        overwrite = (
            match is not None and conflict == 'overwrite' and match.source == 'custom'
        )
        if overwrite:
            route.route_id = match.route_id
            owner = used_names.get(route.name)
            if owner is not None and owner[1] != match.ref:
                raise ValueError('路线名称与另一条路线冲突')
            if match.name != route.name and used_names.get(match.name) == (
                'route',
                match.ref,
            ):
                del used_names[match.name]
        else:
            if match is not None or route.source == 'default':
                route.route_id = store._new_custom_id()
            if route.name in used_names:
                route.name = _new_name(route.name, set(used_names), ROUTE_NAME_LIMIT)
        route.anchors = {
            side: anchors_plan.get(key, key) for side, key in route.anchors.items()
        }
        route.source = 'custom'
        route.meta['source'] = source.copy()
        existing[route.route_id] = route
        used_names[route.name] = ('route', route.ref)
        using_anchors.update(route_anchor_keys)
        result.record(original, route.ref, overwrite=overwrite)
        pending.append(route)
    chains = {c['id']: c for c in catalog.chains}
    for chain in incoming.chains:
        key = chain['id']
        original = BagelRouteRef('custom', key, 'chain')
        segments = [BagelRouteRef.from_dict(item) for item in chain['segments']]
        if conflict == 'skip' and (
            original in cross_type or any(ref not in result.id_map for ref in segments)
        ):
            result.skipped.append(original)
            continue
        chain_anchor_keys = set(chain['anchors'].values()) & set(incoming.anchors)
        match = _chain_by_id(catalog.chains, key) or _chain_by_name(
            catalog.chains, chain['name']
        )
        if conflict == 'skip':
            if match is not None or chain['name'] in used_names:
                owner = used_names.get(chain['name'])
                target = (
                    BagelRouteRef('custom', match['id'], 'chain')
                    if match is not None
                    else (
                        owner[1]
                        if owner is not None and owner[0] == 'chain'
                        else BagelRouteRef('custom', key, 'chain')
                    )
                )
                result.record(original, target, skip=True)
                continue
            overwrite = False
        elif conflict == 'rename':
            if key in chains:
                key = _new_name(key, set(chains))
            if chain['name'] in used_names:
                chain['name'] = _new_name(
                    chain['name'], set(used_names), ROUTE_NAME_LIMIT
                )
            overwrite = False
        else:
            if match is not None:
                key = match['id']
                if (chain['map_id'], chain['mode'], chain['anchors']['start']) != (
                    match['map_id'],
                    match['mode'],
                    match['anchors']['start'],
                ):
                    raise ValueError('覆盖流程链不能改变地图、模式或起点')
                owner = used_names.get(chain['name'])
                if owner is not None and owner[1] != BagelRouteRef(
                    'custom', match['id'], 'chain'
                ):
                    raise ValueError('流程链名称与另一条路线冲突')
                if match['name'] != chain['name'] and used_names.get(
                    match['name']
                ) == ('chain', BagelRouteRef('custom', match['id'], 'chain')):
                    del used_names[match['name']]
                overwrite = True
            else:
                if chain['name'] in used_names:
                    raise ValueError('流程链名称与另一条路线冲突')
                overwrite = False
        chain['id'] = key
        chain.setdefault('meta', {})['source'] = source.copy()
        chain['anchors'] = {
            side: anchors_plan.get(item, item)
            for side, item in chain['anchors'].items()
        }
        chain['segments'] = [result.id_map[ref].to_dict() for ref in segments]
        result.record(
            original, BagelRouteRef('custom', key, 'chain'), overwrite=overwrite
        )
        chains[key] = chain
        used_names[chain['name']] = (
            'chain',
            BagelRouteRef('custom', key, 'chain'),
        )
        using_anchors.update(chain_anchor_keys)
    if result:
        for key in using_anchors:
            target = anchors_plan.get(key, key)
            if key not in existing_anchor_keys or conflict in ('rename', 'overwrite'):
                anchors[target] = deepcopy(incoming.anchors[key])
            elif incoming.anchors[key] != catalog.anchors[key]:
                raise ValueError('同名锚点位置或内容不同，无法复用')
        store.save_chains(anchors, list(chains.values()), pending)
    return result
