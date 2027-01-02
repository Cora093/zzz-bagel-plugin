"""批量评测集的登记、下载与读取（统一 v2 格式）。

评测集打包为本仓库预发布 Release 的附件，不进 git 历史。登记表是 ``tests/datasets.json``，
记录每个专题当前使用的 tag、文件名、解压目录、下载地址、SHA256 与基线。用法::

    python tests/tools/dataset.py list
    python tests/tools/dataset.py download minimap

下载后解压到缓存目录：默认是仓库根的 ``.dataset/``，可通过环境变量 ``BAGEL_DATASET_DIR`` 覆盖。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

ROOT: Path = Path(__file__).resolve().parents[2]
"""插件仓库根目录。"""

REGISTRY: Path = ROOT / 'tests' / 'datasets.json'
"""评测集登记表。"""

REPOSITORY: str = 'Cora093/zzz-bagel-plugin'
"""评测集 Release 所在的仓库。"""

EXPECTED_SCHEMA_VERSION: int = 2
"""当前支持的评测集清单版本号。"""


def cache_root() -> Path:
    """评测集缓存目录。"""
    custom = os.environ.get('BAGEL_DATASET_DIR')
    return Path(custom) if custom else ROOT / '.dataset'


def entry(topic: str) -> dict[str, Any]:
    """读取某个专题的登记项。

    Args:
        topic: 专题名，如 ``minimap``。

    Raises:
        KeyError: 登记表里没有这个专题。
    """
    registry = json.loads(REGISTRY.read_text(encoding='utf-8'))
    return registry[topic]


def _folder(item: dict[str, Any]) -> Path:
    """解压后的目录：优先使用登记项的 ``dir``，否则取压缩包去后缀名。"""
    folder_name = item.get('dir') or Path(item['file']).stem
    return cache_root() / folder_name


def _download_url(item: dict[str, Any]) -> str:
    """返回登记项的下载地址。"""
    url = item.get('url')
    if isinstance(url, str) and url:
        return url
    return f"https://github.com/{REPOSITORY}/releases/download/{item['tag']}/{item['file']}"


def load_manifest(folder: Path) -> dict[str, Any]:
    """读取并校验评测集 v2 清单。

    Raises:
        ValueError: 清单缺失或不是合法的 v2 Schema。
    """
    manifest_path = folder / 'manifest.json'
    if not manifest_path.is_file():
        raise ValueError(f'{folder} 缺少 manifest.json')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if not isinstance(manifest, dict) or manifest.get('schema_version') != EXPECTED_SCHEMA_VERSION:
        raise ValueError(
            f'{manifest_path} 必须是 schema_version={EXPECTED_SCHEMA_VERSION} 的 v2 清单，'
            f'实际为 {manifest.get("schema_version") if isinstance(manifest, dict) else type(manifest).__name__}'
        )
    if not isinstance(manifest.get('samples'), list):
        raise ValueError(f'{manifest_path} 缺少合法的 samples 数组')
    return manifest


def dataset_dir(topic: str) -> Path | None:
    """已下载且版本匹配的评测集目录；未下载或清单版本不对时返回 None。"""
    folder = _folder(entry(topic))
    manifest_path = folder / 'manifest.json'
    if not manifest_path.is_file():
        return None
    try:
        load_manifest(folder)
    except (ValueError, json.JSONDecodeError):
        return None
    return folder


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as file:
        for block in iter(lambda: file.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def download(topic: str) -> Path:
    """下载、校验 SHA256 并解压 v2 评测集，已存在时直接返回。

    Raises:
        ValueError: 下载文件的 SHA256 与登记表不一致，或解压后缺少合法的 v2 清单。
    """
    existing = dataset_dir(topic)
    if existing is not None:
        return existing
    item = entry(topic)
    root = cache_root()
    root.mkdir(parents=True, exist_ok=True)
    archive = root / item['file']
    url = _download_url(item)
    print(f'下载 {url}')
    with urllib.request.urlopen(url) as response, archive.open('wb') as file:
        shutil.copyfileobj(response, file)
    actual = _sha256(archive)
    if actual != item['sha256']:
        archive.unlink(missing_ok=True)
        raise ValueError(f'{item["file"]} 的 SHA256 不一致：{actual}')
    try:
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(root)
    finally:
        archive.unlink(missing_ok=True)
    folder = dataset_dir(topic)
    if folder is None:
        raise ValueError(f'{item["file"]} 解压后缺少合法的 v{EXPECTED_SCHEMA_VERSION} manifest.json')
    return folder


def main(argv: list[str]) -> int:
    if len(argv) >= 1 and argv[0] == 'list':
        registry = json.loads(REGISTRY.read_text(encoding='utf-8'))
        for topic, item in registry.items():
            state = '已下载' if dataset_dir(topic) else '未下载'
            print(f"{topic}\t{item['tag']}\t{item.get('samples', '?')} 个样本\t{state}")
        return 0
    if len(argv) == 2 and argv[0] == 'download':
        print(download(argv[1]))
        return 0
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
