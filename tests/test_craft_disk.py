"""自动合成高速迷宫存盘：纯 OCR/模板点击约定、状态流转、全模式带出存盘计数、停止条件与买卡优先顺序。"""

from __future__ import annotations

import ast
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest
from one_dragon.base.geometry.point import Point
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.base.operation.operation_round_result import (
    OperationRoundResult,
    OperationRoundResultEnum,
)
from one_dragon.base.screen.screen_area import ScreenArea
from one_dragon.utils import os_utils

from bagel.operation.check_keycard import KeycardStock
from bagel.operation.enter import BagelEnter

REPO_DIR = Path(__file__).resolve().parents[1]
CRAFT_MODULE_PATH = REPO_DIR / 'bagel' / 'operation' / 'craft_disk.py'


@pytest.fixture(autouse=True)
def _disable_exit_release_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    """屏蔽退出松键兜底注册，避免测试用 Mock 上下文在 pytest 退出时触发日志报错。"""
    from bagel.operation import operation as bagel_operation

    monkeypatch.setattr(bagel_operation, 'register_release_at_exit', lambda ctx: None)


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


@pytest.mark.parametrize(('text', 'amount'), [
    ('0', 0), ('180000', 180000), (' 180,000 ', 180000), ('180 000', 180000), ('180，000', 180000),
    ('180,000', 180000), ('1 800 000', 1800000), ('1,800,000', 1800000),
    ('', None), ('18O000', None), ('18,00', None), ('-20', None), ('0/6', None),
    ('0 1', None), ('0\n8', None), ('1 2 3', None), ('001', None), ('00,001', None),
    ('0S', None), ('0,01', None), ('0.12', None), ('180k', None), ('0元', None),
    ('0,000', None), ('0 000', None), ('1 800,000', None), ('180\n000', None),
])
def test_disk_sale_income(text, amount):
    from bagel.operation.craft_disk import parse_sale_income

    assert parse_sale_income(text) == amount


@pytest.fixture
def disk_op(monkeypatch, screen_areas):
    from bagel.operation.craft_disk import BagelCraftDisk

    def get_area(screen, name):
        area = screen_areas[screen, name]
        return ScreenArea(**{**area, 'pc_rect': Rect(*area['pc_rect'])})

    op = BagelCraftDisk(Mock())
    op.ctx.run_context.is_context_stop = False
    op.ctx.run_context.is_context_pause = False
    op.ctx.run_context.total_pause_time = 0
    op.need_check_game_win = False
    op.after_operation_done = Mock()
    op.ctx.screen_loader.get_area.side_effect = get_area
    op.last_screenshot = np.zeros((1080, 1920, 3), np.uint8)
    op.operation_start_time = time.time()
    monkeypatch.setattr(time, 'sleep', lambda _: None)
    return op


@pytest.mark.parametrize(('color', 'count', 'lit'), [
    ((255, 220, 0), 1296, True),
    ((155, 170, 0), 1141, True),  # 淡入中的黄绿字，灰度低于 180。
    ((255, 220, 0), 236, True),   # 140×42 框中达到 4% 的最少像素数。
    ((255, 220, 0), 235, False),
    ((102, 102, 102), 1296, False),
    ((253, 253, 253), 1296, False),
    ((255, 0, 0), 1296, False),
])
def test_claim_button(disk_op, color, count, lit):
    op = disk_op
    op._gain_open = lambda: False
    op._in_decode_center = lambda: True
    # 扩框边缘即使有黄底也不能计入文字占比。
    op.last_screenshot[1002:1008, 1638:1790] = (255, 220, 0)
    roi = op.last_screenshot[1008:1050, 1650:1790]
    roi.flat[:count * 3] = color
    op.ctx.ocr_service.get_ocr_result_list.return_value = [SimpleNamespace(data='一键领取', center=Point(1719, 1028))]
    result = op.claim_rewards()
    if lit:
        assert sale_clicks(op) == [(1719, 1028)]
        rect = op.ctx.ocr_service.get_ocr_result_list.call_args.kwargs['rect']
        assert (rect.x1, rect.y1, rect.x2, rect.y2) == (1638, 1002, 1790, 1050)
    else:
        assert result.is_success
        op.ctx.ocr_service.get_ocr_result_list.assert_not_called()
        assert sale_clicks(op) == []


@pytest.mark.parametrize(('name', 'x'), [('快速选择', 1380), ('确认出售', 1650)])
@pytest.mark.parametrize(('count', 'columns', 'lit'), [
    (0, 140, False), (146, 140, False), (147, 140, True),  # 147/5880 = 2.5%。
    (175, 35, True), (175, 34, False), (206, 25, False),  # 鼠标遮挡。
])
def test_sale_button_thin_text(disk_op, name, x, count, columns, lit):
    roi = disk_op.last_screenshot[1008:1050, x:x + 140]
    roi[:] = 102
    roi[:, :columns].flat[:count * 3] = 180
    assert disk_op._sale_button_lit(name) is lit


@pytest.fixture
def sale_frame(disk_op):
    """按录屏重建亮度和 OCR 输出，走真实的金币遮挡、文字定位与控制器调用。"""
    op = disk_op
    op._in_sale_mode = lambda: True
    op._gain_open = lambda: False

    def show(stamp, *amounts, quick=True, confirm=False):
        frame = np.zeros_like(op.last_screenshot)
        frame[1008:1050, 1380:1418] = 253 if quick else 102
        frame[1008:1050, 1650:1686] = 253 if confirm else 102
        frame[835:863, 1620:1647] = (255, 200, 0)
        op.ctx.controller.screenshot.return_value = (stamp, frame)
        op.screenshot()

        def ocr(image, rect=None, **kwargs):
            if rect is None:
                return [SimpleNamespace(data=t, x=i, y=0) for i, t in enumerate(amounts)]
            if rect.x1 == 1380:
                return [SimpleNamespace(data='快速选择', center=Point(1451, 1029))]
            return [SimpleNamespace(data='确认出售', center=Point(1729, 1030))]

        op.ctx.ocr_service.get_ocr_result_list.side_effect = ocr

    return show


def sale_clicks(op):
    return [call.args[0].tuple() for call in op.ctx.controller.click.call_args_list]


def test_sale_preview_loading(disk_op, sale_frame):
    sale_frame(322, quick=False)
    assert disk_op.select_used_disks().result == OperationRoundResultEnum.RETRY
    sale_frame(323, '0')
    assert disk_op.select_used_disks().status == '已快速选择'
    assert sale_clicks(disk_op) == [(1451, 1029)]


def test_sale_dark_rechecks_new_frame(disk_op, sale_frame):
    sale_frame(480, '0', quick=False)
    assert disk_op.select_used_disks().result == OperationRoundResultEnum.RETRY
    assert disk_op.select_used_disks().result == OperationRoundResultEnum.RETRY
    sale_frame(481, '0', quick=False)
    assert disk_op.select_used_disks().status == '跳过出售'
    assert sale_clicks(disk_op) == []


@pytest.mark.parametrize(('amount', 'confirm'), [('180000', False), ('0', True)])
def test_sale_preselected(disk_op, sale_frame, amount, confirm):
    sale_frame(400, amount, confirm=confirm)
    assert disk_op.select_used_disks().status == '跳过出售'
    sale_frame(401, '180000', confirm=True)
    assert disk_op.select_used_disks().status == '跳过出售'
    assert sale_clicks(disk_op) == []


