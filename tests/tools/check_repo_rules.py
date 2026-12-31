"""仓库规则检查：官方 plugin-tools 与 ruff 都管不到、又能机械判定的约定。

插件布局、``plugin.json`` 字段、``APP_NAME`` 与 ``name`` 一致等由 plugin-tools 的
``validate_plugin.py --strict`` 检查，这里不重复。

只用标准库，不导入主仓，所以 CI 的 Lint 工作流可以直接跑；本地 pytest 由
``tests/test_repo_rules.py`` 调用同一组检查。

运行：``python tests/tools/check_repo_rules.py``，有违规时逐条打印并以 1 退出。
"""

from __future__ import annotations

import ast
import fnmatch
import json
import re
import subprocess
import sys
import unicodedata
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

SKIP_DIRS = frozenset(
    {'.git', '.claude', '.dataset', '.plugin-tools', '.debug', '.install', '.ruff_cache', '.venv'}
)
"""递归枚举文件时跳过的本地目录（测试无 .git 的 tmp_path 或扫描 Markdown 时使用）。"""

BINARY_EXTS = frozenset({
    '.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.ico', '.svgz',
    '.zip', '.7z', '.rar', '.tar', '.gz', '.bz2', '.xz',
    '.exe', '.dll', '.so', '.pyd', '.pyc', '.pyo',
    '.bin', '.dat', '.npy', '.npz', '.pkl', '.pdf',
    '.woff', '.woff2', '.ttf', '.otf', '.eot',
    '.mp3', '.mp4', '.wav', '.ogg', '.webm', '.avi', '.mov',
    '.sqlite', '.db',
})
"""全仓文本扫描直接跳过的常见二进制扩展名。"""

LOCAL_PATH_SKIP_FILES = frozenset({'.gitignore', 'tests/tools/check_repo_rules.py'})
"""全仓本地路径检查仅豁免 .gitignore 与本脚本自身。"""

LOCAL_PATH_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ('Windows 盘符路径', re.compile(r'(?<!\w)[A-Za-z]:[\\/]')),
    ('UNC 路径', re.compile(r'(?<!:)\\\\[A-Za-z0-9_.-]{2,}\\{1,2}[A-Za-z0-9_.-]{2,}')),
    ('UNC 路径', re.compile(r'(?<![:\w/])//[A-Za-z0-9_.-]{2,}/[A-Za-z0-9_.-]{2,}')),
    ('macOS/Linux 本机路径', re.compile(r'(?<!\w)/(?:Users|home)/')),
    ('WSL 本机路径', re.compile(r'(?<!\w)/mnt/[a-z]/')),
    ('Git Bash 盘符路径', re.compile(r'(?<![\w/.:])/[A-Za-z]/[A-Za-z0-9_.-]+/')),
    ('.debug/ 产物路径', re.compile(r'\.debug[\\/]')),
)

EXTERNAL_URL = re.compile(r'https?://', re.IGNORECASE)
RED_VALUABLES_REL = f'{PLUGIN_ID}/data/red_valuables.json'
RED_VALUABLE_FIELDS = frozenset({'name', 'value', 'map'})
ALLOWED_RED_VALUABLE_MAPS = frozenset({'', '城郊幻境', '雅努斯幻境', '黑水基地', '拉力'})
RED_NAME_NORMALIZE_RE = re.compile(r'[\W_]+')

FORBIDDEN_PATH_LITERALS = ('plugins/', 'plugin_data/', 'assets/template/bagel')
WORK_DIR_ALLOWED_FILE = f'{PLUGIN_ID}/defs.py'
WORK_DIR_FUNC_NAME = 'get_path_under_work_dir'

SCREEN_WIDTH = 1920
SCREEN_HEIGHT = 1080
INT_LITERAL_RE = re.compile(r'[+-]?[0-9]+')

CHANGELOG_HEADING = re.compile(r'^## (?P<title>.+)$', re.MULTILINE)
RELEASE_TITLE = re.compile(r'^\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)? — \d{4}-\d{2}-\d{2}$')
MD_LINK = re.compile(r'\]\((?!https?://|mailto:|#)([^)\s]+?)(?:#[^)]*)?\)')
CODE_DOC_REF = re.compile(r'\bdocs/[\w./-]+\.(?:md|webp|png|json)')

