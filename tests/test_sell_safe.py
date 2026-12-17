"""仅出售本局安全箱物品：规划过滤、确认弹窗 1 对 1 核对与逐格点选状态机测试。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from one_dragon.base.geometry.point import Point
from one_dragon.base.operation.operation_round_result import OperationRoundResultEnum
from one_dragon.base.screen import screen_utils
from one_dragon.utils import cv2_utils

from bagel.operation import sell_safe
from bagel.operation.sell_safe import BagelSellSafeItems
from bagel.vision import item_vision, sale_preview
from bagel.vision.item_vision import ITEM_TYPE_OTHER, QUALITY_UNKNOWN, BagelSlotMark
from bagel.vision.sale_preview import (
    PREVIEW_CENTERS,
    PlannedSaleSlot,
    identify_preview_quality,
    is_sellable,
    verify_sale_preview,
)
from bagel.vision.slots import WAREHOUSE_SAFE_CENTERS

REPO_DIR = Path(__file__).resolve().parents[1]
_IDLE = {'放入仓库', '批量出售', '返回研究站'}
_EMPTY_SELL = {'取消出售', '批量选择', '确认出售'}
_PENDING_SELL = {'取消出售', '取消选择', '确认出售'}
_PREVIEW = {'出售确认标题', '出售弹窗确认'}
_GAIN = {'出售获得标题', '出售获得货币', '出售获得确认'}


def test_selection_ignores_ring_pulse_but_detects_dim_check() -> None:
    """空圈变色不算选中，暗色勾号也能独立识别。"""
    center = WAREHOUSE_SAFE_CENTERS[2]
    y, x = np.ogrid[-16:16, -16:16]
    radius_sq = x * x + y * y
    ring = (radius_sq >= 10 ** 2) & (radius_sq <= 13 ** 2)
    base = np.zeros((1080, 1920, 3), dtype=np.uint8)
    cx, cy = center.x + 37, center.y - 48
    base[cy - 16:cy + 16, cx - 16:cx + 16][ring] = (255, 230, 0)
    pulse = base.copy()
    pulse[cy - 16:cy + 16, cx - 16:cx + 16][ring] = (140, 145, 0)
    assert not sale_preview.selection_patch_changed(base, pulse, center)

    selected = pulse.copy()
    for dx in range(-5, 6):
        dy = 3 - abs(dx + 2)
        selected[cy + dy - 1:cy + dy + 2, cx + dx] = (145, 155, 0)
    assert sale_preview.selection_patch_changed(pulse, selected, center)
    assert sale_preview.selection_patch_changed(base, selected, center)


def test_is_sellable_protects_unknown_and_other() -> None:
    """未认出角标（其他）或未知品质的物品一律保留，不进入本局出售清单。"""
    sell_items = {'贵重物品': ('C', 'B', 'A', 'S'), '其他': ('C', 'B', 'A', 'S', 'Z')}
    assert is_sellable(BagelSlotMark(0, Point(267, 897), 'S', '贵重物品'), sell_items) is True
    assert is_sellable(BagelSlotMark(0, Point(267, 897), 'Z', '贵重物品'), sell_items) is False
    assert is_sellable(BagelSlotMark(0, Point(267, 897), 'S', ITEM_TYPE_OTHER), sell_items) is False
    assert is_sellable(BagelSlotMark(0, Point(267, 897), QUALITY_UNKNOWN, '贵重物品'), sell_items) is False


def test_safe_sale_disk_uses_warehouse_badge_and_selected_quality() -> None:
    """用结算仓库实拍存盘和模拟的 Z 品质色带验证逐格筛选，默认不卖存盘。"""
    from bagel.defs import DEFAULT_SELL_ITEMS

    strip = cv2_utils.read_image(str(REPO_DIR / 'docs/materials/item_badges/maze_disk_samples.webp'))
    screen = np.zeros((1080, 1920, 3), dtype=np.uint8)
    for center in WAREHOUSE_SAFE_CENTERS:
        x, y = center.x, center.y
        screen[y - 70:y + 60, x - 50:x + 50] = strip[:, 275:375]
    last = WAREHOUSE_SAFE_CENTERS[-1]
    x, y = last.x, last.y
    screen[y - 28:y + 20, x - 36:x - 30] = (220, 45, 45)
    screen[y - 28:y + 20, x + 30:x + 36] = (220, 45, 45)
    for items, expected in (
        (DEFAULT_SELL_ITEMS, []),
        ({'数据存盘': ('S',)}, [0, 1, 2, 3]),
        ({'数据存盘': ('Z',)}, [4]),
    ):
        plan = sale_preview.plan_safe_sale(screen, items)
        assert plan is not None
        assert [slot.index for slot in plan[1]] == expected
        assert all(slot.item_type == '数据存盘' for slot in plan[1])


def test_preview_quality_and_verify_on_real_sell_confirm_archive() -> None:
    """在实机 1080p 归档图 sell_confirm.webp 上验证弹窗品质识别与 1 对 1 核对拦截。"""
    path = REPO_DIR / 'docs' / 'materials' / 'screens' / 'sell_confirm.webp'
    screen = cv2_utils.read_image(str(path))
    assert screen is not None and screen.shape == (1080, 1920, 3)

    assert identify_preview_quality(screen, PREVIEW_CENTERS[0]) == 'Z'
    assert identify_preview_quality(screen, PREVIEW_CENTERS[1]) == 'A'

    # 直接裁剪同一弹窗的图标，单独验证数量、品质和一一匹配
    icon0 = item_vision.icon_patch(screen, PREVIEW_CENTERS[0], 26)
    icon1 = item_vision.icon_patch(screen, PREVIEW_CENTERS[1], 26)
    assert icon0 is not None and icon1 is not None

    planned_ok = (
        PlannedSaleSlot(0, WAREHOUSE_SAFE_CENTERS[0], 'Z', '贵重物品', icon0),
        PlannedSaleSlot(1, WAREHOUSE_SAFE_CENTERS[1], 'A', '贵重物品', icon1),
    )
    res_ok = verify_sale_preview(screen, planned_ok)
    assert res_ok.ok and res_ok.preview_count == 2

    # 顺序互换仍能 1 对 1 匹配
    assert verify_sale_preview(screen, (planned_ok[1], planned_ok[0])).ok

    # 数量不符（弹窗多出旧库存）必须拒绝
    res_extra = verify_sale_preview(screen, (planned_ok[0],))
    assert not res_extra.ok and '物品数不符' in res_extra.reason

    # 品质不符必须拒绝
    wrong_quality = (
        PlannedSaleSlot(0, WAREHOUSE_SAFE_CENTERS[0], 'S', '贵重物品', icon0),
        planned_ok[1],
    )
    assert not verify_sale_preview(screen, wrong_quality).ok

    # 图标被换成无关色块必须拒绝
    fake_icon = np.zeros_like(icon0)
    wrong_icon = (
        PlannedSaleSlot(0, WAREHOUSE_SAFE_CENTERS[0], 'Z', '贵重物品', fake_icon),
        planned_ok[1],
    )
    assert not verify_sale_preview(screen, wrong_icon).ok


def test_preview_icon_across_warehouse_and_confirmation() -> None:
    """实拍安全箱下标 2 的 Z 级泡面对应弹窗下标 0，其余九组均不匹配。"""
    screens = REPO_DIR / 'docs/materials/screens'
    warehouse = cv2_utils.read_image(str(screens / 'warehouse_after_settle.webp'))
    dialog = cv2_utils.read_image(str(screens / 'sell_confirm.webp'))
    for i, center in enumerate(WAREHOUSE_SAFE_CENTERS):
        icon = item_vision.icon_patch(warehouse, center, item_vision.STACK_ICON_HALF)
        assert icon is not None
        for j, target in enumerate(PREVIEW_CENTERS[:2]):
            window = item_vision.icon_patch(dialog, target, sale_preview.PREVIEW_WINDOW_HALF)
            score = sale_preview.preview_icon_match_score(icon, window)
            if (i, j) == (2, 0):
                assert score >= sale_preview.PREVIEW_ICON_MATCH_MIN
            else:
                assert -1 < score < sale_preview.PREVIEW_ICON_MATCH_MIN, (i, j, score)


class _SafeSaleHarness:
    """用真实节点和边回放 BagelSellSafeItems。"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, planned: tuple[PlannedSaleSlot, ...], safe_before: tuple[int, ...]) -> None:
        self.op = op = BagelSellSafeItems(Mock(), planned, safe_before)
        self.time: float = 0.0
        self.warehouse_text: str = '全部(216/280)'
        self.gain_text: str = '320000'
        self.safe: tuple[int, ...] | None = safe_before
        self.changed_slots: set[int] = set()
        self.preview_qualities = [slot.quality for slot in planned]
        self.preview_score = 0.85
        self.area_clicks: list[str] = []
        self.point_clicks: list[Point] = []
        self.shots = Mock()

        monkeypatch.setattr(sell_safe, 'safe_occupied_indices', lambda _: self.safe)
        monkeypatch.setattr(
            sell_safe,
            'read_area',
            lambda *args: self.warehouse_text if args[-1] == '仓库数量' else self.gain_text,
        )
        monkeypatch.setattr(
            sell_safe,
            'selection_patch_changed',
            lambda _before, _after, center: any(
                center == WAREHOUSE_SAFE_CENTERS[idx] for idx in self.changed_slots
            ),
        )
        # 只模拟弹窗图像读数，数量、品质和图标的判断走正式核对逻辑。
        monkeypatch.setattr(
            sale_preview, 'slot_occupied', lambda _, center: center in PREVIEW_CENTERS[:len(self.preview_qualities)],
        )
        monkeypatch.setattr(
            sale_preview, 'identify_preview_quality', lambda _, center: self.preview_qualities[PREVIEW_CENTERS.index(center)],
        )
        monkeypatch.setattr(sale_preview, 'preview_icon_match_score', lambda *_: self.preview_score)
        monkeypatch.setattr('bagel.screenshot.save_screenshot', self.shots)
        monkeypatch.setattr(BagelSellSafeItems, 'operation_usage_time', property(lambda _: self.time))
        # 保留框架的 until_find_all 和节点转移逻辑，只替换图像识别、点击与点击前等待。
        monkeypatch.setattr('one_dragon.base.operation.operation.time.sleep', lambda _: None)
        monkeypatch.setattr(screen_utils, 'find_and_click_area', self._click_area)
        monkeypatch.setattr(screen_utils, 'find_area', self._find_area)
        op.ctx.screen_loader.get_area.return_value.goto_list = []
        op.ctx.controller.click.side_effect = self._click_point
        op.last_screenshot = np.zeros((1080, 1920, 3), dtype=np.uint8)
        op.need_check_game_win = False
        op._init_network()

    def _find_area(self, area_name: str, **_kwargs) -> screen_utils.FindAreaResultEnum:
        return screen_utils.FindAreaResultEnum.TRUE if area_name in self.visible else screen_utils.FindAreaResultEnum.FALSE

    def _click_area(self, area_name: str, **_kwargs) -> screen_utils.OcrClickResultEnum:
        assert area_name in self.visible
        self.area_clicks.append(area_name)
        return screen_utils.OcrClickResultEnum.OCR_CLICK_SUCCESS

    def open_sell(self) -> None:
        assert self.step(_IDLE).result == OperationRoundResultEnum.WAIT
        assert self.step(_EMPTY_SELL).is_success

    def open_preview(self) -> None:
        self.open_sell()
        assert self.step(_EMPTY_SELL).result == OperationRoundResultEnum.WAIT
        for i, slot in enumerate(self.op.planned, 1):
            self.changed_slots.add(slot.index)
            selected = self.step(_PENDING_SELL)
            assert not selected.is_fail and selected.is_success == (i == len(self.op.planned))
        assert self.step(_PENDING_SELL).result == OperationRoundResultEnum.WAIT
        assert self.step(_PREVIEW).is_success

    def _click_point(self, point: Point) -> None:
        self.point_clicks.append(point)

    def step(self, visible: set[str], delta: float = 0.5):
        op = self.op
        self.time += delta
        op.last_screenshot_time = self.time
        self.visible = visible
        op._has_area = visible.__contains__  # type: ignore[method-assign]
        result = op._current_node.op_method(op)
        if result.is_success:
            op._current_node = op._get_next_node(result)
            op._reset_status_for_new_node()
        return result