def test_sale_requires_two_matching_fresh_frames(disk_op, sale_frame):
    sale_frame(335, '0')
    assert disk_op.select_used_disks().status == '已快速选择'
    for stamp, text, lit in [(383, '8', True), (384, '0', True), (385, '8', True),
                             (386, '180000', True), (387, '180000', False), (388, '180000', True)]:
        sale_frame(stamp, text, confirm=lit)
        assert disk_op.confirm_sale().result == OperationRoundResultEnum.RETRY
    assert disk_op.confirm_sale().result == OperationRoundResultEnum.RETRY
    assert sale_clicks(disk_op) == [(1451, 1029)]
    sale_frame(389, '180000', confirm=True)
    assert disk_op.confirm_sale().status == '已点击确认出售'
    assert sale_clicks(disk_op) == [(1451, 1029), (1729, 1030)]


def test_sale_rejects_multiple_boxes(disk_op, sale_frame):
    sale_frame(334, '0', '0')
    assert disk_op.select_used_disks().result == OperationRoundResultEnum.RETRY
    sale_frame(335, '0')
    assert disk_op.select_used_disks().status == '已快速选择'
    for stamp in (400, 401):
        sale_frame(stamp, '180', '000', confirm=True)
        assert disk_op.confirm_sale().result == OperationRoundResultEnum.RETRY
    assert sale_clicks(disk_op) == [(1451, 1029)]


def test_sale_pause_during_capture(monkeypatch, disk_op, sale_frame):
    op = disk_op
    op._init_before_execute()
    clock = Mock(return_value=time.time())
    monkeypatch.setattr(time, 'time', clock)

    def pause_before_return():
        op.ctx.run_context.is_context_running = False
        op._on_pause()
        clock.return_value += 1
        op.ctx.run_context.is_context_running = True
        op._on_resume()
        return op.ctx.controller.screenshot.return_value

    op.ctx.controller.screenshot.side_effect = pause_before_return
    sale_frame(335, '0')
    op.ctx.controller.screenshot.side_effect = None
    assert op.select_used_disks().result == OperationRoundResultEnum.WAIT
    sale_frame(401, '180000', confirm=True)
    assert op.select_used_disks().status == '跳过出售'
    assert sale_clicks(op) == []


def test_sale_queued_pause(monkeypatch, disk_op, sale_frame):
    from one_dragon.base.operation import context_event_bus
    from one_dragon.base.operation.application.application_run_context import (
        ApplicationRunContext,
        ApplicationRunContextStateEnum,
    )

    from bagel.operation.operation import bagel_run_events

    op = disk_op
    run = op.ctx.run_context = ApplicationRunContext(op.ctx)
    run._run_state = ApplicationRunContextStateEnum.RUNNING
    op.handle_pause = Mock(wraps=op.handle_pause)
    op.handle_resume = Mock(wraps=op.handle_resume)

    def delay_events(seconds):
        assert seconds == 0.3
        # 两次切换都完成后才放行真实总线回调，主仓会丢弃已过期的暂停通知。
        with ThreadPoolExecutor(max_workers=2) as pool:
            monkeypatch.setattr(context_event_bus, '_od_event_bus_executor', pool)
            with op._on_pause.__self__.lock:
                run.switch_context_pause_and_run()
                run.switch_context_pause_and_run()

    with bagel_run_events(op):
        op._init_before_execute()
        sale_frame(335, '0')
        assert op.select_used_disks().status == '已快速选择'
        sale_frame(400, '180000', confirm=True)
        assert op.confirm_sale().result == OperationRoundResultEnum.RETRY
        sale_frame(401, '180000', confirm=True)
        monkeypatch.setattr(time, 'sleep', delay_events)
        assert op.confirm_sale().result == OperationRoundResultEnum.WAIT
        op.handle_pause.assert_not_called()
        op.handle_resume.assert_called_once()
        assert op.confirm_sale().status == '重新核对出售预览'
        sale_frame(402, '180000', confirm=True)
        assert op.select_used_disks().status == '跳过出售'
        assert sale_clicks(op) == [(1451, 1029)]


@pytest.mark.parametrize('interruption', ['等待中停止', '定位时超时', '暂停后恢复', '暂停中', '累计暂停增长'])
def test_sale_interrupt_before_click(monkeypatch, disk_op, sale_frame, interruption):
    op = disk_op
    sale_frame(335, '0')
    assert op.select_used_disks().status == '已快速选择'
    sale_frame(400, '180000', confirm=True)
    assert op.confirm_sale().result == OperationRoundResultEnum.RETRY
    sale_frame(401, '180000', confirm=True)
    read = op.ctx.ocr_service.get_ocr_result_list.side_effect

    def interrupt_wait(seconds):
        assert seconds == 0.3
        if interruption == '等待中停止':
            op.ctx.run_context.is_context_stop = True

    def interrupt_ocr(*args, **kwargs):
        matches = read(*args, **kwargs)
        if kwargs.get('rect') is not None:
            if interruption == '定位时超时':
                op.operation_start_time = time.time() - 121
            elif interruption == '暂停后恢复':
                op.handle_pause()
                op.handle_resume()
            elif interruption == '暂停中':
                op.ctx.run_context.is_context_pause = True
            elif interruption == '累计暂停增长':
                op.ctx.run_context.total_pause_time += 1
        return matches

    monkeypatch.setattr(time, 'sleep', interrupt_wait)
    op.ctx.ocr_service.get_ocr_result_list.side_effect = interrupt_ocr
    result = op.confirm_sale()
    if interruption == '等待中停止':
        assert result.is_fail and result.status == '人工结束'
    elif interruption == '定位时超时':
        assert result.is_fail and result.status == op.STATUS_TIMEOUT
    else:
        assert result.result == OperationRoundResultEnum.WAIT
        op.ctx.run_context.is_context_pause = False
        assert op.confirm_sale().status == '重新核对出售预览'
        sale_frame(402, '180000', confirm=True)
        assert op.select_used_disks().status == '跳过出售'
    assert sale_clicks(op).count((1729, 1030)) == 0


