"""贝果路线与出生点的存储：加载、写入保护与开启选择。
文件布局（前两项随插件分发，后两项写在插件数据目录）：

- ``assets/game_data/bagel/spawn_points.yml``：出生点清单。
- ``assets/game_data/bagel/routes/<标识>.sample.route.json``：默认路线，内容只读。
- ``plugin_data/<APP_ID>/routes/custom_<标识>.route.json``：自定义路线。
- ``assets/game_data/bagel/keycard_rooms.yml``：开房卡房间清单。
- ``plugin_data/<APP_ID>/route_settings.yml``：每个出生点当前开启的跑刀路线，
  以及每个房间当前开启的开房卡房间段和各出生点的入口段。

开启选择每个位置只存一个路线引用或 ``null``，天然保证同一位置最多开启一条。
路线文件不保存开关状态。界面、录制器和执行器都通过本模块读写，不自行拼路径。
"""

from __future__ import annotations

import json
import os
import uuid
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, field
from datetime import datetime
from functools import wraps
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Any

import yaml
from one_dragon.utils.log_utils import log

from ..defs import DIFFICULTIES, PLUGIN_DIR, get_plugin_data_dir
from .route_chains import (
    ChainDependencies,
    check_anchor,
    check_bindings,
    check_route,
    index_chains,
    join_chain,
    registered_layers,
    sync_endpoints,
    system_anchors,
    validate_graph,
)
from .route_model import (
    SEGMENT_ENTRY,
    SEGMENT_ROOM,
    SOURCE_CUSTOM,
    SOURCE_DEFAULT,
    BagelKeycardRoom,
    BagelKeycardTag,
    BagelRoute,
    BagelRoutePoint,
    BagelRouteRef,
    BagelSpawnPoint,
    check_entry_segment,
    check_room_segment,
    check_route_map,
    check_route_start,
    check_run_points,
    join_keycard_route,
    now_iso,
    validate_route_name,
)
from .route_schema import CUSTOM_ID_PATTERN, fields

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from zzz_od.context.zzz_context import ZContext

    from ..config import BagelConfig

SPAWN_FILE: tuple[str, ...] = ('assets', 'game_data', 'bagel', 'spawn_points.yml')
"""出生点清单相对插件目录的路径。"""

ROOM_FILE: tuple[str, ...] = ('assets', 'game_data', 'bagel', 'keycard_rooms.yml')
"""开房卡房间清单相对插件目录的路径。"""

SAMPLE_DIR: tuple[str, ...] = ('assets', 'game_data', 'bagel', 'routes')
"""默认路线目录相对插件目录的路径；默认路线随插件分发，不依赖工作目录。"""

SAMPLE_SUFFIX: str = '.sample.route.json'
"""默认路线文件后缀。"""

ROUTE_SUFFIX: str = '.route.json'
"""路线文件后缀；自定义路线只用这个后缀。"""

CUSTOM_PREFIX: str = 'custom_'
"""自定义路线标识前缀。"""


SETTINGS_VERSION: int = 1
"""开启选择配置的格式版本。"""

_store_lock = RLock()


def serialized(method):
    """同进程内的编辑器、配置页与导入共享读改写锁。"""

    @wraps(method)
    def locked(*args, **kwargs):
        with _store_lock:
            return method(*args, **kwargs)

    return locked


class BagelRouteConfigError(Exception):
    """路线配置无法使用：配置损坏、引用失效或写入被拒绝。"""


@dataclass
class BagelKeycardSelection:
    """一个房间的开房卡开启选择：一条房间段，加每个出生点一条入口段。"""

    room: BagelRouteRef | None = None
    """当前开启的房间段；None 表示该房间没有可用房间段。"""
    entries: dict[str, BagelRouteRef | None] = field(default_factory=dict)
    """出生点标识 → 当前开启的入口段；缺少记录按关闭处理。"""

    def to_json(self) -> dict[str, Any]:
        """写入配置的形式。"""
        return {
            'room': None if self.room is None else self.room.to_json(),
            'entries': {
                spawn_id: None if ref is None else ref.to_json()
                for spawn_id, ref in self.entries.items()
            },
        }

    @classmethod
    def from_json(cls, data: Any) -> BagelKeycardSelection:
        """从配置还原。

        Raises:
            ValueError: 结构不对或引用无效。
        """
        if not isinstance(data, dict):
            raise ValueError('房间开启选择不是映射')
        room = data.get('room')
        entries = data.get('entries', {})
        if not isinstance(entries, dict):
            raise ValueError('entries 不是映射')
        return cls(
            room=None if room is None else BagelRouteRef.from_json(room),
            entries={
                str(spawn_id): None if ref is None else BagelRouteRef.from_json(ref)
                for spawn_id, ref in entries.items()
            },
        )


