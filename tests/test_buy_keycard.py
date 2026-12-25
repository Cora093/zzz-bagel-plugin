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


def test_plan_keycard_orders_slots_quota_and_bounds() -> None:
    """按空位、额度与单笔上限分配各房间张数：多房间轮流分，读不到空位只买 1 张。"""
    # 单房间受空位与单笔上限约束
    assert plan_keycard_orders([('a', 10)], 999, (270, 280)) == [('a', 10)]
    assert plan_keycard_orders([('a', 10)], 999, (279, 280)) == [('a', 1)]
    assert plan_keycard_orders([('a', 40)], 999, (0, 280)) == [('a', ORDER_MAX_COUNT)]
    assert plan_keycard_orders([], 5, (0, 280)) == []

    # 多房间共享空位：够时各买所需，不够时一张一张轮流分，满仓不买，空位未知买 1 张
    for capacity, expected in (
        ((200, 280), [('a', 5), ('b', 4), ('c', 3)]),
        ((273, 280), [('a', 3), ('b', 2), ('c', 2)]),
        ((280, 280), []),
        (None, [('a', 1)]),
    ):
        assert plan_keycard_orders([('a', 5), ('b', 4), ('c', 3)], 999, capacity) == expected

    # 本次剩余额度同样一张一张轮流分，0 额度不买
    for quota, expected in ((7, [('a', 4), ('b', 3)]), (5, [('a', 3), ('b', 2)]), (0, [])):
        assert plan_keycard_orders([('a', 5), ('b', 5)], quota, (0, 280)) == expected


def _exchange(monkeypatch: pytest.MonkeyPatch, target: int, frames: list[int | tuple[str, str]]) -> BagelBuyKeycard:
    """每次截图切换到下一帧，商品行和数量栏必须来自同一次截图。"""
    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_context_running = True
    op = BagelBuyKeycard(ctx, [('目标房间', target)])
    monkeypatch.setattr('bagel.operation.buy_keycard.time.sleep', lambda _seconds: None)
    monkeypatch.setattr(op, '_dialog_open', lambda: True)
    index = -1

    def screenshot() -> None:
        nonlocal index
        index += 1
        assert index < len(frames)

    def ocr(rect: object) -> list[str]:
        assert index >= 0
        frame = frames[index]
        if isinstance(frame, int):
            frame = (f'{op.room_name} ×{frame}', f'兑换数量 x{frame}')
        assert rect in (DIALOG_ITEM_RECT, DIALOG_COUNT_RECT)
        return [frame[0] if rect == DIALOG_ITEM_RECT else frame[1]]

    monkeypatch.setattr(op, 'screenshot', Mock(side_effect=screenshot))
    monkeypatch.setattr(op, '_ocr_texts', ocr)
    return op


@pytest.mark.parametrize(('target', 'current'), [(1, 1), (3, 1), (3, 2), (3, 3), (ORDER_MAX_COUNT, 1)])
def test_exchange_reads_initial_and_final(monkeypatch: pytest.MonkeyPatch, target: int, current: int) -> None:
    op = _exchange(monkeypatch, target, [current, target])
    assert op.confirm_exchange().is_success
    assert op.screenshot.call_count == 2
    assert op.ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * (target - current) + [call(CONFIRM_BUTTON_POS)]
    assert op.submitted == [('目标房间', target)]


@pytest.mark.parametrize(('frames', 'plus', 'confirmed'), [
    ([1, 2, 2, 3, 3], 3, True),  # 吞一次加号，按实数补一次
    ([1, 2, 2, 2, 2], 3, False),  # 补点仍被吞
    ([1, 1, 2, 3], 2, True),  # 加号动画还在刷新
    ([1, ('目标房间×2', '兑换数量×3'), ('', ''), 3], 2, True),
    ([('', ''), ('', ''), 1, 3], 2, True),
    ([('另一房间×1', '兑换数量×1')], 0, False),
    ([1, ('另一房间×3', '兑换数量×3')], 2, False),
    ([('目标房间×1', '兑换数量×3')] * 3, 0, False),
    ([1] + [('目标房间×3', '兑换数量×2')] * 3, 2, False),
    ([1, 2, 2, ('另一房间×3', '兑换数量×3')], 3, False),
    ([3] + [('', '')] * 3, 0, False),
    ([4], 0, False),
    ([1, 4], 2, False),
    ([1, 2, 2, 4], 3, False),
])
def test_exchange_rechecks_before_clicking(
    monkeypatch: pytest.MonkeyPatch, frames: list[int | tuple[str, str]], plus: int, confirmed: bool,
) -> None:
    op = _exchange(monkeypatch, 3, frames)
    result = op.confirm_exchange()
    assert result.is_success if confirmed else result.is_fail
    assert op.screenshot.call_count == len(frames)
    assert op.ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * plus + [call(CONFIRM_BUTTON_POS)] * confirmed
    assert len(op.submitted) == int(confirmed)


