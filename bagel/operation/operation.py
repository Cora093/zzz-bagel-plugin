from __future__ import annotations

import atexit
import ctypes
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cached_property
from threading import RLock
from typing import TYPE_CHECKING

import numpy as np
from one_dragon.base.controller.pc_button import pc_button_utils
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.base.operation.operation import Operation
from one_dragon.utils import cv2_utils, str_utils
from one_dragon.utils.i18_utils import gt
from one_dragon.utils.log_utils import log
from pynput import mouse
from zzz_od.operation.zzz_operation import ZOperation

from .. import screenshot
from ..screens import ensure_screens

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from cv2.typing import MatLike
    from one_dragon.base.operation.context_event_bus import ContextEventItem
    from one_dragon.base.operation.operation_base import OperationResult
    from one_dragon.base.operation.operation_round_result import OperationRoundResult
    from zzz_od.context.zzz_context import ZContext


def scroll_interaction_row(ctx: ZContext, down: bool) -> None:
    """发送一格垂直滚轮，保持光标和镜头原位。"""
    if ctx.run_context.is_context_running:
        ctypes.windll.user32.mouse_event(0x0800, 0, 0, -120 if down else 120, 0)


def is_bagel_result(operation: Operation) -> bool:
    """用 DEFEAT 识别失败结算，供应用与操作复用。"""
    return operation.round_by_find_area(operation.last_screenshot, '贝果-结算', '失败').is_success


def release_flow_inputs(ctx: ZContext, *, release_mouse: bool = True) -> None:
    """释放流程输入；暂停回调不松鼠标，让当前拖拽自行完成。"""
    if getattr(getattr(ctx, 'run_context', None), 'inputs_taken', False) is True:
        return  # 旧试跑不能重置已经接手的任务所用的键鼠。
    controller = ctx.controller
    controller.is_moving = False
    if release_mouse:
        controller.btn_controller.reset()
        controller.keyboard_controller.reset()
    elif controller.background_mode:
        controller.btn_controller.reset()  # 后台只重置手柄，不打断鼠标拖拽。
    # 定时按键不在持续按下集合里，需要额外释放。
    keys = controller.game_config.get_action_keys('keyboard')
    for action in ('move_w', 'interact'):
        key = keys[action]
        if pc_button_utils.is_mouse_button(key):
            if release_mouse:
                controller.keyboard_controller.mouse.release(pc_button_utils.get_mouse_button(key))
        else:
            controller.keyboard_controller.keyboard.release(pc_button_utils.get_keyboard_button(key))
    if not release_mouse:
        return
    controller.keyboard_controller.mouse.release(mouse.Button.left)
    if controller.background_mode:
        hwnd = controller.game_win.get_hwnd()
        if hwnd is not None:
            ctypes.windll.user32.PostMessageW(hwnd, 0x0202, 0, 0)  # WM_LBUTTONUP


_EXIT_HOOK_REGISTERED: bool = False
"""退出钩子只注册一次；插件热刷新会重载本模块，flag 随之重置、每个刷新周期会再注册一次。"""


def release_inputs_safely(ctx: ZContext) -> None:
    """释放流程输入，失败只记日志：收尾时 controller 可能已被清理。"""
    try:
        release_flow_inputs(ctx)
    except Exception:
        log.error('释放流程输入失败', exc_info=True)


@contextmanager
def foreground_input_mode(ctx: ZContext) -> Iterator[None]:
    """贝果只支持前台键鼠：开着后台模式时，本次运行临时改用前台模式，结束后恢复后台模式。

    后台模式把按键换成虚拟手柄，手柄没有绑定 esc，插件按 esc 时会抛异常（#169）。
    运行开始时框架按游戏设置切换模式，所以要在执行内切换，不能只在启动前检查。

    Args:
        ctx: 运行上下文；``ctx.controller`` 须是真实控制器，不能是试跑包装。
    """
    controller = ctx.controller
    if not controller.background_mode:
        yield
        return
    log.info('贝果运行期间改用前台键鼠，结束后恢复后台模式')
    controller.enable_foreground_mode()
    try:
        yield
    finally:
        try:
            controller.enable_background_mode(ctx.game_config.background_gamepad_type)
        except Exception:
            log.error('恢复后台模式失败', exc_info=True)


