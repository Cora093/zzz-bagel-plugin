"""预设快照和纯路线包的安全边界。"""

import json
from copy import deepcopy

import pytest
import yaml

from bagel.config import BagelConfig
from bagel.route.route_model import BagelRouteRef
from bagel.route.route_pack import (
    MAX_PACK_BYTES,
    export_pack,
    import_pack,
    preview_pack,
    validate_pack,
)
from bagel.route.route_presets import PRIVATE_KEYS, BagelPresetManager, PresetStore
from bagel.route.route_schema import digest
from bagel.route.route_stats import route_version
from bagel.route.route_store import BagelRouteStore

from .test_route_v3 import make_chain


@pytest.fixture
def store(tmp_path):
    return BagelRouteStore(None, tmp_path)


def preset(store):
    room = store.load_rooms()[0]
    return {
        'schema_version': 1,
        'id': 'card',
        'name': '开卡',
        'version': '1.0.0',
        'origin': 'official',
        'scope': 'single_map',
        'map_id': room.map_id,
        'mode': 'keycard',
        'difficulty': None,
        'keycard_rooms': [room.room_id],
        'enabled_refs': [BagelRouteRef('default', room.initial_room_route).to_dict()],
        'strategy_defaults': {'auto_buy_keycard': True, 'skip_low_yield': True},
    }


def settings(config, store):
    catalog = store.load_catalog()
    return {
        'map_id': config.map_name,
        'mode': config.mode,
        'difficulty': config.difficulty,
        'keycard_rooms': config.keycard_rooms,
        'enabled_refs': [
            r.ref.to_dict() for r in catalog.routes if catalog.is_active(r)
        ],
        'strategy_defaults': {
            key: getattr(config, key)
            for key in (
                'blueprint_priority',
                'skip_low_yield',
                'low_priority_mode',
                'auto_buy_keycard',
            )
        },
    }


def run_preset(store, **changes):
    result = dict(
        preset(store),
        id='run',
        mode='run',
        keycard_rooms=[],
        enabled_refs=[],
        strategy_defaults={},
    )
    result.update(changes)
    return result


def test_recover_after_chain_deletion(store, empty_work_dir):
    anchors, chain, *_ = make_chain(store)
    manager = PresetStore(store)
    ref = BagelRouteRef('custom', chain['id'], 'chain')
    manager.install(
        [run_preset(store, map_id=chain['map_id'], enabled_refs=[ref.to_dict()])]
    )
    before = settings(BagelConfig(0, 'test'), store)
    selected = manager.apply('run', before).settings
    store.save_chains(anchors, [])
    assert PresetStore(store).apply(None, selected).settings == before
    assert manager.load()['active_preset_id'] is None
    with pytest.raises(ValueError, match='引用'):
        manager.apply('run', before)


def test_recover_after_preset_removal(store, empty_work_dir):
    manager = PresetStore(store)
    manager.install([preset(store)])
    before = settings(BagelConfig(0, 'removed'), store)
    selected = manager.apply('card', before, confirm_buy=False).settings
    data = manager.load()
    data['presets'] = []
    manager.path.write_text(yaml.safe_dump(data), encoding='utf-8')
    with manager.applying(None, selected) as result:
        assert result.settings == before
    assert manager.load()['active_preset_id'] is None


@pytest.mark.parametrize('difficulty', ['常规', None])
def test_blackwater_difficulty_before_write(store, empty_work_dir, difficulty):
    config = BagelConfig(0, 'test')
    config.map_name = '雅努斯幻境'
    config.difficulty = '常规'
    manager = PresetStore(store)
    manager.install([run_preset(store, map_id='黑水基地', difficulty=difficulty)])
    original = manager.path.read_bytes()
    with pytest.raises(ValueError, match='难度'):
        manager.apply('run', settings(config, store))
    assert manager.path.read_bytes() == original
    assert config.difficulty == '常规'


@pytest.mark.parametrize('number', ['NaN', 'Infinity', '-Infinity', '1e9999'])
def test_pack_rejects_nonfinite_envelope(store, number):
    route = store.load_assets().routes[0]
    raw = export_pack(store, [route.ref], pack_id='test', name='测试')
    data = json.loads(raw)
    data['extensions'] = {'nested': [{'value': 'number'}]}
    with pytest.raises(ValueError):
        validate_pack(store, json.dumps(data).replace('"number"', number))


@pytest.mark.parametrize('mode', ['run', 'rally'])
def test_rally_and_confirmation_limit(store, empty_work_dir, mode):
    config = BagelConfig(0, 'test')
    config.mode = mode
    config.buy_keycard_limit = 37
    manager = PresetStore(store)
    manager.install([preset(store)])
    free = settings(config, store)
    result = manager.apply(
        'card', dict(free, buy_keycard_limit=config.buy_keycard_limit)
    )
    assert result.needs_confirmation and result.buy_keycard_limit == 37
    assert '37' in result.message
    selected = manager.apply('card', free, confirm_buy=False).settings
    assert manager.apply(None, selected).settings == free


