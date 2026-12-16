"""出售后的现场回放。只模拟各帧的识别结果和点击，使用真实操作节点和边。"""

from unittest.mock import Mock

import numpy as np
import pytest

from bagel.operation import clean
from bagel.operation.clean import BagelCleanWarehouse

_IDLE = {'放入仓库', '批量出售'}
_PENDING = {'取消出售', '取消选择', '确认出售'}
_EMPTY = {'取消出售', '批量选择', '确认出售'}
_PREVIEW = {'出售确认标题', '出售弹窗确认'}
_GAIN = {'出售获得标题', '出售获得货币', '出售获得确认'}
_SELL = (_IDLE, _EMPTY, {'快速选择标题'}, {'快速选择标题'}, {'筛选确认', '快速选择标题'}, _PENDING, _PENDING, _PREVIEW)


class Sale:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.op = op = BagelCleanWarehouse(Mock(), ('筛选-贵重物品', '筛选-A'))
        self.time = 0.0
        self.fields = {
            '仓库数量': '全部(213/280)', '齿轮硬币余额': '506075759', '待售金额': '1220000',
            '出售预估价值': '1220000', '筛选数量': '符合以上条件的道具数量：12', '出售获得数量': '1220000',
        }
        self.safe = ()
        self.clicks = []
        self.shots = Mock()
        monkeypatch.setattr(clean, 'safe_occupied_indices', lambda _: self.safe)
        monkeypatch.setattr(clean, 'read_area', lambda *args: self.fields[args[-1]])
        monkeypatch.setattr(clean, 'read_coin_value', lambda *args: self.fields[args[-1]])
        monkeypatch.setattr('bagel.screenshot.save_screenshot', self.shots)
        monkeypatch.setattr(BagelCleanWarehouse, 'operation_usage_time', property(lambda _: self.time))
        monkeypatch.setattr(op, '_filter_states', lambda: {key: key in op.filter_areas for key in clean.FILTER_AREAS})
        monkeypatch.setattr(op, 'round_by_find_and_click_area', self.click)
        op.last_screenshot = np.zeros((2, 2, 3), dtype=np.uint8)
        op.need_check_game_win = False
        op._init_network()

    def click(self, _image, _screen, area, **_kwargs):
        assert area in self.visible
        self.op.node_clicked = True
        self.clicks.append(area)
        return self.op.round_success(area)

    def step(self, visible, delta=0.5, *, stale=False):
        op = self.op
        self.time += delta
        if not stale:
            op.last_screenshot_time = self.time
        self.visible = visible
        op._has_area = visible.__contains__
        result = op._current_node.op_method(op)
        if result.is_success:
            op._current_node = op._get_next_node(result)
            op._reset_status_for_new_node()
        return result

    def sell(self):
        for state in _SELL:
            assert self.step(state).is_success
        assert self.op._current_node.cn == '等待回到仓库'

    def pending(self):
        for _ in range(5):
            self.step(_PENDING, delta=1)


def test_pending_reselects_once_and_confirms_sale(monkeypatch):
    """#212 的待售底栏需要退出、核对、从头筛选。第二次售出后只记录一次金额。"""
    sale = Sale(monkeypatch)
    sale.sell()
    assert '待售' in sale.step(_PENDING).status
    sale.pending()
    assert sale.clicks[-1] == '取消出售'
    assert sale.step(_IDLE).is_success
    sale.sell()
    assert sale.clicks.count('批量选择') == sale.clicks.count('出售弹窗确认') == 2
    sale.step(_GAIN)
    sale.step(_GAIN)
    assert sale.clicks.count('出售获得确认') == 1
    sale.fields['仓库数量'] = '全部(201/280)'
    done = sale.step(_IDLE)
    assert done.status == sale.op.STATUS_DONE and done.data == {'sale_coins': 1220000}
    assert sale.op._current_node is None
    assert sale.shots.call_count == 2


