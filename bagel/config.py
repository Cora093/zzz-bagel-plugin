from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from one_dragon.base.config.config_item import ConfigItem
from one_dragon.base.operation.application.application_config import ApplicationConfig
from one_dragon.utils.log_utils import log

from .const import APP_ID
from .defs import (
    CLEAN_MODE_CUSTOM,
    CLEAN_MODE_DEFAULT,
    CLEAN_OTHER_TYPES,
    CLEAN_QUALITIES,
    CLEAN_TYPES,
    DEFAULT_CLEAN_FILTER_GROUPS,
    DEFAULT_DIFFICULTY,
    DEFAULT_LOW_PRIORITY_ITEMS,
    DEFAULT_MODE,
    DEFAULT_RALLY_MAP_MODES,
    DEFAULT_SELL_ITEMS,
    DEFAULT_SELL_MODE,
    DIFFICULTIES,
    DIFFICULTY_HARD,
    DIFFICULTY_HAZARD,
    DIFFICULTY_NORMAL,
    ITEM_QUALITIES,
    KEYCARD_BUY_LIMIT_DEFAULT,
    KEYCARD_BUY_LIMIT_MAX,
    KEYCARD_DIFFICULTY,
    KEYCARD_KEEP_TYPES,
    LOW_PRIORITY_BLUEPRINT,
    LOW_PRIORITY_QUALITIES,
    LOW_PRIORITY_TYPES,
    MAP_BLACKWATER,
    MAP_RALLY,
    MAPS,
    MAX_RUN_HOURS,
    MIN_RUN_HOURS,
    MODE_DEFAULT_MAPS,
    MODE_KEYCARD,
    MODE_RALLY,
    MODE_RUN,
    MODES,
    RALLY_ACTION_KEYCARD,
    RALLY_ACTION_RUN,
    RALLY_ACTIONS,
    RALLY_DIFFICULTY,
    SELL_MODE_SAFE,
    SELL_MODE_WAREHOUSE,
    SELL_MODES,
    SELL_TYPES,
    STOP_MODE_CLOCK,
    STOP_MODE_DURATION,
    STOP_MODE_OFF,
    STOP_MODES,
)
from .radar.settings import (
    DEFAULT_BIG_MAP_ENABLED,
    DEFAULT_FOOTPRINT_ENABLED,
    DEFAULT_HIDE_FROM_CAPTURE,
    DEFAULT_RADAR_OPACITY,
    RADAR_OPACITY_MAX,
    RADAR_OPACITY_MIN,
    RadarSettings,
    clamp_radar_int,
    normalize_radar_kinds,
)
from .time_limit import format_clock, parse_clock

STRATEGY_DEFAULTS: dict[str, object] = {
    'max_consecutive_failures': 5,
    'blueprint_priority': True,
    'low_priority_items': {},
    'low_priority_mode': CLEAN_MODE_DEFAULT,
    'skip_low_yield': False,
    'auto_clean_warehouse': True,
    'read_red_names': False,
    'sell_mode': DEFAULT_SELL_MODE,
    'sell_interval': 5,
    'clean_mode': CLEAN_MODE_DEFAULT,
    'auto_craft_disk': False,
}
"""折叠在设置页策略分组里的设置的默认值；键同时是配置键和 ``BagelConfig`` 的属性名。

设置页据此在分组标题行标「已修改」。读取时缺项也按这里的值。
"""


@dataclass(frozen=True)
class BagelCleanStep:
    """一次出售：类型和品质同时命中才卖。"""

    types: tuple[str, ...]
    qualities: tuple[str, ...]


def scope_groups(steps: list[BagelCleanStep]) -> list[BagelCleanStep]:
    """合并已填完整步骤的范围，不产生跨步骤的额外类型与品质组合。"""
    groups: dict[tuple[str, ...], list[str]] = {}
    for item_type in CLEAN_TYPES:
        qualities = tuple(
            quality
            for quality in ITEM_QUALITIES.get(item_type, CLEAN_QUALITIES)
            if any(
                item_type in step.types and quality in step.qualities for step in steps
            )
        )
        if qualities:
            groups.setdefault(qualities, []).append(item_type)
    return [
        BagelCleanStep(tuple(types), qualities) for qualities, types in groups.items()
    ]


def sell_items_from_steps(steps: list[BagelCleanStep]) -> dict[str, tuple[str, ...]]:
    """把仓库「其他」拆成独立类型，每种物品只保留支持的品质。"""
    result: dict[str, tuple[str, ...]] = {}
    for item_type in SELL_TYPES:
        warehouse_type = '其他' if item_type in CLEAN_OTHER_TYPES else item_type
        qualities = tuple(
            quality
            for quality in ITEM_QUALITIES[item_type]
            if any(warehouse_type in step.types and quality in step.qualities for step in steps)
        )
        if qualities:
            result[item_type] = qualities
    return result


class EmptySaleScopeError(ValueError):
    """自定义出售范围内没有可选品质。"""