def test_load_skips_future_chain_only(store):
    anchors, chain, *_ = make_chain(store)
    future = dict(chain, id='future', requires=['transfer.metro'])
    doc = {'schema_version': 1, 'anchors': anchors, 'chains': [future, chain]}
    store.chains_path.write_text(yaml.safe_dump(doc), encoding='utf-8')
    original = store.chains_path.read_bytes()
    catalog = store.load_catalog()
    assert len(catalog.routes) == 29 and catalog.chains == [chain]
    assert any('future' in e and 'transfer.metro' in e for e in catalog.errors)
    assert store.chains_path.read_bytes() == original


def write_settings(config, store, target):
    """模拟配置页落配，使用真实配置属性和路线开启入口。"""
    config.mode = target['mode']
    config.map_name = target['map_id']
    config.difficulty = target['difficulty']
    config.keycard_rooms = target['keycard_rooms']
    for key, value in target['strategy_defaults'].items():
        setattr(config, key, value)
    catalog = store.load_catalog()
    enabled = {BagelRouteRef.from_dict(raw) for raw in target['enabled_refs']}
    for route in catalog.routes:
        if catalog.is_active(route) == (route.ref in enabled):
            continue
        ref = route.ref if route.ref in enabled else None
        if route.keycard:
            store.set_keycard_route(route.keycard.room_id, route.spawn_id or None, ref)
        else:
            store.set_active_route(route.spawn_id, ref)


@pytest.mark.parametrize('mode', ['rally', 'run'])
@pytest.mark.parametrize('confirm', [True, False])
def test_config_round_trip(store, empty_work_dir, mode, confirm):
    config = BagelConfig(0, 'round_trip')
    config.mode = mode
    config.map_name = '黑水基地'
    config.difficulty = '困难'
    config.buy_keycard_limit = 39
    config.keycard_reserve = 3
    config.rally_map_modes = {'黑水基地': ['run']}
    config.low_priority_mode = 'custom'
    config.skip_low_yield = False
    store.set_active_route('janus_video_store', None)
    free = settings(config, store)
    private = {k: deepcopy(config.get(k, None)) for k in PRIVATE_KEYS}
    assert len(private) == 18
    manager = PresetStore(store, config)
    manager.install([preset(store)])
    prompt = manager.apply('card', free)
    assert prompt.buy_keycard_limit == 39 and '39' in prompt.message
    with manager.applying('card', free, confirm_buy=confirm) as result:
        write_settings(config, store, result.settings)
    actual = BagelConfig(0, 'round_trip')
    assert actual.map_name == '城郊幻境' and actual.auto_buy_keycard is confirm
    assert settings(actual, store) == result.settings
    assert private == {k: actual.get(k, None) for k in PRIVATE_KEYS}
    with PresetStore(store, actual).applying(None, settings(actual, store)) as restored:
        write_settings(actual, store, restored.settings)
    restored_config = BagelConfig(0, 'round_trip')
    assert settings(restored_config, store) == free
    assert private == {k: restored_config.get(k, None) for k in PRIVATE_KEYS}


def test_caller_failure_restores_snapshot(store, empty_work_dir):
    manager = PresetStore(store)
    manager.install([preset(store)])
    free = settings(BagelConfig(0, 'rollback'), store)
    initial = manager.load()
    with pytest.raises(OSError), manager.applying('card', free, confirm_buy=False):
        raise OSError('配置写入失败')
    assert manager.load() == initial
    selected = manager.apply('card', free, confirm_buy=False).settings
    with pytest.raises(OSError), manager.applying(None, selected):
        raise OSError('配置恢复失败')
    assert manager.load()['free_mode_snapshot'] == free


def test_snapshot(store):
    presets = PresetStore(store)
    card = preset(store)
    run = dict(
        card,
        id='run',
        mode='run',
        keycard_rooms=[],
        enabled_refs=[],
        strategy_defaults={},
    )
    presets.install([card, run])
    free = {
        'map_id': '雅努斯幻境',
        'mode': 'run',
        'difficulty': '困难',
        'keycard_rooms': [],
        'enabled_refs': [],
        'strategy_defaults': {
            'auto_buy_keycard': False,
            'skip_low_yield': False,
            'low_priority_mode': 'custom',
        },
    }
    current = deepcopy(free)
    current.update(buy_keycard_limit=23, sell_items=['x'])
    result = presets.apply('card', current)
    assert (
        result.needs_confirmation and result.settings is None and '23' in result.message
    )
    assert presets.load()['active_preset_id'] is None
    settings = presets.apply('card', current, confirm_buy=False).settings
    assert not settings['strategy_defaults']['auto_buy_keycard'] and presets.modified(
        settings
    )
    assert presets.reset(settings).needs_confirmation
    settings = presets.reset(settings, confirm_buy=True).settings
    assert settings['strategy_defaults']['auto_buy_keycard'] and not presets.modified(
        settings
    )
    assert settings['difficulty'] == '困难'
    settings['strategy_defaults']['skip_low_yield'] = False
    assert presets.modified(settings)
    settings = presets.apply('run', settings).settings
    assert PresetStore(store).apply(None, settings).settings == free
    assert 'buy_keycard_limit' not in presets.path.read_text('utf-8')
    assert current['sell_items'] == ['x']
    with pytest.raises(ValueError):
        presets.install([dict(run, strategy_defaults={'auto_buy_keycard': False})])


