"""拉力模式：配置校验、设置页三卡与分图策略表联动、置灰规则、同点优先跑刀、卡包切图与统计汇总。"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.utils import os_utils

from bagel import app as bagel_app
from bagel.config import BagelCleanStep, BagelConfig
from bagel.defs import (
    DEFAULT_RALLY_MAP_MODES,
    DIFFICULTY_HAZARD,
    MAP_BLACKWATER,
    MAP_JANUS,
    MAP_OUTSKIRTS,
    MAP_RALLY,
    MODE_RALLY,
    RALLY_ACTION_KEYCARD,
    RALLY_ACTION_RUN,
)
from bagel.operation.check_keycard import BagelCheckKeycard, KeycardStock
from bagel.operation.enter import BagelEnter
from bagel.route import route_stats
from bagel.route.route_model import (
    BagelKeycardRoom,
    BagelRoute,
    BagelRoutePoint,
    BagelSpawnPoint,
)
from bagel.route.route_stats import BagelRouteRecord
from bagel.route.route_store import BagelRouteStore
from bagel.route.route_walker import BagelRouteWalker

REPO_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture
def empty_work_dir(tmp_path: Path) -> Iterator[Path]:
    """配置文件写进临时工作目录，不碰本机配置。"""
    entry = str(REPO_DIR)
    if entry not in sys.path:
        sys.path.insert(0, entry)
    original = os_utils.get_work_dir()
    os_utils.set_work_dir(tmp_path)
    try:
        yield tmp_path
    finally:
        os_utils.set_work_dir(original)


def _open_settings(empty_work_dir: Path, config: BagelConfig):
    from PySide6.QtWidgets import QApplication

    from bagel.gui.setting_interface import BagelSettingInterface

    app = QApplication.instance() or QApplication(['bagel-test', '-platform', 'offscreen'])
    ctx = Mock()
    ctx.run_context.get_config.return_value = config
    ctx.get_plugin_data_dir.return_value = empty_work_dir / 'bagel'
    page = BagelSettingInterface(ctx)
    page.on_interface_shown()
    app.processEvents()
    app.processEvents()
    return app, page, ctx


def _dummy_route(route_id: str, spawn_id: str, name: str) -> BagelRoute:
    return BagelRoute(
        route_id=route_id,
        name=name,
        spawn_id=spawn_id,
        points=[
            BagelRoutePoint(x=10.0, y=10.0, layer=f'{MAP_OUTSKIRTS}/0', kind='beacon'),
            BagelRoutePoint(x=20.0, y=20.0, layer=f'{MAP_OUTSKIRTS}/0', kind='box'),
        ],
    )


def test_rally_config_defaults_validation_and_keycard_protection(empty_work_dir: Path) -> None:
    """拉力模式默认分图策略、同时开启跑刀与开房卡、固定高危、门禁卡保护与校验拦截。"""
    config = BagelConfig(0, 'rally_cfg')
    config.mode = MODE_RALLY
    assert config.is_rally is True
    assert config.is_keycard is False
    assert config.entry_map_name == MAP_RALLY
    assert config.run_difficulty == DIFFICULTY_HAZARD
    assert config.rally_map_modes == DEFAULT_RALLY_MAP_MODES
    assert config.rally_run_maps == (MAP_JANUS, MAP_OUTSKIRTS, MAP_BLACKWATER)
    assert config.rally_keycard_maps == (MAP_OUTSKIRTS,)
    assert config.uses_keycard is True

    # 未选房间时拦截
    with pytest.raises(ValueError, match='还没有选择房间'):
        config.validate()

    # 同一张图同时开启跑刀与开房卡，自定义出售保护门禁卡
    config.rally_map_modes = {
        MAP_JANUS: (RALLY_ACTION_RUN,),
        MAP_OUTSKIRTS: (RALLY_ACTION_RUN, RALLY_ACTION_KEYCARD),
        MAP_BLACKWATER: (),
    }
    config.keycard_rooms = ['bunless_storage_2f']
    config.clean_mode = 'custom'
    config.clean_steps = [
        BagelCleanStep(('门禁卡',), ('S', 'Z')),
        BagelCleanStep(('其他', '门禁卡'), ('C',)),
    ]
    assert config.keycard_skipped_steps() == [1]
    assert config.clean_filter_groups() == (('筛选-其他', '筛选-C'),)
    assert config.active_sell_items == {'材料': ('C',), '蓝图': ('C',)}
    config.validate()

    # 拉力只开跑刀时不再视为用到开房卡，不要求选房间且不跳过门禁卡出售步骤
    config.rally_map_modes = {
        MAP_JANUS: (RALLY_ACTION_RUN,),
        MAP_OUTSKIRTS: (),
        MAP_BLACKWATER: (RALLY_ACTION_RUN,),
    }
    config.keycard_rooms = []
    assert config.uses_keycard is False
    assert config.keycard_skipped_steps() == []
    assert config.active_sell_items == {'门禁卡': ('S', 'Z'), '材料': ('C',), '蓝图': ('C',)}
    config.validate()

    # 三张图全部跳过时拦截
    config.rally_map_modes = {MAP_JANUS: (), MAP_OUTSKIRTS: (), MAP_BLACKWATER: ()}
    with pytest.raises(ValueError, match='至少要为一张地图开启'):
        config.validate()

    # 非法策略值拒绝保存
    with pytest.raises(ValueError, match='策略只能包含'):
        config.rally_map_modes = {MAP_JANUS: ('invalid',)}


def test_rally_settings_ui_matrix_graying_and_multi_select(empty_work_dir: Path) -> None:
    """设置页四张调查入口卡按选图顺序排列；切入拉力隐藏单图搜刮方式与难度、按路线编辑器置灰并支持双开。"""
    from bagel.defs import SELECT_PAGE_MAPS

    config = BagelConfig(0, 'rally_ui')
    _app, page, ctx = _open_settings(empty_work_dir, config)

    assert tuple(page.entry_cards) == SELECT_PAGE_MAPS
    assert page.rally_matrix.isHidden()
    assert not page.strategy_card.isHidden()
    assert not page.difficulty_card.isHidden()

    # 切到拉力调查模式：隐藏单图搜刮方式与难度行，显示分图策略表
    page._on_entry_changed(MAP_RALLY)
    assert not page.rally_matrix.isHidden()
    assert page.strategy_card.isHidden()
    assert page.difficulty_card.isHidden()
    assert not page.keycard_title.isHidden()

    assert page.rally_matrix.button(MAP_JANUS, RALLY_ACTION_RUN).isEnabled()
    assert not page.rally_matrix.button(MAP_JANUS, RALLY_ACTION_KEYCARD).isEnabled()
    run_btn = page.rally_matrix.button(MAP_OUTSKIRTS, RALLY_ACTION_RUN)
    keycard_btn = page.rally_matrix.button(MAP_OUTSKIRTS, RALLY_ACTION_KEYCARD)
    skip_btn = page.rally_matrix.button(MAP_OUTSKIRTS, page.rally_matrix.SKIP_KEY)
    assert run_btn.isEnabled() and run_btn.isChecked()
    assert keycard_btn.isEnabled() and keycard_btn.isChecked()
    assert page.rally_matrix.button(MAP_BLACKWATER, RALLY_ACTION_RUN).isEnabled()
    assert not page.rally_matrix.button(MAP_BLACKWATER, RALLY_ACTION_KEYCARD).isEnabled()

    store = BagelRouteStore(ctx)
    beach = store.load_catalog().active_ref('suburb_rally_south')
    assert beach is not None
    store.set_active_route('suburb_rally_south', None)
    page._refresh_target()
    assert not run_btn.isEnabled() and not run_btn.isChecked()
    assert config.rally_map_modes[MAP_OUTSKIRTS] == (RALLY_ACTION_KEYCARD,)

    # 点击城郊「跳过」后，三图均无开房卡 -> 开房卡分组自动隐藏
    skip_btn.click()
    assert config.rally_map_modes[MAP_OUTSKIRTS] == ()
    assert page.keycard_title.isHidden()
    assert skip_btn.isChecked()

    store.set_active_route('suburb_rally_south', beach)
    page._refresh_target()
    assert run_btn.isEnabled() and skip_btn.isChecked()
    assert keycard_btn.isEnabled()

    run_btn.click()
    keycard_btn.click()
    assert config.rally_map_modes[MAP_OUTSKIRTS] == (RALLY_ACTION_RUN, RALLY_ACTION_KEYCARD)
    assert run_btn.isChecked() and keycard_btn.isChecked() and not skip_btn.isChecked()
    assert not page.keycard_title.isHidden()

    # 依次取消两项后自动回落跳过
    run_btn.click()
    assert config.rally_map_modes[MAP_OUTSKIRTS] == (RALLY_ACTION_KEYCARD,)
    keycard_btn.click()
    assert config.rally_map_modes[MAP_OUTSKIRTS] == ()
    assert skip_btn.isChecked()


def test_rally_room_groups_keep_one_selection_per_map(empty_work_dir: Path) -> None:
    """多图按策略表顺序分组，每组独立换选；退回单图时只保留该图的房间。"""
    from qfluentwidgets import StrongBodyLabel

    config = BagelConfig(0, 'rally_room_groups')
    config.mode = MODE_RALLY
    config.keycard_rooms = ['bunless_storage_2f']
    _app, page, _ctx = _open_settings(empty_work_dir, config)
    # 交错排列两张地图的房间，确保分组不依赖房间清单的排列顺序。
    page._rooms.insert(1, BagelKeycardRoom('a', '房间甲', f'{MAP_JANUS}/0', 1, 1, 1))
    page._rooms.append(BagelKeycardRoom('b', '房间乙', f'{MAP_JANUS}/0', 2, 2, 1))
    config.rally_map_modes = {MAP_JANUS: (RALLY_ACTION_KEYCARD,), MAP_OUTSKIRTS: (RALLY_ACTION_KEYCARD,)}
    page._fill_room_list()
    rooms = page.room_list

    def headings() -> list[str]:
        widgets = (rooms.layout().itemAt(i).widget() for i in range(rooms.layout().count()))
        return [widget.text() for widget in widgets if isinstance(widget, StrongBodyLabel)]

    assert headings() == [MAP_JANUS, MAP_OUTSKIRTS]
    assert rooms._boxes['a'].text() == '房间甲'
    assert rooms.selected() == ['a', 'bunless_storage_2f']
    rooms.set_checked('b', True)
    rooms.set_checked('bunless_storage_2f', False)
    rooms.set_checked('a', False)
    rooms.set_checked('b', False)
    assert rooms.selected() == config.keycard_rooms == ['b', 'bunless_storage_2f']

    page._on_rally_modes_changed({MAP_OUTSKIRTS: (RALLY_ACTION_KEYCARD,)})
    assert headings() == []
    assert 'b' not in rooms._boxes
    assert rooms.selected() == config.keycard_rooms == ['bunless_storage_2f']


def test_rally_settings_preserve_modes_on_route_read_error(empty_work_dir: Path) -> None:
    """路线暂时无法读取时，刷新设置页不能把已保存的分图策略改成跳过。"""
    config = BagelConfig(0, 'rally_read_error')
    config.mode = MODE_RALLY
    config.rally_map_modes = {
        MAP_JANUS: (RALLY_ACTION_RUN,),
        MAP_OUTSKIRTS: (RALLY_ACTION_KEYCARD,),
        MAP_BLACKWATER: (),
    }
    saved = config.rally_map_modes
    _app, page, _ctx = _open_settings(empty_work_dir, config)
    with patch.object(BagelRouteStore, 'load_catalog', side_effect=OSError('无法读取路线')):
        page._refresh_target()
        assert config.rally_map_modes == saved
        assert BagelConfig(0, 'rally_read_error').rally_map_modes == saved
        assert page.rally_matrix.isHidden()
        assert any(level == 'error' and '无法读取路线' in message for level, message in page._rally_check())

    page._refresh_target()
    assert not page.rally_matrix.isHidden()
    assert page.rally_matrix.button(MAP_JANUS, RALLY_ACTION_RUN).isChecked()
    assert page.rally_matrix.button(MAP_OUTSKIRTS, RALLY_ACTION_KEYCARD).isChecked()
    assert page.rally_matrix.button(MAP_BLACKWATER, page.rally_matrix.SKIP_KEY).isChecked()
    assert page._rally_check()[0][0] == 'ok'


def test_walker_rally_candidates_and_run_over_keycard_priority() -> None:
    """拉力执行器纳入 rally_only 出生点；同出生点同时开跑刀与开房卡时优先跑刀，跳过地图退出重开。"""
    spawn_both = BagelSpawnPoint('sp_both', '双路线点', f'{MAP_OUTSKIRTS}/0', 10.0, 10.0, 30.0)
    spawn_kc_only = BagelSpawnPoint('sp_kc', '仅开卡点', f'{MAP_OUTSKIRTS}/0', 20.0, 20.0, 30.0)
    spawn_rally_only = BagelSpawnPoint('sp_rally', '绮梦沙滩', f'{MAP_OUTSKIRTS}/0', 30.0, 30.0, 30.0, rally_only=True)
    spawn_skip = BagelSpawnPoint('sp_skip', '黑水跳过点', f'{MAP_BLACKWATER}/0', 40.0, 40.0, 30.0)

    run_route = _dummy_route('r_run', 'sp_both', '跑刀路线')
    kc_route = _dummy_route('r_kc', 'sp_kc', '开房卡路线')

    walker = BagelRouteWalker.__new__(BagelRouteWalker)
    walker.spawns = [spawn_both, spawn_kc_only, spawn_rally_only, spawn_skip]
    walker.trial_route = None
    walker.difficulty = DIFFICULTY_HAZARD
    walker.rally = False
    assert [s.spawn_id for s in walker.spawn_candidates()] == ['sp_both', 'sp_kc', 'sp_skip']
    walker.rally = True
    assert [s.spawn_id for s in walker.spawn_candidates()] == ['sp_both', 'sp_kc', 'sp_rally', 'sp_skip']

    walker.rally_map_modes = {
        MAP_JANUS: (),
        MAP_OUTSKIRTS: (RALLY_ACTION_RUN, RALLY_ACTION_KEYCARD),
        MAP_BLACKWATER: (),
    }
    walker.keycard_rooms = ('room_a',)
    walker.keycard_room_id = None
    walker.store = Mock()
    walker.store.active_route.side_effect = lambda sid: run_route if sid == 'sp_both' else None
    walker.store.pick_keycard_route.side_effect = (
        lambda sid, rooms: ('room_a', kc_route) if sid in ('sp_both', 'sp_kc') else None
    )
    walker.round_fail = Mock(side_effect=lambda status, data=None: ('fail', status, data))

    # 1. 同出生点同时有跑刀与开房卡 -> 优先跑刀，不调用开房卡
    picked_both = walker._pick_rally_route(spawn_both)
    assert picked_both is run_route
    assert walker.keycard_room_id is None

    # 2. 只有开房卡入口段的出生点 -> 使用开房卡路线
    picked_kc = walker._pick_rally_route(spawn_kc_only)
    assert picked_kc is kc_route
    assert walker.keycard_room_id == 'room_a'

    # 3. 该图启用了策略但出生点无可用路线 -> STATUS_ANCHOR_MISS
    assert walker._pick_rally_route(spawn_rally_only) == ('fail', BagelRouteWalker.STATUS_ANCHOR_MISS, None)

    # 4. 地图设为跳过 -> STATUS_ANCHOR_MISS
    assert walker._pick_rally_route(spawn_skip) == ('fail', BagelRouteWalker.STATUS_ANCHOR_MISS, None)


def test_app_rally_ready_cards_out_and_multimap_locator(empty_work_dir: Path) -> None:
    """拉力启动检查剥离跑刀优先出生点的房卡依赖；卡用完时有跑刀继续跑、无跑刀结束；三图加载全量底图。"""
    ctx = Mock()
    ctx.get_plugin_data_dir.return_value = empty_work_dir / 'bagel'
    config = BagelConfig(0, 'rally_app')
    config.mode = MODE_RALLY
    store = BagelRouteStore(ctx)
    catalog = store.load_catalog()
    room = catalog.rooms[0]
    config.keycard_rooms = [room.room_id]

    # 为与该房间共用入口段的出生点添加一条跑刀路线，验证启动检查将其从房卡依赖剔除
    shared_spawn = next(
        spawn for spawn in catalog.spawns
        if spawn.map_id == room.map_id
        and catalog.keycard_selection(room.room_id).entries.get(spawn.spawn_id) is not None
    )
    store.create_custom_route('共享点跑刀', shared_spawn.spawn_id, activate=True)
    config.rally_map_modes = {
        MAP_JANUS: (RALLY_ACTION_RUN,),
        MAP_OUTSKIRTS: (RALLY_ACTION_RUN, RALLY_ACTION_KEYCARD),
        MAP_BLACKWATER: (),
    }

    app = bagel_app.BagelApp(ctx, config, Mock())
    res = app.check_ready()
    assert res.is_success
    assert app._has_rally_run_routes is True
    assert app._room_maps == {room.room_id: room.map_id}
    assert shared_spawn.spawn_id not in app._spawn_rooms
    assert app._card_rooms_by_map() == [(room.map_id, ((room.room_id, room.name),))]

    # 门禁卡用完时：拉力还有跑刀路线 -> 继续入场而非停止
    app._card_stocks = {room.room_id: 0}
    app._stock_known = True
    assert app._card_decision() == (True, bagel_app.BagelApp.STATUS_CONTINUE)

    # 拉力无任何跑刀路线且卡用完 -> 结束任务
    app._has_rally_run_routes = False
    assert app._card_decision() == (True, bagel_app.BagelApp.STATUS_CARDS_OUT)

    # run_flow 在拉力模式下应传 map_id=None 加载三张地图的底图
    app._entry_map = MAP_RALLY
    app._map_layers = None
    fake_walker = Mock()
    fake_walker.execute.return_value = OperationResult(True, BagelRouteWalker.STATUS_DONE)
    fake_walker.ledger = None
    fake_walker.survey_value = 0
    fake_walker.spawn = None
    fake_walker.routes = []
    fake_walker.cursor = 0
    fake_walker.containers = []
    fake_walker.safe_capacity = None
    fake_walker.last_map_id = None
    fake_walker.card_swiped = False
    fake_walker.card_observed_count = None
    fake_walker.keycard_room_id = None
    fake_walker.pickup_presses = 0
    fake_walker.needs_backpack_organize = False
    fake_walker.last_screenshot = None
    with patch.object(bagel_app, 'collect_round_garbage'), \
            patch.object(bagel_app, 'load_map_locators', return_value=['all_layers']) as load_mock, \
            patch.object(bagel_app, 'BagelRouteWalker', return_value=fake_walker) as walker_cls:
        walker_cls.STATUS_DONE = BagelRouteWalker.STATUS_DONE
        out = app.run_flow()
    assert out.is_success
    load_mock.assert_called_once_with(map_id=None)
    assert walker_cls.call_args.kwargs['rally'] is True
    assert walker_cls.call_args.kwargs['rally_map_modes'] == config.rally_map_modes


def test_enter_check_stock_uses_real_map_tab_for_rally() -> None:
    """拉力模式选图入口为「拉力调查模式」，但核对卡包库存必须切到房间所属真实地图页签。"""
    enter = BagelEnter.__new__(BagelEnter)
    enter.ctx = Mock()
    enter.map_name = MAP_RALLY
    enter.card_rooms = (('r1', '房1'),)
    enter.card_rooms_by_map = ((MAP_OUTSKIRTS, (('r1', '房1'),)),)
    enter.card_reserve = 0
    enter.card_unavailable = frozenset()
    enter.card_need_groups = ()
    enter.card_buy_pending = {}
    enter.card_stock = None
    enter.stock_checked = False
    enter.screenshot = Mock()
    enter.round_success = Mock(return_value=('success', None))
    enter.round_fail = Mock(side_effect=lambda status, data=None: ('fail', status, data))

    stock = KeycardStock({'r1': 3}, (50, 200))
    fake_op = Mock()
    fake_op.execute.return_value = OperationResult(True, BagelCheckKeycard.STATUS_OK, data=stock)
    with patch('bagel.operation.enter.BagelCheckKeycard', return_value=fake_op) as check_cls:
        result = enter.check_stock()
    assert result == ('success', None)
    assert check_cls.call_args.args[1] == MAP_OUTSKIRTS
    assert enter.card_stock == stock


def test_route_stats_renders_rally_mode_and_rally_only_spawns(empty_work_dir: Path) -> None:
    """路线汇总表支持拉力模式显示名称，并包含 rally_only 出生点与跑刀/开房卡路线。"""
    ctx = Mock()
    ctx.get_plugin_data_dir.return_value = empty_work_dir / 'bagel'
    catalog = BagelRouteStore(ctx).load_catalog()
    rally_spawn = next(spawn for spawn in catalog.spawns if spawn.rally_only and spawn.map_id == MAP_OUTSKIRTS)
    record = BagelRouteRecord(
        ended_at='2026-12-12T10:00:00',
        instance=0,
        plugin_version='test',
        mode=MODE_RALLY,
        difficulty=DIFFICULTY_HAZARD,
        map_id=MAP_OUTSKIRTS,
        spawn_id=rally_spawn.spawn_id,
        route_source=None,
        route_id=None,
        route_name=None,
        route_version=None,
        room_id=None,
        card_used=False,
        outcome='unsupported',
        seconds=12.0,
        route_seconds=None,
        income=0,
        sold=0,
        safe_capacity=None,
        fail_status=None,
        fail_reason=None,
        fail_point=None,
        fail_kind=None,
    )
    lines = route_stats.report_lines([record], catalog)
    joined = '\n'.join(lines)
    assert f'{MAP_OUTSKIRTS} · 拉力模式 · {DIFFICULTY_HAZARD}' in joined
    assert rally_spawn.name in joined


@pytest.mark.parametrize('failed_maps', [(MAP_JANUS,), (MAP_OUTSKIRTS,), (MAP_JANUS, MAP_OUTSKIRTS)])
def test_rally_rechecks_incomplete_stock_before_buying_or_entering(
    empty_work_dir: Path, failed_maps: tuple[str, ...],
) -> None:
    """结算缺任一地图的库存时，先在备战重读，不能按旧库存补卡、结束或选房。"""
    config = BagelConfig(0, 'rally_stock_retry')
    config.mode = MODE_RALLY
    config.rally_map_modes = {MAP_JANUS: (RALLY_ACTION_KEYCARD,), MAP_OUTSKIRTS: (RALLY_ACTION_KEYCARD,)}
    config.keycard_rooms = ['a', 'b']
    config.max_success_rounds = 0
    app = bagel_app.BagelApp(Mock(), config, Mock())
    app._room_names = {'a': '房间甲', 'b': '房间乙'}
    app._room_maps = {'a': MAP_JANUS, 'b': MAP_OUTSKIRTS}
    app._spawn_rooms = {'x': ['a'], 'y': ['b']}
    app._round_room = 'a'
    app._stock_known = True
    app._card_stocks = {'a': 1, 'b': 0}
    app.screenshot = Mock()
    app.round_by_find_area = Mock(return_value=Mock(is_success=False))

    # 没有可用卡也属于有效读数，只有整页读取失败才缺少该页的房间。
    results = [
        OperationResult(False, '读取失败') if map_id in failed_maps else
        OperationResult(False, BagelCheckKeycard.STATUS_NONE_AVAILABLE, data=KeycardStock({room_id: 0}, (50, 200)))
        for room_id, map_id in app._room_maps.items()
    ]
    with patch.object(bagel_app, 'BagelCheckKeycard') as check:
        check.return_value.execute.side_effect = results
        app._read_card_stock()
    assert not app._stock_known
    assert app._card_stocks == {
        room_id: None if map_id in failed_maps else 0 for room_id, map_id in app._room_maps.items()
    }
    assert app._available_rooms() == []
    assert not app._cards_out()
    assert app.decide_success_rounds().status == app.STATUS_CONTINUE
    config.auto_buy_keycard = True
    assert app._purchase_orders() == []
    assert app.decide_success_rounds().status == app.STATUS_CONTINUE

    config.auto_buy_keycard = False
    with patch.object(bagel_app, 'BagelEnter') as enter:
        enter.return_value.card_stock = KeycardStock({'a': 0, 'b': 2}, (50, 200))
        enter.return_value.execute.return_value = OperationResult(True, '已入场')
        assert app.enter().is_success
        assert enter.call_args.kwargs['check_card_stock'] is True
    assert app._stock_known and app._available_rooms() == ['b']


def test_settle_reads_card_stock_only_for_keycard_route(empty_work_dir: Path) -> None:
    """结算后仅当本局实际执行了开房卡路线时才查卡包；跑刀局或未选定房卡路线失败时均不查。"""
    ctx = Mock()
    ctx.get_plugin_data_dir.return_value = empty_work_dir / 'bagel'
    config = BagelConfig(0, 'rally_stock_skip')
    config.mode = MODE_RALLY
    config.max_success_rounds = 0
    config.rally_map_modes = {
        MAP_JANUS: (RALLY_ACTION_RUN,),
        MAP_OUTSKIRTS: (RALLY_ACTION_KEYCARD,),
        MAP_BLACKWATER: (),
    }
    config.keycard_rooms = ['bunless_storage_2f']

    app = bagel_app.BagelApp(ctx, config, Mock())
    app._room_names = {'bunless_storage_2f': '无力野人镇仓储中心二层板房'}
    app._room_maps = {'bunless_storage_2f': MAP_OUTSKIRTS}
    app._card_stocks = {'bunless_storage_2f': 5}
    app._stock_known = True
    app.screenshot = Mock()
    app._settle_warehouse = Mock(return_value=OperationResult(True, '已入仓并清空安全箱'))

    fake_check = Mock()
    fake_check.return_value.execute.return_value = OperationResult(
        True, BagelCheckKeycard.STATUS_OK, data=KeycardStock({'bunless_storage_2f': 4}, (100, 280)),
    )
    with patch.object(bagel_app, 'BagelCheckKeycard', fake_check):
        # 1. 拉力跑刀成功局（_round_room=None）-> 不查卡包，库存保持已知
        app._round_room = None
        assert app.settle().is_success
        fake_check.assert_not_called()
        assert app._stock_known is True

        # 2. 拉力跑刀失败局或未进入开房卡路线失败（_round_room=None）-> 不查卡包
        app._round_room = None
        app.consecutive_failures = 1
        assert app.settle_after_defeat().is_success
        fake_check.assert_not_called()

        # 3. 本局执行了开房卡路线（_round_room 非空）成功局 -> 结算后查卡包
        app._round_room = 'bunless_storage_2f'
        assert app.settle().is_success
        assert fake_check.call_count == 1
        assert app._card_stocks['bunless_storage_2f'] == 4

        # 4. 本局执行了开房卡路线失败局（未达失败上限）-> 结算后查卡包
        app._round_room = 'bunless_storage_2f'
        app.consecutive_failures = 1
        assert app.settle_after_defeat().is_success
        assert fake_check.call_count == 2
