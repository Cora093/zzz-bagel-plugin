"""路线编辑、快捷配置和独立试跑的联动回归。"""

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from threading import Event
from unittest.mock import Mock

import pytest

from bagel.config import BagelConfig
from bagel.defs import MAPS
from bagel.gui.trial_session import TrialSession
from bagel.route import route_edit, route_pack
from bagel.route.map_markers import map_markers
from bagel.route.route_model import BagelRouteRef
from bagel.route.route_presets import PRIVATE_KEYS, BagelPresetManager
from bagel.route.route_schema import digest
from bagel.route.route_store import BagelRouteConfigError, BagelRouteStore
from bagel.route.route_walker import BagelRouteWalker


@pytest.fixture
def store(empty_work_dir, route_yaml):
    return BagelRouteStore(None, empty_work_dir / 'data')


def test_reference_points(store):
    rows = []
    for name in MAPS:
        data = map_markers(store, name)
        assert len(data['spawns']) == 18
        assert (
            len(data['markers'])
            == {'雅努斯幻境': 264, '黑水基地': 327, '城郊幻境': 212}[name]
        )
        high, other = data['groups']
        assert len(other['kinds']) == 5
        assert data['default_kinds'] == [item['id'] for item in high['kinds']]
        assert len(data['default_kinds']) == 7
        assert [item['id'] for item in high['kinds'] if item['blackwater_only']] == [
            'data_chassis',
            'server_rack',
            'workstation',
        ]
        rows.extend(data['markers'])
    assert len(rows) == 803
    assert all(row.keys() == {'layer', 'kind', 'status', 'x', 'y'} for row in rows)
    assert sum(row['kind'] in data['default_kinds'] for row in rows) == 464
    assert Counter(row['status'] for row in rows) == {'normal': 601, 'rotating': 202}
    assert Counter(
        row['layer'].split('_')[0]
        for row in rows
        if row['layer'].startswith('黑水基地/')
    ) == {'黑水基地/Layer01': 144, '黑水基地/Layer02': 152, '黑水基地/Layer03': 31}
    with pytest.raises(ValueError):
        map_markers(store, '../')


def test_official_presets(store):
    config = BagelConfig(0, 'official')
    config.mode = 'rally'
    config.buy_keycard_limit = 17
    config.keycard_reserve = 3
    config.rally_map_modes = {'黑水基地': ['run']}
    manager = BagelPresetManager(config, store)
    before = manager.snapshot()
    private = {k: deepcopy(config.data.get(k)) for k in PRIVATE_KEYS}
    free, *official = manager.choices()['presets']
    assert free == {'id': None, 'name': '自由配置（我的自定义）'}
    assert [len(p['enabled_refs']) for p in official] == [3, 3, 4, 13, 13]
    for preset in official:
        result = manager.apply(preset['id'])
        if preset == official[-1]:
            assert result.requires_confirmation and result.buy_keycard_limit == 17
            assert manager.choices()['active_preset_id'] == official[-2]['id']
            manager.apply(preset['id'], keep_auto_buy_off=True)
            assert not config.auto_buy_keycard and manager.is_preset_modified()
            manager.reset(confirm_auto_buy=True)
            assert config.auto_buy_keycard
        assert not manager.is_preset_modified()
        selected = [r for r in manager.route_summary() if r['active']]
        assert len(selected) == len(preset['enabled_refs'])
        ref = BagelRouteRef.from_dict(selected[0]['ref'])
        manager.set_enabled(ref, False)
        assert manager.is_preset_modified()
        manager.set_enabled(ref, True)
        assert not manager.is_preset_modified()
        assert {k: config.data.get(k) for k in PRIVATE_KEYS} == private
    manager.apply(official[0]['id'])
    assert not config.auto_buy_keycard
    manager.apply(None)
    assert manager.snapshot() == before


def test_draft_and_room(store):
    args = {'name': '自由起点', 'map_id': '雅努斯幻境', 'role': 'standalone'}
    assert route_edit.create_route(store, args)['points'] == []
    assert not store.custom_dir.exists()
    with pytest.raises(ValueError):
        route_edit.create_route(store, dict(args, points=[]))
    route = store.load_route(BagelRouteRef('default', '录像店-默认'))
    points = [p.to_editor() for p in route.points[1:4]]
    ref = route_edit.create_route(store, dict(args, points=points))['ref']
    assert not store.trial_route(BagelRouteRef.from_dict(ref)).spawn_id
    room = store.load_rooms()[0]
    args = {
        'role': 'room',
        'map_id': room.map_id,
        'room_id': room.room_id,
        'name': '室内副本',
    }
    with pytest.raises(ValueError, match='房卡门'):
        route_edit.create_route(
            store, dict(args, points=route_edit.create_route(store, args)['points'])
        )
    indoor = store.load_route(BagelRouteRef('default', room.initial_room_route))
    ref = route_edit.create_route(
        store, dict(args, points=[p.to_editor() for p in indoor.points])
    )['ref']
    with pytest.raises(ValueError, match='室内'):
        route_edit.extract_segment(store, BagelRouteRef.from_dict(ref), 0, 1, '无效')


