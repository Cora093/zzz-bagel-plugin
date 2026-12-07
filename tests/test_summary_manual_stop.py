"""检查用户手动停止任务时收益摘要照发、每局通知不发。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from one_dragon.base.config.notify_config import NotifyDetailMode, NotifyLifecycleMode

from bagel.stats import OUTCOME_SUCCESS, BagelRunStats


def _app(detail: str = NotifyDetailMode.ERROR_ONLY.value.value) -> tuple[object, MagicMock]:
    """造一个只够跑 _push_summary 的 BagelApp 外壳，返回它和它的 push_service。"""
    from bagel.app import BagelApp

    app = object.__new__(BagelApp)
    app.app_id = 'bagel'
    ctx = MagicMock()
    ctx.run_context.is_app_need_notify.return_value = True
    ctx.run_context.is_context_stop = True
    ctx.notify_config.enable_notify = True
    ctx.notify_config.title = '一条龙运行通知'
    ctx.notify_config.get_app_lifecycle_mode.return_value = NotifyLifecycleMode.START_AND_FINISH.value.value
    ctx.notify_config.get_app_detail_mode.return_value = detail
    app.ctx = ctx

    run_stats = BagelRunStats()
    run_stats.finished_rounds = 1
    run_stats.total_income = 578_700
    run_stats.outcome_counts = {OUTCOME_SUCCESS: 1}
    app._stats = run_stats
    return app, ctx.push_service


def test_manual_stop_pushes_summary() -> None:
    """人工停止（is_context_stop 为真）时收益摘要仍然推送，第一行写停止原因。"""
    app, push_service = _app()
    app._push_summary(SimpleNamespace(success=False, status='人工结束'))

    assert push_service.push_async.call_count == 1
    content = push_service.push_async.call_args.kwargs['content']
    assert '已停止：人工结束' in content
    assert '成功 1 局' in content


def test_manual_stop_without_finished_round_does_not_push() -> None:
    """一局都没跑完时摘要为空，人工停止不推送。"""
    app, push_service = _app()
    app._stats = BagelRunStats()
    app._push_summary(SimpleNamespace(success=False, status='人工结束'))

    assert push_service.push_async.call_count == 0


def test_notify_switch_off_still_skips() -> None:
    """通知总开关关闭时人工停止也不推送。"""
    app, push_service = _app()
    app.ctx.notify_config.enable_notify = False
    app._push_summary(SimpleNamespace(success=False, status='人工结束'))

    assert push_service.push_async.call_count == 0
