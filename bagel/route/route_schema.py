"""路线、流程链、预设、分享包共用的格式约束。"""

import hashlib
import json
import re
from typing import Any

ENVELOPE = {'schema_version', 'id', 'name', 'meta', 'requires', 'extensions'}
ID_PATTERN = re.compile(r'(?!.*\.\.)[\w-](?:[\w.-]{0,126}[\w-])?')
# 这两个历史标识已写入玩家的路线开关，只对默认路线及其引用保留兼容。
LEGACY_DEFAULT_IDS = ('设备检修站 D23-默认', '设备检修站 TOPS-默认')
CUSTOM_ID_PATTERN = re.compile(r'custom_[0-9a-z_]{1,48}')
CAPABILITIES = {'transfer.elevator'}


def canonical(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(',', ':'),
        allow_nan=False,
    )


def digest(value: Any) -> str:
    return 'sha256:' + hashlib.sha256(canonical(value).encode()).hexdigest()


def fields(value: Any, required: set[str], optional: set[str] | None = None) -> None:
    if not isinstance(value, dict):
        raise ValueError('字段必须为对象')
    missing = required - value.keys()
    extra = value.keys() - required - (optional or set())
    if missing or extra:
        raise ValueError(f'缺少字段 {missing} 或未知字段 {extra}')


def check_id(value: Any, *, default_route: bool = False) -> str:
    if default_route and value in LEGACY_DEFAULT_IDS:
        return value
    if (
        not isinstance(value, str)
        or not ID_PATTERN.fullmatch(value)
        or value != value.strip()
    ):
        raise ValueError(f'标识不合法：{value}')
    return value


def strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def envelope(
    data: dict,
    version: int,
    keys: set[str],
    *,
    pack: bool = False,
    default_route: bool = False,
) -> None:
    fields(data, keys | {'id', 'name', 'schema_version'}, ENVELOPE)
    if type(data['schema_version']) is not int or data['schema_version'] != version:
        raise ValueError('不支持的文件版本')
    check_id(data['id'], default_route=default_route)
    if not isinstance(data['name'], str) or not data['name'].strip():
        raise ValueError('名称不能为空')
    requires = data.get('requires', [])
    if not strings(requires) or set(requires) - CAPABILITIES:
        raise ValueError(f'不支持的能力：{requires}')
    if not isinstance(data.get('extensions', {}), dict):
        raise ValueError('扩展必须为对象')
    meta = data.get('meta', {})
    allowed = {'summary', 'tags', 'author', 'source', 'created_at', 'updated_at'}
    if pack:
        allowed.update({'homepage_url', 'cloud'})
    fields(meta, set(), allowed)
    if not strings(meta.get('tags', [])):
        raise ValueError('标签必须为字符串数组')
    for key in meta.keys() - {'source', 'tags', 'cloud'}:
        if not isinstance(meta[key], str):
            raise ValueError(f'{key} 必须为字符串')
    if 'source' in meta:
        fields(meta['source'], {'pack_id', 'version'})
        check_id(meta['source']['pack_id'])
        if not isinstance(meta['source']['version'], str):
            raise ValueError('来源版本无效')
    if 'cloud' in meta:
        fields(meta['cloud'], set(), {'listing_id', 'published_at', 'parent_pack_id'})
        if not strings(list(meta['cloud'].values())):
            raise ValueError('云端来源无效')


def check_anchors(anchors: dict) -> None:
    fields(anchors, {'start', 'end'})
    for value in anchors.values():
        if value is None:
            continue
        if not isinstance(value, str):
            raise ValueError('锚点标识无效')
        prefix, sep, name = value.partition(':')
        if sep and prefix not in ('spawn', 'keycard_room', 'anchor'):
            raise ValueError('锚点类型无效')
        check_id(name if sep else value)


def coordinate(value: Any) -> float:
    if type(value) not in (int, float) or not -4000 <= value <= 4000:
        raise ValueError(f'坐标越界：{value}')
    return value
