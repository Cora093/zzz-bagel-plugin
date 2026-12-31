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

from .test_route_runtime import card_chain
from .test_route_v3 import make_chain


@pytest.fixture
def store(empty_work_dir, route_yaml):
    return BagelRouteStore(None, empty_work_dir / 'data')


def test_reference_points(store, map_layers):
    layers = {layer.name: layer for layer in map_layers}
    rows = []
    for name in MAPS:
        data = map_markers(store, name)
        assert len(data['spawns']) == 18
        assert (
            len(data['markers'])
            == {'雅努斯幻境': 255, '黑水基地': 325, '城郊幻境': 186}[name]
        )
        positions = set()
        for point in data['markers']:
            layer = layers[point['layer']]
            assert layer.map_id == name
            left, top = layer.origin
            assert left <= point['x'] < left + layer.width
            assert top <= point['y'] < top + layer.height
            positions.add((point['layer'], point['x'], point['y']))
        assert len(positions) == len(data['markers'])
        high, other = data['groups']
        assert [item['id'] for item in other['kinds']] == ['trash', 'medical', 'luggage', 'crates']
        assert other['kinds'][-1]['name'] == '普通箱柜'
        assert sum(row['kind'] == 'crates' for row in data['markers']) == {
            '城郊幻境': 70, '雅努斯幻境': 78, '黑水基地': 68,
        }[name]
        assert data['default_kinds'] == [item['id'] for item in high['kinds']]
        assert len(data['default_kinds']) == 7
        assert sum(row['kind'] in data['default_kinds'] for row in data['markers']) == {
            '雅努斯幻境': 135, '黑水基地': 212, '城郊幻境': 86,
        }[name]
        assert Counter(row['status'] for row in data['markers']) == {
            '雅努斯幻境': {'normal': 166, 'rotating': 89},
            '黑水基地': {'normal': 234, 'rotating': 91},
            '城郊幻境': {'normal': 154, 'rotating': 32},
        }[name]
        allowed = set(data['default_kinds']) | {item['id'] for item in other['kinds']}
        assert all(row['kind'] in allowed for row in data['markers'])
        assert [item['id'] for item in high['kinds'] if item['blackwater_only']] == [
            'data_chassis',
            'server_rack',
            'workstation',
        ]
        rows.extend(data['markers'])
    assert len(rows) == 766
    assert all(row.keys() == {'layer', 'kind', 'status', 'x', 'y'} for row in rows)
    assert sum(row['kind'] in data['default_kinds'] for row in rows) == 433
    assert Counter(row['status'] for row in rows) == {'normal': 554, 'rotating': 212}
    assert Counter(
        row['layer'].split('_')[0]
        for row in rows
        if row['layer'].startswith('黑水基地/')
    ) == {'黑水基地/Layer01': 142, '黑水基地/Layer02': 152, '黑水基地/Layer03': 31}
    with pytest.raises(ValueError):
        map_markers(store, '../')


@pytest.mark.parametrize('marker', [{}, {'status': 'unknown'}, {'status': None}])
def test_invalid_marker_status(store, tmp_path, monkeypatch, marker):
    monkeypatch.setattr('bagel.route.map_markers.PLUGIN_DIR', tmp_path)
    path = tmp_path / 'data/map_markers/城郊幻境.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([marker]), encoding='utf-8')
    with pytest.raises(ValueError, match='status'):
        map_markers(store, '城郊幻境')


@pytest.mark.parametrize(
    ('update', 'message'),
    [
        ({'remove': 'y'}, '缺少'),
        ({'extra': 1}, '多出'),
        ({'kind': 'unknown'}, 'kind'),
        *[
            ({field: value}, field)
            for field in ('kind', 'status', 'layer')
            for value in ([], {}, 1, None)
        ],
        ({'x': True}, 'x'),
        ({'y': '10'}, 'y'),
        ({'x': 4001}, 'x'),
        ({'layer': '雅努斯幻境/Custom'}, 'layer'),
        ({'layer': '城郊幻境/未登记'}, 'layer'),
    ],
)
def test_invalid_marker_fields(store, tmp_path, monkeypatch, update, message):
    marker = {
        'kind': 'crates',
        'layer': '城郊幻境/04_1',
        'status': 'normal',
        'x': 561,
        'y': 479,
    }
    if 'remove' in update:
        marker.pop(update['remove'])
    else:
        marker.update(update)
    monkeypatch.setattr('bagel.route.map_markers.PLUGIN_DIR', tmp_path)
    path = tmp_path / 'data/map_markers/城郊幻境.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([marker]), encoding='utf-8')
    with pytest.raises(ValueError, match=message):
        map_markers(store, '城郊幻境')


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


