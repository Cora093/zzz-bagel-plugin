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


def _route_match(route: BagelRoute, catalog: BagelRouteCatalog) -> BagelRoute | None:
    by_id = next(
        (item for item in reversed(catalog.routes) if item.route_id == route.route_id),
        None,
    )
    if by_id is not None:
        return by_id
    return next(
        (item for item in reversed(catalog.routes) if item.name.strip() == route.name),
        None,
    )


def _chain_by_id(chains: list[dict], key: str) -> dict | None:
    return next((chain for chain in chains if chain['id'] == key), None)


def _chain_by_name(chains: list[dict], name: str) -> dict | None:
    return next(
        (chain for chain in reversed(chains) if chain['name'].strip() == name),
        None,
    )


def _cross_type_conflicts(
    incoming: BagelRouteCatalog, catalog: BagelRouteCatalog
) -> dict[BagelRouteRef, dict]:
    routes = {route.name.strip(): route.ref for route in catalog.routes}
    chains = {
        chain['name'].strip(): BagelRouteRef('custom', chain['id'], 'chain')
        for chain in catalog.chain_index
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


def _reservations(
    store: BagelRouteStore, catalog: BagelRouteCatalog,
) -> tuple[dict[BagelRouteRef, str], set[BagelRouteRef], str]:
    """引用独立于资产存在，文件缺失时仍须保留标识。"""
    error = '无法核实流程链关联' if catalog.unresolved_dependencies else ''
    try:
        places = store.active_references()
    except (BagelRouteConfigError, OSError, ValueError) as exc:
        places = {}
        error = str(exc) or '无法检查已启用的路线'
    missing = places.keys() - {r.ref for r in catalog.routes} - catalog.chain_dependencies.keys()
    return places, missing | catalog.unavailable_segments, error


def _pack_impact(
    incoming: BagelRouteCatalog,
    catalog: BagelRouteCatalog,
    active_places: dict[BagelRouteRef, str],
    missing: set[BagelRouteRef],
    active_error: str,
) -> dict:
    """评估按覆盖方式导入时会改动的包外资产和所有配置的启用选择。"""
    matched_route_refs = set()
    for route in incoming.routes:
        if route.ref in missing:
            matched_route_refs.add(route.ref)
            continue
        match = _route_match(route, catalog)
        if match is not None:
            if match.source == 'custom':
                matched_route_refs.add(match.ref)
    matched_chain_refs = set()
    chain_index = catalog.chain_index
    for chain in incoming.chains:
        ref = BagelRouteRef('custom', chain['id'], 'chain')
        if ref in missing:
            matched_chain_refs.add(ref)
            continue
        match = _chain_by_id(chain_index, chain['id']) or _chain_by_name(
            chain_index, chain['name']
        )
        if match is not None:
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
    unavailable = {chain['id'] for chain in catalog.unavailable_chains}
    for ref, deps in catalog.chain_dependencies.items():
        if ref in matched_chain_refs and ref.route_id not in unavailable:
            continue
        segments = deps.segments
        shared = deps.anchors & overwritten_anchors.keys()
        if ref in matched_chain_refs or segments & (matched_route_refs | external_route_refs) or shared:
            reasons = []
            if ref in matched_chain_refs:
                reasons.append('无法覆盖不可用的流程链')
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
                    'id': ref.route_id,
                    'name': deps.name,
                    'ref': ref.to_dict(),
                    'reason': '，'.join(reasons),
                }
            )
    affected_refs = matched_route_refs | matched_chain_refs | {
        BagelRouteRef.from_dict(item['ref']) for item in affected_external_routes
    }
    affected_active = []
    for ref, where in active_places.items():
        if ref not in affected_refs:
            continue
        if ref in missing:
            name = ref.route_id
        elif ref.kind == 'chain':
            name = catalog.chain_dependencies[ref].name
        else:
            name = catalog.route(ref).name
        affected_active.append({
            'kind': ref.kind,
            'id': ref.route_id,
            'name': name,
            'ref': ref.to_dict(),
            'reason': '覆盖会改动已启用或自由配置保留的路线或流程链',
            'where': where,
        })
    return {
        'affected_active': affected_active,
        'active_error': active_error,
        'affected_external_routes': affected_external_routes,
    }


