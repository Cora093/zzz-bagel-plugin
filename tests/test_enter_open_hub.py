"""首次入场打开贝果主页面前，停在贝果页面时先自行退出，避免通用返回误判小地图。"""

from __future__ import annotations

from unittest.mock import Mock

from bagel.operation.enter import BagelEnter


def _enter(*, prepare_shortcut_entry: bool = True, allow_world_recovery: bool = False) -> BagelEnter:
    """只设 open_hub 用到的字段，不走完整构造。"""
    enter = BagelEnter.__new__(BagelEnter)
    enter.ctx = Mock()
    enter.ctx.screen_loader.get_area.return_value = None
    enter.last_screenshot = object()
    enter.prepare_shortcut_entry = prepare_shortcut_entry
    enter.allow_world_recovery = allow_world_recovery
    enter.world_recovery_attempted = False
    enter.round_wait = Mock(side_effect=lambda status, wait=None: ('wait', status))
    enter.round_success = Mock(side_effect=lambda status=None: ('success', status))
    enter.round_fail = Mock(side_effect=lambda status=None: ('fail', status))
    enter.round_by_click_area = Mock(return_value=Mock(is_success=True))
    enter.check_and_update_current_screen = Mock(return_value=None)
    enter._ordinary_warehouse = Mock(return_value=None)
    enter._at_compendium = Mock(return_value=False)
    enter._hub_in_progress = Mock(return_value=False)
    return enter


def test_prepare_shortcut_exits_bagel_pages_before_transport() -> None:
    """需要快捷手册入口时，停在备战/选图/主页面应先点返回退出，不直接进传送。"""
    for page in ('prepare', 'map', 'main'):
        enter = _enter(prepare_shortcut_entry=True)
        enter._at_main_page = Mock(return_value=(page == 'main'))
        enter._has = Mock(
            side_effect=lambda area, screen=None, cur=page: (
                (cur == 'prepare' and area == '预设组合' and screen == '贝果-备战')
                or (cur == 'map' and area == '前往备战' and screen == '贝果-选图')
            ),
        )
        assert enter.open_hub() == ('wait', '退出贝果页面以准备快捷手册入口'), page
        enter.round_by_click_area.assert_called_once_with('菜单', '返回')
        enter.round_success.assert_not_called()


def test_prepare_shortcut_accepts_compendium_fallback_after_exit() -> None:
    """退出到亮黄环境的快捷手册时，screen_loader 返回 None 仍可通过页签识别放行。"""
    enter = _enter(prepare_shortcut_entry=True)
    enter._at_main_page = Mock(return_value=False)
    enter._has = Mock(return_value=False)
    enter._at_compendium = Mock(return_value=True)

    result = enter.open_hub()

    assert result == ('success', '需要快捷手册入口')
    enter.round_by_click_area.assert_not_called()
