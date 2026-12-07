"""批量评测集的登记、下载与读取。

评测集打包为本仓库 Release 的附件，不进 git 历史。登记表是 ``tests/datasets.json``，
记录每个专题当前使用的 tag、文件名、SHA256 和基线。用法::

    python tests/tools/dataset.py list
    python tests/tools/dataset.py download minimap

下载后解压到缓存目录：默认是仓库根的 ``.dataset/``，可以用环境变量 ``BAGEL_DATASET_DIR`` 改。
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
    """解压后的目录：zip 文件名去掉扩展名。"""
    return cache_root() / Path(item['file']).stem


def dataset_dir(topic: str) -> Path | None:
    """已下载的评测集目录；没有下载或版本不对时返回 None。"""
    folder = _folder(entry(topic))
    return folder if (folder / 'manifest.json').is_file() else None


def load_manifest(folder: Path) -> dict[str, Any]:
    """读取评测集清单。"""
    return json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as file:
        for block in iter(lambda: file.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def download(topic: str) -> Path:
    """下载、校验并解压评测集，已存在时直接返回。

    Raises:
        ValueError: 下载文件的 SHA256 与登记表不一致。
    """
    existing = dataset_dir(topic)
    if existing is not None:
        return existing
    item = entry(topic)
    root = cache_root()
    root.mkdir(parents=True, exist_ok=True)
    archive = root / item['file']
    url = f"https://github.com/{REPOSITORY}/releases/download/{item['tag']}/{item['file']}"
    print(f'下载 {url}')
    with urllib.request.urlopen(url) as response, archive.open('wb') as file:
        shutil.copyfileobj(response, file)
    actual = _sha256(archive)
    if actual != item['sha256']:
        archive.unlink()
        raise ValueError(f'{item["file"]} 的 SHA256 不一致：{actual}')
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(root)
    archive.unlink()
    folder = dataset_dir(topic)
    if folder is None:
        raise ValueError(f'{item["file"]} 解压后没有 manifest.json')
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
