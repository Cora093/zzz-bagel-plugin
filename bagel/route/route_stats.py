"""贝果路线数据记录：每局一行写入本地文件，供按地图、模式、难度和出生点分析，不参与流程判断。

记录放在 ``plugin_data/<APP_ID>/route_records.jsonl``，所有实例写同一个文件，只保留近 7 天。
汇总表判断每个出生点跑路线好还是直接重开好，判据见 ``extra_hourly``。
口径与限制见 ``docs/stats.md`` 的「路线数据记录」一节。
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from one_dragon.utils.log_utils import log

from ..defs import (
    DIFFICULTIES,
    MODE_KEYCARD,
    MODE_RALLY,
    MODE_RUN,
    PLUGIN_DIR,
    get_plugin_data_dir,
)
from ..operation.operation import BagelOperation
from ..stats import (
    OUTCOME_FAILED,
    OUTCOME_SUCCESS,
    OUTCOME_UNSUPPORTED,
    BagelContainerStat,
    format_duration,
    format_value,
)
from .route_model import CONTAINER_KINDS, ELEVATOR, KEYCARD_DOOR
from .route_store import BagelRouteConfigError

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext

    from .route_model import BagelRoute
    from .route_store import BagelRouteCatalog

RECORD_VERSION: int = 2
"""记录格式版本；字段含义变化时递增。v2 加了模式、难度、房间、用卡、失败位置、各容器明细等字段。"""

FAIL_REASON_MAX: int = 120
"""失败原因原文最多保留的字数。"""

FAILURE_CATEGORIES: tuple[str, ...] = ('出生识别', '导航', '电梯', '刷卡', '开箱', '阵亡', '路线后')
"""汇总表里失败分类的显示顺序，判据见 ``failure_category``。"""

MODE_LABELS: dict[str, str] = {MODE_RUN: '跑刀', MODE_KEYCARD: '开房卡', MODE_RALLY: '拉力模式'}
"""汇总表里模式的显示名。"""

RETENTION_DAYS: int = 7
"""记录保留天数，也是汇总表的统计范围。"""

MIN_ROUNDS: int = 5
"""一条路线收益已读到的局数少于它时，标为「样本不足」，不给结论。"""

CONCLUSION_KEEP: str = '保留'
CONCLUSION_DISABLE: str = '建议关闭'
CONCLUSION_FEW: str = '样本不足'
CONCLUSION_UNKNOWN: str = '无法判断'


@lru_cache(maxsize=1)
def plugin_version() -> str:
    """``plugin.json`` 里的插件版本；读不到时为空字符串。"""
    try:
        data = json.loads((PLUGIN_DIR / 'plugin.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return ''
    return str(data.get('version', '')) if isinstance(data, dict) else ''


def route_version(route: BagelRoute) -> str:
    """按路线点内容算出的版本号；点的坐标、类型或顺序一变，版本就变，改名不变。

    Args:
        route: 本局执行的路线。

    Returns:
        8 位十六进制摘要。
    """
    content = json.dumps([point.topology() for point in route.points], ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(content.encode('utf-8')).hexdigest()[:8]


def _is_int(value: object) -> bool:
    """是否为非布尔的整数。"""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: object) -> bool:
    """是否为非布尔的有限实数。"""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _validate_container(item: object) -> BagelContainerStat:
    """校验并还原单条容器明细。"""
    if not isinstance(item, dict):
        raise ValueError('容器明细须为对象')
    try:
        stat = BagelContainerStat(**item)
    except TypeError as error:
        raise ValueError(f'容器明细字段无效：{error}') from error
    if (
        not _is_int(stat.point)
        or not isinstance(stat.kind, str)
        or not _is_finite_number(stat.seconds)
        or (stat.income is not None and not _is_int(stat.income))
        or not isinstance(stat.low_yield, bool)
    ):
        raise ValueError('容器明细字段类型无效')
    return stat


@dataclass
class BagelRouteRecord:
    """一局的路线数据。"""

    ended_at: str
    """局结束的本地时间，ISO 格式。"""
    instance: int
    plugin_version: str
    """写入时的插件版本。"""
    mode: str
    """本局的模式：``run`` 跑刀、``keycard`` 开房卡。"""
    difficulty: str
    """本局进入的难度。"""
    map_id: str | None
    """地图；入场后没定位成功时为 None。"""
    spawn_id: str | None
    """出生点；不在已登记出生点范围内时为 None。"""
    route_source: str | None
    """路线来源；没跑路线时为 None，以下三项同。"""
    route_id: str | None
    route_name: str | None
    route_version: str | None
    room_id: str | None
    """开房卡本局去的房间；跑刀、没选到房间的局为 None。"""
    card_used: bool
    """本局刷卡完成，用掉了一张门禁卡。"""
    outcome: str
    seconds: float
    """从零携带入场到返回入口的用时，已扣除暂停，含出售。"""
    route_seconds: float | None
    """路线执行器从出生点识别到结束的用时，已扣除暂停；没进到局内时为 None。"""
    income: int | None
    """调查收益；没读到为 None。"""
    sold: bool
    """本局结算时触发了出售，``seconds`` 含出售用时。"""
    safe_capacity: int | None
    """本局识别到的安全箱可用格数；没开过容器时为 None。"""
    fail_status: str | None
    """失败局的失败状态，如「贝果撤离失败」；非失败局为 None，以下三项同。"""
    fail_reason: str | None
    """失败原因原文，最多 ``FAIL_REASON_MAX`` 字。"""
    fail_point: int | None
    """执行器停下时的路线点序号；路线走完后才失败时等于路线点数，没执行路线时为 None。"""
    fail_kind: str | None
    """``fail_point`` 处的点类型；路线走完后或没执行路线时为 None。"""
    red: dict[str, int] = field(default_factory=dict)
    """红色物品：类型 -> 件数。"""
    containers: list[BagelContainerStat] = field(default_factory=list)
    """本局各容器的收益与用时，按关闭顺序。"""

    @classmethod
    def from_json(cls, data: object) -> BagelRouteRecord:
        """从一行记录还原。

        Raises:
            ValueError: 版本不对、字段缺失或字段类型不合法。
        """
        if (
            not isinstance(data, dict)
            or not _is_int(data.get('version'))
            or data.get('version') != RECORD_VERSION
        ):
            raise ValueError('不支持的记录版本')
        try:
            raw_containers = data['containers']
            record = cls(**{name: data[name] for name in cls.__dataclass_fields__})
        except (KeyError, TypeError) as error:
            raise ValueError(f'记录字段缺失：{error}') from error
        if not isinstance(raw_containers, list):
            raise ValueError('记录字段 containers 须为列表')
        record.containers = [_validate_container(item) for item in raw_containers]
        cls._validate_fields(record)
        return record

    @classmethod
    def _validate_fields(cls, record: BagelRouteRecord) -> None:
        """校验还原后的字段类型，拦截损坏的 JSONL 记录。"""
        for name in ('ended_at', 'plugin_version', 'mode', 'difficulty', 'outcome'):
            if not isinstance(getattr(record, name), str):
                raise ValueError(f'记录字段 {name} 须为字符串')
        for name in (
            'map_id', 'spawn_id', 'route_source', 'route_id', 'route_name',
            'route_version', 'room_id', 'fail_status', 'fail_reason', 'fail_kind',
        ):
            value = getattr(record, name)
            if value is not None and not isinstance(value, str):
                raise ValueError(f'记录字段 {name} 须为字符串或空')
        for name in ('card_used', 'sold'):
            if not isinstance(getattr(record, name), bool):
                raise ValueError(f'记录字段 {name} 须为布尔值')
        if not _is_int(record.instance):
            raise ValueError('记录字段 instance 须为整数')
        for name in ('income', 'safe_capacity', 'fail_point'):
            value = getattr(record, name)
            if value is not None and not _is_int(value):
                raise ValueError(f'记录字段 {name} 须为整数或空')
        if not _is_finite_number(record.seconds):
            raise ValueError('记录字段 seconds 须为有限数值')
        if record.route_seconds is not None and not _is_finite_number(record.route_seconds):
            raise ValueError('记录字段 route_seconds 须为有限数值或空')
        if not isinstance(record.red, dict) or not all(
            isinstance(key, str) and _is_int(count) for key, count in record.red.items()
        ):
            raise ValueError('记录字段 red 须为字符串到整数的映射')


class BagelRouteRecorder:
    """写入、清理和读取路线数据记录；出错只记警告，不影响流程。"""

    def __init__(self, ctx: ZContext, path: Path | None = None) -> None:
        """
        Args:
            ctx: 运行上下文，用来取插件数据目录。
            path: 记录文件；None 表示插件数据目录下的 ``route_records.jsonl``。
        """
        self.ctx: ZContext = ctx
        self._path: Path | None = path

    def path(self) -> Path:
        """记录文件路径；首次使用时创建目录。"""
        if self._path is None:
            self._path = get_plugin_data_dir(self.ctx) / 'route_records.jsonl'
        return self._path

    def append(self, record: BagelRouteRecord) -> None:
        """追加一局记录。"""
        try:
            line = json.dumps({'version': RECORD_VERSION, **asdict(record)}, ensure_ascii=False)
            with self.path().open('a', encoding='utf-8') as file:
                file.write(line + '\n')
        except (OSError, TypeError, ValueError):
            log.warning('写入贝果路线数据记录失败，本局不计入路线汇总', exc_info=True)

    def prune(self, now: datetime | None = None) -> None:
        """删除保留期以前的记录和无法读取的行；没有要删的行时不改文件。

        Args:
            now: 当前时间；None 表示本机当前时间。
        """
        try:
            path = self.path()
            if not path.is_file():
                return
            lines = path.read_bytes().splitlines()
            cutoff = self._cutoff(now)
            kept = [line for line in lines if self._parse(line, cutoff) is not None]
            if len(kept) == len(lines):
                return
            tmp = path.with_suffix('.tmp')
            tmp.write_bytes(b''.join(line + b'\n' for line in kept))
            tmp.replace(path)
            log.info('贝果路线数据：删除 %s 条过期或无法读取的记录', len(lines) - len(kept))
        except OSError:
            log.warning('清理贝果路线数据记录失败', exc_info=True)

    def load(self, now: datetime | None = None) -> list[BagelRouteRecord]:
        """读取保留期内的记录；跳过无法读取的行。

        Args:
            now: 当前时间；None 表示本机当前时间。
        """
        try:
            path = self.path()
            if not path.is_file():
                return []
            lines = path.read_bytes().splitlines()
        except OSError:
            log.warning('读取贝果路线数据记录失败', exc_info=True)
            return []
        cutoff = self._cutoff(now)
        return [record for line in lines if (record := self._parse(line, cutoff)) is not None]

    @staticmethod
    def _cutoff(now: datetime | None) -> datetime:
        """保留期起点，带本地时区。"""
        return (now or datetime.now().astimezone()) - timedelta(days=RETENTION_DAYS)

    @staticmethod
    def _parse(line: bytes, cutoff: datetime) -> BagelRouteRecord | None:
        """解析一行；过期或无法读取时返回 None。"""
        try:
            record = BagelRouteRecord.from_json(json.loads(line.decode('utf-8')))
            if datetime.fromisoformat(record.ended_at) < cutoff:
                return None
            return record
        except (TypeError, ValueError) as error:
            log.warning('跳过无法读取的贝果路线记录：%s', error)
            return None


def _mean(values: list[float]) -> float:
    """平均值；调用方保证非空。"""
    return sum(values) / len(values)


def extra_hourly(income: float, seconds: float, restart_seconds: float | None) -> float | None:
    """额外每小时收益：跑路线比直接重开多花的时间里，每小时多拿多少调查收益。

    两种做法都要入场、识别出生点和退出，只差中间跑路线那段，
    所以用「路线每局收益 ÷（路线每局用时 − 直接重开每局用时）」，
    高于全局每小时收益就值得跑。

    Args:
        income: 路线每局平均调查收益。
        seconds: 路线每局平均用时。
        restart_seconds: 直接重开每局平均用时；没有样本时为 None。

    Returns:
        每小时收益；没有重开样本，或路线用时不比重开长时为 None。
    """
    if restart_seconds is None or seconds <= restart_seconds:
        return None
    return income / (seconds - restart_seconds) * 3600


def report_lines(records: list[BagelRouteRecord], catalog: BagelRouteCatalog) -> list[str]:
    """按「地图 × 模式 × 难度」分组，组内按出生点生成汇总表，每行一条日志。

    跑刀和开房卡、不同难度的收益和用时差别大，全局每小时和直接重开用时都在组内算。

    Args:
        records: 保留期内的记录。
        catalog: 当前路线设置；只统计各出生点当前开启路线的当前版本。
    """
    groups = sorted(
        {(record.map_id, record.mode, record.difficulty) for record in records if record.map_id is not None},
        key=_group_order,
    )
    lines: list[str] = []
    for map_id, mode, difficulty in groups:
        rows = [
            record for record in records
            if (record.map_id, record.mode, record.difficulty) == (map_id, mode, difficulty)
        ]
        lines.extend(_group_lines(map_id, mode, difficulty, rows, catalog))
    return lines


def _group_order(group: tuple[str | None, str, str]) -> tuple[str, int, int]:
    """组的顺序：地图名，再跑刀在前，难度从低到高。"""
    map_id, mode, difficulty = group
    modes = list(MODE_LABELS)
    return (
        map_id or '',
        modes.index(mode) if mode in modes else len(modes),
        DIFFICULTIES.index(difficulty) if difficulty in DIFFICULTIES else len(DIFFICULTIES),
    )


def _group_lines(
    map_id: str, mode: str, difficulty: str, records: list[BagelRouteRecord], catalog: BagelRouteCatalog,
) -> list[str]:
    """先汇总整组，再按出生点和本模式开启的路线分别统计。"""
    known = [record for record in records if record.income is not None]
    known_seconds = sum(record.seconds for record in known)
    global_hourly = (
        sum(record.income or 0 for record in known) / known_seconds * 3600 if known_seconds > 0 else None
    )
    restarts = [record for record in records if record.outcome == OUTCOME_UNSUPPORTED]
    restart_seconds = _mean([record.seconds for record in restarts]) if restarts else None
    restart_text = (
        f'直接重开平均 {format_duration(restart_seconds)}（{len(restarts)} 局）'
        if restart_seconds is not None else '直接重开暂无记录'
    )
    hourly_text = format_value(None if global_hourly is None else round(global_hourly))
    mode_text = MODE_LABELS.get(mode, mode)
    capacity = _capacity_text(records)
    lines = [
        f'{map_id} · {mode_text} · {difficulty} · 近 {RETENTION_DAYS} 天 {len(records)} 局 · '
        f'全局每小时 {hourly_text} · {restart_text}{capacity}'
    ]

    rally = mode == MODE_RALLY
    for spawn in catalog.spawns:
        if spawn.map_id != map_id:
            continue
        own = [record for record in restarts if record.spawn_id == spawn.spawn_id]
        if not spawn.appears_in(difficulty, rally=rally) and not own:
            continue
        routes = _spawn_routes(catalog, spawn.spawn_id, mode)
        for route in routes:
            version = route_version(route)
            rows = [
                record for record in records
                if record.spawn_id == spawn.spawn_id and record.route_source == route.source
                and record.route_id == route.route_id and record.route_version == version
            ]
            summary = _route_text(rows, restart_seconds, global_hourly) if rows else '暂无记录'
            lines.append(f'{spawn.name} · {route.name}（{version}） · {summary}')
        if own or not routes:
            lines.append(f'{spawn.name} · 直接重开 · {_restart_text(own)}')

    unregistered = [record for record in restarts if record.spawn_id is None]
    if unregistered:
        lines.append(f'未登记 · 直接重开 · {_restart_text(unregistered)}')
    return lines


def _spawn_routes(catalog: BagelRouteCatalog, spawn_id: str, mode: str) -> list[BagelRoute]:
    """列出出生点在本模式下开启的路线：跑刀是跑刀路线，开房卡是组合路线，拉力模式两者都列。"""
    routes: list[BagelRoute] = []
    if mode != MODE_KEYCARD:
        ref = catalog.active_ref(spawn_id)
        route = catalog.route(ref) if ref is not None else None
        if route is not None and catalog.selection_problem(spawn_id) is None:
            routes.append(route)
    if mode == MODE_RUN:
        return routes
    for room_id, selection in catalog.keycard.items():
        if selection.entries.get(spawn_id) is None:
            continue
        try:
            combined = catalog.keycard_route(room_id, spawn_id)
        except BagelRouteConfigError as error:
            log.warning('路线汇总跳过无效的开房卡选择：%s', error)
            continue
        if combined is not None:
            routes.append(combined)
    return routes


def _capacity_text(records: list[BagelRouteRecord]) -> str:
    """组头的安全箱格数：「 · 安全箱 9 格」，混有不同格数时写范围；都没识别到时为空。"""
    values = sorted({record.safe_capacity for record in records if record.safe_capacity is not None})
    if not values:
        return ''
    text = str(values[0]) if len(values) == 1 else f'{values[0]}–{values[-1]}'
    return f' · 安全箱 {text} 格'


def failure_category(record: BagelRouteRecord) -> str:
    """失败局的分类：阵亡看失败状态，其余按执行器停下时的点类型归类。

    分类只在汇总时按记录的原始字段算，以后调整分法不需要改记录格式。
    """
    if record.fail_status == BagelOperation.STATUS_DEFEATED:
        return '阵亡'
    if record.fail_point is None:
        return '出生识别'
    kind = record.fail_kind
    if kind is None:
        return '路线后'
    if kind in CONTAINER_KINDS:
        return '开箱'
    if kind == ELEVATOR:
        return '电梯'
    if kind == KEYCARD_DOOR:
        return '刷卡'
    return '导航'


def _failure_text(rows: list[BagelRouteRecord]) -> str:
    """写成「（导航 1、阵亡 1）」；没有失败局时为空。"""
    counts: dict[str, int] = {}
    for record in rows:
        if record.outcome == OUTCOME_FAILED:
            category = failure_category(record)
            counts[category] = counts.get(category, 0) + 1
    if not counts:
        return ''
    ordered = sorted(counts.items(), key=lambda pair: FAILURE_CATEGORIES.index(pair[0]))
    return '（' + '、'.join(f'{name} {count}' for name, count in ordered) + '）'


def _restart_text(rows: list[BagelRouteRecord]) -> str:
    """直接重开的局数和平均用时。"""
    if not rows:
        return '暂无记录'
    return f'{len(rows)} 局 · 用时 {format_duration(_mean([record.seconds for record in rows]))}'


def _route_text(
    rows: list[BagelRouteRecord], restart_seconds: float | None, global_hourly: float | None,
) -> str:
    """一条路线的局数、成功率、每局收益、用时、额外每小时收益和结论。

    成功率按全部局算；收益和用时只用收益已读到的局，没读到的局另外标出。
    """
    known = [record for record in rows if record.income is not None]
    success = sum(1 for record in rows if record.outcome == OUTCOME_SUCCESS)
    parts = [f'{len(rows)} 局', f'成功率 {success / len(rows):.0%}{_failure_text(rows)}']
    extra: float | None = None
    if known:
        income = _mean([float(record.income or 0) for record in known])
        seconds = _mean([record.seconds for record in known])
        extra = extra_hourly(income, seconds, restart_seconds)
        parts += [
            f'每局 {format_value(round(income))}',
            f'用时 {format_duration(seconds)}',
            f'额外每小时 {"无法计算" if extra is None else format_value(round(extra))}',
        ]
    if len(known) < MIN_ROUNDS:
        conclusion = CONCLUSION_FEW
    elif extra is None or global_hourly is None:
        conclusion = CONCLUSION_UNKNOWN
    else:
        conclusion = CONCLUSION_KEEP if extra > global_hourly else CONCLUSION_DISABLE
    unknown = len(rows) - len(known)
    note = f'（{unknown} 局未读到）' if unknown else ''
    return ' · '.join(parts) + f' · {conclusion}{note}'
