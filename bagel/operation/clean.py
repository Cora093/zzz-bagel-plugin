from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.base.screen.screen_area import ScreenArea
from one_dragon.utils import str_utils
from one_dragon.utils.i18_utils import gt
from one_dragon.utils.log_utils import log

from .. import screenshot
from ..defs import CLEAN_QUALITIES, CLEAN_TYPES
from ..stats import parse_value
from ..vision.screen import (
    parse_capacity_pair,
    parse_filter_count,
    read_area,
    read_coin_value,
)
from ..vision.slots import safe_occupied_indices
from .operation import BagelOperation, is_context_paused, is_context_stopped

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
# 首轮筛选标题连续缺失后的只读复核参数；每步共享 2 次额外新图机会且不返还。
_FILTER_INITIAL_MISS_LIMIT: int = 4
_FILTER_RECHECK_MAX: int = 2
_FILTER_RECHECK_INTERVAL_SECONDS: float = 2.0
_FILTER_WAIT_MAX_SECONDS: float = 6.0
_FILTER_WAIT_STEP_SECONDS: float = 0.25


@dataclass(frozen=True, eq=False)
class _FilterFrame:
    pause_gen: int
    image: MatLike | None
    stamp: float
    miss_started_at: float | None
    pending: str | None
    clicked_at: float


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
        self._paused_usage_time: float | None = None
        self._first_pause_start_time: float | None = None
        self._filter_last_frame: float | None = None
        self._filter_miss_started_at: float | None = None
        self._filter_wait_active: bool = False
        self._filter_rechecks_used: int = 0
        self._filter_next_recheck_at: float | None = None
        self._filter_needs_context_verify: bool = False
        self._filter_pause_recheck_pending: bool = False
        self._filter_paused_frame: float | None = None
        self._filter_pause_wait_started_at: float | None = None
        self._pause_gen: int = 0
        self._last_trusted_filter_states: dict[str, bool] | None = None
        self._verified_filter_states: dict[str, bool] | None = None
        self._sale = _SaleCheck()
        self.sale_coins: int | None = None
        """「获得」弹窗上的齿轮硬币数，只用于统计日志；读不到为 None。"""

    @property
    def operation_usage_time(self) -> float:
        """暂停期间冻结有效运行计时，避免等待上限与待核对期限在暂停时被消耗。"""
        if self._paused_usage_time is not None:
            return self._paused_usage_time
        return super().operation_usage_time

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
        self._paused_usage_time = None
        self._first_pause_start_time = None
        self._filter_last_frame = None
        self._filter_miss_started_at = None
        self._filter_wait_active = False
        self._filter_rechecks_used = 0
        self._filter_next_recheck_at = None
        self._filter_needs_context_verify = False
        self._filter_pause_recheck_pending = False
        self._filter_paused_frame = None
        self._filter_pause_wait_started_at = None
        self._pause_gen = 0
        self._last_trusted_filter_states = None
        self._verified_filter_states = None
        self._sale = _SaleCheck()
        self.sale_coins = None

    def _advance_filter_frame(self, stamp: float) -> None:
        """单调推进筛选阶段已观察最大截图时间戳，绝不因倒退帧拉低水位。"""
        if self._filter_last_frame is None or stamp > self._filter_last_frame:
            self._filter_last_frame = stamp

    def handle_pause(self) -> None:
        """人工暂停后冻结计时、递增暂停代次、清空暂停前未连续证据并禁重卖，不返还复核额度。"""
        if self._paused_usage_time is None:
            self._paused_usage_time = self.operation_usage_time
            self._first_pause_start_time = self.pause_start_time
        elif self._first_pause_start_time is not None:
            self.pause_start_time = self._first_pause_start_time
        super().handle_pause()
        self._pause_gen += 1
        self._sale.frames = 0
        self._sale.can_retry = False
        self._filter_missing_frames = 0
        if not self._filter_wait_active:
            self._filter_miss_started_at = None
        self._filter_pause_recheck_pending = True
        watermarks = [
            val for val in (self._filter_paused_frame, self._filter_last_frame, self.last_screenshot_time)
            if val is not None
        ]
        self._filter_paused_frame = max(watermarks) if watermarks else self.last_screenshot_time
        self._filter_needs_context_verify = True
        self._verified_filter_states = None

    def handle_resume(self) -> None:
        """恢复后解除计时冻结，后续仍须在新截图上重新核对上下文。"""
        self._paused_usage_time = None
        self._first_pause_start_time = None
        super().handle_resume()
        if self._filter_pause_recheck_pending and self._filter_pause_wait_started_at is None:
            self._filter_pause_wait_started_at = self.operation_usage_time

    def _has_area(self, area_name: str) -> bool:
        """当前帧是否命中仓库指定文字区。"""
        return self.round_by_find_area(
            self.last_screenshot, '贝果-仓库', area_name,
        ).is_success

    def _has_other_area(self, screen_name: str, area_name: str) -> bool:
        """核对仓库外的其他已知画面区域；单测未装载真实画面配置时返回假。"""
        area = self.ctx.screen_loader.get_area(screen_name, area_name)
        if not isinstance(area, ScreenArea):
            return False
        return self.round_by_find_area(self.last_screenshot, screen_name, area_name).is_success

    def _warehouse_idle(self) -> bool:
        """仓库主界面；研究站打开仓库时没有结算页的返回研究站按钮。"""
        return all(self._has_area(name) for name in ('放入仓库', '批量出售'))

    def _warehouse_count(self) -> int | None:
        """读取仓库占用；文字不清晰时不能验证腾位。"""
        pair = parse_capacity_pair(read_area(self.ctx, self.last_screenshot, '贝果-仓库', '仓库数量'))
        return None if pair is None else pair[0]

    def _in_filter(self) -> bool:
        """快速选择弹窗是否打开。"""
        return self._has_area('快速选择标题')

    def _filter_frame(self) -> _FilterFrame:
        return _FilterFrame(
            self._pause_gen, self.last_screenshot, self.last_screenshot_time,
            self._filter_miss_started_at, self._pending_filter, self._filter_clicked_at,
        )

    def _check_filter_interrupt(self, frame: _FilterFrame) -> OperationRoundResult | None:
        """整轮沿用识别前的截图、暂停代次和期限，直至实际点击。"""
        if is_context_stopped(self.ctx):
            return self.round_fail('人工结束')
        if is_context_paused(self.ctx) or self._pause_gen != frame.pause_gen:
            return self.round_wait('等待恢复后重新核对快速选择', wait=_FILTER_WAIT_STEP_SECONDS)
        if self.last_screenshot is not frame.image or self.last_screenshot_time != frame.stamp:
            return self.round_wait('截图已更新，重新核对快速选择', wait=_FILTER_WAIT_STEP_SECONDS)
        now = self.operation_usage_time
        if frame.pending is not None and now - frame.clicked_at >= 3:
            return self.round_fail(f'{frame.pending}点击后未能核对目标状态，停止并保留现场')
        if frame.miss_started_at is not None and now - frame.miss_started_at >= _FILTER_WAIT_MAX_SECONDS:
            if self._filter_wait_active or self._filter_rechecks_used > 0:
                return self._stop_filter_wait_fail()
            return self.round_fail('快速选择持续未识别，停止并保留现场')
        return None

    def _has_trusted_step_baseline(self) -> bool:
        """是否已建立本步可信的仓库与安全箱基线。"""
        return self._warehouse_before is not None and (
            self._safe_was_clear or (self.allow_safe_items and self._safe_before is not None)
        )

    def _detect_filter_popup_conflict(self) -> str | None:
        """检查是否出现出售确认或获得提示等冲突弹窗。"""
        if self._has_area('出售获得标题'):
            self._sale.can_retry = False
            return '出售获得弹窗'
        if self._has_area('出售确认标题'):
            return '出售确认弹窗'
        return None

    def _detect_filter_conflict(self) -> str | None:
        """标题缺失时检测是否出现冲突弹窗或已离开快速选择换页。"""
        popup = self._detect_filter_popup_conflict()
        if popup is not None:
            return popup
        if self._warehouse_idle():
            return '仓库主界面'
        bar = self._sell_bar()
        if bar is not None:
            return bar
        if self._has_other_area('战斗画面', '按键-普通攻击'):
            return '战斗画面'
        if (self._has_other_area('贝果计划-主页面', '标题')
                and self._has_other_area('贝果计划-主页面', '前往空洞')
                and not self._has_other_area('贝果-入场确认', '投资风险提示')):
            return '贝果主页面'
        if self._has_other_area('贝果-选图', '前往备战'):
            return '贝果选图页'
        if self._has_other_area('贝果-备战', '预设组合'):
            return '贝果备战页'
        if self._has_other_area('大世界-普通', '快捷手册'):
            return '大世界画面'
        return None

    def _verify_filter_context(self, *, require_all_target: bool) -> tuple[dict[str, bool] | None, str | None]:
        """恢复或暂停后核对完整筛选状态与本步上下文一致，防止遮挡或外部改动误继续。

        首次进入尚无按钮历史时，仅在已建立本步仓库/安全箱可信基线、无待核对点击项、
        且全部筛选按钮颜色清晰可读的前提下允许作为初始状态继续逐项调整。
        """
        if not self._has_trusted_step_baseline():
            return None, '缺少本步可信基线，停止并保留现场'
        states = self._filter_states()
        if states is None:
            return None, '快速选择恢复后筛选状态无法确认，停止并保留现场'
        if require_all_target:
            if any(selected != (name in self.filter_areas) for name, selected in states.items()):
                return None, '筛选条件不符，停止并保留现场'
            return states, None
        baseline = self._last_trusted_filter_states
        if baseline is None:
            if self._pending_filter is not None:
                return None, '缺少筛选按钮历史基线，停止并保留现场'
            return states, None
        pending = self._pending_filter
        for name, selected in states.items():
            expected_before = baseline[name]
            if name == pending:
                if selected not in (expected_before, name in self.filter_areas):
                    return None, '快速选择筛选状态发生意外变化，停止并保留现场'
            elif selected != expected_before:
                return None, '快速选择筛选状态发生意外变化，停止并保留现场'
        return states, None

    def _stop_filter_wait_fail(self) -> OperationRoundResult:
        """只读等待复核耗尽或超时后的统一停机出口。"""
        log.warning('仍无法确认快速选择，已停止。请核对当前出售页面。')
        return self.round_fail('仍无法确认快速选择，已停止。请核对当前出售页面。')

    def _click_filter_area(
        self,
        frame: _FilterFrame,
        area_name: str,
        *,
        pre_delay: float = 0.0,
        until_not_find_all: list[tuple[str, str]] | None = None,
        success_wait: float | None = None,
        retry_wait: float | None = None,
    ) -> OperationRoundResult:
        """插件内完成点击前等待与识别，发点击前再次同步核对停止、暂停代次与截图一致。"""
        expected_frame = frame.image
        guarded = self._check_filter_interrupt(frame)
        if guarded is not None:
            return guarded

        if until_not_find_all is not None and self.node_clicked:
            visible = any(
                self.round_by_find_area(expected_frame, s_name, a_name).is_success
                for s_name, a_name in until_not_find_all
            )
            guarded = self._check_filter_interrupt(frame)
            if guarded is not None:
                return guarded
            if not visible:
                return self.round_success(status=area_name, wait=success_wait)

        if pre_delay > 0:
            time.sleep(pre_delay)

        guarded = self._check_filter_interrupt(frame)
        if guarded is not None:
            return guarded

        if 'round_by_find_and_click_area' in vars(self):
            return self.round_by_find_and_click_area(
                expected_frame, '贝果-仓库', area_name,
                until_not_find_all=until_not_find_all,
                pre_delay=0, success_wait=success_wait, retry_wait=retry_wait,
            )

        area = self.ctx.screen_loader.get_area('贝果-仓库', area_name)
        if area is None:
            return self.round_fail(status=f'区域未配置 {area_name}')
        if (area.is_text_area or area.is_template_area) and not area.can_match:
            return self.round_retry(status=f'未找到 {area_name}', wait=retry_wait)

        to_click = None
        if area.is_text_area:
            ocr_result_list = self.ctx.ocr_service.get_ocr_result_list(
                image=expected_frame,
                rect=area.rect,
                color_range=area.color_range,
                crop_first=True,
            )
            target_text = gt(area.text, 'game')
            for ocr_result in ocr_result_list:
                if str_utils.find_by_lcs(target_text, ocr_result.data, percent=area.lcs_percent):
                    to_click = ocr_result.center
                    break
        elif area.is_template_area:
            mrl = self.ctx.tm.crop_and_match_template(
                expected_frame, area.rect, area.template_sub_dir, area.template_id,
                threshold=area.template_match_threshold,
            )
            if mrl.max is not None:
                to_click = mrl.max.center + area.rect.left_top
        else:
            to_click = area.center

        guarded = self._check_filter_interrupt(frame)
        if guarded is not None:
            return guarded

        if to_click is None:
            return self.round_retry(status=f'未找到 {area_name}', wait=retry_wait)

        if self.ctx.controller.click(to_click, pc_alt=area.pc_alt, gamepad_key=area.gamepad_key):
            self.node_clicked = True
            self.update_screen_after_operation('贝果-仓库', area_name)
            if until_not_find_all is None:
                return self.round_success(status=area_name, wait=success_wait)
            return self.round_wait(status=area_name, wait=success_wait)
        return self.round_retry(status=f'点击失败 {area_name}', wait=retry_wait)

    def _begin_filter_read(self, frame: _FilterFrame) -> OperationRoundResult | None:
        interrupted = self._check_filter_interrupt(frame)
        if interrupted is not None:
            return interrupted
        if self._filter_pause_recheck_pending:
            now = self.operation_usage_time
            if self._filter_pause_wait_started_at is None:
                self._filter_pause_wait_started_at = now
            if now - self._filter_pause_wait_started_at >= _FILTER_WAIT_MAX_SECONDS:
                return self.round_fail('暂停恢复后等待新截图超时，停止并保留现场')
            if self._filter_paused_frame is not None and frame.stamp <= self._filter_paused_frame:
                return self.round_wait('暂停恢复后等待新截图', wait=_FILTER_WAIT_STEP_SECONDS)
            self._filter_pause_recheck_pending = False
            self._filter_paused_frame = None
            self._filter_pause_wait_started_at = None
        return None

    def _require_filter(self, frame: _FilterFrame, *, require_all_target: bool) -> OperationRoundResult | None:
        """标题缺失时只读复查；首轮非重筛时在原 4 帧后最多共享 2 次额外新图复核机会。"""
        self._verified_filter_states = None
        interrupted = self._begin_filter_read(frame)
        if interrupted is not None:
            return interrupted
        now = self.operation_usage_time
        stamp = frame.stamp
        is_new_frame = self._filter_last_frame is None or stamp > self._filter_last_frame
        in_filter = self._in_filter()
        interrupted = self._check_filter_interrupt(frame)
        if interrupted is not None:
            return interrupted
        conflict = self._detect_filter_popup_conflict() if in_filter else self._detect_filter_conflict()
        interrupted = self._check_filter_interrupt(frame)
        if interrupted is not None:
            return interrupted
        if conflict is not None:
            if in_filter:
                return self.round_fail(f'快速选择期间出现冲突弹窗（{conflict}），停止并保留现场')
            return self.round_fail(f'快速选择期间画面已切换或出现冲突（{conflict}），停止并保留现场')

        # 额外等待期内轮间仅轮询中断与冲突，只在约定时点对严格递增新图做恢复核验。
        if self._filter_wait_active:
            if self._filter_next_recheck_at is not None and now < self._filter_next_recheck_at:
                if is_new_frame:
                    self._advance_filter_frame(stamp)
                return self.round_wait(
                    f'暂未看到快速选择，等待恢复（{self._filter_rechecks_used}/{_FILTER_RECHECK_MAX}）',
                    wait=_FILTER_WAIT_STEP_SECONDS,
                )
            if not is_new_frame:
                return self.round_wait(
                    f'暂未看到快速选择，等待新截图复核（{self._filter_rechecks_used}/{_FILTER_RECHECK_MAX}）',
                    wait=_FILTER_WAIT_STEP_SECONDS,
                )
            self._advance_filter_frame(stamp)
            if in_filter:
                states, error = self._verify_filter_context(require_all_target=require_all_target)
                interrupted = self._check_filter_interrupt(frame)
                if interrupted is not None:
                    return interrupted
                if error is not None:
                    return self.round_fail(error)
                log.info('快速选择已恢复，继续本步。')
                self._verified_filter_states = states
                self._filter_missing_frames = 0
                self._filter_miss_started_at = None
                self._filter_wait_active = False
                self._filter_next_recheck_at = None
                self._filter_needs_context_verify = False
                return None
            if (self._filter_rechecks_used < _FILTER_RECHECK_MAX
                    and self._filter_miss_started_at is not None
                    and now - self._filter_miss_started_at < _FILTER_WAIT_MAX_SECONDS):
                self._filter_rechecks_used += 1
                self._filter_next_recheck_at = now + _FILTER_RECHECK_INTERVAL_SECONDS
                log.warning('暂未看到快速选择，等待恢复（%s/%s）。',
                            self._filter_rechecks_used, _FILTER_RECHECK_MAX)
                return self.round_wait(
                    f'暂未看到快速选择，等待恢复（{self._filter_rechecks_used}/{_FILTER_RECHECK_MAX}）',
                    wait=_FILTER_WAIT_STEP_SECONDS,
                )
            return self._stop_filter_wait_fail()

        if in_filter:
            need_verify = self._filter_missing_frames > 0 or self._filter_needs_context_verify
            if need_verify:
                if not is_new_frame:
                    return self.round_wait('等待快速选择恢复后的新截图', wait=_FILTER_WAIT_STEP_SECONDS)
                self._advance_filter_frame(stamp)
                states, error = self._verify_filter_context(require_all_target=require_all_target)
                interrupted = self._check_filter_interrupt(frame)
                if interrupted is not None:
                    return interrupted
                if error is not None:
                    return self.round_fail(error)
                self._verified_filter_states = states
                self._filter_missing_frames = 0
                self._filter_miss_started_at = None
                self._filter_needs_context_verify = False
                return None
            if is_new_frame:
                self._advance_filter_frame(stamp)
            return None

        if not is_new_frame:
            if self._filter_miss_started_at is None:
                self._filter_miss_started_at = now
            return self.round_wait('快速选择暂未识别，等待新截图', wait=_FILTER_WAIT_STEP_SECONDS)

        self._advance_filter_frame(stamp)
        if self._filter_miss_started_at is None:
            self._filter_miss_started_at = now

        self._filter_missing_frames += 1
        if self._filter_missing_frames < _FILTER_INITIAL_MISS_LIMIT:
            return self.round_wait('快速选择暂未识别，等待新截图', wait=_FILTER_WAIT_STEP_SECONDS)

        if (not self._sale.retried
                and self._filter_rechecks_used < _FILTER_RECHECK_MAX
                and now - self._filter_miss_started_at < _FILTER_WAIT_MAX_SECONDS
                and self._has_trusted_step_baseline()):
            self._filter_wait_active = True
            self._filter_needs_context_verify = True
            self._filter_rechecks_used += 1
            self._filter_next_recheck_at = now + _FILTER_RECHECK_INTERVAL_SECONDS
            log.warning('暂未看到快速选择，等待恢复（%s/%s）。',
                        self._filter_rechecks_used, _FILTER_RECHECK_MAX)
            return self.round_wait(
                f'暂未看到快速选择，等待恢复（{self._filter_rechecks_used}/{_FILTER_RECHECK_MAX}）',
                wait=_FILTER_WAIT_STEP_SECONDS,
            )

        if self._filter_rechecks_used > 0:
            return self._stop_filter_wait_fail()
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
        frame = self._filter_frame()
        pending = self._require_filter(frame, require_all_target=False)
        if pending is not None:
            return pending
        states = self._verified_filter_states if self._verified_filter_states is not None else self._filter_states()
        interrupted = self._check_filter_interrupt(frame)
        if interrupted is not None:
            return interrupted
        if self._pending_filter is not None:
            name = self._pending_filter
            if states is not None and states[name] == (name in self.filter_areas):
                self._pending_filter = None
                self._last_trusted_filter_states = dict(states)
            else:
                return self.round_wait('等待筛选状态更新', wait=0.25)
        if states is None:
            return self.round_retry('筛选状态不清晰', wait=0.5)
        self._last_trusted_filter_states = dict(states)
        # 先取消范围外的选项，避免切换步骤时暂时扩大类型与品质的组合。
        ordered = sorted(states, key=lambda name: name in self.filter_areas)
        for name in ordered:
            selected = states[name]
            if selected == (name in self.filter_areas):
                continue
            result = self._click_filter_area(frame, name, pre_delay=0.15, retry_wait=0.5)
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
        frame = self._filter_frame()
        pending = self._require_filter(frame, require_all_target=True)
        if pending is not None:
            return pending
        states = self._verified_filter_states if self._verified_filter_states is not None else self._filter_states()
        interrupted = self._check_filter_interrupt(frame)
        if interrupted is not None:
            return interrupted
        if states is None or any(selected != (name in self.filter_areas) for name, selected in states.items()):
            return self.round_fail('筛选条件不符，停止并保留现场')
        text = read_area(self.ctx, frame.image, '贝果-仓库', '筛选数量')
        interrupted = self._check_filter_interrupt(frame)
        if interrupted is not None:
            return interrupted
        count = parse_filter_count(text)
        if count is None:
            return self.round_fail(f'无法读取筛选数量（{text}），停止并保留现场')
        if self._sale.retried and count != self._filter_count:
            return self.round_fail('重新筛选后待售件数变化，停止并保留现场')
        self._last_trusted_filter_states = dict(states)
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
        """点确认后必须看到快速选择关掉，才去决定是否出售；期间暂停须用新图重验筛选与件数。"""
        frame = self._filter_frame()
        interrupted = self._begin_filter_read(frame)
        if interrupted is not None:
            return interrupted
        in_filter = self._in_filter()
        interrupted = self._check_filter_interrupt(frame)
        if interrupted is not None:
            return interrupted
        if not in_filter:
            if self._filter_needs_context_verify:
                return self.round_fail('暂停恢复后快速选择已不可见，无法复核筛选状态，停止并保留现场')
            return self.round_success('筛选确认')
        if self._filter_needs_context_verify:
            popup = self._detect_filter_popup_conflict()
            interrupted = self._check_filter_interrupt(frame)
            if interrupted is not None:
                return interrupted
            if popup is not None:
                return self.round_fail(f'快速选择期间出现冲突弹窗（{popup}），停止并保留现场')
            states, error = self._verify_filter_context(require_all_target=True)
            interrupted = self._check_filter_interrupt(frame)
            if interrupted is not None:
                return interrupted
            if error is not None:
                return self.round_fail(error)
            assert states is not None
            text = read_area(self.ctx, frame.image, '贝果-仓库', '筛选数量')
            interrupted = self._check_filter_interrupt(frame)
            if interrupted is not None:
                return interrupted
            count = parse_filter_count(text)
            if count is None:
                return self.round_fail(f'暂停恢复后无法读取筛选数量（{text}），停止并保留现场')
            if self._filter_count is not None and count != self._filter_count:
                return self.round_fail(
                    f'暂停恢复后待售件数变化（{self._filter_count} -> {count}），停止并保留现场',
                )
            self._last_trusted_filter_states = dict(states)
            self._filter_count = count
            self._advance_filter_frame(frame.stamp)
            self._filter_needs_context_verify = False

        return self._click_filter_area(
            frame, '筛选确认',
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
