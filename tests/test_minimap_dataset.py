"""批量小地图 v2 评测集的管理单测、评测器单测与基线回归测试。

未下载评测集时，实包基线回归测试自动跳过，默认测试与 CI 仍完整覆盖下载校验、
v2 Schema 校验、4 块结构化评测逻辑与基线退化拦截断言。
下载命令：``python tests/tools/dataset.py download minimap``。
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from .tools import dataset, eval_minimap


def _make_v2_zip(folder_name: str, manifest: dict[str, Any] | None = None) -> bytes:
    """构造最小 v2 评测集压缩包，含 ``<folder_name>/manifest.json``。"""
    payload = manifest if manifest is not None else {
        'schema_version': 2,
        'version': folder_name,
        'samples': [],
        'sequences': [],
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_STORED) as bundle:
        bundle.writestr(f'{folder_name}/manifest.json', json.dumps(payload, ensure_ascii=False))
    return buffer.getvalue()


def _write_dummy_webp(path: Path, fill: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.full((201, 201, 3), fill, dtype=np.uint8)
    Image.fromarray(arr).save(path, format='WEBP', lossless=True)


def assert_baseline(report: dict[str, Any], baseline: dict[str, Any]) -> None:
    """校验 v2 评测报告未低于登记表基线（含定位、朝向与无图负例防退化）。"""
    assert report['schema_version'] == 2

    for map_id, expected in baseline['maps'].items():
        loc = report['locate']['by_map'][map_id]
        hd = report['heading']['by_map'][map_id]
        assert loc['count'] == expected['locate'], (map_id, loc)
        assert loc['hard'] == expected['hard'], (map_id, loc)
        assert loc['track_hit'] >= expected['track_hit'], (map_id, loc)
        assert loc['global_hit'] >= expected['global_hit'], (map_id, loc)
        if expected['hard_track_hit'] is not None:
            assert loc['hard_track_hit'] is not None
            assert loc['hard_track_hit'] >= expected['hard_track_hit'], (map_id, loc)

        assert hd['count'] == expected['heading'], (map_id, hd)
        assert hd['mean'] is not None and hd['mean'] <= expected['heading_mean'] + 0.05, (map_id, hd)
        assert hd['p95'] is not None and hd['p95'] <= expected['heading_p95'] + 0.1, (map_id, hd)
        assert hd['none_rate'] is not None and hd['none_rate'] <= expected['heading_none'], (map_id, hd)

    neg_expected = baseline['negatives']
    neg_actual = report['negatives']
    assert neg_actual['count'] == neg_expected['count'], neg_actual
    assert neg_actual['false_accept'] <= neg_expected['false_accept'], neg_actual
    for map_id, map_exp in neg_expected.get('by_map', {}).items():
        map_act = neg_actual['by_map'][map_id]
        assert map_act['count'] == map_exp['count'], (map_id, map_act)
        assert map_act['false_accept'] <= map_exp['false_accept'], (map_id, map_act)


def test_registry_entry_and_missing_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """登记表可读出 v2 minimap 条目，空缓存目录下 ``dataset_dir`` 返回 None。"""
    monkeypatch.setenv('BAGEL_DATASET_DIR', str(tmp_path))
    item = dataset.entry('minimap')
    assert item['schema_version'] == 2
    assert item['tag'].startswith('dataset-')
    assert not item['tag'].startswith('v')
    assert item['file'].endswith('.zip')
    assert item['dir'] == 'minimap-v2'
    assert item['url'].endswith(f"/{item['tag']}/{item['file']}")
    assert len(item['sha256']) == 64
    assert item['samples'] == 902
    assert 'maps' in item['baseline'] and 'negatives' in item['baseline']
    assert dataset.dataset_dir('minimap') is None


def test_download_verifies_sha256_and_extracts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """下载成功时校验 SHA256 与 v2 清单并解压；坏包或旧版 v1 清单必须拒绝。"""
    payload = _make_v2_zip('demo-v2')
    digest = hashlib.sha256(payload).hexdigest()
    legacy_payload = _make_v2_zip('legacy-v1', manifest={'name': 'legacy-v1', 'samples': []})
    legacy_digest = hashlib.sha256(legacy_payload).hexdigest()

    registry_path = tmp_path / 'datasets.json'
    registry_path.write_text(
        json.dumps({
            'demo': {
                'schema_version': 2,
                'tag': 'dataset-demo-v2',
                'file': 'demo-v2.zip',
                'dir': 'demo-v2',
                'url': 'https://example.invalid/dataset-demo-v2/demo-v2.zip',
                'sha256': digest,
            },
            'legacy': {
                'schema_version': 2,
                'tag': 'dataset-legacy-v1',
                'file': 'legacy-v1.zip',
                'dir': 'legacy-v1',
                'sha256': legacy_digest,
            },
        }),
        encoding='utf-8',
    )
    cache_dir = tmp_path / 'cache'
    monkeypatch.setattr(dataset, 'REGISTRY', registry_path)
    monkeypatch.setenv('BAGEL_DATASET_DIR', str(cache_dir))

    # 1. SHA256 不一致：拒绝并删除坏压缩包
    monkeypatch.setattr(dataset.urllib.request, 'urlopen', lambda url: io.BytesIO(b'corrupted'))
    with pytest.raises(ValueError, match='SHA256'):
        dataset.download('demo')
    assert not (cache_dir / 'demo-v2.zip').exists()

    # 2. 旧版非 v2 manifest：解压后拒绝并使 dataset_dir 返回 None
    monkeypatch.setattr(dataset.urllib.request, 'urlopen', lambda url: io.BytesIO(legacy_payload))
    with pytest.raises(ValueError, match='v2'):
        dataset.download('legacy')
    assert dataset.dataset_dir('legacy') is None

    # 3. 合法 v2 包：校验通过、解压成功并清理临时 zip
    seen_urls: list[str] = []

    def _open_valid(url: str) -> io.BytesIO:
        seen_urls.append(url)
        return io.BytesIO(payload)

    monkeypatch.setattr(dataset.urllib.request, 'urlopen', _open_valid)
    folder = dataset.download('demo')
    assert seen_urls == ['https://example.invalid/dataset-demo-v2/demo-v2.zip']
    assert folder == cache_dir / 'demo-v2'
    assert (folder / 'manifest.json').is_file()
    assert not (cache_dir / 'demo-v2.zip').exists()
    assert dataset.dataset_dir('demo') == folder


@pytest.mark.parametrize(
    'bad_manifest,pattern',
    [
        ({'name': 'minimap-1', 'samples': []}, 'schema_version'),
        ({'schema_version': 1, 'version': 'minimap-1', 'samples': []}, 'schema_version'),
        ({'schema_version': 2, 'version': '', 'samples': []}, 'version'),
        (
            {
                'schema_version': 2,
                'version': 'bad-dup',
                'samples': [
                    {
                        'id': 's1', 'file': 'images/a.webp', 'map': '黑水基地',
                        'has_minimap': False, 'heading': None, 'locate': None, 'tags': ['no_minimap'],
                    },
                    {
                        'id': 's1', 'file': 'images/b.webp', 'map': '黑水基地',
                        'has_minimap': False, 'heading': None, 'locate': None, 'tags': ['no_minimap'],
                    },
                ],
                'sequences': [],
            },
            '重复',
        ),
        (
            {
                'schema_version': 2,
                'version': 'bad-neg',
                'samples': [
                    {
                        'id': 'n1', 'file': 'images/n1.webp', 'map': '黑水基地',
                        'has_minimap': False, 'heading': 12.0, 'locate': None, 'tags': ['no_minimap'],
                    },
                ],
                'sequences': [],
            },
            '无图负例',
        ),
        (
            {
                'schema_version': 2,
                'version': 'bad-bool',
                'samples': [
                    {
                        'id': 'h1', 'file': 'images/h1.webp', 'map': '黑水基地',
                        'has_minimap': True, 'heading': True, 'locate': None, 'tags': ['heading'],
                    },
                ],
                'sequences': [],
            },
            'heading',
        ),
    ],
)
def test_v2_manifest_validation_rejects_invalid_schemas(
    bad_manifest: dict[str, Any], pattern: str,
) -> None:
    """v2 清单校验器必须拒绝旧版 schema、重复 ID、冲突负例与非法字段类型。"""
    with pytest.raises(ValueError, match=pattern):
        eval_minimap.validate_manifest(bad_manifest)


def test_evaluate_v2_heading_negatives_locate_and_sequences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """纯临时夹具覆盖 4 块输出：朝向正例、无图负例误出角、定位普通/难例与连续序列。"""
    folder = tmp_path / 'mini-v2'
    fills = {
        'h1': 10,   # 正例：误差 2°
        'h2': 20,   # 正例：误差 35°（同时计入 gt15、gt30）
        'h3': 30,   # 正例：拒答 None
        'n1': 40,   # 负例：正确拒答 None
        'n2': 50,   # 负例：误出角 false_accept
        'l1': 60,   # 定位普通：追踪命中 + 全图命中
        'l2': 70,   # 定位普通：未命中
        'l3': 80,   # 定位难例：追踪命中 + 全图命中
        's1': 90,   # 序列帧 1：角 10°
        's2': 100,  # 序列帧 2：角 25°（相邻跳变 15°）
    }
    for sid, fill in fills.items():
        _write_dummy_webp(folder / 'images' / f'{sid}.webp', fill)

    manifest = {
        'schema_version': 2,
        'version': 'mini-v2',
        'samples': [
            {
                'id': 'h1', 'file': 'images/h1.webp', 'map': '黑水基地',
                'has_minimap': True, 'heading': 100.0, 'locate': None, 'tags': ['heading', 'human_labeled'],
            },
            {
                'id': 'h2', 'file': 'images/h2.webp', 'map': '黑水基地',
                'has_minimap': True, 'heading': 10.0, 'locate': None, 'tags': ['heading', 'human_labeled'],
            },
            {
                'id': 'h3', 'file': 'images/h3.webp', 'map': '城郊幻境',
                'has_minimap': True, 'heading': 0.0, 'locate': None, 'tags': ['heading', 'auto_labeled'],
            },
            {
                'id': 'n1', 'file': 'images/n1.webp', 'map': '雅努斯幻境',
                'has_minimap': False, 'heading': None, 'locate': None, 'tags': ['no_minimap'],
            },
            {
                'id': 'n2', 'file': 'images/n2.webp', 'map': '黑水基地',
                'has_minimap': False, 'heading': None, 'locate': None, 'tags': ['no_minimap'],
            },
            {
                'id': 'l1', 'file': 'images/l1.webp', 'map': '黑水基地',
                'has_minimap': True, 'heading': None,
                'locate': {'layer': '黑水基地/L1', 'x': 100, 'y': 200, 'hard': False},
                'tags': ['locate'],
            },
            {
                'id': 'l2', 'file': 'images/l2.webp', 'map': '黑水基地',
                'has_minimap': True, 'heading': None,
                'locate': {'layer': '黑水基地/L1', 'x': 100, 'y': 200, 'hard': False},
                'tags': ['locate'],
            },
            {
                'id': 'l3', 'file': 'images/l3.webp', 'map': '黑水基地',
                'has_minimap': True, 'heading': None,
                'locate': {'layer': '黑水基地/L1', 'x': 300, 'y': 400, 'hard': True},
                'tags': ['locate', 'hard'],
            },
        ],
        'sequences': [
            {
                'id': 'seq-01',
                'map': '黑水基地',
                'frames': [
                    {'file': 'images/s1.webp', 'has_minimap': True, 'heading': 12.0},
                    {'file': 'images/s2.webp', 'has_minimap': True, 'heading': 25.0},
                ],
            },
        ],
    }
    (folder / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')

    angle_by_fill: dict[int, float | None] = {
        10: 102.0,
        20: 45.0,
        30: None,
        40: None,
        50: 58.0,
        90: 10.0,
        100: 25.0,
    }

    def fake_analyze(rgb: np.ndarray) -> tuple[None, None, float | None]:
        return None, None, angle_by_fill[int(rgb[0, 0, 0])]

    @dataclass
    class FakeLayer:
        name: str

        def locate(
            self, rgb: np.ndarray, label: tuple[int, int], near_radius: int,
        ) -> tuple[float, tuple[float, float]] | None:
            del near_radius
            fill = int(rgb[0, 0, 0])
            if fill == 60:
                return 0.9, (float(label[0]) + 1.0, float(label[1]))
            if fill == 80:
                return 0.9, (float(label[0]), float(label[1]) + 2.0)
            return None

    class FakeMulti:
        def __init__(self, layers: list[FakeLayer]) -> None:
            self._layer = layers[0]

        def lock_map(self, map_id: str) -> None:
            del map_id

        def locate(self, rgb: np.ndarray) -> tuple[FakeLayer, float, tuple[float, float]] | None:
            fill = int(rgb[0, 0, 0])
            if fill == 60:
                return self._layer, 0.9, (101.0, 200.0)
            if fill == 80:
                return self._layer, 0.9, (300.0, 402.0)
            return None

    monkeypatch.setattr(eval_minimap, 'analyze', fake_analyze)
    monkeypatch.setattr(eval_minimap, 'load_map_locators', lambda: [FakeLayer('黑水基地/L1')])
    monkeypatch.setattr(eval_minimap, 'MultiMapLocator', FakeMulti)

    report = eval_minimap.evaluate(folder)

    # 1. 朝向正例
    hd_all = report['heading']['overall']
    assert hd_all['count'] == 3
    assert hd_all['valid'] == 2
    assert hd_all['none_count'] == 1
    assert hd_all['none_rate'] == round(1 / 3, 4)
    assert hd_all['mean'] == 18.5
    assert hd_all['max'] == 35.0
    assert hd_all['gt15'] == 1
    assert hd_all['gt30'] == 1

    # 2. 无图负例
    neg = report['negatives']
    assert neg['count'] == 2
    assert neg['correct_reject'] == 1
    assert neg['false_accept'] == 1
    assert neg['false_accept_ids'] == ['n2']
    assert neg['by_map']['雅努斯幻境']['false_accept'] == 0
    assert neg['by_map']['黑水基地']['false_accept_ids'] == ['n2']

    # 3. 定位
    loc = report['locate']['by_map']['黑水基地']
    assert loc['count'] == 2
    assert loc['track_hit'] == 0.5
    assert loc['global_hit'] == 0.5
    assert loc['hard'] == 1
    assert loc['hard_track_hit'] == 1.0
    assert loc['hard_global_hit'] == 1.0

    # 4. 连续序列
    seq = report['sequences']
    assert seq['skipped'] is False
    assert seq['count'] == 1
    assert seq['items'][0]['id'] == 'seq-01'
    assert seq['items'][0]['heading_mean'] == 1.0
    assert seq['items'][0]['max_step_deg'] == 15.0

    # 空 sequences 时自动跳过
    manifest['sequences'] = []
    (folder / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
    report_no_seq = eval_minimap.evaluate(folder)
    assert report_no_seq['sequences'] == {'count': 0, 'skipped': True, 'items': []}


def test_baseline_gate_rejects_regressions() -> None:
    """基线门禁必须拦截无图负例误出角恶化、定位命中下降与朝向退化。"""
    baseline = {
        'maps': {
            '黑水基地': {
                'locate': 10,
                'track_hit': 0.9,
                'global_hit': 0.9,
                'hard': 2,
                'hard_track_hit': 0.5,
                'heading': 20,
                'heading_mean': 2.5,
                'heading_p95': 7.0,
                'heading_none': 0.0,
            },
        },
        'negatives': {
            'count': 8,
            'false_accept': 1,
            'by_map': {'黑水基地': {'count': 7, 'false_accept': 1}},
        },
    }
    good_report = {
        'schema_version': 2,
        'locate': {
            'by_map': {
                '黑水基地': {
                    'count': 10, 'track_hit': 0.9, 'global_hit': 0.9,
                    'hard': 2, 'hard_track_hit': 0.5, 'hard_global_hit': 0.5,
                },
            },
        },
        'heading': {
            'by_map': {
                '黑水基地': {
                    'count': 20, 'mean': 2.5, 'p95': 7.0, 'none_rate': 0.0,
                },
            },
        },
        'negatives': {
            'count': 8,
            'correct_reject': 7,
            'false_accept': 1,
            'false_accept_ids': ['negative-00003'],
            'by_map': {
                '黑水基地': {'count': 7, 'correct_reject': 6, 'false_accept': 1, 'false_accept_ids': ['negative-00003']},
            },
        },
    }
    assert_baseline(good_report, baseline)

    # 1. 无图负例误出角从 1 恶化到 2，必须报错
    bad_neg = json.loads(json.dumps(good_report))
    bad_neg['negatives']['false_accept'] = 2
    with pytest.raises(AssertionError):
        assert_baseline(bad_neg, baseline)

    # 2. 定位追踪命中率下降，必须报错
    bad_loc = json.loads(json.dumps(good_report))
    bad_loc['locate']['by_map']['黑水基地']['track_hit'] = 0.8
    with pytest.raises(AssertionError):
        assert_baseline(bad_loc, baseline)

    # 3. 朝向均值恶化超过 0.05 容差，必须报错
    bad_hd = json.loads(json.dumps(good_report))
    bad_hd['heading']['by_map']['黑水基地']['mean'] = 2.6
    with pytest.raises(AssertionError):
        assert_baseline(bad_hd, baseline)


def test_minimap_dataset_keeps_baseline() -> None:
    """已下载 minimap v2 评测集时，各图定位、朝向与无图负例均不得低于登记表基线。"""
    folder = dataset.dataset_dir('minimap')
    if folder is None:
        pytest.skip('未下载 minimap 评测集：运行 python tests/tools/dataset.py download minimap')

    baseline = dataset.entry('minimap')['baseline']
    report = eval_minimap.evaluate(folder)
    assert_baseline(report, baseline)
