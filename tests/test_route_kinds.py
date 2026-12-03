"""路线点类型：具体容器类别的读写、交互归类，以及网页与 Python 两份类型表一致。"""

import re

import pytest

from bagel.defs import PLUGIN_DIR
from bagel.route.route_model import (
    KIND_COLORS,
    KIND_LABELS,
    BagelRoutePoint,
    interaction_kind,
)


def test_data_chassis_point_round_trip() -> None:
    """数据机箱点能读写，中文名是「数据机箱」。"""
    point = BagelRoutePoint.from_dict({'x': 225, 'y': 226, 'layer': '黑水基地/Layer01_4', 'kind': 'data_chassis'})
    assert point.to_dict()['kind'] == 'data_chassis'
    assert KIND_LABELS['data_chassis'] == '数据机箱'


@pytest.mark.parametrize(('kind', 'expected'), [
    ('data_chassis', 'mechanical_safe'),
    ('mechanical_safe', 'mechanical_safe'),
    ('briefcase', 'box'),
    ('box', 'box'),
    ('door', 'door'),
])
def test_interaction_kind(kind: str, expected: str) -> None:
    """具体类别归到所属容器，其余类型原样返回。"""
    assert interaction_kind(kind) == expected


def _js_object_keys(html: str, name: str) -> set[str]:
    """取网页脚本里 ``const NAME = { ... };`` 的键。"""
    body = re.search(rf'const {name} = \{{(.*?)\n\}};', html, re.S)
    assert body is not None, name
    return set(re.findall(r'^\s*(\w+):', body.group(1), re.M))


def test_web_kind_tables_match_python() -> None:
    """网页的类型名、颜色表与 Python 一致，新增类型时两边都要加。"""
    html = (PLUGIN_DIR / 'web' / 'index.html').read_text(encoding='utf-8')
    assert _js_object_keys(html, 'KIND_LABELS') == set(KIND_LABELS)
    assert _js_object_keys(html, 'KIND_COLORS') == set(KIND_COLORS)
