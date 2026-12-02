"""选图：读到另一张受支持地图或暂不支持的黑水基地都算明确选错，点回目标地图；读数不明只等待。"""

from __future__ import annotations

from unittest.mock import Mock, patch

import pytest

from bagel.defs import MAP_JANUS, MAP_OUTSKIRTS, MAPS, UNSUPPORTED_MAPS
from bagel.operation.enter import BagelEnter


def _enter(map_name: str) -> BagelEnter:
    """只设选图节点用到的字段，不走完整构造。"""
    enter = BagelEnter.__new__(BagelEnter)
    enter.ctx = Mock()
    enter.last_screenshot = None
    enter.node_clicked = False
    enter.map_name = map_name
    enter.other_maps = frozenset((*MAPS, *UNSUPPORTED_MAPS)) - {map_name}
    enter.target_recommended_value = '258000'
    enter.round_wait = Mock(side_effect=lambda status, wait=None: ('wait', status))
    enter.round_success = Mock(side_effect=lambda status=None: ('success', status))
    enter.round_by_find_and_click_area = Mock(return_value=Mock(is_success=True))
    return enter


@pytest.mark.parametrize('selected', ['黑水基地', MAP_OUTSKIRTS])
def test_wrong_map_is_clicked_back(selected: str) -> None:
    """停在黑水基地或另一张受支持地图时，点击目标地图。"""
    enter = _enter(MAP_JANUS)
    with patch('bagel.operation.enter.read_area', return_value=selected), \
            patch('bagel.operation.enter.read_coin_value', return_value='72100'):
        assert enter._map_state() == 'wrong'
        assert enter.choose_map() == ('wait', f'等待{MAP_JANUS}选择生效')
    assert enter.round_by_find_and_click_area.call_args.args[2] == '雅努斯'


def test_unknown_read_does_not_click() -> None:
    """读数不明时只等待，不点击。"""
    enter = _enter(MAP_OUTSKIRTS)
    with patch('bagel.operation.enter.read_area', return_value='黑水'), \
            patch('bagel.operation.enter.read_coin_value', return_value=''):
        assert enter._map_state() == 'unknown'
        assert enter.choose_map() == ('wait', '等待核对选中地图')
    enter.round_by_find_and_click_area.assert_not_called()
