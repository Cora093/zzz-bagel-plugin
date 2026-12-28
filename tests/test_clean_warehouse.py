"""出售后的现场回放。只模拟各帧的识别结果和点击，使用真实操作节点和边。"""

from unittest.mock import Mock

import numpy as np
import pytest
from one_dragon.base.operation.operation_round_result import OperationRoundResultEnum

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


def _reach_filter_node(sale: Sale, node: str) -> None:
    """推进到首次筛选的 tick_filter 或 read_count，保留可信基线。"""
    assert sale.step(_IDLE).is_success
    assert sale.step(_EMPTY).is_success
    assert sale.op._current_node.cn == '勾选筛选'
    if node == 'read_count':
        assert sale.step({'快速选择标题'}).is_success
        assert sale.op._current_node.cn == '读取筛选数量'


@pytest.mark.parametrize('node', ['tick_filter', 'read_count'])
@pytest.mark.parametrize('misses', [1, 2, 3])
def test_filter_missing_1_to_3_frames_recovers_without_using_recheck_quota(monkeypatch, node, misses):
    """连续丢 1~3 帧时仅短等 0.25s，恢复后不消耗额外复核额度，等待期间零点击。"""
    sale = Sale(monkeypatch)
    _reach_filter_node(sale, node)
    clicks_before = list(sale.clicks)
    for _ in range(misses):
        res = sale.step(set(), delta=0.25)
        assert not res.is_fail and not res.is_success
    assert sale.clicks == clicks_before
    assert sale.op._filter_rechecks_used == 0
    recovered = sale.step({'快速选择标题'}, delta=0.25)
    assert recovered.is_success
    assert sale.op._filter_rechecks_used == 0
    assert sale.clicks == clicks_before


@pytest.mark.parametrize('node', ['tick_filter', 'read_count'])
@pytest.mark.parametrize('recover_on', [1, 2, 0])
def test_filter_missing_4th_frame_enters_readonly_wait_and_recovers_or_stops(monkeypatch, node, recover_on):
    """第 4 次缺失进入只读等待（1/2、2/2），可在第 1/2 次复核恢复或耗尽后停机，全程零点击。"""
    sale = Sale(monkeypatch)
    _reach_filter_node(sale, node)
    clicks_before = list(sale.clicks)
    # 连续 4 次新帧缺失：前 3 次短等，第 4 次进入只读等待（1/2）
    for idx in range(4):
        res = sale.step(set(), delta=0.25)
        assert not res.is_fail and not res.is_success, idx
    assert sale.op._filter_wait_active is True
    assert sale.op._filter_rechecks_used == 1
    assert sale.clicks == clicks_before

    # 进入等待 1/2 后未到 2s 仍持续等待
    assert not sale.step(set(), delta=1.0).is_fail
    assert sale.op._filter_rechecks_used == 1
    assert sale.clicks == clicks_before

    if recover_on == 1:
        res = sale.step({'快速选择标题'}, delta=1.0)
        assert res.is_success
        assert sale.op._filter_wait_active is False
        assert sale.op._filter_rechecks_used == 1
        assert sale.clicks == clicks_before
        return

    # 到达第 1 次复核点仍缺失 -> 进入等待（2/2）
    res_second = sale.step(set(), delta=1.0)
    assert not res_second.is_fail and not res_second.is_success
    assert sale.op._filter_rechecks_used == 2
    assert sale.clicks == clicks_before

    if recover_on == 2:
        res = sale.step({'快速选择标题'}, delta=2.0)
        assert res.is_success
        assert sale.op._filter_wait_active is False
        assert sale.op._filter_rechecks_used == 2
        assert sale.clicks == clicks_before
        return

    # 第 2 次复核点仍缺失 -> 耗尽停机
    failed = sale.step(set(), delta=2.0)
    assert failed.is_fail and '仍无法确认快速选择' in failed.status
    assert sale.clicks == clicks_before


def test_filter_stale_or_backwards_timestamps_do_not_consume_or_extend_cap(monkeypatch):
    """重复或倒退时间戳不消耗缺失或复核次数，也不能推迟 6 秒总上限。"""
    sale = Sale(monkeypatch)
    _reach_filter_node(sale, 'tick_filter')
    # 首帧缺失（t=1.25）
    assert not sale.step(set(), delta=0.25).is_fail
    assert sale.op._filter_missing_frames == 1
    # 重复时间戳与倒退时间戳均不消耗次数
    for _ in range(4):
        assert not sale.step(set(), delta=0.25, stale=True).is_fail
    sale.op.last_screenshot_time = 0.5  # 倒退时间戳
    assert not sale.step(set(), delta=0.25, stale=True).is_fail
    assert sale.op._filter_missing_frames == 1
    assert sale.op._filter_rechecks_used == 0

    # 一直无新图直到超过 6 秒有效运行上限，必须停机
    sale.time += 5.0
    failed = sale.step(set(), delta=0.25, stale=True)
    assert failed.is_fail