@pytest.mark.parametrize('key', sorted(PRIVATE_KEYS))
def test_private(store, key):
    with pytest.raises(ValueError):
        PresetStore(store).install(
            [dict(preset(store), strategy_defaults={key: False})]
        )
    with pytest.raises(ValueError):
        PresetStore(store).install(
            [dict(preset(store), extensions={'nested': [{key: 1}]})]
        )


def test_pack_graph(store, tmp_path):
    anchors, chain, first, last = make_chain(store)
    raw = export_pack(
        store, [BagelRouteRef('custom', 'chain', 'chain')], pack_id='test', name='分享'
    )
    dest = BagelRouteStore(None, tmp_path / 'other')
    imported = import_pack(dest, raw)
    assert imported.imported == imported and not imported.overwritten
    source = {'pack_id': 'test', 'version': '1.0.0'}
    assert dest.load_route(first.ref).meta['source'] == source
    assert dest.load_assets().chains[0]['meta']['source'] == source
    assert route_version(first) == route_version(dest.load_route(first.ref))
    assert (
        len(imported) == 3 and len(dest.load_assets().resolve(imported[-1]).points) == 3
    )
    skipped = import_pack(dest, raw, conflict='skip')
    assert skipped == [] and skipped.skipped == imported
    overwritten = import_pack(dest, raw, conflict='overwrite')
    assert overwritten == imported and overwritten.overwritten == imported
    assert not overwritten.imported
    copies = import_pack(dest, raw)
    assert [copies.id_map[ref] for ref in imported] == copies.imported
    assert copies.anchor_id_map['mid'] != 'mid'
    assert not set(copies) & set(imported)
    assert len(dest.load_assets().resolve(copies[-1]).points) == 3
    assert not dest.settings_path.exists()


def edit_pack(raw, change):
    data = json.loads(raw)
    change(data)
    data['hash'] = digest(data['payload'])
    return json.dumps(data, ensure_ascii=False)


def test_pack_overwrite_rejects_active_route(store, empty_work_dir):
    default = store.load_route(BagelRouteRef('default', '录像店-默认'))
    route = store.create_custom_route(
        '正在使用路线', default.spawn_id, points=list(default.points)
    )
    store.set_active_route(route.spawn_id, route.ref)
    raw = export_pack(store, [route.ref], pack_id='active', name='启用路线')
    changed = edit_pack(
        raw,
        lambda data: data['payload']['routes'][0]['points'][-1].update(x=500),
    )
    preview = preview_pack(store, changed)
    assert any(item['name'] == '正在使用路线' for item in preview['affected_active'])
    before = store.load_route(route.ref).to_dict()
    with pytest.raises(ValueError, match='启用.*另存副本'):
        import_pack(store, changed, conflict='overwrite')
    assert store.load_route(route.ref).to_dict() == before
    assert store.load_catalog().is_active(store.load_route(route.ref))


def test_pack_overwrite_shared_anchor_keeps_external_route(store, empty_work_dir):
    anchors, chain, first, last = make_chain(store)
    external = last.copy()
    external.route_id, external.name = 'custom_external', '其他共享路线'
    external.anchors = {'start': 'mid', 'end': 'end'}
    store.save_chains(anchors, [chain], [external])
    raw = export_pack(
        store,
        [BagelRouteRef('custom', 'chain', 'chain')],
        pack_id='shared',
        name='共享锚点',
    )

    def move_mid(data):
        for anchor in data['payload']['anchors']:
            if anchor['id'] == 'mid':
                anchor['x'] = 942
        for route in data['payload']['routes']:
            for point in route['points']:
                if point['x'] == 842:
                    point['x'] = 942

    changed = edit_pack(raw, move_mid)
    preview = preview_pack(store, changed)
    assert any(
        item['kind'] == 'route' and item['name'] == '其他共享路线'
        for item in preview['affected_external_routes']
    )
    before_route = store.load_route(external.ref).to_dict()
    before_anchors = store.load_assets().anchors
    with pytest.raises(ValueError, match='包外.*另存副本'):
        import_pack(store, changed, conflict='overwrite')
    assert store.load_route(external.ref).to_dict() == before_route
    assert store.load_assets().anchors == before_anchors
    imported = import_pack(store, changed, conflict='rename')
    assert imported
    assert store.load_route(external.ref).to_dict() == before_route
    assert store.load_route(external.ref).points[0].x == 842


