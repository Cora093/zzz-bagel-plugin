"""仓库规则检查：把能机械判定的约定写成检查，不再靠文档提醒。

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

CONST_KEYS = ('APP_ID', 'APP_NAME', 'DEFAULT_GROUP', 'NEED_NOTIFY')
DEPRECATED_MANIFEST_FIELDS = ('defaultGroup', 'needNotify', 'apps')
LEGACY_MODULES = (
    'zzz_od.application.bagel',
    'zzz_od.gui.view.bagel',
    'zzz_od.gui.app_setting.bagel_setting',
    'zzz_od.game_data.map_locator',
)
INHERITED_ATTRS = frozenset({
    'data',             # BagelRunRecord.data：框架 AppRunRecord 基类声明
    'timeout_seconds',  # 操作超时：框架 Operation 基类声明
})
"""在 ``__init__`` 里改写、但类型由框架基类声明的成员，不要求本类再注解。"""

CHANGELOG_EXTRA_TITLES = frozenset({'贡献者'})
"""CHANGELOG 里允许的非版本标题。"""

CJK = re.compile(r'[一-鿿]')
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


def _manifest() -> dict:
    return json.loads((PLUGIN_DIR / 'plugin.json').read_text(encoding='utf-8'))


@rule
def plugin_root_layout() -> Iterator[str]:
    """扫描器只认插件根第一层：目录名等于 id，工厂与常量各一个，固定文件名。"""
    if _manifest().get('id') != PLUGIN_DIR.name:
        yield f'plugin.json 的 id 必须等于插件目录名 {PLUGIN_DIR.name}'
    names = {path.name for path in PLUGIN_DIR.glob('*.py')}
    for required in ('factory.py', 'const.py', '__init__.py'):
        if required not in names:
            yield f'插件根缺少 {required}'
    for name in sorted(names):
        if name.endswith(('_factory.py', '_const.py')):
            yield f'{PLUGIN_ID}/{name}：旧的后缀写法，工厂与常量只能叫 factory.py / const.py'


@rule
def relative_imports_only() -> Iterator[str]:
    """插件按目录名动态加载，内部必须用相对导入，也不能引用已搬走的主仓路径。"""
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
def const_literals() -> Iterator[str]:
    """const.py 只放四个字面量；校验工具用 ast 读它，表达式和导入读不到。"""
    path = PLUGIN_DIR / 'const.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    values: dict[str, object] = {}
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)):
            yield f'const.py:{node.lineno} 只允许 NAME = 字面量'
            continue
        name = node.targets[0].id
        if name not in CONST_KEYS:
            yield f'const.py:{node.lineno} 不允许 {name}；版本、作者等写在 plugin.json'
            continue
        if not isinstance(node.value, ast.Constant):
            yield f'const.py:{node.lineno} {name} 必须是字面量'
            continue
        values[name] = node.value.value
    for key in CONST_KEYS:
        if key not in values:
            yield f'const.py 缺少 {key}'
    if values.get('DEFAULT_GROUP') is not True:
        yield 'const.py 的 DEFAULT_GROUP 必须为 True（贝果是一条龙默认组应用）'
    manifest = _manifest()
    if 'APP_ID' in values and values['APP_ID'] != manifest.get('id'):
        yield 'const.py 的 APP_ID 必须等于 plugin.json 的 id'
    if 'APP_NAME' in values and values['APP_NAME'] != manifest.get('name'):
        yield 'const.py 的 APP_NAME 必须等于 plugin.json 的 name'


@rule
def manifest_fields() -> Iterator[str]:
    """plugin.json 不写已废弃字段；versionCode 是整数。"""
    manifest = _manifest()
    for field in DEPRECATED_MANIFEST_FIELDS:
        if field in manifest:
            yield f'plugin.json 不再写 {field}，该行为由 const.py 决定'
    if not isinstance(manifest.get('versionCode'), int) or isinstance(manifest.get('versionCode'), bool):
        yield 'plugin.json 的 versionCode 必须是整数'


@rule
def changelog_matches_version() -> Iterator[str]:
    """CHANGELOG 标题只有「未发布」和「版本 — 日期」两种，且 plugin.json 当前版本有条目。"""
    text = (REPO_DIR / 'CHANGELOG.md').read_text(encoding='utf-8')
    titles = [match['title'] for match in CHANGELOG_HEADING.finditer(text)]
    for index, title in enumerate(titles):
        if title == '未发布':
            if index != 0:
                yield 'CHANGELOG 的「## 未发布」只能放在最上面'
        elif not RELEASE_TITLE.match(title) and title not in CHANGELOG_EXTRA_TITLES:
            yield f'CHANGELOG 标题「## {title}」应为「## 未发布」或「## x.y.z — YYYY-MM-DD」'
    version = _manifest().get('version')
    if not any(title.startswith(f'{version} — ') for title in titles):
        yield f'CHANGELOG 缺少 plugin.json 当前版本 {version} 的条目'


def _class_annotated_attrs(cls: ast.ClassDef) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(cls):
        if isinstance(node, ast.AnnAssign):
            target = node.target
            if isinstance(target, ast.Name):
                names.add(target.id)
            elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == 'self':
                names.add(target.attr)
    return names


@rule
def annotated_members() -> Iterator[str]:
    """``__init__`` 里新建的成员变量要带类型注解；函数签名由 ruff 的 ANN 规则检查。"""
    for path in _py_files():
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for cls in (node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)):
            annotated = _class_annotated_attrs(cls) | INHERITED_ATTRS
            for func in cls.body:
                if not (isinstance(func, ast.FunctionDef) and func.name == '__init__'):
                    continue
                for node in ast.walk(func):
                    if not isinstance(node, ast.Assign):
                        continue
                    for target in node.targets:
                        if (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                                and target.value.id == 'self' and target.attr not in annotated):
                            yield f'{_rel(path)}:{node.lineno} {cls.name}.{target.attr} 缺少类型注解'


@rule
def chinese_docstrings() -> Iterator[str]:
    """docstring 用中文。"""
    for path in _py_files():
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                doc = ast.get_docstring(node)
                if doc and not CJK.search(doc):
                    yield f'{_rel(path)}:{getattr(node, "lineno", 1)} docstring 应使用中文'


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
