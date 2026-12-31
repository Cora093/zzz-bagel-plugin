"""链路线启用和预设服务使用真实存储，所有数据隔离在测试目录。"""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from bagel.config import BagelConfig
from bagel.route import route_store
from bagel.route.route_model import BagelRouteRef
from bagel.route.route_presets import PRIVATE_KEYS, BagelPresetManager, preset_hash
from bagel.route.route_stats import _spawn_routes
from bagel.route.route_store import BagelRouteConfigError, BagelRouteStore
from bagel.route.route_walker import BagelRouteWalker

from .test_route_v3 import make_chain


@pytest.fixture
def store(empty_work_dir, route_yaml):
    return BagelRouteStore(None, empty_work_dir / 'data')


@pytest.mark.parametrize(
    'left,right,expected',
    [
        ('beacon', 'door', 'door'),
        ('box', 'beacon', 'box'),
        ('door', 'door', 'door'),
    ],
)
def test_run_chain_reload(store, left, right, expected):
    anchors, chain, first, last = make_chain(store)
    first.points[-1] = replace(first.points[-1], kind=left)
    last.points[0] = replace(last.points[0], kind=right)
    store.save_chains(anchors, [chain], [first, last])
    ref = BagelRouteRef('custom', chain['id'], 'chain')
    before = store.load_catalog().active.copy()
    store.set_active_route(first.spawn_id, ref)
    reloaded = BagelRouteStore(None, store.data_dir)
    catalog = reloaded.load_catalog()
    before[first.spawn_id] = ref
    assert catalog.active == before
    assert (
        yaml.safe_load(store.settings_path.read_bytes())['active_routes'][
            first.spawn_id
        ]
        == ref.to_dict()
    )
    assert catalog.validate_run_selection(first.map_id) > 0
    for route in [
        catalog.route(ref),
        reloaded.active_route(first.spawn_id),
        reloaded.trial_route(ref),
    ]:
        assert route.ref == ref and route.mode == 'run' and route.map_id == first.map_id
        assert [point.kind for point in route.points] == ['beacon', expected, 'beacon']
    with pytest.raises(BagelRouteConfigError):
        store.set_active_route('blackwater_maintenance_d23', ref)


def test_conflicting_actions(store):
    anchors, chain, first, last = make_chain(store)
    first.points[-1] = replace(first.points[-1], kind='door')
    last.points[0] = replace(last.points[0], kind='box')
    with pytest.raises(ValueError, match='动作冲突'):
        store.save_chains(anchors, [chain], [first, last])
    assert store.load_route(first.ref).points[-1].kind == 'beacon'


def card_chain(store):
    catalog = store.load_catalog()
    room = catalog.rooms[0]
    selection = catalog.keycard_selection(room.room_id)
    spawn, entry = next(iter(selection.entries.items()))
    chain = {
        'id': 'card_chain',
        'name': '开卡链',
        'schema_version': 1,
        'map_id': room.map_id,
        'mode': 'keycard',
        'anchors': {'start': f'spawn:{spawn}', 'end': None},
        'segments': [entry.to_dict(), selection.room.to_dict()],
    }
    store.save_chains({}, [chain])
    return room, spawn, BagelRouteRef('custom', chain['id'], 'chain')


def test_card_chain_reload(store):
    room, spawn, ref = card_chain(store)
    for slot in store.load_catalog().keycard_selection(room.room_id).entries:
        store.set_keycard_route(room.room_id, slot, None)
    store.set_keycard_route(room.room_id, None, None)
    store.set_keycard_route(room.room_id, spawn, ref)
    reloaded = BagelRouteStore(None, store.data_dir)
    catalog = reloaded.load_catalog()
    assert catalog.keycard_problem(room.room_id) is None
    assert catalog.has_active_keycard(room.map_id)
    assert catalog.keycard_selection(room.room_id).entries[spawn] == ref
    picked_room, route = reloaded.pick_keycard_route(spawn, [room.room_id])
    assert picked_room == room.room_id and route.ref == ref
    assert route.mode == 'keycard' and route.map_id == room.map_id
    assert sum(p.kind == 'keycard_door' for p in route.points) == 1
    assert reloaded.trial_route(ref).points == route.points
    with pytest.raises(BagelRouteConfigError):
        store.set_active_route(spawn, ref)
    with pytest.raises(BagelRouteConfigError):
        store.set_keycard_route(catalog.rooms[1].room_id, spawn, ref)