class BagelConfig(ApplicationConfig):
    """贝果运行上限、入箱和仓库清理设置；按账号、应用组隔离。"""

    def __init__(self, instance_idx: int, group_id: str) -> None:
        """加载当前账号和应用组的配置。"""
        super().__init__(APP_ID, instance_idx, group_id)
        self.radar_owner = (instance_idx, group_id)

    @property
    def mode(self) -> str:
        """运行模式：run 跑刀，keycard 开房卡，rally 拉力模式；默认跑刀，旧配置缺项也按跑刀。"""
        value = self.get('mode', DEFAULT_MODE)
        if value not in MODES:
            return DEFAULT_MODE
        return value

    @mode.setter
    def mode(self, value: str) -> None:
        """保存运行模式。"""
        if value not in MODES:
            raise ValueError(f'mode 只能是 {"、".join(MODES)}')
        self.update('mode', value)

    @property
    def is_keycard(self) -> bool:
        """当前是否为开房卡模式。"""
        return self.mode == MODE_KEYCARD

    @property
    def is_rally(self) -> bool:
        """当前是否为拉力模式。"""
        return self.mode == MODE_RALLY

    @property
    def rally_map_modes(self) -> dict[str, tuple[str, ...]]:
        """拉力模式每张地图的执行策略：含 ``run``／``keycard``，空元组表示跳过。"""
        raw = self.get('rally_map_modes', None)
        if raw is None:
            return {map_id: DEFAULT_RALLY_MAP_MODES[map_id] for map_id in MAPS}
        if type(raw) is not dict:
            return dict.fromkeys(MAPS, ())
        result: dict[str, tuple[str, ...]] = {}
        for map_id in MAPS:
            actions = raw.get(map_id, ())
            if type(actions) in (list, tuple):
                result[map_id] = tuple(action for action in RALLY_ACTIONS if action in actions)
            else:
                result[map_id] = ()
        return result

    @rally_map_modes.setter
    def rally_map_modes(self, value: dict[str, tuple[str, ...] | list[str]]) -> None:
        """保存拉力模式各图策略；允许每图同时开启跑刀与开房卡，空列表表示跳过。"""
        _check_rally_map_modes(value)
        self.update('rally_map_modes', {
            map_id: [action for action in RALLY_ACTIONS if action in value.get(map_id, ())]
            for map_id in MAPS
        })

    @property
    def rally_run_maps(self) -> tuple[str, ...]:
        """拉力模式下启用了跑刀的地图。"""
        modes = self.rally_map_modes
        return tuple(map_id for map_id in MAPS if RALLY_ACTION_RUN in modes[map_id])

    @property
    def rally_keycard_maps(self) -> tuple[str, ...]:
        """拉力模式下启用了开房卡的地图。"""
        modes = self.rally_map_modes
        return tuple(map_id for map_id in MAPS if RALLY_ACTION_KEYCARD in modes[map_id])

    @property
    def uses_keycard(self) -> bool:
        """当前配置是否会用到开房卡（开房卡模式，或拉力模式中至少一张图启用了开房卡）。"""
        return self.is_keycard or (self.is_rally and bool(self.rally_keycard_maps))

    @property
    def entry_map_name(self) -> str:
        """选图页要点击并核对的入口名称：拉力模式为「拉力调查模式」，其余为所选地图。"""
        return MAP_RALLY if self.is_rally else self.map_name

    @property
    def map_name(self) -> str:
        """进入的地图。缺项或不认识时按模式取默认地图，旧配置的跑刀仍是雅努斯幻境。

        跑刀可选全部地图；开房卡要与所选房间同一张图，由启动检查对照房间清单确认。
        """
        value = self.get('map', None)
        if value not in MAPS:
            return MODE_DEFAULT_MAPS[self.mode]
        return value

    @map_name.setter
    def map_name(self, value: str) -> None:
        """保存地图。"""
        if value not in MAPS:
            raise ValueError(f'map 只能是 {"、".join(MAPS)}')
        self.update('map', value)

    def stored_mode_map_problem(self) -> str | None:
        """检查存下的 ``mode`` 与 ``map`` 原值；缺项按默认，不算问题。

        读取属性时不认识的值会按默认处理，界面据此显示；启动校验看原值，免得拼错的配置静默按默认运行。

        Returns:
            有不认识的值时返回原因，否则返回 None。
        """
        mode = self.get('mode', DEFAULT_MODE)
        if mode not in MODES:
            return f'mode「{mode}」无法识别，只能是 {"、".join(MODES)}'
        map_name = self.get('map', None)
        if map_name is not None and map_name not in MAPS:
            return f'map「{map_name}」无法识别，只能是 {"、".join(MAPS)}'
        return None

    @property
    def keycard_rooms(self) -> list[str]:
        """开房卡模式的目标房间标识，对应 ``keycard_rooms.yml`` 的 ``id``；顺序不影响运行。

        没有 ``keycard_rooms`` 时沿用旧的单房间 ``keycard_room``。非文本、空串和重复项跳过；未选为空列表。
        """
        value = self.get('keycard_rooms', None)
        if value is None:
            old = self.get('keycard_room', '')
            return [old] if type(old) is str and old else []
        if type(value) is not list:
            return []
        rooms: list[str] = []
        for item in value:
            if type(item) is str and item and item not in rooms:
                rooms.append(item)
        return rooms

    @keycard_rooms.setter
    def keycard_rooms(self, value: list[str]) -> None:
        """保存目标房间，并删除旧的单房间字段；是否已登记由启动检查对照房间清单确认。"""
        if type(value) is not list or any(type(item) is not str or not item for item in value):
            raise ValueError('keycard_rooms 必须是房间标识列表')
        if len(set(value)) != len(value):
            raise ValueError('keycard_rooms 不能重复')
        if isinstance(self.data, dict):
            self.data.pop('keycard_room', None)
        self.update('keycard_rooms', list(value))

    @property
    def keycard_reserve(self) -> int:
        """开房卡每个房间保留的张数：这些卡留着不用，卡包里本房间的卡不多于这个数就不再去；0 表示用到没卡为止。"""
        value = self.get('keycard_reserve', 0)
        return value if type(value) is int and 0 <= value <= 999 else 0

    @keycard_reserve.setter
    def keycard_reserve(self, value: int) -> None:
        """保存保留张数。"""
        if type(value) is not int or not 0 <= value <= 999:
            raise ValueError('keycard_reserve 必须是 0 至 999 的整数')
        self.update('keycard_reserve', value)

    @property
    def auto_buy_keycard(self) -> bool:
        """开房卡模式：某个房间的可用卡（多于保留张数的部分）用完时是否自动去商店买；关闭时用完就不再去该房间。"""
        value = self.get('auto_buy_keycard', False)
        return value if type(value) is bool else False

    @auto_buy_keycard.setter
    def auto_buy_keycard(self, value: bool) -> None:
        """保存是否自动购买房卡。"""
        if type(value) is not bool:
            raise ValueError('auto_buy_keycard 必须是布尔值')
        self.update('auto_buy_keycard', value)

    @property
    def buy_keycard_limit(self) -> int:
        """自动买卡时本次任务最多买的总张数；买够后不再买。旧配置的 ``buy_keycard_count`` 含义不同，不沿用。"""
        value = self.get('buy_keycard_limit', KEYCARD_BUY_LIMIT_DEFAULT)
        return value if type(value) is int and 1 <= value <= KEYCARD_BUY_LIMIT_MAX else KEYCARD_BUY_LIMIT_DEFAULT

    @buy_keycard_limit.setter
    def buy_keycard_limit(self, value: int) -> None:
        """保存本次最多买的张数。"""
        if type(value) is not int or not 1 <= value <= KEYCARD_BUY_LIMIT_MAX:
            raise ValueError(f'buy_keycard_limit 必须是 1 至 {KEYCARD_BUY_LIMIT_MAX} 的整数')
        self.update('buy_keycard_limit', value)

    @property
    def run_difficulty(self) -> str:
        """本次实际进入的难度：开房卡与拉力模式固定高危，跑刀按 ``difficulty``。"""
        if self.is_rally:
            return RALLY_DIFFICULTY
        return KEYCARD_DIFFICULTY if self.is_keycard else self.difficulty

    @property
    def map_difficulties(self) -> tuple[str, ...]:
        """当前地图支持的跑刀难度。"""
        if self.map_name == MAP_BLACKWATER:
            return (DIFFICULTY_HARD, DIFFICULTY_HAZARD)
        return DIFFICULTIES

    @property
    def difficulty(self) -> str:
        """跑刀的挑战难度：高危、困难、常规；默认高危。开房卡模式不读这一项。"""
        value = self.get('difficulty', DEFAULT_DIFFICULTY)
        if value not in self.map_difficulties:
            return DEFAULT_DIFFICULTY
        return value

    @difficulty.setter
    def difficulty(self, value: str) -> None:
        """保存挑战难度。"""
        if value not in self.map_difficulties:
            raise ValueError(f'{self.map_name}难度只能是 {"、".join(self.map_difficulties)}')
        self.update('difficulty', value)

    @property
    def max_success_rounds(self) -> int:
        """成功多少局后结束；0 不限制成功局数。启用时间结束条件时这一项不参与判定。"""
        return self.get('max_success_rounds', 1)

    @max_success_rounds.setter
    def max_success_rounds(self, value: int) -> None:
        """保存成功局数上限。"""
        self.check_success_rounds(value)
        self.update('max_success_rounds', value)

    @staticmethod
    def check_success_rounds(value: object) -> None:
        """设置页加载、保存和正式启动使用同一局数范围。"""
        if type(value) is not int or not 0 <= value <= 1000:
            raise ValueError('max_success_rounds 必须是 0 至 1000 的整数')

    @property
    def stop_mode(self) -> str:
        """时间结束条件：``''`` 不启用、``clock`` 指定时刻、``duration`` 运行时长；缺项按不启用。

        两种条件互斥，单一取值就是唯一真源；两张卡都关时存 ``''``，旧配置缺项行为完全不变。
        """
        return self._text_mode('stop_mode', STOP_MODE_OFF)

    @stop_mode.setter
    def stop_mode(self, value: str) -> None:
        """保存时间结束条件，打开一张卡自动关另一张也走这里。"""
        if value not in STOP_MODES:
            raise ValueError(f'stop_mode 只能是不启用、{"、".join(STOP_MODES[1:])}')
        self.update('stop_mode', value)

    @property
    def stop_at_time(self) -> str:
        """指定时刻模式的 ``HH:mm``；不启用时也保存，方便切回卡片时恢复上次输入。"""
        return self._text_mode('stop_at_time', '')

    @stop_at_time.setter
    def stop_at_time(self, value: str) -> None:
        """只接受 ``HH:mm``，写入前归一化成两位时刻。"""
        clock = parse_clock(value)
        if clock is None:
            raise ValueError('stop_at_time 必须是 HH:mm')
        self.update('stop_at_time', format_clock(*clock))

    @property
    def max_run_hours(self) -> float:
        """运行时长模式的小时数；0 表示还没填过，启用时页面填 ``DEFAULT_MAX_RUN_HOURS``。"""
        value = self.get('max_run_hours', 0.0)
        if type(value) is bool or type(value) not in (int, float):
            raise ValueError('max_run_hours 必须是数字')
        return float(value)

    @max_run_hours.setter
    def max_run_hours(self, value: float) -> None:
        """保存运行时长，精确到分钟对应的两位小数。"""
        if type(value) is bool or not MIN_RUN_HOURS <= value <= MAX_RUN_HOURS:
            raise ValueError(f'max_run_hours 必须是 {MIN_RUN_HOURS:g} 至 {MAX_RUN_HOURS:g} 小时')
        self.update('max_run_hours', round(float(value), 2))

    @property
    def max_consecutive_failures(self) -> int:
        """连续失败达到多少局时停止，不分路线和出生点；成功后清零。"""
        return self.get('max_consecutive_failures', STRATEGY_DEFAULTS['max_consecutive_failures'])

    @max_consecutive_failures.setter
    def max_consecutive_failures(self, value: int) -> None:
        """保存连续失败上限，1 表示首次失败结算后停止。"""
        if type(value) is not int or not 1 <= value <= 10:
            raise ValueError('max_consecutive_failures 必须是 1 至 10 的整数')
        self.update('max_consecutive_failures', value)

    @property
    def blueprint_priority(self) -> bool:
        """蓝图是否优先于全部非蓝图入箱；旧配置缺项也开启。"""
        return self.get('blueprint_priority', STRATEGY_DEFAULTS['blueprint_priority'])

    @blueprint_priority.setter
    def blueprint_priority(self, value: bool) -> None:
        """保存蓝图优先开关，不影响仓库出售。"""
        if type(value) is not bool:
            raise ValueError('blueprint_priority 必须是布尔值')
        self.update('blueprint_priority', value)

    @property
    def low_priority_items(self) -> dict[str, tuple[str, ...]]:
        """低优先级物品：类型 -> 选中的品质，按 C B A S Z 排序；缺项为空，即全部按优先级入箱。

        旧配置存的是品质上限（单个字母），读取时展开成该档及以下各档。
        手改成非对象时原样返回，启动校验会拦下。
        """
        value = self.get('low_priority_items', {})
        if type(value) is not dict:
            return value
        return {name: _low_priority_qualities(name, raw) for name, raw in value.items()}

    @low_priority_items.setter
    def low_priority_items(self, value: dict[str, tuple[str, ...]]) -> None:
        """保存低优先级物品；只接受已知类型和品质，品质为空的类型不保存。"""
        _check_low_priority_items(value)
        items = {}
        for name, qualities in value.items():
            valid = [quality for quality in ITEM_QUALITIES[name] if quality in qualities]
            if valid:
                items[name] = valid
        self.update('low_priority_items', items)

    @property
    def low_priority_mode(self) -> str:
        """低优先级物品方案：default 按 ``DEFAULT_LOW_PRIORITY_ITEMS``，custom 按 ``low_priority_items``。

        取值与出售方案相同。旧配置缺这一项时，名单非空按 custom，已设的名单继续生效；
        切回 default 不清空名单，再切回 custom 时恢复。
        """
        value = self.get('low_priority_mode', None)
        if value is None:
            stored = self.get('low_priority_items', {})
            return CLEAN_MODE_CUSTOM if type(stored) is dict and stored else CLEAN_MODE_DEFAULT
        return value

    @low_priority_mode.setter
    def low_priority_mode(self, value: str) -> None:
        """只接受默认或自定义。"""
        if value not in (CLEAN_MODE_DEFAULT, CLEAN_MODE_CUSTOM):
            raise ValueError('low_priority_mode 只能是 default 或 custom')
        self.update('low_priority_mode', value)

    @property
    def active_low_priority_items(self) -> dict[str, tuple[str, ...]]:
        """运行时实际使用的低优先级物品范围：默认方案为 ``DEFAULT_LOW_PRIORITY_ITEMS``，自定义方案为 ``low_priority_items``。

        蓝图优先开启时去掉蓝图，蓝图始终按最高优先级入箱。
        """
        if self.low_priority_mode == CLEAN_MODE_CUSTOM:
            items = self.low_priority_items
        else:
            items = dict(DEFAULT_LOW_PRIORITY_ITEMS)
        if self.blueprint_priority is True:
            items.pop(LOW_PRIORITY_BLUEPRINT, None)
        return items

    @property
    def skip_low_yield(self) -> bool:
        """是否跳过低出货容器：机械保险箱和数据机箱不超过 3 格、其余任意容器不超过 1 格；缺项关闭。"""
        return self.get('skip_low_yield', STRATEGY_DEFAULTS['skip_low_yield'])

    @skip_low_yield.setter
    def skip_low_yield(self, value: bool) -> None:
        """保存低出货跳过开关。"""
        if type(value) is not bool:
            raise ValueError('skip_low_yield 必须是布尔值')
        self.update('skip_low_yield', value)

    @property
    def auto_clean_warehouse(self) -> bool:
        """是否按当前出售方案清理仓库。"""
        return self.get('auto_clean_warehouse', STRATEGY_DEFAULTS['auto_clean_warehouse'])

    @auto_clean_warehouse.setter
    def auto_clean_warehouse(self, value: bool) -> None:
        """保存仓库清理开关。"""
        if type(value) is not bool:
            raise ValueError('auto_clean_warehouse 必须是布尔值')
        self.update('auto_clean_warehouse', value)

    @property
    def read_red_names(self) -> bool:
        """是否在入仓前读取红色贵重物品名称，缺项关闭。"""
        return self.get('read_red_names', STRATEGY_DEFAULTS['read_red_names'])

    @read_red_names.setter
    def read_red_names(self, value: bool) -> None:
        """保存红色贵重物品名称读取开关。"""
        if type(value) is not bool:
            raise ValueError('read_red_names 必须是布尔值')
        self.update('read_red_names', value)

    @property
    def watched_red_names(self) -> list[str]:
        """按名称表顺序读取关注项。空列表不影响原有红色物品读名。"""
        value = self.get('watched_red_names', [])
        if not isinstance(value, list) or not value:
            return []
        from .red_valuables import load_red_valuable_names

        names = load_red_valuable_names()
        chosen = {name for name in value if isinstance(name, str)}
        return [name for name in names if name in chosen]

    @watched_red_names.setter
    def watched_red_names(self, value: list[str]) -> None:
        """只保存可识别的 Z 级贵重物品，不改读名开关。"""
        from .red_valuables import load_red_valuable_names

        names = load_red_valuable_names()
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError('watched_red_names 必须是物品名称列表')
        self._set_names_checked(value, names, '关注物品')
        self.update('watched_red_names', [name for name in names if name in value])

    @property
    def sell_mode(self) -> str:
        """出售模式：safe 仅卖本局安全箱物品和撤离奖励，warehouse 保留旧版批量出售。"""
        return self._text_mode('sell_mode', str(STRATEGY_DEFAULTS['sell_mode']))

    @sell_mode.setter
    def sell_mode(self, value: str) -> None:
        """保存出售模式。"""
        if value not in SELL_MODES:
            raise ValueError(f'sell_mode 只能是 {" 或 ".join(SELL_MODES)}')
        self.update('sell_mode', value)

    @property
    def is_warehouse_sell(self) -> bool:
        """当前是否使用「批量出售」。"""
        return self.sell_mode == SELL_MODE_WAREHOUSE

    @property
    def sell_interval(self) -> int:
        """批量出售模式：每入仓多少次批量出售一次；仅 sell_mode == warehouse 时生效。"""
        return self.get('sell_interval', STRATEGY_DEFAULTS['sell_interval'])

    @sell_interval.setter
    def sell_interval(self, value: int) -> None:
        """保存出售间隔，至少 1 局。"""
        if type(value) is not int or value < 1 or value > 999:
            raise ValueError('sell_interval 必须是 1 至 999 的整数')
        self.update('sell_interval', value)

    @property
    def auto_craft_disk(self) -> bool:
        """自动管理迷宫存盘沿用原合成开关，旧配置缺项默认关闭。"""
        return self.get('auto_craft_disk', STRATEGY_DEFAULTS['auto_craft_disk'])

    @auto_craft_disk.setter
    def auto_craft_disk(self, value: bool) -> None:
        """保存自动管理迷宫存盘开关。"""
        if type(value) is not bool:
            raise ValueError('auto_craft_disk 必须是布尔值')
        self.update('auto_craft_disk', value)

    @property
    def clean_mode(self) -> str:
        """default 用当前出售模式的默认范围；custom 按当前模式的自定义范围出售。"""
        return self._text_mode('clean_mode', str(STRATEGY_DEFAULTS['clean_mode']))

    @clean_mode.setter
    def clean_mode(self, value: str) -> None:
        """只接受默认或自定义。"""
        if value not in (CLEAN_MODE_DEFAULT, CLEAN_MODE_CUSTOM):
            raise ValueError('clean_mode 只能是 default 或 custom')
        self.update('clean_mode', value)

    @property
    def sell_items(self) -> dict[str, tuple[str, ...]]:
        """自定义出售范围：类型 -> 选中的品质，按 C B A S Z 排序；只卖本局带出物品。

        未保存 ``sell_items`` 时沿用旧 ``clean_steps`` 中各类型已选的品质。
        手改成非对象时原样返回，启动校验会拦下。
        """
        raw = self.get('sell_items', None)
        if raw is None:
            try:
                return sell_items_from_steps(self.clean_steps)
            except ValueError:
                return {}
        if type(raw) is not dict:
            return raw
        return {name: _item_qualities(name, raw_q) for name, raw_q in raw.items()}

    @sell_items.setter
    def sell_items(self, value: dict[str, tuple[str, ...]]) -> None:
        """按类型校验并保存本局出售范围，品质为空的类型不保存。"""
        _check_sell_items(value)
        self.update('sell_items', {
            name: [quality for quality in ITEM_QUALITIES[name] if quality in qualities]
            for name, qualities in value.items() if qualities
        })

    @property
    def active_sell_items(self) -> dict[str, tuple[str, ...]]:
        """运行时实际使用的本局出售范围：默认方案为 ``DEFAULT_SELL_ITEMS``，自定义方案为 ``sell_items``。

        用到开房卡的模式去掉 ``KEYCARD_KEEP_TYPES``（门禁卡），防止卖掉要用的卡。
        """
        if self.clean_mode == CLEAN_MODE_CUSTOM:
            raw = self.sell_items
            items = dict(raw) if type(raw) is dict else {}
        else:
            items = dict(DEFAULT_SELL_ITEMS)
        if self.uses_keycard:
            for name in KEYCARD_KEEP_TYPES:
                items.pop(name, None)
        return items

    @property
    def clean_steps(self) -> list[BagelCleanStep]:
        """自定义时按列表顺序各出售一次。没有配置就是还没有步骤。"""
        raw = self.get('clean_steps', [])
        if type(raw) is not list:
            raise ValueError('clean_steps 必须是列表')
        return [self._parse_step(item) for item in raw]

    @clean_steps.setter
    def clean_steps(self, value: list[BagelCleanStep]) -> None:
        """保存出售步骤。"""
        if type(value) is not list:
            raise ValueError('clean_steps 必须是列表')
        self.update('clean_steps', [self._step_dict(step) for step in value])

    def clean_filter_groups(self) -> tuple[tuple[str, ...], ...]:
        """每步快速选择要点中的区域名，默认与自定义都保留步骤边界。

        用到门禁卡的模式去掉 ``KEYCARD_KEEP_TYPES`` 里的类型；去掉后一步不剩任何类型时整步跳过，
        不能只留品质，否则会卖掉该品质的全部类型。
        """
        if self.clean_mode != CLEAN_MODE_CUSTOM:
            return DEFAULT_CLEAN_FILTER_GROUPS
        # 按原顺序逐步过滤，混合步骤中的门禁卡只保留实际存在的品质。
        steps = [group for step in self.clean_steps for group in scope_groups([step])]
        if self.uses_keycard:
            steps = [
                BagelCleanStep(tuple(name for name in step.types if name not in KEYCARD_KEEP_TYPES), step.qualities)
                for step in steps
                if any(name not in KEYCARD_KEEP_TYPES for name in step.types)
            ]
        return tuple(
            tuple(f'筛选-{name}' for name in (*step.types, *step.qualities))
            for step in steps
        )

    def keycard_skipped_steps(self) -> list[int]:
        """用到门禁卡的模式下因只含门禁卡而整步跳过的自定义步骤序号（从 1 起）。"""
        if not self.uses_keycard or self.clean_mode != CLEAN_MODE_CUSTOM:
            return []
        return [
            index for index, step in enumerate(self.clean_steps, start=1)
            if all(name in KEYCARD_KEEP_TYPES for name in step.types) and scope_groups([step])
        ]

    def _parse_step(self, value: object) -> BagelCleanStep:
        """读取一步；名单外或重复的名字留给启动校验拒绝。"""
        if type(value) is not dict:
            raise ValueError('清理步骤必须是对象')
        return BagelCleanStep(tuple(self._stored_names(value.get('types'))), tuple(self._stored_names(value.get('qualities'))))

    def _step_dict(self, step: BagelCleanStep) -> dict[str, list[str]]:
        """写入前校验类型和品质。"""
        types = list(step.types)
        qualities = list(step.qualities)
        self._set_names_checked(types, CLEAN_TYPES, '清理类型')
        self._set_names_checked(qualities, CLEAN_QUALITIES, '清理品质')
        return {'types': types, 'qualities': qualities}

    def _stored_names(self, value: object) -> list[str]:
        """读取一步里的名字列表。"""
        if type(value) is not list or any(type(item) is not str for item in value):
            raise ValueError('清理步骤的类型和品质必须是字符串列表')
        return list(value)

    def _text_mode(self, name: str, default: str) -> str:
        """读取文本配置；手改成非文本时交给启动校验拒绝。"""
        value = self.get(name, default)
        if type(value) is not str:
            raise ValueError(f'{name} 必须是文本')
        return value

    def _set_names_checked(self, value: list[str], allowed: tuple[str, ...], label: str) -> None:
        """拒绝非列表、重复和名单外的名字。"""
        if any(item not in allowed for item in value):
            raise ValueError(f'{label}只能从规定名单里选择')
        if len(set(value)) != len(value):
            raise ValueError(f'{label}不能重复')

    @property
    def radar_opacity(self) -> int:
        """宝箱雷达标注整体不透明度，百分比（20 至 100）。"""
        return clamp_radar_int(
            self.get('radar_opacity', DEFAULT_RADAR_OPACITY),
            DEFAULT_RADAR_OPACITY,
            RADAR_OPACITY_MIN,
            RADAR_OPACITY_MAX,
        )

    @radar_opacity.setter
    def radar_opacity(self, value: int) -> None:
        """保存宝箱雷达标注不透明度，越界或坏值自动钳位回合法范围。"""
        self.update(
            'radar_opacity',
            clamp_radar_int(value, DEFAULT_RADAR_OPACITY, RADAR_OPACITY_MIN, RADAR_OPACITY_MAX),
        )

    @property
    def radar_show_kinds(self) -> list[str]:
        """宝箱雷达显示的点位类型键列表，自动过滤未知类型并去重。"""
        return normalize_radar_kinds(self.get('radar_show_kinds', None))

    @radar_show_kinds.setter
    def radar_show_kinds(self, value: list[str]) -> None:
        """保存宝箱雷达显示的点位类型键列表。"""
        self.update('radar_show_kinds', normalize_radar_kinds(value))

    @property
    def radar_hide_from_capture(self) -> bool:
        """宝箱雷达浮层是否排除在截图之外；坏值回退默认值。"""
        value = self.get('radar_hide_from_capture', DEFAULT_HIDE_FROM_CAPTURE)
        return value if type(value) is bool else DEFAULT_HIDE_FROM_CAPTURE

    @radar_hide_from_capture.setter
    def radar_hide_from_capture(self, value: bool) -> None:
        """保存宝箱雷达防截屏开关。"""
        self.update('radar_hide_from_capture', bool(value))

    @property
    def radar_footprint_enabled(self) -> bool:
        """宝箱雷达是否记录足迹（走近过的点位自动变淡）；坏值回退默认值。"""
        value = self.get('radar_footprint_enabled', DEFAULT_FOOTPRINT_ENABLED)
        return value if type(value) is bool else DEFAULT_FOOTPRINT_ENABLED

    @radar_footprint_enabled.setter
    def radar_footprint_enabled(self, value: bool) -> None:
        """保存宝箱雷达足迹记录开关。"""
        self.update('radar_footprint_enabled', bool(value))

    @property
    def radar_big_map_enabled(self) -> bool:
        """宝箱雷达是否在局内大地图上叠加标注；坏值回退默认值。"""
        value = self.get('radar_big_map_enabled', DEFAULT_BIG_MAP_ENABLED)
        return value if type(value) is bool else DEFAULT_BIG_MAP_ENABLED

    @radar_big_map_enabled.setter
    def radar_big_map_enabled(self, value: bool) -> None:
        """保存宝箱雷达大地图叠加开关。"""
        self.update('radar_big_map_enabled', bool(value))

    def to_radar_settings(self) -> RadarSettings:
        """生成当前宝箱雷达设置的只读快照，供管理线程与浮层窗口使用。"""
        return RadarSettings(
            opacity=self.radar_opacity,
            kinds=frozenset(self.radar_show_kinds),
            hide_from_capture=self.radar_hide_from_capture,
            footprint_enabled=self.radar_footprint_enabled,
            big_map_enabled=self.radar_big_map_enabled,
        )

    def validate(self) -> None:
        """启动前校验配置。房间是否已登记、房间与地图是否一致、是否开启了路线由启动检查对照路线配置确认。"""
        problem = self.stored_mode_map_problem()
        if problem is not None:
            raise ValueError(f'{problem}；打开设置页会改回默认值，确认后再运行')
        if self.is_rally:
            stored_rally = self.get('rally_map_modes', None)
            if stored_rally is not None:
                _check_rally_map_modes(stored_rally)
            if not self.rally_run_maps and not self.rally_keycard_maps:
                raise ValueError('拉力模式至少要为一张地图开启跑刀或开房卡')
        if self.uses_keycard:
            stored = self.get('keycard_rooms', None)
            if stored is not None and (
                type(stored) is not list or any(type(item) is not str or not item for item in stored)
            ):
                raise ValueError('keycard_rooms 必须是房间标识列表')
            if stored is not None and len(set(stored)) != len(stored):
                raise ValueError('keycard_rooms 不能重复')
            if not self.keycard_rooms:
                raise ValueError('开房卡模式还没有选择房间' if self.is_keycard else '拉力模式开启了开房卡，但还没有选择房间')
        reserve = self.get('keycard_reserve', 0)
        if type(reserve) is not int or not 0 <= reserve <= 999:
            raise ValueError('keycard_reserve 必须是 0 至 999 的整数')
        if type(self.auto_buy_keycard) is not bool:
            raise ValueError('auto_buy_keycard 必须是布尔值')
        buy_limit = self.get('buy_keycard_limit', KEYCARD_BUY_LIMIT_DEFAULT)
        if type(buy_limit) is not int or not 1 <= buy_limit <= KEYCARD_BUY_LIMIT_MAX:
            raise ValueError(f'buy_keycard_limit 必须是 1 至 {KEYCARD_BUY_LIMIT_MAX} 的整数')
        if self.difficulty not in DIFFICULTIES:
            raise ValueError(f'difficulty 只能是 {"、".join(DIFFICULTIES)}')
        self.check_success_rounds(self.max_success_rounds)
        failures = self.max_consecutive_failures
        if type(failures) is not int or not 1 <= failures <= 10:
            raise ValueError('max_consecutive_failures 必须是 1 至 10 的整数')
        if type(self.blueprint_priority) is not bool:
            raise ValueError('blueprint_priority 必须是布尔值')
        _check_low_priority_items(self.get('low_priority_items', {}))
        if self.low_priority_mode not in (CLEAN_MODE_DEFAULT, CLEAN_MODE_CUSTOM):
            raise ValueError('low_priority_mode 只能是 default 或 custom')
        if type(self.skip_low_yield) is not bool:
            raise ValueError('skip_low_yield 必须是布尔值')
        if type(self.auto_clean_warehouse) is not bool:
            raise ValueError('auto_clean_warehouse 必须是布尔值')
        if type(self.read_red_names) is not bool:
            raise ValueError('read_red_names 必须是布尔值')
        raw_watched = self.get('watched_red_names', None)
        if raw_watched is not None:
            if not isinstance(raw_watched, list) or any(not isinstance(item, str) for item in raw_watched):
                log.warning('贝果配置：watched_red_names 不是字符串列表，已忽略无效项')
            else:
                from .red_valuables import load_red_valuable_names

                known = set(load_red_valuable_names())
                unknown = [item for item in raw_watched if item not in known]
                if unknown:
                    log.warning(
                        '贝果配置：watched_red_names 包含未收录的物品，已自动忽略：%s',
                        '、'.join(unknown[:5]),
                    )
        if type(self.auto_craft_disk) is not bool:
            raise ValueError('auto_craft_disk 必须是布尔值')
        if self.sell_mode not in SELL_MODES:
            raise ValueError(f'sell_mode 只能是 {" 或 ".join(SELL_MODES)}')
        if self.clean_mode not in (CLEAN_MODE_DEFAULT, CLEAN_MODE_CUSTOM):
            raise ValueError('clean_mode 只能是 default 或 custom')
        if self.is_warehouse_sell and (type(self.sell_interval) is not int or not 1 <= self.sell_interval <= 999):
            raise ValueError('sell_interval 必须是 1 至 999 的整数')
        self._validate_stop_condition()
        if self.auto_clean_warehouse and self.clean_mode == CLEAN_MODE_CUSTOM:
            self.validate_sale_scope(warehouse=self.is_warehouse_sell)

    def validate_sale_scope(self, *, warehouse: bool) -> None:
        """仅在从旧步骤推导本局范围时校验旧格式，独立保存后两个范围互不影响。"""
        if warehouse or (self.get('sell_items', None) is None and self.get('clean_steps', None) is not None):
            steps = self.clean_steps
            if not steps or any(not step.types or not step.qualities for step in steps):
                raise ValueError('自定义出售每一步都要同时选择类型和品质')
            for step in steps:
                self._step_dict(step)
            scope = scope_groups(steps) if warehouse else self.sell_items
            if not scope:
                raise EmptySaleScopeError('自定义出售还没选要卖的品质')
        else:
            _check_sell_items(self.get('sell_items', {}), allow_legacy_keycard=True)
            if not any(self.sell_items.values()):
                raise EmptySaleScopeError('自定义出售还没选要卖的品质')

    def _validate_stop_condition(self) -> None:
        """结束条件只校验当前选中的那一种；未选中模式下保留的输入不参与校验。"""
        mode = self.get('stop_mode', STOP_MODE_OFF)
        if type(mode) is not str or mode not in STOP_MODES:
            raise ValueError('stop_mode 只能是不启用、clock、duration')
        if mode == STOP_MODE_CLOCK:
            stored = self.get('stop_at_time', '')
            if type(stored) is not str or parse_clock(stored) is None:
                raise ValueError('指定时刻结束要填 HH:mm 的停止时刻，例如 22:00')
        elif mode == STOP_MODE_DURATION:
            stored = self.get('max_run_hours', 0.0)
            if (
                type(stored) is bool or type(stored) not in (int, float)
                or not MIN_RUN_HOURS <= stored <= MAX_RUN_HOURS
            ):
                raise ValueError(f'运行时长结束要填 {MIN_RUN_HOURS:g} 至 {MAX_RUN_HOURS:g} 小时')