@dataclass
class BagelRouteCatalog:
    """一次加载得到的全部出生点、房间、路线与开启选择。"""

    spawns: list[BagelSpawnPoint]
    routes: list[BagelRoute]
    active: dict[str, BagelRouteRef | None]
    """出生点标识 → 当前开启的跑刀路线引用；缺少记录按关闭处理。"""
    errors: list[str] = field(default_factory=list)
    """加载时跳过的损坏文件等问题，供界面提示。"""
    rooms: list[BagelKeycardRoom] = field(default_factory=list)
    """已登记的开房卡房间。"""
    keycard: dict[str, BagelKeycardSelection] = field(default_factory=dict)
    """房间标识 → 开房卡开启选择；缺少记录按全部关闭处理。"""

    anchors: dict = field(default_factory=dict)
    chains: list[dict] = field(default_factory=list)
    unavailable_chains: list[dict] = field(default_factory=list)
    chain_dependencies: dict[BagelRouteRef, ChainDependencies] = field(default_factory=dict)

    @property
    def chain_index(self) -> list[dict]:
        """含不可用链的只读冲突索引，保留磁盘原名。"""
        return [
            {'id': ref.route_id, 'name': deps.name}
            for ref, deps in self.chain_dependencies.items()
        ]

    @property
    def unresolved_dependencies(self) -> bool:
        return any(deps.unresolved for deps in self.chain_dependencies.values())

    @property
    def unavailable_segments(self) -> set[BagelRouteRef]:
        """缺失和损坏的段仍占用原标识，不能重用或覆盖。"""
        referenced = {item for deps in self.chain_dependencies.values() for item in deps.segments}
        return referenced - {route.ref for route in self.routes}

    def resolve(self, ref: BagelRouteRef) -> BagelRoute | None:
        if ref.kind == 'route':
            return next((item for item in self.routes if item.ref == ref), None)
        if ref.kind != 'chain':
            return None
        chain = next((c for c in self.chains if c['id'] == ref.route_id), None)
        return (
            join_chain(chain, self.routes)
            if chain and ref.source == SOURCE_CUSTOM
            else None
        )

    def all_routes(self) -> list[BagelRoute]:
        return [*self.routes, *(join_chain(chain, self.routes) for chain in self.chains)]

    def spawn(self, spawn_id: str) -> BagelSpawnPoint | None:
        """按标识找出生点。"""
        return next((item for item in self.spawns if item.spawn_id == spawn_id), None)

    def room(self, room_id: str) -> BagelKeycardRoom | None:
        """按标识找房间。"""
        return next((item for item in self.rooms if item.room_id == room_id), None)

    def route(self, ref: BagelRouteRef) -> BagelRoute | None:
        """运行入口和统计都使用展开后的路线。"""
        return self.resolve(ref)

    def active_ref(self, spawn_id: str) -> BagelRouteRef | None:
        """某个出生点当前开启的跑刀路线引用。"""
        return self.active.get(spawn_id)

    def keycard_selection(self, room_id: str) -> BagelKeycardSelection:
        """某个房间的开房卡开启选择；没有记录时返回空选择（不写回）。"""
        selection = self.keycard.get(room_id) or BagelKeycardSelection()
        # 旧启动检查需要房间段。完整链自带房间段，读取时投影，不额外写入开启项。
        if selection.room is None:
            for ref in selection.entries.values():
                if ref and ref.kind == 'chain':
                    route = self.resolve(ref)
                    if route and route.chain_room:
                        return BagelKeycardSelection(route.chain_room.ref, selection.entries)
        return selection

    def is_active(self, route: BagelRoute) -> bool:
        """路线是否处于开启状态。

        跑刀路线看出生点的开启选择；开房卡的段看所属房间的开启选择。
        """
        if route.chain_room:
            return self.keycard_selection(route.chain_room.keycard.room_id).entries.get(route.spawn_id) == route.ref
        if route.keycard is None:
            return self.active.get(route.spawn_id) == route.ref
        selection = self.keycard_selection(route.keycard.room_id)
        if route.keycard.segment == SEGMENT_ROOM:
            return selection.room == route.ref
        return selection.entries.get(route.spawn_id) == route.ref

    def segment_problem(self, route: BagelRoute) -> str | None:
        """检查一条开房卡段本身能否使用：房间已登记、首末点能接上。

        Returns:
            问题原因；不是开房卡段或没有问题时返回 None。
        """
        if route.keycard is None:
            return None
        room = self.room(route.keycard.room_id)
        if room is None:
            return f'「{route.name}」所属房间 {route.keycard.room_id} 未登记'
        if route.keycard.segment == SEGMENT_ROOM:
            problem = check_room_segment(route, room)
        else:
            spawn = self.spawn(route.spawn_id)
            if spawn is None:
                return f'「{route.name}」绑定的出生点 {route.spawn_id} 未登记'
            problem = check_route_start(route, spawn) or check_entry_segment(route, room)
        return None if problem is None else f'「{route.name}」{problem}'

    def binding(self, ref: BagelRouteRef) -> tuple[str | None, str | None]:
        """返回可执行引用的（房间、出生点）槽位。跑刀无房间，共用房间段无出生点。"""
        route = self.resolve(ref)
        if route is None:
            raise BagelRouteConfigError(f'路线不存在：{ref}')
        if route.keycard:
            problem = self.segment_problem(route)
            if problem:
                raise BagelRouteConfigError(problem)
            return route.keycard.room_id, route.spawn_id or None
        spawn = self.spawn(route.spawn_id)
        if not spawn or route.role != 'standalone':
            raise BagelRouteConfigError(f'「{route.name}」缺少可用出生点')
        problem = check_route_start(route, spawn) or check_run_points(route)
        if problem:
            raise BagelRouteConfigError(f'「{route.name}」无法开启：{problem}')
        if route.mode == 'run':
            return None, route.spawn_id
        if not route.chain_room:
            raise BagelRouteConfigError('开房卡流程链缺少房间段')
        return route.chain_room.keycard.room_id, route.spawn_id

    def keycard_problem(self, room_id: str) -> str | None:
        """检查某个房间的开房卡开启选择能否执行。

        Returns:
            选择无效时的原因；全部关闭或有效时返回 None。
        """
        room = self.room(room_id)
        if room is None:
            return f'房间 {room_id} 未登记'
        selection = self.keycard.get(room_id) or BagelKeycardSelection()
        problems: list[str] = []
        refs: list[tuple[BagelRouteRef, str, str]] = []
        if selection.room is not None:
            refs.append((selection.room, SEGMENT_ROOM, ''))
        refs.extend((ref, SEGMENT_ENTRY, spawn_id) for spawn_id, ref in selection.entries.items() if ref is not None)
        for ref, segment, spawn_id in refs:
            route = self.route(ref)
            if route is None:
                problems.append(f'{room.name}开启的路线 {ref} 不存在或已损坏')
                continue
            if route.chain_room:
                try:
                    if self.binding(ref) != (room_id, spawn_id):
                        problems.append(f'「{route.name}」房间或出生点不匹配')
                except BagelRouteConfigError as error:
                    problems.append(str(error))
                continue
            if route.keycard is None or route.keycard.room_id != room_id or route.keycard.segment != segment:
                problems.append(f'「{route.name}」不是{room.name}的{"房间段" if segment == SEGMENT_ROOM else "入口段"}')
                continue
            if segment == SEGMENT_ENTRY and route.spawn_id != spawn_id:
                problems.append(f'「{route.name}」绑定的出生点与开启位置不一致')
                continue
            problem = self.segment_problem(route)
            if problem is not None:
                problems.append(problem)
            if segment == SEGMENT_ENTRY and selection.room is None:
                problems.append(f'{room.name}开启了入口段，但没有开启房间段')
        return '；'.join(problems) if problems else None

    def selection_problem(self, spawn_id: str) -> str | None:
        """检查某个出生点的开启选择能否执行。

        Returns:
            选择无效时的原因；未开启或有效时返回 None。
        """
        ref = self.active.get(spawn_id)
        if ref is None:
            return None
        spawn = self.spawn(spawn_id)
        if spawn is None:
            return f'出生点 {spawn_id} 未登记'
        route = self.route(ref)
        if route is None:
            return f'{spawn.name}开启的路线 {ref} 不存在或已损坏'
        if route.mode != 'run' or route.role != 'standalone':
            return f'「{route.name}」不能作为跑刀路线开启'
        if route.spawn_id != spawn_id:
            return f'{spawn.name}开启的路线「{route.name}」绑定的是其他出生点'
        problem = check_route_start(route, spawn) or check_run_points(route)
        if problem is not None:
            return f'{spawn.name}开启的路线「{route.name}」无法开始：{problem}'
        return None

    def selection_problems(self) -> list[str]:
        """全部出生点开启选择中的问题。"""
        problems = [self.selection_problem(spawn_id) for spawn_id in self.active]
        return [item for item in problems if item is not None]

    def active_count(
        self, map_id: str | None = None, difficulty: str | None = None, *, rally: bool = False,
    ) -> int:
        """开启了跑刀路线的出生点个数。

        Args:
            map_id: 只数这张地图的出生点；None 表示全部地图。
            difficulty: 只数这个难度下会出现的出生点；None 表示不限难度。
            rally: 是否计入只在拉力调查模式出现的出生点。
        """
        return sum(
            1 for spawn in self.spawns
            if self.active.get(spawn.spawn_id) is not None
            and (map_id is None or spawn.map_id == map_id)
            and spawn.appears_in(difficulty, rally=rally)
        )

    def has_active_keycard(
        self, map_id: str, difficulty: str | None = None, *, rally: bool = False,
    ) -> bool:
        """这张地图是否至少有一个开房卡房间同时开启了房间段与可用出生点的入口段。"""
        spawn_ids = {
            spawn.spawn_id for spawn in self.spawns
            if spawn.map_id == map_id and spawn.appears_in(difficulty, rally=rally)
        }
        if not spawn_ids:
            return False
        for room in self.rooms:
            if room.map_id != map_id:
                continue
            selection = self.keycard_selection(room.room_id)
            if selection.room is None or self.route(selection.room) is None:
                continue
            if any(
                spawn_id in spawn_ids
                and ref is not None
                and self.route(ref) is not None
                for spawn_id, ref in selection.entries.items()
            ):
                return True
        return False

    def validate_run_selection(
        self, map_id: str, difficulty: str | None = None, *, rally: bool = False,
    ) -> int:
        """校验全部跑刀开启选择，返回所选地图与难度下的可用出生点数。"""
        problems = self.selection_problems()
        if problems:
            raise BagelRouteConfigError('；'.join(problems))
        count = self.active_count(map_id, difficulty, rally=rally)
        if not count:
            target = f'{map_id}{difficulty}' if difficulty else map_id
            raise BagelRouteConfigError(f'{target}没有开启的跑刀路线，请先在路线编辑器中开启路线')
        return count

    def room_maps(self) -> list[str]:
        """登记了开房卡房间的地图，按房间清单里第一次出现的顺序。"""
        maps: list[str] = []
        for room in self.rooms:
            if room.map_id not in maps:
                maps.append(room.map_id)
        return maps

    def keycard_route(self, room_id: str, spawn_id: str) -> BagelRoute | None:
        """按开启选择拼出某个出生点去某个房间的完整路线。

        Returns:
            拼好的路线；该出生点没有开启入口段时返回 None（调用方按「出生点不支持」退出重开）。

        Raises:
            BagelRouteConfigError: 房间未登记、房间段未开启或任一段无效。
        """
        problem = self.keycard_problem(room_id)
        if problem is not None:
            raise BagelRouteConfigError(problem)
        selection = self.keycard_selection(room_id)
        entry_ref = selection.entries.get(spawn_id)
        if entry_ref is None:
            return None
        entry = self.route(entry_ref)
        if entry and entry.chain_room:
            return entry
        room_route = self.route(selection.room) if selection.room is not None else None
        if entry is None or room_route is None:
            raise BagelRouteConfigError('开房卡路线引用失效')
        return join_keycard_route(entry, room_route)

    def pick_keycard_route(self, spawn_id: str, room_ids: Sequence[str]) -> tuple[str, BagelRoute] | None:
        """按 ``room_ids`` 的顺序给出生点选第一个开启了入口段的房间，拼出它的完整路线。

        Args:
            spawn_id: 本局识别到的出生点。
            room_ids: 可去的房间，按选择顺序排列（正式运行为可用卡多的在前）。

        Returns:
            ``(房间标识, 拼好的路线)``；所有房间都没有该出生点的入口段时返回 None。

        Raises:
            BagelRouteConfigError: 任一参与比较的房间未登记、房间段未开启或段无效。
        """
        for room_id in room_ids:
            route = self.keycard_route(room_id, spawn_id)
            if route is not None:
                return room_id, route
        return None


