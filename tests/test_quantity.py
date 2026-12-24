"""物品数量 OCR 解析与异常边界单测。"""

from __future__ import annotations

from unittest.mock import Mock

import numpy as np
import pytest
from one_dragon.base.geometry.point import Point

from bagel.vision.quantity import parse_quantity, read_quantity


@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        ('1', 1),
        (' 12 ', 12),
        ('三', 3),
        ('一零', 10),
        ('Lv.5', 1),
        ('LV 10', 1),
        ('0', None),
        ('00', None),
        ('', None),
        ('1~', None),
        ('²', None),
        ('³', None),
        ('¹', None),
        ('①', None),
        ('一²', None),
        ('٢', None),
        ('1\n', None),
        ('9' * 5000, None),
    ],
)
def test_parse_quantity_boundaries(text: str, expected: int | None) -> None:
    """仅接受 ASCII 数字（含逐字中文数字）与 Lv 等级，拦截上标、圈号与超长数字串。"""
    assert parse_quantity(text) == expected


def test_read_quantity_handles_ocr_edge_outputs() -> None:
    """OCR 越界、抛异常、返回 None、上标/超长串或异常对象时均安全返回 None。"""
    screen = np.zeros((1080, 1920, 3), np.uint8)
    ctx = Mock()

    # 裁剪越界直接返回 None，不调用 OCR
    assert read_quantity(ctx, screen, Point(10, 10)) is None
    ctx.ocr.run_ocr_single_line.assert_not_called()

    center = Point(300, 300)
    ctx.ocr.run_ocr_single_line.return_value = ' 5 '
    assert read_quantity(ctx, screen, center) == 5

    for raw in ('²', '①', '一²', '9' * 5000, None):
        ctx.ocr.run_ocr_single_line.return_value = raw
        assert read_quantity(ctx, screen, center) is None

    class _BadStr:
        def __str__(self) -> str:
            raise RuntimeError('broken str')

    ctx.ocr.run_ocr_single_line.return_value = _BadStr()
    assert read_quantity(ctx, screen, center) is None

    ctx.ocr.run_ocr_single_line.side_effect = RuntimeError('ocr boom')
    assert read_quantity(ctx, screen, center) is None