Rule = Callable[[Path, dict[str, int] | None], Iterator[str]]
StaticDataValidator = Callable[[str, object, dict[str, int] | None], Iterator[str]]
RULES: list[Rule] = []


def rule(func: Rule) -> Rule:
    """登记一条检查。"""
    RULES.append(func)
    return func


def _plugin_dir(root: Path) -> Path:
    return root / PLUGIN_ID


def _py_files(root: Path) -> list[Path]:
    plugin_dir = _plugin_dir(root)
    if not plugin_dir.is_dir():
        return []
    return sorted(plugin_dir.rglob('*.py'))


def _rel(path: Path, root: Path = REPO_DIR) -> str:
    return path.relative_to(root).as_posix()


def _tracked_files(root: Path) -> tuple[list[Path], str | None]:
    """枚举待检文件：有 .git 时用 git ls-files（含 worktree），无 .git 时降级递归枚举。"""
    if (root / '.git').exists():
        try:
            result = subprocess.run(
                ['git', '-C', str(root), 'ls-files', '-z'],
                capture_output=True,
                check=True,
            )
        except FileNotFoundError:
            return [], '执行 git ls-files 失败：未找到 git 可执行文件'
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or b'').decode('utf-8', errors='replace').strip()
            detail = f'：{stderr}' if stderr else ''
            return [], f'执行 git ls-files 失败（退出码 {exc.returncode}）{detail}'
        paths: list[Path] = []
        for entry in result.stdout.decode('utf-8').split('\x00'):
            if not entry:
                continue
            path = root / entry
            if path.is_file():
                paths.append(path)
        return sorted(paths, key=lambda p: _rel(p, root)), None
    return (
        sorted(
            (
                path
                for path in root.rglob('*')
                if path.is_file() and not SKIP_DIRS.intersection(path.relative_to(root).parts)
            ),
            key=lambda p: _rel(p, root),
        ),
        None,
    )


def _record_stat(stats: dict[str, int] | None, key: str, value: int) -> None:
    if stats is not None:
        stats[key] = value


@rule
def relative_imports_only(
    root: Path = REPO_DIR, stats: dict[str, int] | None = None,
) -> Iterator[str]:
    """插件按目录名动态加载，内部必须用相对导入，也不能引用已搬走的主仓路径。

    单测以 ``bagel`` 为包名导入，绝对导入在单测里照样能过，只有插件目录改名后实机加载才出错。
    """
    del stats
    for path in _py_files(root):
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
                    yield f'{_rel(path, root)}:{node.lineno} 绝对导入 {module}，改用相对导入'
                if any(module == legacy or module.startswith(f'{legacy}.') for legacy in LEGACY_MODULES):
                    yield f'{_rel(path, root)}:{node.lineno} 引用已搬走的主仓模块 {module}'


@rule
def default_group(
    root: Path = REPO_DIR, stats: dict[str, int] | None = None,
) -> Iterator[str]:
    """贝果是一条龙默认组应用：const.py 的 DEFAULT_GROUP 必须写字面量 True。"""
    del stats
    tree = ast.parse((_plugin_dir(root) / 'const.py').read_text(encoding='utf-8'))
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == 'DEFAULT_GROUP'
        ):
            if not (isinstance(node.value, ast.Constant) and node.value.value is True):
                yield f'const.py:{node.lineno} DEFAULT_GROUP 必须是字面量 True'
            return
    yield 'const.py 缺少 DEFAULT_GROUP'


@rule
def changelog_matches_version(
    root: Path = REPO_DIR, stats: dict[str, int] | None = None,
) -> Iterator[str]:
    """CHANGELOG 标题只有「未发布」和「版本 — 日期」两种，且 plugin.json 当前版本有条目；发版时 CI 从这里提取更新日志。"""
    del stats
    text = (root / 'CHANGELOG.md').read_text(encoding='utf-8')
    titles = [match['title'] for match in CHANGELOG_HEADING.finditer(text)]
    for index, title in enumerate(titles):
        if title == '未发布':
            if index != 0:
                yield 'CHANGELOG 的「## 未发布」只能放在最上面'
        elif not RELEASE_TITLE.match(title) and title not in CHANGELOG_EXTRA_TITLES:
            yield f'CHANGELOG 标题「## {title}」应为「## 未发布」或「## x.y.z — YYYY-MM-DD」'
    version = json.loads((_plugin_dir(root) / 'plugin.json').read_text(encoding='utf-8')).get('version')
    if not any(title.startswith(f'{version} — ') for title in titles):
        yield f'CHANGELOG 缺少 plugin.json 当前版本 {version} 的条目'