@pytest.mark.parametrize(('claim', 'craft', 'sale', 'income'), [
    ('弹窗', True, '成功', '180000'),
    ('无弹窗', False, '成功', '180,000'),
    ('暗灰', False, '暗灰', '0'),
    ('暗灰', False, '零收益', '0'),
    ('暗灰', False, '未知收益', ''),
    ('暗灰', False, '确认暗灰', '180000'),
    ('漏识', True, '成功', '180000'),
    ('领取超时', True, '成功', '180000'),
    ('宽框', True, '成功', '180000'),
    ('异常', True, '成功', '180000'),
    ('启动弹窗', True, '成功', '180000'),
    ('进入存盘合成模式', True, '成功', '180000'),
    ('点击一键合成', True, '成功', '180000'),
    ('确认一键合成', True, '成功', '180000'),
    ('一键领取', True, '成功', '180000'),
    ('快速选择存盘', False, '成功', '180000'),
    ('确认出售存盘', False, '已有选择', '180000'),
    ('残留预览', True, '成功', '180000'),
])
def test_disk_management_flow(monkeypatch, disk_op, claim, craft, sale, income):
    """按点击切换画面，使用正式节点、重试和退出边，按 #269 录屏实测比例合成按钮。"""
    from bagel.operation import craft_disk

    op = disk_op
    clicks = []
    page = '启动弹窗' if claim == '启动弹窗' else '主页'
    transitions = {
        '启动弹窗': {'获得确认': '主页'},
        '主页': {'解算中心': '中心'},
        '中心': {'一键领取': '领取弹窗' if claim == '弹窗' else '中心', '存盘合成出售': '仓库', '返回': '主页'},
        '领取弹窗': {'获得确认': '中心'},
        '仓库': {'合成': '合成模式', '出售': '切换中', '返回': '中心'},
        '切换中': {'出售': '待售'},
        '合成模式': {'一键合成': '预览', '取消合成': '仓库'},
        '预览': {'一键合成确认': '合成弹窗'},
        '合成弹窗': {'获得确认': '合成模式'},
        '待售': {'快速选择': '已选择', '取消出售': '仓库'},
        '已选择': {'确认出售': '出售弹窗', '取消出售': '仓库'},
        '出售弹窗': {'获得确认': '售后'},
        '售后': {'取消出售': '仓库'},
    }
    if claim == '残留预览':
        transitions['合成弹窗']['获得确认'] = '预览'
        transitions['预览']['一键合成取消'] = '合成模式'

    def paint(x, proportion, color=253):
        roi = op.last_screenshot[1008:1050, x:x + 140]
        roi[:] = 102
        roi[:round(42 * proportion)] = color

    def screenshot():
        nonlocal page
        stamp = op.ctx.controller.screenshot.call_count
        if stamp > 60:
            pytest.fail(f'流程未退出：{page}，{clicks}')
        if '一键合成确认' not in clicks:
            assert op._outcome_status != op.STATUS_CRAFTED
        if op._current_node.cn == claim and page != '领取弹窗' and '获得确认' not in clicks:
            # 第 427 帧的「获得」关闭后回到原页面，中心按提亮的第 45 帧模拟。
            transitions['领取弹窗']['获得确认'] = page
            page = '领取弹窗'
        if claim == '确认出售存盘' and '获得确认' in clicks and op._current_node.cn == '快速选择存盘':
            assert op._last_income is None and op._selected_gen is None
        paint(1380, 0.275 if page in ('待售', '已选择') and sale != '暗灰' else 0)
        if page == '中心':
            paint(1650, 0.20 if claim != '暗灰' else 0, (255, 220, 0))
        else:
            paint(1650, 0.255 if page == '已选择' and sale != '确认暗灰' else 0)
        return stamp, op.last_screenshot

    def find(_frame, _screen, name):
        nonlocal page
        if page == '切换中' and name == '出售预览':
            # 点击出售后仍收到一帧旧仓库画面，等待刷新，不能再点一次出售。
            page = '待售'
            return op.round_retry()
        visible = {
            '可合成': page == '中心' and craft,
            '获得标题': page.endswith('弹窗'),
            '一键合成预览标题': page == '预览',
            '合成预览': page == '合成模式',
            '出售预览': page in ('待售', '已选择', '售后'),
        }
        return op.round_success() if visible.get(name) or name in transitions[page] else op.round_retry()

    def ocr(*, rect, **kwargs):
        if page.endswith('弹窗'):
            return [SimpleNamespace(data='确认', center=Point(977, 729))]
        if page == '中心':
            if claim == '异常':
                raise RuntimeError('领取识别异常')
            if claim == '领取超时':
                op._current_node_start_time = time.time() - 13
                return []
            if claim == '漏识' or (claim == '宽框' and rect.x1 != 1636):
                return []
            return [SimpleNamespace(data='一键领取', center=Point(1720, 1029))]
        if rect.x1 == 1380:
            return [SimpleNamespace(data='快速选择', center=Point(1451, 1029))]
        return [SimpleNamespace(data='确认出售', center=Point(1729, 1030))]

    def controller_click(point, **kwargs):
        names = {(1720, 1029): '一键领取', (1451, 1029): '快速选择', (1729, 1030): '确认出售', (977, 729): '获得确认'}
        return navigate(names[point.tuple()]).is_success

    def click(frame, screen, name):
        if name.startswith('一键领取') or (name == '获得确认' and page.endswith('弹窗')):
            return framework_click(frame, screen, name)
        return navigate(name)

    def navigate(name):
        nonlocal page
        if name not in transitions[page]:
            return op.round_retry()
        clicks.append(name)
        page = transitions[page][name]
        op.node_clicked = True
        return op.round_success()

    op.ctx.controller.screenshot.side_effect = screenshot
    op._at_main_page = lambda: page == '主页'
    op._in_decode_center = lambda: page == '中心'
    op._in_disk_warehouse = lambda: page in ('仓库', '合成模式', '切换中', '待售', '已选择', '售后')
    op.round_by_find_area = find
    framework_click = op.round_by_find_and_click_area
    op.round_by_find_and_click_area = click
    op.ctx.ocr_service.get_ocr_result_list.side_effect = ocr
    op.ctx.controller.click.side_effect = controller_click
    fields = {'常规存盘数量': '1', '合成按钮': '合成(3)', '一键合成数量': '共计合成高级存盘数量: 3'}
    monkeypatch.setattr(craft_disk.screen, 'read_area', lambda *args: fields[args[-1]])
    monkeypatch.setattr(craft_disk.screen, 'read_coin_value', lambda *a, **kw: income if page == '已选择' else '0')
    warning = Mock()
    monkeypatch.setattr(craft_disk.log, 'warning', warning)
    result = op.execute()
    if claim == '异常':
        assert not result.success and result.status == '异常' and '领取识别异常' in result.data
        return
    assert result.success and page == '主页', (result.status, result.data, page, clicks)
    expected = ['解算中心']
    if claim == '启动弹窗':
        expected.insert(0, '获得确认')
    if claim == '一键领取':
        expected.append('获得确认')
        assert sale_clicks(op)[:2] == [(977, 729), (1720, 1029)]
    if claim in ('漏识', '领取超时'):
        assert any('跳过领取' in call.args[0] for call in warning.call_args_list)
    elif claim != '暗灰':
        expected.append('一键领取')
    if claim == '弹窗':
        expected.append('获得确认')
    expected.append('存盘合成出售')
    if craft:
        for step, button in [('进入存盘合成模式', '合成'), ('点击一键合成', '一键合成'), ('确认一键合成', '一键合成确认')]:
            if claim == step:
                expected.append('获得确认')
            expected.append(button)
        expected.append('获得确认')
        if claim == '残留预览':
            expected.append('一键合成取消')
            assert result.status == '未确认合成结果，已取消预览'
        else:
            assert result.status == '已合成高速迷宫存盘 3 个'
        expected.append('取消合成')
    expected.append('出售')
    if claim == '快速选择存盘':
        expected.append('获得确认')
    if sale != '暗灰':
        expected.append('快速选择')
    if sale == '成功':
        expected.extend(['确认出售', '获得确认'])
    elif sale == '已有选择':
        expected.append('获得确认')
        assert any('已有选中的存盘' in call.args[0] for call in warning.call_args_list)
    elif sale != '暗灰':
        assert any('退出本次出售' in call.args[0] for call in warning.call_args_list)
    assert clicks == [*expected, '取消出售', '返回', '返回']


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