def test_filter_recheck_quota_shared_across_nodes_and_never_refunded(monkeypatch):
    """跨节点闪烁消耗共享的 2 次复核额度，恢复后不返还，第 3 次达到 4 帧缺失立刻停机。"""
    sale = Sale(monkeypatch)
    _reach_filter_node(sale, 'tick_filter')
    # 第 1 次：tick_filter 丢 4 帧 -> 消耗 1/2 -> 到 2s 复核点恢复并推进到 read_count
    for _ in range(4):
        assert not sale.step(set(), delta=0.25).is_fail
    assert sale.op._filter_rechecks_used == 1
    assert sale.step({'快速选择标题'}, delta=2.0).is_success
    assert sale.op._current_node.cn == '读取筛选数量'
    assert sale.op._filter_rechecks_used == 1

    # 第 2 次：在 tick_filter 先消耗 1/2 恢复后进入 read_count，再丢 4 帧消耗 2/2 并在复核点仍缺则停机
    sale2 = Sale(monkeypatch)
    _reach_filter_node(sale2, 'tick_filter')
    target_states = {key: key in sale2.op.filter_areas for key in clean.FILTER_AREAS}
    monkeypatch.setattr(sale2.op, '_filter_states', lambda: dict(target_states))
    for _ in range(4):
        assert not sale2.step(set(), delta=0.25).is_fail
    assert sale2.op._filter_rechecks_used == 1
    assert sale2.step({'快速选择标题'}, delta=2.0).is_success
    assert sale2.op._current_node.cn == '读取筛选数量'
    for _ in range(4):
        assert not sale2.step(set(), delta=0.25).is_fail
    assert sale2.op._filter_rechecks_used == 2
    assert sale2.step(set(), delta=2.0).is_fail

    # 若第 2 次恢复后同一步再发生第 3 次 4 帧缺失 -> 额度已为 2/2，不再等待直接停机
    sale3 = Sale(monkeypatch)
    _reach_filter_node(sale3, 'tick_filter')
    states3 = {key: key in sale3.op.filter_areas for key in clean.FILTER_AREAS}
    states3['筛选-A'] = False
    states3['筛选-贵重物品'] = False
    monkeypatch.setattr(sale3.op, '_filter_states', lambda: dict(states3))
    # 第 1 次闪烁：用掉 1/2，在 2s 复核点恢复并点第 1 项
    for _ in range(4):
        assert not sale3.step(set(), delta=0.25).is_fail
    assert not sale3.step({'快速选择标题', '筛选-A', '筛选-贵重物品'}, delta=2.0).is_fail
    assert sale3.op._filter_rechecks_used == 1
    states3[sale3.op._pending_filter] = True
    # 确认第 1 项并点第 2 项
    assert not sale3.step({'快速选择标题', '筛选-A', '筛选-贵重物品'}, delta=0.25).is_fail
    states3[sale3.op._pending_filter] = True
    # 确认第 2 项并完成 tick_filter -> 进入 read_count
    assert sale3.step({'快速选择标题', '筛选-A', '筛选-贵重物品'}, delta=0.25).is_success
    assert sale3.op._current_node.cn == '读取筛选数量'
    # 第 2 次闪烁在 read_count 用掉 2/2，并切回 tick_filter 前先在 read_count 未完成：改为给 3 项，在 tick_filter 用掉 2/2 后进入 read_count
    sale4 = Sale(monkeypatch)
    _reach_filter_node(sale4, 'tick_filter')
    states4 = {key: key in sale4.op.filter_areas for key in clean.FILTER_AREAS}
    states4['筛选-B'] = True
    states4['筛选-A'] = False
    monkeypatch.setattr(sale4.op, '_filter_states', lambda: dict(states4))
    # 第 1 次闪烁用掉 1/2，2s 恢复并取消 筛选-B
    for _ in range(4):
        assert not sale4.step(set(), delta=0.25).is_fail
    assert not sale4.step({'快速选择标题', '筛选-B', '筛选-A'}, delta=2.0).is_fail
    assert sale4.op._filter_rechecks_used == 1
    states4['筛选-B'] = False
    # 确认 筛选-B 取消并点 筛选-A，再确认 筛选-A 后再加一次 2/2 闪烁（这里让 筛选-B 取消确认时同时把 筛选-A 留作下一轮点击）
    assert not sale4.step({'快速选择标题', '筛选-B', '筛选-A'}, delta=0.25).is_fail
    states4['筛选-A'] = True
    # 确认 筛选-A 完成 -> 全部就绪前保持一个未选目标会更直观：直接确认 筛选-A，使第 2 次闪烁在 read_count 发生并在第 3 次（重测）耗尽
    sale4.op._pending_filter = None
    states4['筛选-A'] = False
    assert sale4.op._current_node.cn == '勾选筛选'
    # 第 2 次闪烁在 tick_filter 用掉 2/2，2s 恢复并点 筛选-A
    for _ in range(4):
        assert not sale4.step(set(), delta=0.25).is_fail
    assert sale4.op._filter_rechecks_used == 2
    assert not sale4.step({'快速选择标题', '筛选-A'}, delta=2.0).is_fail
    states4['筛选-A'] = True
    assert sale4.step({'快速选择标题'}, delta=0.25).is_success
    assert sale4.op._current_node.cn == '读取筛选数量'
    # 第 3 次闪烁在 read_count 达到 4 帧缺失 -> 额度已耗尽，直接失败
    for _ in range(3):
        assert not sale4.step(set(), delta=0.25).is_fail
    failed = sale4.step(set(), delta=0.25)
    assert failed.is_fail and '仍无法确认快速选择' in failed.status