@pytest.mark.parametrize(('key', 'value'), [
    ('仓库数量', '全部(211/280)'), ('仓库数量', '全部(213/300)'), ('仓库数量', '贵重物品(213/280)'),
    ('仓库数量', ''), ('齿轮硬币余额', '506075760'), ('齿轮硬币余额', '506075759K'),
    ('待售金额', '1230000'), ('待售金额', ''),
])
def test_inventory_or_price_mismatch_never_retries(monkeypatch, key, value):
    sale = Sale(monkeypatch)
    sale.sell()
    initial = sale.fields[key]
    sale.fields[key] = value
    sale.step(_PENDING)
    sale.fields[key] = initial
    sale.pending()
    result = sale.step(_PENDING, delta=20)
    assert result.is_fail and '待售界面' in result.status
    assert '取消出售' not in sale.clicks
    assert sale.clicks.count('出售弹窗确认') == 1


@pytest.mark.parametrize('changed', [(2,), None])
def test_safety_box_must_be_unchanged(monkeypatch, changed):
    sale = Sale(monkeypatch)
    sale.sell()
    sale.safe = changed
    sale.pending()
    assert '取消出售' not in sale.clicks


@pytest.mark.parametrize('invalid', ['齿轮硬币余额', '出售预估价值'])
def test_missing_optional_evidence_does_not_block_success(monkeypatch, invalid):
    sale = Sale(monkeypatch)
    sale.fields[invalid] = ''
    sale.sell()
    sale.pending()
    assert '取消出售' not in sale.clicks
    sale.step(_GAIN)
    sale.fields['仓库数量'] = '全部(201/280)'
    assert sale.step(_IDLE).status == sale.op.STATUS_DONE
    sale.shots.assert_not_called()


@pytest.mark.parametrize(('state', 'label'), [(_PREVIEW, '出售确认弹窗'), (set(), '未知画面'), (_GAIN, '获得硬币弹窗')])
def test_timeout_reports_last_state_and_never_reconfirms(monkeypatch, state, label):
    sale = Sale(monkeypatch)
    sale.sell()
    for _ in range(4):
        sale.step(state, delta=2)
    failed = sale.step(state, delta=12)
    assert failed.is_fail and label in failed.status
    assert sale.clicks.count('出售弹窗确认') == 1
    assert sale.clicks.count('出售获得确认') <= 1
    sale.shots.assert_called_once()


def test_stale_frames_and_switches_cannot_trigger_recovery(monkeypatch):
    sale = Sale(monkeypatch)
    sale.sell()
    sale.step(_PENDING)
    for _ in range(5):
        sale.step(_PENDING, stale=True)
    sale.step(_PENDING)
    sale.step(set())
    for _ in range(4):
        sale.step(_PENDING, delta=0.1)
    assert '取消出售' not in sale.clicks
    sale.op.handle_pause()
    sale.pending()
    assert '取消出售' not in sale.clicks


@pytest.mark.parametrize('late', [True, False])
def test_gain_even_without_amount_prevents_resale(monkeypatch, late):
    sale = Sale(monkeypatch)
    sale.sell()
    if late:
        sale.pending()
    sale.fields['出售获得数量'] = ''
    sale.step(_GAIN)
    sale.pending()
    sale.fields['仓库数量'] = '全部(201/280)'
    done = sale.step(_IDLE)
    assert done.status == sale.op.STATUS_DONE and done.data == {'sale_coins': None}
    assert sale.clicks.count('出售获得确认') == 1
    assert sale.clicks.count('取消出售') == int(late)
    assert sale.clicks.count('批量选择') == 1


@pytest.mark.parametrize('sold', [True, False])
def test_unselected_exits_and_verifies_without_retry(monkeypatch, sold):
    sale = Sale(monkeypatch)
    sale.sell()
    for _ in range(4):
        sale.step(_EMPTY, delta=1)
    assert sale.clicks.count('取消出售') == 1
    if sold:
        sale.fields['仓库数量'] = '全部(201/280)'
    result = sale.step(_IDLE)
    assert result.is_success == sold
    assert not result.is_success or result.status == sale.op.STATUS_DONE
    assert sale.clicks.count('批量选择') == 1


def test_partial_gain_disables_retry_without_click(monkeypatch):
    sale = Sale(monkeypatch)
    sale.sell()
    sale.step({'出售获得标题'} | _PENDING)
    sale.pending()
    assert '出售获得确认' not in sale.clicks and '取消出售' not in sale.clicks


def test_sale_with_remaining_safe_items_still_verifies_changed_slots(monkeypatch):
    sale = Sale(monkeypatch)
    sale.op.allow_safe_items = True
    sale.safe = (0, 1)
    sale.sell()
    sale.safe = (1,)
    sale.pending()
    assert '取消出售' not in sale.clicks
    assert sale.step(_IDLE).status == sale.op.STATUS_DONE


