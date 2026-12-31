"""浏览器路线编辑操作。所有多段更新均通过存储层一次提交。"""

from uuid import uuid4

from ..defs import MAPS
from .route_chains import chain_routes
from .route_model import (
    ROUTE_NAME_LIMIT,
    BagelRoute,
    BagelRoutePoint,
    BagelRouteRef,
    room_anchor_id,
)
from .route_store import BagelRouteCatalog, BagelRouteStore, serialized


def _anchor(
    catalog: BagelRouteCatalog, name: str, map_id: str, point: BagelRoutePoint
) -> str:
    key = f'anchor:{uuid4().hex}'
    catalog.anchors[key] = {
        'name': name,
        'map_id': map_id,
        'x': point.x,
        'y': point.y,
        'layer': point.layer,
    }
    return key


def _chain_ref(chain: dict) -> BagelRouteRef:
    return BagelRouteRef('custom', chain['id'], 'chain')


def _find_chain(catalog: BagelRouteCatalog, ref: BagelRouteRef) -> dict:
    for chain in catalog.chains:
        if _chain_ref(chain) == ref:
            return chain
    raise ValueError('多段路线不存在')


def _name(catalog: BagelRouteCatalog, base: str) -> str:
    used = {route.name for route in catalog.routes} | {
        c['name'] for c in catalog.chains
    }
    for index in range(1, len(used) + 2):
        suffix = f' · {index}'
        name = base[: ROUTE_NAME_LIMIT - len(suffix)] + suffix
        if name not in used:
            return name
    raise ValueError('名称重复')


@serialized
def create_route(store: BagelRouteStore, args: dict) -> dict:
    catalog = store.load_assets()
    name = store._unique_name_check(catalog, args['name'])
    role, map_id = args['role'], args['map_id']
    if role not in ('standalone', 'segment', 'room', 'entry') or map_id not in MAPS:
        raise ValueError('路线类型或地图无效')
    mode = args.get('mode', 'keycard' if role in ('room', 'entry') else 'run')
    if mode not in ('run', 'keycard'):
        raise ValueError('模式无效')
    if role == 'standalone' and mode == 'keycard':
        role = 'entry'
    spawn_id = args.get('spawn_id')
    spawn = catalog.spawn(spawn_id)
    if spawn_id and (not spawn or spawn.map_id != map_id):
        raise ValueError('出生点与地图不匹配')
    start = f'spawn:{spawn_id}' if spawn else args.get('start_anchor')
    end = args.get('end_anchor')
    for key in (args.get('start_anchor'), end):
        if key and (
            key not in catalog.anchors or catalog.anchors[key]['map_id'] != map_id
        ):
            raise ValueError('请选择本图已有锚点')
    if spawn and args.get('start_anchor'):
        raise ValueError('起点只能选一个')
    origin = spawn
    if role in ('room', 'entry'):
        room = catalog.room(args.get('room_id'))
        if not room or room.map_id != map_id or mode != 'keycard':
            raise ValueError('请选择本图支持的房间')
        if role == 'room':
            start = room_anchor_id(room.room_id)
            origin = room
        else:
            end = room_anchor_id(room.room_id)
    initial = (
        [BagelRoutePoint(origin.x, origin.y, origin.layer, 'beacon').to_editor()]
        if origin
        else []
    )
    if start in catalog.anchors:
        anchor = catalog.anchors[start]
        initial = [
            BagelRoutePoint(
                anchor['x'], anchor['y'], anchor['layer'], 'beacon'
            ).to_editor()
        ]
    if 'points' not in args:
        return {
            'draft': True,
            'points': initial,
            'role': role,
            'map_id': map_id,
            'mode': mode,
        }
    raw = args['points']
    if not isinstance(raw, list) or not raw or (role == 'segment' and len(raw) < 2):
        raise ValueError('请先落点，共用路段至少需要两个点')
    points = [BagelRoutePoint.from_dict(item) for item in raw]
    if not start:
        start = _anchor(catalog, name, map_id, points[0])
    if role == 'segment' and not end:
        end = _anchor(catalog, name, map_id, points[-1])
    route = BagelRoute(
        store._new_custom_id(),
        name,
        role=role,
        map_id=map_id,
        mode=mode,
        anchors={'start': start, 'end': end},
        points=points,
    )
    store.save_chains(catalog.anchors, catalog.chains, [route])
    return {'draft': False, 'ref': route.ref.to_dict()}


