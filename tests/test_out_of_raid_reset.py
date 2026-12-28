"""第 1 类局外白名单复位（BagelBackToHome）与 BagelApp 连续失败状态机测试。"""

from __future__ import annotations

import gc
from collections.abc import Iterator
from unittest.mock import Mock

import numpy as np
import pytest
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.base.operation.operation_round_result import OperationRoundResultEnum

from bagel import app as bagel_app
from bagel.operation import back_to_home, enter
from bagel.operation.back_to_home import BagelBackToHome
from bagel.operation.buy_keycard import SHOP_BACK_POS, BagelBuyKeycard
from bagel.operation.check_keycard import BagelCheckKeycard
from bagel.operation.deposit import BagelDeposit
from bagel.operation.open_compendium import BagelOpenCompendium
from bagel.operation.operation import BagelOutOfRaidRetryableFailure
from bagel.vision.keycard_pack import PACK_CLOSE_POS


@pytest.fixture(scope='module', autouse=True)
def _release_mock_cycles() -> Iterator[None]:
    """释放本模块 Mock 与操作网络产生的循环引用，避免延迟到后续模块事件循环中触发回收。"""
    yield
    gc.collect()


class _BackHomeHarness:
    """只模拟画面区域识别与点击，运行真实的 BagelBackToHome 节点逻辑。"""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        allow_normal_world: bool = True,
        allow_shop_dialog: bool = True,
    ) -> None:
        ctx = Mock()
        ctx.run_context.is_context_stop = False
        ctx.run_context.is_context_pause = False
        ctx.run_context.is_context_running = True
        ctx.controller.click.return_value = True
        self.op = op = BagelBackToHome(
            ctx,
            allow_normal_world=allow_normal_world,
            allow_shop_dialog=allow_shop_dialog,
        )
        self.time: float = 0.0
        self.areas: set[tuple[str, str]] = set()
        self.sale_state: str | None = None
        self.compendium: bool = False
        self.shop_gain: bool = False
        self.dialog_header: bool = False
        self.area_clicks: list[tuple[str, str]] = []
        self.point_clicks: list[tuple[int, int]] = []

        def fake_has(area: str, screen_name: str = '贝果-局内') -> bool:
            return (screen_name, area) in self.areas

        def fake_click_area(screen_name: str, area_name: str, **_kwargs):
            self.area_clicks.append((screen_name, area_name))
            return op.round_success(area_name)

        def fake_click_point(point, **_kwargs) -> bool:
            self.point_clicks.append(point.tuple())
            return True

        monkeypatch.setattr(back_to_home, 'warehouse_sale_state', lambda *_: self.sale_state)
        monkeypatch.setattr(op, '_has', fake_has)
        monkeypatch.setattr(op, '_at_compendium', lambda: self.compendium)
        monkeypatch.setattr(op, '_has_shop_gain_popup', lambda: self.shop_gain)
        monkeypatch.setattr(
            op, '_ocr_texts',
            lambda _rect: ['兑换确认'] if self.dialog_header else [],
        )
        monkeypatch.setattr(op, 'round_by_click_area', fake_click_area)
        monkeypatch.setattr(BagelBackToHome, 'operation_usage_time', property(lambda _: self.time))
        ctx.controller.click.side_effect = fake_click_point
        op.last_screenshot = np.zeros((2, 2, 3), dtype=np.uint8)

    @property
    def total_clicks(self) -> int:
        return len(self.area_clicks) + len(self.point_clicks)

    def step(
        self,
        areas: set[tuple[str, str]] | None = None,
        *,
        delta: float = 0.5,
        stale: bool = False,
        sale_state: str | None = None,
        compendium: bool = False,
        shop_gain: bool = False,
        dialog_header: bool = False,
    ):
        self.time += delta
        if not stale:
            self.op.last_screenshot_time = self.time
        self.areas = set(areas or ())
        self.sale_state = sale_state
        self.compendium = compendium
        self.shop_gain = shop_gain
        self.dialog_header = dialog_header
        return self.op.step_back()


_MAIN_PAGE = {('贝果计划-主页面', '标题'), ('贝果计划-主页面', '前往空洞')}
_MAIN_PAGE_LOADING = {('贝果计划-主页面', '标题')}
_WORLD_PAGE = {('大世界-普通', '快捷手册')}
_MAP_PAGE = {('贝果-选图', '前往备战'), ('菜单', '返回')}
_PREPARE_PAGE = {('贝果-备战', '预设组合'), ('菜单', '返回')}
_WAREHOUSE_PAGE = {('贝果-仓库', '放入仓库'), ('贝果-仓库', '批量出售'), ('菜单', '返回')}
_PACK_PAGE = {('贝果-卡包', '标题'), ('贝果-仓库', '放入仓库')}
_SHOP_PAGE = {('贝果-商店', '标题')}
_SHOP_DIALOG_PAGE = {('贝果-商店', '标题'), ('贝果-商店', '兑换确认')}


