"""检查仅卖本局与批量出售两种模式共有的入仓前页面，不改贝果的物品判断和出售设置。"""

from __future__ import annotations

import time
from enum import Enum, auto
from typing import TYPE_CHECKING

import cv2
import numpy as np
from one_dragon.base.geometry.point import Point
from one_dragon.utils.log_utils import log

from ..red_name_diag import ReadTrace
from ..vision import item_vision, screen
from ..vision.red_names import EXCLUDED, card_top, read_card, selected, selection_hits
from ..vision.slots import WAREHOUSE_SAFE_CENTERS, safe_occupied_indices

if TYPE_CHECKING:
    from collections.abc import Callable

    from cv2.typing import MatLike
    from zzz_od.context.zzz_context import ZContext

_SHAPE = (1080, 1920, 3)
_COLUMNS = tuple(p.x for p in WAREHOUSE_SAFE_CENTERS) + (787,)
_UNKNOWN = '未识别'
# 仓库与背包都有「安全箱」。用 F 放入仓库、ESC 返回研究站和未进入出售的底栏共同确认。
_ANCHORS = ((190, 990, 445, 1060), (1600, 991, 1855, 1060), (1080, 890, 1220, 950))
_CLOSE_POINT = Point(800, 898)
_RESTORE_MAX_ROUNDS = 14
_RESTORE_MAX_CLOSES = 2
_FIRST_PAIR_GAP_SECONDS = 0.05


class WarehouseNotRestored(RuntimeError):
    """已打开详情但无法确认仓库恢复。保留本局读数，禁止继续出售和入仓。"""

    def __init__(self, rows: tuple[str, ...]) -> None:
        super().__init__('读名后未确认仓库恢复，停止并保留现场')
        self.rows = rows


class _ReadStatus(Enum):
    CONTINUE = auto()
    STOP_READING = auto()
    BLOCK_SETTLEMENT = auto()


class _RestoreState(Enum):
    RESTORED = auto()
    INTERRUPTED = auto()
    BLOCKED = auto()


def _interrupted(ctx: ZContext) -> bool:
    """运行已停止/暂停、处于后台模式或游戏窗口失焦时返回 True。"""
    c = ctx.controller
    return not (
        ctx.run_context.is_context_running
        and not c.background_mode
        and c.is_game_window_ready
        and c.game_win.is_win_active
    )


def _ready(ctx: ZContext, deadline: float) -> bool:
    return time.monotonic() < deadline and not _interrupted(ctx)


def _fresh(ctx: ZContext, stamp: float, deadline: float) -> tuple[float, MatLike] | None:
    if not _ready(ctx, deadline):
        return None
    t, frame = ctx.controller.screenshot()
    if t <= stamp or getattr(frame, 'shape', None) != _SHAPE or not _ready(ctx, deadline):
        return None
    return t, frame


def _idle(ctx: ZContext, frame: MatLike, deadline: float | None = None) -> bool:
    """核对入仓前仓库主界面；每次 OCR 前复查运行态与超时预算。"""
    if card_top(frame) is not None:
        return False

    def read(area: str) -> str | None:
        if deadline is not None and not _ready(ctx, deadline):
            return None
        return ''.join(screen.read_area(ctx, frame, '贝果-仓库', area).split())

    for area, keyword in (
        ('放入仓库', '放入仓库'),
        ('批量出售', '批量出售'),
        ('返回研究站', '返回研究站'),
    ):
        text = read(area)
        if text is None or keyword not in text:
            return False
    capacity = read('仓库数量')
    return capacity is not None and screen.parse_capacity_pair(capacity) is not None


def _same_page(first: MatLike, second: MatLike, opened: bool = False) -> bool:
    for x, y, u, v in _ANCHORS:
        # 部分详情卡会覆盖仓库底栏的上缘。详情打开时仅检查两个底角。
        if opened and y == 890:
            continue
        diff = np.abs(first[y:v, x:u].astype(np.int16) - second[y:v, x:u])
        if float(diff.mean()) > 9:
            return False
    return True