class BagelRouteStore:
    """路线文件与开启选择的读写入口。"""

    def __init__(self, ctx: ZContext, data_dir: Path | None = None) -> None:
        """
        Args:
            ctx: 运行上下文，用来取插件数据目录。
            data_dir: 数据目录；None 表示走主程序分配的插件数据目录。离线核对时可传临时目录。
        """
        self.data_dir: Path = data_dir if data_dir is not None else get_plugin_data_dir(ctx)
        self.custom_dir: Path = self.data_dir / 'routes'
        self.sample_dir: Path = PLUGIN_DIR.joinpath(*SAMPLE_DIR)
        self.chains_path = self.data_dir / 'route_chains.yml'
        self.settings_path: Path = self.data_dir / 'route_settings.yml'
        self.spawn_path: Path = PLUGIN_DIR.joinpath(*SPAWN_FILE)
        self.room_path: Path = PLUGIN_DIR.joinpath(*ROOM_FILE)

    @serialized
    def for_config(self, config: BagelConfig) -> BagelRouteStore:
        """资产共享。原目录的预设和启用选择只归首次绑定的配置。"""
        instance = getattr(config, 'instance_idx', None)
        group = getattr(config, 'group_id', None)
        if type(instance) is not int or not isinstance(group, str):
            return self
        key = f'{instance}_{group.encode().hex()}'
        owner = self.data_dir / 'route_owner.txt'
        if not owner.exists():
            self.data_dir.mkdir(parents=True, exist_ok=True)
            try:
                with owner.open('x', encoding='ascii') as stream:
                    stream.write(key)
            except FileExistsError:
                pass
        directory = self.data_dir
        if owner.read_text(encoding='ascii') != key:
            directory = self.data_dir / 'route_profiles' / key
        scoped = copy(self)
        scoped.settings_path = directory / 'route_settings.yml'
        return scoped

    def _profiles(self) -> Iterator[tuple[Path, str]]:
        """包括首次绑定的根目录和后续账号、应用组各自的目录。"""
        owner = self.data_dir / 'route_owner.txt'
        yield self.data_dir, owner.read_text('ascii') if owner.exists() else ''
        profiles = self.data_dir / 'route_profiles'
        if profiles.exists():
            for directory in profiles.iterdir():
                if directory.is_dir():
                    yield directory, directory.name

    @staticmethod
    def _free_references(directory: Path) -> set[BagelRouteRef]:
        path = directory / 'presets.yml'
        if not path.exists():
            return set()
        try:
            data = yaml.safe_load(path.read_bytes())
            snapshot = data['free_mode_snapshot']
            if snapshot is None and data.get('active_preset_id') is None:
                return set()
            if not isinstance(snapshot['enabled_refs'], list):
                raise ValueError('自由配置引用格式错误')
            return {BagelRouteRef.from_dict(raw) for raw in snapshot['enabled_refs']}
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as error:
            raise BagelRouteConfigError('无法检查自由配置的路线引用') from error

    def active_references(self) -> dict[BagelRouteRef, str]:
        """只读所有已保存的选择，连同未登记的出生点或房间一起保护。"""
        places = {}
        for directory, _ in self._profiles():
            for ref in self._free_references(directory):
                places[ref] = '自由配置'
            settings = directory / 'route_settings.yml'
            if not settings.exists():
                continue
            active, rooms = self._read_settings(settings)
            for spawn_id, ref in active.items():
                if ref is not None:
                    places[ref] = f'出生点「{spawn_id}」'
            for room_id, selection in rooms.items():
                if selection.room is not None:
                    places[selection.room] = f'房间「{room_id}」的房间段'
                for spawn_id, ref in selection.entries.items():
                    if ref is not None:
                        places[ref] = f'出生点「{spawn_id}」去「{room_id}」的入口段'
        return places

    def _check_saved_references(self, ref: BagelRouteRef) -> None:
        affected = []
        for directory, key in self._profiles():
            try:
                label = '原配置'
                if key:
                    instance, group = key.split('_', 1)
                    label = f'账号 {instance} / 应用组 {bytes.fromhex(group).decode()}'
                if ref in self._free_references(directory):
                    affected.append(f'{label}的自由配置')
                settings = directory / 'route_settings.yml'
                if settings != self.settings_path and settings.exists():
                    active, rooms = self._read_settings(settings)
                    if ref in active.values() or any(ref == s.room or ref in s.entries.values() for s in rooms.values()):
                        affected.append(f'{label}的启用路线')
            except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as error:
                raise BagelRouteConfigError(f'无法检查{label}的路线引用') from error
        if affected:
            raise BagelRouteConfigError('路线仍被以下配置引用：' + '、'.join(affected))

    # ---------- 读取 ----------

    def load_spawns(self) -> list[BagelSpawnPoint]:
        """读出出生点清单。

        Raises:
            BagelRouteConfigError: 清单缺失或格式错误。
        """
        try:
            data = yaml.safe_load(self.spawn_path.read_text(encoding='utf-8'))
            spawns = []
            for item in data['spawn_points']:
                rally_only = item.get('rally_only', False)
                if type(rally_only) is not bool:
                    raise TypeError('rally_only 必须是布尔值')
                spawns.append(
                    BagelSpawnPoint(
                        spawn_id=str(item['id']),
                        name=str(item['name']),
                        layer=str(item['layer']),
                        x=float(item['x']),
                        y=float(item['y']),
                        radius=float(item['radius']),
                        initial_route=item.get('initial_route') or None,
                        difficulties=tuple(str(value) for value in item.get('difficulties') or ()),
                        rally_only=rally_only,
                    )
                )
        except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError) as error:
            raise BagelRouteConfigError(f'出生点清单无法读取：{error}') from error
        ids = [item.spawn_id for item in spawns]
        if len(set(ids)) != len(ids):
            raise BagelRouteConfigError('出生点清单中有重复标识')
        unknown = sorted({value for item in spawns for value in item.difficulties} - set(DIFFICULTIES))
        if unknown:
            raise BagelRouteConfigError(f'出生点清单中有未知难度：{"、".join(unknown)}')
        return spawns

    def load_rooms(self) -> list[BagelKeycardRoom]:
        """读出开房卡房间清单；文件不存在时返回空列表。

        Raises:
            BagelRouteConfigError: 清单格式错误或标识重复。
        """
        if not self.room_path.is_file():
            return []
        try:
            data = yaml.safe_load(self.room_path.read_text(encoding='utf-8'))
            rooms = [
                BagelKeycardRoom(
                    room_id=str(item['id']),
                    name=str(item['name']),
                    layer=str(item['layer']),
                    x=float(item['x']),
                    y=float(item['y']),
                    radius=float(item['radius']),
                    initial_room_route=item.get('initial_room_route') or None,
                    initial_entry_routes=dict(item.get('initial_entry_routes') or {}),
                )
                for item in (data or {}).get('rooms') or []
            ]
        except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError, AttributeError) as error:
            raise BagelRouteConfigError(f'开房卡房间清单无法读取：{error}') from error
        ids = [item.room_id for item in rooms]
        if len(set(ids)) != len(ids):
            raise BagelRouteConfigError('开房卡房间清单中有重复标识')
        return rooms

    @serialized
    def load_assets(self) -> BagelRouteCatalog:
        """只读资产，不初始化或改写玩家的开启选择。"""
        catalog = BagelRouteCatalog(self.load_spawns(), [], {}, rooms=self.load_rooms())
        routes, errors = self._read_routes()
        catalog.errors.extend(errors)
        if self.chains_path.exists():
            data = yaml.safe_load(self.chains_path.read_text(encoding='utf-8'))
            fields(data, {'schema_version', 'anchors', 'chains'})
            if (
                type(data['schema_version']) is not int
                or data['schema_version'] != 1
                or not isinstance(data['anchors'], dict)
                or not isinstance(data['chains'], list)
            ):
                raise ValueError('流程链文件格式错误')
            catalog.anchors = data['anchors']
            index_chains(catalog, data['chains'], routes)
        system = system_anchors(catalog)
        for route in routes:
            try:
                check_bindings(route, system, catalog.anchors)
            except ValueError as error:
                catalog.errors.append(f'{route.name}：{error}')
            else:
                catalog.routes.append(route)
        validate_graph(catalog, isolate=True)
        return catalog

    def load_routes(self) -> tuple[list[BagelRoute], list[str]]:
        assets = self.load_assets()
        return assets.routes, assets.errors

    @serialized
    def save_chains(
        self, anchors: dict, chains: list[dict], routes: Sequence[BagelRoute] = ()
    ) -> None:
        """整体提交锚点与流程链，可随附新建或变更的自定义段。"""
        assets = self.load_assets()
        unavailable = assets.unavailable_chains
        protected_refs = set()
        if unavailable:
            # 未知能力可能使用新版引用格式，无法判断依赖时保留原文件。
            if assets.unresolved_dependencies:
                raise BagelRouteConfigError('；'.join(assets.errors))
            protected_ids = {chain['id'] for chain in unavailable}
            if any(c['id'] in protected_ids for c in chains):
                raise BagelRouteConfigError('无法覆盖不可用的流程链')
            protected_keys = set()
            for ref, deps in assets.chain_dependencies.items():
                if ref.route_id in protected_ids:
                    protected_refs.update(deps.segments)
                    protected_keys.update(deps.anchors)
            if any(anchors.get(k) != assets.anchors[k] for k in protected_keys & assets.anchors.keys()):
                raise BagelRouteConfigError('无法更改不可用流程链的锚点')
        changed_keys = {
            key for key, value in anchors.items() if value != assets.anchors.get(key)
        }
        assets.anchors, assets.chains = anchors, chains
        pending = {}
        for route in routes:
            if route.source != SOURCE_CUSTOM or route.ref in pending:
                raise ValueError('默认路线只读或路线标识重复')
            existing = assets.route(route.ref)
            if existing is None and (self._route_path(route.ref).exists() or route.ref in protected_refs):
                raise BagelRouteConfigError('无法覆盖损坏或缺失的路线')
            if existing and (
                existing.map_id,
                existing.mode,
                existing.role,
                existing.spawn_id,
                existing.keycard,
            ) != (
                route.map_id,
                route.mode,
                route.role,
                route.spawn_id,
                route.keycard,
            ):
                raise ValueError('覆盖路线不能更换地图、模式、段类型或系统绑定')
            pending[route.ref] = BagelRoute.from_dict(route.to_dict(), SOURCE_CUSTOM)
        assets.routes = [r for r in assets.routes if r.ref not in pending] + list(
            pending.values()
        )
        system = system_anchors(assets)
        layers = registered_layers()
        for route in assets.routes:
            check_bindings(route, system, anchors)
        for key in changed_keys:
            check_anchor(key, anchors[key], layers)
        for route in sync_endpoints(assets, changed_keys):
            pending[route.ref] = route
        validate_graph(assets)
        for route in pending.values():
            check_route(route, system, anchors, layers)
        data = {'schema_version': 1, 'anchors': anchors, 'chains': [*chains, *unavailable]}
        paths = [self._route_path(ref) for ref in pending] + [self.chains_path]
        paths.extend(self.custom_dir / '.v2_backup' / self._route_path(ref).name for ref in pending)
        with file_transaction(paths):
            for route in pending.values():
                self._write_route(route)
            write_yaml(self.chains_path, data)

    def _read_routes(self) -> tuple[list[BagelRoute], list[str]]:
        """读出默认与自定义路线，损坏的文件跳过并记录原因。

        Returns:
            (路线列表, 问题列表)。默认路线在前，各自按名称排列。
        """
        routes: list[BagelRoute] = []
        errors: list[str] = []
        # 默认路线随插件走，自定义路线跟着用户的数据目录。
        for directory, source in ((self.sample_dir, SOURCE_DEFAULT), (self.custom_dir, SOURCE_CUSTOM)):
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob(f'*{ROUTE_SUFFIX}')):
                try:
                    route = self._read_route(path, source)
                except (OSError, ValueError, TypeError, RecursionError) as error:
                    log.warning('跳过损坏的贝果路线文件 %s：%s', path.name, error)
                    errors.append(f'{path.name}：{error}')
                    continue
                routes.append(route)
        routes.sort(key=lambda item: (item.source != SOURCE_DEFAULT, item.name))
        return routes, errors

    @serialized
    def load_catalog(self, *, read_only: bool = False) -> BagelRouteCatalog:
        """读出出生点、路线与开启选择，并为未配置的房间开启默认段。

        Raises:
            BagelRouteConfigError: 出生点清单或开启选择配置损坏。
        """
        try:
            catalog = self.load_assets()
        except (OSError, ValueError, TypeError, yaml.YAMLError) as error:
            raise BagelRouteConfigError(f'无法加载流程链：{error}') from error
        spawns, rooms, errors = catalog.spawns, catalog.rooms, catalog.errors
        active, keycard = self._ensure_settings(spawns, rooms, read_only=read_only)
        # 没有默认路线可开的未记录出生点按关闭处理；已有记录（含关闭）不会被新发布的默认路线改写。
        for spawn in spawns:
            active.setdefault(spawn.spawn_id, None)
        catalog.active, catalog.keycard = active, keycard
        for spawn_id in list(active):
            if catalog.spawn(spawn_id) is None:
                errors.append(f'开启选择中的出生点 {spawn_id} 未登记，已忽略')
                del active[spawn_id]
        for room_id in list(keycard):
            if catalog.room(room_id) is None:
                errors.append(f'开房卡开启选择中的房间 {room_id} 未登记，已忽略')
                del keycard[room_id]
        return catalog

    @serialized
    def load_route(self, ref: BagelRouteRef) -> BagelRoute:
        """按引用读出一条路线。

        Raises:
            BagelRouteConfigError: 路线不存在或损坏。
        """
        if ref.kind == 'chain':
            route = self.load_assets().resolve(ref)
            if route is None:
                raise BagelRouteConfigError(f'流程链不存在：{ref.route_id}')
            return route
        path = self._route_path(ref)
        if not path.is_file():
            raise BagelRouteConfigError(f'路线不存在：{ref}')
        try:
            route = self._read_route(path, ref.source)
            assets = self.load_assets()
            check_bindings(route, system_anchors(assets), assets.anchors)
            return route
        except (OSError, ValueError) as error:
            raise BagelRouteConfigError(f'路线 {ref} 无法读取：{error}') from error

    def active_route(self, spawn_id: str) -> BagelRoute | None:
        """读出某个出生点当前开启的路线快照。

        Returns:
            开启的路线；该出生点没有开启路线时返回 None。

        Raises:
            BagelRouteConfigError: 配置损坏，或开启的路线无效。
        """
        catalog = self.load_catalog()
        problem = catalog.selection_problem(spawn_id)
        if problem is not None:
            raise BagelRouteConfigError(problem)
        ref = catalog.active_ref(spawn_id)
        if ref is None:
            return None
        route = catalog.route(ref)
        return route.copy() if route is not None else None

    def keycard_route(self, room_id: str, spawn_id: str) -> BagelRoute | None:
        """读出某个出生点去某个房间的开房卡路线（入口段 + 房间段）。

        Returns:
            拼好的路线；该出生点没有开启入口段时返回 None。

        Raises:
            BagelRouteConfigError: 配置损坏，或开启的段无效。
        """
        return self.load_catalog().keycard_route(room_id, spawn_id)

    def pick_keycard_route(self, spawn_id: str, room_ids: Sequence[str]) -> tuple[str, BagelRoute] | None:
        """读出某个出生点按 ``room_ids`` 顺序能去的第一个房间及其开房卡路线，规则见 ``BagelRouteCatalog.pick_keycard_route``。

        Raises:
            BagelRouteConfigError: 配置损坏，或开启的段无效。
        """
        return self.load_catalog().pick_keycard_route(spawn_id, room_ids)

    def trial_route(self, ref: BagelRouteRef) -> BagelRoute:
        """读出试跑用的路线。

        入口段单独走到房间入口就停，没有意义，所以试跑入口段时接上该房间当前开启的
        房间段一起跑；房间段与跑刀路线原样返回。

        Raises:
            BagelRouteConfigError: 路线不存在，或入口段所属房间没有可用房间段。
        """
        assets = self.load_assets()
        route = assets.resolve(ref)
        if route is None:
            prefixes = (f'流程链 {ref.route_id}：',) if ref.kind == 'chain' else (
                f'{ref.route_id}：', f'{self._route_path(ref).name}：',
            )
            detail = next((error for error in assets.errors if error.startswith(prefixes)), ref.route_id)
            raise BagelRouteConfigError(f'路线或流程链不可用，无法试跑：{detail}')
        problem = check_route_map(route, self._start_anchor(route).map_id) or check_run_points(route)
        if problem is not None:
            raise BagelRouteConfigError(f'路线「{route.name}」无法试跑：{problem}')
        if not route.is_entry_segment or route.keycard is None:
            return route
        catalog = self.load_catalog()
        problem = catalog.segment_problem(route)
        if problem is not None:
            raise BagelRouteConfigError(problem)
        room_id = route.keycard.room_id
        room_ref = catalog.keycard_selection(room_id).room
        room_route = catalog.route(room_ref) if room_ref is not None else None
        if room_route is None:
            room = catalog.room(room_id)
            raise BagelRouteConfigError(f'{room.name if room else room_id}没有开启房间段，入口段无法单独试跑')
        problem = catalog.segment_problem(room_route)
        if problem is not None:
            raise BagelRouteConfigError(problem)
        return join_keycard_route(route, room_route)

    # ---------- 写入 ----------

    @serialized
    def set_active_route(self, spawn_id: str, ref: BagelRouteRef | None) -> None:
        """设置某个出生点当前开启的路线；None 表示关闭该出生点的全部路线。

        Raises:
            BagelRouteConfigError: 出生点未登记、路线不存在或绑定的是其他出生点。
        """
        catalog = self.load_catalog()
        if catalog.spawn(spawn_id) is None:
            raise BagelRouteConfigError(f'出生点未登记：{spawn_id}')
        if ref is not None and catalog.binding(ref) != (None, spawn_id):
            raise BagelRouteConfigError('该路线与跑刀出生点不匹配')
        catalog.active[spawn_id] = ref
        self._write_settings(catalog.active, catalog.keycard)

    @serialized
    def set_keycard_route(self, room_id: str, spawn_id: str | None, ref: BagelRouteRef | None) -> None:
        """设置某个房间的开房卡开启选择。

        Args:
            room_id: 房间标识。
            spawn_id: None 表示设置房间段；否则设置该出生点的入口段。
            ref: 要开启的段；None 表示关闭该位置。

        Raises:
            BagelRouteConfigError: 房间或出生点未登记、段类型不符或段本身无法使用。
        """
        catalog = self.load_catalog()
        room = catalog.room(room_id)
        if room is None:
            raise BagelRouteConfigError(f'房间未登记：{room_id}')
        if spawn_id is not None and catalog.spawn(spawn_id) is None:
            raise BagelRouteConfigError(f'出生点未登记：{spawn_id}')
        if ref is not None and catalog.binding(ref) != (room_id, spawn_id):
            raise BagelRouteConfigError(f'该路线与{room.name}的房间段或入口段不匹配')
        selection = catalog.keycard.setdefault(room_id, BagelKeycardSelection())
        if spawn_id is None:
            selection.room = ref
        else:
            selection.entries[spawn_id] = ref
        self._write_settings(catalog.active, catalog.keycard)

    @serialized
    def create_custom_route(
        self, name: str, spawn_id: str,
        points: list[BagelRoutePoint] | None = None, activate: bool = False,
        started_at: str | None = None, keycard: BagelKeycardTag | None = None,
    ) -> BagelRoute:
        """新建一条自定义路线。

        Args:
            name: 显示名称，不能与已有路线重名。
            spawn_id: 绑定的出生点；开房卡房间段不绑定出生点，传空串。
            points: 点位；None 表示只放一个起点途径点：跑刀路线与入口段放在出生点，
                房间段放在房间入口。
            activate: 创建后是否开启，开启会替换同一位置原来开启的路线。
                开房卡的段要能接上房间入口才开得了，所以通常在补完点位后再开启。
            started_at: 路线开始时间；None 表示当前时间。
            keycard: 开房卡段标记；None 表示跑刀路线。

        Returns:
            已保存的路线。

        Raises:
            ValueError: 名称无效或重名。
            BagelRouteConfigError: 出生点或房间未登记、写入失败。
        """
        catalog = self.load_catalog()
        anchor: BagelSpawnPoint | None
        if keycard is not None:
            room = catalog.room(keycard.room_id)
            if room is None:
                raise BagelRouteConfigError(f'房间未登记：{keycard.room_id}')
            if keycard.segment == SEGMENT_ROOM:
                spawn_id = ''
                anchor = room.as_spawn()
            else:
                anchor = catalog.spawn(spawn_id)
        else:
            anchor = catalog.spawn(spawn_id)
        if anchor is None:
            raise BagelRouteConfigError(f'出生点未登记：{spawn_id}')
        name = self._unique_name_check(catalog, name)
        if points is None:
            points = [BagelRoutePoint(round(anchor.x), round(anchor.y), anchor.layer, 'beacon')]
        route = BagelRoute(
            route_id=self._new_custom_id(),
            name=name,
            spawn_id=spawn_id,
            source=SOURCE_CUSTOM,
            started_at=started_at or now_iso(),
            ended_at=now_iso(),
            points=list(points),
            keycard=keycard,
        )
        problem = check_route_start(route, anchor) or check_run_points(route)
        if problem is not None:
            raise ValueError(problem)
        self._write_route(route)
        if activate:
            if keycard is None:
                self.set_active_route(spawn_id, route.ref)
            else:
                # 开房卡的段要能接上房间入口才开得了；开不了时保留路线、保持关闭，不让保存失败。
                try:
                    self.set_keycard_route(
                        keycard.room_id, None if keycard.segment == SEGMENT_ROOM else spawn_id, route.ref,
                    )
                except BagelRouteConfigError as error:
                    log.warning('贝果开房卡%s「%s」已保存，但未开启：%s', keycard.label, route.name, error)
        return route

    @serialized
    def copy_route(self, ref: BagelRouteRef, name: str) -> BagelRoute:
        """复制一条路线为新的自定义路线，副本初始关闭。

        Raises:
            ValueError: 名称无效或重名。
            BagelRouteConfigError: 源路线不存在或写入失败。
        """
        route = self.load_route(ref).copy()
        route.name = self._unique_name_check(self.load_assets(), name)
        problem = check_route_map(route, route.map_id)
        if problem:
            raise ValueError(problem)
        route.route_id, route.source = self._new_custom_id(), SOURCE_CUSTOM
        route.meta.update(created_at=now_iso(), updated_at=now_iso())
        self._write_route(route)
        return route

    @serialized
    def save_custom_route(
        self, route_id: str, points: list[BagelRoutePoint]
    ) -> BagelRoute:
        """保存自定义路线的节点；默认路线拒绝写入。

        Raises:
            BagelRouteConfigError: 不是自定义路线、路线不存在或写入失败。
            ValueError: 节点无效。
        """
        ref = self._custom_ref(route_id)
        assets = self.load_assets()
        if assets.unresolved_dependencies:
            raise BagelRouteConfigError('无法核实流程链关联，无法保存路线')
        route = assets.route(ref)
        if route is None:
            raise BagelRouteConfigError(f'路线不存在：{ref}')
        route.points = list(points)
        route.ended_at = now_iso()
        if not points:
            raise ValueError('路线没有点')
        if route.role == 'segment' and len(points) < 2:
            raise ValueError('共用路段至少需要两个点')
        if (
            route.role == 'segment'
            or any(key in assets.anchors for key in route.anchors.values())
            or any(ref in deps.segments for deps in assets.chain_dependencies.values())
        ):
            for side, point in [('start', points[0]), ('end', points[-1])]:
                key = route.anchors[side]
                if key in assets.anchors:
                    assets.anchors[key].update(x=point.x, y=point.y, layer=point.layer)
            self.save_chains(assets.anchors, assets.chains, [route])
            return route
        spawn = self._start_anchor(route)
        problem = check_route_start(route, spawn) or check_run_points(route)
        if problem is not None:
            raise ValueError(problem)
        self._write_route(route)
        return route

    @serialized
    def rename_custom_route(self, route_id: str, name: str) -> BagelRoute:
        """修改自定义路线的显示名称；标识与文件名不变。

        Raises:
            ValueError: 名称无效或重名。
            BagelRouteConfigError: 不是自定义路线或路线不存在。
        """
        ref = self._custom_ref(route_id)
        catalog = self.load_catalog()
        route = catalog.route(ref)
        if route is None:
            raise BagelRouteConfigError(f'路线不存在：{ref}')
        route.name = self._unique_name_check(catalog, name, ignore=ref)
        self._write_route(route)
        return route

    @serialized
    def delete_custom_route(self, route_id: str) -> None:
        """删除一条自定义路线。

        路线正在开启时先把对应出生点置为关闭，再删除文件；不自动开启其他路线。
        删除失败时恢复原来的开启选择。

        Raises:
            BagelRouteConfigError: 不是自定义路线、路线不存在或删除失败。
        """
        ref = self._custom_ref(route_id)
        path = self._route_path(ref)
        if not path.is_file():
            raise BagelRouteConfigError(f'路线不存在：{ref}')
        self._check_saved_references(ref)
        catalog = self.load_catalog()
        if catalog.unresolved_dependencies or any(
            ref in deps.segments for deps in catalog.chain_dependencies.values()
        ):
            raise BagelRouteConfigError('路线仍被流程链引用')
        changed = False
        for spawn_id, active in catalog.active.items():
            if active == ref:
                catalog.active[spawn_id] = None
                changed = True
        for selection in catalog.keycard.values():
            if selection.room == ref:
                selection.room = None
                changed = True
            for spawn_id, active in selection.entries.items():
                if active == ref:
                    selection.entries[spawn_id] = None
                    changed = True
        try:
            with file_transaction([path, self.settings_path]):
                if changed:
                    self._write_settings(catalog.active, catalog.keycard)
                path.unlink()
        except OSError as error:
            raise BagelRouteConfigError(f'删除路线文件失败：{error}') from error

    # ---------- 初始化 ----------

    def _ensure_settings(
        self, spawns: list[BagelSpawnPoint], rooms: list[BagelKeycardRoom], *, read_only: bool,
    ) -> tuple[dict[str, BagelRouteRef | None], dict[str, BagelKeycardSelection]]:
        """首次使用时初始化；升级时为尚未配置的出生点开启默认路线，为尚未配置的房间开启默认段。

        已有出生点和房间记录保留，包括明确关闭的选择。损坏配置由读取时报错，不重新初始化。
        """
        if self.settings_path.exists():
            active, keycard = self._read_settings()
            missing_spawns = [spawn for spawn in spawns if spawn.spawn_id not in active]
            missing_rooms = [room for room in rooms if room.room_id not in keycard]
            if not missing_spawns and not missing_rooms:
                return active, keycard
            spawn_defaults = {
                spawn_id: ref
                for spawn_id, ref in self._initial_selection(missing_spawns).items()
                if ref is not None
            } if missing_spawns else {}
            room_defaults = self._initial_keycard_selection(spawns, missing_rooms) if missing_rooms else {}
            if spawn_defaults or room_defaults:
                active.update(spawn_defaults)
                keycard.update(room_defaults)
                if read_only:
                    return active, keycard
                self._write_settings(active, keycard)
                log.info(
                    '贝果路线：为 %d 个未配置的出生点开启默认路线，为 %d 个未配置的房间开启默认段',
                    len(spawn_defaults), len(room_defaults),
                )
            return active, keycard
        keycard = self._initial_keycard_selection(spawns, rooms)
        active = self._initial_selection(spawns)
        if not read_only:
            self._write_settings(active, keycard)
            log.info('贝果路线：首次使用，按出生点清单初始化开启选择')
        return active, keycard

    def _initial_keycard_selection(
        self, spawns: list[BagelSpawnPoint], rooms: list[BagelKeycardRoom],
    ) -> dict[str, BagelKeycardSelection]:
        """从房间清单生成通过段校验的默认开启选择。"""
        routes, _errors = self.load_routes()
        catalog = BagelRouteCatalog(spawns, routes, {}, rooms=rooms)
        selections: dict[str, BagelKeycardSelection] = {}
        for room in rooms:
            if not room.initial_room_route:
                continue
            room_ref = BagelRouteRef(SOURCE_DEFAULT, room.initial_room_route)
            room_route = catalog.route(room_ref)
            if (
                room_route is None
                or room_route.keycard != BagelKeycardTag(room.room_id, SEGMENT_ROOM)
                or catalog.segment_problem(room_route) is not None
            ):
                continue
            selection = BagelKeycardSelection(room=room_ref)
            for spawn_id, route_id in room.initial_entry_routes.items():
                ref = BagelRouteRef(SOURCE_DEFAULT, route_id)
                route = catalog.route(ref)
                if (
                    route is not None
                    and route.spawn_id == spawn_id
                    and route.keycard == BagelKeycardTag(room.room_id, SEGMENT_ENTRY)
                    and catalog.segment_problem(route) is None
                ):
                    selection.entries[spawn_id] = ref
            selections[room.room_id] = selection
        return selections

    def _initial_selection(self, spawns: list[BagelSpawnPoint]) -> dict[str, BagelRouteRef | None]:
        """按出生点清单的 `initial_route` 生成开启选择：只引用存在且绑定该出生点的默认路线。"""
        routes, _errors = self.load_routes()
        defaults = {route.route_id: route for route in routes if route.source == SOURCE_DEFAULT}
        active: dict[str, BagelRouteRef | None] = {}
        for spawn in spawns:
            route = defaults.get(spawn.initial_route) if spawn.initial_route else None
            if route is not None and route.spawn_id == spawn.spawn_id:
                active[spawn.spawn_id] = route.ref
            else:
                active[spawn.spawn_id] = None
        return active

    # ---------- 内部 ----------

    def _start_anchor(self, route: BagelRoute) -> BagelSpawnPoint:
        """路线首点要对齐的位置：房间段对齐房间入口，其余对齐绑定的出生点。

        Raises:
            BagelRouteConfigError: 出生点或房间未登记。
        """
        if not route.spawn_id and not route.is_room_segment and route.points:
            first = route.points[0]
            return BagelSpawnPoint('', route.name, first.layer, first.x, first.y, 16)
        if route.is_room_segment and route.keycard is not None:
            room = next((item for item in self.load_rooms() if item.room_id == route.keycard.room_id), None)
            if room is None:
                raise BagelRouteConfigError(f'房间段所属房间未登记：{route.keycard.room_id}')
            return room.as_spawn()
        spawn = next((item for item in self.load_spawns() if item.spawn_id == route.spawn_id), None)
        if spawn is None:
            raise BagelRouteConfigError(f'路线绑定的出生点未登记：{route.spawn_id}')
        return spawn

    def _route_path(self, ref: BagelRouteRef) -> Path:
        """引用对应的文件路径；标识不合法时拒绝。"""
        if ref.source == SOURCE_CUSTOM:
            if not CUSTOM_ID_PATTERN.fullmatch(ref.route_id):
                raise BagelRouteConfigError(f'自定义路线标识不合法：{ref.route_id}')
            return self.custom_dir / f'{ref.route_id}{ROUTE_SUFFIX}'
        if any(ch in ref.route_id for ch in '\\/:*?"<>|') or ref.route_id in ('.', '..'):
            raise BagelRouteConfigError(f'默认路线标识不合法：{ref.route_id}')
        return self.sample_dir / f'{ref.route_id}{SAMPLE_SUFFIX}'

    def _custom_ref(self, route_id: str) -> BagelRouteRef:
        """把标识当作自定义路线引用；默认路线或非法标识一律拒绝写入。"""
        if not CUSTOM_ID_PATTERN.fullmatch(route_id):
            raise BagelRouteConfigError('默认路线只读，复制后再修改')
        return BagelRouteRef(SOURCE_CUSTOM, route_id)

    def _read_route(self, path: Path, source: str) -> BagelRoute:
        """读出一个路线文件，并核对文件名与标识一致。"""
        route = BagelRoute.from_dict(json.loads(path.read_text(encoding='utf-8')), source)
        suffix = SAMPLE_SUFFIX if source == SOURCE_DEFAULT else ROUTE_SUFFIX
        if path.name != f'{route.route_id}{suffix}':
            raise ValueError(f'文件名与路线标识 {route.route_id} 不一致')
        if source == SOURCE_CUSTOM and not CUSTOM_ID_PATTERN.fullmatch(route.route_id):
            raise ValueError(f'自定义路线标识不合法：{route.route_id}')
        if any(point.kind == 'transfer' for point in route.points):
            raise ValueError('尚不支持地铁传送')
        return route

    def _write_route(self, route: BagelRoute) -> None:
        """写入自定义路线：同目录临时文件写入、读回核对后替换。"""
        if route.source != SOURCE_CUSTOM:
            raise BagelRouteConfigError('默认路线只读，复制后再修改')
        if any(point.kind == 'transfer' for point in route.points):
            raise ValueError('尚不支持地铁传送')
        path = self._route_path(route.ref)
        text = json.dumps(route.to_dict(), ensure_ascii=False, indent=1)

        def check(tmp: Path) -> None:
            reloaded = BagelRoute.from_dict(json.loads(tmp.read_text(encoding='utf-8')), SOURCE_CUSTOM)
            if len(reloaded.points) != len(route.points):
                raise ValueError(
                    f'读回点数不一致：写入 {len(route.points)}，读回 {len(reloaded.points)}',
                )

        if path.exists():
            original = path.read_bytes()
            try:
                old = json.loads(original)
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                raise BagelRouteConfigError(f'原路线损坏，无法备份：{path.name}') from error
            if not isinstance(old, dict):
                raise BagelRouteConfigError(f'原路线格式无效，无法备份：{path.name}')
            if old.get('version') == 2:
                self._backup_v2(path, original, route.ref)
        _atomic_write(path, text, check)

    def _backup_v2(self, path: Path, original: bytes, ref: BagelRouteRef) -> None:
        backup = self.custom_dir / '.v2_backup' / path.name
        tmp = backup.with_name(f'{path.name}.{uuid.uuid4().hex}.tmp')
        try:
            backup.parent.mkdir(parents=True, exist_ok=True)
            existing = backup.exists()
            if not existing:
                tmp.write_bytes(original)
            raw = (backup if existing else tmp).read_bytes()
            if not raw or (not existing and raw != original):
                raise ValueError('备份为空或读回内容不符')
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get('version') != 2 or 'schema_version' in data:
                raise ValueError('备份版本无效')
            if BagelRoute.from_dict(data, SOURCE_CUSTOM).ref != ref:
                raise ValueError('备份路线标识不符')
            if not existing:
                os.replace(tmp, backup)
        except (OSError, ValueError, TypeError, KeyError) as error:
            raise BagelRouteConfigError(f'旧路线备份无效：{path.name}，{error}') from error
        finally:
            tmp.unlink(missing_ok=True)

    def _read_settings(
        self, path: Path | None = None,
    ) -> tuple[dict[str, BagelRouteRef | None], dict[str, BagelKeycardSelection]]:
        """读出跑刀与开房卡的开启选择；损坏时报错，不回退到默认值。

        ``keycard_routes`` 是后加的可选项，缺少的房间由初始化与升级步骤补齐默认选择。
        """
        try:
            data = yaml.safe_load((path or self.settings_path).read_text(encoding='utf-8'))
            if not isinstance(data, dict) or data.get('version') != SETTINGS_VERSION:
                raise ValueError('格式或版本不正确')
            raw = data.get('active_routes', {})
            if not isinstance(raw, dict):
                raise ValueError('active_routes 不是映射')
            raw_keycard = data.get('keycard_routes', {})
            if not isinstance(raw_keycard, dict):
                raise ValueError('keycard_routes 不是映射')
            active = {
                str(spawn_id): None if value is None else BagelRouteRef.from_json(value)
                for spawn_id, value in raw.items()
            }
            keycard = {
                str(room_id): BagelKeycardSelection.from_json(value)
                for room_id, value in raw_keycard.items()
            }
            return active, keycard
        except (OSError, yaml.YAMLError, ValueError, TypeError, RecursionError) as error:
            raise BagelRouteConfigError(
                f'路线开启配置 {self.settings_path.name} 已损坏：{error}',
            ) from error

    def _write_settings(
        self, active: dict[str, BagelRouteRef | None], keycard: dict[str, BagelKeycardSelection],
    ) -> None:
        """一次写入整个开启选择；没有任何开房卡选择时不写 ``keycard_routes``。"""
        data: dict[str, Any] = {
            'version': SETTINGS_VERSION,
            'active_routes': {
                spawn_id: None if ref is None else ref.to_json()
                for spawn_id, ref in active.items()
            },
        }
        if keycard:
            data['keycard_routes'] = {room_id: selection.to_json() for room_id, selection in keycard.items()}
        write_yaml(self.settings_path,data)

    def _new_custom_id(self) -> str:
        """生成一个未被占用的自定义路线标识。"""
        while True:
            route_id = f'{CUSTOM_PREFIX}{datetime.now().strftime("%Y%m%d")}_{uuid.uuid4().hex[:8]}'
            if not (self.custom_dir / f'{route_id}{ROUTE_SUFFIX}').exists():
                return route_id

    @staticmethod
    def _unique_name_check(
        catalog: BagelRouteCatalog, name: str, ignore: BagelRouteRef | None = None,
    ) -> str:
        """校验名称合法且不与其他路线重名。"""
        name = validate_route_name(name)
        if any(route.name == name and route.ref != ignore for route in catalog.all_routes()):
            raise ValueError(f'已经有同名路线：{name}')
        return name