def test_back_to_home_unwinds_known_bagel_subpages_layer_by_layer(monkeypatch: pytest.MonkeyPatch) -> None:
    """卡包 -> 普通仓库 -> 备战 -> 选图 -> 贝果主页面，按层精确点击并核验新图落地。"""
    h = _BackHomeHarness(monkeypatch, allow_normal_world=False, allow_shop_dialog=False)
    assert h.step(_PACK_PAGE).result == OperationRoundResultEnum.WAIT
    assert h.point_clicks == [PACK_CLOSE_POS.tuple()]
    # 点击后旧时间戳不重复点击
    assert h.step(_PACK_PAGE, stale=True).result == OperationRoundResultEnum.WAIT
    assert h.total_clicks == 1
    # 退出卡包到达普通仓库 -> 菜单/返回
    assert h.step(_WAREHOUSE_PAGE).result == OperationRoundResultEnum.WAIT
    assert h.area_clicks == [('菜单', '返回')]
    # 仓库 -> 备战 -> 选图 -> 主页面
    assert h.step(_PREPARE_PAGE).result == OperationRoundResultEnum.WAIT
    assert h.step(_MAP_PAGE).result == OperationRoundResultEnum.WAIT
    done = h.step(_MAIN_PAGE)
    assert done.is_success and done.status == BagelBackToHome.STATUS_AT_HOME
    assert h.area_clicks == [('菜单', '返回')] * 3
    assert h.point_clicks == [PACK_CLOSE_POS.tuple()]


def test_back_to_home_unwinds_shop_dialog_and_shop_without_confirm_or_plus(monkeypatch: pytest.MonkeyPatch) -> None:
    """未提交商店兑换弹窗仅点关闭兑换，再点商店左上角返回经已知加载页落地主页面。"""
    h = _BackHomeHarness(monkeypatch, allow_normal_world=False, allow_shop_dialog=True)
    assert h.step(_SHOP_DIALOG_PAGE).result == OperationRoundResultEnum.WAIT
    assert h.area_clicks == [('贝果-商店', '关闭兑换')]
    assert h.point_clicks == []
    # 点击后旧时间戳仅等待新截图，零点击
    assert h.step(_SHOP_DIALOG_PAGE, delta=0.5, stale=True).result == OperationRoundResultEnum.WAIT
    assert h.total_clicks == 1
    # 回到商店页，点 SHOP_BACK_POS
    assert h.step(_SHOP_PAGE).result == OperationRoundResultEnum.WAIT
    assert h.point_clicks == [SHOP_BACK_POS.tuple()]
    # 明确识别的主页面加载过渡帧只读等待，零点击
    assert h.step(_MAIN_PAGE_LOADING, delta=0.5).result == OperationRoundResultEnum.WAIT
    assert h.total_clicks == 2
    # 落地贝果主页面
    done = h.step(_MAIN_PAGE)
    assert done.is_success and done.status == BagelBackToHome.STATUS_AT_HOME
    assert ('贝果-商店', '确认购买') not in h.area_clicks
    assert ('贝果-商店', '增加数量') not in h.area_clicks


def test_back_to_home_unwinds_compendium_to_normal_world(monkeypatch: pytest.MonkeyPatch) -> None:
    """快捷手册页点已知退出按钮回到大世界-普通并核验落地；已在主页面/大世界直接零点击成功。"""
    h_main = _BackHomeHarness(monkeypatch, allow_normal_world=True)
    res_main = h_main.step(_MAIN_PAGE)
    assert res_main.is_success and res_main.status == BagelBackToHome.STATUS_AT_HOME
    assert h_main.total_clicks == 0

    h_world = _BackHomeHarness(monkeypatch, allow_normal_world=True)
    res_world = h_world.step(_WORLD_PAGE)
    assert res_world.is_success and res_world.status == BagelBackToHome.STATUS_AT_WORLD
    assert h_world.total_clicks == 0

    h_comp = _BackHomeHarness(monkeypatch, allow_normal_world=True)
    assert h_comp.step(compendium=True).result == OperationRoundResultEnum.WAIT
    assert h_comp.area_clicks == [('快捷手册', '按钮-退出')]
    res = h_comp.step(_WORLD_PAGE)
    assert res.is_success and res.status == BagelBackToHome.STATUS_AT_WORLD


@pytest.mark.parametrize(('label', 'kwargs'), [
    ('战斗画面', {'areas': {('战斗画面', '按键-普通攻击')}}),
    ('失败结算', {'areas': {('贝果-结算', '失败')}}),
    ('退出确认', {'areas': {('贝果-退出确认', '提示')}}),
    ('局内大地图', {'areas': {('贝果-局内', '大地图图例')}}),
    ('局内引导', {'areas': {('贝果-局内', '玩法引导标题')}}),
    ('搜查安全箱', {'areas': {('贝果-局内', '搜查安全箱')}}),
    ('入场确认弹窗', {'areas': {('贝果-入场确认', '确认')}}),
    ('高危投资页', {'areas': {('贝果-入场确认', '投资标题')}}),
    ('投资风险提示', {'areas': {('贝果-入场确认', '投资风险提示'), ('贝果计划-主页面', '标题'), ('贝果计划-主页面', '前往空洞')}}),
    ('结算仓库', {'areas': {('贝果-仓库', '放入仓库'), ('贝果-仓库', '返回研究站')}}),
    ('撤离奖励提示', {'areas': {('贝果-仓库', '撤离奖励标题')}}),
    ('拟态单质提示', {'areas': {('贝果-拟态单质提示', '标题')}}),
    ('竞拍卡转化提示', {'areas': {('贝果-竞拍卡转化提示', '标题')}}),
    ('仓库出售态-取消出售', {'areas': _WAREHOUSE_PAGE, 'sale_state': '取消出售'}),
    ('仓库出售态-快速选择', {'areas': _WAREHOUSE_PAGE, 'sale_state': '快速选择标题'}),
    ('仓库出售态-出售确认', {'areas': _WAREHOUSE_PAGE, 'sale_state': '出售确认标题'}),
    ('仓库出售获得标题', {'areas': {('贝果-仓库', '出售获得标题')}}),
    ('商店获得提示', {'areas': _SHOP_PAGE, 'shop_gain': True}),
    ('未知画面或断线重连弹窗', {'areas': set()}),
])
def test_back_to_home_minefields_and_unknown_screens_stop_with_zero_clicks(
    monkeypatch: pytest.MonkeyPatch, label: str, kwargs: dict[str, object],
) -> None:
    """排雷测试：命中战斗、入场确认、结算仓库、出售态、获得弹窗或未知弹窗一律 0 点击立即停止。"""
    h = _BackHomeHarness(monkeypatch, allow_normal_world=True, allow_shop_dialog=True)
    res = h.step(**kwargs)  # type: ignore[arg-type]
    assert res.is_fail, label
    assert h.total_clicks == 0, label


