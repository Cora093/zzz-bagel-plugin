"""读插件自带的模板图并做匹配，不经过主仓的全局模板库。

模板放在 ``assets/template/bagel/<模板 id>/``，跟着插件目录走：
插件装在两层目录里、换一台机器，都照样读得到。
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

from cv2.typing import MatLike
from one_dragon.utils import cv2_utils
from one_dragon.utils.log_utils import log

from ..defs import PLUGIN_DIR

TEMPLATE_ROOT: Path = PLUGIN_DIR / 'assets' / 'template' / 'bagel'
"""插件自带模板根目录，按模板 id 分文件夹。"""


@cache
def load_template(template_id: str) -> tuple[MatLike, MatLike | None] | None:
    """读模板原图与掩码，同一个模板只读一次。

    Args:
        template_id: 模板 id，对应模板根目录下的子文件夹。

    Returns:
        (原图, 掩码)；缺原图时返回 None，掩码缺失时第二项为 None。
    """
    directory = TEMPLATE_ROOT / template_id
    raw = cv2_utils.read_image(str(directory / 'raw.png'))
    if raw is None:
        log.warning('缺少插件模板：%s', directory)
        return None
    return raw, cv2_utils.read_image(str(directory / 'mask.png'))