def _markdown_files(root: Path) -> list[Path]:
    return sorted(
        path
        for path in root.rglob('*.md')
        if not SKIP_DIRS.intersection(path.relative_to(root).parts)
    )


@rule
def markdown_links(
    root: Path = REPO_DIR, stats: dict[str, int] | None = None,
) -> Iterator[str]:
    """文档里的相对链接必须指向存在的文件（本地绝对路径与 .debug/ 由 no_local_paths_anywhere 全仓兜底）。"""
    del stats
    for path in _markdown_files(root):
        text = path.read_text(encoding='utf-8')
        for lineno, line in enumerate(text.splitlines(), 1):
            for target in MD_LINK.findall(line):
                if not (path.parent / target).exists():
                    yield f'{_rel(path, root)}:{lineno} 链接目标不存在：{target}'


@rule
def code_doc_refs(
    root: Path = REPO_DIR, stats: dict[str, int] | None = None,
) -> Iterator[str]:
    """代码注释里引用的 docs/ 文件必须存在，删改文档时不留死引用。"""
    del stats
    for path in _py_files(root):
        for lineno, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            for ref in CODE_DOC_REF.findall(line):
                if not (root / ref).exists():
                    yield f'{_rel(path, root)}:{lineno} 引用的 {ref} 不存在'


@rule
def no_local_paths_anywhere(
    root: Path = REPO_DIR, stats: dict[str, int] | None = None,
) -> Iterator[str]:
    """全仓跟踪文本文件不得包含本机绝对路径、UNC 路径或 .debug/ 产物路径。"""
    tracked, git_error = _tracked_files(root)
    if git_error is not None:
        _record_stat(stats, 'scanned_text_files', 0)
        yield git_error
        return

    scanned_text_files = 0
    for path in tracked:
        rel = _rel(path, root)
        if rel in LOCAL_PATH_SKIP_FILES:
            continue
        if path.suffix.lower() in BINARY_EXTS:
            continue
        raw = path.read_bytes()
        if b'\x00' in raw:
            continue
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError:
            continue
        scanned_text_files += 1
        for lineno, line in enumerate(text.splitlines(), 1):
            for label, pattern in LOCAL_PATH_PATTERNS:
                if pattern.search(line):
                    yield f'{rel}:{lineno} 包含禁止的{label}'
                    break
    _record_stat(stats, 'scanned_text_files', scanned_text_files)
    if scanned_text_files == 0:
        yield '未扫描到任何文本文件，检查仓库路径或 git 跟踪状态'


def _validate_red_valuables_schema(
    rel: str, data: object, stats: dict[str, int] | None,
) -> Iterator[str]:
    """严格校验 bagel/data/red_valuables.json 字段白名单、类型、顺序与名称唯一性。"""
    if not isinstance(data, list) or not data:
        _record_stat(stats, 'red_valuables_records', 0)
        yield f'{rel} 必须是非空 JSON 数组'
        return

    _record_stat(stats, 'red_valuables_records', len(data))
    seen_raw: set[str] = set()
    seen_nfkc: dict[str, str] = {}
    seen_norm: dict[str, str] = {}
    prev_value: int | None = None

    for index, entry in enumerate(data, 1):
        if type(entry) is not dict or set(entry.keys()) != RED_VALUABLE_FIELDS:
            yield f'{rel} 第 {index} 项必须严格仅包含 name、value、map 三个字段'
            continue

        name = entry['name']
        value = entry['value']
        map_name = entry['map']

        if type(name) is not str or not name or name != name.strip() or '\n' in name or '\r' in name:
            yield f'{rel} 第 {index} 项 name 必须是非空且无首尾空白/换行的字符串：{name!r}'
        else:
            if name in seen_raw:
                yield f'{rel} 第 {index} 项 name 重复：{name}'
            else:
                seen_raw.add(name)
                nfkc = unicodedata.normalize('NFKC', name)
                if nfkc in seen_nfkc:
                    yield f'{rel} 第 {index} 项 name 与「{seen_nfkc[nfkc]}」存在 NFKC 归一化碰撞：{name}'
                else:
                    seen_nfkc[nfkc] = name
                    norm = RED_NAME_NORMALIZE_RE.sub('', nfkc).casefold()
                    if not norm:
                        yield f'{rel} 第 {index} 项 name 归一化后为空：{name}'
                    elif norm in seen_norm:
                        yield f'{rel} 第 {index} 项 name 与「{seen_norm[norm]}」存在归一化碰撞：{name}'
                    else:
                        seen_norm[norm] = name

        if type(value) is not int or value <= 0:
            yield f'{rel} 第 {index} 项 value 必须是正整数（且非 bool）：{value!r}'
        else:
            if prev_value is not None and value > prev_value:
                yield f'{rel} 第 {index} 项 value={value} 高于前一项 {prev_value}，必须按非增序排列'
            prev_value = value

        if type(map_name) is not str or map_name not in ALLOWED_RED_VALUABLE_MAPS:
            yield f'{rel} 第 {index} 项 map 不在允许枚举内：{map_name!r}'