@contextmanager
def file_transaction(paths: Sequence[Path]) -> Iterator[None]:
    """调用方持有存储锁。写入失败时按相反顺序恢复原始字节和文件存在状态。"""
    originals = {path: path.read_bytes() if path.exists() else None for path in paths}
    try:
        yield
    except Exception as error:
        failures = []
        for path, original in reversed(originals.items()):
            try:
                if original is None:
                    path.unlink(missing_ok=True)
                elif not path.exists() or path.read_bytes() != original:
                    tmp = path.with_suffix('.rollback')
                    tmp.write_bytes(original)
                    os.replace(tmp, path)
            except OSError as rollback_error:
                failures.append(f'{path.name}：{rollback_error}')
        if failures:
            raise BagelRouteConfigError(
                f'保存失败：{error}，未能恢复：{"；".join(failures)}'
            ) from error
        raise


def write_yaml(path: Path, data: dict) -> None:
    def check(tmp: Path) -> None:
        if yaml.safe_load(tmp.read_text(encoding='utf-8')) != data:
            raise ValueError('读回内容不一致')

    _atomic_write(path, yaml.safe_dump(data, allow_unicode=True, sort_keys=False), check)


def _atomic_write(path: Path, text: str, check: Any) -> None:
    """同目录临时文件写入，核对后原子替换；失败时保留原文件。

    Args:
        path: 目标文件。
        text: 文件内容。
        check: 接收临时文件路径的核对函数，不通过时抛异常。

    Raises:
        BagelRouteConfigError: 写入或核对失败。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.tmp')
    try:
        tmp.write_text(text, encoding='utf-8')
        check(tmp)
        os.replace(tmp, path)
    except (OSError, ValueError, yaml.YAMLError) as error:
        tmp.unlink(missing_ok=True)
        raise BagelRouteConfigError(f'写入 {path.name} 失败：{error}') from error
