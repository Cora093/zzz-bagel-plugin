"""共享锚点、流程链及多段路线的联合校验。"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from graphlib import CycleError, TopologicalSorter
from math import hypot
from typing import TYPE_CHECKING

from ..defs import PLUGIN_DIR
from .route_model import (
    BagelRoute,
    BagelRoutePoint,
    BagelRouteRef,
    check_entry_segment,
    check_room_segment,
    check_route_map,
    check_route_start,
    map_id_of,
    room_anchor_id,
)
from .route_schema import check_anchors, check_id, coordinate, envelope, fields

if TYPE_CHECKING:
    from .route_store import BagelRouteCatalog


def registered_layers() -> set[str]:
    path = PLUGIN_DIR / 'assets/game_data/map_locator/layers.json'
    layers = json.loads(path.read_bytes())['layers']
    return {item['map_id'] + '/' + item['name'] for item in layers}


def system_anchors(catalog: BagelRouteCatalog) -> dict:
    return {
        **{f'spawn:{s.spawn_id}': s for s in catalog.spawns},
        **{room_anchor_id(r.room_id): r for r in catalog.rooms},
    }


def check_bindings(route: BagelRoute, system: dict, anchors: dict) -> None:
    for key in route.anchors.values():
        if key is None:
            continue
        if key in system:
            map_id = system[key].map_id
        elif key in anchors:
            map_id = anchors[key]['map_id']
        else:
            raise ValueError(f'锚点未登记：{key}')
        if route.map_id != map_id:
            raise ValueError(f'锚点 {key} 不在路线地图上')


def check_anchor(key: str, anchor: dict, layers: set[str]) -> None:
    check_id(key.removeprefix('anchor:'))
    fields(anchor, {'name', 'map_id', 'x', 'y', 'layer'}, {'note', 'extensions'})
    if not isinstance(anchor['name'], str) or not anchor['name'].strip():
        raise ValueError('缺少锚点名称')
    if not isinstance(anchor.get('note', ''), str) or not isinstance(
        anchor.get('extensions', {}), dict
    ):
        raise ValueError('锚点备注或扩展无效')
    coordinate(anchor['x'])
    coordinate(anchor['y'])
    if anchor['layer'] not in layers or map_id_of(anchor['layer']) != anchor['map_id']:
        raise ValueError('锚点分层未登记')


def check_route(
    route: BagelRoute, system: dict, anchors: dict, layers: set[str]
) -> None:
    check_bindings(route, system, anchors)
    problem = check_route_map(route, route.map_id)
    if route.spawn_id:
        problem = problem or check_route_start(route, system[route.anchors['start']])
    if route.is_room_segment:
        problem = problem or check_room_segment(route, system[route.anchors['start']])
    if route.is_entry_segment:
        problem = problem or check_entry_segment(route, system[route.anchors['end']])
    if problem:
        raise ValueError(problem)
    for point in route.points:
        dest = point.transfer.get('dest_layer')
        if point.kind == 'transfer':
            raise ValueError('尚不支持地铁传送')
        if point.layer not in layers or (
            dest and (dest not in layers or map_id_of(dest) != route.map_id)
        ):
            raise ValueError('路线分层未登记')
    for side, point in [('start', route.points[0]), ('end', route.points[-1])]:
        key = route.anchors[side]
        if key is None:
            continue
        if key in system:
            anchor = system[key]
            if (
                point.layer != anchor.layer
                or hypot(anchor.x - point.x, anchor.y - point.y) > anchor.radius
            ):
                raise ValueError(f'端点超出锚点半径：{key}')
        else:
            custom = anchors[key]
            if (point.x, point.y, point.layer) != (
                custom['x'],
                custom['y'],
                custom['layer'],
            ):
                raise ValueError(f'端点与锚点不一致：{key}')


def _chain_refs(chain: dict) -> list[BagelRouteRef]:
    envelope(chain, 1, {'map_id', 'mode', 'anchors', 'segments'})
    check_anchors(chain['anchors'])
    if not isinstance(chain['segments'], list) or not chain['segments']:
        raise ValueError('流程链没有路线')
    return [BagelRouteRef.from_dict(item) for item in chain['segments']]


@dataclass
class ChainDependencies:
    """只读目录保留的原始依赖，路段被隔离后仍可检查影响范围。"""

    name: str
    segments: set[BagelRouteRef]
    anchors: set[str]
    unresolved: bool = False


def index_chains(catalog: BagelRouteCatalog, chains: list[dict], routes: list[BagelRoute]) -> None:
    by_ref = {route.ref: route for route in routes}
    for chain in chains:
        if not isinstance(chain, dict):
            raise ValueError('流程链必须为对象')
        key = check_id(chain.get('id'))
        ref = BagelRouteRef('custom', key, 'chain')
        if ref in catalog.chain_dependencies:
            raise ValueError('流程链标识重复')
        name = chain.get('name')
        deps = ChainDependencies(name if isinstance(name, str) else key, set(), set())
        catalog.chain_dependencies[ref] = deps
        try:
            refs = _chain_refs(chain)
        except (ValueError, TypeError) as error:
            # 未知能力或引用格式不能证明依赖完整，保留可识别的名称和引用。
            deps.unresolved = True
            catalog.errors.append(f'流程链 {key}：{error}')
            catalog.unavailable_chains.append(chain)
            refs = []
            if isinstance(chain.get('segments'), list):
                for raw in chain['segments']:
                    try:
                        refs.append(BagelRouteRef.from_dict(raw))
                    except (ValueError, TypeError):
                        continue
        else:
            catalog.chains.append(chain)
        deps.segments.update(refs)
        deps.unresolved |= any(item.kind != 'route' for item in refs)
        if isinstance(chain.get('anchors'), dict):
            deps.anchors.update(k for k in chain['anchors'].values() if isinstance(k, str))
        for item in refs:
            if item in by_ref:
                deps.anchors.update(k for k in by_ref[item].anchors.values() if k)


def chain_routes(
    chain: dict, routes: dict[BagelRouteRef, BagelRoute]
) -> list[BagelRoute]:
    refs = _chain_refs(chain)
    if len(set(refs)) != len(refs) or any(
        ref.kind != 'route' or ref not in routes for ref in refs
    ):
        raise ValueError('流程链引用缺失、重复或嵌套')
    parts = [routes[ref] for ref in refs]
    if any((p.map_id, p.mode) != (chain['map_id'], chain['mode']) for p in parts):
        raise ValueError('流程链地图或模式不一致')
    if chain['anchors'] != {
        'start': parts[0].anchors['start'],
        'end': parts[-1].anchors['end'],
    }:
        raise ValueError('流程链端点不一致')
    rooms = [part for part in parts if part.is_room_segment]
    if len(rooms) > 1:
        raise ValueError('开房卡流程链只能包含一个房间段')
    if rooms and parts[-1] is not rooms[0]:
        raise ValueError('房卡室内路段必须放在最后')
    for left, right in zip(parts, parts[1:], strict=False):
        if not left.anchors['end'] or left.anchors['end'] != right.anchors['start']:
            raise ValueError('流程链接缝不连续')
        last, first = left.points[-1], right.points[0]
        if not right.is_room_segment and (last.layer, last.x, last.y) != (first.layer, first.x, first.y):
            raise ValueError('相邻路段端点坐标不一致')
    return parts


def _joined_points(parts: list[BagelRoute]) -> list[BagelRoutePoint]:
    """共用锚点仅保留一个点，若有交互则优先保留交互。"""
    points = list(parts[0].points)
    for part in parts[1:]:
        previous, first = points[-1], part.points[0]
        if previous.kind == 'beacon':
            points[-1] = first
        elif first.kind != 'beacon' and first.topology() != previous.topology():
            raise ValueError(f'流程链接缝动作冲突：{previous.kind} 和 {first.kind}')
        points.extend(part.points[1:])
    return points


def _check_cycles(routes: dict[BagelRouteRef, BagelRoute], errors: list[str] | None) -> None:
    edges = {}
    graph = TopologicalSorter()
    for ref, route in routes.items():
        start, end = route.anchors['start'], route.anchors['end']
        if start and end:
            edges[ref] = start, end
            graph.add(end, start)
    try:
        graph.prepare()
        return
    except CycleError as error:
        if errors is None:
            raise ValueError('锚点连接形成环路') from error

    # 仅当终点能回到起点时，这条边才在环上。保留接入环或从环引出的支路。
    outgoing = {}
    for start, end in edges.values():
        outgoing.setdefault(start, set()).add(end)
    for ref, (start, end) in edges.items():
        pending = [end]
        seen = set()
        while pending:
            node = pending.pop()
            if node == start:
                errors.append(f'{ref.route_id}：锚点连接形成环路')
                del routes[ref]
                break
            if node not in seen:
                seen.add(node)
                pending.extend(outgoing.get(node, ()))


def validate_graph(
    catalog: BagelRouteCatalog, *, include_all: bool = False, isolate: bool = False
) -> None:
    system, layers = system_anchors(catalog), registered_layers()
    for key, anchor in catalog.anchors.items():
        check_anchor(key, anchor, layers)
    routes = {r.ref: r for r in catalog.routes}
    required = {ref for chain in catalog.chains for ref in _chain_refs(chain)}
    for route in catalog.routes:
        start, end = route.anchors['start'], route.anchors['end']
        if (
            include_all
            or route.ref in required
            or route.role == 'segment'
            or start in catalog.anchors
            or end in catalog.anchors
        ):
            try:
                check_route(route, system, catalog.anchors, layers)
            except ValueError as error:
                if not isolate:
                    raise
                catalog.errors.append(f'{route.route_id}：{error}')
                del routes[route.ref]
                continue
    _check_cycles(routes, catalog.errors if isolate else None)
    ids = set()
    valid = []
    for chain in catalog.chains:
        if chain['id'] in ids:
            raise ValueError('流程链标识重复')
        ids.add(chain['id'])
        try:
            parts = chain_routes(chain, routes)
            _joined_points(parts)
        except ValueError as error:
            if not isolate:
                raise
            missing = [ref.route_id for ref in _chain_refs(chain) if ref not in routes]
            catalog.errors.append(f'流程链 {chain["id"]}：{error} {"、".join(missing)}'.rstrip())
            catalog.unavailable_chains.append(chain)
        else:
            valid.append(chain)
    if isolate:
        catalog.routes = list(routes.values())
        catalog.chains = valid


def sync_endpoints(catalog: BagelRouteCatalog, keys: set[str]) -> list[BagelRoute]:
    """只同步位置，保留各段的交互类型、备注及扩展。"""
    changed = []
    for route in catalog.routes:
        if route.source != 'custom':
            continue
        for side, index in [('start', 0), ('end', -1)]:
            key = route.anchors[side]
            if key in keys:
                anchor = catalog.anchors[key]
                route.points[index] = replace(
                    route.points[index],
                    x=anchor['x'],
                    y=anchor['y'],
                    layer=anchor['layer'],
                )
                if not changed or changed[-1] is not route:
                    changed.append(route)
    return changed


def join_chain(chain: dict, routes: list[BagelRoute]) -> BagelRoute:
    parts = chain_routes(chain, {r.ref: r for r in routes})
    route = BagelRoute(
        chain['id'],
        chain['name'],
        mode=chain['mode'],
        map_id=chain['map_id'],
        anchors=chain['anchors'].copy(),
        points=_joined_points(parts),
        meta=chain.get('meta', {}),
    )
    route.ref_kind = 'chain'
    if route.mode == 'keycard':
        route.chain_room = next((part for part in parts if part.is_room_segment), None)
        if route.chain_room is None and (route.anchors['end'] or '').startswith(
            'keycard_room:'
        ):
            route.role = 'entry'
    return route
