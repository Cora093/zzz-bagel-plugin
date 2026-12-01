"""正式结算的失败分支与开房卡出售保护。"""

from unittest.mock import Mock

import pytest
from one_dragon.base.operation.operation_base import OperationResult

from bagel import app as bagel_app
from bagel.config import BagelConfig
from bagel.operation import settle
from bagel.operation.deposit import BagelDeposit
from bagel.operation.organize_backpack import BagelOrganizeBackpack


def test_defeat_during_exit_organize_uses_failure_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """在整理阶段阵亡，沿用阵亡帧和失败边，成功分支不能再读 HUD 或退出。"""
    app = bagel_app.BagelApp(Mock(), Mock(), Mock())
    app._round_needs_organize = True
    app._init_network()
    app._current_node = app._node_map['正常局退出']
    organizer = BagelOrganizeBackpack(Mock())
    organizer.last_screenshot_time = 12.0
    organizer.last_screenshot = Mock()
    organizer._previous_round_result = organizer.round_fail(organizer.STATUS_DEFEATED)
    failure = organizer.close_backpack()
    organizer.ctx.controller.screenshot.assert_not_called()
    monkeypatch.setattr(organizer, 'execute', lambda: OperationResult(False, failure.status))
    monkeypatch.setattr(bagel_app, 'BagelOrganizeBackpack', lambda *args, **kwargs: organizer)
    monkeypatch.setattr(bagel_app, 'release_flow_inputs', Mock())
    exit_op = Mock()
    monkeypatch.setattr(bagel_app, 'BagelExit', exit_op)
    read_income = Mock()
    monkeypatch.setattr(app, '_record_round_income', read_income)

    result = app.exit_after_success()
    assert result.is_fail and result.status == organizer.STATUS_DEFEATED
    assert app._get_next_node(result).cn == '失败局退出'
    assert app.last_screenshot is organizer.last_screenshot
    assert app.last_screenshot_time == 12.0
    read_income.assert_not_called()
    exit_op.assert_not_called()

    app._previous_round_result = result
    exit_op.return_value.execute.return_value = OperationResult(True, '已到结算仓库')
    save_frame = Mock(return_value=None)
    monkeypatch.setattr(bagel_app.screenshot, 'save_screenshot', save_frame)
    assert app.exit_after_defeat().is_success
    save_frame.assert_called_once_with(app.ctx, organizer.last_screenshot, 'BagelApp')
    read_income.assert_called_once_with(read_hud=False)
    assert app.consecutive_failures == 1 and app.success_rounds == 0


@pytest.mark.parametrize('capacity', ['10/100', '100/100'])
@pytest.mark.parametrize('remaining', [False, True])
def test_protected_only_sale_keeps_deposit_checks(
    capacity: str, remaining: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """仅出售门禁卡的合法方案被过滤为空后，保留满仓、残留复核和计数规则。"""
    config = object.__new__(BagelConfig)
    config.get = {
        'mode': 'keycard', 'keycard_room': 'windworn_motel_2f',
        'clean_mode': 'custom', 'clean_steps': [{'types': ['门禁卡'], 'qualities': ['S']}],
    }.get
    config.validate()
    op = settle.BagelSettleWarehouse(Mock(), True, filter_groups=config.clean_filter_groups())
    first_status = BagelDeposit.STATUS_FULL if remaining else BagelDeposit.STATUS_DONE
    deposit = Mock(return_value=OperationResult(True, first_status))
    monkeypatch.setattr(op, '_deposit', deposit)
    monkeypatch.setattr(op, '_warehouse_ready', lambda: True)
    monkeypatch.setattr(settle, 'safe_occupied_indices', lambda _: (0,) if remaining else ())
    monkeypatch.setattr(settle.screen, 'read_area', lambda *args: capacity)
    sale = Mock()
    monkeypatch.setattr(settle, 'BagelCleanWarehouse', sale)

    assert op.deposit_first().is_success
    assert op.clean_after_deposit().is_success
    assert not op.sale_completed and op.sale_coins is None
    sale.assert_not_called()
    result = op.deposit_after_sale()
    if remaining:
        assert result.is_fail
        assert deposit.call_count == 2
        deposit.assert_called_with(retry=True)
    else:
        deposit.assert_called_once_with()
        assert result.is_success
        assert op.verify_warehouse_capacity().status == BagelDeposit.STATUS_DONE
