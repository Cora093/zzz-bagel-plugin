"""检查路线历史从写入到按出生点汇总的结果。"""

from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

from bagel.route.route_stats import (
    BagelRouteRecord,
    BagelRouteRecorder,
    report_lines,
    route_version,
)
from bagel.route.route_store import BagelRouteStore
from bagel.stats import OUTCOME_SUCCESS


def test_keycard_history_with_bad_line(tmp_path: Path) -> None:
    """同一出生点跑两个房间，中间一条坏记录不影响两条路线的局数。"""
    ctx = Mock()
    catalog = BagelRouteStore(ctx, tmp_path).load_catalog()
    history = BagelRouteRecorder(ctx, tmp_path / 'records.jsonl')
    now = datetime.now().astimezone()
    names = []
    for room_id in ('bunless_zhibangbang', 'bunless_storage_2f'):
        route = catalog.keycard_route(room_id, 'bunless_bae_town_east')
        assert route is not None
        history.append(BagelRouteRecord(
            now.isoformat(), 1, '城郊幻境', route.spawn_id, route.source, route.route_id, route.name,
            route_version(route), OUTCOME_SUCCESS, 60, 1000,
        ))
        names.append(route.name)
        if len(names) == 1:
            with history.path().open('ab') as file:
                file.write(b'\xff\n')

    records = history.load(now)
    history.prune(now)
    assert b'\xff' not in history.path().read_bytes()
    assert history.load(now) == records
    lines = report_lines(records, catalog)
    assert '2 局' in lines[0]
    for name in names:
        assert any(name in line and '1 局 · 成功率 100%' in line for line in lines)
