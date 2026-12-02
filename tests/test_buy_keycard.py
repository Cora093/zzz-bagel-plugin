"""自动买卡按仓库空位定张数（#91）：放不下的卡会进背包，入场核对零携带时停住。"""

from unittest.mock import Mock, call

import pytest
from one_dragon.base.geometry.point import Point
from one_dragon.base.operation.operation_round_result import OperationRoundResultEnum

from bagel.operation.buy_keycard import (
    CARD_NAME_MIN_SCORE,
    CONFIRM_BUTTON_POS,
    DIALOG_COUNT_RECT,
    DIALOG_ITEM_RECT,
    PLUS_BUTTON_POS,
    BagelBuyKeycard,
    buy_count_for_capacity,
    card_title_score,
)
from bagel.operation.pick_keycard import BagelPickKeycard


@pytest.mark.parametrize(('capacity', 'expected'), [
    ((270, 280), 10),
    ((279, 280), 1),
    ((280, 280), 0),
    (None, 1),
])
def test_buy_count_capped_by_free_slots(capacity: tuple[int, int] | None, expected: int) -> None:
    assert buy_count_for_capacity(10, capacity) == expected


@pytest.mark.parametrize('interruption', ['停止', '点击失败'])
def test_interrupted_exchange_does_not_confirm(
    interruption: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """任一加号丢失或运行被打断后，停止加量并保留未确认的兑换。"""
    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_context_running = True
    op = BagelBuyKeycard(ctx, '目标房间', count=2)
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
    op = BagelBuyKeycard(ctx, '目标房间', count=5)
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
    op = BagelBuyKeycard(ctx, '目标房间', count=5)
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


def test_no_card_switches_preset_filter_back_to_all_and_reports_capacity(monkeypatch: pytest.MonkeyPatch) -> None:
    """进仓库时已是门禁卡筛选：没卡后仍切回「全部」，结果带上全仓占用。"""
    op = BagelPickKeycard(Mock(), '房间', None, from_prepare=False)
    op.result = op.round_fail(BagelPickKeycard.STATUS_NO_CARD)
    monkeypatch.setattr(op, '_tooltip_open', lambda: False)

    monkeypatch.setattr(op, '_header', lambda: '门禁卡(0/280)')
    assert op._restore_filter().status == '点击全部筛选'

    monkeypatch.setattr(op, '_header', lambda: '全部(279/280)')
    result = op._restore_filter()
    assert result.status == BagelPickKeycard.STATUS_NO_CARD
    assert result.data == (279, 280)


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
