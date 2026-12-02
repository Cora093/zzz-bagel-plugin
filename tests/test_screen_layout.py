"""主页面与选图页的区域坐标：3.4 实机画面上的文字框必须落在对应区域内，并能按区域文字命中。

文字框是对 ``docs/materials/screens/`` 下参考帧跑项目 OCR 得到的结果，这里写成固定数据，
测试不跑 OCR。区域改坐标或改文字后，用参考帧重新核对再更新这里。
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from one_dragon.utils import str_utils

SCREEN_DIR = Path(__file__).resolve().parents[1] / 'bagel/screen_info'

# (画面, 区域): (OCR 读到的文字, 文字框 x1, y1, x2, y2)
OBSERVED: dict[tuple[str, str], tuple[str, tuple[int, int, int, int]]] = {
    # hub_main.webp
    ('贝果计划-主页面', '标题'): ('赛季委托', (1484, 208, 1586, 240)),
    ('贝果计划-主页面', '前往空洞'): ('前往空洞', (1358, 881, 1474, 915)),
    ('贝果计划-主页面', '仓储枢纽'): ('仓储枢纽', (166, 752, 264, 780)),
    ('贝果计划-主页面', '商店'): ('商店', (1552, 461, 1604, 492)),
    # hub_season_notice.webp
    ('贝果计划-主页面', '公告标题'): ('迷宫诡域:暗狱求生', (260, 250, 558, 290)),
    ('贝果计划-主页面', '公告页签'): ('基建', (1366, 238, 1420, 268)),
    ('贝果计划-主页面', '公告关闭'): ('关闭', (794, 816, 860, 854)),
    # hub_tutorial_prompt.webp
    ('贝果计划-主页面', '新人引导'): ('点击[屏幕高亮处]打开新人指南', (1438, 107, 1756, 135)),
    # map_janus_high_risk.webp
    ('贝果-选图', '前往备战'): ('前往备战', (1552, 939, 1658, 975)),
    ('贝果-选图', '雅努斯'): ('雅努斯幻境', (282, 514, 420, 550)),
    ('贝果-选图', '城郊幻境'): ('城郊幻境', (296, 298, 408, 334)),
    ('贝果-选图', '选中地图'): ('雅努斯幻境', (650, 206, 786, 240)),
    ('贝果-选图', '常规'): ('常规', (1184, 135, 1248, 173)),
    ('贝果-选图', '困难'): ('困难', (1378, 135, 1442, 173)),
    ('贝果-选图', '高危'): ('高危', (1570, 127, 1634, 167)),
    ('贝果-选图', '推荐价值'): ('258000', (1318, 939, 1424, 973)),
}

# 不该命中的文字：同一位置在别的画面上读到的内容。
NOT_MATCH: list[tuple[str, str, str]] = [
    # 3.4 主页面左上已不再显示「迷宫诡域」标题，标题改认「赛季委托」。
    ('贝果计划-主页面', '标题', '新人指南'),
    # 引导提示第一行出现在同一区域上方，不能被当成主页面文字。
    ('贝果计划-主页面', '新人引导', '赛季委托'),
]


def _areas() -> dict[tuple[str, str], dict]:
    """读出全部画面定义，按 (画面, 区域) 索引。"""
    areas = {}
    for path in SCREEN_DIR.glob('*.yml'):
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
        for area in data['area_list']:
            areas[(data['screen_name'], area['area_name'])] = area
    return areas


AREAS = _areas()


@pytest.mark.parametrize('key', list(OBSERVED), ids=lambda key: '/'.join(key))
def test_observed_text_inside_area(key: tuple[str, str]) -> None:
    """3.4 画面上的文字框完整落在区域内；有区域文字的按区域的 LCS 门槛命中。"""
    area = AREAS[key]
    text, (x1, y1, x2, y2) = OBSERVED[key]
    left, top, right, bottom = area['pc_rect']
    assert left <= x1 and top <= y1 and x2 <= right and y2 <= bottom, (key, area['pc_rect'])
    if area.get('text') and key != ('贝果-选图', '选中地图'):
        assert str_utils.find_by_lcs(area['text'], text, percent=area.get('lcs_percent', 0.7))


@pytest.mark.parametrize(('screen', 'name', 'text'), NOT_MATCH)
def test_area_rejects_other_text(screen: str, name: str, text: str) -> None:
    """区域文字不会被同位置的其他文字命中。"""
    area = AREAS[(screen, name)]
    assert not str_utils.find_by_lcs(area['text'], text, percent=area.get('lcs_percent', 0.7))
