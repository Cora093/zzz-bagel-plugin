"""贝果的推送规则与文案：每局通知和任务结束的收益摘要，全部遵从一条龙「通知设置」。

「节点」下拉框管每局通知，「应用」下拉框管收益摘要；贝果不另设开关。
规则与框架节点通知一致，见 ``docs/stats.md`` 的「推送」一节。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from one_dragon.base.config.notify_config import NotifyDetailMode, NotifyLifecycleMode

from . import const
from .route.route_model import KIND_LABELS
from .route.route_stats import MODE_LABELS, failure_category
from .stats import (
    OUTCOME_FAILED,
    OUTCOME_SUCCESS,
    format_duration,
    format_red,
    format_red_names,
    format_value,
    red_counts,
)

if TYPE_CHECKING:
    from .route.route_stats import BagelRouteRecord
    from .stats import BagelRound

REASON_MAX: int = 60
"""每局通知里失败原因最多保留的字数。"""

SUMMARY_OFF: str = 'off'
SUMMARY_POOL: str = 'pool'
SUMMARY_PUSH: str = 'push'


def round_plan(detail_mode: str, failed: bool, merge_error_immediate: bool) -> tuple[bool, bool]:
    """按「节点」设置决定一局的通知怎么发，规则与框架节点通知相同。

    Args:
        detail_mode: 贝果的「节点」模式。
        failed: 本局是否失败。
        merge_error_immediate: 「合并模式失败节点立即通知」是否打开。

    Returns:
        （是否放进通知池, 是否立即推送）。放进通知池的消息在合并模式下随结束通知一起发，
        其他模式下只用于结束通知取最后一张图。
    """
    if detail_mode == NotifyDetailMode.OFF.value.value:
        return False, False
    if detail_mode == NotifyDetailMode.ERROR_ONLY.value.value:
        return failed, failed
    if detail_mode == NotifyDetailMode.MERGE.value.value:
        return True, failed and merge_error_immediate
    return True, True


def summary_plan(lifecycle_mode: str, detail_mode: str) -> str:
    """按「应用」设置决定收益摘要怎么发：关闭不发；「节点」为合并时随结束通知合并，否则立即发。"""
    if lifecycle_mode == NotifyLifecycleMode.OFF.value.value:
        return SUMMARY_OFF
    if detail_mode == NotifyDetailMode.MERGE.value.value:
        return SUMMARY_POOL
    return SUMMARY_PUSH


def round_text(
    finished: BagelRound,
    record: BagelRouteRecord | None,
    spawn_name: str | None,
    task_lines: list[str],
    consecutive_failures: int,
    max_failures: int,
) -> str:
    """每局通知的正文。

    Args:
        finished: 收尾的这一局，结果须为成功或失败局。
        record: 这一局的路线数据记录；写记录出错时为 None，正文少写地图和失败位置。
        spawn_name: 出生点名称；没识别到时为 None。
        task_lines: 本次任务累计的局数、用时和收益，取自收益统计。
        consecutive_failures: 当前连续失败局数。
        max_failures: 连续失败上限。
    """
    failed = finished.outcome == OUTCOME_FAILED
    lines = [f'{const.APP_NAME} · 第 {finished.attempt} 次入场 · {"失败" if failed else "成功"}']
    if record is not None:
        lines.append(' · '.join([
            record.map_id or '未知地图', MODE_LABELS.get(record.mode, record.mode), record.difficulty,
            spawn_name or '未识别出生点',
        ]))
    if finished.room is not None:
        lines.append(f'房间：{finished.room} · {"用卡 1" if finished.card_used else "未刷门"}')
    if not failed:
        lines.append(f'本局：调查收益 {format_value(finished.income)} · 用时 {format_duration(finished.seconds)}')
        red = (format_red_names(finished.red_names) if finished.red_names is not None
               else format_red(red_counts(finished.items)))
        lines.append(f'红色物品：{red}')
        if task_lines:
            lines.append(f'本次任务：{task_lines[0]}')
            lines.extend(task_lines[1:])
        return '\n'.join(lines)
    if record is not None:
        where = ''
        if record.fail_point is not None and record.fail_kind is not None:
            where = f'，停在第 {record.fail_point + 1} 点（{KIND_LABELS.get(record.fail_kind, record.fail_kind)}）'
        lines.append(f'失败：{failure_category(record)}{where}')
        if record.fail_reason:
            lines.append(f'原因：{record.fail_reason.split("；")[0][:REASON_MAX]}')
    if finished.red_names is not None:
        lines.append(f'红色物品：{format_red_names(finished.red_names)}')
    lines.append(f'连续失败 {consecutive_failures}/{max_failures} · 本局用时 {format_duration(finished.seconds)}')
    return '\n'.join(lines)


def watched_text(finished: BagelRound) -> str:
    """单局提醒与任务汇总使用同一份逐格命中记录。"""
    if not finished.watch_hits:
        return ''
    return '🎉 获得关注物品！\n\n' + format_red_names(finished.watch_hits)


def is_notified_outcome(outcome: str) -> bool:
    """只有成功局和失败局发每局通知；直接重开和未完成的局不发。"""
    return outcome in (OUTCOME_SUCCESS, OUTCOME_FAILED)
