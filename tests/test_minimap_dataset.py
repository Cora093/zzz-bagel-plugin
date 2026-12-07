"""批量小地图评测集的管理单测与回归测试。

未下载评测集时，回归测试自动跳过，默认测试与 CI 不依赖评测集。
下载命令：``python tests/tools/dataset.py download minimap``。
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest

from .tools import dataset, eval_minimap


def _make_zip(name: str) -> bytes:
    """构造最小评测集压缩包，含 ``<name>/manifest.json``。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_STORED) as bundle:
        bundle.writestr(f'{name}/manifest.json', json.dumps({'name': name, 'samples': []}))
    return buffer.getvalue()


def test_registry_entry_and_missing_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """登记表可读出 minimap 条目，空缓存目录下 ``dataset_dir`` 返回 None。"""
    monkeypatch.setenv('BAGEL_DATASET_DIR', str(tmp_path))
    item = dataset.entry('minimap')
    assert item['tag'].startswith('dataset-')
    assert not item['tag'].startswith('v')
    assert item['file'].endswith('.zip')
    assert len(item['sha256']) == 64
    assert dataset.dataset_dir('minimap') is None


def test_download_verifies_sha256_and_extracts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """下载成功时校验 SHA256 并解压，校验失败时删除坏包并抛错。"""
    payload = _make_zip('demo-1')
    digest = hashlib.sha256(payload).hexdigest()
    registry_path = tmp_path / 'datasets.json'
    registry_path.write_text(
        json.dumps({'demo': {'tag': 'dataset-demo-1', 'file': 'demo-1.zip', 'sha256': digest}}),
        encoding='utf-8',
    )
    cache_dir = tmp_path / 'cache'
    monkeypatch.setattr(dataset, 'REGISTRY', registry_path)
    monkeypatch.setenv('BAGEL_DATASET_DIR', str(cache_dir))

    monkeypatch.setattr(dataset.urllib.request, 'urlopen', lambda url: io.BytesIO(b'corrupted'))
    with pytest.raises(ValueError, match='SHA256'):
        dataset.download('demo')
    assert not (cache_dir / 'demo-1.zip').exists()

    monkeypatch.setattr(dataset.urllib.request, 'urlopen', lambda url: io.BytesIO(payload))
    folder = dataset.download('demo')
    assert folder == cache_dir / 'demo-1'
    assert (folder / 'manifest.json').is_file()
    assert not (cache_dir / 'demo-1.zip').exists()
    assert dataset.dataset_dir('demo') == folder


def test_minimap_dataset_keeps_baseline() -> None:
    """已下载 minimap 评测集时，各图定位命中率与朝向误差不得低于登记表基线。"""
    folder = dataset.dataset_dir('minimap')
    if folder is None:
        pytest.skip('未下载 minimap 评测集：运行 python tests/tools/dataset.py download minimap')

    baseline: dict[str, dict[str, float | int | None]] = dataset.entry('minimap')['baseline']
    report = eval_minimap.evaluate(folder)
    for map_id, expected in baseline.items():
        actual = report['maps'][map_id]
        assert actual['locate'] == expected['locate'], map_id
        assert actual['heading'] == expected['heading'], map_id
        assert actual['track_hit'] >= expected['track_hit'], (map_id, actual)
        assert actual['global_hit'] >= expected['global_hit'], (map_id, actual)
        assert actual['heading_mean'] <= expected['heading_mean'] + 0.05, (map_id, actual)
        assert actual['heading_p95'] <= expected['heading_p95'] + 0.1, (map_id, actual)
        assert actual['heading_none'] <= expected['heading_none'], (map_id, actual)