def test_pack_skip_does_not_write_orphan_anchor(store, tmp_path, empty_work_dir):
    make_chain(store)
    raw = export_pack(
        store,
        [BagelRouteRef('custom', 'chain', 'chain')],
        pack_id='orphan',
        name='锚点',
    )
    dest = BagelRouteStore(None, tmp_path / 'dest')
    imported = import_pack(dest, raw)
    assert len(imported) == 3
    before_chains = dest.chains_path.read_bytes()
    before_anchors = dest.load_assets().anchors

    def replace_anchor(data):
        for anchor in data['payload']['anchors']:
            if anchor['id'] == 'mid':
                anchor['id'] = 'mid_new'
                anchor['name'] = 'mid_new'
        for route in data['payload']['routes']:
            for side in ('start', 'end'):
                if route['anchors'][side] == 'mid':
                    route['anchors'][side] = 'mid_new'
        for item in data['payload']['chains']:
            for side in ('start', 'end'):
                if item['anchors'].get(side) == 'mid':
                    item['anchors'][side] = 'mid_new'

    changed = edit_pack(raw, replace_anchor)
    skipped = import_pack(dest, changed, conflict='skip')
    assert skipped == [] and len(skipped.skipped) == 3
    assert dest.chains_path.read_bytes() == before_chains
    assert dest.load_assets().anchors == before_anchors
    assert 'mid_new' not in dest.load_assets().anchors


def test_pack_chain_name_limit_and_cross_type_collision(
    store, tmp_path, empty_work_dir
):
    make_chain(store)
    raw = export_pack(
        store,
        [BagelRouteRef('custom', 'chain', 'chain')],
        pack_id='names',
        name='名称',
    )
    long_name = edit_pack(
        raw,
        lambda data: data['payload']['chains'][0].update(name='长' * 41),
    )
    with pytest.raises(ValueError, match='40'):
        validate_pack(store, long_name)
    with pytest.raises(ValueError, match='40'):
        import_pack(store, long_name)
    cross = edit_pack(
        raw,
        lambda data: data['payload']['chains'][0].update(name='重名测试'),
    )
    defaults = BagelRouteRef('default', '录像店-默认')

    renamed = BagelRouteStore(None, tmp_path / 'renamed')
    renamed.copy_route(defaults, '重名测试')
    result = import_pack(renamed, cross, conflict='rename')
    chain_ref = next(ref for ref in result.imported if ref.kind == 'chain')
    chain = next(
        item for item in renamed.load_assets().chains if item['id'] == chain_ref.route_id
    )
    assert chain['name'] != '重名测试' and len(chain['name']) <= 40
    names = [route.name for route in renamed.load_assets().all_routes()]
    assert len(names) == len(set(names))

    skipped_store = BagelRouteStore(None, tmp_path / 'skipped')
    skipped_store.copy_route(defaults, '重名测试')
    skipped = import_pack(skipped_store, cross, conflict='skip')
    assert any(ref.kind == 'chain' for ref in skipped.skipped)
    assert skipped_store.load_assets().chains == []

    rejected = BagelRouteStore(None, tmp_path / 'rejected')
    rejected.copy_route(defaults, '重名测试')
    with pytest.raises(ValueError, match='流程链名称'):
        import_pack(rejected, cross, conflict='overwrite')


def test_pack_chain_whitespace(store, tmp_path):
    make_chain(store)
    raw = export_pack(
        store, [BagelRouteRef('custom', 'chain', 'chain')], pack_id='trim', name='空白'
    )
    padded = edit_pack(
        raw, lambda d: d['payload']['chains'][0].update(name='  带空格链  ')
    )
    dest = BagelRouteStore(None, tmp_path / 'dest')
    assert validate_pack(dest, padded).chains[0]['name'] == '带空格链'
    import_pack(dest, padded)
    assert dest.load_assets().chains[0]['name'] == '带空格链'
    other = edit_pack(padded, lambda d: d['payload']['chains'][0].update(id='other'))
    conflicts = [c for c in preview_pack(dest, other)['conflicts'] if c['kind'] == 'chain']
    assert [(c['name'], c['keys']) for c in conflicts] == [('带空格链', ['name'])]
    assert not import_pack(dest, other, conflict='skip')
    import_pack(dest, other, conflict='rename')
    assert {c['name'] for c in dest.load_assets().chains} == {'带空格链', '带空格链_1'}