def test_open_decode_center_throttles_slow_transition(disk_op, monkeypatch) -> None:
    """切页慢时首次点击后冷却内绝不连点；过冷却且在主页面才重试，最多点两次。"""
    op = disk_op
    clock = [100.0]
    monkeypatch.setattr('bagel.operation.craft_disk.time.monotonic', lambda: clock[0])
    state = {'main': True, 'center': False}
    clicks = []
    op._gain_open = lambda: False
    op._in_decode_center = lambda: state['center']
    op._in_decode_slot_view = lambda: False
    op._at_main_page = lambda: state['main']

    def click(_frame, screen, name):
        assert (screen, name) == ('贝果计划-主页面', '解算中心')
        clicks.append(clock[0])
        return op.round_success()

    op.round_by_find_and_click_area = click

    assert op.open_decode_center().result == OperationRoundResultEnum.WAIT
    assert clicks == [100.0]
    for elapsed in (0.8, 1.6, 2.5, 2.9):
        clock[0] = 100.0 + elapsed
        assert op.open_decode_center().result == OperationRoundResultEnum.WAIT
        assert clicks == [100.0]

    # 过冷却但不在主页面时不盲点。
    clock[0] = 103.1
    state['main'] = False
    assert op.open_decode_center().result == OperationRoundResultEnum.WAIT
    assert clicks == [100.0]

    # 过冷却且确认在主页面才允许第二次点击。
    state['main'] = True
    clock[0] = 103.2
    assert op.open_decode_center().result == OperationRoundResultEnum.WAIT
    assert clicks == [100.0, 103.2]

    # 第二次点击后的冷却内不点，超过上限后过冷却也不再点。
    clock[0] = 104.5
    assert op.open_decode_center().result == OperationRoundResultEnum.WAIT
    assert clicks == [100.0, 103.2]
    clock[0] = 106.3
    assert op.open_decode_center().result == OperationRoundResultEnum.WAIT
    assert clicks == [100.0, 103.2]


def _slot_view_finder(state: dict[str, bool]):
    ok = OperationRoundResult(result=OperationRoundResultEnum.SUCCESS)
    miss = OperationRoundResult(result=OperationRoundResultEnum.RETRY)

    def find(_frame, screen: str, name: str):
        if state['slot'] and screen == '贝果-解算中心' and name in ('筛选', '数据金专购', '一键填充'):
            return ok
        if state['center'] and screen == '贝果-解算中心' and name in ('标题', '存盘合成出售'):
            return ok
        if state['warehouse'] and screen == '贝果-存盘仓库' and name == '标题':
            return ok
        return miss

    return find, ok, miss


def test_open_decode_center_recovers_after_esc_slot_view_back_to_main(disk_op, monkeypatch) -> None:
    """第 2 次点击误入槽位视图、ESC 退回主页面后重置计数与额度，可重新点击进入总览页。"""
    op = disk_op
    clock = [100.0]
    monkeypatch.setattr('bagel.operation.craft_disk.time.monotonic', lambda: clock[0])
    state = {'slot': False, 'center': False, 'warehouse': False, 'main': True}
    find, _, _ = _slot_view_finder(state)
    op.round_by_find_area = find
    op._at_main_page = lambda: state['main']
    clicks = []

    def click(_frame, screen, name):
        assert (screen, name) == ('贝果计划-主页面', '解算中心')
        clicks.append(clock[0])
        if len(clicks) == 1:
            clock[0] += 0.5  # 模拟点击内部的 pre_delay 与 OCR 耗时。
        elif len(clicks) == 2:
            clock[0] += 0.4
            state['main'] = False
            state['slot'] = True
        elif len(clicks) == 3:
            clock[0] += 0.3
            state['main'] = False
            state['center'] = True
        else:
            pytest.fail(f'多余点击：{clicks}')
        return op.round_success()

    op.round_by_find_and_click_area = click
    esc_presses = []

    def press(key, **kwargs):
        esc_presses.append((clock[0], key, kwargs))
        state['slot'] = False
        state['main'] = True

    op.ctx.controller.btn_press = Mock(side_effect=press)

    result = op.open_decode_center()
    assert result.result == OperationRoundResultEnum.WAIT
    assert clicks == [100.0]
    assert op._open_decode_clicks == 1
    # 冷却从点击完成后的时刻开始计时，103.0 距 100.5 还未满 3 秒。
    assert op._open_decode_clicked_at == 100.5
    clock[0] = 103.0
    assert op.open_decode_center().result == OperationRoundResultEnum.WAIT
    assert clicks == [100.0]

    # 过冷却后第 2 次点击误入槽位视图。
    clock[0] = 103.6
    result = op.open_decode_center()
    assert result.result == OperationRoundResultEnum.WAIT
    assert clicks == [100.0, 103.6]
    assert op._open_decode_clicks == 2 and op._open_decode_clicked_at == 104.0
    assert state['slot']

    # 发送 ESC，但退回的是主页面而不是解算中心总览页。
    clock[0] = 104.2
    result = op.open_decode_center()
    assert result.result == OperationRoundResultEnum.WAIT
    assert result.status == '已按ESC退出解算槽位视图'
    assert esc_presses == [(104.2, 'esc', {'press_time': 0.1})]
    assert op._slot_view_esc == 1
    assert state['main'] and not state['slot']

    # 回到主页面立即重置额度与 ESC 计数并重新点击，不被旧冷却阻塞。
    clock[0] = 104.5
    result = op.open_decode_center()
    assert result.result == OperationRoundResultEnum.WAIT
    assert result.status == '已点击解算中心，等待加载'
    assert clicks == [100.0, 103.6, 104.5]
    assert op._slot_view_esc == 0 and op._slot_view_esc_at is None
    assert op._open_decode_clicks == 1
    assert op._open_decode_clicked_at == 104.8

    # 进入解算中心总览页后成功。
    clock[0] = 105.0
    result = op.open_decode_center()
    assert result.is_success and result.status == '已打开解算中心'
    assert op._slot_view_esc == 0
    assert esc_presses == [(104.2, 'esc', {'press_time': 0.1})]


def test_open_decode_center_first_click_slot_view_escape_resets_and_retries(disk_op, monkeypatch) -> None:
    """第 1 次点击误入槽位视图，ESC 退回主页面后同样归零计数并立即重新尝试。"""
    op = disk_op
    clock = [100.0]
    monkeypatch.setattr('bagel.operation.craft_disk.time.monotonic', lambda: clock[0])
    state = {'slot': False, 'center': False, 'warehouse': False, 'main': True}
    find, _, _ = _slot_view_finder(state)
    op.round_by_find_area = find
    op._at_main_page = lambda: state['main']
    clicks = []

    def click(_frame, screen, name):
        assert (screen, name) == ('贝果计划-主页面', '解算中心')
        clicks.append(clock[0])
        state['main'] = False
        if len(clicks) == 1:
            state['slot'] = True
        else:
            state['center'] = True
        return op.round_success()

    op.round_by_find_and_click_area = click

    def press(_key, **_kwargs):
        state['slot'] = False
        state['main'] = True

    op.ctx.controller.btn_press = Mock(side_effect=press)

    result = op.open_decode_center()
    assert result.status == '已点击解算中心，等待加载'
    assert op._open_decode_clicks == 1

    clock[0] = 100.5
    result = op.open_decode_center()
    assert result.status == '已按ESC退出解算槽位视图'
    assert op._slot_view_esc == 1 and op.ctx.controller.btn_press.call_count == 1

    clock[0] = 100.8
    result = op.open_decode_center()
    assert result.status == '已点击解算中心，等待加载'
    assert clicks == [100.0, 100.8]
    assert op._slot_view_esc == 0 and op._open_decode_clicks == 1

    clock[0] = 101.1
    result = op.open_decode_center()
    assert result.is_success and result.status == '已打开解算中心'


