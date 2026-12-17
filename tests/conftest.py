"""测试公共夹具：跳过操作节点间的真实睡眠，避免纯逻辑单测空等。"""

from __future__ import annotations

import json

import pytest
from one_dragon.base.operation.operation import Operation


@pytest.fixture(autouse=True)
def _skip_operation_round_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """屏蔽 ``Operation._after_round_wait`` 的 ``time.sleep``，保留返回值与状态机逻辑。"""
    monkeypatch.setattr(Operation, '_after_round_wait', lambda self, wait=None, wait_round_time=None: None)


@pytest.fixture
def layer_origins() -> dict[str, tuple[int, int]]:
    """从插件清单取图层偏移，供编辑器和真实底图的交叉检查使用。"""
    from bagel.defs import PLUGIN_DIR

    manifest = PLUGIN_DIR / 'assets/game_data/map_locator/layers.json'
    layers = json.loads(manifest.read_text(encoding='utf-8'))['layers']
    assert layers
    return {f"{layer['map_id']}/{layer['name']}": tuple(layer['origin']) for layer in layers}