@pytest.fixture
def manager(store):
    room, _, card = card_chain(store)
    catalog = store.load_catalog()
    anchors, chain, first, last = make_chain(store)
    store.save_chains(anchors, catalog.chains + [chain], [first, last])
    config = BagelConfig(0, 'preset_test')
    config.mode = 'rally'
    config.map_name = '黑水基地'
    config.difficulty = '困难'
    config.auto_buy_keycard = False
    config.buy_keycard_limit = 41
    config.keycard_reserve = 4
    config.rally_map_modes = {'黑水基地': ['run']}
    config.keycard_rooms = [room.room_id]
    service = BagelPresetManager(config, store)
    defaults = {
        'blueprint_priority': True,
        'low_priority_mode': 'default',
        'skip_low_yield': True,
    }
    template = {
        'schema_version': 1,
        'origin': 'official',
        'scope': 'single_map',
        'version': '1.0.0',
        'id': 'test_chain',
        'name': '测试链',
        'mode': 'run',
        'map_id': chain['map_id'],
        'difficulty': '高危',
        'keycard_rooms': [],
        'strategy_defaults': defaults,
        'enabled_refs': [BagelRouteRef('custom', chain['id'], 'chain').to_dict()],
    }
    blackwater = dict(
        template,
        id='test_black',
        map_id='黑水基地',
        enabled_refs=[catalog.active_ref('blackwater_maintenance_d23').to_dict()],
    )
    card_preset = dict(
        template,
        id='test_card',
        name='测试开卡',
        map_id=room.map_id,
        mode='keycard',
        keycard_rooms=[room.room_id],
        enabled_refs=[card.to_dict()],
        strategy_defaults=dict(defaults, auto_buy_keycard=True),
    )
    safe = dict(
        card_preset,
        id='test_safe',
        strategy_defaults=dict(defaults, auto_buy_keycard=False),
    )
    service.presets.install([template, blackwater, card_preset, safe])
    return service


@pytest.mark.parametrize(
    'preset_id', ['test_chain', 'test_black', 'test_card', 'test_safe']
)
def test_apply_reload_modify_reset(manager, preset_id):
    store, config = manager.store, manager.config
    before = manager.snapshot()
    item = next(p for p in manager.presets.load()['presets'] if p['id'] == preset_id)
    assert item['base_preset_hash'] == preset_hash(item)
    manager.apply(preset_id, confirm_auto_buy=True)
    assert not manager.is_preset_modified()
    assert not BagelPresetManager(
        BagelConfig(0, 'preset_test'), store
    ).is_preset_modified()
    if preset_id == 'test_chain':
        store.set_active_route(
            'janus_video_store', BagelRouteRef('default', '录像店-默认')
        )
        assert manager.is_preset_modified()
        manager.reset()
        assert store.load_catalog().active_ref('janus_video_store').kind == 'chain'
    for key, value in [
        ('difficulty', '困难'),
        ('low_priority_mode', 'custom'),
        ('blueprint_priority', False),
        ('skip_low_yield', False),
        ('mode', 'rally'),
    ]:
        setattr(config, key, value)
        assert manager.is_preset_modified(), key
        manager.reset(confirm_auto_buy=True)
        assert not manager.is_preset_modified()
    manager.apply(None)
    assert manager.snapshot() == before


def test_cross_map_and_removed_preset(manager):
    config, store = manager.config, manager.store
    config.mode = 'run'
    config.auto_buy_keycard = True
    store.set_active_route('janus_video_store', None)
    store.set_active_route('blackwater_maintenance_d23', None)
    before = manager.snapshot()
    private = {k: deepcopy(config.get(k, None)) for k in PRIVATE_KEYS}
    assert len(private) == 18
    for name in ['test_chain', 'test_black', 'test_safe']:
        manager.apply(name)
        assert not config.auto_buy_keycard
        assert private == {k: config.get(k, None) for k in PRIVATE_KEYS}
        assert manager.presets.load()['free_mode_snapshot'] == before
    data = manager.presets.load()
    data['presets'] = []
    route_store.write_yaml(manager.presets.path, data)
    prompt = manager.apply(None)
    assert prompt.requires_confirmation and prompt.buy_keycard_limit == 41
    assert prompt.preset_name == '自由配置' and not config.auto_buy_keycard
    manager.apply(None, confirm_auto_buy=True)
    assert manager.snapshot() == before
    assert private == {k: config.get(k, None) for k in PRIVATE_KEYS}


def files(manager):
    paths = [
        Path(manager.config.file_path),
        manager.store.settings_path,
        manager.presets.path,
    ]
    return {p: p.read_bytes() if p.exists() else None for p in paths}


def test_confirmation_and_keep_off(manager):
    before = files(manager)
    result = manager.apply('test_card', confirm_auto_buy=1)
    assert result.requires_confirmation and result.preset_name == '测试开卡'
    assert '41' in result.message and result.buy_keycard_limit == 41
    assert files(manager) == before
    manager.apply('test_card', keep_auto_buy_off=True)
    assert manager.config.mode == 'keycard' and not manager.config.auto_buy_keycard
    assert manager.reset().requires_confirmation
    manager.reset(confirm_auto_buy=True)
    assert manager.config.auto_buy_keycard and not manager.is_preset_modified()