def test_back_to_home_unauthorized_shop_dialog_and_bounded_stuck(monkeypatch: pytest.MonkeyPatch) -> None:
    """未授权关闭兑换弹窗时 0 点击停止；同页卡死受每层点击上限约束不死循环。"""
    h_unauth = _BackHomeHarness(monkeypatch, allow_normal_world=False, allow_shop_dialog=False)
    assert h_unauth.step(_SHOP_DIALOG_PAGE).is_fail
    assert h_unauth.total_clicks == 0

    h_stuck = _BackHomeHarness(monkeypatch, allow_normal_world=False)
    assert h_stuck.step(_MAP_PAGE, delta=0.5).result == OperationRoundResultEnum.WAIT
    assert h_stuck.step(_MAP_PAGE, delta=1.0).result == OperationRoundResultEnum.WAIT
    assert h_stuck.total_clicks == 1
    assert h_stuck.step(_MAP_PAGE, delta=1.5).result == OperationRoundResultEnum.WAIT
    assert h_stuck.total_clicks == 2
    assert h_stuck.step(_MAP_PAGE, delta=2.5).is_fail
    assert h_stuck.total_clicks == 2


def test_enter_and_keycard_classification_boundaries() -> None:
    """核对 ①②③④ 白名单标记与全部禁止反例的边界判定。"""
    ctx = Mock()
    ctx.run_context.is_context_stop = False

    # ① 快捷手册入口失败 -> 允许复位；缺少区域 -> 禁止
    ent = enter.BagelEnter(ctx)
    ent._init_network()
    ent._current_node = ent._node_map['从快捷手册进入贝果']
    assert ent.out_of_raid_retry_failure(OperationResult(False, '快捷手册未找到迷宫诡域，停止并保留现场')) is not None
    assert ent.out_of_raid_retry_failure(OperationResult(False, '缺少快捷手册副本或前往列表区域')) is None
    assert ent.out_of_raid_retry_failure(OperationResult(False, '人工结束')) is None
    assert ent.out_of_raid_retry_failure(OperationResult(False, '异常')) is None
    assert ent.out_of_raid_retry_failure(OperationResult(False, '初始化失败')) is None

    # ② 选图/选难度/开备战/读携带超时 -> 允许；非零携带、清空战备途中、区域未配置 -> 禁止
    ent._current_node = ent._node_map['选择地图']
    assert ent.out_of_raid_retry_failure(OperationResult(False, ent.STATUS_TIMEOUT)) is not None
    ent._current_node = ent._node_map['核对零携带']
    ent._loadout_read_timed_out = True
    assert ent.out_of_raid_retry_failure(OperationResult(False, '无法完整识别携带，停止并保留现场')) is not None
    ent._loadout_read_timed_out = False
    assert ent.out_of_raid_retry_failure(OperationResult(False, '无法确认零携带，请先清空武备、装备、道具、背包和安全箱')) is None
    assert ent.out_of_raid_retry_failure(OperationResult(False, '区域未配置 前往空洞')) is None
    ent._current_node = ent._node_map['清空启动战备']
    assert ent.out_of_raid_retry_failure(OperationResult(False, ent.STATUS_TIMEOUT)) is None

    # ⑤ 确认入场并等待加载 / 复核入场加载结果 / zero_checked=True -> 严禁复位
    ent._current_node = ent._node_map['确认入场并等待加载']
    assert ent.out_of_raid_retry_failure(OperationResult(False, ent.STATUS_TIMEOUT)) is None
    ent._current_node = ent._node_map['复核入场加载结果']
    assert ent.out_of_raid_retry_failure(OperationResult(False, ent.STATUS_TIMEOUT)) is None
    ent._current_node = ent._node_map['选择地图']
    ent.zero_checked = True
    assert ent.out_of_raid_retry_failure(OperationResult(False, ent.STATUS_TIMEOUT)) is None

    # ③ 查卡包：入场前无 pending 的 UI 超时允许；无卡/需买分流、买后核账、缺页签配置禁止
    chk = BagelCheckKeycard(ctx, '城郊幻境', (('r1', '房间一'),), from_prepare=True)
    chk._init_network()
    chk._current_node = chk._node_map['打开卡包']
    assert chk.out_of_raid_retry_failure(OperationResult(False, '点了钥匙按钮卡包仍没有打开')) is not None
    assert chk.out_of_raid_retry_failure(OperationResult(False, chk.STATUS_NONE_AVAILABLE)) is None
    assert chk.out_of_raid_retry_failure(OperationResult(False, chk.STATUS_NEED_BUY)) is None
    assert chk.out_of_raid_retry_failure(OperationResult(False, '卡包没有「未知」页签')) is None
    chk_pending = BagelCheckKeycard(ctx, '城郊幻境', (('r1', '房间一'),), from_prepare=True, buy_pending={'r1': 3})
    chk_pending._init_network()
    chk_pending._current_node = chk_pending._node_map['读取房卡张数']
    assert chk_pending.out_of_raid_retry_failure(OperationResult(False, '到账张数未能核实')) is None
    chk_settle = BagelCheckKeycard(ctx, '城郊幻境', (('r1', '房间一'),), from_prepare=False)
    chk_settle._init_network()
    chk_settle._current_node = chk_settle._node_map['打开卡包']
    assert chk_settle.out_of_raid_retry_failure(OperationResult(False, '点了钥匙按钮卡包仍没有打开')) is None

    # ④ 自动买卡：仅首笔、未提交、未加量、未确认、非暂停允许；第 2 笔/已加量/已提交/结果页严禁
    buy = BagelBuyKeycard(ctx, [('房间一', 3), ('房间二', 2)])
    buy._init_network()
    buy._current_node = buy._node_map['查找并选择房卡']
    retry_find = buy.out_of_raid_retry_failure(OperationResult(False, '未找到门禁卡'))
    assert retry_find is not None and retry_find.allow_shop_dialog is False
    buy._current_node = buy._node_map['兑换确认弹窗']
    retry_dialog = buy.out_of_raid_retry_failure(OperationResult(False, '未能呼出门禁卡兑换确认弹窗'))
    assert retry_dialog is not None and retry_dialog.allow_shop_dialog is True
    assert buy.out_of_raid_retry_failure(OperationResult(False, '核对期间发生暂停，请核对弹窗')) is None

    buy._plus_sent = 1
    assert buy.out_of_raid_retry_failure(OperationResult(False, '调整兑换数量失败')) is None
    buy._plus_sent = 0
    buy._confirm_clicked = True
    assert buy.out_of_raid_retry_failure(OperationResult(False, '兑换结果不明')) is None
    buy._confirm_clicked = False
    buy._order_index = 1
    assert buy.out_of_raid_retry_failure(OperationResult(False, '未找到门禁卡')) is None
    buy._order_index = 0
    buy.submitted.append(('房间一', 3))
    assert buy.out_of_raid_retry_failure(OperationResult(False, '未找到门禁卡')) is None
    buy.submitted.clear()
    buy._current_node = buy._node_map['处理购买结果并返回']
    assert buy.out_of_raid_retry_failure(OperationResult(False, '结果不明')) is None