def test_filter_wait_never_extends_pending_filter_3s_deadline(monkeypatch):
    """已有待核对勾选项时，只读等待绝不延长原 3 秒核验期限，到期立刻停机。"""
    sale = Sale(monkeypatch)
    _reach_filter_node(sale, 'tick_filter')
    states = {key: key in sale.op.filter_areas for key in clean.FILTER_AREAS}
    states['筛选-A'] = False
    monkeypatch.setattr(sale.op, '_filter_states', lambda: dict(states))

    assert not sale.step({'快速选择标题', '筛选-A'}, delta=0.5).is_fail
    assert sale.op._pending_filter == '筛选-A'
    clicks_after = list(sale.clicks)
    # 4 次缺失进入只读等待（已过 1.0s）
    for _ in range(4):
        assert not sale.step(set(), delta=0.25).is_fail
    assert sale.op._filter_wait_active is True
    # 推进至点击后满 3.0s（未到 6s 总上限，甚至刚到 1/2 复核）-> 必须因 3 秒到期立刻失败
    failed = sale.step(set(), delta=2.0)
    assert failed.is_fail and '筛选-A点击后未能核对目标状态' in failed.status
    assert sale.clicks == clicks_after


def test_filter_recovery_rejects_unexpected_state_change_or_unclear_colors(monkeypatch):
    """恢复时非待核对项变化、整页重置或按钮状态不清晰，必须立刻停机。"""
    # 1. 非待核对项意外变化（含短缺帧和 4 帧额外等待恢复两条路径）
    sale = Sale(monkeypatch)
    _reach_filter_node(sale, 'tick_filter')
    states = {key: key in sale.op.filter_areas for key in clean.FILTER_AREAS}
    states['筛选-A'] = False
    monkeypatch.setattr(sale.op, '_filter_states', lambda: dict(states))
    assert not sale.step({'快速选择标题', '筛选-A'}, delta=0.25).is_fail
    for _ in range(2):
        assert not sale.step(set(), delta=0.25).is_fail
    states['筛选-贵重物品'] = False  # 非待核对项无故变化
    failed = sale.step({'快速选择标题'}, delta=0.25)
    assert failed.is_fail and '意外变化' in failed.status

    # 2. 额外等待在 2s 复核点恢复但按钮颜色不明
    sale2 = Sale(monkeypatch)
    _reach_filter_node(sale2, 'tick_filter')
    for _ in range(4):
        assert not sale2.step(set(), delta=0.25).is_fail
    monkeypatch.setattr(sale2.op, '_filter_states', lambda: None)
    failed2 = sale2.step({'快速选择标题'}, delta=2.0)
    assert failed2.is_fail and '无法确认' in failed2.status

    # 3. read_count 在 2s 复核点恢复但筛选条件不符
    sale3 = Sale(monkeypatch)
    _reach_filter_node(sale3, 'read_count')
    for _ in range(4):
        assert not sale3.step(set(), delta=0.25).is_fail
    bad_states = dict.fromkeys(clean.FILTER_AREAS, False)
    monkeypatch.setattr(sale3.op, '_filter_states', lambda: dict(bad_states))
    failed3 = sale3.step({'快速选择标题'}, delta=2.0)
    assert failed3.is_fail and '筛选条件不符' in failed3.status