# 静态数据表 Schema 注册表：后续接入 bagel/data/map_markers/*.json 等白名单时直接追加条目。
STATIC_DATA_SCHEMA_RULES: tuple[tuple[str, StaticDataValidator], ...] = (
    (RED_VALUABLES_REL, _validate_red_valuables_schema),
)


def _iter_json_strings(obj: object) -> Iterator[str]:
    """递归遍历 JSON 解析对象中的所有字符串键与值，防止 \\u 转义绕过外链检查。"""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_json_strings(item)
    elif isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(key, str):
                yield key
            yield from _iter_json_strings(value)


@rule
def static_data_schema(
    root: Path = REPO_DIR, stats: dict[str, int] | None = None,
) -> Iterator[str]:
    """bagel/data/** 仅允许合法无外链 .json，且已登记静态表必须符合字段白名单与约束。"""
    tracked, git_error = _tracked_files(root)
    if git_error is not None:
        _record_stat(stats, 'static_data_files', 0)
        _record_stat(stats, 'red_valuables_records', 0)
        yield git_error
        return

    data_prefix = f'{PLUGIN_ID}/data/'
    data_files = [path for path in tracked if _rel(path, root).startswith(data_prefix)]
    _record_stat(stats, 'static_data_files', len(data_files))

    red_valuables_checked = False
    for path in data_files:
        rel = _rel(path, root)
        if path.suffix != '.json':
            yield f'{rel} 不是 .json 文件，禁止放入 {data_prefix}'
            continue

        try:
            text = path.read_text(encoding='utf-8')
        except UnicodeDecodeError as exc:
            yield f'{rel} 不是合法 UTF-8 文件：{exc}'
            continue

        has_raw_url = bool(EXTERNAL_URL.search(text))
        if has_raw_url:
            yield f'{rel} 包含禁止的外部 http(s):// 链接'

        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            yield f'{rel} 不是合法 JSON：{exc}'
            continue

        if not has_raw_url and any(EXTERNAL_URL.search(s) for s in _iter_json_strings(parsed)):
            yield f'{rel} 包含禁止的外部 http(s):// 链接（含 JSON 转义形式）'

        if rel == RED_VALUABLES_REL:
            red_valuables_checked = True

        for pattern, validator in STATIC_DATA_SCHEMA_RULES:
            if fnmatch.fnmatchcase(rel, pattern):
                yield from validator(rel, parsed, stats)

    if not red_valuables_checked:
        _record_stat(stats, 'red_valuables_records', 0)
        yield f'未找到必需的静态数据文件 {RED_VALUABLES_REL}'


def _collect_docstring_ids(tree: ast.AST) -> set[int]:
    """收集模块、类、函数 docstring 与模块/类属性 docstring 的 Constant 节点 ID。"""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef)):
            for stmt in node.body:
                if (
                    isinstance(stmt, ast.Expr)
                    and isinstance(stmt.value, ast.Constant)
                    and isinstance(stmt.value.value, str)
                ):
                    ids.add(id(stmt.value))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                ids.add(id(node.body[0].value))
    return ids