class BagelMode(Enum):
    """运行模式。"""

    RUN = ConfigItem('跑刀', MODE_RUN, '按路线开箱，把物品带出来卖钱')
    KEYCARD = ConfigItem('开房卡', MODE_KEYCARD, '用仓库里的门禁卡开房间，适合补图鉴')
    RALLY = ConfigItem('拉力模式', MODE_RALLY, '三图随机入场，按各图配置跑刀或开房卡')


class BagelDifficulty(Enum):
    """挑战难度。"""

    HAZARD = ConfigItem('高危', DIFFICULTY_HAZARD)
    HARD = ConfigItem('困难', DIFFICULTY_HARD)
    NORMAL = ConfigItem('常规', DIFFICULTY_NORMAL)


class BagelSellMode(Enum):
    """自动出售方式：默认仅卖本局，同时保留旧版批量出售模式。"""

    SAFE = ConfigItem('仅卖本局', SELL_MODE_SAFE, '入仓前只卖本局安全箱物品和撤离奖励')
    WAREHOUSE = ConfigItem('批量出售', SELL_MODE_WAREHOUSE, '入仓后按间隔出售仓库中符合条件的物品')


class BagelCleanMode(Enum):
    """出售范围方案。"""

    DEFAULT = ConfigItem('默认', CLEAN_MODE_DEFAULT, '按当前出售方式的默认范围出售')
    CUSTOM = ConfigItem('自定义', CLEAN_MODE_CUSTOM, '按每种类型点选的品质出售')


