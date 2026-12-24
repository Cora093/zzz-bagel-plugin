"""官方快捷预设。调用方提供当前配置，确认后取得新的六项配置。"""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import yaml

from ..defs import DIFFICULTIES, KEYCARD_BUY_LIMIT_MAX, MAPS, MODES, map_difficulties
from .route_model import BagelRouteRef
from .route_schema import canonical, check_id, digest, envelope, fields, strings
from .route_store import (
    BagelRouteCatalog,
    BagelRouteStore,
    _store_lock,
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


class PresetStore:
    def __init__(self, store: BagelRouteStore, config: BagelConfig | None = None):
        self.store = store
        self.config = config
        self.path = store.data_dir / 'presets.yml'

    def _validate(self, data: dict, *, restoring: bool = False) -> None:
        fields(
            data,
            {'schema_version', 'active_preset_id', 'free_mode_snapshot', 'presets'},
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
            if route.keycard and route.keycard.room_id not in preset['keycard_rooms']:
                raise ValueError('预设引用的房间未选中')

    @serialized
    def load(self, *, restoring: bool = False) -> dict:
        if not self.path.exists():
            return {
                'schema_version': 1,
                'active_preset_id': None,
                'free_mode_snapshot': None,
                'presets': [],
            }
        data = yaml.safe_load(self.path.read_text(encoding='utf-8'))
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
            original = (
                self.load(restoring=preset_id is None) if self.path.exists() else None
            )
            result = self.apply(preset_id, current, **options)
            try:
                yield result
            except Exception:
                if not result.needs_confirmation:
                    if original is None:
                        self.path.unlink(missing_ok=True)
                    else:
                        write_yaml(self.path, original)
                raise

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
        data = self.load(restoring=preset_id is None)
        before = deepcopy({k: current[k] for k in SETTINGS})
        _check_settings(before, free=True)
        active = data['active_preset_id']
        if preset_id is None:
            target = data['free_mode_snapshot'] if active is not None else before
        else:
            preset = self._find(data, preset_id)
            self._check_refs(preset, self.store.load_assets())
            target = deepcopy({k: preset[k] for k in SETTINGS})
            target['difficulty'] = target['difficulty'] or before['difficulty']
            target['strategy_defaults'] = {
                **before['strategy_defaults'],
                **target['strategy_defaults'],
            }
            if active is None:
                data['free_mode_snapshot'] = before
        _check_settings(target, free=True)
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
                    f'自动买卡会消耗齿轮硬币，{hint}。开启买卡并应用，或仅应用并保持买卡关闭。',
                    limit,
                )
            target['strategy_defaults']['auto_buy_keycard'] = confirm_buy
        data['active_preset_id'] = preset_id
        if preset_id is None:
            data['free_mode_snapshot'] = None
        self._validate(data, restoring=preset_id is None)
        write_yaml(self.path, data)
        return PresetResult(deepcopy(target))
