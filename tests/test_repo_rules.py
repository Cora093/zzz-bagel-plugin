"""仓库规则检查的 pytest 入口；规则本身在 ``tests/tools/check_repo_rules.py``，CI 直接跑那个脚本。"""

from __future__ import annotations

import importlib.util
from pathlib import Path


def test_repo_rules() -> None:
    """插件布局、相对导入、const 字面量、CHANGELOG 与文档链接都符合约定。"""
    path = Path(__file__).resolve().parent / 'tools' / 'check_repo_rules.py'
    spec = importlib.util.spec_from_file_location('check_repo_rules', path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.collect() == []
