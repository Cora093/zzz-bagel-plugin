"""路线点类型：具体容器类别的读写、交互归类，以及网页与 Python 两份类型表一致。"""

import re
from graphlib import TopologicalSorter

from bagel.defs import PLUGIN_DIR
from bagel.gui import run_overlay
from bagel.route.route_model import (
    CONTAINER_KINDS,
    KIND_COLORS,
    KIND_LABELS,
    OPTIONAL_CONTAINER_KINDS,
    BagelRoutePoint,
    interaction_kind,
)


def test_editor_imports_are_acyclic() -> None:
    modules = {}
    for path in (PLUGIN_DIR / 'web' / 'js').glob('*.js'):
        code = path.read_text(encoding='utf-8')
        modules[path.name] = re.findall(
            r'''^(?:import|export)\s+(?:[^;]*?\bfrom\s+)?['"]\./([^'"]+\.js)['"]''',
            code, re.M,
        )
    assert 'events.js' in modules['main.js']
    assert set(TopologicalSorter(modules).static_order()) == modules.keys()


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
    html = '\n'.join((PLUGIN_DIR / 'web' / 'js' / filename).read_text(encoding='utf-8')
                     for filename in ('state.js', 'theme.js'))
    assert _js_object_keys(html, 'KIND_LABELS') == set(KIND_LABELS)
    assert _js_object_keys(html, 'KIND_COLORS') == set(KIND_COLORS)
    assert set(run_overlay.KIND_LABELS) == set(KIND_LABELS)
    assert set(run_overlay.KIND_COLORS) == set(KIND_COLORS)
