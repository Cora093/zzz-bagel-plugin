"""出生点默认路线：首次使用与升级时的开启选择。"""

from pathlib import Path
from unittest.mock import Mock

import yaml

from bagel.route.route_store import BagelRouteStore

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


def test_upgrade_enables_defaults_only_for_unrecorded_spawns(tmp_path: Path) -> None:
    """升级时只给没有记录的出生点开启默认路线，用户关掉的出生点保持关闭。"""
    settings = {
        'version': 1,
        'active_routes': {
            'janus_video_store': None,
            'blackwater_warehouse_sw': None,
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
