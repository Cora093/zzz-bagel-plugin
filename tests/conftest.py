"""测试公共夹具：跳过操作节点间的真实睡眠，避免纯逻辑单测空等。"""

from __future__ import annotations

import pytest
from one_dragon.base.operation.operation import Operation


@pytest.fixture(autouse=True)
def _skip_operation_round_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """屏蔽 ``Operation._after_round_wait`` 的 ``time.sleep``，保留返回值与状态机逻辑。"""
    monkeypatch.setattr(Operation, '_after_round_wait', lambda self, wait=None, wait_round_time=None: None)