@pytest.mark.parametrize('conflict', [_PREVIEW, _GAIN, _IDLE, _PENDING, _EMPTY])
def test_filter_wait_stops_early_on_conflict_popup_or_page_switch(monkeypatch, conflict):
    """等待期间发现出售确认、获得提示或已退回仓库/出售底栏，立即提前停机。"""
    sale = Sale(monkeypatch)
    _reach_filter_node(sale, 'tick_filter')
    assert not sale.step(set(), delta=0.25).is_fail
    failed = sale.step(conflict, delta=0.25)
    assert failed.is_fail and '切换或出现冲突' in failed.status


def test_filter_pause_freezes_timer_clears_streak_and_detects_manual_edit(monkeypatch):
    """暂停冻结等待计时、清空暂停前未连续缺失、保留 can_retry=False，且恢复后检测人工改动。"""
    # 1. 暂停期间清空未连续缺失，且恢复后需新图校验
    sale = Sale(monkeypatch)
    sale.op.ctx.run_context.is_context_stop = False
    sale.op.ctx.run_context.is_context_pause = False
    sale.op.ctx.run_context.is_context_running = True
    _reach_filter_node(sale, 'tick_filter')
    states = {key: key in sale.op.filter_areas for key in clean.FILTER_AREAS}
    states['筛选-A'] = False
    monkeypatch.setattr(sale.op, '_filter_states', lambda: dict(states))
    assert not sale.step({'快速选择标题', '筛选-A'}, delta=0.25).is_fail
    # 丢 2 帧后暂停
    assert not sale.step(set(), delta=0.25).is_fail
    assert not sale.step(set(), delta=0.25).is_fail
    assert sale.op._filter_missing_frames == 2
    sale.op.ctx.run_context.is_context_pause = True
    sale.op.ctx.run_context.is_context_running = False
    sale.op.handle_pause()
    assert sale.op._sale.can_retry is False
    assert sale.op._filter_missing_frames == 0
    # 暂停中不推进、不点击
    assert not sale.step({'快速选择标题'}, delta=0.0, stale=True).is_fail
    # 恢复后旧截图必须继续等新图
    sale.op.ctx.run_context.is_context_pause = False
    sale.op.ctx.run_context.is_context_running = True
    sale.op.handle_resume()
    assert not sale.step({'快速选择标题'}, delta=0.0, stale=True).is_fail
    # 若暂停期间人工改了其他项，新截图核对立刻失败
    states['筛选-B'] = True
    failed = sale.step({'快速选择标题'}, delta=0.25)
    assert failed.is_fail and '意外变化' in failed.status

    # 2. 人工停止在等待中立刻退出且零点击
    sale_stop = Sale(monkeypatch)
    sale_stop.op.ctx.run_context.is_context_stop = False
    sale_stop.op.ctx.run_context.is_context_pause = False
    sale_stop.op.ctx.run_context.is_context_running = True
    _reach_filter_node(sale_stop, 'tick_filter')
    clicks_before = list(sale_stop.clicks)
    for _ in range(4):
        assert not sale_stop.step(set(), delta=0.25).is_fail
    sale_stop.op.ctx.run_context.is_context_stop = True
    stopped = sale_stop.step({'快速选择标题'}, delta=0.25)
    assert stopped.is_fail and stopped.status == '人工结束'
    assert sale_stop.clicks == clicks_before


def test_retried_sale_refilter_never_gets_extra_recheck(monkeypatch):
    """#212 售后受限重筛（_sale.retried=True）不获额外只读复核机会，第 4 帧缺失立刻停机。"""
    sale = Sale(monkeypatch)
    sale.sell()
    sale.pending()
    assert sale.step(_IDLE).status == '重新筛选本步'
    assert sale.op._sale.retried is True
    assert sale.step(_IDLE).is_success
    assert sale.step(_EMPTY).is_success
    assert sale.op._current_node.cn == '勾选筛选'
    for _ in range(3):
        assert not sale.step(set(), delta=0.25).is_fail
    failed = sale.step(set(), delta=0.25)
    assert failed.is_fail and '连续4帧未识别' in failed.status
    assert sale.op._filter_rechecks_used == 0


def test_filter_empty_count_recovery_only_cancels(monkeypatch):
    """0 件在只读等待 2s 复核点恢复后仍只取消不出卖。"""
    sale = Sale(monkeypatch)
    sale.fields['筛选数量'] = '数量：0'
    _reach_filter_node(sale, 'read_count')
    for _ in range(4):
        assert not sale.step(set(), delta=0.25).is_fail
    assert sale.step({'快速选择标题'}, delta=2.0).is_success
    assert sale.step({'筛选确认', '快速选择标题'}).is_success
    assert sale.step(_EMPTY).status == '跳过出售'
    assert sale.step(_EMPTY).status == '取消出售'
    assert sale.step(_IDLE).status == sale.op.STATUS_SKIPPED
    assert '出售弹窗确认' not in sale.clicks


