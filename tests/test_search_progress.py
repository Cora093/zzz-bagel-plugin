"""出货格数：面板一打开总格数就定了，其余格子连续两帧为空才算数清。"""

from bagel.vision.search_progress import BagelSearchProgress
from bagel.vision.slots import SLOT_EMPTY, SLOT_ITEM, SLOT_LOADING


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