@serialized
def affected_routes(store: BagelRouteStore, ref: BagelRouteRef) -> list[dict]:
    catalog = store.load_assets()
    if catalog.unresolved_dependencies:
        raise ValueError('无法核实流程链关联，无法保存路线')
    route = catalog.resolve(ref)
    if not route:
        raise ValueError('路线不存在')
    keys = set(route.anchors.values()) & catalog.anchors.keys()
    linked = {
        r.ref
        for r in catalog.routes
        if r.ref == ref or keys.intersection(r.anchors.values())
    }
    result = []
    for chain_ref, deps in catalog.chain_dependencies.items():
        if linked & deps.segments or keys & deps.anchors:
            result.append(
                {
                    'name': deps.name,
                    'ref': chain_ref.to_dict(),
                    'direct': ref in deps.segments,
                }
            )
    result.extend(
        {'name': r.name, 'ref': r.ref.to_dict()}
        for r in catalog.routes
        if r.ref in linked and r.ref != ref and r.source == 'custom'
    )
    return result


def _interval(catalog: BagelRouteCatalog, ref: BagelRouteRef, start: int, end: int):
    if type(start) is not int or type(end) is not int or not 0 <= start < end:
        raise ValueError('截取至少需要两个点')
    if ref.kind == 'chain':
        chain = _find_chain(catalog, ref)
        parts = chain_routes(chain, {r.ref: r for r in catalog.routes})
    else:
        route = catalog.route(ref)
        if not route:
            raise ValueError('路线不存在')
        parts = [route]
    offset = 0
    for index, part in enumerate(parts):
        if offset <= start and end < offset + len(part.points):
            if part.is_room_segment:
                raise ValueError('房卡室内路段不可截取')
            return index, part, start - offset, end - offset
        offset += len(part.points) - 1
    raise ValueError('所选区间越界或跨段')


@serialized
def extract_segment(
    store: BagelRouteStore,
    ref: BagelRouteRef,
    start_idx: int,
    end_idx: int,
    name: str,
    link: bool = False,
    chain_name: str | None = None,
) -> dict:
    if type(link) is not bool:
        raise ValueError('关联选项必须为布尔值')
    catalog = store.load_assets()
    name = store._unique_name_check(catalog, name)
    index, source, start, end = _interval(catalog, ref, start_idx, end_idx)
    last = len(source.points) - 1
    if link and source.role == 'segment' and start == 0 and end == last:
        raise ValueError('请缩小区间或另存副本')
    boundaries = {0: source.anchors['start'], last: source.anchors['end']}
    for pos in (start, end):
        if not boundaries.get(pos):
            boundaries[pos] = _anchor(catalog, name, source.map_id, source.points[pos])
    pending = []
    intervals = [(start, end)]
    if link and start:
        intervals.insert(0, (0, start))
    if link and end < last:
        intervals.append((end, last))
    for left, right in intervals:
        part = source.copy()
        part.route_id, part.source, part.role = (
            store._new_custom_id(),
            'custom',
            'segment',
        )
        part.name = name if left == start else _name(catalog, source.name)
        if left != start and part.name == name:
            part.name = _name(catalog, part.route_id)
        part.anchors = {'start': boundaries[left], 'end': boundaries[right]}
        part.points = part.points[left : right + 1]
        pending.append(part)
        catalog.routes.append(part)
    segment = next(part for part in pending if part.name == name)
    result = {'ref': segment.ref.to_dict(), 'chain': None}
    if link:
        refs = [part.ref.to_dict() for part in pending]
        if ref.kind == 'chain':
            chain = _find_chain(catalog, ref)
            chain['segments'][index : index + 1] = refs
            chain['anchors'] = {
                'start': catalog.route(
                    BagelRouteRef.from_dict(chain['segments'][0])
                ).anchors['start'],
                'end': catalog.route(
                    BagelRouteRef.from_dict(chain['segments'][-1])
                ).anchors['end'],
            }
        else:
            title = (
                store._unique_name_check(catalog, chain_name)
                if chain_name
                else _name(catalog, source.name)
            )
            chain = {
                'schema_version': 1,
                'id': store._new_custom_id(),
                'name': title,
                'map_id': source.map_id,
                'mode': source.mode,
                'anchors': {'start': boundaries[0], 'end': boundaries[last]},
                'segments': refs,
            }
            catalog.chains.append(chain)
        result['chain'] = _chain_ref(chain).to_dict()
    store.save_chains(catalog.anchors, catalog.chains, pending)
    return result


