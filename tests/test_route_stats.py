"""检查路线历史从写入到按出生点汇总的结果。"""

import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest

from bagel.defs import DIFFICULTY_HARD, DIFFICULTY_HAZARD, MODE_KEYCARD, MODE_RUN
from bagel.route.route_model import BagelRoute
from bagel.route.route_stats import (
    RECORD_VERSION,
    BagelRouteRecord,
    BagelRouteRecorder,
    report_lines,
    route_version,
)
from bagel.route.route_store import BagelRouteStore
from bagel.stats import (
    OUTCOME_FAILED,
    OUTCOME_SUCCESS,
    OUTCOME_UNSUPPORTED,
    BagelContainerStat,
    BagelRunStats,
    parse_value,
)


def _record(
    now: datetime, map_id: str, mode: str, difficulty: str, spawn_id: str | None, outcome: str,
    route: BagelRoute | None = None, room_id: str | None = None, card_used: bool = False,
    seconds: float = 60, income: int | None = 1000, safe_capacity: int | None = None,
    fail: tuple[str, int | None, str | None] | None = None,
    containers: list[BagelContainerStat] | None = None,
) -> BagelRouteRecord:
    """按需填字段的一局记录；``fail`` 为（失败状态, 停下的点序号, 点类型）。"""
    return BagelRouteRecord(
        ended_at=now.isoformat(), instance=1, plugin_version='0.8.0',
        mode=mode, difficulty=difficulty, map_id=map_id,
        spawn_id=spawn_id,
        route_source=route.source if route is not None else None,
        route_id=route.route_id if route is not None else None,
        route_name=route.name if route is not None else None,
        route_version=route_version(route) if route is not None else None,
        room_id=room_id, card_used=card_used, outcome=outcome, seconds=seconds,
        route_seconds=None if route is None else seconds - 30, income=income, sold=False,
        safe_capacity=safe_capacity,
        fail_status=fail[0] if fail is not None else None,
        fail_reason='测试' if fail is not None else None,
        fail_point=fail[1] if fail is not None else None,
        fail_kind=fail[2] if fail is not None else None,
        containers=containers or [],
    )


def test_keycard_history_skips_bad_bytes_and_v1_records(tmp_path: Path) -> None:
    """损坏字节和旧 v1 记录均被忽略并在 prune 时清理，不影响同出生点多房间汇总。"""
    ctx = Mock()
    catalog = BagelRouteStore(ctx, tmp_path).load_catalog()
    history = BagelRouteRecorder(ctx, tmp_path / 'records.jsonl')
    now = datetime.now().astimezone()
    old_v1 = {
        'version': 1, 'ended_at': now.isoformat(), 'instance': 1, 'map_id': '城郊幻境', 'spawn_id': None,
        'route_source': None, 'route_id': None, 'route_name': None, 'route_version': None,
        'outcome': OUTCOME_UNSUPPORTED, 'seconds': 60, 'income': 0, 'red': {},
    }
    history.path().write_text(json.dumps(old_v1, ensure_ascii=False) + '\n', encoding='utf-8')

    names = []
    for room_id in ('bunless_zhibangbang', 'bunless_storage_2f'):
        route = catalog.keycard_route(room_id, 'bunless_bae_town_east')
        assert route is not None
        history.append(_record(
            now, '城郊幻境', MODE_KEYCARD, DIFFICULTY_HAZARD, route.spawn_id, OUTCOME_SUCCESS,
            route=route, room_id=room_id, card_used=True,
        ))
        names.append(route.name)
        if len(names) == 1:
            with history.path().open('ab') as file:
                file.write(b'\xff\n')

    records = history.load(now)
    assert len(records) == 2
    history.prune(now)
    raw = history.path().read_bytes()
    assert b'\xff' not in raw and len(raw.decode('utf-8').splitlines()) == 2
    assert history.load(now) == records
    lines = report_lines(records, catalog)
    assert lines[0].startswith('城郊幻境 · 开房卡 · 高危 · ') and '2 局' in lines[0]
    for name in names:
        assert any(name in line and '1 局 · 成功率 100%' in line for line in lines)


