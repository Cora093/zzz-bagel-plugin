"""贝果收益统计：每局一行日志，任务结束输出总表并生成推送摘要，不参与流程判断。

确认入场后才记一局，计时包含入场准备。收益取局内 HUD 背包图标旁的调查收益，
游戏只显示到 0.1K 一级，例如「198.5K」记为 198500。失败局的收益也计入合计。
出售所得齿轮硬币只写日志：出售会连同已有库存一起卖，不能摊到单局。

红色（Z 品质）物品照常按类型记账。可选的入仓前读名只影响通知和摘要。
用时按扣除暂停后的时钟计算。
"""

from __future__ import annotations

import math
import re
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from one_dragon.utils.log_utils import log

from .defs import MAPS
from .vision.item_vision import TYPE_RANK

OUTCOME_SUCCESS: str = '成功入仓'
"""成功局的记录值；路线数据记录沿用这个值，近 7 天汇总按它识别成功局。"""
OUTCOME_FAILED: str = '失败局'
OUTCOME_UNSUPPORTED: str = '非支持出生点'
OUTCOME_UNFINISHED: str = '未完成'

_OUTCOME_LABELS: dict[str, str] = {OUTCOME_SUCCESS: '成功'}
"""日志显示名；未列出的结果直接显示记录值。"""

QUALITY_RED: str = 'Z'
"""红色品质；只有这一品质计入物品统计。"""

_VALUE_PATTERN: re.Pattern[str] = re.compile(
    r'(?<![0-9.\-−－])([0-9]+(?:\.[0-9]+)?)(?![0-9.])([KM]?)'
)
_VALUE_UNITS: dict[str, int] = {'': 1, 'K': 1_000, 'M': 1_000_000}


def outcome_label(outcome: str) -> str:
    """本局结果在日志里的显示名。

    Args:
        outcome: 本局结果的记录值。

    Returns:
        显示名；成功局显示「成功」，其余与记录值相同。
    """
    return _OUTCOME_LABELS.get(outcome, outcome)


def _counts_text(counts: dict[str, int], *, compact: bool = False) -> str:
    """任务总数固定列出成功、失败和跳过；分图只列有记录的结果。"""
    names = ((OUTCOME_SUCCESS, '成功'), (OUTCOME_FAILED, '失败'),
             (OUTCOME_UNSUPPORTED, '跳过'), (OUTCOME_UNFINISHED, '未完成'))
    return ' · '.join(
        f'{label} {counts.get(key, 0)} 局' for key, label in names
        if counts.get(key) or (not compact and key != OUTCOME_UNFINISHED)
    )


def parse_value(text: str) -> int | None:
    """把「198.5K」「3476500」一类读数换成整数；读不出数字时返回 None。"""
    compact = text.replace(',', '').replace(' ', '').upper()
    match = _VALUE_PATTERN.search(compact)
    if match is None:
        return None
    number, unit = match.groups()
    scaled = float(number) * _VALUE_UNITS[unit]
    if not math.isfinite(scaled):
        return None
    return round(scaled)


def format_value(value: int | None) -> str:
    """按游戏习惯缩写成 K / M，未知时显示「未读到」。"""
    if value is None:
        return '未读到'
    if value >= 1_000_000:
        return f'{value / 1_000_000:.2f}M'
    if value >= 1_000:
        return f'{value / 1_000:.1f}K'
    return str(value)


def format_duration(seconds: float) -> str:
    """把秒数写成「1h12m」「5m08s」「42s」。"""
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f'{hours}h{minutes:02d}m'
    if minutes:
        return f'{minutes}m{secs:02d}s'
    return f'{secs}s'


@dataclass
class BagelItemRecord:
    """本局带出的一格物品。"""

    item_type: str
    quality: str
    quantity: int | None
    """格子下方读到的数量；只读红色物品，其余品质和装箱中途结束时为 None。"""


class BagelSafeLedger:
    """一局内安全箱各格的物品账本，只用于统计日志。

    拖拽发出前登记拖入的物品；确认入箱时把该格换成这件物品，数量记为未知；
    装箱正常结束后，装箱操作再按画面读数整体覆盖 ``slot_items``。
    这样装箱中途结束时，账本仍是已确认入箱的物品。
    """

    def __init__(self) -> None:
        self.slot_items: dict[int, tuple[str, str, int | None]] = {}
        """安全箱格号 -> （类型, 品质, 数量）。"""
        self._pending: list[tuple[int, tuple[str, str] | None]] = []
        """已发出、尚未确认的拖拽：（安全箱格号, 拖入的物品）。"""

    def start_transfer(self, slot: int, item: tuple[str, str] | None) -> None:
        """拖拽发出前登记。

        Args:
            slot: 安全箱目标格号，从 0 开始。
            item: 拖入的物品（类型, 品质）；不明为 None。
        """
        self._pending.append((slot, item))

    def confirm_transfer(self) -> None:
        """最近一次拖拽已确认入箱，该格换成拖入的物品。"""
        if not self._pending:
            return
        slot, item = self._pending.pop()
        if item is not None:
            self.slot_items[slot] = (*item, None)
        else:
            self.slot_items.pop(slot, None)

    def cancel_transfer(self) -> None:
        """最近一次拖拽没进安全箱，撤销登记。"""
        if self._pending:
            self._pending.pop()

    def report(self) -> list[BagelItemRecord]:
        """按格号列出本局带出的物品。"""
        return [
            BagelItemRecord(item_type, quality, quantity)
            for _, (item_type, quality, quantity) in sorted(self.slot_items.items())
        ]