def _left_section_bars(frame: MatLike) -> list[tuple[int, int]]:
    """定位左栏滚动区内深黑横向区段标题栏的起止 Y 坐标。"""
    strip = frame[115:780, 210:840]
    dark_ratio = (strip.max(axis=2) < 18).mean(axis=1)
    bars: list[tuple[int, int]] = []
    start: int | None = None
    for offset, ratio in enumerate(dark_ratio):
        y = 115 + offset
        if ratio > 0.70:
            if start is None:
                start = y
        elif start is not None:
            if 25 <= y - start <= 55:
                bars.append((start, y))
            start = None
    if start is not None and 25 <= 780 - start <= 55:
        bars.append((start, 780))
    return bars


def _bar_has_countdown(frame: MatLike, y1: int, y2: int) -> bool:
    """活动背包标题栏右侧带青蓝色倒计时图标；背包与撤离奖励均无此徽标。"""
    region = frame[y1:y2, 700:840]
    r, g, b = region[:, :, 0], region[:, :, 1], region[:, :, 2]
    return int(((b > 160) & (g > 120) & (r < 90)).sum()) >= 40


def _bar_title(ctx: ZContext, frame: MatLike, y1: int, y2: int) -> str:
    """OCR 读取左栏区段标题栏左侧文字，异常时返回空串以便退回视觉判据。"""
    try:
        crop = frame[y1:y2, 238:480].copy()
        matches = ctx.ocr_service.get_ocr_result_list(crop)
        return ''.join(
            str(m.data or '').strip()
            for m in sorted(matches, key=lambda item: item.x)
        )
    except Exception:
        return ''


def _event_backpack_top(
    frame: MatLike,
    ctx: ZContext | None = None,
    deadline: float | None = None,
) -> int | None:
    """定位左栏「活动背包」标题栏上沿 Y 坐标，用于截断扫描下界、排除活动背包格。"""
    bars = _left_section_bars(frame)
    saw_backpack = False
    for index, (y1, y2) in enumerate(bars):
        if ctx is not None and (deadline is None or _ready(ctx, deadline)):
            title = _bar_title(ctx, frame, y1, y2)
            folded = title.casefold()
            if '活动' in title or 'event' in folded:
                return y1
            if '背包' in title or 'backpack' in folded:
                saw_backpack = True
                continue
            if saw_backpack and y1 >= 170:
                return y1
        if y1 >= 170 and _bar_has_countdown(frame, y1, y2):
            return y1
        # 撤离奖励单排高度约 177px；背包区段至少两排（>= 250px），其后出现的标题栏即活动背包。
        if index > 0 and y1 >= 170 and y1 - bars[index - 1][0] >= 250:
            return y1
    return None


