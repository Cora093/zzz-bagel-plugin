from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import cv2
import numpy as np
from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils.log_utils import log

from .. import screenshot
from ..defs import CLEAN_QUALITIES, CLEAN_TYPES
from ..stats import parse_value
from ..vision.name_guard import load_names
from ..vision.protection import load_icons
from ..vision.screen import (
    parse_capacity_pair,
    parse_filter_count,
    read_area,
    read_coin_value,
)
from ..vision.slots import safe_occupied_indices
from .operation import BagelOperation

if TYPE_CHECKING:
    from cv2.typing import MatLike
    from one_dragon.base.operation.operation_round_result import OperationRoundResult
    from zzz_od.context.zzz_context import ZContext

# 所有按钮都须核对，不能随默认方案缩小，否则会漏掉上一步留下的选中项。
FILTER_AREAS: tuple[str, ...] = tuple(
    f'筛选-{name}' for name in ('全部', *CLEAN_TYPES, *CLEAN_QUALITIES)
)
# 选中底色覆盖大片按钮；未选中的彩色图标（门禁卡实测约 0.025）不能当成过渡态。
_FILTER_SELECTED_MIN: float = 0.2
_FILTER_UNSELECTED_MAX: float = 0.08


@dataclass
class _SaleCheck:
    """只属于当前出售步骤。取消重筛时保留初始基线，不跨步重用。"""

    capacity: tuple[int, int] | None = None
    balance: int | None = None
    price: int | None = None
    preview: MatLike | None = None
    gain_closed: bool = False
    can_retry: bool = True
    cancelled: bool = False
    retried: bool = False
    waiting_since: float = 0
    last_frame: float = 0
    state: str = '未知画面'
    state_since: float = 0
    frames: int = 0


