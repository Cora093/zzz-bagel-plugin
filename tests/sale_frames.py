"""出售回放只缓存解码结果，修改像素前取独立副本。"""

from functools import cache
from pathlib import Path

import numpy as np
from one_dragon.utils import cv2_utils


@cache
def _original(name: str) -> np.ndarray:
    path = Path(__file__).resolve().parents[1] / 'docs/materials/screens' / f'{name}.webp'
    image = cv2_utils.read_image(str(path))
    image.setflags(write=False)
    return image


def sale_frame(name: str) -> np.ndarray:
    return _original(name).copy()