@pytest.mark.parametrize(('node', 'after_esc', 'expected'), [
    ('prepare_navigation', 'center', '已在解算中心'),
    ('open_decode_center', 'center', '已打开解算中心'),
    ('return_to_hub', 'main', '无可合成的高速迷宫存盘'),
])
def test_slot_view_exits_with_esc_and_resumes(disk_op, monkeypatch, node, after_esc, expected) -> None:
    """三个入口遇到无标题栏槽位视图时按一次 ESC 退出并接续正常流程。"""
    op = disk_op
    clock = [100.0]
    monkeypatch.setattr('bagel.operation.craft_disk.time.monotonic', lambda: clock[0])
    state = {'slot': True, 'center': False, 'warehouse': False, 'main': False}
    find, _, miss = _slot_view_finder(state)
    op.round_by_find_area = find
    op._at_main_page = lambda: state['main']
    op.round_by_find_and_click_area = lambda *_args: miss
    esc_calls = []

    def press(key, **kwargs):
        esc_calls.append((key, kwargs))
        state['slot'] = False
        if after_esc == 'center':
            state['center'] = True
        else:
            state['main'] = True

    op.ctx.controller.btn_press = Mock(side_effect=press)
    result = getattr(op, node)()
    assert result.result == OperationRoundResultEnum.WAIT
    assert result.status == '已按ESC退出解算槽位视图'
    assert esc_calls == [('esc', {'press_time': 0.1})]

    result = getattr(op, node)()
    assert result.is_success and result.status == expected
    assert op._slot_view_esc == 0 and op._slot_view_esc_at is None


def test_slot_view_esc_cooldown_and_limit(disk_op, monkeypatch) -> None:
    """ESC 冷却内不连按，达到次数上限且过冷却仍停留在槽位视图时明确失败。"""
    op = disk_op
    clock = [100.0]
    monkeypatch.setattr('bagel.operation.craft_disk.time.monotonic', lambda: clock[0])
    state = {'slot': True, 'center': False, 'warehouse': False, 'main': False}
    find, _, miss = _slot_view_finder(state)
    op.round_by_find_area = find
    op._at_main_page = lambda: state['main']
    op.round_by_find_and_click_area = lambda *_args: miss
    presses = []
    op.ctx.controller.btn_press = Mock(side_effect=lambda *args, **kwargs: presses.append(clock[0]))

    result = op.prepare_navigation()
    assert result.result == OperationRoundResultEnum.WAIT
    assert result.status == '已按ESC退出解算槽位视图'
    assert len(presses) == 1

    clock[0] = 101.0
    result = op.prepare_navigation()
    assert result.result == OperationRoundResultEnum.WAIT
    assert result.status == '等待退出解算槽位视图'
    assert len(presses) == 1

    clock[0] = 102.1
    result = op.prepare_navigation()
    assert result.result == OperationRoundResultEnum.WAIT
    assert result.status == '已按ESC退出解算槽位视图'
    assert len(presses) == 2

    clock[0] = 103.0
    result = op.prepare_navigation()
    assert result.result == OperationRoundResultEnum.WAIT
    assert result.status == '等待退出解算槽位视图'
    assert len(presses) == 2

    clock[0] = 104.2
    result = op.prepare_navigation()
    assert result.is_fail and result.status == '无法退出解算中心槽位视图'
    assert len(presses) == 2


def test_slot_view_esc_counter_resets_after_normal_page(disk_op, monkeypatch) -> None:
    """恢复到正常页面后重置槽位视图 ESC 计数，之后再次误入可立即按 ESC。"""
    op = disk_op
    clock = [100.0]
    monkeypatch.setattr('bagel.operation.craft_disk.time.monotonic', lambda: clock[0])
    state = {'slot': True, 'center': False, 'warehouse': False, 'main': False}
    find, _, miss = _slot_view_finder(state)
    op.round_by_find_area = find
    op._at_main_page = lambda: state['main']
    op.round_by_find_and_click_area = lambda *_args: miss
    op.ctx.controller.btn_press = Mock()

    assert op.prepare_navigation().status == '已按ESC退出解算槽位视图'
    assert op._slot_view_esc == 1
    state['slot'] = False
    state['center'] = True
    result = op.prepare_navigation()
    assert result.is_success and result.status == '已在解算中心'
    assert op._slot_view_esc == 0 and op._slot_view_esc_at is None

    state['slot'] = True
    state['center'] = False
    result = op.prepare_navigation()
    assert result.status == '已按ESC退出解算槽位视图'
    assert op.ctx.controller.btn_press.call_count == 2


def test_decode_slot_view_rejects_normal_pages_and_partial_match(disk_op) -> None:
    """槽位视图须三项同时命中且排除正常解算中心、仓库、预览与获得弹窗。"""
    op = disk_op
    ok = OperationRoundResult(result=OperationRoundResultEnum.SUCCESS)
    miss = OperationRoundResult(result=OperationRoundResultEnum.RETRY)
    areas: dict[tuple[str, str], bool] = {}
    op.round_by_find_area = lambda _frame, screen, name: ok if areas.get((screen, name)) else miss

    # 正常解算中心：三项都在也因标题命中而不算槽位视图。
    areas.clear()
    areas.update({
        ('贝果-解算中心', '标题'): True,
        ('贝果-解算中心', '筛选'): True,
        ('贝果-解算中心', '数据金专购'): True,
        ('贝果-解算中心', '一键填充'): True,
    })
    assert not op._in_decode_slot_view()

    # 存盘仓库：仓库标题命中即排除。
    areas.clear()
    areas.update({
        ('贝果-存盘仓库', '标题'): True,
        ('贝果-解算中心', '筛选'): True,
        ('贝果-解算中心', '数据金专购'): True,
        ('贝果-解算中心', '一键填充'): True,
    })
    assert not op._in_decode_slot_view()

    # 只有「筛选」「数据金专购」不算。
    areas.clear()
    areas.update({('贝果-解算中心', '筛选'): True, ('贝果-解算中心', '数据金专购'): True})
    assert not op._in_decode_slot_view()

    areas[('贝果-解算中心', '一键填充')] = True
    assert op._in_decode_slot_view()


def test_normal_decode_center_path_has_no_extra_click_or_slot_check(disk_op) -> None:
    """正常解算中心直接命中总览页，不触发槽位视图检查、不额外点击或按 ESC。"""
    op = disk_op
    ok = OperationRoundResult(result=OperationRoundResultEnum.SUCCESS)
    op._gain_open = lambda: False
    op._preview_open = lambda: False
    op._in_disk_warehouse = lambda: False
    op._in_decode_center = lambda: True
    op._at_main_page = lambda: False
    slot_checks = []
    op._in_decode_slot_view = lambda: slot_checks.append(1) or False
    op.round_by_find_and_click_area = Mock(return_value=ok)
    op.ctx.controller.btn_press = Mock()

    result = op.prepare_navigation()
    assert result.is_success and result.status == '已在解算中心'
    assert slot_checks == [] and op.round_by_find_and_click_area.call_count == 0

    result = op.open_decode_center()
    assert result.is_success and result.status == '已打开解算中心'
    assert slot_checks == [] and op.round_by_find_and_click_area.call_count == 0

    result = op.return_to_hub()
    assert result.result == OperationRoundResultEnum.WAIT
    assert result.status == '从解算中心返回主页面'
    assert slot_checks == []
    assert op.round_by_find_and_click_area.call_count == 1
    assert op.ctx.controller.btn_press.call_count == 0


