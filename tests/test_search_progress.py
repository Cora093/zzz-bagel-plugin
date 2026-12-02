"""出货格数与延迟非空登记：区分短时光效与真实揭示。"""

from bagel.vision.item_vision import ITEM_TYPE_OTHER, BagelSlotMark
from bagel.vision.search_progress import BagelSearchProgress
from bagel.vision.slots import SLOT_EMPTY, SLOT_ITEM, SLOT_LOADING, SLOT_REVEALING


def test_output_count_waits_for_all_slots_settled() -> None:
    progress = BagelSearchProgress()
    progress.observe([SLOT_LOADING, SLOT_LOADING, SLOT_EMPTY, None], 1.0, 0.0)
    assert progress.output_count() is None
    progress.observe([SLOT_LOADING, SLOT_ITEM, SLOT_EMPTY, None], 2.0, 0.1)
    assert progress.output_count() is None
    progress.observe([SLOT_LOADING, SLOT_ITEM, SLOT_EMPTY, SLOT_EMPTY], 3.0, 0.2)
    assert progress.output_count() is None
    progress.observe([SLOT_ITEM, SLOT_ITEM, SLOT_EMPTY, SLOT_EMPTY], 4.0, 0.3)
    assert progress.output_count() == 2


def test_brief_flare_blocks_finish_without_permanent_upgrade() -> None:
    """登记完成后 267ms 邻格光效（多帧读为揭示中）只暂挡收尾，不永久升级为待确认。"""
    progress = BagelSearchProgress()
    progress.observe([SLOT_EMPTY, SLOT_LOADING, SLOT_EMPTY], 10.00, 0.00)
    progress.observe([SLOT_EMPTY, SLOT_REVEALING, SLOT_EMPTY], 10.12, 0.12)
    assert 2 not in progress.required
    # 连续多帧、总跨度 267ms 的光效（约 117ms 一轮采到 3 帧）
    for stamp in (10.24, 10.36, 10.50):
        progress.observe([SLOT_EMPTY, SLOT_ITEM, SLOT_REVEALING], stamp, stamp - 10.0)
        assert 2 in progress.pending
        assert 2 not in progress.required
    # 光效退去，连续两帧读空后解除待确认
    progress.observe([SLOT_EMPTY, SLOT_ITEM, SLOT_EMPTY], 10.62, 0.62)
    assert 2 in progress.pending
    progress.observe([SLOT_EMPTY, SLOT_ITEM, SLOT_EMPTY], 10.74, 0.74)
    assert 2 not in progress.pending
    assert 2 not in progress.required


def test_sustained_late_active_upgrades_to_required() -> None:
    """登记完成后持续非空满 0.5 秒仍升级为必须揭示。"""
    progress = BagelSearchProgress()
    progress.observe([SLOT_EMPTY, SLOT_EMPTY], 1.00, 0.00)
    progress.observe([SLOT_EMPTY, SLOT_EMPTY], 1.12, 0.12)
    progress.observe([SLOT_EMPTY, SLOT_REVEALING], 1.24, 0.24)
    progress.observe([SLOT_EMPTY, SLOT_REVEALING], 1.60, 0.60)
    assert 1 not in progress.required
    progress.observe([SLOT_EMPTY, SLOT_REVEALING], 1.74, 0.74)
    assert 1 in progress.required


def _registered_progress(count: int = 2) -> BagelSearchProgress:
    """两帧都有物品的已登记搜查，帧时间 1.0、1.12。"""
    progress = BagelSearchProgress()
    progress.observe([SLOT_ITEM] * count, 1.00, 0.00)
    progress.observe([SLOT_ITEM] * count, 1.12, 0.12)
    return progress


def _step(progress: BagelSearchProgress, stamp: float, marks: list[BagelSlotMark]) -> list[BagelSlotMark]:
    """喂一帧并按该帧读数确认。"""
    progress.observe([SLOT_ITEM] * len(progress.states), stamp, stamp - 1.0)
    return progress.ready_items(marks, stamp - 1.0)


def _mark(index: int, quality: str, item_type: str) -> BagelSlotMark:
    from one_dragon.base.geometry.point import Point

    return BagelSlotMark(index=index, center=Point(0, 0), quality=quality, item_type=item_type)


def test_unmatched_badge_is_confirmed_after_stable_period() -> None:
    """角标没匹配到模板的物品，读数稳定满 1.5 秒后确认，不再一直待确认。"""
    progress = _registered_progress(1)
    other = _mark(0, 'S', ITEM_TYPE_OTHER)
    ready: list[BagelSlotMark] = []
    for stamp in (1.24, 1.60, 2.00, 2.40, 2.70):
        ready = _step(progress, stamp, [other])
        assert ready == []
        assert 0 in progress.pending
    ready = _step(progress, 2.80, [other])
    assert [mark.index for mark in ready] == [0]
    assert 0 not in progress.pending


def test_unmatched_badge_flicker_restarts_stable_period() -> None:
    """揭示动画里品质或类型摆动时重新计时，摆动期间不确认。"""
    progress = _registered_progress(1)
    assert _step(progress, 1.24, [_mark(0, 'S', ITEM_TYPE_OTHER)]) == []
    assert _step(progress, 1.80, [_mark(0, '?', ITEM_TYPE_OTHER)]) == []
    assert _step(progress, 2.60, [_mark(0, 'S', ITEM_TYPE_OTHER)]) == []
    # 自 2.60 起稳定，满 1.5 秒后才确认
    assert _step(progress, 3.50, [_mark(0, 'S', ITEM_TYPE_OTHER)]) == []
    assert _step(progress, 4.20, [_mark(0, 'S', ITEM_TYPE_OTHER)]) != []


def test_known_type_confirmation_is_unchanged() -> None:
    """已识别类型仍是两帧一致就确认，不受「其他」稳定时长影响。"""
    progress = _registered_progress(1)
    assert _step(progress, 1.24, [_mark(0, 'S', '材料')]) == []
    ready = _step(progress, 1.36, [_mark(0, 'S', '材料')])
    assert [mark.index for mark in ready] == [0]