@pytest.mark.parametrize('kind', ['route', 'chain'])
@pytest.mark.parametrize('policy', ['preview', 'rename', 'skip', 'overwrite'])
def test_pack_cross_type_name(store, tmp_path, kind, policy):
    dest = BagelRouteStore(None, tmp_path / 'dest')
    name = '名' * 40
    chain_store, route_store = (dest, store) if kind == 'route' else (store, dest)
    anchors, chain, first, last = make_chain(chain_store)
    chain['name'] = name
    chain_store.save_chains(anchors, [chain])
    route = route_store.copy_route(BagelRouteRef('default', '录像店-默认'), name)
    chain_ref = BagelRouteRef('custom', chain['id'], 'chain')
    incoming, local = (route.ref, chain_ref) if kind == 'route' else (chain_ref, route.ref)
    raw = export_pack(store, [incoming], pack_id='cross', name='重名')
    if kind == 'chain':
        raw = edit_pack(raw, lambda d: d['payload']['chains'][0].update(name=f'  {name}  '))
    before = dest.load_assets()
    if policy == 'preview':
        preview = preview_pack(dest, raw)
        assert preview['needs_choice']
        conflict, = preview['conflicts']
        assert (conflict['kind'], conflict['existing_kind']) == (kind, local.kind)
        assert (conflict['id'], conflict['existing_id']) == (incoming.route_id, local.route_id)
        assert conflict['keys'] == ['name'] and conflict['name'] == name
        assert '流程链' in conflict['reason'] and '路线' in conflict['reason']
    elif policy == 'overwrite':
        with pytest.raises(ValueError, match='路线名称.*流程链|流程链名称.*路线'):
            import_pack(dest, raw, conflict=policy)
    elif policy == 'skip':
        result = import_pack(dest, raw, conflict=policy)
        assert result.skipped == [incoming]
        assert set(result.imported) == ({first.ref, last.ref} if kind == 'chain' else set())
    else:
        result = import_pack(dest, raw, conflict=policy)
        assert dest.load_assets().resolve(result.id_map[incoming]).name == '名' * 38 + '_1'
    after = dest.load_assets()
    assert after.resolve(local).to_dict() == before.resolve(local).to_dict()
    names = [item.name for item in after.all_routes()]
    assert len(set(names)) == len(names)
    if policy in ('preview', 'overwrite') or (policy == 'skip' and kind == 'route'):
        assert after.anchors == before.anchors and after.chains == before.chains
        assert [r.to_dict() for r in after.routes] == [r.to_dict() for r in before.routes]


def test_pack_skip_cross_type_segment_and_dependent_chain(store):
    make_chain(store)
    raw = export_pack(
        store, [BagelRouteRef('custom', 'chain', 'chain')], pack_id='dep', name='依赖'
    )

    def change(data):
        payload = data['payload']
        last = next(r for r in payload['routes'] if r['id'] == 'custom_b')
        last.update(id='custom_new', name='链')
        last['anchors']['end'] = 'solo'
        end = next(a for a in payload['anchors'] if a['id'] == 'end')
        end.update(id='solo', name='独占')
        chain = payload['chains'][0]
        chain.update(id='new_chain', name='新链')
        chain['segments'][-1]['id'] = 'custom_new'
        chain['anchors']['end'] = 'solo'

    before = store.chains_path.read_bytes()
    result = import_pack(store, edit_pack(raw, change), conflict='skip')
    assert not result and len(result.skipped) == 3
    assert store.chains_path.read_bytes() == before
    assert 'solo' not in store.load_assets().anchors


def test_pack_survives_corrupt_settings(store, empty_work_dir):
    route = store.load_assets().routes[0]
    raw = export_pack(store, [route.ref], pack_id='corrupt', name='损坏配置')
    store.settings_path.parent.mkdir(parents=True, exist_ok=True)
    store.settings_path.write_text('active_routes: [', encoding='utf-8')
    exported = export_pack(store, [route.ref], pack_id='corrupt2', name='仍可导出')
    assert json.loads(exported)['payload']['routes']
    preview = preview_pack(store, raw)
    assert preview['affected_active'] == [] and preview['active_error']
    imported = import_pack(store, raw, conflict='rename')
    assert imported and imported.imported
    assert store.settings_path.read_text(encoding='utf-8') == 'active_routes: ['


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('kind', ['route', 'chain', 'segment', 'room', 'entry'])
def test_profile_overwrite(store, empty_work_dir, reverse, kind):
    a = store.for_config(BagelConfig(0, 'alpha'))
    b = store.for_config(BagelConfig(1, 'alpha'))
    owner, other = (b, a) if reverse else (a, b)
    if kind in ('room', 'entry'):
        room = owner.load_rooms()[0]
        selection = owner.load_catalog().keycard_selection(room.room_id)
        spawn = next(iter(selection.entries)) if kind == 'entry' else None
        source = selection.entries[spawn] if spawn else selection.room
        active = target = owner.copy_route(source, '自定义房卡').ref
    elif kind == 'route':
        active = target = owner.copy_route(BagelRouteRef('default', '录像店-默认'), '启用').ref
    else:
        _, _, first, _ = make_chain(store)
        active = BagelRouteRef('custom', 'chain', 'chain')
        target = first.ref if kind == 'segment' else active
    raw = export_pack(other, [target], pack_id='profile', name='共享')
    assert not preview_pack(other, raw)['affected_active']
    if kind in ('room', 'entry'):
        owner.set_keycard_route(room.room_id, spawn, active)
    else:
        owner.set_active_route('janus_video_store', active)
    preview = preview_pack(other, raw)
    with pytest.raises(ValueError, match='启用'):
        import_pack(other, raw, conflict='overwrite')
    assert active.to_dict() in [item['ref'] for item in preview['affected_active']]