def _check_rally_map_modes(value: object) -> None:
    """拉力模式各图配置必须是「已知地图 -> 已知执行方式列表」的对象。"""
    if type(value) is not dict:
        raise ValueError('rally_map_modes 必须是对象')
    for map_id, actions in value.items():
        if map_id not in MAPS:
            raise ValueError(f'拉力模式包含未知地图：{map_id}')
        if type(actions) not in (list, tuple) or any(action not in RALLY_ACTIONS for action in actions):
            raise ValueError(f'拉力模式 {map_id} 的策略只能包含 {"、".join(RALLY_ACTIONS)}')
        if len(set(actions)) != len(actions):
            raise ValueError(f'拉力模式 {map_id} 的策略不能重复')


def _check_low_priority_items(value: object) -> None:
    """低优先级物品配置必须是「已知类型 -> 已知品质列表」的对象；旧配置的单个品质上限也接受。"""
    if type(value) is not dict:
        raise ValueError('low_priority_items 必须是对象')
    for item_type, qualities in value.items():
        if item_type not in LOW_PRIORITY_TYPES:
            raise ValueError(f'低优先级物品类型不在可选范围：{item_type}')
        if type(qualities) is str:
            qualities = (qualities,)
        if type(qualities) not in (list, tuple) or any(quality not in LOW_PRIORITY_QUALITIES for quality in qualities):
            raise ValueError(f'低优先级物品品质不在可选范围：{qualities}')


