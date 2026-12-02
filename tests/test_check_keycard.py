"""邦邦卡包读数：卡格几何、张数解析，以及按卡名认出目标卡并给出库存结论。"""

from __future__ import annotations

from unittest.mock import Mock

import pytest
from one_dragon.base.geometry.rectangle import Rect

from bagel.operation.check_keycard import BagelCheckKeycard
from bagel.vision.keycard_pack import (
    CELL_COUNT,
    MAP_TAB_POS,
    cell_center,
    count_rect,
    parse_pack_count,
    title_matches,
)

ROOM = '无力野人镇仓储中心二层板房'


@pytest.mark.parametrize(('text', 'expected'), [
    ('15', 15), ('1', 1), ('0', 0), (' 29 ', 29), ('x4', 4), ('EMPTY', None), ('', None), ('大', None),
])
def test_parse_pack_count(text: str, expected: int | None) -> None:
    """卡格下方的文字读成持有张数；空格的「EMPTY」和读不到数字返回 None。"""
    assert parse_pack_count(text) == expected


def test_cell_geometry() -> None:
    """8 个卡格按从左到右、从上到下排列，张数文字区域在各自图标下方。"""
    assert CELL_COUNT == 8
    assert (cell_center(0).x, cell_center(0).y) == (720, 468)
    assert (cell_center(3).x, cell_center(3).y) == (1099, 468)
    assert (cell_center(4).x, cell_center(4).y) == (720, 618)
    rect = count_rect(5)
    assert rect.x1 < cell_center(5).x < rect.x2
    assert rect.y1 > cell_center(5).y
    with pytest.raises(ValueError):
        cell_center(8)


def test_map_tabs_cover_all_maps() -> None:
    """卡包左栏的三个地图页签都有坐标。"""
    assert set(MAP_TAB_POS) == {'城郊幻境', '雅努斯幻境', '黑水基地'}


@pytest.mark.parametrize(('title', 'match'), [
    (ROOM, True), ('无力野人镇仓储中心二层板', True), ('无力野人镇芝邦邦餐厅', False), ('', False),
])
def test_title_matches(title: str, match: bool) -> None:
    """详情卡名允许错漏一个字，别的房间不算。"""
    assert title_matches(title, ROOM) is match


def _op(titles: dict[int, str], counts: dict[int, str], reserve: int = 0) -> tuple[BagelCheckKeycard, Mock]:
    """造一个读数操作：点哪个卡格，详情就给那个格子对应的卡名和张数文字。"""
    ctx = Mock()
    op = BagelCheckKeycard(ctx, '城郊幻境', ROOM, from_prepare=False, reserve=reserve)
    op.capacity = (263, 280)
    clicked: list[int] = []

    def click(point, **_kwargs) -> None:
        for index in range(CELL_COUNT):
            if (cell_center(index).x, cell_center(index).y) == (point.x, point.y):
                clicked.append(index)

    ctx.controller.click.side_effect = click

    def ocr(rect: Rect) -> str:
        index = clicked[-1]
        if rect.y1 > 1000 or rect.x1 < 1000:  # 卡格下方的张数
            return counts.get(index, '')
        return titles.get(index, '')

    op._ocr = ocr  # type: ignore[method-assign]
    return op, ctx


def _run(op: BagelCheckKeycard) -> None:
    """反复执行读数节点，直到它记下结论。"""
    for _ in range(80):
        op.read_count()
        if op.outcome is not None:
            return
    raise AssertionError('读数节点没有给出结论')


def test_read_count_skips_other_cards_and_reads_target() -> None:
    """前面的格子不是目标卡就看下一格，认出目标卡后读它自己的张数。"""
    op, _ctx = _op({0: '巴哈姆特仓库二层', 1: ROOM}, {0: '15', 1: '4'})
    _run(op)
    assert op.count == 4
    assert op.outcome is not None
    assert op.outcome.is_success
    assert op.outcome.status == BagelCheckKeycard.STATUS_OK
    assert op.outcome.data == 4


def test_read_count_zero_is_no_card_with_capacity() -> None:
    """张数为 0：没有可用的卡，结果带上仓库容量供自动买卡定张数。"""
    op, _ctx = _op({0: ROOM}, {0: '0'})
    _run(op)
    assert op.outcome is not None
    assert op.outcome.is_fail
    assert op.outcome.status == BagelCheckKeycard.STATUS_NO_CARD
    assert op.outcome.data == (263, 280)


def test_read_count_at_reserve_stops() -> None:
    """张数不多于保留张数：按保留处理，多一张才算够。"""
    op, _ctx = _op({0: ROOM}, {0: '2'}, reserve=2)
    _run(op)
    assert op.outcome is not None
    assert op.outcome.status == BagelCheckKeycard.STATUS_RESERVE
    op, _ctx = _op({0: ROOM}, {0: '3'}, reserve=2)
    _run(op)
    assert op.outcome is not None
    assert op.outcome.status == BagelCheckKeycard.STATUS_OK


def test_read_count_not_found_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """8 格都不是目标卡：读取失败，不当成没卡。"""
    monkeypatch.setattr('bagel.operation.check_keycard.save_screenshot', lambda *_args, **_kwargs: 'x.png')
    op, _ctx = _op({}, {})
    _run(op)
    assert op.outcome is not None
    assert op.outcome.is_fail
    assert op.outcome.status not in BagelCheckKeycard.STOP_STATUSES