def register_release_at_exit(ctx: ZContext) -> None:
    """注册进程退出时的松键兜底，同一模块实例只注册一次；回调退出时才取 ctx.controller。"""
    global _EXIT_HOOK_REGISTERED
    if _EXIT_HOOK_REGISTERED:
        return
    _EXIT_HOOK_REGISTERED = True

    def _release_on_exit() -> None:
        try:
            release_inputs_safely(ctx)
        except Exception:
            log.error('退出时释放流程输入失败', exc_info=True)

    atexit.register(_release_on_exit)


SETTLE_NOTICE_SCREENS: tuple[str, ...] = ('贝果-拟态单质提示', '贝果-竞拍卡转化提示')
"""结算后可能盖住仓库的提示画面；每个都有「标题」识别区和「确认」按钮。"""

CONTAINER_TITLE_AREAS: tuple[str, ...] = (
    '搜查容器标题',
    '搜查容器标题_包',
    '搜查容器标题_柜',
    '搜查容器标题_搜索物资',
    '搜查容器标题_医疗站',
)
"""普通容器搜查面板标题栏的识别区域。

游戏里容器有纸箱、行李箱、提包、单斗柜、医疗站等。前四种的面板标题都是
「搜索物资」，医疗站用自己的名字；只认箱、包、柜会漏掉这几种。漏认的后
果不是少识别一次：面板明明开着却认为没开，调用方就会用「交互提示消失」
推断已经完事，跳过收集入箱和关闭面板，面板一直盖住小地图，后面整段导航
都定位失败。

所以标题栏按叫法分别建几个同坐标区域，箱、包、柜、搜索物资、医疗站任一
命中即算开到面板。这些面板的格子、安全箱和「全部拾取」按钮位置都与普通
容器相同，只有排数随容器大小变化，排数由「全部拾取」按钮位置另行判断。
"""


_parent_node: ContextVar[Operation | None] = ContextVar('bagel_parent_node', default=None)


def execute_bagel_round(operation: Operation) -> OperationRoundResult:
    """贝果程序异常直接停止，避免框架重试把错误改写为业务超时。"""
    operation.failure_image = None
    token = _parent_node.set(operation)
    try:
        if is_context_stopped(operation.ctx):
            return operation.round_fail('人工结束')
        result = Operation._execute_one_round(operation)
        if is_stop(operation.ctx, result.status):
            return operation.round_fail('人工结束')
        return result
    except Exception as error:
        log.error('贝果节点执行异常，停止并保留现场', exc_info=True)
        return operation.round_fail('异常', data=f'{type(error).__name__}：{error}')
    finally:
        _parent_node.reset(token)


class _BagelRunEvents:
    """贝果单次执行的事件订阅，关闭后拒绝已经排队的旧回调。"""

    def __init__(
        self,
        on_pause: Callable[[ContextEventItem | None], None],
        on_resume: Callable[[ContextEventItem | None], None],
    ) -> None:
        """保留原有暂停恢复行为，每次执行单独创建。"""
        self.on_pause: Callable[[ContextEventItem | None], None] = on_pause
        self.on_resume: Callable[[ContextEventItem | None], None] = on_resume
        self.lock: RLock = RLock()
        self.active: bool = True

    def pause(self, event: ContextEventItem | None = None) -> None:
        """暂停清理与关闭互斥，避免操作结束后继续松键。"""
        with self.lock:
            if self.active:
                self.on_pause(event)

    def resume(self, event: ContextEventItem | None = None) -> None:
        """仅向仍在执行的贝果操作转发恢复。"""
        with self.lock:
            if self.active:
                self.on_resume(event)

    def close(self) -> None:
        """等待已经开始的回调结束，并永久停用本次订阅。"""
        with self.lock:
            self.active = False


@contextmanager
def bagel_run_events(operation: Operation) -> Iterator[None]:
    """隔离贝果单次执行的回调，返回前等待回调结束并解除订阅。"""
    events = _BagelRunEvents(operation._on_pause, operation._on_resume)
    # 基类从这两个入口注册监听；独立订阅使旧队列事件不能影响下一次执行。
    operation._on_pause, operation._on_resume = events.pause, events.resume
    try:
        yield
    finally:
        events.close()
        try:
            operation.ctx.run_context.event_bus.unlisten_all_event(events)
            operation.ctx.run_context.event_bus.unlisten_all_event(operation)
        finally:
            # 删掉实例上的覆盖，恢复类上的方法；写回绑定方法会让操作引用自身，
            # 结束后只能等完整垃圾回收释放，截图和地图会跨局滞留。
            vars(operation).pop('_on_pause', None)
            vars(operation).pop('_on_resume', None)