def test_leave_sale_mode_throttles_repeated_cancel_clicks(disk_op, monkeypatch) -> None:
    """退出出售模式时点击「取消出售」后冷却内不连点同坐标按钮。"""
    op = disk_op
    clock = [100.0]
    monkeypatch.setattr('bagel.operation.craft_disk.time.monotonic', lambda: clock[0])
    op.node_clicked = True
    state = {'warehouse': True, 'sale': True}
    op._gain_open = lambda: False
    op._in_disk_warehouse = lambda: state['warehouse']
    op._in_sale_mode = lambda: state['sale']
    clicks = []

    def click(_frame, screen, name):
        assert (screen, name) == ('贝果-存盘仓库', '取消出售')
        clicks.append(clock[0])
        clock[0] += 0.4  # 模拟点击内部的 pre_delay 与 OCR 耗时。
        return op.round_success()

    op.round_by_find_and_click_area = click

    result = op.leave_sale_mode()
    assert result.result == OperationRoundResultEnum.WAIT
    assert result.status == '已取消出售，等待返回存盘仓库'
    assert clicks == [100.0] and op._sale_exit_clicked_at == 100.4
    for elapsed in (0.5, 1.5, 2.5):
        clock[0] = 100.0 + elapsed
        result = op.leave_sale_mode()
        assert result.result == OperationRoundResultEnum.WAIT
        assert result.status == '等待退出出售模式'
        assert clicks == [100.0]

    # 页切换完成后，即使还在冷却窗口内也直接确认退出。
    state['sale'] = False
    clock[0] = 103.0
    result = op.leave_sale_mode()
    assert result.is_success
    assert clicks == [100.0]

    # 冷却结束后若仍在出售模式，可再次点击取消出售。
    state['sale'] = True
    clock[0] = 103.5
    assert op.leave_sale_mode().result == OperationRoundResultEnum.WAIT
    assert clicks == [100.0, 103.5]


def test_click_warehouse_throttles_and_resets_for_new_node(disk_op, monkeypatch) -> None:
    """点击存盘合成/出售后冷却内不连点；换到复用节点时旧时间戳不阻塞首次点击。"""
    op = disk_op
    clock = [100.0]
    monkeypatch.setattr('bagel.operation.craft_disk.time.monotonic', lambda: clock[0])
    clicks = []

    def click(_frame, screen, name):
        assert (screen, name) == ('贝果-解算中心', '存盘合成出售')
        clicks.append(clock[0])
        clock[0] += 0.4  # 模拟点击内部的 pre_delay 与 OCR 耗时。
        return op.round_success()

    op.round_by_find_and_click_area = click
    assert not op.node_clicked
    result = op._click_warehouse()
    assert result.result == OperationRoundResultEnum.WAIT
    assert clicks == [100.0] and op.node_clicked
    assert op._warehouse_clicked_at == 100.4

    for elapsed in (0.5, 1.5, 2.9):
        clock[0] = 100.0 + elapsed
        result = op._click_warehouse()
        assert result.result == OperationRoundResultEnum.WAIT
        assert result.status == '等待进入迷宫存盘仓库'
        assert clicks == [100.0]

    clock[0] = 103.5
    result = op._click_warehouse()
    assert result.result == OperationRoundResultEnum.WAIT
    assert clicks == [100.0, 103.5]

    # 新节点重置 node_clicked 后，紧接着的首次点击不被上个节点的冷却挡住。
    op.node_clicked = False
    clock[0] = 104.0
    result = op._click_warehouse()
    assert result.result == OperationRoundResultEnum.WAIT
    assert clicks == [100.0, 103.5, 104.0]

    clock[0] = 104.5
    result = op._click_warehouse()
    assert result.result == OperationRoundResultEnum.WAIT
    assert clicks == [100.0, 103.5, 104.0]


def test_settle_counts_kept_s_disks_across_all_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    """safe 保留计入/售出不计入、关闭自动出售只读计数、warehouse 只读计数及异常安全降级。"""
    from bagel.defs import SELL_DISK, SELL_MODE_SAFE, SELL_MODE_WAREHOUSE
    from bagel.operation.deposit import BagelDeposit
    from bagel.operation.sell_safe import BagelSellSafeItems
    from bagel.operation.settle import BagelSettleWarehouse
    from bagel.vision.item_vision import BagelSlotMark

    marks = (
        BagelSlotMark(0, Point(100, 100), 'S', SELL_DISK),
        BagelSlotMark(1, Point(200, 100), 'S', SELL_DISK),
        BagelSlotMark(5, Point(100, 200), 'Z', SELL_DISK),  # Z 级不计入
        BagelSlotMark(6, Point(200, 200), 'S', '贵重物品'),
    )
    fake_frame = object()
    monkeypatch.setattr('bagel.operation.settle.scan_sale_slots', lambda _ctx, _frame: ((0, 1, 5, 6), marks))

    # 1. safe + 开启自动出售且未卖 S 级存盘：仅卖贵重物品，2 张 S 级存盘计入
    op_keep = BagelSettleWarehouse(
        Mock(), True, sell_mode=SELL_MODE_SAFE,
        sell_items={'贵重物品': ('S',)}, count_carried_disks=True,
    )
    op_keep.handle_init()
    op_keep.last_screenshot = fake_frame
    monkeypatch.setattr(op_keep, '_close_settle_notice', lambda: None)
    monkeypatch.setattr(op_keep, '_warehouse_ready', lambda: True)
    with patch('bagel.operation.settle.BagelSellSafeItems') as mock_sell:
        mock_sell.STATUS_DONE = BagelSellSafeItems.STATUS_DONE
        mock_sell.return_value.execute.return_value = OperationResult(
            True, BagelSellSafeItems.STATUS_DONE, data={'sale_coins': 1000},
        )
        assert op_keep.sell_new_items().is_success
    assert op_keep.carried_s_disks == 2

    # 2. safe + 开启自动出售且勾中出售 S 级存盘：售出的 S 级存盘不计入
    op_sold = BagelSettleWarehouse(
        Mock(), True, sell_mode=SELL_MODE_SAFE,
        sell_items={SELL_DISK: ('S',)}, count_carried_disks=True,
    )
    op_sold.handle_init()
    op_sold.last_screenshot = fake_frame
    monkeypatch.setattr(op_sold, '_close_settle_notice', lambda: None)
    monkeypatch.setattr(op_sold, '_warehouse_ready', lambda: True)
    with patch('bagel.operation.settle.BagelSellSafeItems') as mock_sell:
        mock_sell.STATUS_DONE = BagelSellSafeItems.STATUS_DONE
        mock_sell.return_value.execute.return_value = OperationResult(
            True, BagelSellSafeItems.STATUS_DONE, data={'sale_coins': 5000},
        )
        assert op_sold.sell_new_items().is_success
    assert op_sold.carried_s_disks == 0

    # 3. safe + 关闭自动出售：仍做只读识别计数，不调用 BagelSellSafeItems
    op_off = BagelSettleWarehouse(
        Mock(), False, sell_mode=SELL_MODE_SAFE, count_carried_disks=True,
    )
    op_off.handle_init()
    op_off.last_screenshot = fake_frame
    monkeypatch.setattr(op_off, '_close_settle_notice', lambda: None)
    monkeypatch.setattr(op_off, '_warehouse_ready', lambda: True)
    with patch('bagel.operation.settle.BagelSellSafeItems') as mock_sell:
        assert op_off.sell_new_items().is_success
        mock_sell.assert_not_called()
    assert op_off.carried_s_disks == 2

    # 4. warehouse 模式：在入仓返回的入仓前截图上只读计数
    op_wh = BagelSettleWarehouse(
        Mock(), True, sell_mode=SELL_MODE_WAREHOUSE, count_carried_disks=True,
    )
    op_wh.handle_init()
    with patch('bagel.operation.settle.BagelDeposit') as mock_dep:
        mock_dep.STATUS_DONE = BagelDeposit.STATUS_DONE
        mock_dep.STATUS_EMPTY = BagelDeposit.STATUS_EMPTY
        mock_dep.STATUS_FULL = BagelDeposit.STATUS_FULL
        mock_dep.return_value.ready_screenshot = fake_frame
        mock_dep.return_value.execute.return_value = OperationResult(True, BagelDeposit.STATUS_DONE)
        assert op_wh.deposit_remaining().is_success
    assert op_wh.carried_s_disks == 2

    # 5. 识别异常或返回 None 时安全降级为 0，不中断主流程
    monkeypatch.setattr('bagel.operation.settle.scan_sale_slots', Mock(side_effect=RuntimeError('boom')))
    op_err = BagelSettleWarehouse(Mock(), False, sell_mode=SELL_MODE_SAFE, count_carried_disks=True)
    op_err.handle_init()
    op_err.last_screenshot = fake_frame
    monkeypatch.setattr(op_err, '_close_settle_notice', lambda: None)
    monkeypatch.setattr(op_err, '_warehouse_ready', lambda: True)
    assert op_err.sell_new_items().is_success
    assert op_err.carried_s_disks == 0

    monkeypatch.setattr('bagel.operation.settle.scan_sale_slots', lambda *_args: None)
    op_none = BagelSettleWarehouse(Mock(), False, sell_mode=SELL_MODE_SAFE, count_carried_disks=True)
    op_none.handle_init()
    op_none.last_screenshot = fake_frame
    monkeypatch.setattr(op_none, '_close_settle_notice', lambda: None)
    monkeypatch.setattr(op_none, '_warehouse_ready', lambda: True)
    assert op_none.sell_new_items().is_success
    assert op_none.carried_s_disks == 0


