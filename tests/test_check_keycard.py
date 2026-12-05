"""邦邦卡包读数：模板定位、详情复核、张数解析与库存结论。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock, call

import cv2
import numpy as np
import pytest
from one_dragon.base.geometry.point import Point
from one_dragon.base.geometry.rectangle import Rect

from bagel.operation import check_keycard
from bagel.operation.check_keycard import BagelCheckKeycard, KeycardStock
from bagel.vision.keycard_pack import (
    CELL_COUNT,
    DETAIL_TITLE_RECT,
    MAP_TAB_POS,
    cell_center,
    count_rect,
    match_pack_card,
    parse_pack_count,
    selected_pack_cell,
    selected_pack_map,
    title_matches,
)

ROOM = '无力野人镇仓储中心二层板房'
ROOM_ID = 'bunless_storage_2f'
PACK_MATERIALS = Path(__file__).resolve().parents[1] / 'docs' / 'materials' / 'keycard'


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


@pytest.mark.parametrize(('page', 'map_name', 'room_id', 'index'), [
    ('outskirts', '城郊幻境', 'windworn_motel_2f', 1),
    ('outskirts', '城郊幻境', 'bunless_zhibangbang', 2),
    ('outskirts', '城郊幻境', ROOM_ID, 4),
    ('janus', '雅努斯幻境', 'guangying_2f_reception', 3),
    ('blackwater', '黑水基地', 'blackwater_top_elevator', 1),
])
def test_match_pack_card_in_capture(page: str, map_name: str, room_id: str, index: int) -> None:
    """卡格留在截图的原位置，覆盖三张图、同卡面近似卡和灰显电梯卡。"""
    crop = cv2.imread(str(PACK_MATERIALS / f'keycard_pack_{page}_grid.webp'))
    assert crop is not None
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[398:701, 356:1174] = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
    assert selected_pack_map(frame) == map_name
    assert selected_pack_cell(frame) == 0
    assert match_pack_card(frame, room_id) == index


def _op(
    monkeypatch: pytest.MonkeyPatch,
    titles: dict[int, str], counts: dict[int, str], *,
    reserve: int = 0, matched: dict[str, int] | None = None, start_selected: int | None = None,
    select_on_click: bool = True, page: str = '城郊幻境',
    rooms: tuple[tuple[str, str], ...] = ((ROOM_ID, ROOM),), unavailable: tuple[str, ...] = (),
    need_groups: tuple[tuple[str, ...], ...] = (), buy_pending: dict[str, int] | None = None,
) -> tuple[BagelCheckKeycard, Mock, Mock]:
    """详情随实际选中格变化，格下张数随读取区域变化；``matched`` 是卡面模板定位到的房间 -> 卡格。"""
    ctx = Mock()
    op = BagelCheckKeycard(
        ctx, '城郊幻境', rooms, from_prepare=False, reserve=reserve, unavailable=unavailable,
        need_groups=need_groups, buy_pending=buy_pending,
    )
    op.capacity = (263, 280)
    selected = start_selected
    templates = matched or {}

    def click(point: Point, **_kwargs: object) -> bool:
        nonlocal selected
        for index in range(CELL_COUNT):
            if point.tuple() == cell_center(index).tuple() and select_on_click:
                selected = index
                break
        return True

    ctx.controller.click.side_effect = click

    def ocr(rect: Rect) -> str:
        if rect == DETAIL_TITLE_RECT:
            return titles.get(selected, '') if selected is not None else ''
        return next((counts.get(index, '') for index in range(CELL_COUNT) if rect == count_rect(index)), '')

    ocr_mock = Mock(side_effect=ocr)
    monkeypatch.setattr(op, '_ocr', ocr_mock)
    monkeypatch.setattr(op, '_pack_open', Mock(return_value=True))
    monkeypatch.setattr(check_keycard, 'selected_pack_map', Mock(return_value=page))
    monkeypatch.setattr(check_keycard, 'selected_pack_cell', Mock(side_effect=lambda _frame: selected))
    monkeypatch.setattr(check_keycard, 'match_pack_card', Mock(side_effect=lambda _frame, room_id: templates.get(room_id)))
    monkeypatch.setattr(check_keycard, 'save_screenshot', Mock(return_value='x.png'))
    return op, ctx, ocr_mock


def _run(op: BagelCheckKeycard) -> None:
    """反复执行读数节点，直到它记下结论。"""
    for _ in range(120):
        op.read_count()
        if op.outcome is not None:
            return
    raise AssertionError('读数节点没有给出结论')


def test_read_count_fallback_verifies_selected_card(monkeypatch: pytest.MonkeyPatch) -> None:
    """模板未命中时，先核实名字，再读实际选中格的张数。"""
    op, _ctx, ocr = _op(monkeypatch, {0: '巴哈姆特仓库二层', 1: ROOM}, {0: '15', 1: '4'})
    _run(op)
    assert op.outcome is not None
    assert op.outcome.is_success
    assert op.outcome.status == BagelCheckKeycard.STATUS_OK
    assert op.outcome.data == KeycardStock({ROOM_ID: 4}, (263, 280))
    ocr.assert_has_calls([call(DETAIL_TITLE_RECT), call(DETAIL_TITLE_RECT), call(count_rect(1))])


def test_read_count_fallback_ignores_stale_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    """点第 0 格没切换时，右侧仍是第 1 格卡名，不可用第 0 格的 15 张。"""
    op, ctx, ocr = _op(monkeypatch, {1: ROOM}, {0: '15', 1: '4'}, start_selected=1, select_on_click=False)
    _run(op)
    assert cell_center(0).tuple() in [attempt.args[0].tuple() for attempt in ctx.controller.click.call_args_list]
    assert call(count_rect(0)) not in ocr.call_args_list
    assert op.outcome is not None
    assert op.outcome.is_success
    assert op.outcome.data == KeycardStock({ROOM_ID: 4}, (263, 280))


@pytest.mark.parametrize(('count', 'status'), [
    (0, BagelCheckKeycard.STATUS_NONE_AVAILABLE),
    (2, BagelCheckKeycard.STATUS_NONE_AVAILABLE),
    (3, BagelCheckKeycard.STATUS_OK),
])
def test_read_count_template_uses_matched_slot(
    monkeypatch: pytest.MonkeyPatch, count: int, status: str,
) -> None:
    """模板命中第 4 格时，只读该格数字；没有可用的卡也带回读数与容量。"""
    op, ctx, ocr = _op(monkeypatch, {0: '另一张卡'}, {0: '15', 4: str(count)}, reserve=2, matched={ROOM_ID: 4})
    _run(op)
    assert op.outcome is not None
    assert op.outcome.status == status
    assert op.outcome.data == KeycardStock({ROOM_ID: count}, (263, 280))
    assert op.outcome.is_success is (status == BagelCheckKeycard.STATUS_OK)
    ctx.controller.click.assert_not_called()
    ocr.assert_called_once_with(count_rect(4))


def test_read_count_unverified_map_never_reads_card(monkeypatch: pytest.MonkeyPatch) -> None:
    """切页未生效时，留在别的地图上的卡不能当成目标卡。"""
    op, ctx, ocr = _op(monkeypatch, {}, {4: '0'}, matched={ROOM_ID: 4}, page='黑水基地')
    _run(op)
    assert op.outcome is not None
    assert op.outcome.is_fail
    assert op.outcome.status not in BagelCheckKeycard.STOP_STATUSES
    assert ctx.controller.click.call_args_list
    assert all(click.args[0].tuple() == MAP_TAB_POS['城郊幻境'].tuple() for click in ctx.controller.click.call_args_list)
    ocr.assert_not_called()


def test_read_count_not_found_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """8 格都不是目标卡：读取失败，不当成没卡。"""
    op, _ctx, _ocr = _op(monkeypatch, {}, {})
    _run(op)
    assert op.outcome is not None
    assert op.outcome.is_fail
    assert op.outcome.status not in BagelCheckKeycard.STOP_STATUSES
    assert op.outcome.data is None


MOTEL = ('windworn_motel_2f', '风蚀公路汽车旅馆二层')
DINER = ('bunless_zhibangbang', '无力野人镇芝邦邦餐厅')


def test_read_count_multiple_rooms_mixes_template_and_title(monkeypatch: pytest.MonkeyPatch) -> None:
    """一次读多个房间：模板认出的直接读格下张数，认不出的逐格核对卡名，跳过模板已读的格。"""
    op, ctx, ocr = _op(
        monkeypatch, {0: '巴哈姆特仓库二层', 2: DINER[1], 4: ROOM}, {1: '6', 2: '0', 4: '3'},
        matched={MOTEL[0]: 1}, rooms=(MOTEL, DINER, (ROOM_ID, ROOM)),
    )
    _run(op)
    assert op.outcome is not None
    assert op.outcome.is_success
    assert op.outcome.data == KeycardStock({MOTEL[0]: 6, DINER[0]: 0, ROOM_ID: 3}, (263, 280))
    clicked = [attempt.args[0].tuple() for attempt in ctx.controller.click.call_args_list]
    assert cell_center(1).tuple() not in clicked
    assert call(count_rect(0)) not in ocr.call_args_list


def test_read_count_unknown_room_counts_as_available(monkeypatch: pytest.MonkeyPatch) -> None:
    """有房间没找到时记为未知并按可用处理；读到的房间照常记下。"""
    op, _ctx, _ocr = _op(
        monkeypatch, {}, {2: '0'}, matched={DINER[0]: 2}, rooms=(DINER, MOTEL),
    )
    _run(op)
    assert op.outcome is not None
    assert op.outcome.status == BagelCheckKeycard.STATUS_OK
    assert op.outcome.data == KeycardStock({DINER[0]: 0, MOTEL[0]: None}, (263, 280))


def test_read_count_unavailable_room_is_not_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    """刷卡处显示没卡的房间即使读到有卡也不算可用；其他房间都没卡时按没有可用的卡结束。"""
    op, _ctx, _ocr = _op(
        monkeypatch, {}, {1: '5', 2: '0'}, matched={MOTEL[0]: 1, DINER[0]: 2},
        rooms=(MOTEL, DINER), unavailable=(MOTEL[0],),
    )
    _run(op)
    assert op.outcome is not None
    assert op.outcome.status == BagelCheckKeycard.STATUS_NONE_AVAILABLE
    assert op.outcome.data == KeycardStock({MOTEL[0]: 5, DINER[0]: 0}, (263, 280))


@pytest.mark.parametrize(('diner', 'status'), [
    ('0', BagelCheckKeycard.STATUS_NEED_BUY),
    ('2', BagelCheckKeycard.STATUS_OK),
])
def test_read_count_stops_when_a_spawn_group_has_no_card(
    monkeypatch: pytest.MonkeyPatch, diner: str, status: str,
) -> None:
    """给了出生点分组时，某组房间都没有可用的卡就停止，由调用方先买卡；其他组有卡也一样。"""
    op, _ctx, _ocr = _op(
        monkeypatch, {}, {1: '5', 2: diner}, matched={MOTEL[0]: 1, DINER[0]: 2},
        rooms=(MOTEL, DINER), need_groups=((MOTEL[0],), (DINER[0],)),
    )
    _run(op)
    assert op.outcome is not None
    assert op.outcome.status == status
    assert op.outcome.data == KeycardStock({MOTEL[0]: 5, DINER[0]: int(diner)}, (263, 280))


def test_read_count_duplicate_template_cell_falls_back_to_title(monkeypatch: pytest.MonkeyPatch) -> None:
    """两个房间的模板落到同一格时都不采用，改按卡名核对。"""
    op, _ctx, _ocr = _op(
        monkeypatch, {1: MOTEL[1], 2: DINER[1]}, {1: '4', 2: '7'}, matched={MOTEL[0]: 1, DINER[0]: 1},
        rooms=(MOTEL, DINER),
    )
    _run(op)
    assert op.outcome is not None
    assert op.outcome.data == KeycardStock({MOTEL[0]: 4, DINER[0]: 7}, (263, 280))


def test_buy_pending_unconfirmed_fails_before_entry_even_when_sibling_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    """共用出生点的甲、乙补买后，甲没增加、乙已到账：入场前核验直接失败，不能放行进局。"""
    op, _ctx, _ocr = _op(
        monkeypatch, {}, {1: '0', 2: '3'}, matched={MOTEL[0]: 1, DINER[0]: 2},
        rooms=(MOTEL, DINER), need_groups=((MOTEL[0], DINER[0]),),
        buy_pending={MOTEL[0]: 0, DINER[0]: 0},
    )
    _run(op)
    assert op.outcome is not None
    assert op.outcome.is_fail
    assert op.outcome.status not in BagelCheckKeycard.STOP_STATUSES
    assert MOTEL[1] in (op.outcome.status or '')
    assert op.outcome.data == KeycardStock({MOTEL[0]: 0, DINER[0]: 3}, (263, 280))


def test_buy_pending_unknown_count_fails_before_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """买后待核验的房间读数未知时必须先拦在入场前，禁止进局用掉后再误报未到账。"""
    op, _ctx, _ocr = _op(
        monkeypatch, {}, {2: '3'}, matched={DINER[0]: 2},
        rooms=(MOTEL, DINER), buy_pending={MOTEL[0]: 0},
    )
    _run(op)
    assert op.outcome is not None
    assert op.outcome.is_fail
    assert op.outcome.status not in BagelCheckKeycard.STOP_STATUSES
    assert MOTEL[1] in (op.outcome.status or '')
    assert op.outcome.data is None


def test_buy_pending_passes_when_all_bought_rooms_increased(monkeypatch: pytest.MonkeyPatch) -> None:
    """买后所有待核验房间均读清且张数大于买前值时正常放行。"""
    op, _ctx, _ocr = _op(
        monkeypatch, {}, {1: '1', 2: '3'}, matched={MOTEL[0]: 1, DINER[0]: 2},
        rooms=(MOTEL, DINER), buy_pending={MOTEL[0]: 0, DINER[0]: 0},
    )
    _run(op)
    assert op.outcome is not None
    assert op.outcome.is_success and op.outcome.status == BagelCheckKeycard.STATUS_OK