def _make_app(monkeypatch: pytest.MonkeyPatch, *, max_failures: int = 3, keycard: bool = False) -> bagel_app.BagelApp:
    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.run_context.is_context_pause = False
    ctx.run_context.is_context_running = True
    app = bagel_app.BagelApp(ctx, Mock(), Mock())
    app.config = Mock(
        mode='keycard' if keycard else 'run',
        is_keycard=keycard,
        is_rally=False,
        uses_keycard=keycard,
        map_name='城郊幻境' if keycard else '雅努斯幻境',
        run_difficulty='高危',
        sell_mode='safe',
        auto_clean_warehouse=False,
        clean_filter_groups=Mock(return_value=()),
        max_success_rounds=0,
        max_consecutive_failures=max_failures,
        keycard_reserve=0,
        auto_buy_keycard=keycard,
        buy_keycard_limit=10,
        auto_craft_disk=False,
    )
    app.run_record.is_auction_card_capped.return_value = False
    app.run_record.is_auction_coin_claimed_today = True
    app._init_network()
    app.screenshot = Mock()  # type: ignore[method-assign]
    app.round_by_find_area = Mock(return_value=Mock(is_success=False))  # type: ignore[method-assign]
    monkeypatch.setattr(bagel_app, 'release_flow_inputs', Mock())
    monkeypatch.setattr(bagel_app.screenshot, 'save_screenshot', Mock(return_value=None))
    monkeypatch.setattr(app, '_cooldown_after_reset', Mock(return_value=True))
    return app


