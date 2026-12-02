"""邦邦卡包（3.4）的画面几何与读数解析。

卡包在备战仓库、结算仓库左下角的钥匙按钮里打开，按地图分页汇总全部门禁卡的持有张数，
张数包含仓库与安全箱里的卡。坐标取自 1920×1080 实机截图，截图见 docs/materials/keycard/keycard_pack_blackwater.webp。
"""

from __future__ import annotations

import re

from one_dragon.base.geometry.point import Point
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.utils import str_utils

FILTER_ALL_POS: Point = Point(1100, 50)
"""仓库网格上方类型筛选的「全部」。"""
PACK_BUTTON_POS: Point = Point(116, 1025)
"""仓库页左下角的钥匙按钮，点它打开卡包。"""
PACK_CLOSE_POS: Point = Point(1525, 237)
"""卡包右上角的关闭按钮。"""
MAP_TAB_POS: dict[str, Point] = {
    '城郊幻境': Point(488, 481),
    '雅努斯幻境': Point(488, 553),
    '黑水基地': Point(488, 625),
}
"""卡包左栏的地图页签中心。"""
CELL_XS: tuple[int, ...] = (720, 846, 972, 1099)
"""卡包每页卡格 4 列的格心横坐标。"""
CELL_YS: tuple[int, ...] = (468, 618)
"""卡包每页卡格 2 行的图标中心纵坐标；每页最多 8 格（黑水基地正好 8 格）。"""
CELL_COUNT: int = len(CELL_XS) * len(CELL_YS)
DETAIL_TITLE_RECT: Rect = Rect(1200, 400, 1440, 445)
"""点中卡格后，右侧详情的卡名；右边是卡面图标，不进范围。"""
_COUNT_HALF_WIDTH: int = 45
_COUNT_TOP: int = 48
_COUNT_BOTTOM: int = 80


def cell_center(index: int) -> Point:
    """第 ``index`` 个卡格（从左到右、从上到下，从 0 起）的图标中心。"""
    if not 0 <= index < CELL_COUNT:
        raise ValueError(f'卡格序号超出范围：{index}')
    return Point(CELL_XS[index % len(CELL_XS)], CELL_YS[index // len(CELL_XS)])


def count_rect(index: int) -> Rect:
    """第 ``index`` 个卡格下方的持有张数文字区域。"""
    center = cell_center(index)
    return Rect(center.x - _COUNT_HALF_WIDTH, center.y + _COUNT_TOP,
                center.x + _COUNT_HALF_WIDTH, center.y + _COUNT_BOTTOM)


def parse_pack_count(text: str) -> int | None:
    """从卡格下方的文字读出持有张数；空格显示「EMPTY」、读不到数字时返回 None。"""
    match = re.fullmatch(r'\D*?(\d{1,3})\D*', text.replace(' ', ''))
    if match is None or 'EMPTY' in text.upper():
        return None
    return int(match.group(1))


def title_matches(title: str, name: str) -> bool:
    """详情里的卡名与房间名一致：允许 OCR 错漏一个字，不允许多出别的房间名。"""
    compact = ''.join(title.split())
    if not compact:
        return False
    common = str_utils.longest_common_subsequence_length(name, compact)
    return common >= len(name) - 1 and len(compact) <= len(name) + 2
