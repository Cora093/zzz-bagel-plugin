"""按名称保护。只有与计划类型、品质一致且可唯一辨认的非保护物品才能出售。"""

import json
from collections import Counter
from dataclasses import replace
from functools import cache
from hashlib import sha256
from io import BytesIO
from uuid import uuid4

import cv2
import numpy as np
from one_dragon.utils.log_utils import log

from ..defs import PLUGIN_DIR, SELL_DISK
from .protection import protection_dir
from .sale_preview import PREVIEW_CENTERS, identify_preview_quality
from .slots import slot_occupied

_ROOT = PLUGIN_DIR / 'assets' / 'game_data' / 'bagel'
_TYPES = {'背包': '装备', '抗蚀器': '装备', '异体刃': '装备', '迷宫存盘': SELL_DISK}
TASK_GROUP = '【全部任务道具及委托物品】'


def _read(name, digest):
    data = (_ROOT / name).read_bytes()
    if name.endswith('.json'):
        data = data.replace(b'\r\n', b'\n')
    if sha256(data).hexdigest() != digest:
        raise ValueError('物品库校验失败，请重新安装完整插件')
    return data


@cache
def catalog():
    data = _read('item_names.json', 'a92365d7f2a881b0f2075d5d57ea192ce93d77e17af0d0da62ae4b5198beb17f')
    return tuple(tuple(row) for row in json.loads(data))


@cache
def choices():
    return frozenset([TASK_GROUP, *(row[1] for row in catalog())])


def load_names(ctx):
    path = protection_dir(ctx) / 'names.json'
    try:
        data = json.loads(path.read_bytes())
    except FileNotFoundError:
        return frozenset()
    if not isinstance(data, list) or any(not isinstance(x, str) or x not in choices() for x in data):
        raise ValueError('保护名单包含无效名称，已阻止出售')
    return frozenset(data)


def save_names(ctx, names):
    if not set(names) <= choices():
        raise ValueError('名称不在本地物品库中')
    folder = protection_dir(ctx)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f'{uuid4().hex}.tmp'
    tmp.write_text(json.dumps(sorted(set(names)), ensure_ascii=False), encoding='utf8')
    tmp.replace(folder / 'names.json')


@cache
def _features():
    data = _read('item_features.npz', '5920b271e65346574b23d9ebf59eedc61d912ce47f5e35246c5d32f8a877b95b')
    with np.load(BytesIO(data), allow_pickle=False) as archive:
        icons = archive['icons'][:, 5:27, 5:27].astype(np.float32)
    rgb = icons[:, :, :, :3].reshape(len(icons), -1)
    mask = np.repeat(icons[:, :, :, 3].reshape(len(icons), -1) > 190, 3, axis=1).astype('f')
    return mask, (rgb * rgb * mask).sum(1)[:, None], 2 * mask * rgb, mask.sum(1)


def identify(screen, center, preview=False):
    """比对中心不透明像素。相近候选、缺乏有效纹理和跨版本差异均按未知处理。"""
    w, h = (57, 65) if preview else (50, 60)
    x, y = center.tuple()
    card = screen[y-h:y+h, x-w:x+w]
    if card.shape != (2*h, 2*w, 3):
        return None
    if preview:
        card = cv2.resize(card, (100, 120))
    mask, energy, weighted, counts = _features()
    patches = np.array([
        cv2.resize(card[j-s:j+s, i-s:i+s], (32, 32), interpolation=cv2.INTER_AREA)[5:27, 5:27]
        for s in range(29, 42, 2) for j in range(44, 57, 2) for i in range(46, 55, 2)
    ], dtype='f').reshape(-1, mask.shape[1])
    error = (energy + mask @ (patches**2).T - weighted @ patches.T) / counts.clip(1)[:, None]
    error[counts < 380] = np.inf
    scores = np.sqrt(error.clip(0).min(1))
    best, second = scores.argsort()[:2]
    if scores[best] > 32 or scores[second] - scores[best] < 9:
        return None
    return int(best)


def permitted(feature, quality, names, item_type=None):
    if feature is None:
        return False
    matches = [row for row in catalog() if row[4] == feature]
    if len(matches) != 1:
        return False
    _, name, category, grade, _ = matches[0]
    if name in names or category == '任务道具' or '[委托]' in name or grade != quality:
        return False
    if item_type is not None and _TYPES.get(category, category) != item_type:
        return False
    # 缺少图标的蓝图不能通过排除法确定身份。
    return category != '蓝图'


def filter_named(screen, planned, names):
    if not names:
        return planned
    kept = []
    for slot in planned:
        feature = identify(screen, slot.center)
        if permitted(feature, slot.quality, names, slot.item_type):
            kept.append(replace(slot, feature=feature))
        else:
            log.info('贝果保留 %s：受保护或无法唯一确认物品', slot.label)
    return tuple(kept)


def check_preview(ctx, screen, planned):
    names = load_names(ctx)
    if not names and all(slot.feature is None for slot in planned):
        return True
    expected = Counter((slot.feature, slot.quality) for slot in planned)
    actual = Counter()
    for center in PREVIEW_CENTERS:
        if not slot_occupied(screen, center):
            continue
        feature = identify(screen, center, preview=True)
        quality = identify_preview_quality(screen, center)
        if not permitted(feature, quality, names):
            return False
        actual[feature, quality] += 1
    return actual == expected