def test_app_enter_out_of_raid_retry_ledger_limit_and_clear_on_success(monkeypatch: pytest.MonkeyPatch) -> None:
    """①②③ 失败计入 consecutive_failures、经白名单复位重入，不污染账本，达上限停机，正常局结算后清零。"""
    app = _make_app(monkeypatch, max_failures=2)
    recorded_routes: list[object] = []
    monkeypatch.setattr(app._route_recorder, 'append', recorded_routes.append)

    class _FailEnter:
        auction_coin_claimed = False
        card_stock = None
        last_screenshot = np.zeros((2, 2, 3), dtype=np.uint8)
        last_screenshot_time = 1.0

        def execute(self) -> OperationResult:
            return OperationResult(False, '执行超时')

        def out_of_raid_retry_failure(self, _res: OperationResult) -> BagelOutOfRaidRetryableFailure:
            return BagelOutOfRaidRetryableFailure('选图备战', '选择地图超时', allow_normal_world=False)

    reset_mock = Mock()
    reset_mock.return_value.last_screenshot = None
    reset_mock.return_value.execute.return_value = OperationResult(True, BagelBackToHome.STATUS_AT_HOME)
    monkeypatch.setattr(bagel_app, 'BagelEnter', lambda *args, **kwargs: _FailEnter())
    monkeypatch.setattr(bagel_app, 'BagelBackToHome', reset_mock)

    # 第 1 次局外失败：计 1/2，路由到「局外失败复位重开」，账本零污染且不重置 initial_clear_pending
    app._current_node = app._node_map['零携带入场']
    res1 = app.enter()
    assert res1.is_success and res1.status == app.STATUS_OUT_OF_RAID_RESET
    assert app._get_next_node(res1).cn == '局外失败复位重开'
    assert app.consecutive_failures == 1
    assert app.initial_clear_pending is False
    assert app.attempts == 0 and app.success_rounds == 0 and app.defeat_rounds == 0
    assert app._stats.current is None and app._stats.finished_rounds == 0
    assert recorded_routes == []
    assert app.failure_history[-1]['route'] is None and app.failure_history[-1]['stage'] == '选图备战'

    # 执行复位节点 -> 成功回到贝果主页面 -> 路由回「零携带入场」
    app._current_node = app._node_map['局外失败复位重开']
    reset_res = app.reset_after_out_of_raid_failure()
    assert reset_res.is_success and reset_res.status == app.STATUS_OUT_OF_RAID_RETRY_ENTER
    assert app._get_next_node(reset_res).cn == '零携带入场'
    reset_mock.assert_called_once_with(app.ctx, allow_normal_world=False, allow_shop_dialog=False)

    # 后续正常局结算通过后，consecutive_failures 按原逻辑清零
    settle_op = Mock()
    settle_op.return_value.starting = False
    settle_op.return_value.saw_auction_notice = False
    settle_op.return_value.pre_deposit_screenshot = None
    settle_op.return_value.execute.return_value = OperationResult(True, BagelDeposit.STATUS_DONE, data={})
    monkeypatch.setattr(bagel_app, 'BagelSettleWarehouse', settle_op)
    app._stats.start_round(1)
    assert app.settle().is_success
    assert app.consecutive_failures == 0
    assert app.success_rounds == 1

    # 连续失败达到上限（且存在上一局 failure_retry_pending）-> 立即停机不白跑复位，且合并汇报上一局原因
    reset_mock.reset_mock()
    app.consecutive_failures = 1
    app.failure_retry_pending = True
    app.failure_reason = '贝果局内流程失败：卡位'
    res_limit = app.enter()
    assert res_limit.is_fail
    assert '连续失败 2 次，达到上限 2' in res_limit.status
    assert '贝果局内流程失败：卡位' in res_limit.status
    assert '选择地图超时' in res_limit.status
    reset_mock.assert_not_called()


def test_app_buy_card_pre_submit_reset_and_post_submit_forbid(monkeypatch: pytest.MonkeyPatch) -> None:
    """④ 首笔提交前失败走白名单复位并保留 _stock_known 重试买卡；已提交或有 _buy_pending 严禁复位。"""
    app = _make_app(monkeypatch, max_failures=3, keycard=True)
    app._room_names = {'r1': '房间一'}
    app._spawn_rooms = {'s1': ['r1']}
    app._spawn_names = {'s1': '出生点一'}
    app._stock_known = True
    app._card_stocks = {'r1': 0}
    app._warehouse_capacity = (200, 280)

    class _PreSubmitFailBuy:
        submitted: list[tuple[str, int]] = []
        last_screenshot = np.zeros((2, 2, 3), dtype=np.uint8)
        last_screenshot_time = 2.0

        def execute(self) -> OperationResult:
            return OperationResult(False, '未能呼出门禁卡兑换确认弹窗')

        def out_of_raid_retry_failure(self, _res: OperationResult) -> BagelOutOfRaidRetryableFailure:
            return BagelOutOfRaidRetryableFailure(
                '自动买卡提交前', '未能呼出门禁卡兑换确认弹窗',
                allow_normal_world=False, allow_shop_dialog=True,
            )

    reset_mock = Mock()
    reset_mock.return_value.last_screenshot = None
    reset_mock.return_value.execute.return_value = OperationResult(True, BagelBackToHome.STATUS_AT_HOME)
    monkeypatch.setattr(bagel_app, 'BagelBuyKeycard', lambda *args, **kwargs: _PreSubmitFailBuy())
    monkeypatch.setattr(bagel_app, 'BagelBackToHome', reset_mock)

    app._current_node = app._node_map['自动购买房卡']
    res = app.auto_buy_cards()
    assert res.is_success and res.status == app.STATUS_OUT_OF_RAID_RESET
    assert app._get_next_node(res).cn == '局外失败复位重开'
    assert app.consecutive_failures == 1
    assert app._stock_known is True and app._buy_pending == {}

    app._current_node = app._node_map['局外失败复位重开']
    retry_res = app.reset_after_out_of_raid_failure()
    assert retry_res.is_success and retry_res.status == app.STATUS_OUT_OF_RAID_RETRY_BUY
    assert app._get_next_node(retry_res).cn == '自动购买房卡'
    reset_mock.assert_called_once_with(app.ctx, allow_normal_world=False, allow_shop_dialog=True)

    # 反例：已有 submitted 时严禁复位，立即停机并保留 _buy_pending
    class _PostSubmitFailBuy:
        submitted = [('房间一', 3)]
        last_screenshot = None

        def execute(self) -> OperationResult:
            return OperationResult(False, '结果不明')

        def out_of_raid_retry_failure(self, _res: OperationResult) -> BagelOutOfRaidRetryableFailure:
            return BagelOutOfRaidRetryableFailure('自动买卡提交前', '不应被采用')

    reset_mock.reset_mock()
    monkeypatch.setattr(bagel_app, 'BagelBuyKeycard', lambda *args, **kwargs: _PostSubmitFailBuy())
    fail_res = app.auto_buy_cards()
    assert fail_res.is_fail and '到账张数未能核实' in fail_res.status
    assert 'r1' in app._buy_pending
    assert app.consecutive_failures == 1  # 未增加复位计数
    reset_mock.assert_not_called()


