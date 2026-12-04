"""自动买卡：按仓库空位和本次额度分配各房间张数（#91、#157），兑换数量核对与多房间连续购买。"""

from unittest.mock import Mock, call

import pytest
from one_dragon.base.geometry.point import Point
from one_dragon.base.operation.operation_round_result import OperationRoundResultEnum

from bagel.operation.buy_keycard import (
    CARD_NAME_MIN_SCORE,
    CONFIRM_BUTTON_POS,
    DIALOG_COUNT_RECT,
    DIALOG_ITEM_RECT,
    ORDER_MAX_COUNT,
    PLUS_BUTTON_POS,
    BagelBuyKeycard,
    card_title_score,
    plan_keycard_orders,
)


@pytest.mark.parametrize(('capacity', 'expected'), [
    ((270, 280), [('a', 10)]),
    ((279, 280), [('a', 1)]),
    ((280, 280), []),
    (None, [('a', 1)]),
])
def test_single_room_capped_by_free_slots(
    capacity: tuple[int, int] | None, expected: list[tuple[str, int]],
) -> None:
    """单个房间：张数不超过仓库空位，读不到空位只买 1 张。"""
    assert plan_keycard_orders([('a', 10)], 999, capacity) == expected


@pytest.mark.parametrize(('capacity', 'expected'), [
    ((200, 280), [('a', 5), ('b', 4), ('c', 3)]),
    ((273, 280), [('a', 5), ('b', 2)]),
    ((280, 280), []),
    (None, [('a', 1)]),
])
def test_multiple_rooms_split_free_slots_by_priority(
    capacity: tuple[int, int] | None, expected: list[tuple[str, int]],
) -> None:
    """多个房间按各自需要的张数、按优先级分空位，靠后的少买或不买；读不到空位只给第一个房间买 1 张。"""
    assert plan_keycard_orders([('a', 5), ('b', 4), ('c', 3)], 999, capacity) == expected


@pytest.mark.parametrize(('quota', 'expected'), [
    (7, [('a', 5), ('b', 2)]),
    (5, [('a', 5)]),
    (0, []),
])
def test_remaining_quota_limits_total(quota: int, expected: list[tuple[str, int]]) -> None:
    """本次剩余额度按优先级分，用完后靠后的房间不买。"""
    assert plan_keycard_orders([('a', 5), ('b', 5)], quota, (0, 280)) == expected


def test_one_order_is_capped() -> None:
    """一个房间一次最多买 ``ORDER_MAX_COUNT`` 张，剩下的下次再补。"""
    assert plan_keycard_orders([('a', 40)], 999, (0, 280)) == [('a', ORDER_MAX_COUNT)]


def test_no_rooms_to_buy() -> None:
    assert plan_keycard_orders([], 5, (0, 280)) == []