@pytest.mark.parametrize('swallowed', [False, True])
@pytest.mark.parametrize('pauses', [0, 2])
def test_delayed_quantity_after_correction(monkeypatch: pytest.MonkeyPatch, swallowed: bool, pauses: int) -> None:
    """界面滞后于真实数量。补点后的首个 3 可能属于首轮，恢复后也须重新确认稳定。"""
    [(room, target)] = plan_keycard_orders([('目标房间', 3)], 3, (277, 280))
    frames = [1, 2, 2, *([3] * pauses), 3, 3 if swallowed else 4]
    op = _exchange(monkeypatch, target, frames)
    actual = 1
    received = 0
    plus = 0
    read = op._ocr_texts

    def click(point: Point) -> bool:
        nonlocal actual, received, plus
        if point == PLUS_BUTTON_POS:
            plus += 1
            if not (swallowed and plus == 2):
                actual += 1
        else:
            assert point == CONFIRM_BUTTON_POS
            received += actual
        return True

    def delayed(rect: object) -> list[str]:
        if rect == DIALOG_COUNT_RECT and 4 <= op.screenshot.call_count < 4 + pauses:
            op._on_pause()
        return read(rect)

    monkeypatch.setattr(op, '_ocr_texts', delayed)
    op.ctx.controller.click.side_effect = click
    for _ in range(pauses):
        assert op.confirm_exchange().result == OperationRoundResultEnum.WAIT
    result = op.confirm_exchange()
    assert plus == 3 and actual == (3 if swallowed else 4)
    assert received == (3 if swallowed else 0)
    assert op.ctx.controller.click.call_args_list.count(call(CONFIRM_BUTTON_POS)) == int(swallowed)
    assert op.submitted == ([(room, target)] if swallowed else [])
    assert result.is_success if swallowed else result.is_fail
    assert op.screenshot.call_count == len(frames)


@pytest.mark.parametrize('stop', [False, True])
def test_interrupted_exchange_does_not_confirm(monkeypatch: pytest.MonkeyPatch, stop: bool) -> None:
    op = _exchange(monkeypatch, 2, [1])

    def first_click(point: Point) -> bool:
        assert point == PLUS_BUTTON_POS
        op.ctx.run_context.is_context_stop = stop
        op.ctx.run_context.is_context_running = not stop
        return stop

    op.ctx.controller.click.side_effect = first_click
    assert op.confirm_exchange().is_fail
    op.ctx.controller.click.assert_called_once_with(PLUS_BUTTON_POS)


def test_resume_reads_actual_quantity_before_continuing(monkeypatch: pytest.MonkeyPatch) -> None:
    op = _exchange(monkeypatch, 5, [1, 3, 3, 5])

    def pause(point: Point) -> bool:
        assert point == PLUS_BUTTON_POS
        op.handle_resume()
        return True

    op.ctx.controller.click.side_effect = pause
    assert op.confirm_exchange().result == OperationRoundResultEnum.WAIT
    op.ctx.controller.click.side_effect = None
    assert op.confirm_exchange().is_success
    assert op.ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * 3 + [call(CONFIRM_BUTTON_POS)]


def test_repeated_pause_does_not_replenish_correction(monkeypatch: pytest.MonkeyPatch) -> None:
    # 首轮和补点的每次点击都触发暂停且被吞，最多发出 2 + 2 次加号。
    op = _exchange(monkeypatch, 3, [1] * 9)

    def pause(point: Point) -> bool:
        assert point == PLUS_BUTTON_POS
        op._on_pause()
        return True

    op.ctx.controller.click.side_effect = pause
    for _ in range(4):
        assert op.confirm_exchange().result == OperationRoundResultEnum.WAIT
    assert op.confirm_exchange().is_fail
    assert op.ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * 4
    assert op.submitted == []