def _left_slots(
    frame: MatLike,
    ctx: ZContext | None = None,
    deadline: float | None = None,
) -> tuple[Point, ...]:
    """固定的安全箱及左栏完整可见的本局携带格（撤离奖励与背包），排除活动背包与右侧旧库存。"""
    cutoff = _event_backpack_top(frame, ctx, deadline)
    max_y = min(730, cutoff - 55) if cutoff is not None else 730
    left = cv2.cvtColor(frame[164:787, 201:847], cv2.COLOR_RGB2GRAY)
    contours, _ = cv2.findContours(cv2.Canny(left, 25, 80), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    found: list[Point] = []
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if not (89 <= w <= 101 and 105 <= h <= 119):
            continue
        cx, cy = 201 + x + w // 2, 164 + y + h // 2
        col = min(_COLUMNS, key=lambda n: abs(n - cx))
        if abs(col - cx) <= 4 and 217 <= cy <= max_y:
            if not any(p.x == col and abs(p.y - cy) < 8 for p in found):
                found.append(Point(col, cy))
    return WAREHOUSE_SAFE_CENTERS + tuple(sorted(found, key=lambda p: (round(p.y / 10), p.x)))


def _target(frame: MatLike, point: Point) -> bool:
    # 蓝图、骸影（战术道具）在此排除。
    return (
        item_vision.identify_quality(frame, point) == 'Z'
        and item_vision.identify_badge(frame, point) == '贵重物品'
    )


def _targets(frame: MatLike, points: tuple[Point, ...]) -> tuple[int, ...]:
    return tuple(i for i, p in enumerate(points) if _target(frame, p))


# 首次等待详情展开。第二次额外留出加载时间，不更改双帧与置信度门槛。
_OPEN_WAITS = (.45, .60)


def _observe(ctx, base, points, index, stamp, deadline, trace, attempt):
    previous = None
    for n in range(3):
        if n:
            time.sleep(.12)
        if _interrupted(ctx):
            attempt['结果'] = '暂停、停止或窗口失焦'
            return stamp, None, False, True
        sample = _fresh(ctx, stamp, deadline)
        if sample is None:
            interrupted = _interrupted(ctx)
            attempt['结果'] = '暂停、停止或窗口失焦' if interrupted else '无新帧或超时'
            return stamp, None, False, interrupted
        stamp, frame = sample
        if not _same_page(base, frame, opened=True):
            attempt['结果'] = '结算界面已变化'
            return stamp, None, False, False
        top, focus = card_top(frame), selected(frame, points)
        record = {
            '帧': n + 1,
            '截图时间': stamp,
            '卡片上沿': top,
            '黄框坐标': points[focus].tuple() if focus is not None else None,
        }
        attempt['读数'].append(record)
        trace.frame(frame, top, index, focus, record)
        if top is None or focus != index:
            record['原因'] = '未定位红色卡片' if top is None else '未确认目标黄框'
            previous = None
            continue
        if not _ready(ctx, deadline):
            interrupted = _interrupted(ctx)
            attempt['结果'] = '暂停、停止或窗口失焦' if interrupted else '读取超时'
            return stamp, None, False, interrupted
        try:
            name = read_card(ctx, frame, top, trace=record)
        except Exception as exc:
            record['原因'] = 'OCR 异常'
            record['错误'] = str(exc)[:250]
            name = None
        if name and previous == name:
            attempt['结果'] = '排除' if name == EXCLUDED else '双帧一致'
            return stamp, name, True, False
        previous = name
    attempt['结果'] = '无连续两帧一致的有效读数'
    return stamp, None, True, False


def _capacity_ready(ctx: ZContext, frame: MatLike) -> bool:
    text = screen.read_area(ctx, frame, '贝果-仓库', '仓库数量')
    return screen.parse_capacity_pair(''.join(text.split())) is not None


def _restore(
    ctx: ZContext,
    base: MatLike,
    points: tuple[Point, ...],
    index: int,
    stamp: float,
    deadline: float,
    attempt: dict,
) -> tuple[_RestoreState, tuple[float, MatLike] | None]:
    """关闭本次打开的详情并核验恢复。

    区分三类结果：
    - ``RESTORED``：连续两帧确认浮层与选框消失且仓库容量稳态恢复；
    - ``INTERRUPTED``：暂停/停止/失焦，或浮层已确认关闭但容量读数短暂波动，交由结算节点后续复核，不误判硬停机；
    - ``BLOCKED``：浮层或选框持续残留且关闭点击无效，或界面异常变化，必须阻止继续出售/入仓。
    """
    closes = 0
    closed_frames = 0
    restore_deadline = max(deadline + 3.5, time.monotonic() + 4.5)
    for _ in range(_RESTORE_MAX_ROUNDS):
        if _interrupted(ctx):
            attempt['复核'] = '暂停、停止或窗口失焦'
            return _RestoreState.INTERRUPTED, None
        if time.monotonic() >= restore_deadline:
            break
        t, frame = ctx.controller.screenshot()
        if _interrupted(ctx):
            attempt['复核'] = '暂停、停止或窗口失焦'
            return _RestoreState.INTERRUPTED, None
        if t <= stamp or getattr(frame, 'shape', None) != _SHAPE:
            time.sleep(.12)
            continue
        stamp = t
        if not _same_page(base, frame, opened=True):
            attempt['复核'] = '界面变化'
            return _RestoreState.BLOCKED, None
        top, hits = card_top(frame), selection_hits(frame, points)
        if hits and hits != (index,):
            attempt['复核'] = '选框与目标不符，停止点击'
            return _RestoreState.BLOCKED, None
        if top is None and not hits:
            closed_frames += 1
            if (
                closed_frames >= 2
                and _same_page(base, frame)
                and _target(frame, points[index])
                and _ready(ctx, restore_deadline)
                and _capacity_ready(ctx, frame)
            ):
                attempt['复核'] = '已恢复'
                return _RestoreState.RESTORED, (stamp, frame)
            time.sleep(.18)
            continue
        closed_frames = 0
        if (top is not None or hits == (index,)) and closes < _RESTORE_MAX_CLOSES:
            if _interrupted(ctx):
                attempt['复核'] = '暂停、停止或窗口失焦'
                return _RestoreState.INTERRUPTED, None
            if time.monotonic() >= restore_deadline:
                break
            closes += 1
            attempt['关闭次数'] = closes
            if ctx.controller.click(_CLOSE_POINT, press_time=.08) is not True:
                if _interrupted(ctx):
                    attempt['复核'] = '暂停、停止或窗口失焦'
                    return _RestoreState.INTERRUPTED, None
                attempt['复核'] = '未能关闭详情'
                return _RestoreState.BLOCKED, None
            time.sleep(.45)
        else:
            time.sleep(.18)
    if _interrupted(ctx):
        attempt['复核'] = '暂停、停止或窗口失焦'
        return _RestoreState.INTERRUPTED, None
    if closed_frames >= 2:
        attempt['复核'] = '详情已关闭，交由结算节点复核'
        return _RestoreState.INTERRUPTED, None
    attempt['复核'] = '未连续确认详情关闭、格位恢复和仓库数量'
    return _RestoreState.BLOCKED, None


def _read_one(ctx, sample, points, index, deadline, round_no: int) -> tuple[_ReadStatus, str | None]:
    """只对读名失败的格子重开一次。成功或明确排除的格子不再点击。"""
    stamp, base = sample
    trace = ReadTrace(round_no, points[index], index)
    name = None
    blocked = False
    skip_diag = False
    try:
        for turn, delay in enumerate(_OPEN_WAITS):
            if turn:
                # 再次核对仓库按钮、目标格和黄框。两次读取不共用候选名称。
                if not _idle(ctx, sample[1], deadline):
                    trace.attempts[-1]['重试'] = '未确认空闲结算界面'
                    if _interrupted(ctx):
                        skip_diag = True
                    return _ReadStatus.STOP_READING, None
                sample = _fresh(ctx, stamp, deadline)
                if (
                    not sample
                    or not _same_page(base, sample[1])
                    or card_top(sample[1]) is not None
                    or selection_hits(sample[1], points)
                    or _targets(sample[1], points) != _targets(base, points)
                ):
                    trace.attempts[-1]['重试'] = '格子或界面改变，取消重试'
                    if _interrupted(ctx):
                        skip_diag = True
                    return _ReadStatus.STOP_READING, None
                stamp, base = sample
                log.info(
                    '贝果红色物品：第 %s 次入场，%s 首次未识别，重新打开详情',
                    trace.round_no, trace.slot,
                )
            if not _ready(ctx, deadline):
                skip_diag = True
                return _ReadStatus.STOP_READING, None
            attempt = {'次数': turn + 1, '等待秒数': delay, '读数': []}
            trace.attempts.append(attempt)
            if ctx.controller.click(points[index], press_time=.08) is not True:
                attempt['结果'] = '未确认单击'
                skip_diag = True
                return _ReadStatus.STOP_READING, None
            # 截图或 OCR 异常也不能绕过恢复检查。
            blocked = True
            interrupted = False
            try:
                time.sleep(delay)
                stamp, name, stable, interrupted = _observe(
                    ctx, base, points, index, stamp, deadline, trace, attempt,
                )
            finally:
                restore_state, restored_sample = _restore(
                    ctx, base, points, index, stamp, deadline, attempt,
                )
                blocked = restore_state is _RestoreState.BLOCKED
                if restore_state is _RestoreState.INTERRUPTED:
                    interrupted = True
            if interrupted:
                skip_diag = True
            if blocked:
                return _ReadStatus.BLOCK_SETTLEMENT, name
            if restore_state is _RestoreState.INTERRUPTED:
                return _ReadStatus.STOP_READING, name
            if not stable:
                return _ReadStatus.STOP_READING, name
            if name is not None:
                return _ReadStatus.CONTINUE, name
            assert restored_sample is not None
            sample = restored_sample
            stamp = sample[0]
        return _ReadStatus.CONTINUE, None
    except Exception as exc:
        if trace.attempts:
            trace.attempts[-1]['异常'] = str(exc)[:250]
        log.warning('贝果红色物品：%s 读取中断，%s', trace.slot, exc)
        return (_ReadStatus.BLOCK_SETTLEMENT if blocked else _ReadStatus.STOP_READING), name
    finally:
        if name is None and trace.attempts and not skip_diag and not _interrupted(ctx):
            trace.save(ctx)


def inspect_warehouse(
    ctx: ZContext,
    attempt: int,
    *,
    on_scan_started: Callable[[], None] | None = None,
    on_named: Callable[[int, str], None] | None = None,
) -> tuple[str, ...] | None:
    """首次出售、入仓前读取左栏；既不操作右侧库存，也不依赖本局成败或通知开关。

    未能确认页面时返回 None 且不触发 ``on_scan_started``，由调用方保留原账本分类计数。
    通过前置画面、安全箱状态、选框检查及首轮稳定条件后才调用 ``on_scan_started``；
    每确认一格名字即调用 ``on_named(格下标, 名字)``，下标沿用 ``_left_slots`` 与出售格编号一致的顺序。
    确认无目标时返回空元组，遇到中断保留已识别的名称和剩余目标的「未识别」占位。
    关闭详情后确认浮层残留无法恢复时，通过 WarehouseNotRestored 将读数交给结算节点。
    """
    deadline = time.monotonic() + 10
    sample = _fresh(ctx, 0, deadline)
    if not sample:
        return None
    stamp, original = sample
    if not _idle(ctx, original, deadline):
        log.info('贝果红色物品：未确认入仓前主界面，跳过本次读取')
        return None
    if safe_occupied_indices(original) is None:
        log.info('贝果红色物品：安全箱状态不明，跳过本次读取')
        return None
    points = _left_slots(original, ctx, deadline)
    if selection_hits(original, points):
        return None
    pending = _targets(original, points)
    # 为多格重试预留时间，仍给结算操作留出超时余量。
    deadline += min(8, max(0, len(pending) - 2) * 2.5)
    time.sleep(_FIRST_PAIR_GAP_SECONDS)
    second = _fresh(ctx, stamp, deadline)
    if (
        not second
        or not _same_page(original, second[1])
        or card_top(second[1]) is not None
        or selection_hits(second[1], points)
        or _targets(second[1], points) != pending
    ):
        return None
    if on_scan_started is not None:
        on_scan_started()
    stamp = second[0]
    rows = [_UNKNOWN] * len(pending)
    for j, i in enumerate(pending):
        if time.monotonic() > deadline - 1.3:
            break
        sample = _fresh(ctx, stamp, deadline)
        if not sample:
            break
        stamp, before = sample
        if (
            not _same_page(original, before)
            or card_top(before) is not None
            or selection_hits(before, points)
            or pending != _targets(before, points)
        ):
            break
        status, name = _read_one(ctx, sample, points, i, deadline, attempt)
        if name:
            rows[j] = name
            if on_named is not None:
                on_named(i, name)
        log.info(
            '贝果红色物品：第 %s 次入场，%s，%s',
            attempt, points[i].tuple(), '已排除' if name == EXCLUDED else rows[j],
        )
        if status is _ReadStatus.BLOCK_SETTLEMENT:
            raise WarehouseNotRestored(tuple(n for n in rows if n != EXCLUDED))
        if status is _ReadStatus.STOP_READING:
            break
    return tuple(name for name in rows if name != EXCLUDED)