@rule
def plugin_self_contained(
    root: Path = REPO_DIR, stats: dict[str, int] | None = None,
) -> Iterator[str]:
    """插件源码必须自包含：禁调 cwd/getcwd、禁硬编码插件/工作目录路径、禁在 defs.py 外用 get_path_under_work_dir。"""
    py_files = _py_files(root)
    _record_stat(stats, 'plugin_py_files', len(py_files))
    if not py_files:
        yield f'{PLUGIN_ID}/ 下未扫描到任何 .py 源码文件'
        return

    for path in py_files:
        rel = _rel(path, root)
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        docstring_ids = _collect_docstring_ids(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute) and node.func.attr in {'cwd', 'getcwd'}:
                    yield f'{rel}:{node.lineno} 禁止调用 .{node.func.attr}()，路径不得依赖当前工作目录'
                elif isinstance(node.func, ast.Name) and node.func.id in {'cwd', 'getcwd'}:
                    yield f'{rel}:{node.lineno} 禁止调用 {node.func.id}()，路径不得依赖当前工作目录'
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == 'getcwd':
                        yield f'{rel}:{node.lineno} 禁止导入 getcwd，路径不得依赖当前工作目录'
                    if alias.name == WORK_DIR_FUNC_NAME and rel != WORK_DIR_ALLOWED_FILE:
                        yield f'{rel}:{node.lineno} 禁止引用 {WORK_DIR_FUNC_NAME}（仅 {WORK_DIR_ALLOWED_FILE} 兼容兜底允许）'
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstring_ids
            ):
                normalized = node.value.replace('\\', '/')
                for prefix in FORBIDDEN_PATH_LITERALS:
                    if prefix in normalized:
                        yield f'{rel}:{node.lineno} 禁止硬编码路径字面量「{prefix}」，请改用 defs.PLUGIN_DIR 或 defs.get_plugin_data_dir'
                        break

            if rel != WORK_DIR_ALLOWED_FILE and (
                (isinstance(node, ast.Attribute) and node.attr == WORK_DIR_FUNC_NAME)
                or (isinstance(node, ast.Name) and node.id == WORK_DIR_FUNC_NAME)
            ):
                yield f'{rel}:{node.lineno} 禁止使用 {WORK_DIR_FUNC_NAME}（仅 {WORK_DIR_ALLOWED_FILE} 兼容兜底允许）'


def _strip_yaml_comment(line: str) -> str:
    """移除 YAML 行内注释（仅在标量起始处识别单/双引号包裹，避免未加引号标量中的撇号吞掉注释）。"""
    in_single = False
    in_double = False
    escaped = False
    expect_scalar_start = True
    index = 0
    length = len(line)

    while index < length:
        ch = line[index]
        if in_double:
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_double = False
            index += 1
            continue

        if in_single:
            if ch == "'":
                if index + 1 < length and line[index + 1] == "'":
                    index += 2
                    continue
                in_single = False
            index += 1
            continue

        if ch == '#' and (index == 0 or line[index - 1].isspace()):
            return line[:index]
        if ch == "'" and expect_scalar_start:
            in_single = True
            expect_scalar_start = False
        elif ch == '"' and expect_scalar_start:
            in_double = True
            expect_scalar_start = False
        elif ch.isspace():
            pass
        elif ch in {':', '[', ','} or (
            ch == '-' and expect_scalar_start and (index + 1 == length or line[index + 1].isspace())
        ):
            expect_scalar_start = True
        else:
            expect_scalar_start = False
        index += 1

    return line


def _unquote_yaml_scalar(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1].strip()
    return value


def _parse_strict_int(token: str) -> int | None:
    text = token.strip()
    if not INT_LITERAL_RE.fullmatch(text):
        return None
    return int(text)