def test_groups_split_by_mode_difficulty_and_spawn_visibility(tmp_path: Path) -> None:
    """按地图/模式/难度分组并独立统计重开均值；困难组仅列困难可见出生点。"""
    catalog = BagelRouteStore(Mock(), tmp_path).load_catalog()
    now = datetime.now().astimezone()
    records = [
        _record(now, '城郊幻境', MODE_RUN, DIFFICULTY_HAZARD, None, OUTCOME_UNSUPPORTED, seconds=100, income=0),
        _record(now, '城郊幻境', MODE_KEYCARD, DIFFICULTY_HAZARD, None, OUTCOME_UNSUPPORTED, seconds=200, income=0),
        _record(now, '黑水基地', MODE_RUN, DIFFICULTY_HAZARD, None, OUTCOME_FAILED),
        _record(now, '黑水基地', MODE_RUN, DIFFICULTY_HARD, None, OUTCOME_FAILED),
    ]
    headers = [line for line in report_lines(records, catalog) if ' · 近 ' in line]
    assert [line.split(' · 近 ')[0] for line in headers] == [
        '城郊幻境 · 跑刀 · 高危', '城郊幻境 · 开房卡 · 高危', '黑水基地 · 跑刀 · 困难', '黑水基地 · 跑刀 · 高危',
    ]
    assert '直接重开平均 1m40s（1 局）' in headers[0]
    assert '直接重开平均 3m20s（1 局）' in headers[1]

    hard_lines = report_lines([_record(now, '黑水基地', MODE_RUN, DIFFICULTY_HARD, None, OUTCOME_FAILED)], catalog)
    hard = {spawn.name for spawn in catalog.spawns if spawn.map_id == '黑水基地' and spawn.appears_in(DIFFICULTY_HARD)}
    absent = {spawn.name for spawn in catalog.spawns if spawn.map_id == '黑水基地'} - hard
    assert absent
    listed = {line.split(' · ')[0] for line in hard_lines[1:]}
    assert listed <= hard and not (listed & absent)


def test_run_stats_keycard_lines() -> None:
    """开房卡局的日志写房间和是否用卡，摘要写用卡和买卡张数；跑刀局不写。"""
    run = BagelRunStats()
    with patch('bagel.stats.log') as log:
        run.start_round(1)
        run.set_outcome(OUTCOME_SUCCESS)
        run.finish_round()
        assert '开房卡' not in '\n'.join(run.summary_lines(rally=False))
        run.start_round(2)
        run.set_keycard('风蚀公路汽车旅馆二层', True)
        run.set_outcome(OUTCOME_SUCCESS)
        run.finish_round()
        run.start_round(3)
        run.set_keycard('无力野人镇芝邦邦餐厅', False)
        run.set_outcome(OUTCOME_FAILED)
        run.finish_round()
    rounds = [call.args[0] % call.args[1:] for call in log.info.call_args_list]
    assert ' · 成功 · 调查收益' in rounds[0]
    assert ' · 成功 · 风蚀公路汽车旅馆二层 · 用卡 1 · ' in rounds[1]
    assert ' · 失败局 · 无力野人镇芝邦邦餐厅 · 未刷门 · ' in rounds[2]
    run.record_cards_bought(3)
    summary = run.summary_lines(rally=False)
    assert '开房卡：用卡 1 张 · 买卡 3 张' in summary
    assert '风蚀公路汽车旅馆二层 · 刷卡 1 次 · 成功 1 局' in summary
    assert '无力野人镇芝邦邦餐厅' not in '\n'.join(summary)