def test_slow_sell_bar_does_not_toggle_selected_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    slot = PlannedSaleSlot(1, WAREHOUSE_SAFE_CENTERS[1], 'S', '战术棱镜', None)
    h = _SafeSaleHarness(monkeypatch, (slot,), safe_before=(0, 1))
    assert h.step(_IDLE).result == OperationRoundResultEnum.WAIT
    for _ in range(4):
        assert h.step(set()).result == OperationRoundResultEnum.RETRY
    assert h.step(_EMPTY_SELL).is_success
    assert not h.point_clicks
    assert h.step(_EMPTY_SELL).result == OperationRoundResultEnum.WAIT
    h.changed_slots.add(1)
    for visible in [set()] * 4 + [_EMPTY_SELL] * 4:
        assert h.step(visible).result == OperationRoundResultEnum.WAIT
    assert h.step(_PENDING_SELL).is_success
    assert h.point_clicks == [slot.center]


def test_unchanged_slot_can_retry_after_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    slot = PlannedSaleSlot(1, WAREHOUSE_SAFE_CENTERS[1], 'S', '战术棱镜', None)
    h = _SafeSaleHarness(monkeypatch, (slot,), safe_before=(1,))
    h.open_sell()
    h.step(_EMPTY_SELL)
    h.step(_EMPTY_SELL, delta=1.6)
    assert h.point_clicks == [slot.center, slot.center]