def _check_overwrite_allowed(impact: dict) -> None:
    if impact['active_error']:
        raise ValueError('无法检查已启用的路线，请改选「另存副本」或「跳过」')
    active = impact['affected_active']
    external = impact['affected_external_routes']
    if not active and not external:
        return
    active_names = '、'.join(item['name'] for item in active)
    external_names = '、'.join(item['name'] for item in external)
    if active and external:
        message = (
            f'覆盖操作会影响已启用或自由配置保留的路线（{active_names}）'
            f'和包外共享路线（{external_names}）'
        )
    elif active:
        message = f'覆盖操作会影响已启用或自由配置保留的路线（{active_names}）'
    else:
        message = f'覆盖操作会影响包外共享路线（{external_names}）'
    raise ValueError(f'{message}，请改选「另存副本」或「跳过」')


@serialized
def preview_pack(store: BagelRouteStore, raw: bytes | str) -> dict:
    incoming = validate_pack(store, raw)
    catalog = store.load_assets()
    places, missing, error = _reservations(store, catalog)
    impact = _pack_impact(incoming, catalog, places, missing, error)
    conflicts = list(_cross_type_conflicts(incoming, catalog).values())
    for route in incoming.all_routes():
        if route.ref in missing:
            conflicts.append({
                'kind': route.ref.kind, 'id': route.route_id, 'name': route.name,
                'existing_id': route.route_id, 'existing_name': route.route_id, 'keys': ['id'],
                'reason': f'引用仍在使用，无法覆盖「{route.route_id}」',
            })
    for kind, new, old in (
        (
            'route',
            [r.to_dict() for r in incoming.routes],
            [r.to_dict() for r in catalog.routes],
        ),
        ('chain', incoming.chains, catalog.chain_index),
        (
            'anchor',
            [dict(v, id=k) for k, v in incoming.anchors.items()],
            [dict(v, id=k) for k, v in catalog.anchors.items()],
        ),
    ):
        for item in new:
            for existing in old:
                keys = ['id'] if item['id'] == existing['id'] else []
                name = existing['name'] if kind == 'anchor' else existing['name'].strip()
                if item['name'] == name:
                    keys.append('name')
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
    places, missing, error = _reservations(store, catalog)
    if error and conflict == 'skip':
        # 无法核实空缺标识是否被其他配置保留，跳过时不补回任何资产。
        result.skipped.extend(route.ref for route in incoming.all_routes())
        return result
    cross_type = _cross_type_conflicts(incoming, catalog)
    if conflict == 'overwrite':
        if cross_type:
            raise ValueError(next(iter(cross_type.values()))['reason'])
        _check_overwrite_allowed(_pack_impact(incoming, catalog, places, missing, error))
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
        used_names[r.name.strip()] = ('route', r.ref)
    chain_index = catalog.chain_index
    for c in chain_index:
        used_names[c['name'].strip()] = (
            'chain',
            BagelRouteRef('custom', c['id'], 'chain'),
        )
    pending = []
    reserved_routes = {r.route_id for r in missing if r.kind == 'route'} | {r.route_id for r in incoming.routes}
    for route in incoming.routes:
        original = route.ref
        if conflict == 'skip' and (original in cross_type or original in missing):
            # 跨类型重名或原段不可用时，没有可复用的同类引用。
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
            if match.name.strip() != route.name and used_names.get(match.name.strip()) == (
                'route',
                match.ref,
            ):
                del used_names[match.name.strip()]
        else:
            if match is not None or route.source == 'default' or original in missing or error:
                route.route_id = store._new_custom_id()
                while route.route_id in reserved_routes or route.route_id in existing:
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
    reserved_ids = {c['id'] for c in chain_index} | {r.route_id for r in missing if r.kind == 'chain'}
    for chain in incoming.chains:
        key = chain['id']
        original = BagelRouteRef('custom', key, 'chain')
        segments = [BagelRouteRef.from_dict(item) for item in chain['segments']]
        if conflict == 'skip' and (
            original in cross_type or original in missing or any(ref not in result.id_map for ref in segments)
        ):
            result.skipped.append(original)
            continue
        chain_anchor_keys = set(chain['anchors'].values()) & set(incoming.anchors)
        match = _chain_by_id(chain_index, key) or _chain_by_name(
            chain_index, chain['name']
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
            if error:
                key = store._new_custom_id()
            elif key in reserved_ids:
                key = _new_name(key, reserved_ids | {c['id'] for c in incoming.chains})
            if chain['name'] in used_names:
                chain['name'] = _new_name(
                    chain['name'], set(used_names), ROUTE_NAME_LIMIT
                )
            overwrite = False
        else:
            if match is not None:
                key = match['id']
                match = chains[key]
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
                if match['name'].strip() != chain['name'] and used_names.get(
                    match['name'].strip()
                ) == ('chain', BagelRouteRef('custom', match['id'], 'chain')):
                    del used_names[match['name'].strip()]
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
        reserved_ids.add(key)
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
