"""逐帧驱动真实路线节点，检查鼠标和 F 的顺序、次数与停止条件。"""

from dataclasses import dataclass, field
from itertools import product
from unittest.mock import Mock, call

import numpy as np
import pytest
from one_dragon.base.geometry.point import Point
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.base.operation.operation_round_result import OperationRoundResultEnum

from bagel.defs import INTERACT_TAP_SECONDS, MAP_BLACKWATER, MAP_JANUS
from bagel.operation import container, organize_backpack
from bagel.operation.container import ContainerRecovery
from bagel.operation.operation import BagelOperation
from bagel.operation.organize_backpack import BagelOrganizeBackpack
from bagel.operation.store import BagelStoreSafe
from bagel.operation.unlock_safe import BagelUnlockSafe
from bagel.route import route_walker
from bagel.route.input_worker import STEP_REST_SECONDS, BagelInputWorker
from bagel.route.route_model import (
    BEACON,
    ELEVATOR,
    KEYCARD_DOOR,
    BagelRoute,
    BagelRoutePoint,
)
from bagel.route.route_walker import BagelRouteWalker
from bagel.vision.prompt_list import PromptRow

from .prompt_frames import ObservedFrame

DOOR = PromptRow(555, 'door', '金属单开门')
READER = PromptRow(634, 'card_reader', '芝邦邦餐厅1/1')
KEYCARD = PromptRow(555, 'pickup', '六昏街录像店一楼')
SEARCHED = PromptRow(634, 'searched', '公文包')
MECHANICAL = PromptRow(555, 'mechanical_safe', '机械保险箱')
ELECTRONIC = PromptRow(634, 'electronic_safe', '电子保险箱')


@dataclass
class Scene:
    walker: BagelRouteWalker
    worker: Mock
    panels: set[str] = field(default_factory=set)
    now: float = 100.0

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now

    def perf_counter(self) -> float:
        return self.now

    def show(self, stamp: float, selected: PromptRow | None, *others: PromptRow) -> None:
        """时间由用例指定。同一时间戳代表同一张截图。"""
        self.now = stamp
        self.walker.last_screenshot_time = stamp
        self.walker.prompt_frame = ObservedFrame(stamp, selected, *others)

    def target(self, kind: str) -> None:
        point = BagelRoutePoint(0, 0, '测试层', kind)
        self.walker.routes = [BagelRoute('test', '测试路线', 'spawn', points=[point])]


@pytest.fixture
def scene(monkeypatch: pytest.MonkeyPatch) -> Scene:
    """替换窗口、输入线程、地图加载和等待。选行、节点和计数使用插件实现。"""
    ctx = Mock()
    ctx.controller.game_config.turn_dx = 1.0
    ctx.controller.game_win.get_hwnd.return_value = None
    worker = Mock(spec_set=BagelInputWorker)
    worker.instant_idle = True
    monkeypatch.setattr(route_walker, 'BagelInputWorker', Mock(return_value=worker))
    monkeypatch.setattr(route_walker, 'BagelRouteStore', Mock())
    monkeypatch.setattr(route_walker, 'load_map_locators', Mock(return_value=[Mock()]))
    monkeypatch.setattr(BagelOperation, '_after_round_wait', Mock())
    walker = BagelRouteWalker(ctx)
    result = Scene(walker, worker)
    walker.last_screenshot = np.zeros((1, 1, 3), np.uint8)
    monkeypatch.setattr(route_walker, 'time', result)
    monkeypatch.setattr(container, 'time', result)
    monkeypatch.setattr(walker, '_has', lambda area, *_: area in result.panels)
    return result