def test_sell_safe_items_happy_path_keeps_old_stock_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """仅点选计划中的 2 个安全箱格、弹窗 1 对 1 通过后确认，保留格与右侧仓库旧库存零变动。"""
    planned = (
        PlannedSaleSlot(1, WAREHOUSE_SAFE_CENTERS[1], 'S', '战术棱镜', None),
        PlannedSaleSlot(2, WAREHOUSE_SAFE_CENTERS[2], 'A', '贵重物品', None),
    )
    h = _SafeSaleHarness(monkeypatch, planned, safe_before=(0, 1, 2, 3))

    h.open_sell()
    assert h.area_clicks == ['批量出售']

    # 点第 1 个计划格并核对选中态
    first_wait = h.step(_EMPTY_SELL)
    assert not first_wait.is_success and not first_wait.is_fail
    assert h.point_clicks == [WAREHOUSE_SAFE_CENTERS[1]]
    h.changed_slots.add(1)
    second_wait = h.step(_PENDING_SELL)
    assert not second_wait.is_success and not second_wait.is_fail
    assert h.point_clicks == [WAREHOUSE_SAFE_CENTERS[1], WAREHOUSE_SAFE_CENTERS[2]]
    h.changed_slots.add(2)
    assert h.step(_PENDING_SELL).is_success  # 点选完成

    assert h.step(_PENDING_SELL).result == OperationRoundResultEnum.WAIT  # 点击确认出售
    assert h.step(_PREVIEW).is_success  # 确认弹窗已出现
    assert h.step(_PREVIEW).is_success  # 核对通过并确认出售弹窗
    assert h.area_clicks[-2:] == ['确认出售', '出售弹窗确认']

    gain_wait = h.step(_GAIN)
    assert not gain_wait.is_success and not gain_wait.is_fail
    assert h.area_clicks[-1] == '出售获得确认'
    # 模拟售出后：格 1、2 清空，保留格 0、3 仍在，仓库旧库存 216 不变
    h.safe = (0, 3)
    done = h.step(_IDLE)
    assert done.is_success and done.status == BagelSellSafeItems.STATUS_DONE
    assert done.data == {'sale_coins': 320000, 'sold_count': 2}
    h.shots.assert_not_called()