class BagelCleanWarehouse(BagelOperation):
    """执行显式指定的一步出售，逐项核对快速选择并确认出售结果。"""

    STATUS_SKIPPED: str = '没有可出售物品'
    STATUS_DONE: str = '确认出售已完成'

    def __init__(
        self, ctx: ZContext, filter_areas: tuple[str, ...],
        *, allow_safe_items: bool = False,
    ) -> None:
        """入仓后调用；不点整理，不点自动转化货币。"""
        super().__init__(ctx, op_name='贝果-仓库清理', timeout_seconds=90)
        if len(set(filter_areas)) != len(filter_areas) or any(name not in FILTER_AREAS or name == '筛选-全部' for name in filter_areas):
            raise ValueError('清理筛选包含重复或未知区域')
        if (not any(f'筛选-{name}' in filter_areas for name in CLEAN_TYPES)
                or not any(f'筛选-{name}' in filter_areas for name in CLEAN_QUALITIES)):
            raise ValueError('清理每一步都要同时选择类型和品质')
        self.filter_areas: frozenset[str] = frozenset(filter_areas)
        self._filter_count: int | None = None
        self._safe_was_clear: bool = False
        self.allow_safe_items: bool = allow_safe_items
        self._safe_before: tuple[int, ...] | None = None
        self._warehouse_before: int | None = None
        self._pending_filter: str | None = None
        self._filter_clicked_at: float = 0
        self._filter_missing_frames: int = 0
        self._sale = _SaleCheck()
        self.sale_coins: int | None = None
        """「获得」弹窗上的齿轮硬币数，只用于统计日志；读不到为 None。"""

    def handle_init(self) -> None:
        """每次执行清空勾选进度。"""
        super().handle_init()
        self._filter_count = None
        self._safe_was_clear = False
        self._safe_before = None
        self._warehouse_before = None
        self._pending_filter = None
        self._filter_clicked_at = 0
        self._filter_missing_frames = 0
        self._sale = _SaleCheck()
        self.sale_coins = None

    def handle_pause(self) -> None:
        """人工暂停后不自动重卖，避免把暂停期间的操作算进本次出售。"""
        super().handle_pause()
        self._sale.frames = 0
        self._sale.can_retry = False

    def _has_area(self, area_name: str) -> bool:
        """当前帧是否命中仓库指定文字区。"""
        return self.round_by_find_area(
            self.last_screenshot, '贝果-仓库', area_name,
        ).is_success

    def _warehouse_idle(self) -> bool:
        """仓库主界面；研究站打开仓库时没有结算页的返回研究站按钮。"""
        return all(self._has_area(name) for name in ('放入仓库', '批量出售'))

    def _safe_clear(self) -> bool:
        """仅在仓库主界面核对安全箱；出售弹窗会遮挡格子。"""
        return self._warehouse_idle() and safe_occupied_indices(self.last_screenshot) == ()

    def _warehouse_count(self) -> int | None:
        """读取仓库占用；文字不清晰时不能验证腾位。"""
        pair = parse_capacity_pair(read_area(self.ctx, self.last_screenshot, '贝果-仓库', '仓库数量'))
        return None if pair is None else pair[0]

    def _in_filter(self) -> bool:
        """快速选择弹窗是否打开。"""
        return self._has_area('快速选择标题')

    def _require_filter(self) -> OperationRoundResult | None:
        """标题缺失时只读复查，不能用单帧异常截图断言弹窗已关闭。"""
        if self._in_filter():
            self._filter_missing_frames = 0
            return None
        self._filter_missing_frames += 1
        if self._filter_missing_frames <= 3:
            return self.round_wait('快速选择暂未识别，等待新截图', wait=0.25)
        return self.round_fail('快速选择连续4帧未识别，停止并保留现场')

    def _sell_bar(self) -> str | None:
        """勾选物品后「批量选择」变成「取消选择」。"""
        if self._has_area('取消出售'):
            if self._has_area('取消选择') and self._has_area('确认出售'):
                return '待售界面'
            if self._has_area('批量选择'):
                return '未选物品的出售界面'
        return None

    def _coins(self, name: str) -> int | None:
        """恢复只接受完整数字，含其他字符或读数缺失时放弃自动重卖。"""
        text = read_coin_value(self.ctx, self.last_screenshot, '贝果-仓库', name).strip()
        return int(text) if text.isascii() and text.isdecimal() else None

    def _unchanged(self) -> bool:
        """必须在仓库全部页，库存、安全箱和余额都与最初一致。"""
        sale = self._sale
        header = read_area(self.ctx, self.last_screenshot, '贝果-仓库', '仓库数量')
        return (
            sale.capacity is not None and '全部' in header and parse_capacity_pair(header) == sale.capacity
            and self._safe_before is not None and safe_occupied_indices(self.last_screenshot) == self._safe_before
            and sale.balance is not None and self._coins('齿轮硬币余额') == sale.balance
        )

    def _filter_states(self) -> dict[str, bool] | None:
        """读取全部筛选按钮的蓝底选中态；过渡色或区域缺失时不作判断。"""
        states: dict[str, bool] = {}
        for name in FILTER_AREAS:
            area = self.ctx.screen_loader.get_area('贝果-仓库', name)
            if area is None:
                return None
            rect = area.pc_rect
            crop = self.last_screenshot[rect.y1:rect.y2, rect.x1:rect.x2]
            if crop.size == 0 or crop.ndim != 3:
                return None
            # 原生实拍：选中底色 RGB 约 (0, 145, 255)，未选中为深灰。
            blue = (crop[:, :, 0] < 80) & (crop[:, :, 1] > 80) & (crop[:, :, 2] > 180)
            ratio = float(np.mean(blue))
            if ratio >= _FILTER_SELECTED_MIN:
                states[name] = True
            elif ratio <= _FILTER_UNSELECTED_MAX:
                states[name] = False
            else:
                return None
        return states

    @node_from(from_name='等待回到仓库', status='重新筛选本步')
    @operation_node(name='打开批量出售', is_start_node=True, node_max_retry_times=8)
    def open_sell(self) -> OperationRoundResult:
        """进入出售态；已在弹窗或出售底栏则跳过。"""
        try:
            if load_names(self.ctx) or load_icons(self.ctx):
                return self.round_fail('保护名单非空，已阻止仓库批量出售，请切换到仅卖本局')
        except (OSError, ValueError, cv2.error) as exc:
            return self.round_fail(f'物品保护名单异常，停止出售：{exc}')
        if self._sale.retried:
            if self.last_screenshot_time <= self._sale.last_frame:
                return self.round_retry('重新筛选前等待仓库新截图', wait=0.5)
            if not self._sale.can_retry or not self._warehouse_idle() or not self._unchanged():
                return self.round_fail('重新出售前仓库状态变化或不明，停止并保留现场')
        elif self._warehouse_idle():
            self._safe_before = safe_occupied_indices(self.last_screenshot)
            if self._safe_before is None:
                return self.round_fail('安全箱格子状态不明，不能批量出售，停止并保留现场')
            if self._safe_before and not self.allow_safe_items:
                return self.round_fail('安全箱里仍有物品，不能批量出售，停止并保留现场')
            self._safe_was_clear = not self._safe_before
            header = read_area(self.ctx, self.last_screenshot, '贝果-仓库', '仓库数量')
            pair = parse_capacity_pair(header)
            if pair is None:
                return self.round_fail('出售前无法读取仓库占用，停止并保留现场')
            self._warehouse_before = pair[0]
            self._sale.capacity = pair if '全部' in header else None
            self._sale.balance = self._coins('齿轮硬币余额')
        elif not self._safe_was_clear and not (self.allow_safe_items and self._safe_before is not None):
            return self.round_fail('出售前未确认安全箱清空，停止并保留现场')
        if self._in_filter():
            return self.round_success('已到快速选择')
        bar = self._sell_bar()
        if bar == '待售界面':
            return self.round_fail('打开出售时已有选中物品，停止并保留现场')
        if bar:
            return self.round_success('已到批量出售')
        if not self._has_area('批量出售'):
            return self.round_retry('未识别仓库出售入口', wait=0.6)
        return self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-仓库', '批量出售',
            success_wait=0.8, retry_wait=0.6,
        )

    @node_from(from_name='打开批量出售', status='批量出售')
    @node_from(from_name='打开批量出售', status='已到批量出售')
    @operation_node(name='打开快速选择', node_max_retry_times=8)
    def open_filter(self) -> OperationRoundResult:
        """打开快速选择；已打开则往下勾选。"""
        if self._in_filter():
            return self.round_success('已到快速选择')
        return self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-仓库', '批量选择',
            success_wait=0.8, retry_wait=0.6,
        )

    @node_from(from_name='打开批量出售', status='已到快速选择')
    @node_from(from_name='打开快速选择')
    @operation_node(name='勾选筛选', node_max_retry_times=8, timeout_seconds=25)
    def tick_filter(self) -> OperationRoundResult:
        """先取消禁止项，再补选目标项；每次点击后回读，不盲目翻转已有选择。"""
        pending = self._require_filter()
        if pending is not None:
            return pending
        states = self._filter_states()
        if self._pending_filter is not None:
            name = self._pending_filter
            if states is not None and states[name] == (name in self.filter_areas):
                self._pending_filter = None
            elif self.operation_usage_time - self._filter_clicked_at >= 3:
                return self.round_fail(f'{name}点击后未能核对目标状态，停止并保留现场')
            else:
                return self.round_wait('等待筛选状态更新', wait=0.25)
        if states is None:
            return self.round_retry('筛选状态不清晰', wait=0.5)
        # 先取消范围外的选项，避免切换步骤时暂时扩大类型与品质的组合。
        ordered = sorted(states, key=lambda name: name in self.filter_areas)
        for name in ordered:
            selected = states[name]
            if selected == (name in self.filter_areas):
                continue
            result = self.round_by_find_and_click_area(
                self.last_screenshot, '贝果-仓库', name,
                pre_delay=0.15, retry_wait=0.5,
            )
            if result.is_success:
                self._pending_filter = name
                self._filter_clicked_at = self.operation_usage_time
                return self.round_wait('等待筛选状态更新', wait=0.25)
            return result
        return self.round_success('勾选完成')

    @node_from(from_name='勾选筛选', status='勾选完成')
    @operation_node(name='读取筛选数量')
    def read_count(self) -> OperationRoundResult:
        """用弹窗里的件数决定要不要点确认出售。"""
        pending = self._require_filter()
        if pending is not None:
            return pending
        states = self._filter_states()
        if states is None or any(selected != (name in self.filter_areas) for name, selected in states.items()):
            return self.round_fail('筛选条件不符，停止并保留现场')
        text = read_area(self.ctx, self.last_screenshot, '贝果-仓库', '筛选数量')
        count = parse_filter_count(text)
        if count is None:
            return self.round_fail(f'无法读取筛选数量（{text}），停止并保留现场')
        if self._sale.retried and count != self._filter_count:
            return self.round_fail('重新筛选后待售件数变化，停止并保留现场')
        self._filter_count = count
        log.info('贝果出售筛选：条件=%s；命中=%s件，允许安全箱参与=%s；仓库基线=%s，安全箱基线=%s',
                 '、'.join(name.removeprefix('筛选-') for name in sorted(self.filter_areas)),
                 count, self.allow_safe_items, self._warehouse_before, self._safe_before)
        if count <= 0:
            return self.round_success('无需出售')
        return self.round_success('有待出售')

    @node_from(from_name='读取筛选数量')
    @operation_node(name='确认筛选', node_max_retry_times=8)
    def confirm_filter(self) -> OperationRoundResult:
        """点确认后必须看到快速选择关掉，才去决定是否出售。"""
        if not self._in_filter():
            return self.round_success('筛选确认')
        return self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-仓库', '筛选确认',
            until_not_find_all=[('贝果-仓库', '快速选择标题')],
            success_wait=0.8, retry_wait=0.6,
        )

    @node_from(from_name='确认筛选', status='筛选确认')
    @operation_node(name='决定是否出售')
    def decide_sell(self) -> OperationRoundResult:
        """0 件则取消出售态；有件才点确认出售。"""
        if self._filter_count is None:
            return self.round_fail('缺少筛选数量')
        if self._filter_count <= 0:
            return self.round_success('跳过出售')
        return self.round_success('去确认出售')

    @node_from(from_name='决定是否出售', status='去确认出售')
    @operation_node(name='点击确认出售', node_max_retry_times=8)
    def click_sell(self) -> OperationRoundResult:
        """卖掉当前选中项。快速选择还开着时，底栏确认出售被挡住，不去找它。"""
        if self._in_filter():
            return self.round_retry('快速选择未关闭', wait=0.5)
        if self._sale.retried and not self._sale.can_retry:
            return self.round_fail('重新出售期间发生暂停，停止并保留现场')
        if self._sale.retried and self.node_clicked:
            if self._has_area('出售确认标题'):
                return self.round_success('确认出售')
            return self.round_retry('等待重新出售确认弹窗', wait=0.5)
        if self._sale.retried and not (
            self._has_area('取消出售') and self._has_area('取消选择')
            and self._unchanged() and self._coins('待售金额') == self._sale.price
        ):
            return self.round_fail('重新筛选后待售金额或库存无法核对，停止并保留现场')
        return self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-仓库', '确认出售',
            until_find_all=[('贝果-仓库', '出售确认标题')],
            success_wait=1.0, retry_wait=0.6,
        )

    @node_from(from_name='点击确认出售', status='确认出售')
    @node_from(from_name='点击确认出售', status='出售弹窗确认')
    @operation_node(name='确认出售弹窗', timeout_seconds=15)
    def confirm_sale_dialog(self) -> OperationRoundResult:
        """只确认本次已核对筛选、有件数的出售预览。"""
        try:
            if load_names(self.ctx) or load_icons(self.ctx):
                return self.round_fail('保护名单非空，禁止批量出售')
        except (OSError, ValueError, cv2.error) as exc:
            return self.round_fail(f'保护名单异常，禁止批量出售：{exc}')
        if self._filter_count is None or self._filter_count <= 0:
            return self.round_fail('缺少已核对的待出售件数')
        if not self._safe_was_clear and not (self.allow_safe_items and self._safe_before is not None):
            return self.round_fail('出售前未确认安全箱清空，停止并保留现场')
        if self._warehouse_before is None:
            return self.round_fail('出售前未记录仓库占用，停止并保留现场')
        if not self._has_area('出售确认标题'):
            return self.round_wait('等待出售确认弹窗', wait=0.5)
        sale = self._sale
        price = self._coins('出售预估价值')
        if sale.retried and not sale.can_retry:
            return self.round_fail('重新出售期间发生暂停，停止并保留现场')
        if sale.retried and (not sale.price or price != sale.price):
            return self.round_fail('重新筛选后出售预估价值不符，停止并保留现场')
        sale.price = price
        sale.preview = self.last_screenshot.copy()
        sale.last_frame = self.last_screenshot_time
        result = self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-仓库', '出售弹窗确认',
            success_wait=1.0, retry_wait=0.5,
        )
        sale.waiting_since = self.operation_usage_time
        return result

    def _verify_sale(self) -> OperationRoundResult:
        """只在仓库主界面核对出售结果，未腾位不能算作成功。"""
        safe_after = safe_occupied_indices(self.last_screenshot)
        if safe_after is None:
            return self.round_fail('出售后安全箱状态不明，停止并保留现场')
        if not self.allow_safe_items and safe_after:
            return self.round_fail('出售后安全箱里出现物品，停止并保留现场')
        if self.allow_safe_items and (
            self._safe_before is None or not set(safe_after).issubset(self._safe_before)
        ):
            return self.round_fail('出售后安全箱出现新增占用，停止并保留现场')
        warehouse_after = self._warehouse_count()
        if warehouse_after is None or self._warehouse_before is None:
            return self.round_fail('出售后无法核对仓库占用，停止并保留现场')
        safe_reduced = (self.allow_safe_items and self._safe_before is not None
                        and len(safe_after) < len(self._safe_before))
        if warehouse_after > self._warehouse_before or (
            warehouse_after == self._warehouse_before and not safe_reduced
        ):
            return self.round_fail(
                f'出售后仓库未腾位（{self._warehouse_before} -> {warehouse_after}），停止并保留现场',
            )
        log.info('贝果出售核验：筛选命中=%s件；仓库占用=%s -> %s，安全箱占用=%s -> %s；已回到仓库',
                 self._filter_count, self._warehouse_before, warehouse_after,
                 self._safe_before, safe_after)
        return self.round_success(self.STATUS_DONE, data={'sale_coins': self.sale_coins})

    def _close_gain(self) -> OperationRoundResult:
        """即使没读到硬币数，出现过获得提示也不再允许重卖。"""
        self._sale.can_retry = False
        if self._sale.gain_closed:
            return self.round_wait('等待关闭出售获得提示', wait=0.5)
        if self.sale_coins is None:
            self.sale_coins = parse_value(read_area(
                self.ctx, self.last_screenshot, '贝果-仓库', '出售获得数量',
            ))
        result = self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-仓库', '出售获得确认',
            pre_delay=0.15, retry_wait=0.5,
        )
        if result.is_success:
            self._sale.gain_closed = True
            return self.round_wait('等待关闭出售获得提示', wait=0.5)
        return result

    def _sale_state(self) -> str:
        """先排除弹窗，防止点击被遮挡的仓库底栏。"""
        if self._has_area('出售获得标题'):
            # 仅见「获得」不足以点击关闭，但此后也不能再认定交易未发生。
            self._sale.can_retry = False
            return '获得硬币弹窗' if self._has_area('出售获得货币') else '未确认的获得弹窗'
        if self._has_area('出售确认标题'):
            return '出售确认弹窗'
        if self._warehouse_idle():
            return '仓库主界面'
        return self._sell_bar() or '未知画面'

    def _save_preview(self) -> None:
        """仅异常时保存点击前的确认弹窗，正常批次不写图。"""
        if self._sale.preview is not None:
            path = screenshot.save_screenshot(self.ctx, self._sale.preview, 'BagelSalePreview')
            self._sale.preview = None
            log.warning('贝果出售确认画面：%s', path)

    def _exit_stalled_sale(self) -> OperationRoundResult:
        """连续新帧仍在出售页时，最多取消一次。不在待售界面直接重按出售。"""
        sale = self._sale
        if sale.cancelled:
            return self.round_wait('等待退出出售界面', wait=0.5)
        pending = sale.state == '待售界面'
        if pending and (not sale.can_retry or sale.retried or not sale.price or not self._unchanged()
                        or self._coins('待售金额') != sale.price):
            # 任何一帧无法证明交易未发生，本步永远不再自动重卖。
            sale.can_retry = False
            return self.round_wait('仍在待售界面，等待核对出售结果', wait=0.5)
        if sale.frames < 3 or self.last_screenshot_time - sale.state_since < 2:
            return self.round_wait(f'仍在{sale.state}，等待出售完成', wait=0.5)
        result = self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-仓库', '取消出售', success_wait=0.8,
        )
        self._save_preview()
        path = screenshot.save_screenshot(self.ctx, self.last_screenshot, 'BagelSalePending')
        log.warning('贝果出售后停在%s，现场截图：%s', sale.state, path)
        if not result.is_success:
            return self.round_fail(f'无法退出{sale.state}，停止并保留现场')
        sale.cancelled = True
        return self.round_wait('已取消出售，等待核对仓库')

    @node_from(from_name='确认出售弹窗', status='出售弹窗确认')
    @operation_node(name='等待回到仓库')
    def wait_idle_after_sell(self) -> OperationRoundResult:
        """使用自己的等待期限，超时保留最后的画面状态。恢复仍受本步 90 秒总时限约束。"""
        sale = self._sale
        if self.operation_usage_time - sale.waiting_since >= 20:
            self._save_preview()
            return self.round_fail(f'确认出售后等待超时，最后停在{sale.state}，停止并保留现场')
        stamp = self.last_screenshot_time
        if stamp <= sale.last_frame:
            return self.round_wait('等待出售后的新截图', wait=0.5)
        sale.last_frame = stamp
        state = self._sale_state()
        if state != sale.state or not sale.frames:
            sale.state, sale.state_since, sale.frames = state, stamp, 0
        sale.frames += 1
        if state == '获得硬币弹窗':
            return self._close_gain()
        if state == '仓库主界面':
            if sale.cancelled and sale.can_retry and not sale.retried and self._unchanged():
                sale.retried = True
                sale.cancelled = False
                return self.round_success('重新筛选本步')
            verified = self._verify_sale()
            if verified.is_fail:
                self._save_preview()
            return verified
        if state == '未选物品的出售界面':
            sale.can_retry = False
        if state in ('待售界面', '未选物品的出售界面'):
            return self._exit_stalled_sale()
        return self.round_wait(f'确认出售后仍在{state}，等待回到仓库', wait=0.5)

    @node_from(from_name='决定是否出售', status='跳过出售')
    @operation_node(name='取消出售', node_max_retry_times=8)
    def cancel_sell(self) -> OperationRoundResult:
        """没有可卖项时退出出售态。"""
        if self._warehouse_idle():
            return self.round_success(self.STATUS_SKIPPED)
        return self.round_by_find_and_click_area(
            self.last_screenshot, '贝果-仓库', '取消出售',
            success_wait=0.8, retry_wait=0.6,
        )

    @node_from(from_name='取消出售', status='取消出售')
    @operation_node(name='确认已取消', timeout_seconds=10)
    def confirm_cancelled(self) -> OperationRoundResult:
        """取消后应重新看到批量出售。"""
        if self._warehouse_idle():
            return self.round_success(self.STATUS_SKIPPED)
        return self.round_wait('等待退出出售', wait=0.5)
