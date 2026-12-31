"""红色（Z 级）贵重物品静态数据表加载器（纯标准库，供配置、统计、设置页与视觉模块共用）。"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .defs import PLUGIN_DIR

RED_VALUABLES_PATH: Path = PLUGIN_DIR / 'data' / 'red_valuables.json'
"""红色贵重物品只读静态数据表路径。"""

ALLOWED_RED_VALUABLE_MAPS: tuple[str, ...] = ('', '城郊幻境', '雅努斯幻境', '黑水基地', '拉力')
"""红色贵重物品允许的地图枚举值（空字符串表示跨图通用）。"""

_REQUIRED_FIELDS: frozenset[str] = frozenset({'name', 'value', 'map'})
_NORMALIZE_RE: re.Pattern[str] = re.compile(r'[\W_]+')


@dataclass(frozen=True)
class RedValuable:
    """单条红色（Z 级）贵重物品静态记录。"""

    name: str
    value: int
    map: str


def normalize_red_name(text: str) -> str:
    """统一归一化物品名称：NFKC 折算全半角并去除空白与标点，折叠大小写。"""
    normalized = unicodedata.normalize('NFKC', text)
    return _NORMALIZE_RE.sub('', normalized).casefold()


def _validate_red_valuables(raw: object) -> tuple[RedValuable, ...]:
    """严格校验静态数据表：非空对象数组、3 字段白名单、正整数价值、价值非增序、受控地图枚举、无重名且归一化零碰撞。"""
    if not isinstance(raw, list) or not raw:
        raise ValueError('red_valuables.json 必须是非空对象数组')
    seen_raw: set[str] = set()
    seen_keys: dict[str, str] = {}
    items: list[RedValuable] = []
    for index, entry in enumerate(raw):
        if type(entry) is not dict or set(entry.keys()) != _REQUIRED_FIELDS:
            raise ValueError(f'red_valuables.json 第 {index + 1} 项必须仅包含 name、value、map 三个字段')
        name = entry['name']
        value = entry['value']
        map_name = entry['map']
        if type(name) is not str:
            raise ValueError(f'red_valuables.json 第 {index + 1} 项 name 必须是字符串')
        if not name or name != name.strip() or '\n' in name or '\r' in name:
            raise ValueError(f'red_valuables.json 第 {index + 1} 项 name 为空或含首尾空白/换行：{name!r}')
        if type(value) is not int or value <= 0:
            raise ValueError(f'red_valuables.json 第 {index + 1} 项 value 必须是正整数：{value!r}')
        if type(map_name) is not str or map_name not in ALLOWED_RED_VALUABLE_MAPS:
            raise ValueError(f'red_valuables.json 第 {index + 1} 项 map 不在允许枚举内：{map_name!r}')
        if name in seen_raw:
            raise ValueError(f'red_valuables.json 包含重复名称：{name}')
        key = normalize_red_name(name)
        if not key:
            raise ValueError(f'red_valuables.json 名称归一化后为空：{name}')
        if key in seen_keys:
            raise ValueError(f'red_valuables.json 名称归一化碰撞：{seen_keys[key]} 与 {name}')
        if items and items[-1].value < value:
            raise ValueError(f'red_valuables.json 第 {index + 1} 项价值高于前一项：必须按价值从高到低排列')
        seen_raw.add(name)
        seen_keys[key] = name
        items.append(RedValuable(name=name, value=value, map=map_name))
    return tuple(items)


@lru_cache(maxsize=1)
def load_red_valuables() -> tuple[RedValuable, ...]:
    """从插件自带只读快照加载全部红色贵重物品静态记录。"""
    raw = json.loads(RED_VALUABLES_PATH.read_text(encoding='utf-8'))
    return _validate_red_valuables(raw)


@lru_cache(maxsize=1)
def load_red_valuable_names() -> tuple[str, ...]:
    """从插件自带只读快照加载全部红色贵重物品完整名称（向后兼容接口）。"""
    return tuple(item.name for item in load_red_valuables())