def test_filter_pause_freezes_real_operation_usage_time(monkeypatch):
    """真实暂停计时在暂停期间保持冻结，恢复后按扣除暂停时长继续。"""
    op = BagelCleanWarehouse(Mock(), ('筛选-贵重物品', '筛选-A'))
    op.operation_start_time = 100.0
    op.pause_total_time = 0.0
    op.pause_start_time = 105.0
    monkeypatch.setattr('one_dragon.base.operation.operation.time.time', lambda: 105.0)
    assert op.operation_usage_time == pytest.approx(5.0)
    op.handle_pause()
    monkeypatch.setattr('one_dragon.base.operation.operation.time.time', lambda: 130.0)
    assert op.operation_usage_time == pytest.approx(5.0)
    op.pause_total_time = 25.0
    op.handle_resume()
    assert op.operation_usage_time == pytest.approx(5.0)


def test_filter_recovery_respects_recheck_timepoint_6s_cap_3s_pending_and_pause_timeout(monkeypatch):
    """P0-3 反例：1.00s 恢复不绕过复核时点、6.25s 过期恢复停机、3.25s 看到预期目标仍超 3s 停机、read_count 暂停旧图 6s 兜底。"""
    # 1. 首漏后 4 帧缺标题，在首漏后 1.00s 标题与按钮恢复（仍缺 筛选-A）-> 不绕过 2s 复核时点，零点击
    sale1 = Sale(monkeypatch)
    _reach_filter_node(sale1, 'tick_filter')
    states1 = {key: key in sale1.op.filter_areas for key in clean.FILTER_AREAS}
    states1['筛选-A'] = False
    monkeypatch.setattr(sale1.op, '_filter_states', lambda: dict(states1))
    clicks_before = list(sale1.clicks)
    for _ in range(4):
        assert not sale1.step(set(), delta=0.25).is_fail
    # 首漏后已过 0.75s，再加 0.25s 即首漏后 1.00s（远早于 2s 复核时点）
    early = sale1.step({'快速选择标题', '筛选-A'}, delta=0.25)
    assert not early.is_fail and not early.is_success
    assert sale1.clicks == clicks_before
    assert sale1.op._filter_wait_active is True
    # 到达 2s 复核时点并用严格新图才认领恢复并点击 筛选-A
    at_point = sale1.step({'快速选择标题', '筛选-A'}, delta=1.75)
    assert not at_point.is_fail and sale1.clicks == clicks_before + ['筛选-A']

    # 2. 首漏后 4 帧缺标题，到首漏后 6.25s 标题与按钮恰好恢复 -> 超 6s 总限直接停机，零点击
    sale2 = Sale(monkeypatch)
    _reach_filter_node(sale2, 'tick_filter')
    states2 = {key: key in sale2.op.filter_areas for key in clean.FILTER_AREAS}
    states2['筛选-A'] = False
    monkeypatch.setattr(sale2.op, '_filter_states', lambda: dict(states2))
    clicks2_before = list(sale2.clicks)
    for _ in range(4):
        assert not sale2.step(set(), delta=0.25).is_fail
    expired = sale2.step({'快速选择标题', '筛选-A'}, delta=5.50)  # 0.75 + 5.50 = 6.25s >= 6.0s
    assert expired.is_fail and '仍无法确认快速选择' in expired.status
    assert sale2.clicks == clicks2_before

    # 3. 点 A 后仅漏 1 帧，点击后 3.25s 标题恢复且 A 已正确选中 -> 先查 3s 超时，必须停机绝不返回「勾选完成」
    sale3 = Sale(monkeypatch)
    _reach_filter_node(sale3, 'tick_filter')
    states3 = {key: key in sale3.op.filter_areas for key in clean.FILTER_AREAS}
    states3['筛选-A'] = False
    monkeypatch.setattr(sale3.op, '_filter_states', lambda: dict(states3))
    assert not sale3.step({'快速选择标题', '筛选-A'}, delta=0.25).is_fail
    assert sale3.op._pending_filter == '筛选-A'
    assert not sale3.step(set(), delta=0.25).is_fail  # 只漏 1 帧
    states3['筛选-A'] = True  # 目标状态已正确
    late = sale3.step({'快速选择标题'}, delta=3.0)  # 点击后 3.25s >= 3.0s
    assert late.is_fail and '筛选-A点击后未能核对目标状态' in late.status

    # 4. read_count 未进入额外等待、暂停恢复后持续旧图 6s -> 触发 6s 兜底停机
    sale4 = Sale(monkeypatch)
    sale4.op.ctx.run_context.is_context_stop = False
    sale4.op.ctx.run_context.is_context_pause = False
    sale4.op.ctx.run_context.is_context_running = True
    _reach_filter_node(sale4, 'read_count')
    sale4.op.handle_pause()
    sale4.op.handle_resume()
    assert not sale4.step({'快速选择标题'}, delta=3.0, stale=True).is_fail
    timed_out = sale4.step({'快速选择标题'}, delta=3.0, stale=True)  # 累计 6.0s 仍为旧图
    assert timed_out.is_fail and '等待新截图超时' in timed_out.status

    # 5. 首次进入无按钮历史时的明确初始校验口径：有基线且无待核对点击时允许清晰初态，有残留待核对点击则拒绝
    sale5 = Sale(monkeypatch)
    _reach_filter_node(sale5, 'tick_filter')
    assert sale5.op._last_trusted_filter_states is None
    states_ok, err_ok = sale5.op._verify_filter_context(require_all_target=False)
    assert states_ok is not None and err_ok is None
    sale5.op._pending_filter = '筛选-A'
    states_bad, err_bad = sale5.op._verify_filter_context(require_all_target=False)
    assert states_bad is None and err_bad is not None and '缺少筛选按钮历史基线' in err_bad