@pytest.mark.parametrize('interruption', ['停止', '点击失败'])
def test_interrupted_exchange_does_not_confirm(
    interruption: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """任一加号丢失或运行被打断后，停止加量并保留未确认的兑换。"""
    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_context_running = True
    op = BagelBuyKeycard(ctx, [('目标房间', 2)])
    monkeypatch.setattr(op, '_dialog_open', lambda: True)
    monkeypatch.setattr('bagel.operation.buy_keycard.time.sleep', lambda _seconds: None)

    def first_click(point: Point) -> bool:
        assert point == PLUS_BUTTON_POS
        if interruption == '停止':
            ctx.run_context.is_context_stop = True
            ctx.run_context.is_context_running = False
        return interruption != '点击失败'

    ctx.controller.click.side_effect = first_click
    assert op.confirm_exchange().is_fail
    ctx.controller.click.assert_called_once_with(PLUS_BUTTON_POS)


def test_exchange_confirms_once_without_extra_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    """弹窗只认一次；每个加号成功后才提交一次兑换。"""
    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_context_running = True
    op = BagelBuyKeycard(ctx, [('目标房间', 5)])
    dialog = Mock(return_value=True)
    monkeypatch.setattr(op, '_dialog_open', dialog)
    monkeypatch.setattr('bagel.operation.buy_keycard.time.sleep', lambda _seconds: None)
    monkeypatch.setattr(op, '_after_round_wait', Mock())
    assert op.confirm_exchange().is_success
    dialog.assert_called_once_with()
    ctx.controller.screenshot.assert_not_called()
    assert ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * 4 + [call(CONFIRM_BUTTON_POS)]


@pytest.mark.parametrize(('product', 'label', 'extra_clicks'), [
    ('目标房间 ×3', '兑换数量 ×3', 2),
    ('目标房间 ×5', '兑换数量 ×5', 0),
    ('另一房间 ×5', '兑换数量 ×5', None),
    ('目标房间 ×3', '兑换数量 ×5', None),
    ('目标房间 ×6', '兑换数量 ×6', None),
])
def test_resume_only_confirms_verified_exchange(
    product: str, label: str, extra_clicks: int | None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """加号后即使很快恢复，也要重读实际商品及两处数量，按差额加量。"""
    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_context_running = True
    op = BagelBuyKeycard(ctx, [('目标房间', 5)])
    monkeypatch.setattr(op, '_dialog_open', lambda: True)
    monkeypatch.setattr('bagel.operation.buy_keycard.time.sleep', lambda _seconds: None)
    monkeypatch.setattr(op, '_after_round_wait', Mock())
    screenshot = Mock()
    monkeypatch.setattr(op, 'screenshot', screenshot)
    ocr = Mock(side_effect=[[product], [label], ['目标房间×5'], ['兑换数量×5']])
    monkeypatch.setattr(op, '_ocr_texts', ocr)

    def pause_after_plus(point: Point) -> bool:
        assert point == PLUS_BUTTON_POS
        op._on_pause()
        return True

    ctx.controller.click.side_effect = pause_after_plus
    assert op.confirm_exchange().result == OperationRoundResultEnum.WAIT
    ctx.controller.click.assert_called_once_with(PLUS_BUTTON_POS)
    ctx.controller.click.reset_mock(side_effect=True)
    result = op.confirm_exchange()
    assert screenshot.called
    assert ocr.call_args_list[0] == call(DIALOG_ITEM_RECT)
    if extra_clicks is None:
        assert result.is_fail
        ctx.controller.click.assert_not_called()
    else:
        assert result.is_success
        assert ocr.call_args_list[1] == call(DIALOG_COUNT_RECT)
        assert ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * extra_clicks + [call(CONFIRM_BUTTON_POS)]


# 3.4 门卡专柜两屏商品标题的 OCR 结果（docs/materials/screens/shop_keycard_counter.webp 为第一屏）。
# 第二屏「无力野人镇仓储中心二层板房」折行，只读到前 12 字和单独一个「房」。
SHOP_PAGES: list[list[str]] = [
    ['顶层「魂龛」主机区', '中层供电中心设备间', '巴哈姆特仓库二层', '光映中心顶层会议室', '中层研究区保藏室',
     '中层7号样本收押区', '中层研究区净化室', '底层仓库保管室', '底层设备配件室', '无力野人镇芝邦邦餐厅'],
    ['风蚀公路加油站', '无力野人镇仓储中心二层板', '房', '绮梦沙滩魅影水族馆西门', '风蚀公路汽车旅馆二层',
     '六昏街录像店一楼', '白鸽二期工程顶层', '光映中心二层会客室', '光映中心一层休息室'],
]
CARD_NAMES: list[str] = [
    '顶层「魂龛」主机区', '中层供电中心设备间', '巴哈姆特仓库二层', '光映中心顶层会议室', '中层研究区保藏室',
    '中层7号样本收押区', '中层研究区净化室', '底层仓库保管室', '底层设备配件室', '无力野人镇芝邦邦餐厅',
    '风蚀公路加油站', '无力野人镇仓储中心二层板房', '绮梦沙滩魅影水族馆西门', '风蚀公路汽车旅馆二层',
    '六昏街录像店一楼', '白鸽二期工程顶层', '光映中心二层会客室', '光映中心一层休息室',
]


@pytest.mark.parametrize('target', CARD_NAMES)
def test_card_title_only_matches_own_card(target: str) -> None:
    """每屏只命中目标卡自己的标题；目标不在这一屏时不命中名字相近的其他卡（#139）。"""
    for page in SHOP_PAGES:
        hits = [text for text in page if card_title_score(text, target) >= CARD_NAME_MIN_SCORE]
        on_page = any(target.startswith(text) and len(text) > 1 for text in page)
        assert len(hits) == (1 if on_page else 0), (target, hits)


def test_multiple_orders_buy_in_one_visit(monkeypatch: pytest.MonkeyPatch) -> None:
    """一笔买完后不离开商店：记下买到的张数，滑回列表顶部，再找下一个房间。"""
    ctx = Mock()
    op = BagelBuyKeycard(ctx, [('房间甲', 3), ('房间乙', 2)])
    monkeypatch.setattr(op, '_ocr_texts', Mock(return_value=[]))
    monkeypatch.setattr(op, '_dialog_open', Mock(return_value=False))
    monkeypatch.setattr(op, '_in_shop', Mock(return_value=True))
    monkeypatch.setattr(op, '_at_main_page', Mock(return_value=False))
    op._scroll_count = 2
    assert op.finish_and_return().result == OperationRoundResultEnum.WAIT
    result = op.finish_and_return()
    assert result.is_success and result.status == '购买下一个房间的房卡'
    assert op.bought == [('房间甲', 3)]
    assert (op.room_name, op.count) == ('房间乙', 2)
    ctx.controller.click.assert_not_called()

    monkeypatch.setattr(op, '_match_card_rect', Mock(return_value=None))
    for _ in range(3):
        assert op.find_and_select_card().result == OperationRoundResultEnum.WAIT
    drags = [(drag.kwargs['start'].tuple(), drag.kwargs['end'].tuple()) for drag in ctx.controller.drag_to.call_args_list]
    assert drags == [((1100, 250), (1100, 750))] * 3

    op._gain_seen = True
    result = op.finish_and_return()
    assert op.bought == [('房间甲', 3), ('房间乙', 2)]
    assert result.result == OperationRoundResultEnum.WAIT
    ctx.controller.click.assert_called_once()