def _low_priority_qualities(item_type: str, raw: object) -> tuple[str, ...]:
    """把一种类型存下的品质读成有序元组：旧配置的单个上限展开成该档及以下，列表按 C B A S Z 排序。

    不认识的值读成空，启动校验看原值会拦下。
    """
    if type(raw) is str:
        if raw not in LOW_PRIORITY_QUALITIES:
            return ()
        raw = LOW_PRIORITY_QUALITIES[:LOW_PRIORITY_QUALITIES.index(raw) + 1]
    return _item_qualities(item_type, raw)


def _check_sell_items(value: object, *, allow_legacy_keycard: bool = False) -> None:
    """出售范围配置必须是「已知类型 -> 已知品质列表」的对象。"""
    if type(value) is not dict:
        raise ValueError('sell_items 必须是对象')
    for item_type, qualities in value.items():
        if item_type not in SELL_TYPES:
            raise ValueError(f'出售物品类型不在可选范围：{item_type}')
        # 旧设置可能保存门禁卡 C/B/A。读取时只取有效交集，不因过时选项阻断其他有效类型。
        allowed = CLEAN_QUALITIES if allow_legacy_keycard and item_type == '门禁卡' else ITEM_QUALITIES[item_type]
        if type(qualities) not in (list, tuple) or any(quality not in allowed for quality in qualities):
            raise ValueError(f'{item_type}出售品质不在可选范围：{qualities}')


def _item_qualities(item_type: str, raw: object) -> tuple[str, ...]:
    """低优先级与本局出售都只读取该物品实际存在的品质，不把旧配置的低品质升档。"""
    if type(raw) in (list, tuple):
        return tuple(quality for quality in ITEM_QUALITIES.get(item_type, ()) if quality in raw)
    return ()