def test_pause_preserves_spawn_and_point_deadlines(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """暂停期间不扣路线预算，重复暂停通知也只扣一次，恢复后仍按原时限结束。"""
    walker = scene.walker
    monkeypatch.setattr(walker, 'locate', lambda: None)
    monkeypatch.setattr(walker, 'spawn_candidates', lambda: [])
    scene.target(BEACON)
    walker._enter_point(0, 0)
    assert not walker.anchor().is_fail
    scene.now = 105
    walker.handle_pause()
    scene.now = 130
    walker.handle_pause()
    scene.now = 200
    walker.handle_resume()
    assert not walker.anchor().is_fail
    assert walker._check_timeout(walker.routes[0].points[0]) is None
    scene.now = 206
    assert walker.anchor().status == walker.STATUS_SPAWN_FAILED
    scene.now = 240
    assert walker.navigate().status == walker.STATUS_ROUND_FAILED


def test_moving_pickup_taps_only_on_selected_row(scene: Scene) -> None:
    """移动拾取只在拾取物位于选中行且两帧稳定后点按一次；在非选中行时不发送输入。"""
    walker = scene.walker
    for stamp in (99.0, 99.2, 99.4):
        scene.show(stamp, SEARCHED, KEYCARD)
        walker._try_pickup(moving=True)
    assert scene.worker.method_calls == []

    scene.show(100, KEYCARD, SEARCHED)
    walker._try_pickup(moving=True)
    walker._try_pickup(moving=True)
    assert scene.worker.method_calls == []
    scene.show(100.2, KEYCARD, SEARCHED)
    walker._try_pickup(moving=True)
    scene.show(100.3, KEYCARD, SEARCHED)
    walker._try_pickup(moving=True)
    assert scene.worker.method_calls == [call.tap_interact(INTERACT_TAP_SECONDS)]
    assert walker.pickup_presses == 1


def test_round_175_stop_at_reader_then_scroll_off_door_and_hold(scene: Scene) -> None:
    walker = scene.walker
    scene.target(KEYCARD_DOOR)
    scene.show(100, DOOR, READER)
    assert walker._prompt_stop(41) is None
    assert walker._prompt_stop(40).is_success
    assert walker.current_kind == 'card_reader'
    for stamp in (100.1, 100.2, 100.2):
        scene.show(stamp, DOOR, READER)
        walker.interact()
    scene.worker.scroll_prompt.assert_called_once_with(True)
    scene.worker.hold_interact.assert_not_called()
    for stamp in (100.5, 100.6, 101.0):
        scene.show(stamp, READER, DOOR)
        walker.interact()
        scene.worker.hold_interact.assert_not_called()
    scene.show(101.2, READER, DOOR)
    walker.interact()
    scene.worker.hold_interact.assert_called_once_with()
    scene.worker.tap_interact.assert_not_called()
    assert scene.worker.scroll_prompt.call_count == 1


def test_missing_keycard_stops_before_any_hold(scene: Scene) -> None:
    scene.walker.current_kind = 'card_reader'
    scene.show(100, PromptRow(555, 'card_reader', '芝邦邦餐厅0/1'))
    result = scene.walker.interact()
    assert result.is_success and result.status == scene.walker.STATUS_KEYCARD_MISSING
    scene.worker.hold_interact.assert_not_called()
    scene.worker.tap_interact.assert_not_called()


def test_mechanical_timeout_reselects_before_retry_and_releases_on_panel(scene: Scene) -> None:
    walker = scene.walker
    walker.current_kind = 'mechanical_safe'
    scene.show(100, MECHANICAL)
    walker.interact()
    scene.worker.hold_interact.assert_not_called()
    scene.show(100.1, MECHANICAL)
    walker.interact()
    scene.worker.hold_interact.assert_called_once_with()
    scene.show(105.2, ELECTRONIC, MECHANICAL)
    walker.interact()
    scene.worker.release_interact.assert_called_once_with()
    for stamp in (105.5, 105.6):
        scene.show(stamp, ELECTRONIC, MECHANICAL)
        walker.interact()
    scene.worker.scroll_prompt.assert_called_once_with(False)
    scene.worker.hold_interact.assert_called_once_with()
    scene.show(106, MECHANICAL)
    walker.interact()
    scene.worker.hold_interact.assert_called_once_with()
    scene.show(106.1, MECHANICAL)
    walker.interact()
    assert scene.worker.hold_interact.call_count == 2
    scene.panels.add('搜查安全箱')
    scene.show(107, None)
    assert walker.interact().is_success
    assert scene.worker.release_interact.call_count == 2
    scene.worker.tap_interact.assert_not_called()


def test_cleanup_selects_off_row_loot_then_advances_without_walking(scene: Scene) -> None:
    walker = scene.walker
    for stamp in (100, 100.2):
        scene.show(stamp, SEARCHED, KEYCARD)
        walker.advance()
    scene.worker.scroll_prompt.assert_called_once_with(False)
    scene.show(100.5, KEYCARD, SEARCHED)
    walker.advance()
    scene.worker.tap_interact.assert_not_called()
    scene.show(100.6, KEYCARD, SEARCHED)
    walker.advance()
    scene.worker.tap_interact.assert_called_once_with(INTERACT_TAP_SECONDS)
    assert walker.cursor == 0
    scene.show(101.5, None)
    assert walker.advance().is_success
    assert walker.cursor == 1
    assert all(c[0] in {'stop_forward', 'stop_backward', 'tap_interact', 'scroll_prompt'}
               or c == call.submit_turn(None) for c in scene.worker.method_calls)


def test_repeated_pickup_failure_skips_item_and_eventually_treats_bag_as_full(scene: Scene) -> None:
    walker = scene.walker
    for item in ('诡异药粉', '纳米纤维', '弱酸液滴', '特化支撑件'):
        for _ in range(10):
            scene.show(scene.now + 0.5, PromptRow(555, 'pickup', item))
            walker._try_pickup(moving=True)
    assert walker.pickup_ignored == {'诡异药粉', '纳米纤维', '弱酸液滴'}
    assert walker.pickup_failures == 3
    assert scene.worker.method_calls == [call.tap_interact(INTERACT_TAP_SECONDS)] * 9


def test_electronic_safe_spends_budget_only_on_confirmed_f_and_rechecks_after_timeout(
    scene: Scene, monkeypatch: pytest.MonkeyPatch,
) -> None:
    walker = scene.walker
    budget = ContainerRecovery(scene.monotonic)
    op = BagelUnlockSafe(walker.ctx, recovery=budget, prepare_open=walker._prepare_safe_open)
    monkeypatch.setattr(op, 'is_bagel_result', lambda: False)
    monkeypatch.setattr(op, '_has', lambda area, *_: area == '按键-普通攻击')

    def open_frame(stamp: float, selected: PromptRow, other: PromptRow) -> None:
        scene.show(stamp, selected, other)
        op.last_screenshot = walker.last_screenshot
        op.last_screenshot_time = stamp
        op._open_container()

    for stamp in (100, 100.2):
        open_frame(stamp, MECHANICAL, ELECTRONIC)
    assert budget.interactions == 0
    scene.worker.scroll_prompt.assert_called_once_with(True)
    for stamp in (100.5, 100.6, 100.6, 101.0):
        open_frame(stamp, ELECTRONIC, MECHANICAL)
    assert budget.interactions == 1
    for stamp in (102.7, 102.8):
        open_frame(stamp, MECHANICAL, ELECTRONIC)
    assert budget.interactions == 1
    assert scene.worker.scroll_prompt.call_args_list == [call(True), call(True)]
    for stamp in (103.1, 103.2):
        open_frame(stamp, ELECTRONIC, MECHANICAL)
    assert budget.interactions == 2
    assert walker.ctx.controller.interact.call_args_list == [call(press=True, press_time=INTERACT_TAP_SECONDS, release=True)] * 2


NANO = PromptRow(555, 'pickup', '纳米纤维×4')
POWDER = PromptRow(555, 'pickup', '诡异药粉')


def test_moving_pickup_has_no_fixed_cooldown_except_same_item(scene: Scene) -> None:
    """换成别的拾取物两帧判稳就按；同名条目 0.4 秒内不重按。"""
    frames = [(100, POWDER), (100.1, POWDER), (100.15, None), (100.2, NANO), (100.25, NANO),
              (100.3, NANO), (100.4, NANO), (100.7, NANO)]
    taps = []
    for stamp, row in frames:
        scene.show(stamp, row)
        scene.walker._try_pickup(moving=True)
        taps.append(len(scene.worker.method_calls))
    assert taps == [0, 1, 1, 1, 2, 2, 2, 3]
    assert scene.walker.pickups == 1


def test_fast_round_skips_locate_and_stops_near_beacon(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """拾取物在选中行时只走快轮满 0.6 秒才交回完整一轮；按住前进近途径点 20px 内关闭快轮。"""
    walker = scene.walker
    scene.target('box')
    walker.last_position = (50.0, 0.0)
    monkeypatch.setattr(walker, 'locate', Mock(side_effect=RuntimeError('完整一轮')))
    monkeypatch.setattr(walker, '_check_hud', Mock(return_value=None))
    statuses = []
    for stamp, row in ((100, POWDER), (100.1, POWDER), (100.2, None), (100.3, NANO)):
        scene.show(stamp, row)
        statuses.append(walker._move_toward().status)
    assert statuses == ['快轮等拾取物判稳', '快轮已点按F拾取', '快轮等列表重排', '快轮等拾取物判稳']
    scene.show(100.7, NANO)
    with pytest.raises(RuntimeError, match='完整一轮'):
        walker._move_toward()

    scene.target('beacon')
    scene.worker.forward_step_active.return_value = False
    scene.worker.forward_held_seconds.return_value = 1.0
    scene.show(200, POWDER)
    walker.last_position = (15.0, 0.0)
    assert walker._pickup_fast_round(walker._current_point()) is None
    walker.last_position = (30.0, 0.0)
    assert walker._pickup_fast_round(walker._current_point()) is not None


def test_hud_throttle_and_pause_menu_on_locate_fail(
    scene: Scene, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """定位成功时暂停菜单检查按 0.5 秒节流；定位失败当轮强制检查并可立即停下。"""
    walker = scene.walker
    find = Mock(return_value=Mock(is_success=False))
    monkeypatch.setattr(walker, 'round_by_find_area', find)
    checks = []
    for stamp, force in ((100, False), (100.2, False), (100.45, False), (100.5, False),
                         (100.6, True), (100.7, False), (101.1, False)):
        scene.show(stamp, None)
        walker._check_hud(force=force)
        checks.append(find.call_count)
    assert checks == [1, 1, 1, 2, 3, 3, 4]

    scene.target('beacon')
    walker.last_position = (5.0, 0.0)
    walker.hud_checked_at = 200.0
    find_paused = Mock(return_value=Mock(is_success=True))
    monkeypatch.setattr(walker, 'round_by_find_area', find_paused)
    monkeypatch.setattr(walker, 'is_bagel_result', Mock(return_value=False))
    monkeypatch.setattr(walker, 'locate', Mock(return_value=None))
    scene.show(200.1, None)
    assert walker._move_toward().data.reason == '移动中打开了暂停菜单'
    find_paused.assert_called_once()


def test_locate_loss_camera_nudge_recovery_and_timeout(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """连续丢定位每满 2 秒按 +45/-45 转镜头，恢复定位后清零计数，连续 10 秒失败。"""
    walker = scene.walker
    scene.target(BEACON)
    walker.last_position = (50.0, 0.0)
    monkeypatch.setattr(walker, '_check_hud', Mock(return_value=None))
    monkeypatch.setattr(walker, 'is_bagel_result', Mock(return_value=False))
    monkeypatch.setattr(walker, 'player_angle', Mock(return_value=100.0))
    locate = Mock(return_value=None)
    monkeypatch.setattr(walker, 'locate', locate)

    # 先触发一次 +45 度转镜头，再恢复定位验证计数归零
    scene.show(90.0, None)
    assert walker._move_toward().status == '定位丢失，停下等待'
    scene.show(92.0, None)
    assert walker._move_toward().status == '定位丢失，转镜头 +45度'
    locate.return_value = (50.0, 0.0)
    scene.show(92.5, None)
    walker._move_toward()
    assert (walker.locate_nudges, walker.locate_nudge_base) == (0, None)
    scene.worker.submit_turn.reset_mock()

    # 再次连续丢定位：重新从 +45/-45 轮换直至满 10 秒失败
    locate.return_value = None
    statuses = []
    for stamp in (100.0, 101.0, 102.0, 102.5, 104.0, 110.0):
        scene.show(stamp, None)
        result = walker._move_toward()
        statuses.append(result.data.reason if result.status == walker.STATUS_ROUND_FAILED else result.status)
    assert statuses == [
        '定位丢失，停下等待', '定位丢失，停下等待', '定位丢失，转镜头 +45度',
        '定位丢失，停下等待', '定位丢失，转镜头 -45度', '连续 10s 定位失败，停止移动',
    ]
    targets = [args.args[0] for args in scene.worker.submit_turn.call_args_list]
    assert targets == [145.0, 55.0]


def test_short_step_waits_for_frame_after_rest(scene: Scene) -> None:
    """碎步只在松键加停顿之后拍的截图上迈步，主线轮次再快也不提前。"""
    walker = scene.walker
    scene.worker.forward_step_active.return_value = False
    scene.worker.forward_released_at = 100.0
    statuses = []
    for stamp in (100.01, 100.05, 100.09, 100.1):
        scene.show(stamp, None)
        statuses.append(walker._short_step().status)
    assert statuses == ['前进停顿中'] * 4
    scene.worker.step_forward.assert_not_called()
    scene.show(100.0 + STEP_REST_SECONDS + 0.005, None)
    assert walker._short_step().status == '短步前进'
    scene.worker.step_forward.assert_called_once_with(route_walker.SMALL_STEP_PRESS)


def test_box_f_not_retapped_while_panel_opening(scene: Scene) -> None:
    """面板开着时再按 F 是全部拾取：点按后 0.4 秒内只轮询，提示还在也不重按。"""
    box = PromptRow(555, 'box', '公文包')
    walker = scene.walker
    for stamp in (100, 100.1, 100.2, 100.3, 100.4):
        scene.show(stamp, box)
        walker._press_f('box')
    scene.worker.tap_interact.assert_called_once_with(INTERACT_TAP_SECONDS)
    for stamp in (100.6, 100.7):
        scene.show(stamp, box)
        walker._press_f('box')
    assert scene.worker.tap_interact.call_count == 2


def test_low_yield_skip_by_point_kind(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """开关打开时机械保险箱与数据机箱 3 格、其余任意容器 1 格跳过；收集返回低出货后，「拾取剩余」不按 F。"""
    walker = scene.walker
    walker.routes = [BagelRoute('r', '测试', 's', points=[
        BagelRoutePoint(0, 0, '测试/L', 'mechanical_safe'),
        BagelRoutePoint(10, 0, '测试/L', 'box'),
        BagelRoutePoint(20, 0, '测试/L', 'briefcase'),
        BagelRoutePoint(30, 0, '测试/L', 'data_chassis'),
        BagelRoutePoint(40, 0, '测试/L', 'electronic_safe'),
        BagelRoutePoint(50, 0, '测试/L', 'cardboard_box'),
        BagelRoutePoint(60, 0, '测试/L', BEACON),
    ])]
    for idx in (0, 1, 2, 3):
        walker.cursor = idx
        assert walker._low_yield_max() is None

    walker.skip_low_yield = True
    for idx, expected in (
        (0, 3),
        (1, 1),
        (2, 1),
        (3, 3),
        (4, 1),
        (5, 1),
        (6, None),
    ):
        walker.cursor = idx
        assert walker._low_yield_max() == expected, idx
    # 路线末尾现场交互没有当前点，保持不跳过
    walker.cursor = len(walker.routes[0].points)
    assert walker._low_yield_max() is None

    walker.cursor = 0
    received: list[int | None] = []

    def fake_store(ctx, **kwargs):
        received.append(kwargs['low_yield_max'])
        op = Mock()
        op.last_screenshot = None
        op.result_centers = ()
        op.execute.return_value = OperationResult(True, BagelStoreSafe.STATUS_LOW_YIELD)
        return op

    fake_store.STATUS_LOW_YIELD = BagelStoreSafe.STATUS_LOW_YIELD
    monkeypatch.setattr(route_walker, 'BagelStoreSafe', fake_store)
    assert walker.collect().status == '已入箱'
    assert received == [3]
    presses = walker.pickup_presses
    assert walker.pick_all_rest().status == '低出货，跳过全部拾取'
    assert walker.pickup_presses == presses

    walker.cursor = 1
    assert walker.collect().status == '已入箱'
    walker.cursor = 2
    assert walker.collect().status == '已入箱'
    assert received == [3, 1, 1]


def test_data_chassis_interacts_as_mechanical_safe(scene: Scene) -> None:
    """数据机箱点找机械保险箱提示并长按；长按中选中框仍在时不误松手，消失满 0.5 秒才回碎步重靠。"""
    walker = scene.walker
    scene.target('data_chassis')
    walker._enter_point(0, 0)
    scene.show(100, MECHANICAL, DOOR)
    assert walker._nearby_kind() == 'mechanical_safe'
    walker.current_kind = 'mechanical_safe'
    scene.show(100.1, MECHANICAL)
    walker.interact()
    scene.show(100.2, MECHANICAL)
    walker.interact()
    scene.worker.hold_interact.assert_called_once_with()
    # 进度圈盖住图标时选中框仍在，即使持续超过 0.5 秒也不触发提示消失
    holding = PromptRow(555, 'unknown', '数据机箱')
    for stamp in (100.4, 100.8, 101.2):
        scene.show(stamp, holding)
        assert walker.interact().status == '长按F等待面板'
    scene.worker.release_interact.assert_not_called()
    scene.show(101.3, None)
    assert walker.interact().status == '长按F等待面板'
    scene.show(101.9, None)
    assert walker.interact().status == '机械保险箱提示消失'
    scene.worker.release_interact.assert_called_once_with()


def test_low_yield_tail_container_not_reopened_at_route_end(
    scene: Scene, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#189：路线末尾不再重开已按低出货跳过的容器，且旁有同类型容器时选行会滚离已跳过项。"""
    walker = scene.walker
    walker.skip_low_yield = True
    chassis = PromptRow(555, 'mechanical_safe', '数据机箱')
    crate = PromptRow(634, 'box', '板条箱')
    mech = PromptRow(634, 'mechanical_safe', '机械保险箱')
    walker.routes = [BagelRoute('r', '测试', 's', points=[
        BagelRoutePoint(0, 0, '测试/L', 'box'),
        BagelRoutePoint(10, 0, '测试/L', 'data_chassis'),
        BagelRoutePoint(20, 0, '测试/L', 'beacon'),
    ])]

    def fake_store(ctx, **kwargs):
        op = Mock()
        op.last_screenshot = None
        op.result_centers = ()
        op.execute.return_value = OperationResult(True, BagelStoreSafe.STATUS_LOW_YIELD)
        return op

    fake_store.STATUS_LOW_YIELD = BagelStoreSafe.STATUS_LOW_YIELD
    monkeypatch.setattr(route_walker, 'BagelStoreSafe', fake_store)

    # 中途容器按低出货跳过：记下位置记录，未定位时末尾仍不误拦非末点同名容器
    walker._enter_point(0, 0)
    walker._target_row = PromptRow(555, 'box', '板条箱')
    assert walker.collect().status == '已入箱'
    assert len(walker._skipped_containers) == 1
    assert walker._skipped_containers[0].is_tail is False

    # 最后一个容器：选中并长按时记下目标行，按低出货跳过后记为末尾已跳过
    walker._enter_point(0, 1)
    assert walker._target_row is None
    walker.current_kind = 'mechanical_safe'
    scene.show(100.1, chassis)
    walker.interact()
    scene.show(100.2, chassis)
    walker.interact()
    scene.worker.hold_interact.assert_called_once_with()
    assert walker._target_row == chassis
    assert walker.collect().status == '已入箱'
    assert walker._skipped_containers[-1].row == chassis
    assert walker._skipped_containers[-1].is_tail is True

    # 路线走完：同一个数据机箱不再算交互物，旁边的板条箱与机械保险箱照常接手
    walker._enter_point(0, 3)
    scene.show(101, chassis)
    assert walker._nearby_kind() is None
    scene.show(101.1, PromptRow(555, 'mechanical_safe', '数据机'))
    assert walker._nearby_kind() is None
    scene.show(101.2, chassis, crate)
    assert walker._nearby_kind() == 'box'
    scene.show(101.3, mech)
    assert walker._nearby_kind() == 'mechanical_safe'

    # 选中行停在刚跳过的数据机箱、下方有未搜机械保险箱时，选行必须下滚而不重开数据机箱
    walker.current_kind = 'mechanical_safe'
    scene.show(101.4, chassis, mech)
    walker._prepare_interaction('mechanical_safe')
    scene.show(101.5, chassis, mech)
    res = walker._prepare_interaction('mechanical_safe')
    assert res is not None and res.status == '已滚动一格，复核高亮条目'
    scene.worker.scroll_prompt.assert_called_once_with(True)


def test_low_yield_adjacent_containers_do_not_reopen_skipped(
    scene: Scene, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """中途跳过容器后，相邻不同名容器直接忽略已跳过行，相邻同名容器待靠近目标点后再交互，末尾屏蔽附近全部跳过项。"""
    walker = scene.walker
    walker.skip_low_yield = True
    handbag = PromptRow(555, 'box', '提包')
    cabinet = PromptRow(634, 'box', '文件柜')
    trash = PromptRow(634, 'box', '垃圾桶')
    safe = PromptRow(555, 'electronic_safe', '电子保险箱')
    walker.routes = [BagelRoute('r', '测试', 's', points=[
        BagelRoutePoint(190, 236, '黑水基地/L', 'box'),
        BagelRoutePoint(197, 232, '黑水基地/L', 'file_cabinet'),
        BagelRoutePoint(541, 649, '城郊幻境/L', 'electronic_safe_optional'),
        BagelRoutePoint(537, 664, '城郊幻境/L', 'electronic_safe_optional'),
    ])]

    def fake_store(ctx, **kwargs):
        op = Mock()
        op.last_screenshot = None
        op.result_centers = ()
        op.execute.return_value = OperationResult(True, BagelStoreSafe.STATUS_LOW_YIELD)
        return op

    fake_store.STATUS_LOW_YIELD = BagelStoreSafe.STATUS_LOW_YIELD
    monkeypatch.setattr(route_walker, 'BagelStoreSafe', fake_store)

    # 1. 第 1 点提包跳过后，切到 8px 外的文件柜：原地只见提包时不重开，同屏出现时滚去文件柜
    walker._enter_point(0, 0)
    walker.last_position = (189.0, 236.0)
    walker.position_layer = '黑水基地/L'
    walker._target_row = handbag
    assert walker.collect().status == '已入箱'

    walker._enter_point(0, 1)
    scene.show(100.1, handbag)
    assert walker._nearby_kind() is None
    walker.last_position = (196.0, 232.0)
    scene.show(100.2, handbag, cabinet)
    assert walker._nearby_kind() == 'box'
    assert walker._prepare_interaction('box').status == '等待选中行稳定'
    scene.show(100.3, handbag, cabinet)
    assert walker._prepare_interaction('box').status == '已滚动一格，复核高亮条目'
    scene.worker.scroll_prompt.assert_called_once_with(True)

    # 2. 文件柜也跳过；若路线末尾仍在附近，提包与文件柜一并屏蔽，旁边新垃圾桶可正常滚选
    walker._target_row = cabinet
    assert walker.collect().status == '已入箱'
    walker._enter_point(0, 4)
    walker.last_position = (196.0, 232.0)
    scene.show(100.5, handbag, cabinet)
    assert walker._nearby_kind() is None
    scene.show(100.6, handbag, trash)
    assert walker._nearby_kind() == 'box'
    # 离开 20px 防重开半径后，远处同名提包不被屏蔽
    walker.last_position = (400.0, 400.0)
    scene.show(100.7, handbag)
    assert walker._nearby_kind() == 'box'

    # 3. 相邻同名电子保险箱（间距 15.5px）：离刚跳过的点更近时忽略提示，走到离下一点更近后再交互
    walker._enter_point(0, 2)
    walker.last_position = (540.0, 650.0)
    walker.position_layer = '城郊幻境/L'
    walker._target_row = safe
    assert walker.collect().status == '已入箱'

    walker._enter_point(0, 3)
    scene.show(101.0, safe)
    assert walker._nearby_kind() is None
    walker.last_position = (538.0, 661.0)
    scene.show(101.1, safe)
    assert walker._nearby_kind() == 'electronic_safe'

    # 4. 两个相邻通用普通箱（间距 7.1px）：走到更近目标点后，同屏出现新容器优先滚去新容器，否则允许开第二个同名箱
    briefcase = PromptRow(634, 'box', '公文包')
    walker.routes = [BagelRoute('r', '测试', 's', points=[
        BagelRoutePoint(967, 99, '雅努斯幻境/L', 'box'),
        BagelRoutePoint(968, 106, '雅努斯幻境/L', 'box'),
    ])]
    walker._enter_point(0, 0)
    walker.last_position = (967.0, 100.0)
    walker.position_layer = '雅努斯幻境/L'
    walker._target_row = handbag
    assert walker.collect().status == '已入箱'

    walker._enter_point(0, 1)
    scene.show(102.0, handbag)
    assert walker._nearby_kind() is None
    walker.last_position = (968.0, 105.0)
    scene.show(102.1, handbag, briefcase)
    assert walker._nearby_kind() == 'box'
    assert walker._prepare_interaction('box').status == '等待选中行稳定'
    scene.show(102.2, handbag, briefcase)
    assert walker._prepare_interaction('box').status == '已滚动一格，复核高亮条目'
    scene.show(102.4, handbag)
    assert walker._prepare_interaction('box').status == '等待选中行稳定'
    scene.show(102.5, handbag)
    assert walker._prepare_interaction('box') is None


def test_low_yield_count_skips_within_limit_only() -> None:
    """仅按出货格数上限跳过：不超过 1 格直接跳过，2 格起（含第 1 格紫色材料）照常搜查。"""
    from bagel.vision.slots import SLOT_EMPTY, SLOT_ITEM, SLOT_LOADING

    def make_store(states_1: list[str | None], states_2: list[str | None], limit: int = 1) -> BagelStoreSafe:
        op = BagelStoreSafe(Mock(), low_yield_max=limit)
        op._search_progress.observe(states_1, 1.0, 0.0)
        op._search_progress.observe(states_2, 2.0, 0.1)
        return op

    # 1 格直接跳过
    op = make_store(
        [SLOT_LOADING, SLOT_EMPTY, SLOT_EMPTY, SLOT_EMPTY],
        [SLOT_ITEM, SLOT_EMPTY, SLOT_EMPTY, SLOT_EMPTY],
    )
    res = op._check_low_yield_count()
    assert res is not None and res.is_success and res.status == BagelStoreSafe.STATUS_LOW_YIELD
    assert op.low_yield_max is None

    # 2 格即使第 1 格是紫色材料也照常搜查
    op = make_store(
        [SLOT_LOADING, SLOT_LOADING, SLOT_EMPTY, SLOT_EMPTY],
        [SLOT_ITEM, SLOT_ITEM, SLOT_EMPTY, SLOT_EMPTY],
    )
    op._search_progress.confirmed[0] = ('材料', 'A')
    assert op._check_low_yield_count() is None
    assert op.low_yield_max is None


def test_pick_all_rest_skips_empty_and_finishes_early_when_cleared(
    scene: Scene, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """结果区已空跳过全部拾取；有物时按一次 F，清空后提前放行，未清空到上限放行。"""
    walker = scene.walker
    walker.last_screenshot = np.zeros((1080, 1920, 3), np.uint8)
    walker._last_result_centers = (Point(1353, 256),)
    scene.panels.update({'搜查容器标题', '搜查完成'})
    occupied = [False]
    monkeypatch.setattr(route_walker, 'slot_occupied', lambda *_: occupied[0])

    # 结果区已空：直接跳过
    assert walker.pick_all_rest().status == '结果区已空，跳过'
    assert walker.pickup_presses == 0
    scene.worker.tap_interact.assert_not_called()

    # 有物 → 点按 F，0.10s 清空即提前放行
    occupied[0] = True
    scene.now = 200.0
    assert walker.pick_all_rest().result == OperationRoundResultEnum.WAIT
    assert walker.pickup_presses == 1
    scene.worker.tap_interact.assert_called_once_with(INTERACT_TAP_SECONDS)
    occupied[0] = False
    scene.now = 200.10
    assert walker.pick_all_rest().status == '全部拾取已清空'

    # 背包满一直未清空 → 满 0.4s 上限放行
    occupied[0] = True
    scene.now = 300.0
    assert walker.pick_all_rest().result == OperationRoundResultEnum.WAIT
    scene.now = 300.20
    assert walker.pick_all_rest().result == OperationRoundResultEnum.WAIT
    scene.now = 300.41
    assert walker.pick_all_rest().status == '已点按全部拾取'


def test_organize_in_panel_last_container_and_followup_pickup(
    scene: Scene, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非末容器跳过；末容器就地整理；后续途径点再拾取重新触发兜底；DEFEAT 透传。"""
    walker = scene.walker
    walker.organize_backpack = True
    walker.pickup_presses = 1
    walker.routes = [BagelRoute('r', '测试', 's', points=[
        BagelRoutePoint(0, 0, '测试/L', 'box'),
        BagelRoutePoint(10, 0, '测试/L', 'box'),
        BagelRoutePoint(20, 0, '测试/L', BEACON),
    ])]
    outcomes: list[OperationResult] = []
    calls: list[dict[str, object]] = []

    def fake_op(ctx, **kwargs):
        calls.append(kwargs)
        op = Mock()
        op.last_screenshot = None
        op.execute.return_value = outcomes.pop(0)
        return op

    monkeypatch.setattr(route_walker, 'BagelOrganizeBackpack', fake_op)

    # 第 1 个容器后面还有容器：不整理
    walker.cursor = 0
    assert walker.organize_in_panel().status == '无需容器内整理'
    assert calls == []

    # 第 2 个容器后面只有途径点：就地整理成功
    walker.cursor = 1
    outcomes.append(OperationResult(True, BagelOrganizeBackpack.STATUS_DONE, {'moved': 0, 'swapped': 0, 'stacked': 0}))
    assert walker.organize_in_panel().status == '容器内背包整理完成'
    assert calls[-1]['in_search_panel'] is True
    assert not walker.needs_backpack_organize

    # 收尾途径点路上又捡了东西：退出前重新需要兜底整理
    walker.pickup_presses += 1
    assert walker.needs_backpack_organize

    # 末尾现场容器：整理失败保留兜底；DEFEAT 透传失败
    walker.cursor = 3
    outcomes.append(OperationResult(False, '搜查面板已关闭'))
    skipped = walker.organize_in_panel()
    assert skipped.is_success and skipped.status == '容器内整理跳过'
    walker._init_network()
    walker._current_node = walker._node_map['容器内整理背包']
    assert walker._get_next_node(skipped).cn == '关闭面板'
    assert walker.needs_backpack_organize

    outcomes.append(OperationResult(True, BagelOperation.STATUS_DEFEATED))
    defeat = walker.organize_in_panel()
    assert defeat.is_success and defeat.status == BagelOperation.STATUS_DEFEATED


@pytest.mark.parametrize('capped', [False, True])
def test_last_container_lifts_blacklist_for_collect_and_organize(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, capped: bool,
) -> None:
    """中途容器入箱与整理套用低优先级限制；最后一个容器放开限制，中途整理不阻断终局填箱。"""
    walker = scene.walker
    walker.organize_backpack = True
    walker.low_priority = {} if capped else {'材料': 'A'}
    walker.auction_card_capped = capped
    walker.routes = [BagelRoute('r', '测试', 's', points=[
        BagelRoutePoint(0, 0, '测试/L', 'box'),
        BagelRoutePoint(10, 0, '测试/L', 'box'),
        BagelRoutePoint(20, 0, '测试/L', 'box'),
    ])]
    store_calls: list[dict[str, object]] = []
    org_calls: list[dict[str, object]] = []

    def fake_store(ctx, **kwargs):
        store_calls.append(kwargs)
        op = Mock()
        op.last_screenshot = None
        op.carried_auction_gold_card = True
        op.result_centers = ()
        op.execute.return_value = OperationResult(True, '已装入安全箱', {'moved': 1})
        return op

    def fake_org(ctx, **kwargs):
        org_calls.append(kwargs)
        op = Mock()
        op.last_screenshot = None
        op.carried_auction_gold_card = True
        op.execute.return_value = OperationResult(True, BagelOrganizeBackpack.STATUS_DONE, {'moved': 0, 'swapped': 0, 'stacked': 0})
        return op

    monkeypatch.setattr(
        route_walker, 'BagelStoreSafe',
        Mock(side_effect=fake_store, STATUS_LOW_YIELD=route_walker.BagelStoreSafe.STATUS_LOW_YIELD),
    )
    monkeypatch.setattr(route_walker, 'BagelOrganizeBackpack', fake_org)

    # 第 1 个容器：入箱套低优先级限制，全部拾取后不触发整理
    walker.cursor = 0
    assert walker.collect().is_success
    assert store_calls[-1]['low_priority'] == walker.low_priority
    assert walker.carried_auction_gold_card is True
    scene.panels.update({'搜查容器标题', '搜查完成'})
    walker.pick_all_rest()
    assert walker.carried_auction_gold_card is None
    assert walker.organize_in_panel().status == '无需容器内整理'

    # 路上地面拾取后在第 2 个（非最后）容器：整理套低优先级限制，不清平终局整理标记
    walker.carried_auction_gold_card = True
    walker._tap_pickup('纳米纤维')
    assert walker.carried_auction_gold_card is None
    walker.cursor = 1
    assert walker.organize_in_panel().status == '容器内背包整理完成'
    assert org_calls[-1]['low_priority'] == walker.low_priority
    assert not walker.has_unorganized_ground_pickup
    assert walker.needs_backpack_organize
    # 没再地面拾取时，非最后容器不重复整理
    assert walker.organize_in_panel().status == '无需容器内整理'

    # 第 3 个（最后）容器：入箱与整理都不套低优先级限制；即使本容器没再全部拾取也会整理填满
    walker.cursor = 2
    assert walker.collect().is_success
    assert store_calls[-1]['low_priority'] is None
    assert walker.organize_in_panel().status == '容器内背包整理完成'
    assert org_calls[-1]['low_priority'] is None
    assert all(call['auction_card_capped'] is capped for call in store_calls + org_calls)
    assert walker.carried_auction_gold_card is True
    assert not walker.needs_backpack_organize

    # 路线末尾现场交互容器同样不套低优先级限制
    walker.cursor = 3
    assert walker.collect().is_success
    assert store_calls[-1]['low_priority'] is None


def test_exit_after_success_fallback_organize_lifts_blacklist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """路线结束后的退出前兜底整理不传低优先级限制，按优先级填满安全箱。"""
    from bagel import app as bagel_app

    app = bagel_app.BagelApp(Mock(), Mock(), Mock())
    app.ctx = Mock()
    app.config = Mock(blueprint_priority=False, low_priority={'材料': 'A'})
    app._round_ledger = Mock()
    app._round_needs_organize = True
    app._round_pickup_presses = 1
    app._record_round_income = Mock()
    app.round_by_op_result = lambda res: res

    org_calls: list[dict[str, object]] = []

    def fake_org(ctx, **kwargs):
        org_calls.append(kwargs)
        op = Mock()
        op.execute.return_value = OperationResult(True, BagelOrganizeBackpack.STATUS_DONE, {'moved': 0, 'swapped': 0, 'stacked': 0})
        return op

    exit_op = Mock()
    exit_op.last_screenshot = None
    exit_op.last_screenshot_time = 0.0
    exit_op.execute.return_value = OperationResult(True, '已到结算仓库')

    monkeypatch.setattr(bagel_app, 'release_flow_inputs', Mock())
    monkeypatch.setattr(bagel_app, 'BagelOrganizeBackpack', fake_org)
    monkeypatch.setattr(bagel_app, 'BagelExit', lambda _ctx: exit_op)

    assert app.exit_after_success().success
    assert len(org_calls) == 1
    assert not org_calls[0].get('low_priority')


def test_organize_backpack_in_search_panel_and_empty_recheck(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """容器内模式不按 B/esc，面板关闭时报告未完成；刚全部拾取后 0 件先复核一帧再跳过。"""
    ctx = Mock()
    clock = [100.0]
    monkeypatch.setattr(organize_backpack.time, 'monotonic', lambda: clock[0])
    op = BagelOrganizeBackpack(ctx, in_search_panel=True, pickup_at=99.9)
    op.last_screenshot = np.zeros((1080, 1920, 3), np.uint8)
    monkeypatch.setattr(op, 'screenshot', Mock())
    monkeypatch.setattr(op, 'is_bagel_result', lambda: False)

    # 面板已关闭：不按 B/esc，关闭节点保留未完成原因
    monkeypatch.setattr(op, '_has', lambda *_: False)
    opened = op.open_backpack()
    assert opened.is_fail
    op._previous_round_result = opened
    incomplete = op.close_backpack()
    assert incomplete.is_success and incomplete.status == op.STATUS_INCOMPLETE and incomplete.data == opened.status
    ctx.controller.btn_press.assert_not_called()

    # 面板开着、刚按过全部拾取且读到 0 件：先复核一帧再完成，结束不按 esc
    monkeypatch.setattr(op, '_has', lambda area, *_: area in {'搜查安全箱', '搜查容器标题'})
    monkeypatch.setattr(op, '_find_header', lambda: (480, 0))
    assert op.open_backpack().is_success
    assert op.locate_grid().result == OperationRoundResultEnum.WAIT
    done = op.locate_grid()
    assert done.is_success and done.status == op.STATUS_DONE
    op._previous_round_result = done
    monkeypatch.setattr(organize_backpack, 'record_safe_items', Mock())
    assert op.close_backpack().is_success
    ctx.controller.btn_press.assert_not_called()


def test_container_title_single_ocr_matches_all_variants() -> None:
    """「搜查容器标题」五个同坐标关键词合并为单次 OCR 识别。"""
    ctx = Mock()
    areas = {
        '搜查容器标题': Mock(pc_rect=(1290, 140, 1745, 195), color_range=None, text='箱', lcs_percent=0.7),
        '搜查容器标题_包': Mock(text='包', lcs_percent=0.7),
        '搜查容器标题_柜': Mock(text='柜', lcs_percent=0.7),
        '搜查容器标题_搜索物资': Mock(text='搜索物资', lcs_percent=0.6),
        '搜查容器标题_医疗站': Mock(text='医疗站', lcs_percent=0.6),
    }
    ctx.screen_loader.get_area.side_effect = lambda _screen, name: areas.get(name)
    ctx.ocr_service.get_ocr_result_list.return_value = [Mock(data='搜索物资')]
    op = BagelOperation(ctx, op_name='test')
    op.last_screenshot = np.zeros((1080, 1920, 3), np.uint8)
    assert op._has('搜查容器标题') is True
    assert ctx.ocr_service.get_ocr_result_list.call_count == 1


def test_cruise_stop_turn_hysteresis(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """巡航偏差 >16 度才停车，停车后降回 <=10 度恢复前进；未停车时按边走边转提交。"""
    walker = scene.walker
    pt = BagelRoutePoint(100.0, 0.0, '测试层', BEACON)
    scene.worker.hold_forward.return_value = False
    scene.worker.forward_held_seconds.return_value = None
    angle = [14.0]
    monkeypatch.setattr(walker, 'player_angle', lambda: angle[0])

    # 行进中 14 度（<=16）：不停车，cruise_only=True
    assert walker._cruise(pt, (0.0, 0.0)).status == '冲刺前进'
    assert scene.worker.submit_turn.call_args.kwargs['cruise_only'] is True

    # 偏到 17 度（>16）：松键停车，cruise_only=False
    angle[0] = 17.0
    assert walker._cruise(pt, (0.0, 0.0)).status.startswith('停车等转向')
    assert scene.worker.submit_turn.call_args.kwargs['cruise_only'] is False

    # 回到 12 度（仍 >10）：保持停车，不反复启停
    angle[0] = 12.0
    assert walker._cruise(pt, (0.0, 0.0)).status.startswith('停车等转向')

    # 降回 9 度（<=10）：恢复前进
    angle[0] = 9.0
    assert walker._cruise(pt, (0.0, 0.0)).status == '冲刺前进'


def test_slow_step_turn_dispatch_during_step_wait(
    scene: Scene, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """慢步等待期：8px 外按键态分流；8px 内临近到点不抢发微调，仅停顿期 >60 度提前全速转。"""
    walker = scene.walker
    pt_far = BagelRoutePoint(9.0, 0.0, '测试层', BEACON)
    pt_near = BagelRoutePoint(5.0, 0.0, '测试层', BEACON)
    angle = [10.0]
    monkeypatch.setattr(walker, 'player_angle', lambda: angle[0])

    # 8px 外 + 短按进行中 + 小偏差（10 度 <=16）：提交边走边转
    scene.worker.forward_step_active.return_value = True
    assert walker._slow_step(pt_far, (0.0, 0.0)).status == '等待本次前进短按结束'
    scene.worker.submit_turn.assert_called_once_with(0.0, cruise_only=True, deadband=route_walker.TURN_DEADBAND, sample=None)

    # 8px 外 + 短按进行中 + 大偏差（136 度 >16）：不抢发 15 度碎转
    scene.worker.submit_turn.reset_mock()
    angle[0] = 136.0
    assert walker._slow_step(pt_far, (0.0, 0.0)).status == '等待本次前进短按结束'
    scene.worker.submit_turn.assert_not_called()

    # 8px 外 + 已松键进入停顿期 + 大偏差（136 度）：直接提交全速停车转（cruise_only=False）
    scene.worker.forward_step_active.return_value = False
    scene.worker.forward_released_at = 100.0
    walker.last_screenshot_time = 100.05
    assert walker._slow_step(pt_far, (0.0, 0.0)).status == '前进停顿中'
    scene.worker.submit_turn.assert_called_once_with(0.0, cruise_only=False, deadband=route_walker.TURN_DEADBAND, sample=None)

    # 8px 内 + 短按进行中 + 小偏差（10 度）：不抢发微调占坑
    scene.worker.submit_turn.reset_mock()
    scene.worker.forward_step_active.return_value = True
    angle[0] = 10.0
    assert walker._slow_step(pt_near, (0.0, 0.0)).status == '等待本次前进短按结束'
    scene.worker.submit_turn.assert_not_called()

    # 8px 内 + 已松键停顿期 + <=60 度偏差（25 度）：不抢发微调占坑
    scene.worker.forward_step_active.return_value = False
    angle[0] = 25.0
    assert walker._slow_step(pt_near, (0.0, 0.0)).status == '前进停顿中'
    scene.worker.submit_turn.assert_not_called()

    # 8px 内 + 已松键停顿期 + >60 度大偏差（95 度）：提前全速停车转
    angle[0] = 95.0
    assert walker._slow_step(pt_near, (0.0, 0.0)).status == '前进停顿中'
    scene.worker.submit_turn.assert_called_once_with(0.0, cruise_only=False, deadband=route_walker.TURN_DEADBAND, sample=None)

def test_turn_sample_uses_original_capture_start_and_frame(scene: Scene) -> None:
    walker = scene.walker
    frame = np.zeros((1, 1, 3), np.uint8)
    walker.ctx.controller.screenshot.return_value = (12345, frame)
    scene.now = 100.0
    assert walker.screenshot() is frame
    scene.now = 100.1
    walker._submit_turn(90.0, 40.0)
    assert scene.worker.submit_turn.call_args.kwargs['sample'] == route_walker.HeadingSample(100.0, 40.0)
    # 子操作接管或恢复失败截图时，内容即使相同也不能沿用原图的采集时间。
    walker.last_screenshot = frame.copy()
    walker._submit_turn(90.0, 40.0)
    assert scene.worker.submit_turn.call_args.kwargs['sample'] is None
    walker.handle_resume()
    scene.worker.submit_turn.reset_mock()
    walker._submit_turn(90.0, 40.0)
    scene.worker.submit_turn.assert_not_called()


def test_store_checks_text_again_when_a_pixel_changes() -> None:
    """图内一个像素变化就重读，保留面板出现和消失两种变化。"""
    ctx = Mock()
    ctx.screen_loader.get_area.return_value.rect = Rect(2, 2, 4, 4)
    store = BagelStoreSafe(ctx)
    store.last_screenshot = np.zeros((8, 8, 3), np.uint8)
    read = Mock(side_effect=[Mock(is_success=False), Mock(is_success=True), Mock(is_success=False)])
    store.round_by_find_area = read
    assert not store._has('搜查安全箱')
    store.last_screenshot = store.last_screenshot.copy()
    store.last_screenshot[0, 0] = 255
    assert not store._has('搜查安全箱')
    store.last_screenshot[2, 3, 1] = 1
    assert store._has('搜查安全箱')
    store.last_screenshot[2, 3, 1] = 0
    assert not store._has('搜查安全箱')
    assert read.call_count == 3


def test_container_checks_keep_original_panel_priority() -> None:
    """各区域可同时出现；短路识别不能把半开面板判成局内或已打开。"""
    areas = ('搜查容器标题', '电子保险箱标题', '大保险解锁提示', '搜查安全箱', '搜查完成', '按键-普通攻击')
    op = Mock()
    for flags in product((False, True), repeat=len(areas)):
        evidence = dict(zip(areas, flags, strict=True))
        op._has.side_effect = lambda area, _screen='', values=evidence: values[area]
        box, safe, unlocking, slots, take_all, hud = flags
        for target in ('box', 'safe'):
            correct_title = box and not safe if target == 'box' else safe and not box
            if target == 'safe' and unlocking and not box or correct_title and slots and take_all:
                expected = 'ready'
            elif any(flags[:-1]):
                expected = 'panel'
            else:
                expected = 'field' if hud else 'unknown'
            assert container.container_state(op, target) == expected


def test_store_panel_ready_skips_defeat_and_title_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """入箱面板就绪时只核对安全箱与全部拾取，面板消失才查失败结算。"""
    from bagel.operation import store as store_module

    ctx = Mock()
    store = BagelStoreSafe(ctx)
    store.last_screenshot = np.zeros((8, 8, 3), np.uint8)
    store.last_screenshot_time = 1.0
    checked: list[tuple[str, str]] = []
    present: set[tuple[str, str]] = {
        ('贝果-局内', '搜查安全箱'),
        ('贝果-局内', '全部拾取_单行'),
    }

    def fake_has(area: str, screen_name: str = '贝果-局内') -> bool:
        checked.append((screen_name, area))
        return (screen_name, area) in present

    store._has = fake_has  # type: ignore[method-assign]
    store._check_collection_deadline = Mock(return_value=None)  # type: ignore[method-assign]
    store._panel_guard.observe = Mock(return_value=True)
    store._panel_guard.result_centers = (Point(1, 1),)
    monkeypatch.setattr(store_module, 'result_slot_states', lambda *_args: [None])
    assert store._check_search_panel() is None
    assert ('贝果-结算', '失败') not in checked
    assert ('贝果-局内', '搜查容器标题') not in checked
    assert ('贝果-局内', '电子保险箱标题') not in checked

    # 面板消失且出现 DEFEAT 时立刻报撤离失败。
    checked.clear()
    present.clear()
    present.add(('贝果-结算', '失败'))
    result = store._check_search_panel()
    assert result is not None and result.is_success
    assert result.status == store.STATUS_DEFEATED
    assert ('贝果-结算', '失败') in checked


def test_prompt_lost_before_press_grace_and_fallback(scene: Scene) -> None:
    """提示短暂缺帧后回来照常选行；按键前消失满 0.5 秒回碎步移动，每点最多 2 次。"""
    walker = scene.walker
    scene.target('mechanical_safe')
    walker._enter_point(0, 0)
    walker.current_kind = 'mechanical_safe'
    scene.show(50, None)
    walker.interact()
    scene.show(50.3, MECHANICAL)
    walker.interact()
    scene.show(50.7, MECHANICAL)
    walker.interact()
    scene.worker.hold_interact.assert_called_once_with()
    assert walker.prompt_lost_count == 0

    walker._enter_point(0, 0)
    scene.worker.hold_interact.reset_mock()
    for attempt in (1, 2):
        walker.current_kind = 'mechanical_safe'
        scene.show(100.0 * attempt, None)
        assert walker.interact().status == '等待选中行稳定'
        scene.show(100.0 * attempt + 0.4, None)
        assert walker.interact().status == '等待选中行稳定'
        scene.show(100.0 * attempt + 0.6, None)
        result = walker.interact()
        assert result.is_success and result.status == '交互提示消失'
        walker._init_network()
        walker._current_node = walker._node_map['按类型交互']
        assert walker._get_next_node(result).cn == '碎步移动'
        assert walker.current_kind is None and walker.prompt_lost_count == attempt
    walker.current_kind = 'mechanical_safe'
    scene.show(300, None)
    walker.interact()
    scene.show(301, None)
    assert walker.interact().status == '等待选中行稳定'
    scene.worker.hold_interact.assert_not_called()


def test_prompt_lost_ignored_after_box_tap_or_at_route_end(scene: Scene) -> None:
    """普通箱点按后提示消失不回碎步；路线末尾现场交互没有当前点，仍按选行上限等待。"""
    box = PromptRow(555, 'box', '公文包')
    walker = scene.walker
    scene.target('briefcase')
    walker._enter_point(0, 0)
    walker.current_kind = 'box'
    scene.show(100, box)
    walker.interact()
    scene.show(100.1, box)
    walker.interact()
    scene.worker.tap_interact.assert_called_once_with(INTERACT_TAP_SECONDS)
    for stamp in (100.6, 101.2, 101.8):
        scene.show(stamp, None)
        assert walker.interact().status != '交互提示消失'

    scene.target('mechanical_safe')
    walker._enter_point(0, 1)
    walker.current_kind = 'mechanical_safe'
    for stamp in (200, 201, 202):
        scene.show(stamp, None)
        assert walker.interact_nearby().status == '等待选中行稳定'


TOPS_LAYER = '黑水基地/Layer01_2'
NORTH_LAYER = '黑水基地/Layer01_1'


def test_beacon_passed_when_located_on_next_layer(
    scene: Scene, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """黑水 TOPS 北口：换到下一层且更接近下一点时按已经过推进，仍在原层或离本点更近时不推进。"""
    walker = scene.walker
    walker.routes = [BagelRoute('test', '测试路线', 'spawn', points=[
        BagelRoutePoint(339, 363, TOPS_LAYER, BEACON),
        BagelRoutePoint(339, 224, NORTH_LAYER, BEACON),
        BagelRoutePoint(339, 198, NORTH_LAYER, BEACON),
    ])]
    monkeypatch.setattr(walker, '_check_hud', Mock(return_value=None))
    monkeypatch.setattr(walker, '_pickup_fast_round', Mock(return_value=None))
    monkeypatch.setattr(walker, '_recover_pickup_panel', Mock(return_value=None))
    monkeypatch.setattr(walker, '_cruise', Mock(return_value=Mock(status='巡航')))
    monkeypatch.setattr(walker, '_slow_step', Mock(return_value=Mock(status='慢步')))
    monkeypatch.setattr(walker, '_try_pickup', Mock())

    for label, layer, position, passed in (
        ('换到下一层', NORTH_LAYER, (338.0, 232.0), True),
        ('仍在本层', TOPS_LAYER, (338.0, 366.0), False),
        ('换层但离本点更近', NORTH_LAYER, (338.0, 330.0), False),
    ):
        walker._enter_point(0, 0)

        def locate(cur_layer: str = layer, cur_pos: tuple[float, float] = position) -> tuple[float, float]:
            walker.position_layer = cur_layer
            return cur_pos

        monkeypatch.setattr(walker, 'locate', locate)
        scene.show(100, None)
        status = walker._move_toward().status
        assert (status == '已到点') is passed, label
        assert walker.cursor == (1 if passed else 0), label


def test_elevator_exit_needs_minimap_on_next_layer_for_two_frames(
    scene: Scene, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """电梯里误读到朝向但定位不到、或定位在原层时继续按住前进；连续两帧定位到下一点所在层才出梯。"""
    walker = scene.walker
    elevator = BagelRoutePoint(1077, 532, '城郊幻境/05_1_0', ELEVATOR)
    following = BagelRoutePoint(1086, 447, '城郊幻境/Custom4', BEACON)
    walker.routes = [BagelRoute('test', '测试路线', 'spawn', points=[elevator, following])]
    walker.elevator_phase = route_walker.ELEVATOR_PHASE_EXIT
    frames = iter([
        (12.0, None, None),                       # 橙色灯条被认成扇形，定位不到
        (12.0, (1077.0, 535.0), '城郊幻境/05_1_0'),  # 定位落在电梯所在层
        (30.0, (1080.0, 520.0), '城郊幻境/Custom4'),
        (None, None, None),                       # 又丢了，计数清零
        (30.0, (1081.0, 515.0), '城郊幻境/Custom4'),
        (31.0, (1082.0, 510.0), '城郊幻境/Custom4'),
    ])
    current: list = [None]

    def angle() -> float | None:
        current[0] = next(frames)
        return current[0][0]

    def locate() -> tuple[float, float] | None:
        walker.position_layer = current[0][2]
        return current[0][1]

    monkeypatch.setattr(walker, 'player_angle', angle)
    monkeypatch.setattr(walker, 'locate', locate)
    monkeypatch.setattr(walker, 'locate_near', lambda _point, _radius: None)
    statuses = [walker.elevator().status for _ in range(6)]
    assert statuses[:5] == ['出电梯 0.0s'] * 5
    assert statuses[5] == '已离开电梯'
    assert walker.elevator_phase is None


def _elevator_exit_scene(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, angle: list, near: list,
) -> list:
    """出梯阶段：追踪一直定位在错层 Layer01_2；angle、near 可在用例中改写。

    Returns:
        locate_near 每次调用收到的 (点, 半径)。
    """
    walker = scene.walker
    elevator = BagelRoutePoint(335, 397, '黑水基地/Layer01_1', ELEVATOR)
    following = BagelRoutePoint(334, 244, '黑水基地/Layer01_3', BEACON)
    walker.routes = [BagelRoute('test', '测试路线', 'spawn', points=[elevator, following])]
    walker.elevator_phase = route_walker.ELEVATOR_PHASE_EXIT
    calls: list = []

    def locate() -> tuple[float, float]:
        walker.position_layer = '黑水基地/Layer01_2'
        return (365.0, 364.0)

    def locate_near(point: BagelRoutePoint, radius: int) -> tuple[float, float] | None:
        calls.append((point, radius))
        if near[0] is None:
            return None
        walker.position_layer = point.layer
        return near[0]

    monkeypatch.setattr(walker, 'player_angle', lambda: angle[0])
    monkeypatch.setattr(walker, 'locate', locate)
    monkeypatch.setattr(walker, 'locate_near', locate_near)
    return calls


def test_elevator_exit_relocates_near_next_point_when_tracking_wrong_layer(
    scene: Scene, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#202：出梯后追踪锁在错层，改在下一点所在层、下一点附近重新定位，命中两帧即出梯。"""
    walker = scene.walker
    calls = _elevator_exit_scene(scene, monkeypatch, [90.0], [(332.0, 229.0)])
    assert walker.elevator().status == '出电梯 0.0s'
    result = walker.elevator()
    assert result.status == '已离开电梯'
    assert walker.cursor == 1
    following = walker.routes[0].points[1]
    assert calls == [(following, route_walker.ELEVATOR_EXIT_RELOCATE_RADIUS)] * 2
    assert walker.elevator_minimap_since is None


def test_elevator_exit_times_out_after_minimap_returns(
    scene: Scene, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """读不到朝向时不计时；小地图回来后满 20 秒仍定位不到下一点所在层，松键并按可恢复失败结束。"""
    walker = scene.walker
    angle: list = [None]
    _elevator_exit_scene(scene, monkeypatch, angle, [None])
    scene.now += 100.0
    assert walker.elevator().status == '出电梯 0.0s'
    assert walker.elevator_minimap_since is None

    angle[0] = 90.0
    walker.elevator()
    scene.now += route_walker.ELEVATOR_EXIT_STUCK_TIMEOUT - 0.5
    assert walker.elevator().result == OperationRoundResultEnum.WAIT
    angle[0] = None                               # 小地图又消失：计时清零
    walker.elevator()
    angle[0] = 90.0
    walker.elevator()
    scene.now += route_walker.ELEVATOR_EXIT_STUCK_TIMEOUT - 0.5
    assert walker.elevator().result == OperationRoundResultEnum.WAIT
    scene.now += 0.5
    scene.worker.reset_mock()
    result = walker.elevator()
    assert result.result == OperationRoundResultEnum.SUCCESS
    assert result.data.reason == '出电梯后 20 秒仍没定位到下一点所在层'
    assert walker.elevator_phase is None and walker.elevator_minimap_since is None
    scene.worker.stop_forward.assert_called()
    scene.worker.stop_backward.assert_called()
    scene.worker.hold_forward.assert_not_called()


def test_elevator_defeat_ends_route(scene: Scene) -> None:
    """电梯任一阶段出现 DEFEAT 即松键并以阵亡结束，不再等小地图或楼层选项。"""
    walker = scene.walker
    elevator = BagelRoutePoint(1077, 532, '测试层', ELEVATOR, elevator_option='负二层')
    walker.routes = [BagelRoute('test', '测试路线', 'spawn', points=[elevator])]
    scene.panels.add('失败')
    for phase in (
        route_walker.ELEVATOR_PHASE_ENTER,
        route_walker.ELEVATOR_PHASE_WAIT_OPTION,
        route_walker.ELEVATOR_PHASE_CLICK_OPTION,
        route_walker.ELEVATOR_PHASE_EXIT,
    ):
        scene.worker.reset_mock()
        walker.elevator_phase = phase
        result = walker.elevator()
        assert result.result == OperationRoundResultEnum.SUCCESS, phase
        assert result.status == walker.STATUS_DEFEATED
        assert walker.elevator_phase is None
        scene.worker.stop_forward.assert_called()
        scene.worker.hold_forward.assert_not_called()
        scene.worker.hold_backward.assert_not_called()


def _elevator_scene(scene: Scene, monkeypatch: pytest.MonkeyPatch, position: list) -> BagelRoutePoint:
    """电梯点在原点正上方，角色朝向始终对准电梯；position 可在用例中改写。"""
    walker = scene.walker
    elevator = BagelRoutePoint(0.0, 0.0, '测试层', ELEVATOR)
    walker.routes = [BagelRoute('test', '测试路线', 'spawn', points=[elevator])]
    monkeypatch.setattr(walker, 'locate', lambda: tuple(position[0]))
    monkeypatch.setattr(walker, 'player_angle', lambda: walker._target_angle(tuple(position[0]), elevator))
    scene.worker.forward_held_seconds.return_value = 1.0
    return elevator


def test_elevator_enter_sprint_and_timeouts(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """30px 外冲刺并在进入 30px 后切走路；门口超时从进入 30px 起计 10s；远处卡住总超时 30s。"""
    walker = scene.walker
    position = [(0.0, 140.0)]
    _elevator_scene(scene, monkeypatch, position)
    assert walker.elevator().status == '走向电梯（冲刺）'
    assert walker.sprinting
    scene.worker.dodge.assert_called_once()
    scene.now += 20.0
    assert walker.elevator().status == '走向电梯（冲刺）'

    position[0] = (0.0, 20.0)
    assert walker.elevator().status == '走向电梯'
    assert not walker.sprinting
    scene.worker.stop_forward.assert_called()
    scene.now += 9.9
    assert walker.elevator().status == '走向电梯'
    scene.now += 0.1
    result = walker.elevator()
    assert result.result == OperationRoundResultEnum.SUCCESS
    assert result.data.reason == '电梯门口走了 10 秒还没进入电梯'
    assert walker.elevator_phase is None and walker.elevator_near_since is None

    # 重置到远处卡住场景：满 30 秒触发总超时
    position[0] = (0.0, 140.0)
    walker.elevator()
    scene.now += 29.9
    assert walker.elevator().status == '走向电梯（冲刺）'
    scene.now += 0.1
    total_timeout = walker.elevator()
    assert total_timeout.result == OperationRoundResultEnum.SUCCESS
    assert total_timeout.data.reason == '走向电梯 30 秒还没进入电梯'


def test_keycard_reserve_door_guard_and_known_stock_fallback(scene: Scene) -> None:
    """保留张数保护：门口 1/1 直接拦截并记数；库存未知且门口漏读等待超时放弃；已知库存足够允许漏读长按。"""
    walker = scene.walker
    walker.keycard_reserve = 1
    walker.keycard_room_id = 'room_a'
    walker.keycard_stocks = {'room_a': None}
    walker.current_kind = 'card_reader'
    scene.show(100, PromptRow(555, 'card_reader', '芝邦邦餐厅1/1'))
    blocked = walker.interact()
    assert blocked.is_success and blocked.status == walker.STATUS_KEYCARD_MISSING
    assert walker.card_observed_count == 1
    scene.worker.hold_interact.assert_not_called()

    # 库存未知且门口读不出数字：先等待，超时后放弃
    walker._enter_point(0, 0)
    walker.current_kind = 'card_reader'
    scene.show(200.0, PromptRow(555, 'card_reader', '芝邦邦餐厅'))
    assert not walker.interact().is_fail
    scene.worker.hold_interact.assert_not_called()
    scene.show(202.1, PromptRow(555, 'card_reader', '芝邦邦餐厅'))
    assert walker.interact().status == walker.STATUS_ROUND_FAILED
    scene.worker.hold_interact.assert_not_called()

    # 卡包已确认库存充足：门口偶发漏读数字仍正常长按 F
    walker._enter_point(0, 0)
    walker.keycard_stocks = {'room_a': 4}
    walker.current_kind = 'card_reader'
    unreadable = PromptRow(555, 'card_reader', '芝邦邦餐厅')
    for stamp in (300.0, 300.1, 300.5, 300.7):
        scene.show(stamp, unreadable)
        walker.interact()
    scene.worker.hold_interact.assert_called_once_with()


@pytest.mark.parametrize('status', [BagelOperation.STATUS_ROUND_FAILED, '人工结束', '异常', None])
def test_store_survey_gate(scene, monkeypatch, status):
    walker = scene.walker
    scene.target('box')
    walker._init_network()
    walker._current_node = walker._node_map['收集入箱']
    frame = object()
    op = Mock(last_screenshot=frame, last_screenshot_time=999.0)
    data = walker.round_failed_run('无进展').data if status == walker.STATUS_ROUND_FAILED else None
    op.execute.return_value = OperationResult(status in (None, walker.STATUS_ROUND_FAILED), status, data)
    monkeypatch.setattr(route_walker, 'BagelStoreSafe', Mock(return_value=op))
    result = walker.collect()
    assert result.is_fail
    if status != walker.STATUS_ROUND_FAILED:
        assert walker._get_next_node(result) is None
        assert result.status == status if status else '未知结果' in result.status
        return
    assert walker._get_next_node(result).cn == '失败前补读收益'
    walker.last_screenshot = object()
    walker.round_by_find_area = Mock(return_value=Mock(is_success=True))
    walker._read_hud_survey = Mock(return_value=321)
    walker.is_bagel_result = Mock(return_value=False)
    assert walker.read_survey_before_fail().result == OperationRoundResultEnum.WAIT
    outcome = walker.read_survey_before_fail()
    assert outcome.is_success and outcome.status == walker.STATUS_ROUND_FAILED
    assert outcome.data.reason == '入箱失败：无进展'
    assert walker.last_screenshot is frame and walker.survey_value == 321


def test_container_defeat_preserves_defeated_status_and_classifies_as_defeat(
    scene: Scene, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """解锁、入箱、关面板返回阵亡，或补读收益时已进 DEFEAT 画面，都保留 STATUS_DEFEATED 并归类为「阵亡」。"""
    from bagel import app as bagel_app
    from bagel.route.route_stats import failure_category

    walker = scene.walker
    scene.target('box')

    store_op = Mock()
    store_op.safe_capacity = 9
    store_op.execute.return_value = OperationResult(True, BagelOperation.STATUS_DEFEATED)
    monkeypatch.setattr(route_walker, 'BagelStoreSafe', Mock(return_value=store_op))
    res_collect = walker.collect()
    assert res_collect.is_success and res_collect.status == BagelOperation.STATUS_DEFEATED

    close_op = Mock()
    close_op.execute.return_value = OperationResult(True, BagelOperation.STATUS_DEFEATED)
    monkeypatch.setattr(route_walker, 'BagelCloseSearch', Mock(return_value=close_op))
    res_close = walker.close_panel()
    assert res_close.is_success and res_close.status == BagelOperation.STATUS_DEFEATED

    unlock_op = Mock()
    unlock_op.execute.return_value = OperationResult(True, BagelOperation.STATUS_DEFEATED)
    monkeypatch.setattr(route_walker, 'BagelUnlockSafe', Mock(return_value=unlock_op))
    res_unlock = walker._run_unlock_safe()
    assert res_unlock.is_success and res_unlock.status == BagelOperation.STATUS_DEFEATED

    walker._fail_after_survey('关闭面板失败：等待超时')
    scene.panels.add('失败')
    res_survey = walker.read_survey_before_fail()
    assert res_survey.is_success and res_survey.status == BagelOperation.STATUS_DEFEATED

    app = bagel_app.BagelApp(Mock(), Mock(), Mock())
    app.config = Mock(mode='run', run_difficulty='高危', max_consecutive_failures=3)
    app._round_route = walker.routes[0]
    app._round_stop = (0, 'box')
    app._previous_round_result = res_survey
    app._stats.start_round(1)
    monkeypatch.setattr(bagel_app, 'release_flow_inputs', Mock())
    monkeypatch.setattr(app, '_record_round_income', Mock())
    monkeypatch.setattr(bagel_app.screenshot, 'save_screenshot', Mock(return_value=None))
    exit_op = Mock()
    exit_op.return_value.execute.return_value = OperationResult(True, '已到结算仓库')
    monkeypatch.setattr(bagel_app, 'BagelExit', exit_op)
    monkeypatch.setattr(app._route_recorder, 'append', Mock())
    app.exit_after_defeat()
    finished = app._stats.finish_round()
    record = app._record_route(finished)
    assert record is not None
    assert record.fail_status == BagelOperation.STATUS_DEFEATED
    assert failure_category(record) == '阵亡'


def _barrier_scene(scene: Scene, barrier: bool, map_id: str = MAP_BLACKWATER) -> BagelRouteWalker:
    """两点路线停在第 2 点；画面中央铺满屏障青色或保持黑屏。"""
    walker = scene.walker
    walker.last_map_id = map_id
    points = [BagelRoutePoint(308, 232, '测试层', BEACON), BagelRoutePoint(308, 195, '测试层', BEACON)]
    walker.routes = [BagelRoute('test', '测试路线', 'spawn', points=points)]
    walker._enter_point(0, 1)
    frame = np.zeros((1080, 1920, 3), np.uint8)
    if barrier:
        frame[300:500, 860:1060] = (60, 220, 200)
    walker.last_screenshot = frame
    walker.last_position = (308.0, 203.0)
    scene.show(scene.now, None)
    return walker


@pytest.mark.parametrize('barrier', [True, False])
def test_slow_stuck_barrier_fails_without_retreat(scene: Scene, barrier: bool) -> None:
    """慢步卡住时前方是能量屏障就直接判失败，不退回上一个点；没有屏障照常退回。"""
    walker = _barrier_scene(scene, barrier)
    assert walker._check_slow_stuck((308.0, 203.0)) is None
    scene.show(scene.now + route_walker.SLOW_STUCK_SECONDS, None)
    result = walker._check_slow_stuck((308.0, 203.0))
    if barrier:
        assert result.result == OperationRoundResultEnum.SUCCESS
        assert result.data.reason == '前方有能量屏障挡路'
        assert walker.retreats == 0
    else:
        assert result.result == OperationRoundResultEnum.WAIT
        assert walker.retreats == 1


def test_hold_stuck_barrier_fails_before_side_step(scene: Scene) -> None:
    """按住前进卡住时，前方是能量屏障就不侧移，直接判失败。"""
    walker = _barrier_scene(scene, True)
    assert walker._check_stuck((308.0, 203.0), walker.routes[0].points[1], 90.0) is None
    scene.show(scene.now + route_walker.STUCK_SECONDS, None)
    result = walker._check_stuck((308.0, 203.0), walker.routes[0].points[1], 90.0)
    assert result.data.reason == '前方有能量屏障挡路'
    assert walker.stuck_steps == 0
    assert not any(c[0] == 'side_step' for c in scene.worker.method_calls)


def test_barrier_ignored_outside_blackwater(scene: Scene) -> None:
    """随机屏障只在黑水基地出现；其他地图画面再青也照常退回上一个点。"""
    walker = _barrier_scene(scene, True, MAP_JANUS)
    assert walker._check_slow_stuck((308.0, 203.0)) is None
    scene.show(scene.now + route_walker.SLOW_STUCK_SECONDS, None)
    result = walker._check_slow_stuck((308.0, 203.0))
    assert result.result == OperationRoundResultEnum.WAIT
    assert walker.retreats == 1


def _start_card_hold(scene: Scene, row: PromptRow = READER, base: float = 100.0) -> BagelRouteWalker:
    """把刷卡节点推进到刚按下长按的状态。"""
    walker = scene.walker
    scene.target(KEYCARD_DOOR)
    walker._enter_point(0, 0)
    walker.current_kind = 'card_reader'
    for offset in (0.0, 0.1, 0.5, 0.7):
        scene.show(base + offset, row)
        walker.interact()
    scene.worker.hold_interact.assert_called_once_with()
    return walker


def test_card_hold_completes_by_highlight_without_f_key_template(scene: Scene) -> None:
    """#192：长按期间进度圈盖住钥匙图标（含漏读计数与单帧漏字）时凭选中框持续按住；刷完选中框消失即松手确认。"""
    walker = _start_card_hold(scene)
    # 进度圈盖住钥匙图标：card_key_icon 匹配不到，仅外侧选中框与房间名文字可见
    for stamp, row in (
        (100.9, PromptRow(634, 'unknown', '芝邦邦餐厅1/1')),
        (101.2, PromptRow(634, 'pickup', '芝邦邦餐厅')),
        (101.5, PromptRow(634, 'pickup', '芝邦邦餐')),
        (101.9, None),  # 单帧 OCR 漏字但选中框仍在
    ):
        scene.show(stamp, row)
        if row is None:
            walker.prompt_frame.center = 634
        assert walker.interact().status == '长按F刷卡中'
    scene.worker.release_interact.assert_not_called()

    # 长按满 1.5 秒后刷完（类似 prompt_done_zero：选中框消失、条目暂留 0/1 或漏读计数）
    done_row = PromptRow(634, 'card_reader', '芝邦邦餐厅')
    scene.show(102.3, None, done_row)
    assert walker.interact().status == '松手确认刷卡结果'
    scene.worker.release_interact.assert_called_once_with()

    # 松手 0.5 秒后条目仍在但选中框已消失：判定刷卡完成
    scene.show(102.8, None, done_row)
    result = walker.interact()
    assert result.is_success and result.status == '已完成'
    assert walker.card_swiped is True


def test_card_hold_lost_and_switch_to_other_prompt(scene: Scene) -> None:
    """长按未满 1.5 秒时提示消失或切到门/无关拾取物，持续 0.5 秒松手回试探；满 1.5 秒后切到门直接判刷完。"""
    # 未满 1.5 秒整条消失 → 回试探
    walker = _start_card_hold(scene, base=100.0)
    scene.show(101.0, None)
    assert walker.interact().status == '长按F刷卡中：刷卡提示消失'
    scene.show(101.5, None)
    lost = walker.interact()
    assert lost.is_success and lost.status == '刷卡提示消失'
    scene.worker.release_interact.assert_called_once_with()
    assert walker.card_probe_step == 0

    # 未满 1.5 秒滑出刷卡范围、选中框切到旁边的单开门或无关拾取物 → 同样松手回试探，不卡满 4 秒
    for base, other in ((200.0, DOOR), (300.0, POWDER)):
        scene.worker.reset_mock()
        walker = _start_card_hold(scene, base=base)
        scene.show(base + 1.0, other)
        assert walker.interact().status == '长按F刷卡中：刷卡提示消失'
        scene.show(base + 1.5, other)
        lost_other = walker.interact()
        assert lost_other.is_success and lost_other.status == '刷卡提示消失'
        scene.worker.release_interact.assert_called_once_with()

    # 满 1.5 秒刷完后刷卡提示消失、旁边的单开门顶上来高亮 → 直接判刷完松手
    scene.worker.reset_mock()
    walker = _start_card_hold(scene, base=400.0)
    scene.show(402.3, DOOR)
    assert walker.interact().status == '松手确认刷卡结果'
    scene.worker.release_interact.assert_called_once_with()
    scene.show(402.8, DOOR)
    done = walker.interact()
    assert done.is_success and done.status == '已完成'
    assert walker.card_swiped is True


def test_card_verify_retries_when_still_selected_and_fails_after_retry(scene: Scene) -> None:
    """松手确认靠选中框是否仍落在刷卡条目上：满 2 秒仍选中则重按一次，重按后仍选中判失败。"""
    walker = _start_card_hold(scene)
    walker.card_hold_started = None
    walker.card_verify_since = 102.0

    # 松手后 1.0 秒仍选中：继续等待提示消失
    scene.show(103.0, READER)
    assert walker.interact().status == '松手后刷卡条目仍处于选中状态，等提示消失'
    assert walker.card_retried is False

    # 满 2.0 秒仍选中：判没刷上、标记重按
    scene.show(104.0, READER)
    assert walker.interact().status == '刷卡没刷上，重按'
    assert walker.card_retried is True

    # 重按后松手确认，满 2.0 秒仍选中：按失败局收尾
    walker.card_verify_since = 106.0
    scene.show(108.0, READER)
    failed = walker.interact()
    assert failed.is_success
    assert '刷卡条目仍处于选中状态' in failed.data.reason


def test_optional_safes_interact_like_regular_safes_when_present(
    scene: Scene, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """概率出现的电子与机械保险箱刷出时，交互类型、低出货跳过、雅努斯短步和误开解锁接管与原版一致。"""
    walker = scene.walker
    walker.skip_low_yield = True
    walker.routes = [BagelRoute('r', '测试', 's', points=[
        BagelRoutePoint(100, 100, f'{MAP_JANUS}/Custom', 'electronic_safe_optional'),
        BagelRoutePoint(120, 100, f'{MAP_BLACKWATER}/Layer01_1', 'mechanical_safe_optional'),
    ])]

    # 概率电子保险箱：识别电子箱提示、套用 1 格低出货跳过、雅努斯 15px 内进入短步、移动中已进解锁直接接手
    walker._enter_point(0, 0)
    scene.show(100.0, ELECTRONIC)
    assert walker._nearby_kind() == 'electronic_safe'
    assert walker._low_yield_max() == 1
    monkeypatch.setattr(walker, '_check_hud', Mock(return_value=None))
    monkeypatch.setattr(walker, '_pickup_fast_round', Mock(return_value=None))
    monkeypatch.setattr(walker, '_recover_pickup_panel', Mock(return_value=None))
    monkeypatch.setattr(walker, '_slow_step', Mock(return_value=Mock(status='短步前进')))
    monkeypatch.setattr(walker, 'locate', lambda: (90.0, 100.0))
    scene.show(100.1, None)
    walker._move_toward()
    assert walker.electronic_small_steps is True
    scene.panels.add('大保险解锁提示')
    stray = walker._handle_stray_unlock(walker._current_point())
    assert stray is not None and stray.is_success and stray.status == '提示已出现'
    assert walker.current_kind == 'electronic_safe'

    # 概率机械保险箱：识别机械箱提示并套用 3 格低出货跳过
    walker._enter_point(0, 1)
    scene.show(101.0, MECHANICAL)
    assert walker._nearby_kind() == 'mechanical_safe'
    assert walker._low_yield_max() == 3


@pytest.mark.parametrize('kind', ['electronic_safe_optional', 'mechanical_safe_optional'])
def test_optional_safe_reduced_wait_oscillation_and_budgets_skip_cleanly(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    """概率保险箱贴点等待、近点折返超时、单点超时与输入上限都缩短并跳过此点，不判本局失败。"""
    walker = scene.walker
    pts = [
        BagelRoutePoint(0, 0, '测试/L', BEACON),
        BagelRoutePoint(20, 0, '测试/L', kind),
        BagelRoutePoint(40, 0, '测试/L', BEACON),
    ]
    walker.routes = [BagelRoute('r', '测试', 's', points=pts)]
    walker._init_network()

    # 1. 原地等提示 0.5 秒即跳过（原版需 1.0 秒）
    walker._enter_point(0, 1)
    scene.show(100.0, None)
    assert walker._wait_here(pts[1]).result == OperationRoundResultEnum.WAIT
    scene.show(100.0 + route_walker.OPTIONAL_BOX_PROMPT_SECONDS, None)
    skipped = walker._wait_here(pts[1])
    assert skipped.is_success and skipped.status == '跳过此点'
    assert walker.cursor == 2
    walker._current_node = walker._node_map['碎步移动']
    assert walker._get_next_node(skipped).cn == '点调度'

    # 2. 进入 3px 后短步迈过头回到 3.5px 也不清空近点计时，满 2 秒直接跳过
    scene.show(200.0, None)
    walker._enter_point(0, 1)
    monkeypatch.setattr(walker, '_check_hud', Mock(return_value=None))
    monkeypatch.setattr(walker, '_pickup_fast_round', Mock(return_value=None))
    monkeypatch.setattr(walker, '_recover_pickup_panel', Mock(return_value=None))
    monkeypatch.setattr(walker, '_short_step', Mock(return_value=Mock(status='短步前进')))
    monkeypatch.setattr(walker, '_slow_step', Mock(return_value=Mock(status='慢步前进')))
    pos = [(17.5, 0.0)]
    monkeypatch.setattr(walker, 'locate', lambda: pos[0])
    assert walker._move_toward().status == '短步前进'
    assert walker.small_step_since == 200.0
    pos[0] = (23.5, 0.0)  # 迈过头到 3.5px 外
    scene.show(201.0, None)
    assert walker._move_toward().status == '慢步前进'
    assert walker.small_step_since == 200.0
    scene.show(200.0 + route_walker.OPTIONAL_SMALL_STEP_TIMEOUT, None)
    over = walker._move_toward()
    assert over.is_success and over.status == '跳过此点'
    assert walker.cursor == 2

    # 3. 单点超时（25s）与单点输入上限（40 次）均跳过此点，不判失败
    walker._enter_point(0, 1)
    walker.point_started_at = 300.0
    scene.show(300.0 + route_walker.OPTIONAL_POINT_TIMEOUT, None)
    timed = walker._check_timeout(pts[1])
    assert timed is not None and timed.is_success and timed.status == '跳过此点'
    assert walker.cursor == 2

    walker._enter_point(0, 1)
    walker.steps = route_walker.OPTIONAL_ACTION_LIMIT
    limited = walker._fail_if_action_limit()
    assert limited is not None and limited.is_success and limited.status == '跳过此点'
    assert walker.cursor == 2


def test_optional_safe_blocked_retreats_less_and_skips_while_regular_safe_keeps_retries(
    scene: Scene,
) -> None:
    """概率保险箱在近点内受阻直接跳过、远处最多退回 1 次再跳过；能量屏障仍判失败；原版保险箱保留 2 次退回并判失败。"""
    walker = scene.walker
    walker.last_map_id = MAP_BLACKWATER
    walker.last_screenshot = np.zeros((1080, 1920, 3), np.uint8)
    pts = [
        BagelRoutePoint(0, 0, '黑水基地/Layer01_1', BEACON),
        BagelRoutePoint(30, 0, '黑水基地/Layer01_1', 'electronic_safe_optional'),
        BagelRoutePoint(50, 0, '黑水基地/Layer01_1', BEACON),
    ]
    walker.routes = [BagelRoute('r', '测试', 's', points=pts)]

    # 近点内（距目标 4px <= 8px）：满 3 秒慢步卡位直接跳过，不退回
    walker._enter_point(0, 1)
    walker.last_position = (26.0, 0.0)
    scene.show(100.0, None)
    assert walker._check_slow_stuck((26.0, 0.0)) is None
    scene.show(100.0 + route_walker.OPTIONAL_SLOW_STUCK_SECONDS, None)
    near_res = walker._check_slow_stuck((26.0, 0.0))
    assert near_res is not None and near_res.is_success and near_res.status == '跳过此点'
    assert walker.retreats == 0 and walker.cursor == 2

    # 远离目标（距目标 20px > 8px）：最多退回 1 次，再次受阻直接跳过不判失败
    walker._enter_point(0, 1)
    walker.last_position = (10.0, 0.0)
    scene.show(200.0, None)
    first = walker._blocked('慢步前进但位置未变化')
    assert first.result == OperationRoundResultEnum.WAIT and walker.retreats == 1
    walker.retreat_point = None
    second = walker._blocked('慢步前进但位置未变化')
    assert second.is_success and second.status == '跳过此点'
    assert walker.cursor == 2

    # 能量屏障挡路：即使目标是概率保险箱，仍立即判本局失败
    walker._enter_point(0, 1)
    barrier_frame = np.zeros((1080, 1920, 3), np.uint8)
    barrier_frame[300:500, 860:1060] = (60, 220, 200)
    walker.last_screenshot = barrier_frame
    walker.last_position = (26.0, 0.0)
    scene.show(300.0, None)
    assert walker._check_slow_stuck((26.0, 0.0)) is None
    scene.show(300.0 + route_walker.OPTIONAL_SLOW_STUCK_SECONDS, None)
    barrier_res = walker._check_slow_stuck((26.0, 0.0))
    assert barrier_res is not None and barrier_res.is_success
    assert barrier_res.data.reason == '前方有能量屏障挡路'

    # 原版电子保险箱：仍保留 2 次退回，耗尽后判可恢复失败
    walker.last_screenshot = np.zeros((1080, 1920, 3), np.uint8)
    regular_pts = [
        BagelRoutePoint(0, 0, '黑水基地/Layer01_1', BEACON),
        BagelRoutePoint(30, 0, '黑水基地/Layer01_1', 'electronic_safe'),
        BagelRoutePoint(50, 0, '黑水基地/Layer01_1', BEACON),
    ]
    walker.routes = [BagelRoute('r', '测试', 's', points=regular_pts)]
    walker._enter_point(0, 1)
    walker.last_position = (26.0, 0.0)
    scene.show(400.0, None)
    assert walker._blocked('慢步前进但位置未变化').result == OperationRoundResultEnum.WAIT
    walker.retreat_point = None
    assert walker._blocked('慢步前进但位置未变化').result == OperationRoundResultEnum.WAIT
    assert walker.retreats == 2
    walker.retreat_point = None
    failed = walker._blocked('慢步前进但位置未变化')
    assert failed.is_success and walker.cursor == 1


def test_optional_mechanical_safe_prompt_lost_limit_reduced_to_one(scene: Scene) -> None:
    """概率机械保险箱按键前与长按中提示消失均只回碎步重靠 1 次（原版 2 次）。"""
    walker = scene.walker
    scene.target('mechanical_safe_optional')
    walker._enter_point(0, 0)

    # 按键前提示消失：第 1 次回碎步，第 2 次不再回碎步
    walker.current_kind = 'mechanical_safe'
    scene.show(100.0, None)
    walker.interact()
    scene.show(100.6, None)
    assert walker.interact().status == '交互提示消失'
    assert walker.prompt_lost_count == 1
    walker.current_kind = 'mechanical_safe'
    scene.show(200.0, None)
    walker.interact()
    scene.show(200.6, None)
    assert walker.interact().status == '等待选中行稳定'

    # 长按中提示消失：第 1 次松手回碎步，第 2 次不再回碎步
    walker._enter_point(0, 0)
    walker.current_kind = 'mechanical_safe'
    walker.mechanical_hold_until = 500.0
    scene.show(300.0, None)
    walker.interact()
    scene.show(300.6, None)
    assert walker.interact().status == '机械保险箱提示消失'
    assert walker.mechanical_lost_count == 1
    walker.current_kind = 'mechanical_safe'
    walker.mechanical_hold_until = 500.0
    scene.show(310.0, None)
    walker.interact()
    scene.show(310.6, None)
    assert walker.interact().status == '长按F等待面板'
