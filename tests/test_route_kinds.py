"""路线点类型：具体容器类别的读写、交互归类，以及网页与 Python 两份类型表一致。"""

import re

from bagel.defs import PLUGIN_DIR
from bagel.gui import run_overlay
from bagel.route.route_model import (
    BOX_CATEGORIES,
    CONTAINER_KINDS,
    KIND_COLORS,
    KIND_LABELS,
    OPTIONAL_CONTAINER_KINDS,
    BagelRoute,
    BagelRoutePoint,
    interaction_kind,
)


def test_point_round_trip_and_interaction_kind() -> None:
    """具体容器点能读写并显示中文名；具体容器归到所属交互类别，其余原样返回。"""
    for kind, label in (
        ('data_chassis', '数据机箱'),
        ('electronic_safe_optional', '电子保险箱（概率出现）'),
        ('mechanical_safe_optional', '机械保险箱（概率出现）'),
    ):
        point = BagelRoutePoint.from_dict({'x': 225, 'y': 226, 'layer': '黑水基地/Layer01_4', 'kind': kind})
        assert point.to_dict()['kind'] == kind
        assert KIND_LABELS[kind] == label
        assert kind in CONTAINER_KINDS

    assert set(OPTIONAL_CONTAINER_KINDS) == {
        'electronic_safe_optional',
        'mechanical_safe_optional',
    }

    for kind, expected in (
        ('electronic_safe_optional', 'electronic_safe'),
        ('electronic_safe', 'electronic_safe'),
        ('mechanical_safe_optional', 'mechanical_safe'),
        ('data_chassis', 'mechanical_safe'),
        ('mechanical_safe', 'mechanical_safe'),
        ('briefcase', 'box'),
        ('box', 'box'),
        ('door', 'door'),
    ):
        assert interaction_kind(kind) == expected, kind


def _js_object_keys(html: str, name: str) -> set[str]:
    """取网页脚本里 ``const NAME = { ... };`` 的键。"""
    body = re.search(rf'const {name} = \{{(.*?)\n\}};', html, re.S)
    assert body is not None, name
    return set(re.findall(r'^\s*(\w+):', body.group(1), re.M))


def test_web_kind_tables_match_python() -> None:
    """网页与执行悬浮窗的类型名、颜色表与 Python 一致，新增类型时两边都要加。"""
    html = (PLUGIN_DIR / 'web' / 'index.html').read_text(encoding='utf-8')
    assert 'suitcase' not in KIND_LABELS and 'handbag' not in KIND_LABELS
    assert 'suitcase' not in BOX_CATEGORIES and 'handbag' not in BOX_CATEGORIES
    assert _js_object_keys(html, 'KIND_LABELS') == set(KIND_LABELS)
    assert _js_object_keys(html, 'KIND_COLORS') == set(KIND_COLORS)
    assert set(run_overlay.KIND_LABELS) == set(KIND_LABELS)
    assert set(run_overlay.KIND_COLORS) == set(KIND_COLORS)


def test_legacy_suitcase_and_handbag_normalize_silently() -> None:
    """旧路线里的 suitcase / handbag 读取后静默归一化为 box，保留坐标与分层且可正常保存。"""
    route = BagelRoute.from_dict(
        {
            'version': 2,
            'route_id': 'legacy-luggage',
            'name': '旧自定义路线',
            'spawn_id': 'spawn-a',
            'points': [
                {'x': 100, 'y': 200, 'layer': '雅努斯幻境/Custom', 'kind': 'beacon'},
                {'x': 123.4, 'y': 456.6, 'layer': '雅努斯幻境/Custom', 'kind': 'suitcase'},
                {'x': 190, 'y': 236, 'layer': '黑水基地/Layer01_1', 'kind': 'handbag'},
            ],
        },
        source='custom',
    )
    assert [p.kind for p in route.points] == ['beacon', 'box', 'box']
    assert (route.points[1].x, route.points[1].y, route.points[1].layer) == (123.0, 457.0, '雅努斯幻境/Custom')
    assert (route.points[2].x, route.points[2].y, route.points[2].layer) == (190.0, 236.0, '黑水基地/Layer01_1')
    saved = route.to_dict()
    assert [p['kind'] for p in saved['points']] == ['beacon', 'box', 'box']
    reloaded = BagelRoute.from_dict(saved, source='custom')
    assert reloaded.points == route.points