@pytest.fixture
def sale(monkeypatch: pytest.MonkeyPatch) -> _SafeSaleHarness:
    slot = PlannedSaleSlot(1, WAREHOUSE_SAFE_CENTERS[1], 'S', '贵重物品', None)
    return _SafeSaleHarness(monkeypatch, (slot,), safe_before=(0, 1))


@pytest.mark.parametrize('qualities', [['S', 'S'], ['A']])
def test_preview_count_or_quality_mismatch_stops_on_second_frame(
    sale: _SafeSaleHarness, qualities: list[str],
) -> None:
    sale.open_preview()
    sale.preview_qualities = qualities
    assert sale.step(_PREVIEW).result == OperationRoundResultEnum.WAIT
    assert '出售弹窗确认' not in sale.area_clicks
    sale.shots.assert_not_called()
    failed = sale.step(_PREVIEW)
    assert failed.is_fail and '拒绝确认出售' in failed.status
    assert '出售弹窗确认' not in sale.area_clicks
    sale.shots.assert_called_once()
    assert sale.shots.call_args.args[-1] == 'BagelSalePreviewMismatch'


def test_preview_fade_in_recovers_on_second_frame(sale: _SafeSaleHarness) -> None:
    sale.open_preview()
    sale.preview_qualities = []
    assert sale.step(_PREVIEW).result == OperationRoundResultEnum.WAIT
    sale.preview_qualities = ['S']
    assert sale.step(_PREVIEW).is_success
    assert sale.area_clicks.count('出售弹窗确认') == 1
    sale.shots.assert_not_called()


