"""路线格式升级、旧盘兼容和流程链事务。"""

import json
from copy import deepcopy
from dataclasses import replace

import pytest

from bagel.route import route_edit, route_store
from bagel.route.route_chains import validate_graph
from bagel.route.route_model import (
    BagelRoute,
    BagelRoutePoint,
    BagelRouteRef,
    migrate_v2_to_v3,
    validate_route_name,
)
from bagel.route.route_schema import check_id
from bagel.route.route_store import BagelRouteStore


@pytest.fixture
def store(tmp_path):
    return BagelRouteStore(None, tmp_path)


@pytest.fixture
def legacy():
    point = {'x': 822, 'y': 348, 'layer': '雅努斯幻境/Custom', 'kind': 'beacon'}
    return {
        'version': 2,
        'route_id': 'custom_old',
        'name': '旧录像店',
        'spawn_id': 'janus_video_store',
        'points': [
            point,
            dict(point, kind='box', box_category='crate'),
            dict(
                point, kind='elevator', elevator_option='二层', elevator_exit='backward'
            ),
        ],
    }


def test_upgrade(store, legacy):
    raw = deepcopy(legacy)
    data = migrate_v2_to_v3(legacy)
    assert raw == legacy and data['points'][1]['params'] == {'category': 'crate'}
    assert data['points'][2]['params']['exit_direction'] == 'backward'
    store.custom_dir.mkdir()
    path = store.custom_dir / 'custom_old.route.json'
    backup = store.custom_dir / '.v2_backup' / path.name
    original = json.dumps(raw, indent=2).encode()
    path.write_bytes(original)
    route = store.load_catalog().route(BagelRouteRef('custom', 'custom_old'))
    assert path.read_bytes() == original and not backup.exists()
    assert route.points[-1].elevator_option == '二层'
    store.save_custom_route('custom_old', route.points)
    assert backup.read_bytes() == original
    current = json.loads(path.read_bytes())
    assert (
        current['schema_version'] == 3
        and 'version' not in current
        and 'spawn_id' not in current
    )
    path.write_text(json.dumps(raw))
    store.rename_custom_route('custom_old', '改名')
    assert backup.read_bytes() == original


@pytest.mark.parametrize('meta', [None, [], 'text', 12])
def test_migrate_rejects_non_mapping_meta(legacy, meta):
    with pytest.raises(ValueError, match='meta 必须为对象'):
        migrate_v2_to_v3(dict(legacy, meta=meta))


def test_corrupt_v2_meta_isolated_with_chinese_error(store, legacy):
    store.custom_dir.mkdir()
    path = store.custom_dir / 'custom_old.route.json'
    path.write_text(json.dumps(dict(legacy, meta=None)), encoding='utf-8')
    assets = store.load_assets()
    assert all(route.source == 'default' for route in assets.routes)
    assert any('旧路线 meta 必须为对象' in error for error in assets.errors)
    assert not any('NoneType' in error for error in assets.errors)


@pytest.mark.parametrize('name', [None, 123, {'name': 'bad'}, []])
def test_validate_route_name_rejects_non_string(name):
    with pytest.raises(ValueError, match='字符串'):
        validate_route_name(name)


@pytest.mark.parametrize('name', [None, 123])
def test_save_chain_rejects_non_string_name(store, name):
    _, chain, _, _ = make_chain(store)
    with pytest.raises(ValueError, match='字符串'):
        route_edit.save_chain(
            store,
            {
                'ref': BagelRouteRef('custom', 'chain', 'chain').to_dict(),
                'name': name,
                'segments': chain['segments'],
            },
        )


@pytest.mark.parametrize('damage', ['empty', 'json', 'version', 'id', 'points'])
def test_invalid_backup_preserves_both_files(store, legacy, damage):
    path = store.custom_dir / 'custom_old.route.json'
    backup = store.custom_dir / '.v2_backup' / path.name
    backup.parent.mkdir(parents=True)
    original = json.dumps(legacy).encode()
    invalid = {
        'empty': b'',
        'json': b'{',
        'version': json.dumps(dict(legacy, version=1)).encode(),
        'id': json.dumps(dict(legacy, route_id='custom_other')).encode(),
        'points': json.dumps(dict(legacy, points=[])).encode(),
    }[damage]
    path.write_bytes(original)
    backup.write_bytes(invalid)
    with pytest.raises(route_store.BagelRouteConfigError, match='备份'):
        store.rename_custom_route('custom_old', '新名称')
    assert (path.read_bytes(), backup.read_bytes()) == (original, invalid)
    assert list(backup.parent.iterdir()) == [backup]


def test_defaults(store):
    assets = store.load_assets()
    validate_graph(assets, include_all=True)
    assert len(assets.routes) == 27 and not assets.errors
    assert sum(r.mode == 'keycard' for r in assets.routes) == 13
    assert sum(any(p.kind == 'elevator' for p in r.points) for r in assets.routes) == 9
    for path in store.sample_dir.glob('*.sample.route.json'):
        data = json.loads(path.read_bytes())
        assert data == BagelRoute.from_dict(data, 'default').to_dict()
        assert all(
            set(p) == {'x', 'y', 'layer', 'kind', 'params', 'note', 'extensions'}
            for p in data['points']
        )


def test_v3_contract(legacy):
    data = migrate_v2_to_v3(legacy)
    data['extensions'] = {'a': [1, 2]}
    data['points'][1]['extensions'] = {'b': 42}
    data['points'][2]['params']['dest_hint'] = {'x': 0, 'y': 1, 'radius': 40}
    assert BagelRoute.from_dict(data, 'custom').to_dict() == data
    for update in [
        {'requires': ['future']},
        {'role': 'room'},
        {'anchors': {'start': None, 'end': None}},
    ]:
        with pytest.raises(ValueError):
            BagelRoute.from_dict(dict(data, **update), 'custom')
    for update in [
        {'x': 4001},
        {'kind': 'action'},
        {'kind': 'keycard_door'},
        {'x': True},
    ]:
        bad = deepcopy(data)
        bad['points'][0].update(update)
        with pytest.raises(ValueError):
            BagelRoute.from_dict(bad, 'custom')