@pytest.mark.parametrize('trigger_in', ['pre_delay', 'ocr'])
def test_filter_pause_during_pre_delay_and_ocr_blocks_click(monkeypatch, trigger_in):
    """P0-4 反例：保留真实点击路径，在 pre_delay=0.15 或 OCR 识别期间触发暂停，控制器收到 0 次点击。"""
    from one_dragon.base.geometry.point import Point
    from one_dragon.base.geometry.rectangle import Rect
    from one_dragon.base.screen.screen_area import ScreenArea

    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_context_pause = False
    ctx.run_context.is_context_running = True
    ctx.controller.click.return_value = True
    area = ScreenArea(area_name='筛选-A', pc_rect=Rect(1110, 615, 1310, 675), text='A', lcs_percent=0.7)
    ctx.screen_loader.get_area.side_effect = (
        lambda screen_name, area_name: area if (screen_name, area_name) == ('贝果-仓库', '筛选-A') else None
    )

    op = BagelCleanWarehouse(ctx, ('筛选-贵重物品', '筛选-A'))
    op.last_screenshot = np.zeros((1080, 1920, 3), dtype=np.uint8)
    op.last_screenshot_time = 1.0
    op._warehouse_before = 213
    op._safe_was_clear = True
    op._safe_before = ()
    now = [1.0]
    monkeypatch.setattr(BagelCleanWarehouse, 'operation_usage_time', property(lambda _: now[0]))
    states = {key: key in op.filter_areas for key in clean.FILTER_AREAS}
    states['筛选-A'] = False
    monkeypatch.setattr(op, '_filter_states', lambda: dict(states))

    visible = [set()]
    monkeypatch.setattr(op, '_has_area', lambda name: name in visible[0])

    # 先连续 4 帧缺标题，再到 2s 复核点恢复
    for _ in range(4):
        now[0] += 0.25
        op.last_screenshot_time = now[0]
        assert not op.tick_filter().is_fail

    def trigger_pause() -> None:
        ctx.run_context.is_context_pause = True
        ctx.run_context.is_context_running = False
        op.handle_pause()

    if trigger_in == 'pre_delay':
        monkeypatch.setattr(clean.time, 'sleep', lambda _s: trigger_pause())
        ctx.ocr_service.get_ocr_result_list.return_value = [Mock(data='A', center=Point(1210, 645))]
    else:
        monkeypatch.setattr(clean.time, 'sleep', lambda _s: None)

        def ocr_with_pause(**_kwargs):
            trigger_pause()
            return [Mock(data='A', center=Point(1210, 645))]

        ctx.ocr_service.get_ocr_result_list.side_effect = ocr_with_pause

    visible[0] = {'快速选择标题', '筛选-A'}
    now[0] += 2.0
    op.last_screenshot_time = now[0]
    res = op.tick_filter()
    assert not res.is_fail and not res.is_success
    ctx.controller.click.assert_not_called()
    assert op._pending_filter is None