def test_pause_during_final_read_invalidates_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    op = _exchange(monkeypatch, 3, [1, 3, 3, ('另一房间×3', '兑换数量×3')])
    read = op._ocr_texts

    def pause(rect: object) -> list[str]:
        if rect == DIALOG_COUNT_RECT and op.screenshot.call_count in (2, 3):
            op._on_pause()
        return read(rect)

    monkeypatch.setattr(op, '_ocr_texts', pause)
    for _ in range(2):
        assert op.confirm_exchange().result == OperationRoundResultEnum.WAIT
    assert op.confirm_exchange().is_fail
    assert op.ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * 2


@pytest.mark.parametrize('acknowledged', [False, True])
def test_pause_after_submit_never_replays(monkeypatch: pytest.MonkeyPatch, acknowledged: bool) -> None:
    op = _exchange(monkeypatch, 1, [1, 1])

    def submit(point: Point) -> bool:
        assert point == CONFIRM_BUTTON_POS
        op._on_pause()
        return acknowledged

    op.ctx.controller.click.side_effect = submit
    assert op.confirm_exchange().is_success == acknowledged
    monkeypatch.setattr(op, 'screenshot', Mock())
    monkeypatch.setattr(op, '_ocr_texts', Mock(return_value=[]))
    monkeypatch.setattr(op, '_at_main_page', lambda: False)
    monkeypatch.setattr(op, '_dialog_open', lambda: acknowledged)
    monkeypatch.setattr(op, '_in_shop', lambda: True)
    for _ in range(2):
        op._on_pause()
        assert op.confirm_exchange().is_success
        assert op.finish_and_return().result == OperationRoundResultEnum.WAIT
    result = op.finish_and_return()
    assert result.is_fail and '结果不明' in result.status
    op.ctx.controller.click.assert_called_once_with(CONFIRM_BUTTON_POS)
    assert op.submitted == [('目标房间', 1)]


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


def test_card_title_only_matches_own_card() -> None:
    """每屏只命中目标卡自己的标题；目标不在这一屏时不命中名字相近的其他卡（#139）。"""
    for target in CARD_NAMES:
        for page in SHOP_PAGES:
            hits = [text for text in page if card_title_score(text, target) >= CARD_NAME_MIN_SCORE]
            on_page = any(target.startswith(text) and len(text) > 1 for text in page)
            assert len(hits) == (1 if on_page else 0), (target, hits)


def test_multiple_orders_buy_in_one_visit(monkeypatch: pytest.MonkeyPatch) -> None:
    """两笔各吞一次点击，各自补点后只提交一次，换房间前滑回商品列表顶部。"""
    op = _exchange(monkeypatch, 3, [1, 2, 2, 3, 3, 1, 1, 1, 2, 2])
    op.orders = (('房间甲', 3), ('房间乙', 2))
    op._scroll_count = 2
    for index in range(2):
        assert op.confirm_exchange().is_success
        op._on_pause()
        with monkeypatch.context() as result_page:
            result_page.setattr(op, 'screenshot', Mock())
            result_page.setattr(op, '_ocr_texts', Mock(side_effect=[['获得'], []]))
            result_page.setattr(op, '_dialog_open', lambda: False)
            result_page.setattr(op, '_in_shop', Mock(return_value=index == 0))
            result_page.setattr(op, '_at_main_page', Mock(return_value=index == 1))
            assert op.finish_and_return().result == OperationRoundResultEnum.WAIT
            result = op.finish_and_return()
            assert result.is_success
        if index == 0:
            assert result.status == '购买下一个房间的房卡'
            for _ in range(3):
                assert op.find_and_select_card().result == OperationRoundResultEnum.WAIT
    assert list(op.orders) == op.submitted
    assert op.ctx.controller.click.call_args_list.count(call(CONFIRM_BUTTON_POS)) == 2
    assert op.ctx.controller.click.call_args_list.count(call(PLUS_BUTTON_POS)) == 5
    drags = [(drag.kwargs['start'].tuple(), drag.kwargs['end'].tuple()) for drag in op.ctx.controller.drag_to.call_args_list]
    assert drags == [((1100, 250), (1100, 750))] * 3