def test_failures_and_containers_in_route_row(tmp_path: Path) -> None:
    """路线行带失败分类；容器明细只进记录、不进汇总日志，写入再读回后不丢。"""
    catalog = BagelRouteStore(Mock(), tmp_path).load_catalog()
    route = catalog.keycard_route('bunless_zhibangbang', 'bunless_bae_town_east')
    assert route is not None
    now = datetime.now().astimezone()
    safe = BagelContainerStat(point=4, kind='electronic_safe', seconds=30, income=180_000)
    bag = BagelContainerStat(point=2, kind='briefcase', seconds=20, income=1_000, low_yield=True)
    common: dict[str, Any] = {'route': route, 'room_id': 'bunless_zhibangbang', 'safe_capacity': 9}
    history = BagelRouteRecorder(Mock(), tmp_path / 'records.jsonl')
    for _ in range(5):
        history.append(_record(now, '城郊幻境', MODE_KEYCARD, DIFFICULTY_HAZARD, route.spawn_id, OUTCOME_SUCCESS,
                               card_used=True, income=200_000, containers=[bag, safe], **common))
    history.append(_record(now, '城郊幻境', MODE_KEYCARD, DIFFICULTY_HAZARD, route.spawn_id, OUTCOME_FAILED,
                           fail=('贝果撤离失败', 3, 'beacon'), income=0, **common))
    history.append(_record(now, '城郊幻境', MODE_KEYCARD, DIFFICULTY_HAZARD, route.spawn_id, OUTCOME_FAILED,
                           fail=('贝果局内流程失败', 3, 'beacon'), income=0, **common))
    history.append(_record(now, '城郊幻境', MODE_KEYCARD, DIFFICULTY_HAZARD, None, OUTCOME_UNSUPPORTED,
                           seconds=20, income=0))
    records = history.load(now)
    assert records[0].containers == [bag, safe]
    lines = report_lines(records, catalog)
    assert lines[0].endswith(' · 安全箱 9 格')
    row = next(index for index, line in enumerate(lines) if route.name in line)
    assert '成功率 71%（导航 1、阵亡 1）' in lines[row]
    assert not any('公文包' in line or '电子保险箱' in line for line in lines)


@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        ('0', 0),
        ('0.0K', 0),
        ('3476500', 3_476_500),
        ('1,220,000', 1_220_000),
        ('198.5K', 198_500),
        ('198.5k', 198_500),
        ('1.25M', 1_250_000),
        ('收益：198.5K 元', 198_500),
        ('获得 3,476,500 齿轮硬币', 3_476_500),
        ('198.5K.', 198_500),
        ('1.2.3K', None),
        ('.5K', None),
        ('-100', None),
        ('- 100', None),
        ('-1.5K', None),
        ('−100', None),
        ('100.K', None),
        ('100.', None),
        ('9' * 400, None),
        ('9' * 308 + 'K', None),
        ('', None),
        ('无数字', None),
    ],
)
def test_parse_value_boundaries(text: str, expected: int | None) -> None:
    """收益数字解析保留合法格式，拦截畸形小数、负数和溢出串。"""
    assert parse_value(text) == expected


@pytest.mark.parametrize(
    'patch_fields',
    [
        {'seconds': True},
        {'seconds': '60'},
        {'seconds': float('nan')},
        {'seconds': float('inf')},
        {'route_seconds': float('-inf')},
        {'income': '1000'},
        {'income': False},
        {'map_id': 123},
        {'map_id': ['城郊幻境']},
        {'ended_at': 20261223},
        {'safe_capacity': '9'},
        {'card_used': 1},
        {'red': {'装备': '1'}},
        {'containers': 'bad'},
        {'containers': [{'point': '0', 'kind': 'briefcase', 'seconds': 10, 'income': 100}]},
        {'containers': [{'point': 0, 'kind': 'briefcase', 'seconds': float('nan'), 'income': 100}]},
    ],
)
def test_route_record_from_json_rejects_bad_field_types(
    tmp_path: Path, patch_fields: dict[str, Any],
) -> None:
    """字段类型损坏的记录在 from_json 阶段抛 ValueError，load 跳过后不影响 report_lines。"""
    now = datetime.now().astimezone()
    good = _record(now, '城郊幻境', MODE_RUN, DIFFICULTY_HAZARD, None, OUTCOME_UNSUPPORTED, seconds=60, income=1000)
    payload = {'version': RECORD_VERSION, **asdict(good), **patch_fields}
    with pytest.raises(ValueError):
        BagelRouteRecord.from_json(payload)

    catalog = BagelRouteStore(Mock(), tmp_path).load_catalog()
    history = BagelRouteRecorder(Mock(), tmp_path / 'bad_types.jsonl')
    history.append(good)
    with history.path().open('a', encoding='utf-8') as file:
        file.write(json.dumps(payload, ensure_ascii=False, allow_nan=True) + '\n')
    loaded = history.load(now)
    assert loaded == [good]
    lines = report_lines(loaded, catalog)
    assert lines and lines[0].startswith('城郊幻境 · 跑刀 · 高危 · ')
