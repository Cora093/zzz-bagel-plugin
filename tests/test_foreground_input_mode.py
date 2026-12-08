"""检查一条龙开着后台模式时，贝果运行期间改用前台键鼠，结束后恢复（#169）。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from bagel.operation.operation import foreground_input_mode


class _FakeController:
    """只记录模式切换的控制器替身。"""

    def __init__(self, background_mode: bool) -> None:
        self.background_mode: bool = background_mode
        self.calls: list[tuple[str, str | None]] = []

    def enable_foreground_mode(self) -> None:
        self.background_mode = False
        self.calls.append(('foreground', None))

    def enable_background_mode(self, gamepad_type: str = 'xbox') -> None:
        self.background_mode = True
        self.calls.append(('background', gamepad_type))


def _ctx(controller: _FakeController, gamepad_type: str = 'ds4') -> SimpleNamespace:
    return SimpleNamespace(
        controller=controller,
        game_config=SimpleNamespace(background_gamepad_type=gamepad_type),
    )


def test_background_mode_switches_to_foreground_and_restores() -> None:
    controller = _FakeController(background_mode=True)
    with foreground_input_mode(_ctx(controller)):
        assert controller.background_mode is False
    assert controller.calls == [('foreground', None), ('background', 'ds4')]


def test_background_mode_restored_after_exception() -> None:
    controller = _FakeController(background_mode=True)
    with pytest.raises(RuntimeError), foreground_input_mode(_ctx(controller, 'xbox')):
        raise RuntimeError('运行出错')
    assert controller.background_mode is True
    assert controller.calls[-1] == ('background', 'xbox')


def test_foreground_mode_untouched() -> None:
    controller = _FakeController(background_mode=False)
    with foreground_input_mode(_ctx(controller)):
        pass
    assert controller.calls == []
