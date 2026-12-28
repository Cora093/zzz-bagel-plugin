"""结束条件（按局数 / 指定时刻 / 运行时长）纯时间函数、配置校验、应用路由与设置页单测。"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
from one_dragon.base.operation.operation_base import OperationResult


def test_parse_clock_next_occurrence_and_default_clock() -> None:
    """时刻解析兼容全角冒号；默认整点至少在当前时刻 1 小时之后；已过或正好到点取次日。"""
    from bagel import time_limit

    assert time_limit.parse_clock('1：05') == (1, 5)
    assert time_limit.parse_clock(' 23:59 ') == (23, 59)
    assert time_limit.parse_clock('24:00') is None
    assert time_limit.parse_clock('12:60') is None
    assert time_limit.parse_clock('abc') is None
    assert time_limit.format_clock(7, 5) == '07:05'

    base = datetime(2026, 12, 15, 22, 55, 0)
    assert time_limit.default_clock(base) == (0, 0)
    assert time_limit.default_clock(datetime(2026, 12, 15, 22, 0, 0)) == (23, 0)
    assert time_limit.default_clock(datetime(2026, 12, 15, 23, 30, 0)) == (1, 0)

    assert time_limit.next_occurrence(base, 23, 0) == datetime(2026, 12, 15, 23, 0, 0)
    assert time_limit.next_occurrence(base, 22, 55) == datetime(2026, 12, 16, 22, 55, 0)
    assert time_limit.next_occurrence(base, 9, 0) == datetime(2026, 12, 16, 9, 0, 0)


def test_plan_stop_bounds_and_warnings() -> None:
    """通宵 13 小时与 24 小时均允许启动并标 is_long；指定时刻不足 5 分钟标 is_soon；0.1h 换算为 6 分钟。"""
    from bagel import time_limit
    from bagel.defs import STOP_MODE_CLOCK, STOP_MODE_DURATION, STOP_MODE_OFF

    now = datetime(2026, 12, 15, 20, 0, 0)
    assert time_limit.plan_stop(now, now, STOP_MODE_OFF, '', 2.0) is None

    # 20:00 -> 次日 09:00（13 小时）：允许启动且标 is_long，不拒绝
    overnight = time_limit.plan_stop(now, now, STOP_MODE_CLOCK, '09:00', 2.0)
    assert overnight is not None
    assert overnight.is_long is True and overnight.is_soon is False
    assert overnight.stop_text == '指定时刻 09:00 到点'
    text, warn = time_limit.hint_text(overnight, now)
    assert warn is True and '超过 12 小时' in text

    # 22:55 -> 22:58（3 分钟）：标 is_soon
    late = datetime(2026, 12, 15, 22, 55, 0)
    soon = time_limit.plan_stop(late, late, STOP_MODE_CLOCK, '22:58', 2.0)
    assert soon is not None and soon.is_soon is True and soon.is_long is False
    text, warn = time_limit.hint_text(soon, late)
    assert warn is True and '不足 5 分钟' in text

    # 运行时长 0.1 小时 = 6 分钟；16 小时允许且标 is_long
    short_plan = time_limit.plan_stop(now, now, STOP_MODE_DURATION, '', 0.1)
    assert short_plan is not None and short_plan.planned_seconds == 360
    assert short_plan.stop_text == '运行时长 6 分 已满'
    assert short_plan.is_long is False

    long_plan = time_limit.plan_stop(now, now, STOP_MODE_DURATION, '', 16.0)
    assert long_plan is not None and long_plan.planned_seconds == 16 * 3600
    assert long_plan.is_long is True


def test_config_stop_mode_validation_and_persistence(empty_work_dir: Path) -> None:
    """配置校验只检查当前选中的结束条件，保留未选中模式的旧值；范围 0.1~24 小时。"""
    from bagel.config import BagelConfig
    from bagel.defs import STOP_MODE_CLOCK, STOP_MODE_DURATION, STOP_MODE_OFF

    config = BagelConfig(0, 'test_stop')
    assert config.stop_mode == STOP_MODE_OFF
    config.validate()

    # 指定时刻：全角冒号归一化，13 小时通宵也合法
    config.stop_mode = STOP_MODE_CLOCK
    config.stop_at_time = '9：00'
    assert config.stop_at_time == '09:00'
    config.validate()

    # 非法空时刻拒绝启动，但切回按局数后不拦截
    config.update('stop_at_time', '')
    with pytest.raises(ValueError, match='HH:mm'):
        config.validate()
    config.stop_mode = STOP_MODE_OFF
    config.validate()

    # 运行时长边界：0.1 与 24.0 合法，0.05 与 24.5 拒绝
    config.stop_mode = STOP_MODE_DURATION
    config.max_run_hours = 0.1
    config.validate()
    config.max_run_hours = 24.0
    config.validate()
    with pytest.raises(ValueError, match='0.1 至 24'):
        config.max_run_hours = 0.05
    with pytest.raises(ValueError, match='0.1 至 24'):
        config.max_run_hours = 24.5
    config.update('max_run_hours', 0.05)
    with pytest.raises(ValueError, match='0.1 至 24'):
        config.validate()


def test_app_time_limit_edges_conclusions_and_end_sale(monkeypatch: pytest.MonkeyPatch) -> None:
    """到点路由覆盖全部入口边、终结节点无出边、总结写明到点类型，且最后一局照常结束补卖。"""
    from bagel import app as bagel_app
    from bagel.defs import STOP_MODE_CLOCK, STOP_MODE_DURATION
    from bagel.time_limit import TimeLimitPlan

    app = bagel_app.BagelApp(Mock(), Mock(), Mock())
    app.config = Mock(
        max_success_rounds=1,
        auto_clean_warehouse=True,
        sell_mode='warehouse',
        sell_interval=5,
        clean_filter_groups=Mock(return_value=(('筛选-贵重物品', '筛选-S'),)),
    )
    app._init_network()

    # 节点图校验：「结束时间到」无出边，且全部判定节点到点边均路由到它
    assert '结束时间到' in app._node_map
    assert not app._node_edges_map.get('结束时间到')
    time_sources = {
        src
        for src, edges in app._node_edges_map.items()
        for edge in edges
        if edge.node_to.cn == '结束时间到' and edge.status == app.STATUS_TIME_LIMIT
    }
    assert time_sources == {
        '零携带入场',
        '自动购买房卡',
        '局外失败复位重开',
        '判断成功局数',
        '返回入口',
        '判断连续失败次数',
        '没有门禁卡退出',
        '门禁卡用完结束',
    }

    now = datetime.now()
    past = datetime.fromtimestamp(time.time() - 60)
    future = datetime.fromtimestamp(time.time() + 3600)

    # 启用时间条件且未到点时：不因 max_success_rounds=1 结束，继续下一局
    app._time_limit_plan = TimeLimitPlan(STOP_MODE_DURATION, now, future, '已运行 1 小时', False)
    app.success_rounds = 1
    monkeypatch.setattr(app, '_card_decision', Mock(return_value=(True, app.STATUS_CONTINUE)))
    res_continue = app.decide_success_rounds()
    assert res_continue.is_success and res_continue.status == app.STATUS_CONTINUE

    # 到点后：_last_round() 为真，且 _settle_warehouse 照常触发结束补卖
    app._time_limit_plan = TimeLimitPlan(STOP_MODE_CLOCK, past, past, '已到指定时间 07:00', False)
    assert app._last_round() is True
    captured: dict[str, object] = {}

    class _StubSettle:
        starting = False
        saw_auction_notice = False

        def __init__(self, _ctx, _auto_clean, **kwargs) -> None:
            captured.update(kwargs)
            self.pre_deposit_screenshot = None

        def execute(self) -> OperationResult:
            return OperationResult(True, '已入仓', data={'sale_completed': True, 'sale_coins': 10000})

    monkeypatch.setattr(bagel_app, 'BagelSettleWarehouse', _StubSettle)
    app._settle_warehouse(finishing=True)
    assert captured['sell_due'] is True

    # 仅卖本局到点时仍按本局范围结算，禁止借用仓库结束补卖。
    captured.clear()
    app.config.sell_mode = 'safe'
    app.config.active_sell_items = {'材料': ('C',)}
    app._settle_warehouse(finishing=True)
    assert captured == {'sell_mode': 'safe', 'sell_items': {'材料': ('C',)}}

    # 到点后：门禁卡用完结束准备买卡时也不再买卡，直接走 STATUS_TIME_LIMIT
    monkeypatch.setattr(app, '_card_decision', Mock(return_value=(True, app.STATUS_BUY_CARDS)))
    res_cards = app.finish_cards_out()
    assert res_cards.is_success and res_cards.status == app.STATUS_TIME_LIMIT

    # 终结节点写入 _time_limit_stop_note，_task_conclusion 输出具体到点类型
    app._previous_round_result = res_cards
    finished = app.finish_time_limit()
    assert finished.is_success and finished.status == '已到指定时间 07:00'
    conclusion = app._task_conclusion(OperationResult(True, finished.status))
    assert conclusion == '结束原因：指定时刻 ' + f'{past:%H:%M}' + ' 到点'


@pytest.mark.usefixtures('readonly_routes', 'controls_only')
def test_settings_three_way_stop_condition_ui_and_timer(
    empty_work_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """设置页结束条件三选一面板切换、输入记忆保留、启动检查联动与定时器显隐启停。"""
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid

    from bagel.config import BagelConfig
    from bagel.defs import STOP_MODE_CLOCK, STOP_MODE_DURATION, STOP_MODE_OFF
    from bagel.gui import setting_interface

    app = QApplication.instance() or QApplication(['bagel-test', '-platform', 'offscreen'])
    config = BagelConfig(0, 'test_stop_ui')
    ctx = Mock()
    ctx.run_context.get_config.return_value = config
    ctx.get_plugin_data_dir.return_value = empty_work_dir / 'bagel'

    # 固定墙钟在 20:00，避免测试受真实系统时刻影响
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 15, 20, 0, 0)

    monkeypatch.setattr(setting_interface, 'datetime', _FixedDatetime)

    page = setting_interface.BagelSettingInterface(ctx)
    try:
        # 复现宿主 PageStackWrapper 先 push/show 触发 showEvent、再调 on_interface_shown 懒构建内容的顺序
        page.show()
        app.processEvents()
        page.hide()
        app.processEvents()
        page.on_interface_shown()
        app.processEvents()
        app.processEvents()

        # 默认按局数，分段顺序为：按局数 / 运行时长 / 指定时刻；只显示局数面板，定时器不启动
        assert list(page.stop_mode_segment.items.keys()) == [STOP_MODE_OFF, STOP_MODE_DURATION, STOP_MODE_CLOCK]
        assert page.stop_mode_segment.currentRouteKey() == STOP_MODE_OFF
        assert not page.stop_rounds_pane.isHidden()
        assert page.stop_clock_pane.isHidden() and page.stop_duration_pane.isHidden()
        assert not page._time_hint_timer.isActive()

        # 不限局数仍用 0 保存，切换结束条件后可以恢复刚才的目标。
        assert page.limit_rounds.isChecked() and page.success_count.minimum() == 1
        page.success_count.setValue(8)
        assert config.max_success_rounds == 8
        page.unlimited_rounds.click()
        assert config.max_success_rounds == 0 and not page.success_count.isEnabled()
        page.stop_mode_segment.setCurrentItem(STOP_MODE_DURATION)
        page.stop_mode_segment.setCurrentItem(STOP_MODE_OFF)
        assert page.unlimited_rounds.isChecked() and config.max_success_rounds == 0
        page.limit_rounds.click()
        assert page.success_count.isEnabled() and config.max_success_rounds == 8

        # 其他账号已保存的 0 应直接选中「不限局数」，不能写回上一账号的目标。
        other = BagelConfig(1, 'test_stop_ui')
        other.max_success_rounds = 0
        ctx.run_context.get_config.return_value = other
        page.init_config()
        assert page.unlimited_rounds.isChecked() and not page.success_count.isEnabled()
        assert other.max_success_rounds == 0
        page.limit_rounds.click()
        assert other.max_success_rounds == 1
        ctx.run_context.get_config.return_value = config
        page.init_config()
        assert page.limit_rounds.isChecked() and page.success_count.value() == 8

        # 切到指定时刻：自动填默认整点 21:00，再改为次日 09:00（13 小时）触发警告并同步顶部启动检查
        page.stop_mode_segment.setCurrentItem(STOP_MODE_CLOCK)
        app.processEvents()
        assert config.stop_mode == STOP_MODE_CLOCK
        assert config.stop_at_time == '21:00'
        assert page.clock_minute.text() == '00'
        for minute in ('15', '30', '45', '00'):
            page.clock_minute.stepUp()
            assert page.clock_minute.text() == minute
        assert config.stop_at_time == '22:00'
        assert page.stop_rounds_pane.isHidden() and not page.stop_clock_pane.isHidden()
        assert page.clock_warn.isHidden()

        page.clock_hour.setValue(9)
        page.clock_minute.setValue(0)
        assert config.stop_at_time == '09:00'
        assert not page.clock_warn.isHidden() and '超过 12 小时' in page.clock_warn.text()
        check_texts = [row.findChildren(setting_interface.BodyLabel)[0].text() for row in page.start_check._rows]
        assert any('结束条件：' in t and '超过 12 小时' in t for t in check_texts)

        # 切到运行时长：默认 2.0h，改 16.0h 同样标警；再切回指定时刻仍保留 09:00
        page.stop_mode_segment.setCurrentItem(STOP_MODE_DURATION)
        app.processEvents()
        assert config.stop_mode == STOP_MODE_DURATION and config.max_run_hours == 2.0
        assert not page.stop_duration_pane.isHidden() and page.stop_clock_pane.isHidden()
        page.max_run_hours.setValue(16.0)
        assert not page.duration_warn.isHidden() and '超过 12 小时' in page.duration_warn.text()

        page.stop_mode_segment.setCurrentItem(STOP_MODE_CLOCK)
        app.processEvents()
        assert page.clock_hour.value() == 9 and page.clock_minute.value() == 0

        # 页面显示时在时间模式下启动定时器，隐藏后立即停止
        page.show()
        app.processEvents()
        assert page._time_hint_timer.isActive()
        page.hide()
        app.processEvents()
        assert not page._time_hint_timer.isActive()
    finally:
        app.processEvents()
        app.processEvents()
        if isValid(page):
            page.close()
            page.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
