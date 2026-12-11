"""主页面与选图页的区域坐标：3.4 实机画面上的文字框必须落在对应区域内，并能按区域文字命中。

文字框是对 ``docs/materials/screens/`` 下参考帧跑项目 OCR 得到的结果，这里写成固定数据，
测试不跑 OCR。区域改坐标或改文字后，用参考帧重新核对再更新这里。
"""

from __future__ import annotations

from pathlib import Path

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
    ('贝果计划-主页面', '解算中心'): ('解算中心', (1710, 463, 1808, 492)),
    # 解算中心与迷宫存盘仓库
    ('贝果-解算中心', '标题'): ('解算中心', (176, 28, 316, 71)),
    ('贝果-解算中心', '可合成'): ('可合成', (414, 723, 498, 758)),
    ('贝果-解算中心', '存盘合成出售'): ('存盘合成/出售', (262, 866, 434, 899)),
    ('贝果-存盘仓库', '标题'): ('迷宫存盘仓库', (176, 28, 380, 69)),
    ('贝果-存盘仓库', '合成'): ('合成(3)', (432, 1011, 542, 1046)),
    ('贝果-存盘仓库', '取消合成'): ('取消合成', (432, 1011, 546, 1046)),
    ('贝果-存盘仓库', '合成预览'): ('合成预览', (1352, 189, 1458, 224)),
    ('贝果-存盘仓库', '缺少迷宫存盘'): ('缺少迷宫存盘', (638, 651, 796, 687)),
    ('贝果-存盘仓库', '一键合成'): ('一键合成', (1396, 1007, 1508, 1048)),
    ('贝果-存盘仓库', '一键合成预览标题'): ('一键合成预览', (384, 230, 540, 266)),
    ('贝果-存盘仓库', '一键合成确认'): ('确认', (1158, 834, 1220, 874)),
    ('贝果-存盘仓库', '一键合成取消'): ('取消', (734, 836, 798, 874)),
    ('贝果-存盘仓库', '获得标题'): ('获得', (926, 403, 990, 441)),
    ('贝果-存盘仓库', '获得确认'): ('确认', (950, 715, 1004, 746)),
    # map_blackwater_high_risk.webp；同一卡片上方「当前排名：50%+」文字框为 (256, 681, 449, 709)
    ('贝果-选图', '黑水基地'): ('黑水基地', (298, 730, 407, 765)),
    # map_janus_high_risk.webp
    ('贝果-选图', '前往备战'): ('前往备战', (1552, 939, 1658, 975)),
    ('贝果-选图', '雅努斯幻境'): ('雅努斯幻境', (282, 514, 420, 550)),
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
    ('贝果-选图', '黑水基地', '当前排名：50%+'),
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


def test_observed_text_inside_area() -> None:
    """3.4 画面上的文字框完整落在区域内；有区域文字的按区域的 LCS 门槛命中。"""
    for key, (text, (x1, y1, x2, y2)) in OBSERVED.items():
        area = AREAS[key]
        left, top, right, bottom = area['pc_rect']
        assert left <= x1 and top <= y1 and x2 <= right and y2 <= bottom, (key, area['pc_rect'])
        if area.get('text') and key != ('贝果-选图', '选中地图'):
            assert str_utils.find_by_lcs(area['text'], text, percent=area.get('lcs_percent', 0.7)), key


def test_area_rejects_other_text() -> None:
    """区域文字不会被同位置的其他文字命中。"""
    for screen, name, text in NOT_MATCH:
        area = AREAS[(screen, name)]
        assert not str_utils.find_by_lcs(area['text'], text, percent=area.get('lcs_percent', 0.7)), (screen, name, text)