@serialized
def save_chain(store: BagelRouteStore, args: dict) -> dict:
    catalog = store.load_assets()
    refs = [BagelRouteRef.from_json(item) for item in args['segments']]
    parts = [catalog.resolve(ref) for ref in refs]
    if not parts or any(ref.kind != 'route' for ref in refs) or None in parts:
        raise ValueError('请选择有效路段')
    first = parts[0]
    if args.get('ref'):
        ref = BagelRouteRef.from_json(args['ref'])
        chain = _find_chain(catalog, ref)
        start = chain['anchors']['start'] or ''
        if start.startswith('spawn:') and start != first.anchors['start']:
            raise ValueError('不可移除携带出生点的首段')
        if chain['mode'] == 'keycard':
            old = catalog.resolve(ref)
            tag = old.chain_room.keycard if old.chain_room else old.keycard
            if tag and room_anchor_id(tag.room_id) not in (
                parts[-1].anchors['start'],
                parts[-1].anchors['end'],
            ):
                raise ValueError('不可变更已绑定的房间')
    else:
        chain = {
            'schema_version': 1,
            'id': store._new_custom_id(),
            'map_id': first.map_id,
            'mode': first.mode,
        }
        ref = _chain_ref(chain)
        catalog.chains.append(chain)
    chain.update(
        name=args['name'],
        segments=[r.to_dict() for r in refs],
        anchors={'start': first.anchors['start'], 'end': parts[-1].anchors['end']},
    )
    chain['name'] = store._unique_name_check(catalog, chain['name'], ignore=ref)
    store.save_chains(catalog.anchors, catalog.chains)
    return ref.to_dict()


@serialized
def detach_segment(
    store: BagelRouteStore, ref: BagelRouteRef, segment: BagelRouteRef
) -> dict:
    catalog = store.load_assets()
    chain = _find_chain(catalog, ref)
    parts = chain_routes(chain, {r.ref: r for r in catalog.routes})
    index = chain['segments'].index(segment.to_dict())
    route = parts[index]
    if route.role != 'segment':
        raise ValueError('请选择共用路段')
    # 复制自定义端点及使用这些接缝的相邻段，保留出生点和房间绑定。
    replacements = {}
    for key in set(route.anchors.values()) & catalog.anchors.keys():
        new_key = f'anchor:{uuid4().hex}'
        catalog.anchors[new_key] = catalog.anchors[key].copy()
        replacements[key] = new_key
    pending = []
    for pos, part in enumerate(parts):
        if pos != index and not replacements.keys() & set(part.anchors.values()):
            continue
        clone = part.copy()
        clone.route_id, clone.source = store._new_custom_id(), 'custom'
        clone.name = _name(catalog, part.name)
        clone.anchors = {side: replacements.get(key, key) for side, key in part.anchors.items()}
        catalog.routes.append(clone)
        pending.append(clone)
        chain['segments'][pos] = clone.ref.to_dict()
    chain['anchors'] = {side: replacements.get(key, key) for side, key in chain['anchors'].items()}
    store.save_chains(catalog.anchors, catalog.chains, pending)
    return chain['segments'][index]