def make_chain(store):
    start = BagelRoutePoint(822, 348, '雅努斯幻境/Custom', 'beacon')
    mid = replace(start, x=842)
    end = replace(start, x=862)
    first = BagelRoute(
        'custom_a',
        '第一段',
        role='entry',
        anchors={'start': 'spawn:janus_video_store', 'end': 'mid'},
        points=[start, mid],
    )
    last = BagelRoute(
        'custom_b',
        '第二段',
        role='segment',
        anchors={'start': 'mid', 'end': 'end'},
        points=[mid, end],
    )
    anchors = {
        key: {
            'x': p.x,
            'y': p.y,
            'layer': p.layer,
            'map_id': first.map_id,
            'name': key,
            'note': '',
            'extensions': {},
        }
        for key, p in [('mid', mid), ('end', end)]
    }
    chain = {
        'schema_version': 1,
        'id': 'chain',
        'name': '链',
        'map_id': first.map_id,
        'mode': 'run',
        'anchors': {'start': first.anchors['start'], 'end': 'end'},
        'segments': [first.ref.to_dict(), last.ref.to_dict()],
    }
    store.save_chains(anchors, [chain], [first, last])
    return anchors, chain, first, last


def test_chain_sync_and_cycle(store):
    anchors, chain, first, last = make_chain(store)
    refs = BagelRouteRef('custom', 'chain', 'chain')
    assert len(store.load_catalog().resolve(refs).points) == 3
    anchors['mid']['x'] = 850
    store.save_chains(anchors, [chain])
    assert store.load_route(first.ref).points[-1].x == 850
    first.points[-1] = replace(first.points[-1], x=851, note='仅本段')
    store.save_custom_route(first.route_id, first.points)
    point = store.load_route(last.ref).points[0]
    assert point.x == 851 and not point.note
    back = last.copy()
    back.route_id = 'custom_back'
    back.anchors = {'start': 'end', 'end': 'mid'}
    back.points = [last.points[-1], point]
    with pytest.raises(ValueError, match='环路'):
        store.save_chains(store.load_assets().anchors, [chain], [back])
    with pytest.raises(ValueError):
        store.save_chains(anchors, [dict(chain, segments=[refs.to_dict()])])


def test_graph_rollback(store, monkeypatch):
    anchors, chain, first, last = make_chain(store)
    before = {p: p.read_bytes() for p in store.data_dir.rglob('*') if p.is_file()}
    write = route_store._atomic_write

    def fail_on_last(path, *args):
        if path == store.chains_path:
            raise OSError('写入失败')
        write(path, *args)

    monkeypatch.setattr(route_store, '_atomic_write', fail_on_last)
    anchors['mid']['x'] = 850
    with pytest.raises(OSError):
        store.save_chains(anchors, [chain])
    assert before == {
        p: p.read_bytes() for p in store.data_dir.rglob('*') if p.is_file()
    }


def test_reject_dangling_anchor_and_rebinding(store):
    anchors, chain, first, last = make_chain(store)
    with pytest.raises(ValueError, match='未登记'):
        store.save_chains({'mid': anchors['mid']}, [])
    first.mode = 'keycard'
    with pytest.raises(ValueError, match='覆盖路线'):
        store.save_chains(anchors, [chain], [first])
    assert store.load_route(first.ref).mode == 'run'


def test_old_long_name_can_be_loaded_and_renamed(store, legacy):
    legacy['name'] = '旧' * 41
    store.custom_dir.mkdir()
    path = store.custom_dir / 'custom_old.route.json'
    path.write_text(json.dumps(legacy), encoding='utf-8')
    route = store.load_route(BagelRouteRef('custom', 'custom_old'))
    assert route.name == legacy['name']
    with pytest.raises(ValueError):
        store.rename_custom_route(route.route_id, legacy['name'])
    store.rename_custom_route(route.route_id, '新名')
    assert store.load_route(route.ref).name == '新名'


def test_id_boundaries():
    assert check_id('pack.v1') == 'pack.v1'
    for invalid in ('a b', 'a..b', '.', '.a', 'a.', 'a/b', 'a:b', r'a\b'):
        with pytest.raises(ValueError):
            check_id(invalid)


def test_corrupt_original_kept_on_backup_failure(store):
    route = store.create_custom_route('损坏原件', 'janus_video_store')
    path = store.custom_dir / f'{route.route_id}.route.json'
    path.write_bytes(b'{')
    with pytest.raises(route_store.BagelRouteConfigError, match='备份'):
        store._write_route(route)
    assert path.read_bytes() == b'{'


def test_rollback_continues_after_replace_failure(store, monkeypatch):
    anchors, chain, first, last = make_chain(store)
    first_path = store.custom_dir / f'{first.route_id}.route.json'
    original = first_path.read_bytes()
    replace_file = route_store.os.replace

    def fail_replace(src, dest):
        if dest == store.chains_path:
            raise OSError('提交失败')
        if src.suffix == '.rollback' and dest.name.startswith(last.route_id):
            raise OSError('还原失败')
        replace_file(src, dest)

    monkeypatch.setattr(route_store.os, 'replace', fail_replace)
    anchors['mid']['x'] = 848
    with pytest.raises(
        route_store.BagelRouteConfigError, match='提交失败.*custom_b.*还原失败'
    ):
        store.save_chains(anchors, [chain])
    assert first_path.read_bytes() == original