@pytest.mark.parametrize('same', [True, False])
def test_profile_damaged_settings(store, empty_work_dir, same):
    a = store.for_config(BagelConfig(0, 'alpha'))
    b = a if same else store.for_config(BagelConfig(0, 'beta'))
    _, _, first, last = make_chain(a)
    ref = BagelRouteRef('custom', 'chain', 'chain')
    a.set_active_route('janus_video_store', ref)
    raw = export_pack(b, [ref], pack_id='profile', name='共享')
    a.settings_path.write_bytes(a.settings_path.read_bytes() + b'\nbad: [')
    paths = [a.settings_path, a._route_path(first.ref), a._route_path(last.ref), a.chains_path]
    before = [path.read_bytes() for path in paths]
    preview = preview_pack(b, raw)
    with pytest.raises(ValueError, match='启用'):
        import_pack(b, raw, conflict='overwrite')
    assert preview['active_error']
    assert not import_pack(b, raw, conflict='skip')
    assert [path.read_bytes() for path in paths] == before
    assert import_pack(b, raw, conflict='rename')
    assert a.settings_path.read_bytes() == before[0]


@pytest.mark.parametrize('old,new', [('  带空格链  ', '带空格链'), ('带空格链', '  带空格链  ')])
def test_profile_legacy_name(store, old, new):
    anchors, chain, *_ = make_chain(store)
    store.save_chains(anchors, [dict(chain, name=old)])
    before = store.chains_path.read_bytes()
    ref = BagelRouteRef('custom', 'chain', 'chain')
    raw = export_pack(store, [ref], pack_id='legacy', name='重名')
    raw = edit_pack(raw, lambda d: d['payload']['chains'][0].update(id='other', name=new))
    conflicts = [c for c in preview_pack(store, raw)['conflicts'] if c['kind'] == 'chain']
    assert [item['keys'] for item in conflicts] == [['name']]
    assert not import_pack(store, raw, conflict='skip')
    assert store.chains_path.read_bytes() == before
    import_pack(store, raw, conflict='rename')
    assert [c['name'] for c in store.load_assets().chains] == [old, '带空格链_1']


def test_broken_chain_overwrite(store, empty_work_dir):
    owner = store.for_config(BagelConfig(0, 'alpha'))
    other = store.for_config(BagelConfig(1, 'beta'))
    _, _, first, last = make_chain(owner)
    ref = BagelRouteRef('custom', 'chain', 'chain')
    owner.set_active_route(first.spawn_id, ref)
    raw = export_pack(other, [first.ref], pack_id='share', name='共享')
    changed = edit_pack(raw, lambda d: d['payload']['routes'][0]['points'][0].update(x=823))
    intact = preview_pack(other, changed)
    assert intact['affected_active'] and intact['affected_external_routes']
    path = owner._route_path(last.ref)
    original = path.read_bytes()
    path.write_bytes(b'{')
    paths = [owner.settings_path, owner.chains_path, owner._route_path(first.ref), path]
    before = [p.read_bytes() for p in paths]
    preview = preview_pack(other, changed)
    with pytest.raises(ValueError, match='启用'):
        import_pack(other, changed, conflict='overwrite')
    for key in ('affected_active', 'affected_external_routes'):
        assert ref.to_dict() in [item['ref'] for item in preview[key]]
    assert [p.read_bytes() for p in paths] == before
    path.write_bytes(original)
    assert owner.load_catalog().active_ref(first.spawn_id) == ref
    assert owner.active_route(first.spawn_id).points[0] == first.points[0]


def test_unresolved_chain_dependencies(store):
    from bagel.route.route_edit import affected_routes

    _, _, first, _ = make_chain(store)
    raw = export_pack(store, [first.ref], pack_id='share', name='共享')
    data = yaml.safe_load(store.chains_path.read_bytes())
    data['chains'][0]['segments'][1] = {'future': 'custom_b'}
    store.chains_path.write_text(yaml.safe_dump(data), encoding='utf-8')
    paths = [store.chains_path, store._route_path(first.ref)]
    before = [p.read_bytes() for p in paths]
    preview = preview_pack(store, raw)
    assert preview['active_error'] and preview['affected_external_routes']
    with pytest.raises(ValueError, match='无法检查'):
        import_pack(store, raw, conflict='overwrite')
    with pytest.raises(ValueError, match='无法核实'):
        affected_routes(store, first.ref)
    assert [p.read_bytes() for p in paths] == before