def test_app_reset_failure_and_deadline_stop_immediately(monkeypatch: pytest.MonkeyPatch) -> None:
    """复位失败时立刻停机保现场；到期时直接进入结束时间到，不白跑复位。"""
    app = _make_app(monkeypatch, max_failures=3)

    class _FailEnter:
        auction_coin_claimed = False
        card_stock = None
        last_screenshot = np.zeros((2, 2, 3), dtype=np.uint8)
        last_screenshot_time = 1.0

        def execute(self) -> OperationResult:
            return OperationResult(False, '执行超时')

        def out_of_raid_retry_failure(self, _res: OperationResult) -> BagelOutOfRaidRetryableFailure:
            return BagelOutOfRaidRetryableFailure('快捷手册入口', '未找到迷宫诡域', allow_normal_world=True)

    monkeypatch.setattr(bagel_app, 'BagelEnter', lambda *args, **kwargs: _FailEnter())
    reset_fail = Mock()
    reset_fail.return_value.last_screenshot = None
    reset_fail.return_value.execute.return_value = OperationResult(False, '当前画面不在已知局外页面白名单内')
    monkeypatch.setattr(bagel_app, 'BagelBackToHome', reset_fail)

    assert app.enter().status == app.STATUS_OUT_OF_RAID_RESET
    stopped = app.reset_after_out_of_raid_failure()
    assert stopped.is_fail and '未找到迷宫诡域' in stopped.status and '复位失败' in stopped.status

    # 到期后不再执行复位
    reset_fail.reset_mock()
    monkeypatch.setattr(app, '_time_limit_reason', lambda: '已到 08:00')
    app._current_node = app._node_map['零携带入场']
    due = app.enter()
    assert due.is_success and due.status == app.STATUS_TIME_LIMIT
    assert app._get_next_node(due).cn == '结束时间到'
    reset_fail.assert_not_called()


def test_app_enter_forbids_reset_on_non_retryable_or_buy_pending_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    """非零携带、入场加载超时、买后核账不符、程序异常等均直接停机不复位。"""
    app = _make_app(monkeypatch, max_failures=5, keycard=True)
    app._room_names = {'r1': '房间一'}
    app._buy_pending = {'r1': (0, 3)}
    reset_mock = Mock()
    monkeypatch.setattr(bagel_app, 'BagelBackToHome', reset_mock)

    class _PendingMismatchEnter:
        auction_coin_claimed = False
        card_stock = None
        last_screenshot = None

        def execute(self) -> OperationResult:
            return OperationResult(False, '到账张数未能核实')

        def out_of_raid_retry_failure(self, _res: OperationResult) -> BagelOutOfRaidRetryableFailure:
            return BagelOutOfRaidRetryableFailure('入场前查卡包', '不应被采用')

    monkeypatch.setattr(bagel_app, 'BagelEnter', lambda *args, **kwargs: _PendingMismatchEnter())
    res = app.enter()
    assert res.is_fail and '到账张数未能核实' in res.status
    assert 'r1' in app._buy_pending
    assert app.consecutive_failures == 0
    reset_mock.assert_not_called()


def test_back_to_home_pause_stop_and_buy_world_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """复位过程中人工停止立刻零点击退出；买卡提交前复位若落到大世界则回入场重查库存。"""
    h = _BackHomeHarness(monkeypatch, allow_normal_world=True)
    h.op.ctx.run_context.is_context_stop = True
    stopped = h.step(_MAP_PAGE)
    assert stopped.is_fail and stopped.status == '人工结束'
    assert h.total_clicks == 0

    h2 = _BackHomeHarness(monkeypatch, allow_normal_world=True)
    h2.op.last_screenshot_time = 1.0
    h2.op.handle_pause()
    h2.op.ctx.run_context.is_context_pause = True
    h2.op.ctx.run_context.is_context_running = False
    assert h2.step(_MAP_PAGE, delta=0.5, stale=True).result == OperationRoundResultEnum.WAIT
    assert h2.total_clicks == 0
    h2.op.ctx.run_context.is_context_pause = False
    h2.op.ctx.run_context.is_context_running = True
    h2.op.handle_resume()
    assert h2.step(_MAP_PAGE, delta=0.5, stale=True).result == OperationRoundResultEnum.WAIT
    assert h2.total_clicks == 0
    assert h2.step(_MAIN_PAGE, delta=0.5).is_success

    app = _make_app(monkeypatch, max_failures=3, keycard=True)
    app._room_names = {'r1': '房间一'}
    app._spawn_rooms = {'s1': ['r1']}
    app._stock_known = True
    app._card_stocks = {'r1': 0}
    app._warehouse_capacity = (200, 280)

    class _PrepNavFailBuy:
        submitted: list[tuple[str, int]] = []
        last_screenshot = None

        def execute(self) -> OperationResult:
            return OperationResult(False, '大世界进入主页面失败')

        def out_of_raid_retry_failure(self, _res: OperationResult) -> BagelOutOfRaidRetryableFailure:
            return BagelOutOfRaidRetryableFailure(
                '自动买卡提交前', '大世界进入主页面失败',
                allow_normal_world=True, allow_shop_dialog=False,
            )

    reset_world = Mock()
    reset_world.return_value.last_screenshot = None
    reset_world.return_value.execute.return_value = OperationResult(True, BagelBackToHome.STATUS_AT_WORLD)
    monkeypatch.setattr(bagel_app, 'BagelBuyKeycard', lambda *args, **kwargs: _PrepNavFailBuy())
    monkeypatch.setattr(bagel_app, 'BagelBackToHome', reset_world)

    app._current_node = app._node_map['自动购买房卡']
    assert app.auto_buy_cards().status == app.STATUS_OUT_OF_RAID_RESET
    app._current_node = app._node_map['局外失败复位重开']
    retry_enter = app.reset_after_out_of_raid_failure()
    assert retry_enter.status == app.STATUS_OUT_OF_RAID_RETRY_ENTER
    assert app._stock_known is False
    assert app._get_next_node(retry_enter).cn == '零携带入场'