def execute_foreign_operation(operation: Operation) -> OperationResult:
    """执行主仓操作，返回后清掉它及其子操作留在运行事件总线上的监听。

    主仓操作向 ``ctx.run_context.event_bus`` 注册暂停、恢复回调，收尾时却在
    ``ctx`` 自身的总线上解除，回调会一直留着，连带持有操作和最后一张截图。
    这里只移除执行期间新增、且属于操作对象的回调，不动其它监听。
    """
    bus = operation.ctx.run_context.event_bus
    before = {event_id: list(callbacks) for event_id, callbacks in bus.callbacks.items()}
    try:
        return operation.execute()
    finally:
        for event_id, callbacks in list(bus.callbacks.items()):
            existed = before.get(event_id, [])
            for callback in list(callbacks):
                if callback not in existed and isinstance(getattr(callback, '__self__', None), Operation):
                    bus.unlisten_event(event_id, callback)


@dataclass(frozen=True)
class BagelRecoverableFailure:
    """明确可结算重开的业务失败；框架异常不会产生此标记。"""

    reason: str
    interrupted: bool = False


@dataclass(frozen=True)
class BagelOutOfRaidRetryableFailure:
    """明确允许通过插件白名单回到贝果主页复位重开的局外失败。

    仅限白名单局外 UI、切页或读数超时；人工停止、初始化失败、配置或区域缺失、
    程序异常、非零携带拦截、入场加载超时及任何交易提交后失败均不得产生此标记。
    """

    stage: str
    reason: str
    allow_normal_world: bool = True
    allow_shop_dialog: bool = False


_NON_RETRYABLE_STATUS_EXACT: frozenset[str] = frozenset({
    '人工结束',
    '初始化失败',
    '异常',
    '当前节点为空',
    '节点处理函数和指令都没有设置',
})
_NON_RETRYABLE_STATUS_PREFIXES: tuple[str, ...] = (
    '区域未配置',
    '缺少',
    '贝果配置无效',
    '卡包没有',
)


def is_non_retryable_status(status: str | None) -> bool:
    """人工停止、初始化失败、程序异常及配置/区域缺失一律禁止自动复位。"""
    if not status:
        return False
    return status in _NON_RETRYABLE_STATUS_EXACT or status.startswith(_NON_RETRYABLE_STATUS_PREFIXES)


def is_context_stopped(ctx: ZContext) -> bool:
    """兼容真实上下文与单测 Mock：仅当明确置为停止时返回真。"""
    run_context = getattr(ctx, 'run_context', None)
    return getattr(run_context, 'is_context_stop', False) is True


def is_stop(ctx: ZContext, status: str | None) -> bool:
    """框架可能在上下文仍运行时返回取消。"""
    return status == '人工结束' or is_context_stopped(ctx)


def is_context_paused(ctx: ZContext) -> bool:
    """兼容真实上下文与单测 Mock：仅当明确处于暂停或非运行态时返回真。"""
    run_context = getattr(ctx, 'run_context', None)
    if getattr(run_context, 'is_context_pause', False) is True:
        return True
    return getattr(run_context, 'is_context_running', True) is False


