"""检查每局通知与收益摘要按一条龙通知设置的发送规则，以及每局通知的正文。"""

from datetime import datetime

import pytest
from one_dragon.base.config.notify_config import NotifyDetailMode, NotifyLifecycleMode

from bagel.defs import DIFFICULTY_HAZARD, MODE_KEYCARD, MODE_RUN
from bagel.notify import (
    SUMMARY_OFF,
    SUMMARY_POOL,
    SUMMARY_PUSH,
    is_notified_outcome,
    round_plan,
    round_text,
    summary_plan,
)
from bagel.operation.operation import BagelOperation
from bagel.route.route_stats import BagelRouteRecord
from bagel.stats import (
    OUTCOME_FAILED,
    OUTCOME_SUCCESS,
    OUTCOME_UNFINISHED,
    OUTCOME_UNSUPPORTED,
    QUALITY_RED,
    BagelItemRecord,
    BagelRound,
)

OFF = NotifyDetailMode.OFF.value.value
ERROR_ONLY = NotifyDetailMode.ERROR_ONLY.value.value
ALL = NotifyDetailMode.ALL.value.value
MERGE = NotifyDetailMode.MERGE.value.value


@pytest.mark.parametrize(('mode', 'failed', 'immediate', 'expected'), [
    (OFF, False, True, (False, False)),
    (OFF, True, True, (False, False)),
    (ERROR_ONLY, False, True, (False, False)),
    (ERROR_ONLY, True, False, (True, True)),
    (ALL, False, False, (True, True)),
    (ALL, True, False, (True, True)),
    (MERGE, False, True, (True, False)),
    (MERGE, True, True, (True, True)),
    (MERGE, True, False, (True, False)),
])
def test_round_plan(mode: str, failed: bool, immediate: bool, expected: tuple[bool, bool]) -> None:
    """节点设置决定每局通知：仅失败只发失败局，合并时失败局看立即通知开关。"""
    assert round_plan(mode, failed, immediate) == expected


def test_summary_plan() -> None:
    """收益摘要看「应用」：关闭不发；节点为合并时进通知池，否则立即发。"""
    for detail in (OFF, ERROR_ONLY, ALL, MERGE):
        assert summary_plan(NotifyLifecycleMode.OFF.value.value, detail) == SUMMARY_OFF
    for lifecycle in (NotifyLifecycleMode.FINISH_ONLY.value.value, NotifyLifecycleMode.START_AND_FINISH.value.value):
        assert summary_plan(lifecycle, OFF) == SUMMARY_PUSH
        assert summary_plan(lifecycle, ERROR_ONLY) == SUMMARY_PUSH
        assert summary_plan(lifecycle, MERGE) == SUMMARY_POOL


def test_notified_outcomes() -> None:
    """直接重开和未完成的局不发每局通知。"""
    assert is_notified_outcome(OUTCOME_SUCCESS)
    assert is_notified_outcome(OUTCOME_FAILED)
    assert not is_notified_outcome(OUTCOME_UNSUPPORTED)
    assert not is_notified_outcome(OUTCOME_UNFINISHED)


def _record(mode: str, outcome: str, fail: tuple[str, int | None, str | None, str] | None = None) -> BagelRouteRecord:
    """只填正文用得到的字段；``fail`` 为（失败状态, 点序号, 点类型, 原因）。"""
    return BagelRouteRecord(
        ended_at=datetime.now().astimezone().isoformat(), instance=1, plugin_version='0.8.0',
        mode=mode, difficulty=DIFFICULTY_HAZARD, map_id='城郊幻境', spawn_id='bunless_bae_town_east',
        route_source=None, route_id=None, route_name=None, route_version=None,
        room_id=None, card_used=False, outcome=outcome, seconds=112, route_seconds=80, income=0,
        sold=False, safe_capacity=9,
        fail_status=fail[0] if fail else None, fail_reason=fail[3] if fail else None,
        fail_point=fail[1] if fail else None, fail_kind=fail[2] if fail else None,
    )


def test_success_text_keycard() -> None:
    """成功局写地图、模式、出生点、房间与用卡、本局收益、红色物品和任务累计。"""
    finished = BagelRound(
        attempt=37, started=0, income=520_000, outcome=OUTCOME_SUCCESS, seconds=250,
        items=[BagelItemRecord('装备', QUALITY_RED, 1)], room='风蚀公路汽车旅馆二层', card_used=True,
    )
    text = round_text(
        finished, _record(MODE_KEYCARD, OUTCOME_SUCCESS), '野人镇_东',
        ['成功 15 局 · 失败 1 局 · 用时 1h12m', '调查收益合计 7.42M（每小时约 6.18M）'], 0, 3,
    )
    assert text.splitlines() == [
        '贝果计划 · 第 37 次入场 · 成功',
        '城郊幻境 · 开房卡 · 高危 · 野人镇_东',
        '房间：风蚀公路汽车旅馆二层 · 用卡 1',
        '本局：调查收益 520.0K · 用时 4m10s',
        '红色物品：装备 ×1',
        '本次任务：成功 15 局 · 失败 1 局 · 用时 1h12m',
        '调查收益合计 7.42M（每小时约 6.18M）',
    ]


def test_failure_text_run() -> None:
    """失败局写失败分类与停下的点、原因第一段和连续失败；跑刀没有房间行。"""
    finished = BagelRound(attempt=38, started=0, income=0, outcome=OUTCOME_FAILED, seconds=112)
    record = _record(MODE_RUN, OUTCOME_FAILED, (
        BagelOperation.STATUS_ROUND_FAILED, 6, 'beacon', '贝果局内流程失败：定位丢失超过 10 秒；坐标 (1,2)',
    ))
    text = round_text(finished, record, None, [], 1, 3)
    assert text.splitlines() == [
        '贝果计划 · 第 38 次入场 · 失败',
        '城郊幻境 · 跑刀 · 高危 · 未识别出生点',
        '失败：导航，停在第 7 点（途径点）',
        '原因：贝果局内流程失败：定位丢失超过 10 秒',
        '连续失败 1/3 · 本局用时 1m52s',
    ]


def test_failure_text_without_record() -> None:
    """写记录出错时正文少写地图和失败位置，仍能发出。"""
    finished = BagelRound(attempt=3, started=0, outcome=OUTCOME_FAILED, seconds=30, room='无力野人镇芝邦邦餐厅')
    assert round_text(finished, None, None, [], 2, 3).splitlines() == [
        '贝果计划 · 第 3 次入场 · 失败',
        '房间：无力野人镇芝邦邦餐厅 · 未刷门',
        '连续失败 2/3 · 本局用时 30s',
    ]
