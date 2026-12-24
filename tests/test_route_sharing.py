"""预设快照和纯路线包的安全边界。"""

import json
from copy import deepcopy

import pytest

from bagel.route.route_model import BagelRouteRef
from bagel.route.route_pack import (
    MAX_PACK_BYTES,
    export_pack,
    import_pack,
    validate_pack,
)
from bagel.route.route_presets import PRIVATE_KEYS, PresetStore
from bagel.route.route_schema import digest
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
    raw = export_pack(store, [first.ref], pack_id='test', name='分享')
    assert raw == export_pack(
        store, [BagelRouteRef('custom', 'chain', 'chain')], pack_id='test', name='分享'
    )
    dest = BagelRouteStore(None, tmp_path / 'other')
    imported = import_pack(dest, raw)
    assert (
        len(imported) == 3 and len(dest.load_assets().resolve(imported[-1]).points) == 3
    )
    assert import_pack(dest, raw, conflict='skip') == []
    assert import_pack(dest, raw, conflict='overwrite') == imported
    copies = import_pack(dest, raw)
    assert not set(copies) & set(imported)
    assert len(dest.load_assets().resolve(copies[-1]).points) == 3
    assert not dest.settings_path.exists()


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