@pytest.mark.parametrize(('label', 'areas'), [
    ('放入仓库+取消选择+确认出售', {('贝果-仓库', '放入仓库'), ('贝果-仓库', '取消选择'), ('贝果-仓库', '确认出售')}),
    ('放入仓库+批量选择', {('贝果-仓库', '放入仓库'), ('贝果-仓库', '批量选择')}),
    ('仅放入仓库无返回控件正向证据', {('贝果-仓库', '放入仓库')}),
    ('普通仓库缺菜单返回', {('贝果-仓库', '放入仓库'), ('贝果-仓库', '批量出售')}),
    ('选图+备战冲突', _MAP_PAGE | _PREPARE_PAGE),
    ('主页面双标记+商店冲突', _MAIN_PAGE | _SHOP_PAGE),
    ('孤立通用确认', {('贝果-商店', '确认购买')}),
    ('商店叠通用确认', _SHOP_PAGE | {('贝果-商店', '确认购买')}),
    ('兑换标题缺商店', {('贝果-商店', '兑换确认')}),
    ('选图缺菜单返回（遮罩覆盖）', {('贝果-选图', '前往备战')}),
    ('备战缺菜单返回（遮罩覆盖）', {('贝果-备战', '预设组合')}),
    ('弹窗遮罩叠加底页-入场确认', _PREPARE_PAGE | {('贝果-入场确认', '确认')}),
    ('弹窗遮罩叠加底页-退出确认', _MAP_PAGE | {('贝果-退出确认', '提示')}),
    ('弹窗遮罩叠加底页-撤离奖励', _WAREHOUSE_PAGE | {('贝果-仓库', '撤离奖励标题')}),
    ('弹窗遮罩叠加底页-登出确认', _MAIN_PAGE | {('菜单', '更多登出确认')}),
    ('弹窗遮罩叠加底页-传送确认', _WORLD_PAGE | {('快捷手册', '传送确认')}),
])
def test_back_to_home_rejects_conflicting_or_masked_screens_with_zero_clicks(
    monkeypatch: pytest.MonkeyPatch, label: str, areas: set[tuple[str, str]],
) -> None:
    """P0-1 反例：冲突底图、出售底栏残余按钮、缺返回控件、弹窗遮罩叠底页均 0 点击停机且绝不报成功。"""
    h = _BackHomeHarness(monkeypatch, allow_normal_world=True, allow_shop_dialog=True)
    res = h.step(areas)
    assert res.is_fail and not res.is_success, label
    assert h.total_clicks == 0, label


@pytest.mark.parametrize(('missing', 'background'), [
    (('贝果-卡包', '标题'), _WAREHOUSE_PAGE),
    (('贝果-商店', '标题'), _MAIN_PAGE),
    (('贝果-商店', '常驻商店'), _MAIN_PAGE),
    (('贝果-商店', '兑换确认'), _SHOP_PAGE),
    (('贝果-商店', '确认购买'), _SHOP_PAGE),
])
def test_back_to_home_requires_foreground_areas_even_when_closing_forbidden(monkeypatch, missing, background):
    harness = _BackHomeHarness(monkeypatch, allow_normal_world=False, allow_shop_dialog=False)
    harness.op.ctx.screen_loader.get_area.side_effect = lambda *area: None if area == missing else Mock()
    result = harness.step(background)
    assert result.is_fail and '/'.join(missing) in result.status
    assert harness.total_clicks == 0


def test_back_to_home_unknown_screen_after_click_stops_immediately(monkeypatch: pytest.MonkeyPatch) -> None:
    """P0-1 反例：选图→未知→备战，点击后遇到未知画面立刻 0 点击停机，绝不盲等 2.5s 继续点备战。"""
    h = _BackHomeHarness(monkeypatch, allow_normal_world=False, allow_shop_dialog=False)
    assert h.step(_MAP_PAGE, delta=0.5).result == OperationRoundResultEnum.WAIT
    assert h.total_clicks == 1
    unknown_res = h.step(set(), delta=0.5)
    assert unknown_res.is_fail and not unknown_res.is_success
    assert h.total_clicks == 1