@pytest.mark.parametrize('index', [0, 1, 2])
def test_failure_rolls_back_all_files(manager, monkeypatch, index):
    before = files(manager)
    snapshot = manager.snapshot()
    write = route_store._atomic_write

    def fail(path, *args):
        write(path, *args)
        if path == list(before)[index]:
            raise OSError('模拟写后失败')

    monkeypatch.setattr(route_store, '_atomic_write', fail)
    with pytest.raises(OSError, match='模拟写后失败'):
        manager.apply('test_chain')
    assert files(manager) == before
    assert manager.snapshot() == snapshot
    assert (
        BagelPresetManager(BagelConfig(0, 'preset_test'), manager.store).snapshot()
        == snapshot
    )


@pytest.mark.parametrize('preset_id', ['test_chain', 'test_card'])
def test_walker_and_stats_resolve_same_chain(manager, preset_id):
    target = manager.apply(preset_id, confirm_auto_buy=True).settings
    ref = BagelRouteRef.from_dict(target['enabled_refs'][0])
    catalog = manager.store.load_catalog()
    route = catalog.resolve(ref)
    walker = Mock(
        store=manager.store,
        trial_route=None,
        rally_map_modes=None,
        keycard_rooms=target['keycard_rooms'] or None,
    )
    BagelRouteWalker._start_route_at(walker, catalog.spawn(route.spawn_id))
    walker._enter_point.assert_called_once_with(0, 0)
    assert walker.routes[0].ref == ref
    assert walker.routes[0].points == route.points
    assert [r.ref for r in _spawn_routes(catalog, route.spawn_id, route.mode)] == [ref]


def test_inherited_difficulty_persists(manager):
    item = manager.presets.load()['presets'][0]
    manager.presets.install([dict(item, difficulty=None)])
    manager.apply(item['id'])
    assert not manager.is_preset_modified()
    manager.config.difficulty = '高危'
    reloaded = BagelPresetManager(BagelConfig(0, 'preset_test'), manager.store)
    assert reloaded.is_preset_modified()
    reloaded.reset()
    assert reloaded.config.difficulty == '困难'
    assert not reloaded.is_preset_modified()


def test_legacy_card_slots_and_chain_restore(manager):
    catalog = manager.store.load_catalog()
    room = catalog.rooms[0]
    selection = catalog.keycard_selection(room.room_id)
    spawn, entry = next(iter(selection.entries.items()))
    manager.store.set_active_route(
        'janus_video_store', BagelRouteRef('custom', 'chain', 'chain')
    )
    before = manager.snapshot()
    item = manager.presets.load()['presets'][-1]
    manager.presets.install(
        [dict(item, enabled_refs=[entry.to_dict(), selection.room.to_dict()])]
    )
    manager.apply(item['id'])
    assert not manager.is_preset_modified()
    assert (
        manager.store.keycard_route(room.room_id, spawn).points
        == catalog.keycard_route(room.room_id, spawn).points
    )
    manager.apply(None)
    assert manager.snapshot() == before


def test_invalid_difficulty_and_deleted_chain_do_not_write(manager):
    item = manager.presets.load()['presets'][1]
    manager.presets.install([dict(item, difficulty='常规')])
    before = files(manager)
    with pytest.raises(ValueError, match='难度'):
        manager.apply(item['id'])
    assert files(manager) == before
    catalog = manager.store.load_catalog()
    chain = dict(
        item,
        map_id='雅努斯幻境',
        enabled_refs=[BagelRouteRef('custom', 'chain', 'chain').to_dict()],
    )
    manager.presets.install([chain])
    free = manager.snapshot()
    manager.apply(item['id'])
    manager.store.save_chains(catalog.anchors, [])
    assert manager.is_preset_modified()
    manager.apply(None)
    assert manager.snapshot() == free


def test_first_confirmation_does_not_initialize_route_settings(manager):
    manager.store.settings_path.unlink()
    before = files(manager)
    assert manager.apply('test_card').requires_confirmation
    assert files(manager) == before


def test_restore_can_keep_auto_buy_off(manager):
    manager.config.auto_buy_keycard = True
    free = manager.snapshot()
    manager.apply('test_safe')
    before = files(manager)
    assert manager.apply(None).requires_confirmation
    assert files(manager) == before
    manager.apply(None, keep_auto_buy_off=True)
    free['strategy_defaults']['auto_buy_keycard'] = False
    assert manager.snapshot() == free
    assert manager.presets.load()['active_preset_id'] is None