def test_confirm_filter_rejects_stale_count_after_pause_and_manual_edit(monkeypatch):
    """P0-4 反例：read_count 得出 12 件后暂停并人工改勾选，恢复进入 confirm_filter 绝不点筛选确认并停机。"""
    sale = Sale(monkeypatch)
    sale.op.ctx.run_context.is_context_stop = False
    sale.op.ctx.run_context.is_context_pause = False
    sale.op.ctx.run_context.is_context_running = True
    _reach_filter_node(sale, 'read_count')

    states = {key: key in sale.op.filter_areas for key in clean.FILTER_AREAS}
    monkeypatch.setattr(sale.op, '_filter_states', lambda: dict(states))

    # read_count 正常读出 12 件，流转到 confirm_filter
    assert sale.step({'快速选择标题'}).is_success
    assert sale.op._current_node.cn == '确认筛选'
    assert sale.op._filter_count == 12

    # 节点交接期间暂停并人工修改勾选
    sale.op.handle_pause()
    states['筛选-S'] = True
    sale.op.handle_resume()

    # 旧截图只等待新截图，不点筛选确认
    wait_res = sale.step({'快速选择标题', '筛选确认'}, delta=0.25, stale=True)
    assert not wait_res.is_fail and not wait_res.is_success
    assert '筛选确认' not in sale.clicks

    # 新截图上重验发现筛选条件被改动 -> 立刻停机且 0 点击筛选确认
    fail_res = sale.step({'快速选择标题', '筛选确认'}, delta=0.25)
    assert fail_res.is_fail and '筛选条件不符' in fail_res.status
    assert '筛选确认' not in sale.clicks

    # 另一路：暂停期间未改勾选但件数变化 -> 同样拒绝沿用旧结论并 0 点击停机
    sale2 = Sale(monkeypatch)
    sale2.op.ctx.run_context.is_context_stop = False
    sale2.op.ctx.run_context.is_context_pause = False
    sale2.op.ctx.run_context.is_context_running = True
    _reach_filter_node(sale2, 'read_count')
    assert sale2.step({'快速选择标题'}).is_success
    assert sale2.op._current_node.cn == '确认筛选'
    sale2.op.handle_pause()
    sale2.fields['筛选数量'] = '符合以上条件的道具数量：5'
    sale2.op.handle_resume()
    fail_res2 = sale2.step({'快速选择标题', '筛选确认'}, delta=0.25)
    assert fail_res2.is_fail and '待售件数变化' in fail_res2.status
    assert '筛选确认' not in sale2.clicks

    # 第三路：暂停期间快速选择被人工关闭 -> 新图无法复核，立刻停机且不视为筛选确认完成
    sale_closed = Sale(monkeypatch)
    sale_closed.op.ctx.run_context.is_context_stop = False
    sale_closed.op.ctx.run_context.is_context_pause = False
    sale_closed.op.ctx.run_context.is_context_running = True
    _reach_filter_node(sale_closed, 'read_count')
    assert sale_closed.step({'快速选择标题'}).is_success
    sale_closed.op.handle_pause()
    sale_closed.op.handle_resume()
    closed_res = sale_closed.step(_EMPTY, delta=0.25)
    assert closed_res.is_fail and '快速选择已不可见' in closed_res.status
    assert '筛选确认' not in sale_closed.clicks

    # 第四路：暂停期间未作任何改动 -> 新图重验完整筛选与件数一致后正常点击筛选确认
    sale3 = Sale(monkeypatch)
    sale3.op.ctx.run_context.is_context_stop = False
    sale3.op.ctx.run_context.is_context_pause = False
    sale3.op.ctx.run_context.is_context_running = True
    _reach_filter_node(sale3, 'read_count')
    assert sale3.step({'快速选择标题'}).is_success
    sale3.op.handle_pause()
    sale3.op.handle_resume()
    ok_res = sale3.step({'快速选择标题', '筛选确认'}, delta=0.25)
    assert ok_res.is_success and '筛选确认' in sale3.clicks


def _pause_and_resume(operation):
    context = operation.ctx.run_context
    context.is_context_pause = True
    operation.handle_pause()
    context.is_context_pause = False
    operation.handle_resume()