def _parse_screen_info_file(
    path: Path, rel: str,
) -> tuple[str | None, str | None, list[dict[str, object]], list[str]]:
    """纯标准库解析单个 screen_info YAML，支持单行与多行 pc_rect 列表。"""
    screen_id: str | None = None
    screen_name: str | None = None
    areas: list[dict[str, object]] = []
    errors: list[str] = []

    in_area_list = False
    area_item_indent: int | None = None
    current_area: dict[str, object] | None = None
    collecting_rect = False
    pc_rect_indent = 0
    pc_rect_tokens: list[str] = []

    def finish_multiline_rect() -> None:
        nonlocal collecting_rect, pc_rect_tokens
        if collecting_rect and current_area is not None:
            current_area['pc_rect_tokens'] = list(pc_rect_tokens)
        collecting_rect = False
        pc_rect_tokens = []

    def apply_area_field(key: str, raw_val: str, lineno: int, field_indent: int) -> None:
        nonlocal collecting_rect, pc_rect_indent, pc_rect_tokens
        assert current_area is not None
        if key == 'area_name':
            if current_area['area_name'] is not None:
                errors.append(f'{rel}:{lineno} 同一区域重复定义 area_name')
            current_area['area_name'] = _unquote_yaml_scalar(raw_val)
            current_area['area_name_lineno'] = lineno
        elif key == 'pc_rect':
            if current_area['pc_rect_lineno'] is not None:
                errors.append(f'{rel}:{lineno} 同一区域重复定义 pc_rect')
                return
            current_area['pc_rect_lineno'] = lineno
            val = raw_val.strip()
            if not val:
                collecting_rect = True
                pc_rect_indent = field_indent
                pc_rect_tokens = []
            elif val.startswith('[') and val.endswith(']'):
                inner = val[1:-1].strip()
                current_area['pc_rect_tokens'] = [item.strip() for item in inner.split(',')] if inner else []
            else:
                current_area['pc_rect_error'] = f'pc_rect 格式非法：{val}'

    for lineno, raw_line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        cleaned = _strip_yaml_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue

        indent = len(cleaned) - len(cleaned.lstrip(' '))
        stripped = cleaned.strip()

        if collecting_rect:
            if indent >= pc_rect_indent and (stripped == '-' or stripped.startswith('- ')):
                pc_rect_tokens.append(stripped[1:].strip())
                continue
            finish_multiline_rect()

        if indent == 0 and not stripped.startswith('-'):
            in_area_list = False
            area_item_indent = None
            current_area = None
            if ':' in stripped:
                key, raw_val = stripped.split(':', 1)
                key = key.strip()
                if key == 'screen_id':
                    val = _unquote_yaml_scalar(raw_val)
                    if screen_id is not None:
                        errors.append(f'{rel}:{lineno} 重复定义 screen_id')
                    else:
                        screen_id = val
                elif key == 'screen_name':
                    val = _unquote_yaml_scalar(raw_val)
                    if screen_name is not None:
                        errors.append(f'{rel}:{lineno} 重复定义 screen_name')
                    else:
                        screen_name = val
                elif key == 'area_list':
                    in_area_list = True
            continue

        if not in_area_list:
            continue

        is_dash = stripped == '-' or stripped.startswith('- ')
        if is_dash and (area_item_indent is None or indent == area_item_indent):
            if area_item_indent is None:
                area_item_indent = indent
            current_area = {
                'lineno': lineno,
                'area_name': None,
                'area_name_lineno': None,
                'pc_rect_lineno': None,
                'pc_rect_tokens': None,
                'pc_rect_error': None,
            }
            areas.append(current_area)
            rest = stripped[1:].strip()
            if rest and ':' in rest:
                key, raw_val = rest.split(':', 1)
                apply_area_field(key.strip(), raw_val, lineno, indent + 2)
            continue

        if current_area is not None and area_item_indent is not None and indent > area_item_indent:
            if not is_dash and ':' in stripped:
                key, raw_val = stripped.split(':', 1)
                apply_area_field(key.strip(), raw_val, lineno, indent)

    finish_multiline_rect()
    return screen_id, screen_name, areas, errors