@pytest.mark.parametrize('same_id', [False, True])
def test_broken_chain_name(store, tmp_path, same_id):
    anchors, chain, _, last = make_chain(store)
    store.save_chains(anchors, [dict(chain, name='  旧链  ')])
    ref = BagelRouteRef('custom', 'chain', 'chain')
    source = BagelRouteStore(None, tmp_path / 'source')
    make_chain(source)
    raw = export_pack(source, [ref], pack_id='backup', name='备份')

    def rename(data):
        payload = data['payload']
        payload['chains'][0].update(id='chain' if same_id else 'backup', name='旧链')
        if same_id:
            return
        for route in payload['routes']:
            route['id'] += '2'
        for segment in payload['chains'][0]['segments']:
            segment['id'] += '2'

    raw = edit_pack(raw, rename)
    path = store._route_path(last.ref)
    original = path.read_bytes()
    path.write_bytes(b'{')
    before = store.chains_path.read_bytes()
    conflicts = [c for c in preview_pack(store, raw)['conflicts'] if c['kind'] == 'chain']
    assert [item['keys'] for item in conflicts] == [['id', 'name'] if same_id else ['name']]
    assert any(item.kind == 'chain' for item in import_pack(store, raw, conflict='skip').skipped)
    with pytest.raises(ValueError):
        import_pack(store, raw, conflict='overwrite')
    assert store.chains_path.read_bytes() == before
    import_pack(store, raw, conflict='rename')
    assert path.read_bytes() == b'{'
    path.write_bytes(original)
    restored = store.load_assets().chains
    assert sorted(c['name'] for c in restored) == ['  旧链  ', '旧链_1']
    assert {c['id'] for c in restored} == {'chain', 'chain_1' if same_id else 'backup'}


@pytest.mark.parametrize('missing', [True, False])
def test_reserved_route_import(store, empty_work_dir, missing):
    config = BagelConfig(0, 'alpha')
    owner = store.for_config(config)
    other = store.for_config(BagelConfig(1, 'beta'))
    route = owner.copy_route(BagelRouteRef('default', '录像店-默认'), '自定义录像店')
    raw = export_pack(owner, [route.ref], pack_id='video', name='录像店')
    raw = edit_pack(raw, lambda d: d['payload']['routes'][0]['points'][-1].update(x=500))
    assert not preview_pack(other, raw)['affected_active']
    owner.set_active_route(route.spawn_id, route.ref)
    path = owner._route_path(route.ref)
    if missing:
        path.unlink()
    else:
        manager = BagelPresetManager(config, owner)
        manager.apply(manager.choices()['presets'][1]['id'])
        assert owner.load_catalog().active_ref(route.spawn_id) != route.ref
    before = {p: p.read_bytes() for p in store.data_dir.rglob('*') if p.is_file()}
    preview = preview_pack(other, raw)
    assert preview['needs_choice']
    assert route.ref.to_dict() in [item['ref'] for item in preview['affected_active']]
    with pytest.raises(ValueError, match='启用|自由配置'):
        import_pack(other, raw, conflict='overwrite')
    assert not import_pack(other, raw, conflict='skip')
    assert before == {p: p.read_bytes() for p in store.data_dir.rglob('*') if p.is_file()}
    copy = import_pack(other, raw).id_map[route.ref]
    assert copy != route.ref and other.load_route(copy).points[-1].x == 500
    if missing:
        assert not path.exists()
    else:
        manager.apply(None)
        assert owner.active_route(route.spawn_id).points == route.points


def test_reserved_missing_chain_import(store, empty_work_dir):
    owner = store.for_config(BagelConfig(0, 'alpha'))
    other = store.for_config(BagelConfig(1, 'beta'))
    _, _, first, last = make_chain(owner)
    ref = BagelRouteRef('custom', 'chain', 'chain')
    raw = export_pack(owner, [ref], pack_id='saved', name='完整链')
    owner.set_active_route(first.spawn_id, ref)
    owner.chains_path.unlink()
    for part in (first, last):
        owner._route_path(part.ref).unlink()
    assert preview_pack(other, raw)['needs_choice']
    with pytest.raises(ValueError, match='启用'):
        import_pack(other, raw, conflict='overwrite')
    copy = import_pack(other, raw)
    assert copy.id_map[ref] != ref
    assert owner.load_assets().resolve(ref) is None
    assert other.load_assets().resolve(copy.id_map[ref])