def test_back_to_home_missing_critical_area_and_real_warehouse_sale_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P0-1 反例：关键区域配置缺失立即 0 点击停机；warehouse_sale_state 检出取消选择/确认出售/批量选择。"""
    from one_dragon.base.screen import screen_utils

    from bagel.vision.screen import warehouse_sale_state

    h = _BackHomeHarness(monkeypatch, allow_normal_world=False, allow_shop_dialog=False)
    h.op.ctx.screen_loader.get_area.side_effect = (
        lambda s, a: None if (s, a) == ('贝果-仓库', '返回研究站') else Mock()
    )
    res = h.step(_WAREHOUSE_PAGE)
    assert res.is_fail and '缺少关键画面区域' in res.status
    assert h.total_clicks == 0

    for area in ('取消选择', '确认出售', '批量选择'):
        monkeypatch.setattr(
            screen_utils, 'find_area',
            lambda _ctx, _screen, _s, name, target=area: (
                screen_utils.FindAreaResultEnum.TRUE if name == target else screen_utils.FindAreaResultEnum.FALSE
            ),
        )
        assert warehouse_sale_state(Mock(), np.zeros((2, 2, 3), dtype=np.uint8)) == area


def test_out_of_raid_retry_classifier_is_fail_closed_for_unknown_errors() -> None:
    """P0-5 反例：未知或非白名单失败状态默认不触发局外复位（fail-closed）。"""
    ctx = Mock()
    ctx.run_context.is_context_stop = False

    buy = BagelBuyKeycard(ctx, [('房间一', 1)])
    buy._init_network()
    buy._current_node = buy._node_map['准备前往商店']
    assert buy.out_of_raid_retry_failure(OperationResult(False, '未知内部错误')) is None
    assert buy.out_of_raid_retry_failure(OperationResult(False, '大世界进入主页面失败')) is None
    assert buy.out_of_raid_retry_failure(OperationResult(False, '')) is None
    assert buy.out_of_raid_retry_failure(OperationResult(False, '快捷手册未找到迷宫诡域，停止并保留现场')) is not None

    chk = BagelCheckKeycard(ctx, '城郊幻境', (('r1', '房间一'),), from_prepare=True)
    chk._init_network()
    chk._current_node = chk._node_map['打开卡包']
    assert chk.out_of_raid_retry_failure(OperationResult(False, '未知内部错误')) is None

    ent = enter.BagelEnter(ctx)
    ent._init_network()
    ent._current_node = ent._node_map['选择地图']
    assert ent.out_of_raid_retry_failure(OperationResult(False, '未知内部错误')) is None

    for operation, node, valid, invalid in (
        (buy, '查找并选择房卡', '在商店门卡专柜中未找到门禁卡「房间一」', '任意内部错误：未找到门禁卡'),
        (buy, '兑换确认弹窗', '「房间一」核对兑换数量超时，请核对弹窗', '任意内部错误：核对兑换数量超时'),
        (chk, '读取房卡张数', '无法确认已选中「城郊幻境」卡包页签', '无法确认已选中「任意内部错误」'),
        (chk, '核对后返回备战', '卡包「城郊幻境」页里没读到「房间一」的持有张数', '任意内部错误：页里没读到「房间一」'),
        (ent, '选择地图', f'未找到 {ent.map_name}', '未找到 任意内部错误'),
        (ent, '选择难度', f'点击失败 {ent.difficulty}', '点击失败 任意内部错误'),
    ):
        operation._current_node = operation._node_map[node]
        assert operation.out_of_raid_retry_failure(OperationResult(False, valid)) is not None
        assert operation.out_of_raid_retry_failure(OperationResult(False, invalid)) is None
        assert operation.out_of_raid_retry_failure(OperationResult(False, valid + '：任意内部错误')) is None


@pytest.mark.parametrize('missing', ['TAB列表', '分类列表'])
def test_compendium_missing_navigation_area_fails_without_reset(monkeypatch, missing):
    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.screen_loader.get_area.side_effect = lambda screen, name: None if name == missing else Mock()
    ctx.ocr_service.get_ocr_result_list.return_value = [Mock(data='目标'), Mock(data='作战', center=Mock(x=1330, y=178))]
    handbook = BagelOpenCompendium(ctx)
    monkeypatch.setattr(handbook, '_has', lambda *_: False)
    monkeypatch.setattr(BagelOpenCompendium, 'operation_usage_time', property(lambda _: 25.0))
    failed = handbook.open_combat()
    assert failed.is_fail and failed.status == f'区域未配置 {missing}'
    ctx.controller.click.assert_not_called()
    for parent, node in (
        (BagelBuyKeycard(ctx, [('房间一', 1)]), '准备前往商店'),
        (enter.BagelEnter(ctx), '从快捷手册进入贝果'),
    ):
        parent._init_network()
        parent._current_node = parent._node_map[node]
        assert parent.out_of_raid_retry_failure(OperationResult(False, failed.status)) is None


@pytest.mark.parametrize('missing', ['标题', '常驻商店'])
@pytest.mark.parametrize(('node', 'method'), [('打开商店', 'open_shop'), ('准备前往商店', 'prepare_navigation')])
def test_shop_missing_navigation_area_never_falls_back_to_coordinates(monkeypatch, missing, node, method):
    ctx = Mock()
    ctx.run_context.is_context_stop = False
    ctx.screen_loader.get_area.side_effect = lambda screen, name: None if (screen, name) == ('贝果-商店', missing) else Mock()
    buy = BagelBuyKeycard(ctx, [('房间一', 1)])
    buy._init_network()
    buy._current_node = buy._node_map[node]
    monkeypatch.setattr(buy, 'round_by_find_area', lambda *args: buy.round_retry('未找到 ' + args[-1]))
    click = Mock(return_value=buy.round_retry('未找到 商店'))
    monkeypatch.setattr(buy, 'round_by_find_and_click_area', click)
    result = getattr(buy, method)()
    assert result.is_fail and result.status == f'区域未配置 {missing}'
    assert buy.out_of_raid_retry_failure(OperationResult(False, result.status)) is None
    click.assert_not_called()
    ctx.controller.click.assert_not_called()
