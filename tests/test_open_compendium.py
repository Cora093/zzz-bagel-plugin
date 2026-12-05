"""快捷手册入口（issue #127）：点大世界手册图标的模板命中位置，活动页不算作战页。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
import pytest
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.base.matcher.template_matcher import TemplateMatcher
from one_dragon.base.screen.template_loader import TemplateLoader

from bagel.operation.open_compendium import BagelOpenCompendium, is_combat_page

MISC_DIR = Path(__file__).resolve().parents[1] / 'docs' / 'materials' / 'misc'
WORLD_COMPENDIUM_RECT = Rect(1440, 29, 1679, 113)
F1_X_RANGE = (1520, 1590)
F2_X_RANGE = (1610, 1680)
TABS = ['目标', '日常', '训练', '作战', '战术']


def _ocr(*texts: str) -> list[Mock]:
    return [Mock(data=text) for text in texts]


def test_world_compendium_icon_matched_on_f2_not_area_center() -> None:
    """无 F3 时整排右移：模板命中 F2，区域中心落在 F1。"""
    path = MISC_DIR / 'world_hud_without_f3.webp'
    crop = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    screen = np.zeros((1080, 1920, 3), np.uint8)
    screen[0:160, 1400:1920] = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)

    rect = WORLD_COMPENDIUM_RECT
    mrl = TemplateMatcher(TemplateLoader()).crop_and_match_template(
        screen, rect, 'normal_world', 'compendium', threshold=0.7,
    )
    assert mrl.max is not None
    matched = mrl.max.center + rect.left_top
    assert F2_X_RANGE[0] <= matched.x <= F2_X_RANGE[1]
    assert F1_X_RANGE[0] <= rect.center.x <= F1_X_RANGE[1]


def test_combat_page_needs_compendium_tabs() -> None:
    """F1 活动页左栏也有「式舆防卫战」，顶部没有手册页签时不算作战页。"""
    for tabs, categories, expected in (
        ([], ['法厄同纪事', '迷宫诡域：古怪试炼', '式舆防卫战'], False),
        (TABS, ['周期征讨', '零号空洞', '式舆防卫战'], True),
        (TABS, ['每日任务'], False),
        (['作战'], ['周期征讨'], False),
    ):
        assert is_combat_page(_ocr(*tabs), _ocr(*categories)) is expected, (tabs, categories)


def _operation(monkeypatch: pytest.MonkeyPatch, areas: dict[str, list[str]], world: bool) -> BagelOpenCompendium:
    op = BagelOpenCompendium(Mock())
    monkeypatch.setattr(BagelOpenCompendium, 'operation_usage_time', property(lambda _: 0.0))
    monkeypatch.setattr(op, '_ocr_area', lambda name: _ocr(*areas.get(name, [])))
    monkeypatch.setattr(op, '_has', lambda area, screen: world and (screen, area) == ('大世界-普通', '快捷手册'))
    return op


def test_open_combat_routing_and_matched_icon_click(monkeypatch: pytest.MonkeyPatch) -> None:
    """误入活动页等待不点；大世界按模板命中位置点；带页签的作战页直接成功。"""
    events_op = _operation(monkeypatch, {'分类列表': ['法厄同纪事', '式舆防卫战']}, world=False)
    click = Mock()
    monkeypatch.setattr(events_op, 'round_by_find_and_click_area', click)
    assert events_op.open_combat().status == '未识别到快捷手册或大世界手册按钮'
    click.assert_not_called()

    world_op = _operation(monkeypatch, {}, world=True)
    find_click = Mock(return_value=world_op.round_success('快捷手册'))
    center_click = Mock()
    monkeypatch.setattr(world_op, 'round_by_find_and_click_area', find_click)
    monkeypatch.setattr(world_op, 'round_by_click_area', center_click)
    assert world_op.open_combat().status == '已点击快捷手册按钮'
    assert world_op.open_clicks == 1
    assert find_click.call_args.args[1:] == ('大世界-普通', '快捷手册')
    center_click.assert_not_called()

    combat_op = _operation(monkeypatch, {'TAB列表': TABS, '分类列表': ['周期征讨']}, world=False)
    assert combat_op.open_combat().status == '已在快捷手册作战页'
