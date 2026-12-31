"""官方快捷预设。BagelPresetManager 负责真实配置和全图路线槽位的同步提交。"""

from __future__ import annotations

import json
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from one_dragon.base.config.yaml_operator import invalidate_cache

from ..defs import (
    DIFFICULTIES,
    KEYCARD_BUY_LIMIT_MAX,
    KEYCARD_DIFFICULTY,
    MAPS,
    MODES,
    PLUGIN_DIR,
    map_difficulties,
)
from .route_model import BagelRouteRef
from .route_schema import canonical, check_id, digest, envelope, fields, strings
from .route_store import (
    BagelKeycardSelection,
    BagelRouteCatalog,
    BagelRouteConfigError,
    BagelRouteStore,
    _store_lock,
    file_transaction,
    serialized,
    write_yaml,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ..config import BagelConfig

SETTINGS = {
    'map_id',
    'mode',
    'difficulty',
    'keycard_rooms',
    'enabled_refs',
    'strategy_defaults',
}
STRATEGIES = {'blueprint_priority', 'skip_low_yield', 'low_priority_mode'}
PRIVATE_KEYS = {
    'sell_items',
    'clean_steps',
    'low_priority_items',
    'auto_clean_warehouse',
    'sell_mode',
    'sell_interval',
    'clean_mode',
    'auto_craft_disk',
    'keycard_reserve',
    'buy_keycard_limit',
    'stop_mode',
    'max_success_rounds',
    'stop_at_time',
    'max_run_hours',
    'max_consecutive_failures',
    'rally_map_modes',
    'clean_filter_groups',
    'keycard_skipped_steps',
}


def reject_keys(value: Any, forbidden: set[str]) -> None:
    if isinstance(value, dict):
        if value.keys() & forbidden:
            raise ValueError('包含禁止的运行配置')
        for item in value.values():
            reject_keys(item, forbidden)
    elif isinstance(value, list):
        for item in value:
            reject_keys(item, forbidden)


def preset_hash(data: dict) -> str:
    normalized = {k: data[k] for k in SETTINGS}
    normalized['enabled_refs'] = sorted(data['enabled_refs'], key=canonical)
    normalized['keycard_rooms'] = sorted(data['keycard_rooms'])
    return digest(normalized)


def _check_settings(settings: dict, *, free: bool) -> None:
    fields(settings, SETTINGS)
    modes = MODES if free else ('run', 'keycard')
    if settings['mode'] not in modes or settings['map_id'] not in MAPS:
        raise ValueError('模式或地图不支持')
    if (
        settings['difficulty'] is not None
        and settings['difficulty'] not in DIFFICULTIES
    ):
        raise ValueError('难度不支持')
    rooms = settings['keycard_rooms']
    if not strings(rooms) or len(set(rooms)) != len(rooms):
        raise ValueError('房间列表无效')
    if not free and (settings['mode'] == 'run') != (not rooms):
        raise ValueError('预设房间与模式不匹配')
    if not isinstance(settings['enabled_refs'], list):
        raise ValueError('路线引用必须为数组')
    refs = [BagelRouteRef.from_dict(item) for item in settings['enabled_refs']]
    if len(set(refs)) != len(refs):
        raise ValueError('预设引用重复')
    allowed = STRATEGIES.copy()
    if free or settings['mode'] == 'keycard':
        allowed.add('auto_buy_keycard')
    strategy = settings['strategy_defaults']
    fields(strategy, set(), allowed)
    for key, value in strategy.items():
        if key == 'low_priority_mode':
            if value not in ('default', 'custom'):
                raise ValueError('低优先级方案无效')
        elif type(value) is not bool:
            raise ValueError(f'{key} 必须是开关')


@dataclass(frozen=True)
class PresetResult:
    settings: dict | None
    needs_confirmation: bool = False
    message: str = ''
    buy_keycard_limit: int | None = None
    preset_name: str = ''
    invalid_refs: tuple[BagelRouteRef, ...] = ()

    @property
    def requires_confirmation(self) -> bool:
        return self.needs_confirmation


class PresetStore:
    def __init__(self, store: BagelRouteStore, config: BagelConfig | None = None):
        self.store = store.for_config(config) if config is not None else store
        self.config = config
        self.path = self.store.settings_path.with_name('presets.yml')

    def _validate(self, data: dict, *, restoring: bool = False) -> None:
        fields(
            data,
            {'schema_version', 'active_preset_id', 'free_mode_snapshot', 'presets'},
            {'inherited_difficulty'},
        )
        reject_keys(data, PRIVATE_KEYS)
        if (
            type(data['schema_version']) is not int
            or data['schema_version'] != 1
            or not isinstance(data['presets'], list)
        ):
            raise ValueError('预设文件格式错误')
        active = data['active_preset_id']
        snapshot = data['free_mode_snapshot']
        if snapshot is not None:
            _check_settings(snapshot, free=True)
        elif active is not None:
            raise ValueError('缺少自由配置')
        # 恢复只依赖底稿。官方条目可能已随升级移除或要求新能力。
        if restoring:
            return
        if (
            'inherited_difficulty' in data
            and data['inherited_difficulty'] not in DIFFICULTIES
        ):
            raise ValueError('预设继承的难度无效')
        ids = set()
        for preset in data['presets']:
            envelope(
                preset, 1, SETTINGS | {'version', 'origin', 'scope', 'base_preset_hash'}
            )
            if (
                preset['id'] in ids
                or preset['origin'] != 'official'
                or preset['scope'] != 'single_map'
            ):
                raise ValueError('预设标识重复或来源、范围不支持')
            ids.add(preset['id'])
            if not isinstance(preset['version'], str) or not preset['version']:
                raise ValueError('预设版本无效')
            _check_settings({k: preset[k] for k in SETTINGS}, free=False)
            if preset['base_preset_hash'] != preset_hash(preset):
                raise ValueError('预设摘要不一致')
        if active is not None and check_id(active) not in ids:
            raise ValueError('缺少当前预设')

    @staticmethod
    def _check_refs(preset: dict, catalog: BagelRouteCatalog) -> None:
        # 资产可独立删除，只在安装和应用对应预设时解析引用。
        for room_id in preset['keycard_rooms']:
            room = catalog.room(room_id)
            if not room or room.map_id != preset['map_id']:
                raise ValueError('预设房间无效')
        for raw in preset['enabled_refs']:
            route = catalog.resolve(BagelRouteRef.from_dict(raw))
            if not route or (route.map_id, route.mode) != (
                preset['map_id'],
                preset['mode'],
            ):
                raise ValueError('预设引用无效')
            tag = route.chain_room.keycard if route.chain_room else route.keycard
            if tag and tag.room_id not in preset['keycard_rooms']:
                raise ValueError('预设引用的房间未选中')

    @serialized
    def load(self, *, restoring: bool = False) -> dict:
        if not self.path.exists():
            presets = json.loads((PLUGIN_DIR / 'data/presets.json').read_bytes())
            for preset in presets:
                preset['base_preset_hash'] = preset_hash(preset)
            data = {
                'schema_version': 1,
                'active_preset_id': None,
                'free_mode_snapshot': None,
                'presets': presets,
            }
        else:
            try:
                data = yaml.safe_load(self.path.read_text(encoding='utf-8'))
            except (yaml.YAMLError, UnicodeError) as error:
                raise BagelRouteConfigError('快捷配置文件 presets.yml 已损坏') from error
        self._validate(data, restoring=restoring)
        return data

    @serialized
    def install(self, presets: list[dict]) -> None:
        data = self.load()
        data['presets'] = deepcopy(presets)
        for preset in data['presets']:
            preset['base_preset_hash'] = preset_hash(preset)
        self._validate(data)
        catalog = self.store.load_assets()
        for preset in data['presets']:
            self._check_refs(preset, catalog)
        write_yaml(self.path, data)

    @staticmethod
    def _find(data: dict, preset_id: str) -> dict:
        for preset in data['presets']:
            if preset['id'] == preset_id:
                return preset
        raise ValueError('预设不存在')

    def modified(self, current: dict) -> bool:
        data = self.load()
        if data['active_preset_id'] is None:
            return False
        preset = self._find(data, data['active_preset_id'])
        actual = {k: current[k] for k in SETTINGS}
        if preset['difficulty'] is None:
            if (
                data.get('inherited_difficulty', actual['difficulty'])
                != actual['difficulty']
            ):
                return True
            actual['difficulty'] = None
        actual['strategy_defaults'] = {
            k: current['strategy_defaults'].get(k) for k in preset['strategy_defaults']
        }
        return preset_hash(actual) != preset['base_preset_hash']

    @serialized
    def reset(self, current: dict, **options) -> PresetResult:
        return self.apply(self.load()['active_preset_id'], current, **options)

    @contextmanager
    def applying(
        self, preset_id: str | None, current: dict, **options
    ) -> Iterator[PresetResult]:
        """调用方在作用域内落配，失败时抛出异常以恢复预设选择和底稿。"""
        with _store_lock:
            data = self.load(restoring=preset_id is None)
            result = self._prepare(data, preset_id, current, **options)
            yield result
            if not result.requires_confirmation:
                write_yaml(self.path, data)

    @serialized
    def apply(
        self,
        preset_id: str | None,
        current: dict,
        *,
        confirm_buy: bool | None = None,
        buy_keycard_limit: int | None = None,
    ) -> PresetResult:
        """None 请求确认，True 开启买卡，False 仅应用其余配置。"""
        with self.applying(
            preset_id,
            current,
            confirm_buy=confirm_buy,
            buy_keycard_limit=buy_keycard_limit,
        ) as result:
            return result

    def _prepare(
        self,
        data: dict,
        preset_id: str | None,
        current: dict,
        *,
        confirm_buy: bool | None = None,
        buy_keycard_limit: int | None = None,
    ) -> PresetResult:
        before = deepcopy({k: current[k] for k in SETTINGS})
        _check_settings(before, free=True)
        active = data['active_preset_id']
        inherited = data.pop('inherited_difficulty', None)
        if preset_id is None:
            name = '自由配置'
            target = data['free_mode_snapshot'] if active is not None else before
        else:
            preset = self._find(data, preset_id)
            name = preset['name']
            self._check_refs(preset, self.store.load_assets())
            target = deepcopy({k: preset[k] for k in SETTINGS})
            if target['difficulty'] is None:
                target['difficulty'] = (
                    inherited
                    if active == preset_id and inherited
                    else before['difficulty']
                )
                data['inherited_difficulty'] = target['difficulty']
            target['strategy_defaults'] = {
                **before['strategy_defaults'],
                **target['strategy_defaults'],
            }
            if (
                target['mode'] == 'run'
                and 'auto_buy_keycard' in before['strategy_defaults']
            ):
                target['strategy_defaults']['auto_buy_keycard'] = False
            if active is None:
                data['free_mode_snapshot'] = before
        _check_settings(target, free=True)
        if confirm_buy is False and target['strategy_defaults'].get('auto_buy_keycard'):
            target['strategy_defaults']['auto_buy_keycard'] = False
        if target['difficulty'] not in map_difficulties(target['map_id']):
            raise ValueError(f'{target["map_id"]}不支持该难度：{target["difficulty"]}')
        if target['strategy_defaults'].get('auto_buy_keycard') and not before[
            'strategy_defaults'
        ].get('auto_buy_keycard'):
            if type(confirm_buy) is not bool:
                limit = (
                    self.config.buy_keycard_limit
                    if self.config is not None
                    else buy_keycard_limit
                )
                if limit is None:
                    limit = current.get('buy_keycard_limit')
                if limit is not None and (
                    type(limit) is not int or not 1 <= limit <= KEYCARD_BUY_LIMIT_MAX
                ):
                    raise ValueError('买卡上限无效')
                hint = (
                    f'当前买卡上限为 {limit} 张'
                    if limit is not None
                    else '请先读取当前买卡上限'
                )
                return PresetResult(
                    None,
                    True,
                    f'「{name}」自动买卡会消耗齿轮硬币，{hint}。开启买卡并应用，或仅应用并保持买卡关闭。',
                    limit,
                    name,
                )
            target['strategy_defaults']['auto_buy_keycard'] = confirm_buy
        data['active_preset_id'] = preset_id
        if preset_id is None:
            data['free_mode_snapshot'] = None
        self._validate(data, restoring=preset_id is None)
        return PresetResult(deepcopy(target), preset_name=name)


class BagelPresetManager:
    """协调真实配置、路线槽位和预设文件。所有读改写共用路线存储锁。"""

    def __init__(self, config: BagelConfig, store: BagelRouteStore):
        self.config = config
        self.presets = PresetStore(store, config)
        self.store = self.presets.store

    def _snapshot(self, catalog: BagelRouteCatalog, scope: dict | None = None) -> dict:
        # 自由底稿覆盖全部地图。比较预设时只取该地图和模式实际控制的槽位。
        refs = []
        for spawn in catalog.spawns:
            if scope and (
                scope['mode'] != 'run'
                or scope['map_id'] != spawn.map_id
                or spawn.rally_only
            ):
                continue
            ref = catalog.active_ref(spawn.spawn_id)
            if ref:
                refs.append(ref.to_dict())
        for room in catalog.rooms:
            if scope and (scope['mode'] != 'keycard' or scope['map_id'] != room.map_id):
                continue
            selection = catalog.keycard.get(room.room_id)
            if selection:
                refs.extend(
                    ref.to_dict()
                    for ref in [selection.room, *selection.entries.values()]
                    if ref
                )
        return {
            'map_id': self.config.map_name,
            'mode': self.config.mode,
            'difficulty': self.config.difficulty,
            'keycard_rooms': self.config.keycard_rooms,
            'enabled_refs': refs,
            'strategy_defaults': {
                key: getattr(self.config, key)
                for key in sorted(STRATEGIES | {'auto_buy_keycard'})
            },
        }

    @serialized
    def snapshot(self) -> dict:
        return self._snapshot(self.store.load_catalog(read_only=True))

    @serialized
    def is_preset_modified(self) -> bool:
        data = self.presets.load(restoring=True)
        active = data['active_preset_id']
        if active is None:
            return False
        preset = next((item for item in data['presets'] if item['id'] == active), None)
        if preset is None:
            return True
        catalog = self.store.load_catalog(read_only=True)
        current = self._snapshot(catalog, preset)
        if preset['mode'] == 'run' and self.config.auto_buy_keycard:
            return True
        if any(
            catalog.resolve(BagelRouteRef.from_dict(raw)) is None
            for raw in preset['enabled_refs']
        ):
            return True
        return self.presets.modified(current)

    @staticmethod
    def _select(catalog: BagelRouteCatalog, target: dict, *, restoring: bool) -> None:
        map_id, mode = target['map_id'], target['mode']
        for spawn in catalog.spawns:
            if restoring or (
                mode == 'run' and spawn.map_id == map_id and not spawn.rally_only
            ):
                catalog.active[spawn.spawn_id] = None
        for room in catalog.rooms:
            if restoring or (mode == 'keycard' and room.map_id == map_id):
                selection = catalog.keycard.setdefault(
                    room.room_id, BagelKeycardSelection()
                )
                selection.room = None
                selection.entries = dict.fromkeys(selection.entries)
        slots = set()
        for raw in target['enabled_refs']:
            ref = BagelRouteRef.from_dict(raw)
            room_id, spawn_id = catalog.binding(ref)
            if (room_id, spawn_id) in slots:
                raise ValueError('同一位置不能同时开启多条路线')
            slots.add((room_id, spawn_id))
            if room_id is None:
                catalog.active[spawn_id] = ref
            elif spawn_id is None:
                catalog.keycard[room_id].room = ref
            else:
                catalog.keycard[room_id].entries[spawn_id] = ref
        if restoring:
            return
        if mode == 'run':
            if target['keycard_rooms'] or target['strategy_defaults'].get(
                'auto_buy_keycard'
            ):
                raise ValueError('跑刀预设不能使用房卡或自动买卡')
            catalog.validate_run_selection(map_id, target['difficulty'])
            return
        for room_id in target['keycard_rooms']:
            problem = catalog.keycard_problem(room_id)
            if problem:
                raise ValueError(problem)
            selection = catalog.keycard_selection(room_id)
            if not any(
                spawn.map_id == map_id
                and spawn.appears_in(KEYCARD_DIFFICULTY)
                and selection.entries.get(spawn.spawn_id)
                for spawn in catalog.spawns
            ):
                raise ValueError(f'房间 {room_id} 没有可用入口')

    @serialized
    def apply(
        self,
        preset_id: str | None,
        *,
        confirm_auto_buy: bool = False,
        keep_auto_buy_off: bool = False,
        ignore_invalid: bool | tuple[BagelRouteRef, ...] = False,
    ) -> PresetResult:
        """首次切换保存全图底稿，确认未完成时三份文件均保持原状。"""
        if confirm_auto_buy is True and keep_auto_buy_off is True:
            raise ValueError('买卡选项冲突')
        decision = None
        if confirm_auto_buy is True:
            decision = True
        elif keep_auto_buy_off is True:
            decision = False
        catalog = self.store.load_catalog(read_only=True)
        current = self._snapshot(catalog)
        invalid = []
        if preset_id is None:
            saved = self.presets.load(restoring=True)
            if saved['active_preset_id'] is None:
                return PresetResult(current, preset_name='自由配置')
            for raw in saved['free_mode_snapshot']['enabled_refs']:
                ref = BagelRouteRef.from_dict(raw)
                try:
                    catalog.binding(ref)
                except BagelRouteConfigError:
                    invalid.append(ref)
            if invalid and ignore_invalid is not True and ignore_invalid != tuple(invalid):
                return PresetResult(
                    None, True, f'自由配置有 {len(invalid)} 条路线已失效。关闭这些路线并恢复其余设置？',
                    invalid_refs=tuple(invalid),
                )
        original = self.config.data
        config_path = Path(self.config.file_path)
        paths = [config_path, self.store.settings_path, self.presets.path]
        try:
            with (
                file_transaction(paths),
                self.presets.applying(
                    preset_id, current, confirm_buy=decision
                ) as result,
            ):
                if result.requires_confirmation:
                    return result
                target = result.settings
                if invalid:
                    target['enabled_refs'] = [
                        raw for raw in target['enabled_refs'] if BagelRouteRef.from_dict(raw) not in invalid
                    ]
                self._select(catalog, target, restoring=preset_id is None)
                # 始终只合并六项受控设置；旧单房间配置仍按原有读取规则兼容。
                updated = deepcopy(original)
                updated.update(
                    map=target['map_id'],
                    mode=target['mode'],
                    difficulty=target['difficulty'],
                    keycard_rooms=list(target['keycard_rooms']),
                    **target['strategy_defaults'],
                )
                self.config.data = updated
                write_yaml(config_path, updated)
                invalidate_cache(self.config.file_path)
                self.store._write_settings(catalog.active, catalog.keycard)
            return result
        except Exception:
            self.config.data = original
            invalidate_cache(self.config.file_path)
            raise

    @serialized
    def reset(self, **options) -> PresetResult:
        return self.apply(self.presets.load()['active_preset_id'], **options)

    @serialized
    def choices(self) -> dict:
        data = self.presets.load(restoring=True)
        return {
            'active_preset_id': data['active_preset_id'],
            'modified': self.is_preset_modified(),
            'presets': [
                {'id': None, 'name': '自由配置（我的自定义）'},
                *data['presets'],
            ],
        }

    @serialized
    def route_summary(
        self, map_id: str | None = None, mode: str | None = None
    ) -> list[dict]:
        catalog = self.store.load_catalog(read_only=True)
        rows = []
        for route in catalog.all_routes():
            if (route.map_id, route.mode) != (
                map_id or self.config.map_name,
                mode or self.config.mode,
            ):
                continue
            spawn = catalog.spawn(route.spawn_id)
            if route.role == 'segment' or (spawn and spawn.rally_only):
                continue
            try:
                room_id, spawn_id = catalog.binding(route.ref)
            except BagelRouteConfigError:
                continue
            rows.append(
                {
                    'ref': route.ref.to_dict(),
                    'name': route.name,
                    'active': catalog.is_active(route),
                    'room_id': room_id,
                    'spawn_id': spawn_id,
                    'points': len(route.points),
                }
            )
        return rows

    @serialized
    def set_enabled(self, ref: BagelRouteRef, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ValueError('开启状态必须为布尔值')
        catalog = self.store.load_catalog(read_only=True)
        room_id, spawn_id = catalog.binding(ref)
        if not enabled and not catalog.is_active(catalog.resolve(ref)):
            return
        target = ref if enabled else None
        if room_id:
            self.store.set_keycard_route(room_id, spawn_id, target)
        else:
            self.store.set_active_route(spawn_id, target)
