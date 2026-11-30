"""延迟非空登记：区分短时光效与真实揭示。"""

from bagel.vision.search_progress import BagelSearchProgress
from bagel.vision.slots import SLOT_EMPTY, SLOT_ITEM, SLOT_LOADING, SLOT_REVEALING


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