def red_counts(items: list[BagelItemRecord]) -> dict[str, int]:
    """按类型汇总红色物品件数；数量没读到时按 1 件计。"""
    counts: dict[str, int] = {}
    for item in items:
        if item.quality == QUALITY_RED:
            counts[item.item_type] = counts.get(item.item_type, 0) + (item.quantity or 1)
    return counts


def format_red(counts: dict[str, int]) -> str:
    """按类型排序写成「装备 ×2、蓝图 ×1」；没有时为「无」。"""
    if not counts:
        return '无'
    ordered = sorted(counts.items(), key=lambda pair: -TYPE_RANK.get(pair[0], -99))
    return '、'.join(f'{item_type} ×{count}' for item_type, count in ordered)


def format_red_names(names: Sequence[str]) -> str:
    """按格列出，保留同名物品，不显示件数。"""
    return ' / '.join(names) or '无'


def _unknown_red_valuable_count(items: Sequence[BagelItemRecord]) -> int:
    """统计本局账本中红色贵重物品的件数；数量未读到时按 1 件计。"""
    return sum(
        item.quantity or 1
        for item in items
        if item.quality == QUALITY_RED and item.item_type == '贵重物品'
    )


@dataclass
class BagelContainerStat:
    """路线里一个容器的收益与用时，只用于路线数据记录。"""

    point: int
    """路线点序号，从 0 开始；路线末尾原地处理的容器等于路线点数。"""
    kind: str
    """点类型，如 ``electronic_safe``、``briefcase``；路线末尾原地处理时为识别到的交互类型。"""
    seconds: float
    """从上一个容器关闭（第一个容器从出生点识别完成）到本容器关闭的用时，已扣除暂停。"""
    income: int | None
    """关闭面板后的 HUD 调查收益减上一次读数；这次或上一次没读到时为 None。"""
    low_yield: bool = False
    """按低出货跳过了搬运和全部拾取。"""


@dataclass
class BagelRound:
    """一局的计时、收益与物品。"""

    attempt: int
    started: float
    income: int | None = None
    items: list[BagelItemRecord] = field(default_factory=list)
    outcome: str = OUTCOME_UNFINISHED
    seconds: float = 0.0
    """本局用时，已扣除暂停；收尾时填入。"""
    room: str | None = None
    """开房卡本局去的房间名；跑刀、没选到房间的局为 None。"""
    card_used: bool = False
    """本局刷卡完成，用掉了一张门禁卡。"""
    sold: bool = False
    """本局结算时触发了出售。"""
    map_id: str | None = None
    """拉力模式实际识别到的地图，未识别时留空。"""
    strategy: str | None = None
    """实际执行的跑刀或开房卡，未选择路线时留空。"""
    red_names: tuple[str, ...] | None = None
    """未开启或未进入结算为 None；确认没有红色贵重物品为空元组。"""

    watch_hits: tuple[str, ...] = ()
    """本局结算时命中的关注物品，不随以后修改名单而变化。"""

    def set_red_names(self, names: tuple[str, ...] | None, watched: Sequence[str] = ()) -> None:
        """以结算页为准。无法确认画面时，只给本局已记账的红色贵重物品占位。"""
        if names is None:
            names = ('未识别',) * _unknown_red_valuable_count(self.items)
        self.red_names = names
        from .red_valuables import load_red_valuable_names

        chosen = set(load_red_valuable_names()).intersection(watched)
        self.watch_hits = tuple(name for name in names if name in chosen)


