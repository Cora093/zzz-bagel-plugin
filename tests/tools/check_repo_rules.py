"""仓库规则检查：官方 plugin-tools 与 ruff 都管不到、又能机械判定的约定。

插件布局、``plugin.json`` 字段、``APP_NAME`` 与 ``name`` 一致等由 plugin-tools 的
``validate_plugin.py --strict`` 检查，这里不重复。

只用标准库，不导入主仓，所以 CI 的 Lint 工作流可以直接跑；本地 pytest 由
``tests/test_repo_rules.py`` 调用同一组检查。

运行：``python tests/tools/check_repo_rules.py``，有违规时逐条打印并以 1 退出。
"""

from __future__ import annotations

import ast
import json
import re
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[2]
PLUGIN_ID = 'bagel'
PLUGIN_DIR = REPO_DIR / PLUGIN_ID

LEGACY_MODULES = (
    'zzz_od.application.bagel',
    'zzz_od.gui.view.bagel',
    'zzz_od.gui.app_setting.bagel_setting',
    'zzz_od.game_data.map_locator',
)
"""已从主仓搬进插件的旧模块路径。"""

CHANGELOG_EXTRA_TITLES = frozenset({'贡献者'})
"""CHANGELOG 里允许的非版本标题。"""

CHANGELOG_HEADING = re.compile(r'^## (?P<title>.+)$', re.MULTILINE)
RELEASE_TITLE = re.compile(r'^\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)? — \d{4}-\d{2}-\d{2}$')
LOCAL_PATH = re.compile(r'(?<![\w/])(?:[A-Za-z]:[\\/]|/[a-z]/(?:code|Users)/)|\.debug/')
MD_LINK = re.compile(r'\]\((?!https?://|mailto:|#)([^)\s]+?)(?:#[^)]*)?\)')
CODE_DOC_REF = re.compile(r'\bdocs/[\w./-]+\.(?:md|webp|png|json)')

Rule = Callable[[], Iterator[str]]
RULES: list[Rule] = []


def rule(func: Rule) -> Rule:
    """登记一条检查。"""
    RULES.append(func)
    return func


def _py_files() -> list[Path]:
    return sorted(PLUGIN_DIR.rglob('*.py'))


def _rel(path: Path) -> str:
    return path.relative_to(REPO_DIR).as_posix()


@rule
def relative_imports_only() -> Iterator[str]:
    """插件按目录名动态加载，内部必须用相对导入，也不能引用已搬走的主仓路径。

    单测以 ``bagel`` 为包名导入，绝对导入在单测里照样能过，只有插件目录改名后实机加载才出错。
    """
    for path in _py_files():
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module]
            elif isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            else:
                continue
            for module in modules:
                if module == PLUGIN_ID or module.startswith(f'{PLUGIN_ID}.'):
                    yield f'{_rel(path)}:{node.lineno} 绝对导入 {module}，改用相对导入'
                if any(module == legacy or module.startswith(f'{legacy}.') for legacy in LEGACY_MODULES):
                    yield f'{_rel(path)}:{node.lineno} 引用已搬走的主仓模块 {module}'


@rule
def default_group() -> Iterator[str]:
    """贝果是一条龙默认组应用：const.py 的 DEFAULT_GROUP 必须写字面量 True。"""
    tree = ast.parse((PLUGIN_DIR / 'const.py').read_text(encoding='utf-8'))
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'DEFAULT_GROUP'):
            if not (isinstance(node.value, ast.Constant) and node.value.value is True):
                yield f'const.py:{node.lineno} DEFAULT_GROUP 必须是字面量 True'
            return
    yield 'const.py 缺少 DEFAULT_GROUP'


@rule
def changelog_matches_version() -> Iterator[str]:
    """CHANGELOG 标题只有「未发布」和「版本 — 日期」两种，且 plugin.json 当前版本有条目；发版时 CI 从这里提取更新日志。"""
    text = (REPO_DIR / 'CHANGELOG.md').read_text(encoding='utf-8')
    titles = [match['title'] for match in CHANGELOG_HEADING.finditer(text)]
    for index, title in enumerate(titles):
        if title == '未发布':
            if index != 0:
                yield 'CHANGELOG 的「## 未发布」只能放在最上面'
        elif not RELEASE_TITLE.match(title) and title not in CHANGELOG_EXTRA_TITLES:
            yield f'CHANGELOG 标题「## {title}」应为「## 未发布」或「## x.y.z — YYYY-MM-DD」'
    version = json.loads((PLUGIN_DIR / 'plugin.json').read_text(encoding='utf-8')).get('version')
    if not any(title.startswith(f'{version} — ') for title in titles):
        yield f'CHANGELOG 缺少 plugin.json 当前版本 {version} 的条目'


def _markdown_files() -> list[Path]:
    skip = {'.git', '.claude', '.dataset', '.plugin-tools', '.debug', '.install', '.ruff_cache', '.venv'}
    return sorted(
        path for path in REPO_DIR.rglob('*.md')
        if not skip.intersection(path.relative_to(REPO_DIR).parts)
    )


@rule
def markdown_links() -> Iterator[str]:
    """文档只引用仓内相对路径：不写本机路径或 .debug/ 产物，相对链接必须指向存在的文件。"""
    for path in _markdown_files():
        text = path.read_text(encoding='utf-8')
        for lineno, line in enumerate(text.splitlines(), 1):
            if LOCAL_PATH.search(line):
                yield f'{_rel(path)}:{lineno} 引用了本机路径或 .debug/ 产物'
            for target in MD_LINK.findall(line):
                if not (path.parent / target).exists():
                    yield f'{_rel(path)}:{lineno} 链接目标不存在：{target}'


@rule
def code_doc_refs() -> Iterator[str]:
    """代码注释里引用的 docs/ 文件必须存在，删改文档时不留死引用。"""
    for path in _py_files():
        for lineno, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            for ref in CODE_DOC_REF.findall(line):
                if not (REPO_DIR / ref).exists():
                    yield f'{_rel(path)}:{lineno} 引用的 {ref} 不存在'


def collect() -> list[str]:
    """跑全部检查，返回违规列表。"""
    return [f'[{check.__name__}] {message}' for check in RULES for message in check()]


def main() -> int:
    """命令行入口。"""
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    problems = collect()
    for problem in problems:
        print(problem)
    print(f'仓库规则检查：{len(RULES)} 项，违规 {len(problems)} 条')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
