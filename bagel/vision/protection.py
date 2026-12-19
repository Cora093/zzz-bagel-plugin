"""按结算格的图标保护物品。名单独立于出售方案，读取异常时禁止出售。"""

from pathlib import Path

import cv2
import numpy as np

from ..defs import get_plugin_data_dir
from .item_vision import (
    STACK_ICON_HALF,
    STACK_WINDOW_HALF,
    icon_match_score,
    icon_patch,
)


def protection_dir(ctx) -> Path:
    return get_plugin_data_dir(ctx) / 'protected_items'


def load_icons(ctx) -> dict[Path, np.ndarray]:
    folder = protection_dir(ctx)
    try:
        files = sorted(folder.iterdir())
    except FileNotFoundError:
        return {}
    icons = {}
    for path in files:
        if path.suffix.lower() != '.png':
            continue
        data = path.read_bytes()
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
        if image is None or image.shape != (2 * STACK_ICON_HALF, 2 * STACK_ICON_HALF, 3):
            raise ValueError(f'无法读取保护图标 {path.name}')
        icons[path] = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
    return icons


def is_protected(screen, center, icons) -> bool:
    if not icons:
        return False
    window = icon_patch(screen, center, STACK_WINDOW_HALF)
    # 保护优先，容忍轻微动画、压缩和缩放误差。无法裁剪的格子不卖。
    return window is None or any(icon_match_score(icon, window) >= 0.80 for icon in icons)
