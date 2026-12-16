"""出生点默认路线：首次使用与升级时的开启选择。"""

from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from bagel import app as bagel_app
from bagel.route.route_store import BagelRouteConfigError, BagelRouteStore

BLACKWATER_ENABLED: dict[str, str] = {
    'blackwater_maintenance_sewer': '设备检修站下水道-默认',
    'blackwater_maintenance_d23': '设备检修站 D23-默认',
    'blackwater_warehouse_ne': '仓储区右上角-默认',
    'blackwater_warehouse_sw': '仓储区左下角-默认',
}


def test_blackwater_defaults_on_first_use(tmp_path: Path) -> None:
    """首次使用开启四条黑水默认路线，TOPS 有默认路线但不开启；开启的路线都能正式运行。"""
    catalog = BagelRouteStore(Mock(), data_dir=tmp_path).load_catalog()
    for spawn_id, route_id in BLACKWATER_ENABLED.items():
        ref = catalog.active_ref(spawn_id)
        assert ref is not None and ref.route_id == route_id
    assert catalog.active_ref('blackwater_maintenance_tops') is None
    assert any(route.route_id == '设备检修站 TOPS-默认' for route in catalog.routes)
    assert catalog.validate_run_selection('黑水基地') == len(BLACKWATER_ENABLED)


def test_rally_defaults_only_apply_to_rally(tmp_path: Path) -> None:
    """两条拉力专属路线默认开启，单图跑刀不计入这两个出生点。"""
    catalog = BagelRouteStore(Mock(), data_dir=tmp_path).load_catalog()
    for spawn_id, route_id, map_id in (
        ('suburb_rally_south', '绮梦沙滩-拉力跑刀', '城郊幻境'),
        ('janus_commercial_walk', '商业步道-拉力', '雅努斯幻境'),
    ):
        ref = catalog.active_ref(spawn_id)
        assert ref is not None and ref.route_id == route_id
        assert catalog.active_count(map_id, '高危', rally=True) == catalog.active_count(map_id, '高危') + 1


def test_upgrade_enables_defaults_only_for_unrecorded_spawns(tmp_path: Path) -> None:
    """升级时只给没有记录的出生点开启默认路线，用户关掉的出生点保持关闭。"""
    settings = {
        'version': 1,
        'active_routes': {
            'janus_video_store': None,
            'blackwater_warehouse_sw': None,
            'suburb_rally_south': None,
        },
    }
    (tmp_path / 'route_settings.yml').write_text(yaml.safe_dump(settings, allow_unicode=True), encoding='utf-8')
    catalog = BagelRouteStore(Mock(), data_dir=tmp_path).load_catalog()
    assert catalog.active_ref('janus_video_store') is None
    assert catalog.active_ref('blackwater_warehouse_sw') is None
    assert catalog.active_ref('blackwater_maintenance_tops') is None
    for spawn_id in ('blackwater_maintenance_sewer', 'blackwater_maintenance_d23', 'blackwater_warehouse_ne'):
        ref = catalog.active_ref(spawn_id)
        assert ref is not None and ref.route_id == BLACKWATER_ENABLED[spawn_id]
    # 已写回：再读一次结果不变，之后用户关闭也会留下记录。
    written = yaml.safe_load((tmp_path / 'route_settings.yml').read_text(encoding='utf-8'))
    assert written['active_routes']['blackwater_warehouse_ne']['route_id'] == '仓储区右上角-默认'
    assert written['active_routes']['blackwater_warehouse_sw'] is None
    assert written['active_routes']['suburb_rally_south'] is None
    assert written['active_routes']['janus_commercial_walk']['route_id'] == '商业步道-拉力'


def test_blackwater_hard_rejects_when_only_hazard_spawns_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """黑水困难只开启两个仓储区高危路线时，按地图与难度计数为 0，启动检查拒绝开始。"""
    store = BagelRouteStore(Mock(), data_dir=tmp_path)
    store.load_catalog()
    for spawn_id in ('blackwater_maintenance_tops', 'blackwater_maintenance_sewer', 'blackwater_maintenance_d23'):
        store.set_active_route(spawn_id, None)
    catalog = store.load_catalog()
    assert catalog.active_count('黑水基地', '高危') == 2
    assert catalog.active_count('黑水基地', '困难') == 0
    assert catalog.validate_run_selection('黑水基地', '高危') == 2
    with pytest.raises(BagelRouteConfigError, match='黑水基地困难没有开启的跑刀路线'):
        catalog.validate_run_selection('黑水基地', '困难')

    app = bagel_app.BagelApp(Mock(), Mock(), Mock())
    app.config = Mock(
        is_keycard=False, map_name='黑水基地', run_difficulty='困难',
        validate=Mock(),
    )
    monkeypatch.setattr(bagel_app, 'BagelRouteStore', Mock(return_value=store))
    result = app.check_ready()
    assert result.is_fail and '黑水基地困难没有开启的跑刀路线' in (result.status or '')