def _make_app(
    tmp_path: Path,
    *,
    mode: str = 'keycard',
    buy: bool = True,
    auto_craft: bool = True,
    auto_clean: bool = True,
    max_rounds: int = 0,
):
    from bagel.app import BagelApp
    from bagel.config import BagelConfig

    config = BagelConfig(0, f'craft_{mode}_{auto_craft}_{auto_clean}')
    config.mode = mode
    config.auto_clean_warehouse = auto_clean
    config.auto_craft_disk = auto_craft
    config.auto_buy_keycard = buy
    config.buy_keycard_limit = 10
    config.max_success_rounds = max_rounds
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


def test_app_disk_trigger_decoupled_and_reset_on_skip(empty_work_dir: Path) -> None:
    """满 3 张入仓数据存盘触发合成、与自动出售解耦、硬币不足跳过或意外异常后均清零。"""
    from bagel.operation.craft_disk import BagelCraftDisk

    app = _make_app(empty_work_dir, mode='run', buy=False, auto_craft=True, auto_clean=False)
    with (
        patch('bagel.app.BagelSettleWarehouse') as mock_settle,
        patch('bagel.app.BagelReturn') as mock_return,
        patch('bagel.app.BagelCraftDisk') as mock_craft,
    ):
        mock_settle.return_value.pre_deposit_screenshot = None
        mock_return.return_value.execute.return_value = OperationResult(True, '已返回贝果入口')
        mock_craft.return_value.last_screenshot = None

        # 第 1 局入仓 2 张：2/3 不触发（且自动出售已关闭仍计数）
        mock_settle.return_value.execute.return_value = OperationResult(
            True, '已入仓并清空安全箱', data={'sale_completed': False, 'carried_s_disks': 2},
        )
        app._settle_warehouse()
        assert mock_settle.call_args.kwargs['count_carried_disks'] is True
        assert app.disks_since_craft == 2 and not app._craft_pending
        assert app.return_after_success().is_success
        assert app.decide_success_rounds().is_success
        assert mock_craft.call_count == 0

        # 第 2 局入仓 1 张：3/3 触发合成并清零
        mock_settle.return_value.execute.return_value = OperationResult(
            True, '已入仓并清空安全箱', data={'sale_completed': False, 'carried_s_disks': 1},
        )
        mock_craft.return_value.execute.return_value = OperationResult(
            True, BagelCraftDisk.STATUS_CRAFTED,
        )
        app._settle_warehouse()
        assert app.disks_since_craft == 3 and app._craft_pending
        assert app.return_after_success().is_success
        assert app.decide_success_rounds().is_success
        assert mock_craft.call_count == 1
        assert app.disks_since_craft == 0 and not app._craft_pending

        # 硬币不足跳过：仍清零，防止下一局死循环切页
        app.disks_since_craft = 3
        app._craft_pending = True
        mock_craft.return_value.execute.return_value = OperationResult(
            True, BagelCraftDisk.STATUS_SKIPPED_COINS,
        )
        assert app.decide_success_rounds().is_success
        assert mock_craft.call_count == 2
        assert app.disks_since_craft == 0 and not app._craft_pending

        # 意外异常：记日志、清零、不崩溃
        app.disks_since_craft = 3
        app._craft_pending = True
        mock_craft.return_value.execute.side_effect = RuntimeError('unexpected')
        with patch('bagel.app.log.error') as error:
            assert app.decide_success_rounds().is_success
            error.assert_called_once()
            assert error.call_args.kwargs['exc_info'] is True
        assert mock_craft.call_count == 3
        assert app.disks_since_craft == 0 and not app._craft_pending


def test_app_skips_craft_on_stop_conditions(empty_work_dir: Path) -> None:
    """达到局数上限、时间到点、手动停止或门禁卡用完时不再额外切页合成。"""
    with patch('bagel.app.BagelCraftDisk') as mock_craft:
        # 1. 达到成功局数上限
        app_limit = _make_app(empty_work_dir, mode='run', buy=False, auto_craft=True, max_rounds=1)
        app_limit.success_rounds = 1
        app_limit.disks_since_craft = 3
        app_limit._craft_pending = True
        res = app_limit.decide_success_rounds()
        assert res.is_success and res.status == '已成功 1 局'
        assert mock_craft.call_count == 0

        # 2. 达到时间结束条件
        app_time = _make_app(empty_work_dir, mode='run', buy=False, auto_craft=True, max_rounds=0)
        app_time.disks_since_craft = 3
        app_time._craft_pending = True
        with patch.object(app_time, '_time_limit_reason', return_value='已到指定时刻'):
            res_t = app_time.decide_success_rounds()
        assert res_t.is_success and res_t.status == app_time.STATUS_TIME_LIMIT
        assert mock_craft.call_count == 0

        # 3. 手动停止
        app_stop = _make_app(empty_work_dir, mode='run', buy=False, auto_craft=True, max_rounds=0)
        app_stop.disks_since_craft = 3
        app_stop._craft_pending = True
        app_stop.ctx.run_context.is_context_stop = True
        assert app_stop.decide_success_rounds().is_success
        assert mock_craft.call_count == 0

        # 4. 门禁卡用完结束
        app_out = _make_app(empty_work_dir, mode='keycard', buy=False, auto_craft=True, max_rounds=0)
        app_out._stock_known = True
        app_out._card_stocks = {'r1': 0}
        app_out.disks_since_craft = 3
        app_out._craft_pending = True
        res_o = app_out.decide_success_rounds()
        assert res_o.is_success and res_o.status == app_out.STATUS_CARDS_OUT
        assert mock_craft.call_count == 0