def test_reserved_snapshot_chain_dependencies(store, empty_work_dir):
    config = BagelConfig(0, 'alpha')
    owner = store.for_config(config)
    other = store.for_config(BagelConfig(1, 'beta'))
    _, _, first, last = make_chain(owner)
    ref = BagelRouteRef('custom', 'chain', 'chain')
    raw = export_pack(owner, [ref], pack_id='snapshot', name='自由配置')
    owner.set_active_route(first.spawn_id, ref)
    manager = BagelPresetManager(config, owner)
    manager.apply(manager.choices()['presets'][1]['id'])
    path = owner._route_path(last.ref)
    original = path.read_bytes()
    path.unlink()
    segment = export_pack(owner, [first.ref], pack_id='segment', name='共用段')
    for package in (segment, raw):
        preview = preview_pack(other, package)
        assert ref.to_dict() in [item['ref'] for item in preview['affected_active']]
        with pytest.raises(ValueError, match='自由配置'):
            import_pack(other, package, conflict='overwrite')
    copy = import_pack(other, raw)
    assert all(copy.id_map[key] != key for key in (first.ref, last.ref, ref))
    deps = other.load_assets().chain_dependencies[copy.id_map[ref]]
    assert deps.segments == {copy.id_map[first.ref], copy.id_map[last.ref]}
    assert not path.exists()
    path.write_bytes(original)
    manager.apply(None)
    assert owner.load_catalog().active_ref(first.spawn_id) == ref


def test_import_damaged_snapshot(store, empty_work_dir):
    owner = store.for_config(BagelConfig(0, 'alpha'))
    other = store.for_config(BagelConfig(1, 'beta'))
    route = owner.copy_route(BagelRouteRef('default', '录像店-默认'), '录像店副本')
    raw = export_pack(owner, [route.ref], pack_id='video', name='录像店')
    path = owner._route_path(route.ref)
    path.unlink()
    presets = owner.settings_path.with_name('presets.yml')
    presets.write_bytes(b'free_mode_snapshot: [')
    assert preview_pack(other, raw)['active_error']
    with pytest.raises(ValueError, match='无法检查'):
        import_pack(other, raw, conflict='overwrite')
    assert import_pack(other, raw, conflict='skip').skipped == [route.ref]
    assert import_pack(other, raw).id_map[route.ref] != route.ref
    assert not path.exists() and presets.read_bytes() == b'free_mode_snapshot: ['


def test_import_rechecks_after_preview(store, empty_work_dir):
    owner = store.for_config(BagelConfig(0, 'alpha'))
    other = store.for_config(BagelConfig(1, 'beta'))
    route = owner.copy_route(BagelRouteRef('default', '录像店-默认'), '录像店副本')
    raw = export_pack(owner, [route.ref], pack_id='video', name='录像店')
    raw = edit_pack(raw, lambda d: d['payload']['routes'][0]['points'][-1].update(x=500))
    path = owner._route_path(route.ref)
    before = path.read_bytes()
    assert not preview_pack(other, raw)['affected_active']
    assert path.read_bytes() == before
    owner.set_active_route(route.spawn_id, route.ref)
    with pytest.raises(ValueError, match='启用'):
        import_pack(other, raw, conflict='overwrite')
    assert path.read_bytes() == before
    owner.set_active_route(route.spawn_id, None)
    assert import_pack(other, raw, conflict='overwrite').overwritten == [route.ref]
    assert owner.load_route(route.ref).points[-1].x == 500


def test_pack_guards(store):
    original = store.load_assets().routes[0]
    raw = export_pack(store, [original.ref], pack_id='test', name='测试')
    assert import_pack(store, raw, conflict='overwrite')[0].source == 'custom'
    assert store.load_route(original.ref).to_dict() == original.to_dict()
    data = json.loads(raw)
    for bad in [
        b'{',
        b' ' * (MAX_PACK_BYTES + 1),
        json.dumps(dict(data, hash='bad')),
        json.dumps(dict(data, app_min_version='999.0.0')),
        json.dumps(dict(data, requires=['future'])),
    ]:
        with pytest.raises(ValueError):
            validate_pack(store, bad)
    for key in PRIVATE_KEYS | {'presets', 'strategy_defaults', 'auto_buy_keycard'}:
        bad = deepcopy(data)
        bad['payload']['routes'][0]['points'][0]['extensions'] = {
            'nested': [{key: False}]
        }
        bad['hash'] = digest(bad['payload'])
        with pytest.raises(ValueError, match='运行配置'):
            validate_pack(store, json.dumps(bad))
    for update in [
        {'id': '../bad'},
        {'mode': 'invalid'},
        {'anchors': {'start': 'spawn:bad', 'end': None}},
        {'map_id': '其他地图'},
        {'unknown': 1},
    ]:
        bad = deepcopy(data)
        bad['payload']['routes'][0].update(update)
        bad['hash'] = digest(bad['payload'])
        with pytest.raises(ValueError):
            validate_pack(store, json.dumps(bad))