@rule
def screen_info_bounds_and_unique_areas(
    root: Path = REPO_DIR, stats: dict[str, int] | None = None,
) -> Iterator[str]:
    """校验 bagel/screen_info/*.yml 的 screen_id、screen_name、area_name 唯一性与 1080p pc_rect 边界。"""
    screen_dir = _plugin_dir(root) / 'screen_info'
    yml_files = sorted(screen_dir.glob('*.yml')) if screen_dir.is_dir() else []
    _record_stat(stats, 'screen_info_files', len(yml_files))

    if not yml_files:
        _record_stat(stats, 'screen_info_areas', 0)
        _record_stat(stats, 'screen_info_rects', 0)
        yield f'{PLUGIN_ID}/screen_info 下未找到任何 .yml 文件'
        return

    seen_screen_ids: dict[str, str] = {}
    seen_screens: dict[str, str] = {}
    total_areas = 0
    parsed_rects = 0

    for path in yml_files:
        rel = _rel(path, root)
        screen_id, screen_name, areas, parse_errors = _parse_screen_info_file(path, rel)
        yield from parse_errors

        if not screen_id:
            yield f'{rel} 缺少有效的 screen_id'
        elif screen_id in seen_screen_ids:
            yield f'{rel} 的 screen_id「{screen_id}」与 {seen_screen_ids[screen_id]} 重复'
        else:
            seen_screen_ids[screen_id] = rel

        if not screen_name:
            yield f'{rel} 缺少有效的 screen_name'
        elif screen_name in seen_screens:
            yield f'{rel} 的 screen_name「{screen_name}」与 {seen_screens[screen_name]} 重复'
        else:
            seen_screens[screen_name] = rel

        seen_areas: dict[str, int] = {}
        for area in areas:
            total_areas += 1
            area_lineno = area['lineno']
            area_name = area['area_name']
            if not isinstance(area_name, str) or not area_name:
                yield f'{rel}:{area_lineno} 区域缺少有效的 area_name'
                area_label = f'第 {area_lineno} 行区域'
            else:
                area_label = f'区域「{area_name}」'
                if area_name in seen_areas:
                    yield f'{rel}:{area["area_name_lineno"]} {area_label}与第 {seen_areas[area_name]} 行重名'
                else:
                    seen_areas[area_name] = int(area['area_name_lineno'])  # type: ignore[arg-type]

            rect_error = area['pc_rect_error']
            rect_lineno = area['pc_rect_lineno']
            rect_tokens = area['pc_rect_tokens']

            if isinstance(rect_error, str):
                yield f'{rel}:{rect_lineno} {area_label} {rect_error}'
                continue
            if rect_lineno is None or not isinstance(rect_tokens, list):
                yield f'{rel}:{area_lineno} {area_label}缺少 pc_rect'
                continue
            if len(rect_tokens) != 4:
                yield f'{rel}:{rect_lineno} {area_label}的 pc_rect 必须包含 4 个整数，实际 {len(rect_tokens)} 项'
                continue

            coords = [_parse_strict_int(token) for token in rect_tokens]
            if any(coord is None for coord in coords):
                yield f'{rel}:{rect_lineno} {area_label}的 pc_rect 含非整数项：{rect_tokens}'
                continue

            parsed_rects += 1
            x1, y1, x2, y2 = (int(c) for c in coords)  # type: ignore[arg-type]
            if not (0 <= x1 < x2 <= SCREEN_WIDTH and 0 <= y1 < y2 <= SCREEN_HEIGHT):
                yield (
                    f'{rel}:{rect_lineno} {area_label}的 pc_rect [{x1}, {y1}, {x2}, {y2}] '
                    f'越界或倒挂（须满足 0 <= x1 < x2 <= {SCREEN_WIDTH} 且 0 <= y1 < y2 <= {SCREEN_HEIGHT}）'
                )

    _record_stat(stats, 'screen_info_areas', total_areas)
    _record_stat(stats, 'screen_info_rects', parsed_rects)

    if total_areas == 0:
        yield f'{PLUGIN_ID}/screen_info 未解析到任何区域定义'
    elif parsed_rects != total_areas:
        yield (
            f'{PLUGIN_ID}/screen_info 解析覆盖不完整：'
            f'共 {total_areas} 个区域，仅解析到 {parsed_rects} 个 pc_rect'
        )


def collect(
    root: Path = REPO_DIR, stats: dict[str, int] | None = None,
) -> list[str]:
    """跑全部检查，返回违规列表。"""
    return [f'[{check.__name__}] {message}' for check in RULES for message in check(root, stats)]


def _format_coverage(stats: dict[str, int]) -> str:
    return (
        f'扫描文本 {stats.get("scanned_text_files", 0)} 文件，'
        f'静态数据 {stats.get("static_data_files", 0)} 文件 / '
        f'red_valuables {stats.get("red_valuables_records", 0)} 条，'
        f'插件源码 AST {stats.get("plugin_py_files", 0)} 文件，'
        f'screen_info {stats.get("screen_info_files", 0)} 文件 / '
        f'{stats.get("screen_info_areas", 0)} 区域 / '
        f'{stats.get("screen_info_rects", 0)} pc_rect'
    )


def main() -> int:
    """命令行入口。"""
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    stats: dict[str, int] = {}
    problems = collect(REPO_DIR, stats)
    for problem in problems:
        print(problem)
    print(f'仓库规则检查：{len(RULES)} 项，违规 {len(problems)} 条（{_format_coverage(stats)}）')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
