"""自动买卡：按仓库空位和本次额度分配各房间张数（#91、#157），兑换数量核对与多房间连续购买。"""

from unittest.mock import Mock, call

import pytest
from one_dragon.base.geometry.point import Point
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.base.operation.operation_round_result import OperationRoundResultEnum

from bagel.operation.buy_keycard import (
    CARD_NAME_MIN_SCORE,
    CONFIRM_BUTTON_POS,
    DIALOG_COUNT_RECT,
    DIALOG_ITEM_RECT,
    EXCHANGE_READ_TIMEOUT_SECONDS,
    ORDER_MAX_COUNT,
    PLUS_BUTTON_POS,
    SHOP_BACK_POS,
    BagelBuyKeycard,
    card_title_score,
    dialog_card_matches,
    parse_exchange_item,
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


def _exchange(
    monkeypatch: pytest.MonkeyPatch, target: int, frames: list[int | tuple[str, str] | None],
    room: str = '目标房间',
) -> BagelBuyKeycard:
    """每次截图切换到下一帧，商品行和数量栏必须来自同一次截图；None 表示弹窗尚未打开。"""
    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_context_running = True
    op = BagelBuyKeycard(ctx, [(room, target)])
    monkeypatch.setattr('bagel.operation.buy_keycard.time.sleep', lambda _seconds: None)
    index = -1

    def screenshot() -> None:
        nonlocal index
        index += 1
        assert index < len(frames), f'screenshot overflow: {index} >= {len(frames)}'

    def dialog_open() -> bool:
        assert index >= 0
        return frames[index] is not None

    def ocr(rect: object) -> list[str]:
        assert index >= 0
        frame = frames[index]
        assert frame is not None
        if isinstance(frame, int):
            frame = (f'{op.room_name} ×{frame}', f'兑换数量 x{frame}')
        assert rect in (DIALOG_ITEM_RECT, DIALOG_COUNT_RECT)
        return [frame[0] if rect == DIALOG_ITEM_RECT else frame[1]]

    monkeypatch.setattr(op, '_dialog_open', dialog_open)
    monkeypatch.setattr(op, 'screenshot', Mock(side_effect=screenshot))
    monkeypatch.setattr(op, '_ocr_texts', ocr)
    return op


@pytest.mark.parametrize(('target', 'current', 'frames'), [
    (1, 1, [1]),
    (3, 1, [1, 3]),
    (3, 2, [2, 3]),
    (3, 3, [3]),
    (ORDER_MAX_COUNT, 1, [1, ORDER_MAX_COUNT]),
])
def test_exchange_reads_initial_and_final(
    monkeypatch: pytest.MonkeyPatch, target: int, current: int, frames: list[int],
) -> None:
    """目标已达标时跳过加号与额外截帧；需加量时首帧核对、发送一轮加号、提交前再核对。"""
    op = _exchange(monkeypatch, target, frames)
    assert op.confirm_exchange().is_success
    assert op.screenshot.call_count == len(frames)
    assert op.ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * (target - current) + [call(CONFIRM_BUTTON_POS)]
    assert op.submitted == [('目标房间', target)]


@pytest.mark.parametrize(('frames', 'plus', 'confirmed'), [
    ([1, 2, 2, 2], 2, False),  # 吞点击或不追帧：绝不自动补点，停在确认前
    ([1, 2, 2, 3], 2, True),  # 延迟 2 帧后追上目标：仅发 2 次加号，确认一次
    ([1, 1, 2, 3], 2, True),  # 数量单调递增追上目标
    ([1, ('目标房间×2', '兑换数量×3'), ('', ''), 3], 2, True),  # 暂时异常重读后恢复
    ([('另一房间×1', '兑换数量×1'), 1, 3], 2, True),  # 首帧瞬态错名重读后恢复
    ([('另一房间×1', '兑换数量×1')] * 3, 0, False),  # 持续错名停在确认前
    ([1] + [('另一房间×3', '兑换数量×3')] * 3, 2, False),  # 加量后持续错名停在确认前
    ([('目标房间×1', '兑换数量×3')] * 3, 0, False),  # 初始两处不一致
    ([1] + [('目标房间×3', '兑换数量×2')] * 3, 2, False),  # 加量后两处持续不一致
    ([('', ''), ('', ''), 1, 3], 2, True),  # 初始前两帧空读，第 3 帧可读
    ([('', ''), ('', ''), ('', '')], 0, False),  # 初始持续读不清
    ([4], 0, False),  # 初始超量
    ([1, 4], 2, False),  # 加量后超量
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


@pytest.mark.parametrize(('swallowed', 'frames', 'expected_actual', 'confirmed'), [
    # 相同显示 [1, 2, 2, 2]：无论真实是吞点击(2)还是持续延迟(3)，都绝不补点也不确认（零超买）
    (True, [1, 2, 2, 2], 2, False),
    (False, [1, 2, 2, 2], 3, False),
    # 延迟帧在有限重读内追上目标 [1, 2, 2, 3]：仅一轮 2 次加号并精确成交 3 张
    (False, [1, 2, 2, 3], 3, True),
])
def test_same_display_different_actual_never_overbuys(
    monkeypatch: pytest.MonkeyPatch, swallowed: bool, frames: list[int], expected_actual: int, confirmed: bool,
) -> None:
    """移除自动补点后，两类相同显示不同真实数量均不追加加号、零超买。"""
    [(room, target)] = plan_keycard_orders([('目标房间', 3)], 3, (277, 280))
    op = _exchange(monkeypatch, target, frames)
    actual = 1
    received = 0
    plus = 0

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

    op.ctx.controller.click.side_effect = click
    result = op.confirm_exchange()
    assert plus == 2 and actual == expected_actual
    assert received == (3 if confirmed else 0)
    assert op.ctx.controller.click.call_args_list.count(call(CONFIRM_BUTTON_POS)) == int(confirmed)
    assert op.submitted == ([(room, target)] if confirmed else [])
    assert result.is_success if confirmed else result.is_fail
    assert op.screenshot.call_count == len(frames)


def test_large_order_rising_animation_waits_and_stalls_safely(monkeypatch: pytest.MonkeyPatch) -> None:
    """长数量严格递增追帧可达 30 张；停滞、超量、短暂回落及含等待/OCR 的 12 秒总时限均正确处理。"""
    # 1. 30 张持续严格递增追帧成功
    op30 = _exchange(monkeypatch, 30, [1] + list(range(2, 31)))
    assert op30.confirm_exchange().is_success
    assert op30.ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * 29 + [call(CONFIRM_BUTTON_POS)]
    assert op30.submitted == [('目标房间', 30)]

    # 2. 递增后停滞不足目标：3 帧停滞即停止，不补点不确认
    op_stall = _exchange(monkeypatch, 5, [1, 2, 3, 4, 4, 4])
    res = op_stall.confirm_exchange()
    assert res.is_fail and '不足目标 5 张' in (res.status or '')
    assert op_stall.ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * 4
    assert op_stall.submitted == []

    # 3. 30 张加量后超量立即拦截
    op_over = _exchange(monkeypatch, 30, [1, 31])
    res_over = op_over.confirm_exchange()
    assert res_over.is_fail and '超过目标 30 张' in (res_over.status or '')
    assert op_over.submitted == []

    # 4. 短暂回落计入停滞上限：未超停滞上限时若达标仍可确认，持续回落停滞满 3 次即停止
    op_brief_dip = _exchange(monkeypatch, 5, [1, 2, 3, 2, 5])
    assert op_brief_dip.confirm_exchange().is_success
    op_osc = _exchange(monkeypatch, 5, [1, 2, 3, 2, 3])
    res_osc = op_osc.confirm_exchange()
    assert res_osc.is_fail and '不足目标 5 张' in (res_osc.status or '')
    assert op_osc.submitted == []


@pytest.mark.parametrize('cross', ['before_wait', 'inside_wait', 'inside_ocr'])
def test_exchange_read_timeout_includes_wait_and_ocr(monkeypatch: pytest.MonkeyPatch, cross: str) -> None:
    """追帧 12 秒单调总时限包含等待与 OCR 耗时：11.85+0.3=12.15 与 OCR 结束于 12.9 均不得确认。"""
    room = '无力野人镇仓储中心二层板房'
    now = [0.0]
    op = _exchange(monkeypatch, 3, [1, 2, 3], room=room)

    def fake_sleep(seconds: float) -> None:
        if op.screenshot.call_count == 2:
            now[0] += seconds

    def fake_ocr(rect: object) -> list[str]:
        frame = op.screenshot.call_count
        if frame == 2:
            if cross == 'before_wait':
                now[0] = EXCHANGE_READ_TIMEOUT_SECONDS + 0.01
            elif cross == 'inside_wait':
                now[0] = EXCHANGE_READ_TIMEOUT_SECONDS - 0.15
            else:
                now[0] = EXCHANGE_READ_TIMEOUT_SECONDS - 0.4
        elif frame == 3 and cross == 'inside_ocr':
            now[0] = EXCHANGE_READ_TIMEOUT_SECONDS + 0.9
        return [(room if rect == DIALOG_ITEM_RECT else '兑换数量') + f'×{frame}']

    monkeypatch.setattr(op, '_ocr_texts', fake_ocr)
    monkeypatch.setattr('bagel.operation.buy_keycard.time.monotonic', lambda: now[0])
    monkeypatch.setattr('bagel.operation.buy_keycard.time.sleep', fake_sleep)
    res = op.confirm_exchange()
    assert now[0] > EXCHANGE_READ_TIMEOUT_SECONDS
    assert res.is_fail and '超时' in (res.status or '')
    assert op.ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * 2
    assert op.submitted == []


def test_duplicate_quantity_markers_rejected_on_initial_and_final(monkeypatch: pytest.MonkeyPatch) -> None:
    """全半角、额外数字与乘号变体（ｘ1×3、Ｘ1x3、✕1×3、*1×3、1×3 等）在首读与终读均拒绝。"""
    long_room = '无力野人镇仓储中心二层板房'
    bad_suffixes = (
        '×1×3', '×3×3', '×0x3', '×03', 'x1X3', '×1x3', '×1 3',
        'ｘ1×3', 'Ｘ1x3', '✕1×3', '*1×3', '1×3',
    )
    for bad_suffix in bad_suffixes:
        # 首读持续冲突：0 次加号、0 次确认
        op_init = _exchange(monkeypatch, 3, [(long_room + bad_suffix, '兑换数量×3')] * 3, room=long_room)
        assert op_init.confirm_exchange().is_fail, bad_suffix
        assert op_init.ctx.controller.click.call_args_list == [], bad_suffix
        assert op_init.submitted == [], bad_suffix
        # 加量后终读持续冲突：2 次加号、0 次确认
        op_final = _exchange(monkeypatch, 3, [1] + [(long_room + bad_suffix, '兑换数量×3')] * 3, room=long_room)
        assert op_final.confirm_exchange().is_fail, bad_suffix
        assert op_final.ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * 2, bad_suffix
        assert op_final.submitted == [], bad_suffix

    # 含数字卡名（中层7号样本收押区）及其全角数字/乘号正常通过，附加多余数字或改数字则拒绝
    digit_room = '中层7号样本收押区'
    assert parse_exchange_item(f'{digit_room}×3') == (digit_room, '3')
    assert parse_exchange_item('中层７号样本收押区ｘ３') == ('中层7号样本收押区', '3')
    assert dialog_card_matches('中层７号样本收押区', digit_room)
    assert not dialog_card_matches('中层7号样本收押区1', digit_room)
    assert not dialog_card_matches('中层8号样本收押区', digit_room)
    op_digit = _exchange(monkeypatch, 3, [('中层７号样本收押区ｘ１', '兑换数量ｘ１'), ('中层７号样本收押区ｘ３', '兑换数量ｘ３')], room=digit_room)
    assert op_digit.confirm_exchange().is_success
    assert op_digit.submitted == [(digit_room, 3)]

    # 拆框乱序拼出重复数量标记或额外数字同样拒绝
    for left_box, right_box in (
        (f'{long_room}×1', '×3'),
        (f'{long_room}✕1', '×3'),
        (f'{long_room}1', '×3'),
    ):
        ctx = Mock()
        ctx.run_context.is_context_stop = False
        ctx.run_context.is_context_running = True
        ctx.controller.click.return_value = True
        op_split = BagelBuyKeycard(ctx, [(long_room, 3)])
        monkeypatch.setattr('bagel.operation.buy_keycard.time.sleep', lambda _seconds: None)
        monkeypatch.setattr(op_split, '_dialog_open', lambda: True)
        monkeypatch.setattr(op_split, 'screenshot', Mock())
        ctx.ocr_service.get_ocr_result_list.side_effect = lambda image, rect, crop_first, lb=left_box, rb=right_box: (
            [
                Mock(data=rb, rect=Rect(1140, 424, 1180, 462)),
                Mock(data=lb, rect=Rect(790, 424, 1130, 462)),
            ]
            if rect == DIALOG_ITEM_RECT
            else [Mock(data='兑换数量×3', rect=Rect(870, 595, 1030, 630))]
        )
        assert op_split.confirm_exchange().is_fail, (left_box, right_box)
        assert ctx.controller.click.call_args_list == []
        assert op_split.submitted == []


def test_slow_dialog_load_waits_and_fails_after_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """慢弹窗最多等待 5 轮；选卡后暂停或等待中二次暂停保留剩余等待轮次，超限停止。"""
    op = _exchange(monkeypatch, 3, [None, None, None, 1, 3])
    for _ in range(3):
        assert op.confirm_exchange().result == OperationRoundResultEnum.WAIT
    assert op.confirm_exchange().is_success
    assert op.ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * 2 + [call(CONFIRM_BUTTON_POS)]

    # 选卡后尚未加量时发生暂停，仍完整享有 5 轮慢弹窗等待（与非暂停同为 5 帧）
    op_after_select = _exchange(monkeypatch, 3, [None, None, None, 1, 3])
    op_after_select.handle_resume()
    for _ in range(3):
        assert op_after_select.confirm_exchange().result == OperationRoundResultEnum.WAIT
    assert op_after_select.confirm_exchange().is_success
    assert op_after_select.screenshot.call_count == 5

    # 等待弹窗过程中二次暂停，已消耗轮次不重置，总等待仍严格封顶 5 轮
    op_mid_pause = _exchange(monkeypatch, 3, [None] * 6)
    assert op_mid_pause.confirm_exchange().result == OperationRoundResultEnum.WAIT
    op_mid_pause._on_pause()
    op_mid_pause.handle_resume()
    for _ in range(4):
        assert op_mid_pause.confirm_exchange().result == OperationRoundResultEnum.WAIT
    res_mid = op_mid_pause.confirm_exchange()
    assert res_mid.is_fail and '未能呼出' in (res_mid.status or '')
    assert op_mid_pause.screenshot.call_count == 6

    # 点击房卡前发生的暂停被 find_and_select_card 清零
    op_shop_pause = _exchange(monkeypatch, 3, [None, None, 1, 3])
    op_shop_pause._on_pause()
    monkeypatch.setattr(op_shop_pause, '_match_card_rect', lambda: Rect(500, 300, 700, 340))
    assert op_shop_pause.find_and_select_card().is_success
    assert not op_shop_pause._exchange_paused.is_set()
    op_shop_pause.ctx.controller.click.reset_mock()
    for _ in range(2):
        assert op_shop_pause.confirm_exchange().result == OperationRoundResultEnum.WAIT
    assert op_shop_pause.confirm_exchange().is_success


def test_ocr_reading_order_and_long_card_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """OCR 识别框按阅读顺序（先分行再从左到右）整理，兼容同行纵坐标抖动与长卡名折行。"""
    room = '无力野人镇仓储中心二层板房'
    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_context_running = True
    ctx.controller.click.return_value = True
    op = BagelBuyKeycard(ctx, [(room, 3)])
    monkeypatch.setattr('bagel.operation.buy_keycard.time.sleep', lambda _seconds: None)
    monkeypatch.setattr(op, '_dialog_open', lambda: True)
    monkeypatch.setattr(op, 'screenshot', Mock())

    # 第 1 帧：单行拆框乱序 + 纵坐标轻微抖动（×1 比卡名高 4px）；第 2 帧：长卡名两行折行乱序
    item_frames = iter([
        [
            Mock(data='×1', rect=Rect(1100, 422, 1140, 460)),
            Mock(data=room, rect=Rect(790, 426, 1090, 464)),
        ],
        [
            Mock(data='×3', rect=Rect(860, 450, 900, 474)),
            Mock(data='无力野人镇仓储中心二层板', rect=Rect(790, 420, 1200, 446)),
            Mock(data='房', rect=Rect(790, 452, 830, 474)),
        ],
    ])
    count_frames = iter([
        [Mock(data='×1', rect=Rect(990, 592, 1030, 628)), Mock(data='兑换数量', rect=Rect(870, 595, 980, 630))],
        [Mock(data='兑换数量×3', rect=Rect(870, 595, 1030, 630))],
    ])

    def ocr_list(image: object, rect: Rect, crop_first: bool) -> list[Mock]:
        assert crop_first
        return next(item_frames if rect == DIALOG_ITEM_RECT else count_frames)

    ctx.ocr_service.get_ocr_result_list.side_effect = ocr_list
    assert op.confirm_exchange().is_success
    assert op.ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * 2 + [call(CONFIRM_BUTTON_POS)]
    assert op.submitted == [(room, 3)]


def test_dialog_card_matches_unique_and_safe() -> None:
    """弹窗卡名复核允许 1 字 OCR 错漏/长名折行/括号变体，但严格排斥所有异卡与相似卡之间的模糊串。"""
    for target in CARD_NAMES:
        assert dialog_card_matches(target, target)
        for other in CARD_NAMES:
            if other != target:
                assert not dialog_card_matches(other, target), (other, target)
    assert dialog_card_matches('无力野人镇芝帮邦餐厅', '无力野人镇芝邦邦餐厅')
    assert dialog_card_matches('无力野人镇仓储中心二层板', '无力野人镇仓储中心二层板房')
    assert dialog_card_matches('顶层魂龛主机区', '顶层「魂龛」主机区')
    assert dialog_card_matches('顶层[魂龛]主机区', '顶层「魂龛」主机区')
    # 介于两张相似卡之间的模糊读数必须拒绝
    assert not dialog_card_matches('光映中心顶层会客室', '光映中心二层会客室')
    assert not dialog_card_matches('光映中心顶层会客室', '光映中心顶层会议室')
    assert not dialog_card_matches('中层研究区保化室', '中层研究区保藏室')
    assert not dialog_card_matches('中层研究区保化室', '中层研究区净化室')
    # 短名称严格匹配
    assert not dialog_card_matches('另一房间', '目标房间')
    assert not dialog_card_matches('目标房间A', '目标房间B')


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


@pytest.mark.parametrize('lag', range(6))
def test_pause_after_plus_with_manual_input_and_lag_never_overbuys(
    monkeypatch: pytest.MonkeyPatch, lag: int,
) -> None:
    """已发加号后暂停期间若有外部手动加量且画面滞后，恢复时立即保留现场停止，严禁续加或超买。"""
    room = '无力野人镇仓储中心二层板房'
    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_context_running = True
    op = BagelBuyKeycard(ctx, [(room, 3)])
    monkeypatch.setattr('bagel.operation.buy_keycard.time.sleep', lambda _seconds: None)
    actual = 1
    visible = 1
    history = [1]
    sent = 0
    purchased: list[int] = []

    def screenshot() -> None:
        nonlocal visible
        history.append(actual)
        visible = history[max(0, len(history) - 1 - lag)]

    def click(point: Point) -> bool:
        nonlocal actual, sent
        if point == PLUS_BUTTON_POS:
            actual += 1
            history.append(actual)
            if sent == 0:
                op._on_pause()
                actual += 1  # 暂停期间手动再加 1 张（真实已达 3）
                op.handle_resume()
            sent += 1
        else:
            assert point == CONFIRM_BUTTON_POS
            purchased.append(actual)
        return True

    monkeypatch.setattr(op, 'screenshot', screenshot)
    monkeypatch.setattr(op, '_dialog_open', lambda: True)
    monkeypatch.setattr(
        op, '_ocr_texts',
        lambda rect: [(room if rect == DIALOG_ITEM_RECT else '兑换数量') + f'×{visible}'],
    )
    ctx.controller.click.side_effect = click
    assert op.confirm_exchange().result == OperationRoundResultEnum.WAIT
    result = op.confirm_exchange()
    assert result.is_fail and '暂停' in (result.status or '') and '核对弹窗' in (result.status or '')
    assert sent == 1 and purchased == [] and op.submitted == []


def test_pause_during_initial_read_before_first_plus_stops_safely(monkeypatch: pytest.MonkeyPatch) -> None:
    """弹窗已显示并开始初读时发生暂停（即使首个加号未发），手动加一叠加旧帧 [1, 1, 3] 须保留现场停止且零加号零确认。"""
    room = '无力野人镇仓储中心二层板房'
    op = _exchange(monkeypatch, 3, [1, 1, 3], room=room)
    actual = [1]
    confirmed: list[int] = []
    read = op._ocr_texts

    def pause_on_first_read(rect: object) -> list[str]:
        if rect == DIALOG_COUNT_RECT and op.screenshot.call_count == 1:
            op._on_pause()
            actual[0] += 1  # 暂停期间手动加 1
            op.handle_resume()
        return read(rect)

    def click(point: Point) -> bool:
        if point == PLUS_BUTTON_POS:
            actual[0] += 1
        else:
            confirmed.append(actual[0])
        return True

    monkeypatch.setattr(op, '_ocr_texts', pause_on_first_read)
    op.ctx.controller.click.side_effect = click
    assert op.confirm_exchange().result == OperationRoundResultEnum.WAIT
    result = op.confirm_exchange()
    assert result.is_fail and '暂停' in (result.status or '') and '核对弹窗' in (result.status or '')
    assert op.ctx.controller.click.call_args_list == []
    assert confirmed == [] and op.submitted == []


def test_pause_during_final_read_after_plus_stops_safely(monkeypatch: pytest.MonkeyPatch) -> None:
    """已发加号后在终读阶段发生暂停，恢复后无法证实最新数量，直接保留现场停止且零确认。"""
    op = _exchange(monkeypatch, 3, [1, 3])
    read = op._ocr_texts

    def pause(rect: object) -> list[str]:
        if rect == DIALOG_COUNT_RECT and op.screenshot.call_count == 2:
            op._on_pause()
        return read(rect)

    monkeypatch.setattr(op, '_ocr_texts', pause)
    assert op.confirm_exchange().result == OperationRoundResultEnum.WAIT
    result = op.confirm_exchange()
    assert result.is_fail and '暂停' in (result.status or '')
    assert op.ctx.controller.click.call_args_list == [call(PLUS_BUTTON_POS)] * 2
    assert op.submitted == []


@pytest.mark.parametrize('acknowledged', [False, True])
def test_pause_after_submit_never_replays(monkeypatch: pytest.MonkeyPatch, acknowledged: bool) -> None:
    op = _exchange(monkeypatch, 1, [1])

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
    assert result.is_fail and '核对门禁卡和齿轮硬币' in (result.status or '')
    if acknowledged:
        assert '兑换弹窗未关闭，兑换结果不明，请核对门禁卡和齿轮硬币' in (result.status or '')
    else:
        assert '结果不明' in (result.status or '')
    op.ctx.controller.click.assert_called_once_with(CONFIRM_BUTTON_POS)
    assert op.submitted == [('目标房间', 1)]


def test_finish_and_return_separates_gain_close_return_and_keeps_confirmed_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """延迟回执、关弹窗过渡、退主页面加载及关弹窗后暂停均不误报结果不明。"""
    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_context_running = True
    ctx.controller.click.return_value = True
    op = BagelBuyKeycard(ctx, [('房间甲', 1)])
    op.submitted.append(('房间甲', 1))
    monkeypatch.setattr(op, 'screenshot', Mock())
    monkeypatch.setattr(op, 'round_by_click_area', Mock(return_value=Mock(is_success=True)))

    # 1. 延迟 2 帧后才弹出「获得」，重置计数；关「获得」后 1 帧过渡，再回商店
    states = iter([
        ([], True, True, False),    # 等回执 #1
        ([], True, True, False),    # 等回执 #2
        (['获得'], False, False, False),  # 见到「获得」并点击关闭
        ([], False, False, False),  # 关「获得」过渡帧
        ([], False, True, False),   # 回到商店，点击 SHOP_BACK_POS
        ([], False, False, False),  # 退回主页面加载帧 #1
        ([], False, False, False),  # 退回主页面加载帧 #2
        ([], False, False, False),  # 退回主页面加载帧 #3（触发菜单/返回兜底，绝不误报结果不明）
        ([], False, False, True),   # 回到主页面
    ])
    cur = {'ocr': [], 'dialog': False, 'shop': False, 'main': False}

    def next_state() -> None:
        cur['ocr'], cur['dialog'], cur['shop'], cur['main'] = next(states)

    monkeypatch.setattr(op, 'screenshot', Mock(side_effect=next_state))
    monkeypatch.setattr(op, '_ocr_texts', lambda _rect: cur['ocr'])
    monkeypatch.setattr(op, '_dialog_open', lambda: cur['dialog'])
    monkeypatch.setattr(op, '_in_shop', lambda: cur['shop'])
    monkeypatch.setattr(op, '_at_main_page', lambda: cur['main'])

    for step in range(8):
        if step == 5:
            # 关掉「获得」并确认回商店后暂停恢复，保留已确认事实
            op._on_pause()
            op.handle_resume()
        assert op.finish_and_return().result == OperationRoundResultEnum.WAIT
    res = op.finish_and_return()
    assert res.is_success
    assert call(SHOP_BACK_POS) in ctx.controller.click.call_args_list
    op.round_by_click_area.assert_called_once_with('菜单', '返回')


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
    """一次进商店买两笔：各发一轮加号、各提交一次，换房间前滑回商品列表顶部。"""
    op = _exchange(monkeypatch, 3, [1, 2, 3, 1, 2])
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
    assert op.ctx.controller.click.call_args_list.count(call(PLUS_BUTTON_POS)) == 3
    drags = [(drag.kwargs['start'].tuple(), drag.kwargs['end'].tuple()) for drag in op.ctx.controller.drag_to.call_args_list]
    assert drags == [((1100, 250), (1100, 750))] * 3


@pytest.mark.parametrize('sub_status', [
    '异常',
    '初始化失败',
    '缺少快捷手册副本或前往列表区域',
    '人工结束',
    '区域未配置 快捷手册',
])
def test_prepare_navigation_preserves_non_retryable_subop_errors(
    monkeypatch: pytest.MonkeyPatch, sub_status: str,
) -> None:
    """P0-5 反例：买卡准备阶段原样透传快捷手册子操作的异常/初始化失败/缺区，绝不改写且不触发复位。"""
    import numpy as np
    from one_dragon.base.operation.operation_base import OperationResult

    from bagel.operation import buy_keycard

    ctx = Mock()
    ctx.run_context.is_context_stop = False
    op = BagelBuyKeycard(ctx, [('房间一', 1)])
    op._init_network()
    op._current_node = op._node_map['准备前往商店']
    op.last_screenshot = np.zeros((2, 2, 3), dtype=np.uint8)
    monkeypatch.setattr(op, '_in_shop', lambda: False)
    monkeypatch.setattr(op, '_at_main_page', lambda: False)
    monkeypatch.setattr(op, 'screenshot', lambda: None)

    def fake_find_area(_img, screen_name: str, area_name: str):
        if (screen_name, area_name) == ('大世界-普通', '快捷手册'):
            return op.round_success(area_name)
        return op.round_retry(f'未找到 {area_name}')

    monkeypatch.setattr(op, 'round_by_find_area', fake_find_area)
    sub_op = Mock()
    sub_op.execute.return_value = OperationResult(False, sub_status)
    monkeypatch.setattr(buy_keycard, 'BagelOpenCompendium', lambda _ctx: sub_op)

    round_res = op.prepare_navigation()
    assert round_res.is_fail
    assert round_res.status == sub_status
    assert op.out_of_raid_retry_failure(OperationResult(False, round_res.status)) is None


def test_switch_shop_tabs_and_open_shop_missing_area_fail_without_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P0-5 反例：门卡专柜与主页面商店区域缺失立刻停机，不等待、不坐标兜底且不触发复位。"""
    import numpy as np
    from one_dragon.base.operation.operation_base import OperationResult

    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.screen_loader.get_area.return_value = None
    buy = BagelBuyKeycard(ctx, [('房间一', 1)])
    buy._init_network()
    buy.last_screenshot = np.zeros((2, 2, 3), dtype=np.uint8)

    buy._current_node = buy._node_map['切换门卡专柜']
    buy.node_clicked = True
    tab_res = buy.switch_shop_tabs()
    assert tab_res.is_fail and '区域未配置' in (tab_res.status or '')
    assert buy.out_of_raid_retry_failure(OperationResult(False, tab_res.status)) is None

    buy._current_node = buy._node_map['打开商店']
    monkeypatch.setattr(buy, '_in_shop', lambda: False)
    open_res = buy.open_shop()
    assert open_res.is_fail and '区域未配置' in (open_res.status or '')
    ctx.controller.click.assert_not_called()
    assert buy.out_of_raid_retry_failure(OperationResult(False, open_res.status)) is None
