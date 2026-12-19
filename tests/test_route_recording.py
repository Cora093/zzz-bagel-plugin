"""路线录制、写盘和试跑保持相同的输入与路线约束。"""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from bagel.route import route_recorder
from bagel.route.route_model import (
    BEACON,
    KEYCARD_DOOR,
    SEGMENT_ROOM,
    BagelKeycardTag,
    BagelRoutePoint,
    BagelSpawnPoint,
)
from bagel.route.route_store import BagelRouteConfigError, BagelRouteStore


def test_run_route_cannot_record_or_trial_keycard_door(tmp_path: Path) -> None:
    store = BagelRouteStore(Mock(), data_dir=tmp_path)
    catalog = store.load_catalog()
    spawn = catalog.spawns[0]
    points = [BagelRoutePoint(spawn.x, spawn.y, spawn.layer, kind) for kind in (BEACON, KEYCARD_DOOR)]
    with pytest.raises(ValueError, match='房卡门'):
        store.create_custom_route('录制跑刀', spawn.spawn_id, points, activate=True)
    assert not list(store.custom_dir.glob('*.route.json'))
    assert store.load_catalog().active == catalog.active

    # 模拟升级前留下的文件。仍能读出来编辑，试跑要先拒绝。
    route = store.create_custom_route('录制跑刀', spawn.spawn_id)
    data = route.to_dict()
    data['points'] = [point.to_dict() for point in points]
    store.custom_dir.joinpath(f'{route.route_id}.route.json').write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(BagelRouteConfigError, match='房卡门'):
        store.trial_route(route.ref)

    # 合法房间段和拼接后的入口试跑都有房卡门。
    room = next(item for item in catalog.rooms if item.initial_entry_routes)
    selection = catalog.keycard_selection(room.room_id)
    for ref in (selection.room, next(iter(selection.entries.values()))):
        assert ref is not None
        assert any(point.kind == KEYCARD_DOOR for point in store.trial_route(ref).points)


@pytest.mark.parametrize('room_segment', [False, True])
def test_route_rejects_foreign_point_but_allows_other_layer(tmp_path: Path, room_segment: bool) -> None:
    store = BagelRouteStore(Mock(), data_dir=tmp_path)
    catalog = store.load_catalog()
    room = catalog.rooms[0]
    anchor = room.as_spawn() if room_segment else catalog.spawns[0]
    tag = BagelKeycardTag(room.room_id, SEGMENT_ROOM) if room_segment else None
    spawn_id = '' if room_segment else anchor.spawn_id
    start = BagelRoutePoint(anchor.x, anchor.y, anchor.layer, BEACON)
    end = BagelRoutePoint(anchor.x, anchor.y, anchor.layer, KEYCARD_DOOR if room_segment else BEACON)
    bad = [start, BagelRoutePoint(12, 34, '其他地图/分层', BEACON), end]
    good = [start, BagelRoutePoint(12, 34, f'{anchor.map_id}/另一层', BEACON), end]

    with pytest.raises(ValueError, match='第 2 点.*其他地图'):
        store.create_custom_route('跨图', spawn_id, bad, keycard=tag)
    assert not list(store.custom_dir.glob('*.route.json'))
    route = store.create_custom_route('跨层', spawn_id, good, keycard=tag)
    with pytest.raises(ValueError, match='第 2 点.*其他地图'):
        store.save_custom_route(route.route_id, bad)
    assert store.trial_route(route.ref).points == good

    # 直接放入旧文件，确认读取保留原始坏点，试跑和开启都会被拦截。
    route.points = bad
    path = store.custom_dir / f'{route.route_id}.route.json'
    path.write_text(json.dumps(route.to_dict()), encoding='utf-8')
    assert store.load_route(route.ref).points == bad
    with pytest.raises(BagelRouteConfigError, match='第 2 点.*其他地图'):
        store.trial_route(route.ref)
    with pytest.raises(BagelRouteConfigError, match='第 2 点.*其他地图'):
        if room_segment:
            store.set_keycard_route(room.room_id, None, route.ref)
        else:
            store.set_active_route(spawn_id, route.ref)
    assert store.save_custom_route(route.route_id, good).points == good


def test_recording_discards_pending_keys_on_focus_loss(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = BagelSpawnPoint('spawn', '出生点', '地图/分层', 0, 0, 10)
    recorder = route_recorder.BagelPointRecorder(Mock(), '录制', spawn)
    listener = Mock()
    focused = Mock(return_value=True)
    monkeypatch.setattr(route_recorder.keyboard, 'Listener', listener)
    monkeypatch.setattr(route_recorder, 'is_foreground', focused)
    recorder._start_key_listener(123)
    press = listener.call_args.kwargs['on_press']
    press(route_recorder.keyboard.KeyCode.from_char('1'))
    recorder._drain_presses(123, spawn.layer, (0, 0))
    assert len(recorder.route.points) == 1

    # 有效退格尚未取得定位就失焦，应用其他窗口的按键也不能更改路线。
    press(route_recorder.keyboard.Key.backspace)
    focused.return_value = False
    recorder._drain_presses(123, spawn.layer, (0, 0))
    press(route_recorder.keyboard.Key.backspace)
    press(route_recorder.keyboard.KeyCode.from_char('2'))
    focused.return_value = True
    press(route_recorder.keyboard.KeyCode.from_char('7'))
    press(route_recorder.keyboard.KeyCode.from_char('2'))
    recorder._drain_presses(123, spawn.layer, (5, 1))
    assert [point.kind for point in recorder.route.points] == [BEACON, 'electronic_safe']