def test_extract_pack_detach(store):
    source = store.load_route(BagelRouteRef('default', '录像店-默认'))
    raw = store._route_path(source.ref).read_bytes()
    result = route_edit.extract_segment(store, source.ref, 1, 3, '可复用', True)
    chain = BagelRouteRef.from_dict(result['chain'])
    segment = BagelRouteRef.from_dict(result['ref'])
    assert store.trial_route(segment).points == source.points[1:4]
    assert store.load_route(chain).points == source.points
    assert store._route_path(source.ref).read_bytes() == raw
    assert route_edit.affected_routes(store, segment)[0]['direct']
    definition = store.load_assets().chains[0]
    with pytest.raises(ValueError, match='首段'):
        route_edit.save_chain(
            store,
            dict(definition, ref=chain.to_dict(), segments=definition['segments'][1:]),
        )
    with pytest.raises(ValueError, match='跨段'):
        route_edit.extract_segment(store, chain, 0, 2, '跨段')
    with pytest.raises(BagelRouteConfigError, match='引用'):
        store.delete_custom_route(segment.route_id)
    raw_pack = route_pack.export_pack(
        store, [chain], name='样例', pack_id='pack', author='测试', summary='三段'
    )
    data = route_pack.preview_pack(store, raw_pack)
    assert data['meta']['author'] == '测试'
    assert {c['kind'] for c in data['conflicts']} == {'route', 'anchor', 'chain'}
    pack = json.loads(raw_pack)
    pack['payload']['routes'][0]['points'][-1]['kind'] = 'keycard_door'
    pack['hash'] = digest(pack['payload'])
    with pytest.raises(ValueError):
        route_pack.validate_pack(store, json.dumps(pack))
    route_edit.detach_segment(store, chain, segment)
    store.delete_custom_route(segment.route_id)
    assert store.load_route(chain).points == source.points


def test_new_segments_share_one_endpoint(store):
    route = store.load_route(BagelRouteRef('default', '录像店-默认'))
    points = [p.to_editor() for p in route.points[:5]]
    points[2]['kind'] = 'beacon'
    args = {
        'role': 'segment',
        'name': '出生段',
        'spawn_id': route.spawn_id,
        'map_id': route.map_id,
        'points': points[:3],
    }
    first = route_edit.create_route(store, args)['ref']
    start = store.load_route(BagelRouteRef.from_dict(first)).anchors['end']
    args = {
        'role': 'segment',
        'name': '后半段',
        'start_anchor': start,
        'map_id': route.map_id,
        'points': points[2:],
    }
    second = route_edit.create_route(store, args)['ref']
    chain = route_edit.save_chain(store, {'name': '两段', 'segments': [first, second]})
    ref = BagelRouteRef.from_dict(chain)
    store.set_active_route(route.spawn_id, ref)
    assert len(store.active_route(route.spawn_id).points) == 5
    part = store.load_route(BagelRouteRef.from_dict(second))
    part.points[0] = replace(part.points[0], x=part.points[0].x + 2)
    store.save_custom_route(part.route_id, part.points)
    assert store.load_route(BagelRouteRef.from_dict(first)).points[-1] == part.points[0]
    assert store.load_route(ref).points[2] == part.points[0]


def test_extract_to_room_boundary(store):
    room = store.load_rooms()[0]
    entry = store.load_route(
        BagelRouteRef('default', next(iter(room.initial_entry_routes.values())))
    )
    result = route_edit.extract_segment(
        store, entry.ref, 1, len(entry.points) - 1, '门前', True
    )
    ref = BagelRouteRef.from_dict(result['chain'])
    assert store.load_route(ref).points == entry.points
    assert store.trial_route(ref).points == store.trial_route(entry.ref).points
    raw = route_pack.export_pack(store, [ref], pack_id='entry', name='到门前')
    assert route_pack.validate_pack(store, raw).resolve(ref).is_entry_segment


def test_trial_confirmation_is_single_use():
    signal = Event()

    def publish(event, data):
        if event == 'trial_status' and data['pending']:
            signal.set()

    trial = TrialSession(publish, {})
    with ThreadPoolExecutor() as pool:
        first = pool.submit(trial.request, 'card_reader', lambda: False)
        assert signal.wait(2)
        token = trial.snapshot()['pending']['request_id']
        trial.confirm(trial.run_id, token, True)
        assert first.result(2)
        signal.clear()
        second = pool.submit(trial.request, 'door', lambda: False)
        assert signal.wait(2)
        with pytest.raises(ValueError):
            trial.confirm(trial.run_id, token, True)
        trial.confirm(trial.run_id, trial.snapshot()['pending']['request_id'], False)
        assert not second.result(2)
        assert not trial.request('door', lambda: False)
        assert trial.snapshot()['phase'] == 'cancelled'


def test_blocking_door_cannot_bypass_cancellation():
    walker = object.__new__(BagelRouteWalker)
    walker.trial_route = Mock()
    walker.cursor = walker.blocked_door_taps = 0
    walker.confirm_action = Mock(return_value=False)
    walker.input_worker = Mock()
    walker._prompts = Mock()
    walker._prompts.return_value.rows = [Mock(kind='door')]
    walker._prompts.return_value.step_toward.return_value = 0
    walker._release_forward = Mock()
    walker._route_time = Mock(return_value=1)
    walker.select_since = None
    walker._try_pickup = Mock(return_value=None)
    walker._prompt_lost_before_press = Mock(return_value=None)
    walker._ready = Mock(return_value=True)
    walker.round_fail = Mock(return_value='取消')
    assert walker._open_blocking_door() == '取消'
    walker.confirm_action.assert_called_once_with('door')
    walker.input_worker.tap_interact.assert_not_called()
