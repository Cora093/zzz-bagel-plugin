"""选图：读到选图页上任一张其他地图都算明确选错，点回目标地图；读数不明只等待。"""

from __future__ import annotations

from unittest.mock import Mock, patch

from bagel.defs import MAP_BLACKWATER, MAP_JANUS, MAP_OUTSKIRTS, MAP_RALLY
from bagel.operation.enter import BagelEnter


def _enter(map_name: str) -> BagelEnter:
    """只设选图节点用到的字段，不走完整构造。"""
    enter = BagelEnter.__new__(BagelEnter)
    enter.ctx = Mock()
    enter.last_screenshot = None
    enter.node_clicked = False
    enter.map_name = map_name
    enter.target_recommended_value = '258000'
    enter.round_wait = Mock(side_effect=lambda status, wait=None: ('wait', status))
    enter.round_success = Mock(side_effect=lambda status=None: ('success', status))
    enter.round_by_find_and_click_area = Mock(return_value=Mock(is_success=True))
    return enter


def test_wrong_map_is_clicked_back() -> None:
    """停在黑水基地、另一张受支持地图或拉力调查模式时，点击目标地图。"""
    for selected in (MAP_BLACKWATER, MAP_OUTSKIRTS, MAP_RALLY):
        enter = _enter(MAP_JANUS)
        with patch('bagel.operation.enter.read_area', return_value=selected), \
                patch('bagel.operation.enter.read_coin_value', return_value='72100'):
            assert enter._map_state() == 'wrong', selected
            assert enter.choose_map() == ('wait', f'等待{MAP_JANUS}选择生效')
        assert enter.round_by_find_and_click_area.call_args.args[2] == MAP_JANUS


def test_rally_entry_is_selected_and_confirmed() -> None:
    """目标为拉力调查模式时，停在单图会切到拉力调查模式，已选中且推荐价值匹配时直接通过。"""
    enter = _enter(MAP_RALLY)
    with patch('bagel.operation.enter.read_area', return_value=MAP_BLACKWATER), \
            patch('bagel.operation.enter.read_coin_value', return_value='258000'):
        assert enter._map_state() == 'wrong'
        assert enter.choose_map() == ('wait', f'等待{MAP_RALLY}选择生效')
    assert enter.round_by_find_and_click_area.call_args.args[2] == MAP_RALLY

    enter_ok = _enter(MAP_RALLY)
    with patch('bagel.operation.enter.read_area', return_value=MAP_RALLY), \
            patch('bagel.operation.enter.read_coin_value', return_value='258000'):
        assert enter_ok._map_state() == 'ok'
        assert enter_ok.choose_map() == ('success', f'已核对{MAP_RALLY}')
    enter_ok.round_by_find_and_click_area.assert_not_called()


def test_unknown_read_does_not_click() -> None:
    """读数不明时只等待，不点击。"""
    enter = _enter(MAP_OUTSKIRTS)
    with patch('bagel.operation.enter.read_area', return_value='黑水'), \
            patch('bagel.operation.enter.read_coin_value', return_value=''):
        assert enter._map_state() == 'unknown'
        assert enter.choose_map() == ('wait', '等待核对选中地图')
    enter.round_by_find_and_click_area.assert_not_called()