class BagelRunStats:
    """按局累计调查收益与红色物品；每局结束打一行，任务结束输出总表。"""

    def __init__(self) -> None:
        self._paused_total: float = 0.0
        self._paused_since: float | None = None
        self.task_started: float = self._now()
        self.current: BagelRound | None = None
        self.outcome_counts: Counter[str] = Counter()
        self._map_counts: dict[tuple[str | None, str | None], Counter[str]] = {}
        """本次任务按地图和实际策略分组的局数，不依赖历史记录写入成功。"""
        self._room_swipes: Counter[tuple[str | None, str]] = Counter()
        self._room_successes: Counter[tuple[str | None, str]] = Counter()
        self.finished_rounds: int = 0
        self.total_income: int = 0
        self.income_unknown_rounds: int = 0
        """调查收益没读到的局数，不计入合计。"""
        self.red_totals: dict[str, int] = {}
        self.red_names: list[str] | None = None
        self._round_red_entries: list[tuple[str, ...] | int] = []
        """按入场顺序记录每局读名状态：已读名局存名单元组，未读名局存本局账本红贵重物品件数。"""
        self._has_red_name_scan: bool = False
        self.watch_hits: list[str] = []
        self.sale_count: int = 0
        self.sale_coins: int = 0
        self.sale_unknown: int = 0
        self.keycard_rounds: int = 0
        """去了房间的开房卡局数。"""
        self.cards_used: int = 0
        self.cards_bought: int = 0
        self._ended: float | None = None
        """首次结束时固定用时，避免重复收尾。"""

    def start_round(self, attempt: int, started: float | None = None) -> None:
        """开始新的一局；上一局没收尾时按未完成记账。

        Args:
            attempt: 本局是第几次入场。
            started: 对应这次入场的准备开始时间，已扣除暂停。
        """
        if self.current is not None:
            self.finish_round()
        self.current = BagelRound(attempt=attempt, started=self._now() if started is None else started)

    def clock(self) -> float:
        """扣除暂停后的时钟（秒），用于量某一段的用时。"""
        return self._now()

    def pause(self) -> None:
        """任务暂停；重复调用只按第一次计时。"""
        if self._paused_since is None:
            self._paused_since = time.monotonic()

    def resume(self) -> None:
        """任务恢复；暂停期间不计入任何用时。"""
        if self._paused_since is not None:
            self._paused_total += time.monotonic() - self._paused_since
            self._paused_since = None

    def _now(self) -> float:
        """扣除暂停后的时钟，含正在进行的暂停。"""
        ongoing = 0.0 if self._paused_since is None else time.monotonic() - self._paused_since
        return time.monotonic() - self._paused_total - ongoing

    def set_income(self, income: int | None) -> None:
        """记录本局调查收益；读不到时保持未知。"""
        if self.current is not None and income is not None:
            self.current.income = income

    def set_items(self, items: list[BagelItemRecord]) -> None:
        """记录本局安全箱带出的物品。"""
        if self.current is not None:
            self.current.items = list(items)

    def set_keycard(self, room: str | None, card_used: bool) -> None:
        """记录开房卡本局去的房间和是否用掉了卡。

        Args:
            room: 房间名；没选到房间时为 None。
            card_used: 本局刷卡完成。
        """
        if self.current is not None:
            self.current.room = room
            self.current.card_used = card_used

    def record_cards_bought(self, count: int) -> None:
        """累计本次任务买到的门禁卡张数。"""
        self.cards_bought += count

    def set_outcome(self, outcome: str) -> None:
        """记录本局结果。"""
        if self.current is not None:
            self.current.outcome = outcome

    def finish_round(self) -> BagelRound | None:
        """收尾当前局，输出一行本局统计。

        Returns:
            收尾的这一局；没有进行中的局时为 None。
        """
        current = self.current
        if current is None:
            return None
        self.current = None
        seconds = self._now() - current.started
        current.seconds = seconds
        self.finished_rounds += 1
        self.outcome_counts[current.outcome] += 1
        group = current.map_id, current.strategy
        self._map_counts.setdefault(group, Counter())[current.outcome] += 1
        if current.income is not None:
            self.total_income += current.income
        elif current.outcome != OUTCOME_UNFINISHED:
            self.income_unknown_rounds += 1
        red = red_counts(current.items)
        if current.red_names is not None:
            self._round_red_entries.append(current.red_names)
            self._has_red_name_scan = True
            self.watch_hits.extend(current.watch_hits)
        else:
            self._round_red_entries.append(_unknown_red_valuable_count(current.items))
        if self._has_red_name_scan:
            self.red_names = self._merged_red_names()
        for item_type, count in red.items():
            self.red_totals[item_type] = self.red_totals.get(item_type, 0) + count
        room = ''
        if current.room is not None:
            self.keycard_rounds += 1
            self.cards_used += int(current.card_used)
            if current.card_used:
                key = current.map_id, current.room
                self._room_swipes[key] += 1
                self._room_successes[key] += int(current.outcome == OUTCOME_SUCCESS)
            room = f' · {current.room} · {"用卡 1" if current.card_used else "未刷门"}'
        log.info(
            '贝果本局统计：第 %s 次入场 · %s%s · 调查收益 %s · 用时 %s · 红色：%s',
            current.attempt, outcome_label(current.outcome), room, format_value(current.income),
            format_duration(seconds), format_red(red),
        )
        return current

    def finish_task(self) -> bool:
        """首次收尾时结清已入场的最后一局并返回真。"""
        if self._ended is not None:
            return False
        self._ended = self._now()
        self.finish_round()
        return True

    def summary_lines(self, *, rally: bool) -> list[str]:
        """本次任务的日志和推送共用同一份统计。"""
        lines = [
            f'运行时间 {format_duration(self._elapsed())}',
            f'入场 {self.finished_rounds} 次 · {_counts_text(self.outcome_counts)}',
        ]
        if self.finished_rounds:
            lines.append(self._income_text())
        if (keycard := self._keycard_text()) is not None:
            lines.append(keycard)
        if self.finished_rounds:
            merged_red_names = self._merged_red_names()
            red = (
                format_red_names(merged_red_names)
                if merged_red_names is not None
                else format_red(self.red_totals)
            )
            lines.append(f'红色物品：{red}')
            if merged_red_names is not None:
                lines.append(f'关注物品：{format_red_names(self.watch_hits)}')
        if rally and self._map_counts:
            lines.append('分图统计')
            for map_id in (*MAPS, None):
                for strategy in ('跑刀', '开房卡', None):
                    counts = self._map_counts.get((map_id, strategy))
                    if counts:
                        name = map_id or '未识别地图'
                        if strategy:
                            name += f' · {strategy}'
                        lines.append(f'{name} · {_counts_text(counts, compact=True)}')
        if self._room_swipes:
            lines.append('房间统计')
        for key, swipes in self._room_swipes.items():
            map_id, room = key
            name = f'{map_id} · {room}' if rally and map_id else room
            lines.append(f'{name} · 刷卡 {swipes} 次 · 成功 {self._room_successes[key]} 局')
        return lines

    def sale_summary(self) -> str | None:
        """出售所得含既有库存，单独写入日志，不计入推送。"""
        if not self.sale_count:
            return None
        unknown = f'（{self.sale_unknown} 次未读到）' if self.sale_unknown else ''
        return f'出售 {self.sale_count} 次 · 共 {self.sale_coins} 齿轮硬币{unknown}'

    def progress_lines(self) -> list[str]:
        """每局通知中的累计成功、失败局数、用时和调查收益合计。"""
        return [
            f'成功 {self.outcome_counts.get(OUTCOME_SUCCESS, 0)} 局 · '
            f'失败 {self.outcome_counts.get(OUTCOME_FAILED, 0)} 局 · '
            f'用时 {format_duration(self._elapsed())}',
            self._income_text(),
        ]

    def record_sale(self, coins: int | None) -> None:
        """记录一次出售所得；读不到时只计次数。"""
        self.sale_count += 1
        if self.current is not None:
            self.current.sold = True
        if coins is None:
            self.sale_unknown += 1
            log.info('贝果出售统计：本次出售获得未读到；累计出售 %s 次', self.sale_count)
            return
        self.sale_coins += coins
        log.info(
            '贝果出售统计：本次获得 %s 齿轮硬币；累计出售 %s 次，共 %s（%s 次未读到）',
            coins, self.sale_count, self.sale_coins, self.sale_unknown,
        )

    def _merged_red_names(self) -> list[str] | None:
        """仅当至少一局进入名单模式时按入场顺序汇总，未读名局按账本红贵重物品件数补占位。"""
        if not self._has_red_name_scan:
            return None
        merged: list[str] = []
        for entry in self._round_red_entries:
            if isinstance(entry, int):
                merged.extend(('未识别',) * entry)
            else:
                merged.extend(entry)
        return merged

    def _elapsed(self) -> float:
        """任务开始以来扣除暂停后的秒数。"""
        return (self._now() if self._ended is None else self._ended) - self.task_started

    def _keycard_text(self) -> str | None:
        """写成「开房卡：用卡 15 张 · 买卡 6 张」；没去过房间也没买过卡时为 None。"""
        if not self.keycard_rounds and not self.cards_bought:
            return None
        return f'开房卡：用卡 {self.cards_used} 张 · 买卡 {self.cards_bought} 张'

    def _income_text(self) -> str:
        """写成「调查收益合计 770.0K（每小时约 4.12M）」；括号里另注没读到收益的局数。"""
        notes: list[str] = []
        hours = self._elapsed() / 3600
        if hours > 0:
            notes.append(f'每小时约 {format_value(round(self.total_income / hours))}')
        if self.income_unknown_rounds:
            notes.append(f'{self.income_unknown_rounds} 局未读到，未计入')
        suffix = f'（{"；".join(notes)}）' if notes else ''
        return f'调查收益合计 {format_value(self.total_income)}{suffix}'
