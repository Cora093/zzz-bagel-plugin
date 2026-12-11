"""自动合成高速迷宫存盘：纯 OCR/模板点击约定、状态流转、出售计数绑定与先买房卡后合成顺序。"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.base.operation.operation_round_result import (
    OperationRoundResult,
    OperationRoundResultEnum,
)
from one_dragon.utils import os_utils

REPO_DIR = Path(__file__).resolve().parents[1]
CRAFT_MODULE_PATH = REPO_DIR / 'bagel' / 'operation' / 'craft_disk.py'


@pytest.fixture
def empty_work_dir(tmp_path: Path) -> Iterator[Path]:
    """配置文件写进临时工作目录，不碰本机配置。"""
    entry = str(REPO_DIR)
    if entry not in sys.path:
        sys.path.insert(0, entry)
    original = os_utils.get_work_dir()
    os_utils.set_work_dir(tmp_path)
    try:
        yield tmp_path
    finally:
        os_utils.set_work_dir(original)


def test_craft_disk_uses_recognition_before_click() -> None:
    """自动合成操作不允许直接点击固定坐标，须经 OCR 或模板匹配后再点击。"""
    tree = ast.parse(CRAFT_MODULE_PATH.read_text(encoding='utf-8'))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in ('click', 'round_by_click_area'):
            pytest.fail(f'craft_disk.py:{node.lineno} 禁止直接调用 .{node.attr}')


def test_craft_disk_parsers() -> None:
    """解析常规存盘数、合成按钮次数与预览合成数量。"""
    from bagel.operation.craft_disk import (
        parse_craftable_button_count,
        parse_disk_count,
        parse_preview_craft_count,
    )

    assert parse_disk_count('10') == 10
    assert parse_disk_count('0') == 0
    assert parse_disk_count(' 3 ') == 3
    assert parse_disk_count('10/16') is None
    assert parse_craftable_button_count('合成(3)') == 3
    assert parse_craftable_button_count('合成（0）') == 0
    assert parse_craftable_button_count('取消合成') is None
    assert parse_craftable_button_count('合成') is None
    assert parse_preview_craft_count('共计合成高级存盘数量: 3') == 3
    assert parse_preview_craft_count('共计合成高级存盘数量：12') == 12
    assert parse_preview_craft_count('无数字') is None


def test_craft_disk_skip_and_cancel_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    """常规存盘不足、缺少迷宫存盘、一键合成无弹窗与硬币不足时均安全取消并返回主页面。"""
    from bagel.operation.craft_disk import (
        CONFIRM_MAX_CLICKS,
        ONE_KEY_CRAFT_MAX_ATTEMPTS,
        BagelCraftDisk,
    )

    ok = OperationRoundResult(result=OperationRoundResultEnum.SUCCESS)
    miss = OperationRoundResult(result=OperationRoundResultEnum.RETRY)

    # 1. 解算中心无「可合成」且常规存盘 < 3 时连续两帧复核后跳过
    op = BagelCraftDisk(Mock())
    op.handle_init()
    monkeypatch.setattr(op, '_in_disk_warehouse', lambda: False)
    monkeypatch.setattr(op, '_in_decode_center', lambda: True)
    monkeypatch.setattr(op, 'round_by_find_area', lambda _img, _s, _a: miss)
    monkeypatch.setattr('bagel.operation.craft_disk.screen.read_area', lambda *_args: '2')
    assert op.open_disk_warehouse().result == OperationRoundResultEnum.WAIT
    res = op.open_disk_warehouse()
    assert res.is_success and res.status == '无需合成'

    # 2. 合成模式下显示「缺少迷宫存盘」直接跳过
    op2 = BagelCraftDisk(Mock())
    op2.handle_init()
    monkeypatch.setattr(op2, '_preview_open', lambda: False)
    monkeypatch.setattr(op2, '_gain_open', lambda: False)
    monkeypatch.setattr(op2, 'round_by_find_area', lambda _img, _s, a: ok if a == '缺少迷宫存盘' else miss)
    res2 = op2.click_one_key_craft()
    assert res2.is_success and res2.status == '无需合成'

    # 3. 连续点击「一键合成」未弹出预览，按无可合成跳过
    op3 = BagelCraftDisk(Mock())
    op3.handle_init()
    monkeypatch.setattr(op3, '_preview_open', lambda: False)
    monkeypatch.setattr(op3, '_gain_open', lambda: False)
    monkeypatch.setattr(op3, 'round_by_find_area', lambda *_args: miss)
    monkeypatch.setattr(op3, 'round_by_find_and_click_area', lambda *_args: ok)
    for _ in range(ONE_KEY_CRAFT_MAX_ATTEMPTS):
        assert op3.click_one_key_craft().result == OperationRoundResultEnum.WAIT
    res3 = op3.click_one_key_craft()
    assert res3.is_success and res3.status == '无需合成'

    # 4. 预览弹窗确认多次仍未关闭（硬币不足），OCR 点击「取消」并安全返回主页面
    op4 = BagelCraftDisk(Mock())
    op4.handle_init()
    clicked_areas: list[tuple[str, str]] = []
    monkeypatch.setattr(op4, '_gain_open', lambda: False)
    monkeypatch.setattr(op4, '_preview_open', lambda: True)
    monkeypatch.setattr('bagel.operation.craft_disk.screen.read_area', lambda *_args: '共计合成高级存盘数量: 3')

    def fake_click(_img, screen_name: str, area_name: str) -> OperationRoundResult:
        clicked_areas.append((screen_name, area_name))
        return ok

    monkeypatch.setattr(op4, 'round_by_find_and_click_area', fake_click)
    for _ in range(CONFIRM_MAX_CLICKS):
        assert op4.confirm_craft_preview().result == OperationRoundResultEnum.WAIT
    res4 = op4.confirm_craft_preview()
    assert res4.is_success and res4.status == '取消合成'
    assert clicked_areas[-1] == ('贝果-存盘仓库', '一键合成取消')

    monkeypatch.setattr(op4, '_at_main_page', lambda: True)
    end4 = op4.return_to_hub()
    assert end4.is_success and end4.status == BagelCraftDisk.STATUS_SKIPPED_COINS


def _make_app(tmp_path: Path, *, mode: str = 'keycard', buy: bool = True, interval: int = 1):
    from bagel.app import BagelApp
    from bagel.config import BagelConfig

    config = BagelConfig(0, f'craft_{mode}_{interval}')
    config.mode = mode
    config.auto_clean_warehouse = True
    config.craft_disk_interval = interval
    config.auto_buy_keycard = buy
    config.buy_keycard_limit = 10
    config.max_success_rounds = 0
    ctx = Mock()
    ctx.get_plugin_data_dir.return_value = tmp_path / 'bagel'
    ctx.run_context.is_context_stop = False
    ctx.notify_config.enable_notify = False
    ctx.controller.screenshot.return_value = (0.0, None)
    app = BagelApp(ctx, config, Mock())
    app.handle_init()
    app._room_names = {'r1': '房间甲'}
    app._spawn_rooms = {'s1': ['r1']}
    app._spawn_names = {'s1': '出生点1'}
    app._card_stocks = {'r1': 0}
    app._warehouse_capacity = (100, 280)
    return app


def test_app_sale_cadence_and_auto_sale_binding(empty_work_dir: Path) -> None:
    """自动合成严格按实际出售次数计数，自动出售关闭时不累计也不触发。"""
    app = _make_app(empty_work_dir, mode='run', buy=False, interval=2)
    with (
        patch('bagel.app.BagelSettleWarehouse') as mock_settle,
        patch('bagel.app.BagelReturn') as mock_return,
        patch('bagel.app.BagelCraftDisk') as mock_craft,
    ):
        mock_settle.return_value.pre_deposit_screenshot = None
        mock_settle.return_value.execute.return_value = OperationResult(
            True, '已入仓', data={'sale_completed': True, 'sale_coins': 50000},
        )
        mock_return.return_value.execute.return_value = OperationResult(True, '已返回贝果入口')
        mock_craft.return_value.last_screenshot = None
        mock_craft.return_value.execute.return_value = OperationResult(True, '已合成高速迷宫存盘 3 个')

        # 第 1 次出售：计数 1/2，不触发
        app._settle_warehouse()
        assert app.sales_since_craft == 1 and not app._craft_pending
        assert app.return_after_success().is_success
        assert app.decide_success_rounds().is_success
        assert mock_craft.call_count == 0

        # 非出售入仓：不累计
        mock_settle.return_value.execute.return_value = OperationResult(
            True, '已入仓', data={'sale_completed': False, 'sale_coins': None},
        )
        app._settle_warehouse()
        assert app.sales_since_craft == 1 and not app._craft_pending

        # 第 2 次出售：计数 2/2，返回后执行合成并清零
        mock_settle.return_value.execute.return_value = OperationResult(
            True, '已入仓', data={'sale_completed': True, 'sale_coins': 50000},
        )
        app._settle_warehouse()
        assert app.sales_since_craft == 2 and app._craft_pending
        assert app.return_after_success().is_success
        assert app.decide_success_rounds().is_success
        assert mock_craft.call_count == 1
        assert app.sales_since_craft == 0 and not app._craft_pending

        # 自动出售关闭：即使配置了合成间隔也不累计、不触发
        app.config.craft_disk_interval = 1
        app.config.auto_clean_warehouse = False
        app._settle_warehouse()
        assert app.sales_since_craft == 0 and not app._craft_pending
        assert app.decide_success_rounds().is_success
        assert mock_craft.call_count == 1


def test_keycard_purchase_runs_before_disk_craft(empty_work_dir: Path) -> None:
    """开房卡模式同时触发买房卡与合成盘子时，必须先买房卡、再合成盘子；买卡失败时不合成。"""
    from bagel.app import BagelApp

    # 1. 成功局：先买卡，后合成
    events: list[str] = []
    app = _make_app(empty_work_dir, mode='keycard', buy=True, interval=1)
    with (
        patch('bagel.app.BagelSettleWarehouse') as mock_settle,
        patch('bagel.app.BagelReturn') as mock_return,
        patch('bagel.app.BagelBuyKeycard') as mock_buy,
        patch('bagel.app.BagelCraftDisk') as mock_craft,
    ):
        mock_settle.return_value.pre_deposit_screenshot = None
        mock_settle.return_value.execute.return_value = OperationResult(
            True, '已入仓', data={'sale_completed': True, 'sale_coins': 10000},
        )
        mock_return.return_value.execute.return_value = OperationResult(True, '已返回贝果入口')
        mock_buy.return_value.bought = [('房间甲', 3)]
        mock_buy.return_value.execute.side_effect = lambda: (events.append('buy'), OperationResult(True, 'ok'))[1]
        mock_craft.return_value.last_screenshot = None
        mock_craft.return_value.execute.side_effect = lambda: (events.append('craft'), OperationResult(True, 'ok'))[1]

        app._settle_warehouse()
        assert app.return_after_success().is_success and events == []
        decision = app.decide_success_rounds()
        assert decision.is_success and decision.status == BagelApp.STATUS_BUY_CARDS and events == []
        bought = app.auto_buy_cards()
        assert bought.is_success and events == ['buy', 'craft']

    # 2. 买卡因硬币不足失败：直接停止，不再去合成盘子
    events.clear()
    app2 = _make_app(empty_work_dir, mode='keycard', buy=True, interval=1)
    app2._craft_pending = True
    app2.sales_since_craft = 1
    with (
        patch('bagel.app.BagelBuyKeycard') as mock_buy,
        patch('bagel.app.BagelCraftDisk') as mock_craft,
    ):
        mock_buy.return_value.bought = []
        mock_buy.return_value.execute.side_effect = lambda: (
            events.append('buy'),
            OperationResult(False, '门禁卡兑换未完成，可能齿轮硬币不足'),
        )[1]
        mock_craft.return_value.execute.side_effect = lambda: (events.append('craft'), OperationResult(True, 'ok'))[1]

        res = app2.auto_buy_cards()
        assert res.is_fail and '齿轮硬币不足' in res.status
        assert events == ['buy']

    # 3. 失败局需补卡：同样先买卡、后合成
    events.clear()
    app3 = _make_app(empty_work_dir, mode='keycard', buy=True, interval=1)
    app3.failure_reason = '测试失败'
    app3._craft_pending = True
    app3.sales_since_craft = 1
    with (
        patch('bagel.app.BagelReturn') as mock_return,
        patch('bagel.app.BagelBuyKeycard') as mock_buy,
        patch('bagel.app.BagelCraftDisk') as mock_craft,
    ):
        mock_return.return_value.execute.return_value = OperationResult(True, '已返回贝果入口')
        mock_buy.return_value.bought = [('房间甲', 3)]
        mock_buy.return_value.execute.side_effect = lambda: (events.append('buy'), OperationResult(True, 'ok'))[1]
        mock_craft.return_value.last_screenshot = None
        mock_craft.return_value.execute.side_effect = lambda: (events.append('craft'), OperationResult(True, 'ok'))[1]

        decision = app3.decide_defeat_rounds()
        assert decision.is_success and decision.status == BagelApp.STATUS_BUY_CARDS and events == []
        assert app3.auto_buy_cards().is_success and events == ['buy', 'craft']
