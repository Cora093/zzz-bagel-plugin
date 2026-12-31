"""仓库规则检查的 pytest 入口与 4 条新机械规则的正反向单测夹具。

规则脚本本身在 ``tests/tools/check_repo_rules.py``，CI 直接跑那个脚本。
本文件自身也在 ``no_local_paths_anywhere`` 扫描范围内，所有假路径样本均在运行期拼接生成。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from types import ModuleType

import pytest


def _load_rules_module() -> ModuleType:
    path = Path(__file__).resolve().parent / 'tools' / 'check_repo_rules.py'
    spec = importlib.util.spec_from_file_location('check_repo_rules', path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RULES = _load_rules_module()


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    return path


def _write_json(path: Path, payload: object) -> Path:
    return _write(path, json.dumps(payload, ensure_ascii=False, indent=2) + '\n')


def test_repo_rules() -> None:
    """真实仓库全部规则零违规，且各覆盖计数均大于零。"""
    stats: dict[str, int] = {}
    assert RULES.collect(RULES.REPO_DIR, stats) == []
    assert stats['scanned_text_files'] > 0
    assert stats['static_data_files'] >= 1
    assert stats['red_valuables_records'] > 0
    assert stats['plugin_py_files'] > 0
    assert stats['screen_info_files'] > 0
    assert stats['screen_info_areas'] > 0
    assert stats['screen_info_rects'] == stats['screen_info_areas']


# ── 规则 1：no_local_paths_anywhere ─────────────────────────────────────────


def test_no_local_paths_anywhere_pass_and_skip_binary(tmp_path: Path) -> None:
    """合法 URL、相对路径、正则转义序列、二进制与豁免文件均不误报。"""
    _write(
        tmp_path / 'README.md',
        '访问 https://github.com/Cora093/zzz-bagel-plugin 或 https://example.invalid/a/b/c\n'
        '查看 [文档](docs/a/b/c.md) 或相对路径 ./a/b/c 与 a/b/c.md\n',
    )
    _write(
        tmp_path / 'regex_sample.py',
        'PAT_1 = r"\\\\s\\\\d"\n'
        'PAT_2 = r"\\\\d\\\\w"\n',
    )
    _write(tmp_path / '.gitignore', '.' + 'debug' + '/\n')
    # 含 NUL 字节的二进制文件应跳过，即便内部出现疑似路径字节序列。
    binary_sample = b'\x00' + ('C' + ':' + '\\' + 'Temp\\raw.bin').encode('utf-8')
    (tmp_path / 'sample.dat').write_bytes(binary_sample)

    stats: dict[str, int] = {}
    assert list(RULES.no_local_paths_anywhere(tmp_path, stats)) == []
    assert stats['scanned_text_files'] == 2


def test_no_local_paths_anywhere_rejects_all_local_path_kinds(tmp_path: Path) -> None:
    """覆盖 Windows 盘符、正反斜杠 UNC、macOS/Linux、WSL、大小写 Git Bash 与 .debug 产物路径。"""
    samples = {
        'win_bs.txt': 'path = "' + 'C' + ':' + '\\' + 'Work\\demo.txt"\n',
        'win_fs.txt': 'path = "' + 'D' + ':' + '/work/demo.txt"\n',
        'unc_bs.txt': 'share = "' + '\\' * 2 + 'fileserver' + '\\' + 'share\\a.txt"\n',
        'unc_fs.txt': 'share = "' + '/' * 2 + 'fileserver' + '/share/a.txt"\n',
        'macos.txt': 'dir = "' + '/' + 'Users' + '/alice/project"\n',
        'linux.txt': 'dir = "' + '/' + 'home' + '/bob/project"\n',
        'wsl.txt': 'dir = "' + '/' + 'mnt' + '/c/project"\n',
        'git_bash_code.txt': 'dir = "' + '/' + 'c' + '/code/project"\n',
        'git_bash_foo.txt': 'dir = "' + '/' + 'c' + '/foo/bar"\n',
        'git_bash_proj.txt': 'dir = "' + '/' + 'd' + '/project/x"\n',
        'git_bash_upper.txt': 'dir = "' + '/' + 'C' + '/' + 'Users' + '/me"\n',
        'debug_out.txt': 'shot = "' + '.' + 'debug' + '/frame.png"\n',
    }
    for name, content in samples.items():
        _write(tmp_path / name, content)

    violations = list(RULES.no_local_paths_anywhere(tmp_path))
    assert len(violations) == len(samples)
    for name in samples:
        assert any(v.startswith(f'{name}:1 ') for v in violations), f'未拦截 {name}: {violations}'


def test_no_local_paths_anywhere_fails_on_empty_repo(tmp_path: Path) -> None:
    """空目录扫描文本数为 0 时必须报错，防止空跑假绿。"""
    violations = list(RULES.no_local_paths_anywhere(tmp_path))
    assert any('未扫描到任何文本文件' in v for v in violations)


def test_tracked_files_git_errors_return_readable_violations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """git ls-files 不可用或失败时返回可读违规，不抛未捕获异常。"""
    _write(tmp_path / '.git', 'gitdir: fake\n')

    def raise_missing(*args: object, **kwargs: object) -> object:
        raise FileNotFoundError('git not found')

    monkeypatch.setattr(RULES.subprocess, 'run', raise_missing)
    v1 = list(RULES.no_local_paths_anywhere(tmp_path))
    v2 = list(RULES.static_data_schema(tmp_path))
    assert any('未找到 git 可执行文件' in v for v in v1)
    assert any('未找到 git 可执行文件' in v for v in v2)

    def raise_called_error(*args: object, **kwargs: object) -> object:
        raise subprocess.CalledProcessError(128, ['git'], stderr=b'fatal: dubious ownership')

    monkeypatch.setattr(RULES.subprocess, 'run', raise_called_error)
    v3 = list(RULES.no_local_paths_anywhere(tmp_path))
    v4 = list(RULES.static_data_schema(tmp_path))
    assert any('退出码 128' in v and 'dubious ownership' in v for v in v3)
    assert any('退出码 128' in v and 'dubious ownership' in v for v in v4)


# ── 规则 2：static_data_schema ──────────────────────────────────────────────


def test_static_data_schema_valid(tmp_path: Path) -> None:
    """合法 red_valuables.json 与额外合法纯 JSON 均通过，并记录覆盖计数。"""
    _write_json(
        tmp_path / 'bagel' / 'data' / 'red_valuables.json',
        [
            {'name': '纯金冰淇淋', 'value': 3000000, 'map': ''},
            {'name': '金摆件·布思考', 'value': 1000000, 'map': '城郊幻境'},
            {'name': '金摆件·招财纳福', 'value': 1000000, 'map': '拉力'},
        ],
    )
    _write_json(tmp_path / 'bagel' / 'data' / 'extra.json', {'version': 1})

    stats: dict[str, int] = {}
    assert list(RULES.static_data_schema(tmp_path, stats)) == []
    assert stats['static_data_files'] == 2
    assert stats['red_valuables_records'] == 3


def test_static_data_schema_rejects_bad_files_and_invalid_records(tmp_path: Path) -> None:
    """拦截非 JSON、外链、缺失文件、非法字段、bool 伪装 int、错序、非法地图枚举与 NFKC 碰撞。"""
    # 1) 缺失 red_valuables.json
    assert any('未找到必需的静态数据文件' in v for v in RULES.static_data_schema(tmp_path))

    # 2) 非 JSON 文件（含嵌套目录）+ 外链（含大写与 \u 转义）+ 非法 red_valuables 记录
    (tmp_path / 'bagel' / 'data').mkdir(parents=True, exist_ok=True)
    (tmp_path / 'bagel' / 'data' / 'dump.zip').write_bytes(b'PK\x03\x04')
    _write(tmp_path / 'bagel' / 'data' / 'map_markers' / 'note.txt', 'bad\n')
    _write_json(tmp_path / 'bagel' / 'data' / 'links.json', {'src': 'https://example.invalid/a'})
    _write_json(
        tmp_path / 'bagel' / 'data' / 'map_markers' / 'upper.json',
        {'src': 'HTTP://example.invalid/b'},
    )
    _write(
        tmp_path / 'bagel' / 'data' / 'escaped_link.json',
        '{"nested": [{"u": "https\\u003a//example.invalid/c"}]}\n',
    )
    _write_json(
        tmp_path / 'bagel' / 'data' / 'red_valuables.json',
        [
            {'name': '测试物品（甲）', 'value': 200000, 'map': ''},
            {'name': '测试物品(甲)', 'value': 300000, 'map': '未知地图'},
            {'name': '测试物品（甲）', 'value': 200000, 'map': ''},
            {'name': '布尔价值', 'value': True, 'map': '黑水基地'},
            {'name': '  首尾空白  ', 'value': 0, 'map': '雅努斯幻境'},
            {'name': '多余字段', 'value': 100000, 'map': '', 'extra': 1},
        ],
    )
    _write(tmp_path / 'bagel' / 'data' / 'broken.json', '{bad json')

    violations = list(RULES.static_data_schema(tmp_path))
    assert any('dump.zip' in v and '不是 .json' in v for v in violations)
    assert any('map_markers/note.txt' in v and '不是 .json' in v for v in violations)
    assert any('links.json' in v and 'http(s)://' in v for v in violations)
    assert any('map_markers/upper.json' in v and 'http(s)://' in v for v in violations)
    assert any('escaped_link.json' in v and 'JSON 转义形式' in v for v in violations)
    assert any('broken.json' in v and '不是合法 JSON' in v for v in violations)
    assert any('NFKC 归一化碰撞' in v for v in violations)
    assert any('name 重复' in v for v in violations)
    assert any('高于前一项' in v for v in violations)
    assert any('map 不在允许枚举内' in v for v in violations)
    assert any('正整数（且非 bool）' in v for v in violations)
    assert any('首尾空白' in v for v in violations)
    assert any('严格仅包含 name、value、map' in v for v in violations)


# ── 规则 3：plugin_self_contained ───────────────────────────────────────────


def test_plugin_self_contained_pass_including_defs_fallback(tmp_path: Path) -> None:
    """defs.py 兼容兜底与 docstring 中的路径说明允许，普通业务代码通过。"""
    _write(
        tmp_path / 'bagel' / 'defs.py',
        '"""文档说明里提 plugin_data/ 和 plugins/ 不算代码字面量。"""\n'
        'from pathlib import Path\n'
        'from one_dragon.utils import os_utils\n'
        'PLUGIN_DIR = Path(__file__).resolve().parent\n'
        'def get_data():\n'
        '    """旧版回退到 plugin_data/<APP_ID>。"""\n'
        "    return Path(os_utils.get_path_under_work_dir('plugin_data', 'bagel'))\n",
    )
    _write(
        tmp_path / 'bagel' / 'app.py',
        'from .defs import PLUGIN_DIR\n'
        "ASSET = PLUGIN_DIR / 'assets' / 'map.png'\n",
    )

    stats: dict[str, int] = {}
    assert list(RULES.plugin_self_contained(tmp_path, stats)) == []
    assert stats['plugin_py_files'] == 2


def test_plugin_self_contained_rejects_cwd_literals_and_workdir(tmp_path: Path) -> None:
    """拦截 cwd/getcwd、硬编码路径字面量（含 f-string 片段）与非 defs.py 调用 get_path_under_work_dir。"""
    assert any('未扫描到任何 .py' in v for v in RULES.plugin_self_contained(tmp_path))

    _write(
        tmp_path / 'bagel' / 'bad.py',
        'import os\n'
        'from os import getcwd\n'
        'from os import getcwd as current_dir\n'
        'from pathlib import Path\n'
        'from one_dragon.utils import os_utils\n'
        'from one_dragon.utils.os_utils import get_path_under_work_dir\n'
        'a = Path.cwd()\n'
        'b = os.getcwd()\n'
        'b1 = getcwd()\n'
        'b2 = current_dir()\n'
        "c = 'plugins/bagel/foo.png'\n"
        "d = f'plugin_data/{a}/x.json'\n"
        "e = 'assets/template/bagel/icon.png'\n"
        "f = os_utils.get_path_under_work_dir('plugin_data', 'bagel')\n"
        "g = get_path_under_work_dir('plugin_data', 'bagel')\n",
    )

    violations = list(RULES.plugin_self_contained(tmp_path))
    assert any('.cwd()' in v for v in violations)
    assert any('.getcwd()' in v for v in violations)
    assert any('禁止调用 getcwd()' in v for v in violations)
    assert any('禁止导入 getcwd' in v for v in violations)
    assert any('「plugins/」' in v for v in violations)
    assert any('「plugin_data/」' in v for v in violations)
    assert any('「assets/template/bagel」' in v for v in violations)
    assert any('禁止引用 get_path_under_work_dir' in v for v in violations)
    assert any('禁止使用 get_path_under_work_dir' in v for v in violations)


# ── 规则 4：screen_info_bounds_and_unique_areas ─────────────────────────────


def test_screen_info_bounds_and_unique_areas_valid(tmp_path: Path) -> None:
    """同时支持单行与多行 pc_rect 列表及注释行，且准确统计文件/区域/rect 数。"""
    _write(
        tmp_path / 'bagel' / 'screen_info' / 'screen_a.yml',
        'screen_id: screen_a\n'
        'screen_name: 贝果-测试A\n'
        'area_list:\n'
        '# 顶部注释\n'
        '- area_name: 标题\n'
        '  pc_rect:\n'
        '  # 坐标注释\n'
        '  - 0\n'
        '  - 0 # y1\n'
        '  - 1920\n'
        '  - 1080\n'
        '- area_name: 按钮\n'
        '  pc_rect: [100, 200, 300, 400] # 单行注释\n',
    )
    _write(
        tmp_path / 'bagel' / 'screen_info' / 'screen_b.yml',
        'screen_id: screen_b\n'
        'screen_name: 贝果-测试B\n'
        'area_list:\n'
        "- area_name: '含 # 号标题' # 行尾注释\n"
        '  pc_rect: [10, 20, 30, 40]\n',
    )

    stats: dict[str, int] = {}
    assert list(RULES.screen_info_bounds_and_unique_areas(tmp_path, stats)) == []
    assert stats['screen_info_files'] == 2
    assert stats['screen_info_areas'] == 3
    assert stats['screen_info_rects'] == 3


def test_screen_info_bounds_and_unique_areas_rejects_violations(tmp_path: Path) -> None:
    """拦截空目录、重复/缺失 screen_id 与 screen_name、重复 area_name（含撇号注释）、全角数字、越界/倒挂与缺失 pc_rect。"""
    assert any('未找到任何 .yml' in v for v in RULES.screen_info_bounds_and_unique_areas(tmp_path))

    _write(
        tmp_path / 'bagel' / 'screen_info' / 'a.yml',
        'screen_id: dup_id\n'
        'screen_name: 贝果-重名页\n'
        'area_list:\n'
        '- area_name: 重复框\n'
        '  pc_rect: [100, 100, 100, 200]\n'
        '- area_name: 重复框\n'
        '  pc_rect: [0, 0, 1921, 1081]\n'
        "- area_name: player's # c1\n"
        '  pc_rect: [10, 10, 50, 50]\n'
        "- area_name: player's # c2\n"
        '  pc_rect: [60, 10, 100, 50]\n'
        '- area_name: 全角数字框\n'
        '  pc_rect: [０, ０, １０, １０]\n'
        '- area_name: 缺坐标框\n'
        '  text: 无坐标\n',
    )
    _write(
        tmp_path / 'bagel' / 'screen_info' / 'b.yml',
        'screen_id: dup_id\n'
        'screen_name: 贝果-重名页\n'
        'area_list:\n'
        '- area_name: 倒挂框\n'
        '  pc_rect:\n'
        '  - 500\n'
        '  - 400\n'
        '  - 300\n'
        '  - 200\n'
        '- area_name: 非整数框\n'
        '  pc_rect: [10.5, 20, 30, 40]\n'
        '- area_name: 少坐标框\n'
        '  pc_rect: [10, 20, 30]\n',
    )
    _write(
        tmp_path / 'bagel' / 'screen_info' / 'c.yml',
        'screen_id:\n'
        'screen_name:\n'
        'area_list:\n'
        '- area_name:\n'
        '  pc_rect: [-1, 0, 100, 100]\n',
    )

    violations = list(RULES.screen_info_bounds_and_unique_areas(tmp_path))
    assert any('screen_id「dup_id」' in v and '重复' in v for v in violations)
    assert any('c.yml' in v and '缺少有效的 screen_id' in v for v in violations)
    assert any('screen_name「贝果-重名页」' in v and '重复' in v for v in violations)
    assert any('c.yml' in v and '缺少有效的 screen_name' in v for v in violations)
    assert any('缺少有效的 area_name' in v for v in violations)
    assert any('区域「重复框」' in v and '重名' in v for v in violations)
    assert any("区域「player's」" in v and '重名' in v for v in violations)
    assert any('区域「全角数字框」' in v and '含非整数项' in v for v in violations)
    assert any('越界或倒挂' in v and '[100, 100, 100, 200]' in v for v in violations)
    assert any('越界或倒挂' in v and '[0, 0, 1921, 1081]' in v for v in violations)
    assert any('越界或倒挂' in v and '[500, 400, 300, 200]' in v for v in violations)
    assert any('越界或倒挂' in v and '[-1, 0, 100, 100]' in v for v in violations)
    assert any('区域「非整数框」' in v and '含非整数项' in v for v in violations)
    assert any('必须包含 4 个整数' in v for v in violations)
    assert any('区域「缺坐标框」缺少 pc_rect' in v for v in violations)
    assert any('解析覆盖不完整' in v for v in violations)