def test_alternating_preview_mismatches_are_bounded(sale: _SafeSaleHarness) -> None:
    """不同原因交替出现时也不能无限复核或拼凑不同帧的核对结果。"""
    sale.open_preview()
    sale.preview_score = 0.3
    for quality in ('S', 'A', 'S', 'A', 'S'):
        sale.preview_qualities = [quality]
        assert sale.step(_PREVIEW).result == OperationRoundResultEnum.WAIT
    sale.preview_qualities = ['A']
    assert sale.step(_PREVIEW).is_fail
    assert '出售弹窗确认' not in sale.area_clicks
    sale.shots.assert_called_once()


@pytest.mark.parametrize('last_score', [0.60, 0.599])
def test_animated_icon_must_match_within_six_frames(
    sale: _SafeSaleHarness, last_score: float, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """动态 S 卡低分期间绝不确认，最后一帧也必须达到 0.60。"""
    sale.open_preview()
    wait = Mock()
    monkeypatch.setattr(sale.op, '_after_round_wait', wait)
    for score in (0.504, 0.330, 0.142, 0.107, 0.555):
        sale.preview_score = score
        assert sale.step(_PREVIEW, delta=0.4).result == OperationRoundResultEnum.WAIT
        assert wait.call_args.kwargs['wait'] == 0.4
        assert '出售弹窗确认' not in sale.area_clicks
        sale.shots.assert_not_called()
    sale.preview_score = last_score
    result = sale.step(_PREVIEW, delta=0.4)
    if last_score == 0.60:
        assert result.is_success
        assert sale.area_clicks.count('出售弹窗确认') == 1
        sale.shots.assert_not_called()
    else:
        assert result.is_fail and '拒绝确认出售' in result.status
        assert '出售弹窗确认' not in sale.area_clicks
        sale.shots.assert_called_once()
        assert sale.shots.call_args.args[-1] == 'BagelSalePreviewMismatch'


@pytest.mark.parametrize('recover', [True, False])
def test_before_sale_rechecks_unreadable_count_once(sale: _SafeSaleHarness, recover: bool) -> None:
    sale.warehouse_text = ''
    assert sale.step(_IDLE).result == OperationRoundResultEnum.RETRY
    assert not sale.area_clicks
    if recover:
        sale.warehouse_text = '全部(216/280)'
        sale.open_preview()
        assert sale.step(_PREVIEW).is_success
        # 售前复核不能占用售后等待安全箱刷新的机会。
        assert sale.step(_IDLE).result == OperationRoundResultEnum.RETRY
        sale.safe = (0,)
        assert sale.step(_IDLE).is_success
        assert sale.area_clicks == ['批量出售', '确认出售', '出售弹窗确认']
    else:
        assert sale.step(_IDLE).is_fail
        assert not sale.area_clicks


def test_open_sell_overlapping_bars_still_lead_to_selection(sale: _SafeSaleHarness) -> None:
    """已点击后两套底栏同时命中，框架直接返回区域名，仍应进入点选。"""
    assert sale.step(_IDLE).result == OperationRoundResultEnum.WAIT
    assert sale.step(_IDLE | _EMPTY_SELL).status == '批量出售'
    assert sale.step(_EMPTY_SELL).result == OperationRoundResultEnum.WAIT
    assert sale.area_clicks == ['批量出售']
    assert sale.point_clicks == [WAREHOUSE_SAFE_CENTERS[1]]


@pytest.mark.parametrize(('count', 'safe'), [('', (0,)), ('全部(216/280)', None), ('全部(216/280)', (0, 1))])
@pytest.mark.parametrize('recover', [True, False])
def test_after_sale_rechecks_warehouse_once(
    sale: _SafeSaleHarness, count: str, safe: tuple[int, ...] | None, recover: bool,
) -> None:
    sale.open_preview()
    assert sale.step(_PREVIEW).is_success
    assert sale.step(_GAIN).result == OperationRoundResultEnum.WAIT
    sale.warehouse_text, sale.safe = count, safe
    assert sale.step(_IDLE).result == OperationRoundResultEnum.RETRY
    sale.shots.assert_not_called()
    if recover:
        sale.warehouse_text, sale.safe = '全部(216/280)', (0,)
        assert sale.step(_IDLE).is_success
        sale.shots.assert_not_called()
    else:
        assert sale.step(_IDLE).is_fail
        sale.shots.assert_called_once()
        assert sale.shots.call_args.args[-1] == 'BagelSalePreview'
    assert sale.area_clicks == ['批量出售', '确认出售', '出售弹窗确认', '出售获得确认']


def test_sell_safe_fails_if_unintended_slot_changes_or_warehouse_shrinks(monkeypatch: pytest.MonkeyPatch) -> None:
    """点选期间其他格子意外变化、或出售后右侧仓库旧库存减少，均立即失败。"""
    planned = (PlannedSaleSlot(1, WAREHOUSE_SAFE_CENTERS[1], 'S', '战术棱镜', None),)
    h1 = _SafeSaleHarness(monkeypatch, planned, safe_before=(0, 1))
    h1.open_sell()
    wait_res1 = h1.step(_EMPTY_SELL)
    assert not wait_res1.is_success and not wait_res1.is_fail
    h1.changed_slots.update({0, 1})  # 保留格 0 意外被选中
    failed_sel = h1.step(_PENDING_SELL)
    assert failed_sel.is_fail and '意外变化' in failed_sel.status

    h2 = _SafeSaleHarness(monkeypatch, planned, safe_before=(0, 1))
    h2.open_preview()
    assert h2.step(_PREVIEW).is_success
    # 即使安全箱也没刷新，仓库占用下降仍优先立即停止。
    h2.warehouse_text = '全部(215/280)'  # 旧库存意外减少 1
    failed_wh = h2.step(_IDLE)
    assert failed_wh.is_fail and '仓库占用下降' in failed_wh.status
    h2.shots.assert_called_once()


def test_selection_must_still_match_before_preview(monkeypatch: pytest.MonkeyPatch) -> None:
    """待售底栏仍在，但已选格被替换时不能继续点确认。"""
    planned = (PlannedSaleSlot(1, WAREHOUSE_SAFE_CENTERS[1], 'S', '战术棱镜', None),)
    h = _SafeSaleHarness(monkeypatch, planned, safe_before=(0, 1))
    h.open_sell()
    h.step(_EMPTY_SELL)
    h.changed_slots.add(1)
    assert h.step(_PENDING_SELL).is_success
    h.changed_slots = {0}
    assert h.step(_PENDING_SELL).is_fail
    assert h.area_clicks == ['批量出售']