class BagelOperation(ZOperation):
    """贝果操作失败时保存最后画面，便于核对停在哪一步。"""

    STATUS_DEFEATED: str = '贝果撤离失败'
    STATUS_INTERRUPTED: str = '贝果搜查或解锁被打断'
    STATUS_ROUND_FAILED: str = '贝果局内流程失败'
    STATUS_CONTAINER_FAILED: str = '贝果容器靠近或开箱恢复失败'
    STATUS_RESET_REQUIRED: str = '需要局外复位'

    def handle_init(self) -> None:
        """每个子操作开始前补回被冲掉的插件画面，并注册进程退出松键兜底。

        子类覆盖时必须调用 super()。
        """
        super().handle_init()
        ensure_screens(self.ctx.screen_loader)
        register_release_at_exit(self.ctx)
        self._text_regions.clear()

    @cached_property
    def _text_regions(self) -> dict[tuple[str, str], tuple[MatLike, bool]]:
        """按本次操作、画面和区域保存上次识别的像素与结论。"""
        return {}

    def handle_resume(self) -> None:
        """恢复后重新观察全部文字区域。"""
        self._text_regions.clear()
        super().handle_resume()

    def _execute_one_round(self) -> OperationRoundResult:
        """程序异常不在局内继续重试输入。"""
        return execute_bagel_round(self)

    def _input_timed_out(self) -> bool:
        """节点开始时尚有时间，文字定位结束后却可能已经超时。"""
        if self.operation_start_time and self.timeout_seconds >= 0 and self.operation_usage_time >= self.timeout_seconds:
            return True
        node = self._current_node
        return (node is not None and node.timeout_seconds is not None and self._current_node_start_time is not None
                and time.time() - self._current_node_start_time >= node.timeout_seconds)

    def _click_guarded_text(
        self, image: MatLike, screen_name: str, area_name: str,
        check_before_click: Callable[[], OperationRoundResult | None],
    ) -> OperationRoundResult | None:
        """等待和文字定位后再检查交易条件。点击成功返回 None，否则交回节点处理。"""
        area = self.ctx.screen_loader.get_area(screen_name, area_name)
        if area is None:
            return self.round_fail(f'区域未配置 {area_name}')
        if not area.is_text_area or not area.can_match:
            return self.round_retry(f'未找到 {area_name}', wait=0.6)
        time.sleep(0.3)
        matches = self.ctx.ocr_service.get_ocr_result_list(
            image=image, rect=area.rect, color_range=area.color_range, crop_first=True,
        )
        target = gt(area.text, 'game')
        point = next((item.center for item in matches if str_utils.find_by_lcs(
            target, item.data, percent=area.lcs_percent,
        )), None)
        gated = check_before_click()
        if gated is not None:
            return gated
        if point is None:
            return self.round_retry(f'未找到 {area_name}', wait=0.6)
        if not self.ctx.controller.click(point, pc_alt=area.pc_alt, gamepad_key=area.gamepad_key):
            return self.round_retry(f'点击失败 {area_name}', wait=0.6)
        self.node_clicked = True
        self.update_screen_after_operation(screen_name, area_name)
        return None

    def round_failed_run(self, reason: str, *, interrupted: bool = False) -> OperationRoundResult:
        """子操作已取得本局失败结论，由应用决定退出和结算。"""
        return self.round_success(self.STATUS_ROUND_FAILED, data=BagelRecoverableFailure(reason, interrupted))

    def retry_plan(self, result: OperationResult) -> BagelOutOfRaidRetryableFailure | None:
        """在消费端按当前页面、点击和订单状态复核，硬超时沿用原有白名单。"""
        if not result.success:
            return self.out_of_raid_retry_failure(result)
        if result.status != self.STATUS_RESET_REQUIRED or not isinstance(result.data, BagelOutOfRaidRetryableFailure):
            return None
        expected = self.out_of_raid_retry_failure(self.op_fail(result.data.reason))
        return expected if expected == result.data else None

    def round_ui_failure(self, reason: str) -> OperationRoundResult:
        """仅显式业务预算用此入口。框架重试耗尽和硬超时仍走原始失败。"""
        failure = self.out_of_raid_retry_failure(self.op_fail(reason))
        if failure is None:
            return self.round_fail(reason)
        return self.round_success(self.STATUS_RESET_REQUIRED, data=failure)

    def out_of_raid_retry_failure(self, result: OperationResult) -> BagelOutOfRaidRetryableFailure | None:
        """子类按当前页面和交易进度决定是否允许复位。"""
        return None

    def _settle_notice(self) -> str | None:
        """当前截图出现结算提示时返回其画面名，没有则返回 None。"""
        for screen_name in SETTLE_NOTICE_SCREENS:
            if self._has('标题', screen_name):
                return screen_name
        return None

    def _has(self, area: str, screen_name: str = '贝果-局内') -> bool:
        """只使用当前截图核对指定画面区域。

        「搜查容器标题」会展开成箱、包、柜、搜索物资、医疗站同坐标区域：容器
        叫法有很多种，只认其中一个词就认不出其它容器，面板开着也会被当成没开。
        五个区域共用同一坐标，合并为一次 OCR 匹配多个关键词，避免同区域重复识别。
        """
        frame = self.last_screenshot
        config = self.ctx.screen_loader.get_area(screen_name, area)
        if (not isinstance(frame, np.ndarray) or config is None or not config.is_text_area
                or not isinstance(config.rect, Rect)):
            return self._read_area(area, screen_name)
        pixels = cv2_utils.crop_image_only(frame, config.rect)
        # 大区域可能包含整个动态画面，保留框架原来的读取方式。
        if pixels.size == 0 or pixels.size > 300_000:
            return self._read_area(area, screen_name)
        key = screen_name, area
        previous = self._text_regions.get(key)
        if previous is not None and np.array_equal(pixels, previous[0]):
            return previous[1]
        result = self._read_area(area, screen_name)
        self._text_regions[key] = pixels.copy(), result
        return result

    def _read_area(self, area: str, screen_name: str) -> bool:
        """读取当前画面，普通容器标题共享同一区域的 OCR。"""
        if screen_name == '贝果-局内' and area == '搜查容器标题':
            return self._has_container_title()
        return self.round_by_find_area(self.last_screenshot, screen_name, area).is_success

    def _has_container_title(self) -> bool:
        """对普通容器标题栏只跑一次 OCR，再按各区域配置匹配五个标题关键词。"""
        base = self.ctx.screen_loader.get_area('贝果-局内', CONTAINER_TITLE_AREAS[0])
        if base is None:
            return False
        matches = self.ctx.ocr_service.get_ocr_result_list(
            image=self.last_screenshot, rect=base.pc_rect,
            crop_first=True, color_range=base.color_range,
        )
        if not matches:
            return False
        for name in CONTAINER_TITLE_AREAS:
            area = self.ctx.screen_loader.get_area('贝果-局内', name)
            if area is None or not area.text:
                continue
            target = gt(area.text, 'game')
            if any(str_utils.find_by_lcs(target, item.data, percent=area.lcs_percent) for item in matches):
                return True
        return False

    def _at_main_page(self) -> bool:
        """核对是否停在贝果计划-主页面。

        左上标题是「迷宫诡域：<赛季名>」，赛季名随换季变化，所以标题只认「迷宫诡域」；
        再要求右下有「前往空洞」。投资页标题「迷宫诡域：贝果计划」前缀相同，
        它的「前往空洞」不在主页面的区域内，另外再用右上角风险提示排除。
        """
        if self._has('投资风险提示', '贝果-入场确认'):
            return False
        return all(self._has(name, '贝果计划-主页面') for name in ('标题', '前往空洞'))

    def _at_bagel_hub(self) -> bool:
        """核对是否已到达可继续的贝果页面：主页面或选图页。"""
        return self._at_main_page() or self._has('前往备战', '贝果-选图')

    def execute(self) -> OperationResult:
        """操作返回前完成事件清理。"""
        with bagel_run_events(self):
            return super().execute()

    def is_bagel_result(self) -> bool:
        """识别 DEFEAT，不以地图名称或单角色零血量判断失败结算。"""
        return self._has('失败', '贝果-结算')

    def is_failure_scene(self, result: OperationResult) -> bool:
        """本次结果是否算失败现场；子类可把流程内正常的未成功结果排除。"""
        return not result.success and not is_stop(self.ctx, result.status)

    def after_operation_done(self, result: OperationResult) -> None:
        """松键后保存失败现场；截图写入异常不能阻止框架释放事件监听。"""
        try:
            release_inputs_safely(self.ctx)
            if self.is_failure_scene(result):
                path = getattr(self, 'failure_image', None)
                if path is None and self.last_screenshot is not None:
                    path = screenshot.save_screenshot(self.ctx, self.last_screenshot, self.__class__.__name__)
                parent = _parent_node.get()
                if parent is not None:
                    parent.failure_image = path
        except Exception:
            log.error('保存贝果失败截图时发生异常', exc_info=True)
        finally:
            self.ctx.run_context.event_bus.unlisten_all_event(self)
            super().after_operation_done(result)