@pytest.mark.parametrize('instance,group', [(1, 'alpha'), (0, 'beta')])
def test_profile_isolation_and_first_claim(store, instance, group):
    config = BagelConfig(0, 'alpha')
    config.mode = 'rally'
    a = BagelPresetManager(config, store)
    before = a.snapshot()
    a.apply('official_janus_run')
    saved = a.presets.load()
    selected = a.snapshot()
    # 模拟升级前只有两份全局状态文件的目录。
    (store.data_dir / 'route_owner.txt').unlink()
    a = BagelPresetManager(config, store)
    assert a.presets.load() == saved
    other = BagelConfig(instance, group)
    other.mode = 'run'
    b = BagelPresetManager(other, store)
    assert b.presets.path != a.presets.path
    assert b.choices()['active_preset_id'] is None
    assert b.presets.load()['free_mode_snapshot'] is None
    b.apply(None)
    assert other.mode == 'run'
    b.store.set_active_route('janus_video_store', None)
    b.apply(b.choices()['presets'][2]['id'])
    a = BagelPresetManager(BagelConfig(0, 'alpha'), b.store)
    assert a.snapshot() == selected and a.presets.load() == saved
    a.apply(None)
    assert a.snapshot() == before
    b.apply(None)
    assert b.store.load_catalog().active_ref('janus_video_store') is None


def test_snapshot_blocks_delete_and_recovers_missing_route(store, monkeypatch):
    route = store.copy_route(BagelRouteRef('default', '录像店-默认'), '保留副本')
    a, b = [BagelPresetManager(BagelConfig(i, group), store) for i, group in enumerate(['alpha', 'beta'])]
    for manager in (a, b):
        manager.config.mode = 'rally'
        manager.config.difficulty = '困难'
        manager.set_enabled(route.ref, True)
        before = manager.snapshot()
        manager.apply('official_janus_run')
    with pytest.raises(BagelRouteConfigError, match='alpha.*自由配置.*beta'):
        b.store.delete_custom_route(route.route_id)
    original = b.presets.path.read_bytes()
    store._route_path(route.ref).unlink()
    prompt = b.apply(None)
    assert prompt.requires_confirmation and prompt.invalid_refs == (route.ref,)
    with monkeypatch.context() as patch:
        patch.setattr(b.store, '_write_settings', Mock(side_effect=OSError('写入失败')))
        with pytest.raises(OSError, match='写入失败'):
            b.apply(None, ignore_invalid=True)
    assert b.presets.path.read_bytes() == original
    b.apply(None, ignore_invalid=True)
    before['enabled_refs'].remove(route.ref.to_dict())
    assert b.snapshot() == before
    assert b.store.load_catalog().active_ref(route.spawn_id) is None
    assert b.presets.load()['free_mode_snapshot'] is None
    assert a.presets.load()['free_mode_snapshot'] is not None


@pytest.mark.parametrize('theme', ['LIGHT', 'DARK'])
def test_settings_profile_buy_and_corrupt_presets(tmp_path, theme):
    import subprocess
    import sys

    # 独立事件循环，避免主题切换触发其他页面遗留的 Qt 回调。
    subprocess.run(
        [sys.executable, '-B', '-m', 'tests.tools.check_route_settings', str(tmp_path), theme],
        check=True, timeout=60,
    )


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


def test_detached_segment_has_independent_endpoints(store):
    _, _, first, last = make_chain(store)
    chain = BagelRouteRef('custom', 'chain', 'chain')
    ref = BagelRouteRef.from_dict(route_edit.detach_segment(store, chain, last.ref))
    clone = store.load_route(ref)
    assert set(clone.anchors.values()).isdisjoint(last.anchors.values())
    last.points = [replace(point, x=point.x + 4) for point in last.points]
    store.save_custom_route(last.route_id, last.points)
    assert store.load_route(ref).points == clone.points
    assert store.load_route(chain).points == [first.points[0], *clone.points]
    assert all(item['ref'] != chain.to_dict() for item in route_edit.affected_routes(store, last.ref))


def test_export_only_selected_dependencies(store):
    anchors, chain, first, last = make_chain(store)
    alternate = first.copy()
    alternate.route_id, alternate.name = 'custom_other', '另一起点'
    other = dict(chain, id='other', name='另一链', segments=[alternate.ref.to_dict(), last.ref.to_dict()])
    store.save_chains(anchors, [chain, other], [alternate])
    a, b = [BagelRouteRef('custom', name, 'chain') for name in ('chain', 'other')]
    for selected, routes, chains in [
        ([last.ref], [last], []),
        ([a], [first, last], [a]),
        ([b, last.ref], [alternate, last], [b]),
        ([a, b], [first, alternate, last], [a, b]),
        ([first.ref], [first], []),
    ]:
        raw = route_pack.export_pack(store, selected, name='分享', pack_id='pack')
        payload = json.loads(raw)['payload']
        assert sorted(r['id'] for r in payload['routes']) == sorted(r.route_id for r in routes)
        assert [c['id'] for c in payload['chains']] == [c.route_id for c in chains]
        assert {item['id'] for item in payload['anchors']} == {
            key for route in routes for key in route.anchors.values() if key in anchors
        }


