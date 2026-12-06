"""结算提示画面：每个提示都有标题与确认区域，实机画面上的文字框落在区域内并能命中。

文字框是对 ``docs/materials/screens/`` 下参考帧跑项目 OCR 得到的结果，这里写成固定数据，测试不跑 OCR。
"""

from __future__ import annotations

from pathlib import Path

import yaml
from one_dragon.utils import str_utils

from bagel.operation.operation import SETTLE_NOTICE_SCREENS

SCREEN_DIR = Path(__file__).resolve().parents[1] / 'bagel/screen_info'

# (画面, 区域[-参考帧说明]): (OCR 读到的文字, 文字框 x1, y1, x2, y2)
OBSERVED: dict[tuple[str, str], tuple[str, tuple[int, int, int, int]]] = {
    # settle_auction_coin_notice.webp
    ('贝果-竞拍卡转化提示', '标题'): ('竞拍卡已转化为竞拍硬币', (524, 387, 756, 414)),
    ('贝果-竞拍卡转化提示', '确认'): ('确认', (949, 816, 1007, 851)),
    # settle_auction_coin_notice_two_buttons.webp：左「前往竞拍」(770, 816, 882, 850)，右「确认」
    ('贝果-竞拍卡转化提示', '确认-双按钮'): ('确认', (1098, 814, 1158, 852)),
}


def _areas() -> dict[tuple[str, str], dict]:
    """读出全部画面定义，按 (画面, 区域) 索引。"""
    areas = {}
    for path in SCREEN_DIR.glob('*.yml'):
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
        for area in data['area_list']:
            areas[(data['screen_name'], area['area_name'])] = area
    return areas


AREAS = _areas()


def test_notice_screens_structure_and_mutual_exclusion() -> None:
    """每个结算提示都有可识别标题与确认按钮，且两套提示标题互不误匹配。"""
    for screen in SETTLE_NOTICE_SCREENS:
        for name in ('标题', '确认'):
            assert AREAS[(screen, name)].get('text'), (screen, name)
        assert AREAS[(screen, '标题')].get('id_mark'), screen

    first, second = SETTLE_NOTICE_SCREENS[0], SETTLE_NOTICE_SCREENS[1]
    a, b = AREAS[(first, '标题')], AREAS[(second, '标题')]
    assert not str_utils.find_by_lcs(a['text'], b['text'], percent=a.get('lcs_percent', 0.7))
    assert not str_utils.find_by_lcs(b['text'], a['text'], percent=b.get('lcs_percent', 0.7))


def test_notice_observed_rects_and_button_separation() -> None:
    """实机文字框落在区域内且按 LCS 命中；双按钮下确认区域不覆盖左侧「前往竞拍」。"""
    for key, (text, (x1, y1, x2, y2)) in OBSERVED.items():
        area = AREAS[(key[0], key[1].split('-')[0])]
        left, top, right, bottom = area['pc_rect']
        assert left <= x1 and top <= y1 and x2 <= right and y2 <= bottom, (key, area['pc_rect'])
        assert str_utils.find_by_lcs(area['text'], text, percent=area.get('lcs_percent', 0.7)), key

    left, _top, _right, _bottom = AREAS[('贝果-竞拍卡转化提示', '确认')]['pc_rect']
    assert left > 882  # settle_auction_coin_notice_two_buttons.webp 里「前往竞拍」右界