@pytest.mark.parametrize('trigger', ['title_timeout', 'button_timeout', 'click_timeout', 'title_pause', 'pending_timeout'])
def test_tick_filter_rechecks_deadline_and_pause_through_click(monkeypatch, trigger):
    from one_dragon.base.geometry.rectangle import Rect
    from one_dragon.base.screen.screen_area import ScreenArea

    sale = Sale(monkeypatch)
    op = sale.op
    _reach_filter_node(sale, 'tick_filter')
    monkeypatch.delattr(op, 'round_by_find_and_click_area')
    area = ScreenArea(area_name='筛选-A', pc_rect=Rect(1110, 615, 1310, 675))
    op.ctx.screen_loader.get_area.side_effect = lambda screen, name: area if name == '筛选-A' else None
    states = {key: key in op.filter_areas for key in clean.FILTER_AREAS}
    states['筛选-A'] = False
    if trigger == 'pending_timeout':
        op._pending_filter = '筛选-贵重物品'
        op._filter_clicked_at = 0.0
        op._last_trusted_filter_states = {**states, '筛选-贵重物品': False}
    sale.time = 0.0
    for delta in (0.0, 0.25, 0.25, 0.25):
        assert sale.step(set(), delta=delta).result == OperationRoundResultEnum.WAIT

    def title():
        if trigger == 'title_timeout':
            sale.time = 6.20
        elif trigger == 'title_pause':
            _pause_and_resume(op)
        return True

    def buttons():
        if trigger == 'button_timeout':
            sale.time = 6.20
        elif trigger == 'pending_timeout':
            sale.time = 3.05
        return states

    monkeypatch.setattr(op, '_in_filter', title)
    monkeypatch.setattr(op, '_filter_states', buttons)
    monkeypatch.setattr(clean.time, 'sleep', lambda delay: setattr(sale, 'time', sale.time + delay))
    sale.time = 2.90 if trigger == 'pending_timeout' else 2.75 if trigger == 'title_pause' else 5.90
    result = sale.step({'快速选择标题', '筛选-A'}, delta=0)
    if trigger == 'title_pause':
        assert result.result == OperationRoundResultEnum.WAIT
        assert op._filter_pause_recheck_pending
        assert sale.step({'快速选择标题'}, delta=0.25, stale=True).result == OperationRoundResultEnum.WAIT
    else:
        assert result.is_fail
        if trigger == 'pending_timeout':
            assert '点击后未能核对' in result.status
    op.ctx.controller.click.assert_not_called()


@pytest.mark.parametrize('stage', ['read_count', 'confirm_title', 'confirm_count'])
def test_filter_discards_entire_read_after_same_round_resume(monkeypatch, stage):
    sale = Sale(monkeypatch)
    op = sale.op
    _reach_filter_node(sale, 'read_count')
    if stage != 'read_count':
        assert sale.step({'快速选择标题'}).is_success
        assert op._filter_count == 12
    if stage == 'confirm_count':
        _pause_and_resume(op)
    node = op._current_node
    with monkeypatch.context() as patch:
        def interrupted_read(*_args):
            _pause_and_resume(op)
            return True if stage == 'confirm_title' else sale.fields['筛选数量']

        if stage == 'confirm_title':
            patch.setattr(op, '_in_filter', interrupted_read)
        else:
            patch.setattr(clean, 'read_area', interrupted_read)
        result = sale.step({'快速选择标题', '筛选确认'})
    assert result.result == OperationRoundResultEnum.WAIT
    assert op._current_node is node and op._filter_pause_recheck_pending
    assert op._filter_count == (None if stage == 'read_count' else 12)
    assert sale.step({'快速选择标题', '筛选确认'}, stale=True).result == OperationRoundResultEnum.WAIT
    sale.fields['筛选数量'] = '符合以上条件的道具数量：29'
    fresh = sale.step({'快速选择标题', '筛选确认'})
    if stage == 'read_count':
        assert fresh.is_success and op._filter_count == 29
    else:
        assert fresh.is_fail and '待售件数变化' in fresh.status
    assert '筛选确认' not in sale.clicks
    op.ctx.controller.click.assert_not_called()


def test_confirm_filter_closed_after_click_and_pause_cannot_authorize_sale(monkeypatch):
    sale = Sale(monkeypatch)
    _reach_filter_node(sale, 'read_count')
    assert sale.step({'快速选择标题'}).is_success

    def click_and_wait(*args, **kwargs):
        sale.click(*args, **kwargs)
        return sale.op.round_wait('筛选确认')

    monkeypatch.setattr(sale.op, 'round_by_find_and_click_area', click_and_wait)
    assert sale.step({'快速选择标题', '筛选确认'}).result == OperationRoundResultEnum.WAIT
    assert sale.op.node_clicked and sale.clicks.count('筛选确认') == 1
    _pause_and_resume(sale.op)
    before = list(sale.clicks)
    assert sale.step(_PENDING, stale=True).result == OperationRoundResultEnum.WAIT
    failed = sale.step(_PENDING)
    assert failed.is_fail and '快速选择已不可见' in failed.status
    assert sale.op._current_node.cn == '确认筛选'
    assert sale.clicks == before