def test_entry_pack_uses_selected_room_or_default(store):
    room = store.load_rooms()[0]
    entry = BagelRouteRef('default', next(iter(room.initial_entry_routes.values())))
    default = BagelRouteRef('default', room.initial_room_route)
    custom = store.copy_route(default, '室内副本')
    for selected in [custom.ref, None]:
        store.set_keycard_route(room.room_id, None, selected)
        original = store.settings_path.read_bytes()
        raw = route_pack.export_pack(store, [entry], name='进门', pack_id='card')
        payload = json.loads(raw)['payload']
        assert set(payload) == {'routes', 'chains', 'anchors'}
        assert sorted((r['role'], r['id']) for r in payload['routes']) == [
            ('entry', entry.route_id), ('room', (selected or default).route_id),
        ]
        assert store.settings_path.read_bytes() == original


def test_complete_card_chain_keeps_its_own_room(store):
    room, _, chain = card_chain(store)
    default = BagelRouteRef('default', room.initial_room_route)
    custom = store.copy_route(default, '另一室内段')
    store.set_keycard_route(room.room_id, None, custom.ref)
    raw = route_pack.export_pack(store, [chain], name='房卡链', pack_id='card')
    payload = json.loads(raw)['payload']
    assert len(payload['chains']) == 1 and len(payload['routes']) == 2
    assert [r['id'] for r in payload['routes'] if r['role'] == 'room'] == [default.route_id]


def test_late_heartbeat_and_queued_input(monkeypatch):
    from bagel.gui.route_test_thread import _TrialController

    now = 10.0
    monkeypatch.setattr('bagel.gui.trial_session.monotonic', lambda: now)
    trial = TrialSession(Mock(), {})
    controller = Mock()
    queued = _TrialController(controller, Mock(is_context_stop=False), trial).interact
    trial.heartbeat(trial.run_id)
    assert trial._deadline == 11.5
    queued()
    now = 11.5
    with pytest.raises(ValueError, match='失效'):
        trial.heartbeat(trial.run_id)
    queued()
    controller.interact.assert_called_once_with()
    queued(release=True)
    assert controller.interact.call_count == 2


def test_expired_pending_confirmation(monkeypatch):
    now = 0.0
    monkeypatch.setattr('bagel.gui.trial_session.monotonic', lambda: now)
    pending = Event()
    trial = TrialSession(lambda event, data: pending.set() if data.get('pending') else None, {})
    with ThreadPoolExecutor() as pool:
        waiting = pool.submit(trial.request, 'door', lambda: False)
        assert pending.wait(1)
        token = trial.snapshot()['pending']['request_id']
        now = 1.5
        with pytest.raises(ValueError, match='失效'):
            trial.confirm(trial.run_id, token, True)
        assert not waiting.result(1)
        assert not trial.can_input()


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


@pytest.mark.parametrize('allow', [True, False])
def test_trial_pending_interrupt(allow):
    from bagel.gui.route_test_thread import BagelRouteTestThread

    pending = Event()
    trial = TrialSession(lambda event, data: pending.set() if data.get('pending') else None, {})
    thread = Mock(session=trial, _stop_requested=Event())
    thread._state.is_context_stop = False
    thread._activate_game.return_value = True
    current = Event()
    current.set()
    with ThreadPoolExecutor() as pool:
        first = pool.submit(BagelRouteTestThread._confirm_action, thread, 'card_reader', current.is_set)
        assert pending.wait(1)
        old = trial.snapshot()['pending']['request_id']
        current.clear()
        with pytest.raises(ValueError, match='确认请求'):
            trial.confirm(trial.run_id, old, True)
        assert first.result(1) is None
        assert trial.snapshot()['pending'] is None
        assert not thread._stop_requested.is_set()
        thread._activate_game.assert_not_called()
        pending.clear()
        current.set()
        second = pool.submit(BagelRouteTestThread._confirm_action, thread, 'card_reader', current.is_set)
        assert pending.wait(1)
        with pytest.raises(ValueError, match='确认请求'):
            trial.confirm(trial.run_id, old, True)
        trial.confirm(trial.run_id, trial.snapshot()['pending']['request_id'], allow)
        assert second.result(1) is allow
        assert thread._activate_game.call_count == int(allow)
        assert thread._stop_requested.is_set() is not allow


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