@pytest.mark.parametrize(('key', 'value', 'fail_at'), [
    ('筛选数量', '数量：0', 3), ('筛选数量', '数量：7', 3),
    ('齿轮硬币余额', '500', 0), ('待售金额', '230000', 6), ('出售预估价值', '230000', 7),
])
def test_recovery_checks_the_same_batch_before_resubmitting(monkeypatch, key, value, fail_at):
    sale = Sale(monkeypatch)
    sale.sell()
    sale.pending()
    assert sale.step(_IDLE).status == '重新筛选本步'
    sale.fields[key] = value
    for index, state in enumerate(_SELL):
        result = sale.step(state)
        if index == fail_at:
            assert result.is_fail
            break
        assert result.is_success
    assert sale.clicks.count('出售弹窗确认') == 1


def test_no_third_attempt_or_retry_on_unsold_idle(monkeypatch):
    sale = Sale(monkeypatch)
    sale.sell()
    sale.pending()
    assert sale.step(_IDLE).status == '重新筛选本步'
    sale.sell()
    sale.pending()
    assert sale.clicks.count('取消出售') == 1
    assert sale.step(_IDLE).is_fail


def test_changed_inventory_after_cancel_never_retries(monkeypatch):
    sale = Sale(monkeypatch)
    sale.sell()
    sale.pending()
    sale.fields['仓库数量'] = '全部(201/280)'
    assert sale.step(_IDLE).status == sale.op.STATUS_DONE
    assert sale.clicks.count('出售弹窗确认') == 1


@pytest.mark.parametrize('pause_at', [0, 6, 7])
def test_pause_during_recovery_disables_reconfirmation(monkeypatch, pause_at):
    sale = Sale(monkeypatch)
    sale.sell()
    sale.pending()
    assert sale.step(_IDLE).status == '重新筛选本步'
    for state in _SELL[:pause_at]:
        assert sale.step(state).is_success
    sale.op.handle_pause()
    assert sale.step(_SELL[pause_at]).is_fail
    assert sale.clicks.count('出售弹窗确认') == 1


def test_reuse_starts_with_fresh_evidence(monkeypatch):
    sale = Sale(monkeypatch)
    sale.sell()
    sale.pending()
    assert sale.step(_IDLE).status == '重新筛选本步'
    sale.sell()
    sale.step(_GAIN)
    sale.fields['仓库数量'] = '全部(201/280)'
    assert sale.step(_IDLE).status == sale.op.STATUS_DONE

    monkeypatch.setattr(clean.BagelOperation, 'handle_init', lambda _: None)
    sale.op.handle_init()
    sale.op._init_network()
    assert sale.op.sale_coins is None
    sale.fields.update({'齿轮硬币余额': '507295759', '待售金额': '500', '出售预估价值': '500', '筛选数量': '数量：1'})
    sale.sell()
    sale.pending()
    assert sale.step(_IDLE).status == '重新筛选本步'


def test_empty_filter_only_cancels(monkeypatch):
    sale = Sale(monkeypatch)
    sale.fields['筛选数量'] = '数量：0'
    for state in _SELL[:5]:
        assert sale.step(state).is_success
    assert sale.step(_EMPTY).status == '跳过出售'
    assert sale.step(_EMPTY).status == '取消出售'
    assert sale.step(_IDLE).status == sale.op.STATUS_SKIPPED
    assert '出售弹窗确认' not in sale.clicks


def test_retry_awaits_fresh_idle_and_never_reclicks_pending(monkeypatch):
    sale = Sale(monkeypatch)
    sale.sell()
    sale.pending()
    assert sale.step(_IDLE).status == '重新筛选本步'
    assert not sale.step(_IDLE, stale=True).is_success
    for state in _SELL[:6]:
        assert sale.step(state).is_success
    sale.op.node_clicked = True
    assert not sale.step(_PENDING).is_success
    assert sale.step(_PREVIEW).status == '确认出售'
    assert sale.clicks.count('确认出售') == 1
    assert sale.step(_PREVIEW).is_success
    assert sale.clicks.count('出售弹窗确认') == 2