def _verify_then_craft(app, events: list[str]) -> None:
    """使用正式入场节点分流，核账后要先退出备战，再由合成操作返回主页面。"""
    assert events == ['buy'] and app._craft_pending
    assert app._maybe_craft_disk() is None and app._craft_pending
    app.initial_clear_pending = False
    app._init_network()
    app._current_node = app._node_map['零携带入场']

    def verify(op: BagelEnter) -> OperationResult:
        assert op.stop_after_stock and op.card_buy_pending == {'r1': 3}
        op._init_network()
        op._current_node = op._node_map['核对房卡库存']
        with patch('bagel.operation.enter.BagelCheckKeycard') as checker:
            checker.return_value.execute.return_value = OperationResult(True, '库存充足', KeycardStock({'r1': 3}, (103, 280)))
            result = op.check_stock()
            assert checker.call_args.kwargs['from_prepare']
        assert result.is_success and op._get_next_node(result) is None
        events.append('verified')
        return OperationResult(True, result.status, result.data)

    with (
        patch.object(app, 'round_by_find_area', return_value=Mock(is_success=False)),
        patch.object(BagelEnter, 'execute', autospec=True, side_effect=verify),
    ):
        result = app.enter()
    assert events == ['buy', 'verified'] and app.attempts == 0
    app._current_node = app._get_next_node(result)
    assert app._current_node.cn == '门禁卡用完结束'
    result = app.finish_cards_out()
    assert events == ['buy', 'verified', 'craft']
    assert app._get_next_node(result).cn == '零携带入场'
    assert not app._craft_pending and app.disks_since_craft == 0


def test_keycard_purchase_runs_before_disk_craft(empty_work_dir: Path) -> None:
    """开房卡模式同时触发买房卡与合成盘子时，必须先买房卡、再合成盘子；买卡失败时不合成。"""
    from bagel.app import BagelApp

    # 1. 成功局：先买卡，后合成
    events: list[str] = []
    app = _make_app(empty_work_dir, mode='keycard', buy=True, auto_craft=True)
    app._stock_known = True
    with (
        patch('bagel.app.BagelSettleWarehouse') as mock_settle,
        patch('bagel.app.BagelReturn') as mock_return,
        patch('bagel.app.BagelBuyKeycard') as mock_buy,
        patch('bagel.app.BagelCraftDisk') as mock_craft,
    ):
        mock_settle.return_value.pre_deposit_screenshot = None
        mock_settle.return_value.execute.return_value = OperationResult(
            True, '已入仓并清空安全箱', data={'sale_completed': False, 'carried_s_disks': 3},
        )
        mock_return.return_value.execute.return_value = OperationResult(True, '已返回贝果入口')
        mock_buy.return_value.submitted = [('房间甲', 3)]
        mock_buy.return_value.execute.side_effect = lambda: (events.append('buy'), OperationResult(True, '已提交兑换，等待核对门禁卡库存'))[1]
        mock_craft.return_value.last_screenshot = None
        mock_craft.return_value.execute.side_effect = lambda: (events.append('craft'), OperationResult(True, '已合成高速迷宫存盘'))[1]

        app._settle_warehouse()
        assert app.return_after_success().is_success and events == []
        decision = app.decide_success_rounds()
        assert decision.is_success and decision.status == BagelApp.STATUS_BUY_CARDS and events == []
        bought = app.auto_buy_cards()
        assert bought.is_success
        _verify_then_craft(app, events)
        mock_craft.return_value.execute.assert_called_once()

    # 2. 买卡因硬币不足失败：直接停止，不再去合成盘子
    events.clear()
    app2 = _make_app(empty_work_dir, mode='keycard', buy=True, auto_craft=True)
    app2._stock_known = True
    app2._craft_pending = True
    app2.disks_since_craft = 3
    with (
        patch('bagel.app.BagelBuyKeycard') as mock_buy,
        patch('bagel.app.BagelCraftDisk') as mock_craft,
    ):
        mock_buy.return_value.submitted = []
        mock_buy.return_value.execute.side_effect = lambda: (
            events.append('buy'),
            OperationResult(False, '门禁卡兑换未完成，可能齿轮硬币不足'),
        )[1]
        mock_craft.return_value.execute.side_effect = lambda: (events.append('craft'), OperationResult(True, '已合成高速迷宫存盘'))[1]

        res = app2.auto_buy_cards()
        assert res.is_fail and '齿轮硬币不足' in res.status
        assert events == ['buy']

    # 3. 失败局需补卡：同样先买卡、后合成
    events.clear()
    app3 = _make_app(empty_work_dir, mode='keycard', buy=True, auto_craft=True)
    app3._stock_known = True
    app3.failure_reason = '测试失败'
    app3._craft_pending = True
    app3.disks_since_craft = 3
    with (
        patch('bagel.app.BagelReturn') as mock_return,
        patch('bagel.app.BagelBuyKeycard') as mock_buy,
        patch('bagel.app.BagelCraftDisk') as mock_craft,
    ):
        mock_return.return_value.execute.return_value = OperationResult(True, '已返回贝果入口')
        mock_buy.return_value.submitted = [('房间甲', 3)]
        mock_buy.return_value.execute.side_effect = lambda: (events.append('buy'), OperationResult(True, '已提交兑换，等待核对门禁卡库存'))[1]
        mock_craft.return_value.last_screenshot = None
        mock_craft.return_value.execute.side_effect = lambda: (events.append('craft'), OperationResult(True, '已合成高速迷宫存盘'))[1]

        decision = app3.decide_defeat_rounds()
        assert decision.is_success and decision.status == BagelApp.STATUS_BUY_CARDS and events == []
        assert app3.auto_buy_cards().is_success
        _verify_then_craft(app3, events)
        mock_craft.return_value.execute.assert_called_once()


@pytest.mark.parametrize(('actual', 'deadline'), [(None, False), (0, False), (2, False), (4, False), (3, True), (3, False)])
def test_purchase_verification_gates_craft(empty_work_dir: Path, actual: int | None, deadline: bool) -> None:
    """两笔都核实且没到截止时间才能合成一次。"""
    app = _make_app(empty_work_dir)
    app._room_names['r2'] = '房间乙'
    app._spawn_rooms['s1'].append('r2')
    app._buy_pending = {'r1': (0, 3), 'r2': (0, 3)}
    app._craft_pending = True
    app.disks_since_craft = 3
    app.initial_clear_pending = False
    with (
        patch.object(app, 'round_by_find_area', return_value=Mock(is_success=False)),
        patch('bagel.app.BagelEnter') as enter,
        patch('bagel.app.BagelCraftDisk') as craft,
        patch.object(app, '_time_limit_reason', return_value='已到指定时刻' if deadline else None),
    ):
        enter.return_value.card_stock = KeycardStock({'r1': 3, 'r2': actual}, (106, 280))
        enter.return_value.execute.return_value = OperationResult(actual == 3, '已核对房卡库存', enter.return_value.card_stock)
        craft.return_value.execute.return_value = OperationResult(True, '已合成高速迷宫存盘')
        result = app.enter()
        craft.assert_not_called()
        if actual == 3 and not deadline:
            assert result.is_success and app.finish_cards_out().status == app.STATUS_CONTINUE
            assert app._cards_bought == 6 and not app._craft_pending
            assert app._maybe_craft_disk() is None
            craft.return_value.execute.assert_called_once()
            return
        if actual == 3:
            assert result.is_success and app.finish_cards_out().status == app.STATUS_TIME_LIMIT
        else:
            assert result.is_fail and '房间乙' in result.status
            assert app._cards_bought == 3 and app._maybe_craft_disk() is None
        assert app.attempts == 0 and app._craft_pending
        craft.assert_not_called()


def test_regular_stock_check_continues_to_zero_loadout() -> None:
    """默认调用仍沿原路径入场，不交回应用执行合成。"""
    op = BagelEnter(Mock(), check_card_stock=True, card_rooms=(('r1', '房间甲'),))
    op.ctx.controller.screenshot.return_value = (0.0, None)
    op._init_network()
    op._current_node = op._node_map['核对房卡库存']
    with patch('bagel.operation.enter.BagelCheckKeycard') as checker:
        checker.return_value.execute.return_value = OperationResult(True, '库存充足', KeycardStock({'r1': 3}, (103, 280)))
        assert op._get_next_node(op.check_stock()).cn == '核对零携带'
