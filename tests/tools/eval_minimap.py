"""在小地图 v2 评测集上评估镜头朝向、无图负例、定位与连续序列。

用法::

    python tests/tools/eval_minimap.py [<评测集目录>] [--json <输出文件>]

不给目录时使用 ``tests/tools/dataset.py download minimap`` 下载到缓存目录的版本。

统一输出 4 块指标：

1. 朝向正例（分图与总计）：样本数、均值、P95、最大、>15°、>30°、拒答数与拒答率。
2. 无图负例（总计与分图）：总数、正确拒答、误出角数（false_accept）与样本 ID。
3. 定位（分图与总计）：普通/难例的追踪命中率（误差 <= 3px）与全图命中率（分层正确且误差 <= 5px）。
4. 连续序列：``sequences`` 为空时跳过；填入序列后逐帧评估定位/朝向连贯性。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

ROOT: Path = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if __package__:
    from .dataset import EXPECTED_SCHEMA_VERSION, dataset_dir, load_manifest
else:
    TOOLS: Path = Path(__file__).resolve().parent
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    from dataset import (  # noqa: E402
        EXPECTED_SCHEMA_VERSION,
        dataset_dir,
        load_manifest,
    )

from bagel.vision.map_locator import (  # noqa: E402
    ACCEPT_SCORE,
    NEAR_RADIUS,
    MapLocator,
    MultiMapLocator,
    load_map_locators,
)
from bagel.vision.minimap_angle import analyze  # noqa: E402

TRACK_TOLERANCE: float = 3.0
GLOBAL_TOLERANCE: float = 5.0
REQUIRED_SAMPLE_KEYS: frozenset[str] = frozenset(
    {'id', 'file', 'map', 'has_minimap', 'heading', 'locate', 'tags'}
)
REQUIRED_LOCATE_KEYS: frozenset[str] = frozenset({'layer', 'x', 'y', 'hard'})


def _rgb(folder: Path, file: str) -> np.ndarray:
    with Image.open(folder / file) as image:
        return np.asarray(image.convert('RGB'))


def _angle_error(angle: float, reference: float) -> float:
    return abs((angle - reference + 180.0) % 360.0 - 180.0)


def _quantile(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(len(ordered) * ratio) - 1))]


def validate_manifest(manifest: dict[str, Any]) -> None:
    """严格校验 v2 多任务清单结构，拒绝旧版或非法记录。"""
    if not isinstance(manifest, dict) or manifest.get('schema_version') != EXPECTED_SCHEMA_VERSION:
        raise ValueError(f'评测清单必须声明 schema_version == {EXPECTED_SCHEMA_VERSION}')
    version = manifest.get('version')
    if not isinstance(version, str) or not version.strip():
        raise ValueError('评测清单缺少有效的 version 字符串')
    samples = manifest.get('samples')
    if not isinstance(samples, list):
        raise ValueError('评测清单缺少 samples 数组')
    sequences = manifest.get('sequences', [])
    if not isinstance(sequences, list):
        raise ValueError('评测清单的 sequences 必须是数组')

    seen_ids: set[str] = set()
    for index, sample in enumerate(samples):
        if not isinstance(sample, dict) or not REQUIRED_SAMPLE_KEYS.issubset(sample.keys()):
            raise ValueError(f'第 {index} 条样本缺少必需字段：{sorted(REQUIRED_SAMPLE_KEYS)}')
        sid = sample['id']
        if not isinstance(sid, str) or not sid or sid in seen_ids:
            raise ValueError(f'样本 ID 非法或重复：{sid!r}')
        seen_ids.add(sid)
        if not isinstance(sample['has_minimap'], bool):
            raise ValueError(f'样本 {sid} 的 has_minimap 必须是布尔值')
        if not isinstance(sample['tags'], list):
            raise ValueError(f'样本 {sid} 的 tags 必须是数组')

        heading = sample['heading']
        if heading is not None and (isinstance(heading, bool) or not isinstance(heading, (int, float))):
            raise ValueError(f'样本 {sid} 的 heading 必须是数值或 null')
        locate = sample['locate']
        if locate is not None:
            if not isinstance(locate, dict) or not REQUIRED_LOCATE_KEYS.issubset(locate.keys()):
                raise ValueError(f'样本 {sid} 的 locate 缺少必需字段：{sorted(REQUIRED_LOCATE_KEYS)}')
            if not isinstance(locate['hard'], bool):
                raise ValueError(f'样本 {sid} 的 locate.hard 必须是布尔值')
        if not sample['has_minimap'] and (heading is not None or locate is not None):
            raise ValueError(f'无图负例 {sid} 不得包含 heading 或 locate 标注')


def _locate(
    rgb: np.ndarray,
    map_id: str,
    locate_label: dict[str, Any],
    layers: dict[str, MapLocator],
    everything: list[MapLocator],
) -> tuple[bool, bool]:
    """返回 (追踪命中, 全图命中)。"""
    label = (locate_label['x'], locate_label['y'])
    hit = layers[locate_label['layer']].locate(rgb, label, NEAR_RADIUS)
    tracked = hit is not None and hit[0] >= ACCEPT_SCORE and math.dist(hit[1], label) <= TRACK_TOLERANCE
    search = MultiMapLocator(everything)
    search.lock_map(map_id)
    found = search.locate(rgb)
    whole = (
        found is not None
        and found[0].name == locate_label['layer']
        and math.dist(found[2], label) <= GLOBAL_TOLERANCE
    )
    return tracked, whole


def _summarize_heading(errors: list[float], none_count: int) -> dict[str, Any]:
    total = len(errors) + none_count
    if total == 0:
        return {
            'count': 0,
            'valid': 0,
            'none_count': 0,
            'none_rate': None,
            'mean': None,
            'p95': None,
            'max': None,
            'gt15': 0,
            'gt30': 0,
        }
    return {
        'count': total,
        'valid': len(errors),
        'none_count': none_count,
        'none_rate': round(none_count / total, 4),
        'mean': round(float(np.mean(errors)), 2) if errors else None,
        'p95': round(_quantile(errors, 0.95), 2) if errors else None,
        'max': round(float(max(errors)), 2) if errors else None,
        'gt15': sum(err > 15.0 for err in errors),
        'gt30': sum(err > 30.0 for err in errors),
    }


def _summarize_locate(
    track: list[bool],
    whole: list[bool],
    hard_track: list[bool],
    hard_whole: list[bool],
) -> dict[str, Any]:
    return {
        'count': len(track),
        'track_hit': round(float(np.mean(track)), 4) if track else None,
        'global_hit': round(float(np.mean(whole)), 4) if whole else None,
        'hard': len(hard_track),
        'hard_track_hit': round(float(np.mean(hard_track)), 4) if hard_track else None,
        'hard_global_hit': round(float(np.mean(hard_whole)), 4) if hard_whole else None,
    }


def _summarize_negatives(total: int, false_accept_ids: list[str]) -> dict[str, Any]:
    false_accept = len(false_accept_ids)
    return {
        'count': total,
        'correct_reject': total - false_accept,
        'false_accept': false_accept,
        'false_accept_ids': list(false_accept_ids),
    }


def _evaluate_sequences(
    folder: Path,
    sequences: list[dict[str, Any]],
    sample_by_id: dict[str, dict[str, Any]],
    layers: dict[str, MapLocator],
    everything: list[MapLocator],
) -> dict[str, Any]:
    """评估连续帧序列；为空时跳过。"""
    if not sequences:
        return {'count': 0, 'skipped': True, 'items': []}

    items: list[dict[str, Any]] = []
    for seq in sequences:
        seq_id = seq['id']
        frames = seq.get('frames', [])
        seq_map = seq.get('map')
        track_hits: list[bool] = []
        heading_errors: list[float] = []
        heading_none = 0
        predicted_angles: list[float] = []

        for frame in frames:
            resolved = sample_by_id[frame['sample_id']] if 'sample_id' in frame else frame
            rgb = _rgb(folder, resolved['file'])
            frame_map = resolved.get('map') or seq_map
            locate_label = resolved.get('locate')
            if locate_label is not None and locate_label['layer'] in layers and frame_map:
                tracked, _ = _locate(rgb, frame_map, locate_label, layers, everything)
                track_hits.append(tracked)
            if resolved.get('has_minimap', True):
                pred = analyze(rgb)[2]
                if pred is not None:
                    predicted_angles.append(float(pred))
                ref = resolved.get('heading')
                if ref is not None:
                    if pred is None:
                        heading_none += 1
                    else:
                        heading_errors.append(_angle_error(float(pred), float(ref)))

        step_deltas = [
            _angle_error(predicted_angles[i], predicted_angles[i - 1])
            for i in range(1, len(predicted_angles))
        ]
        items.append({
            'id': seq_id,
            'map': seq_map,
            'frames': len(frames),
            'track_hit': round(float(np.mean(track_hits)), 4) if track_hits else None,
            'heading_mean': round(float(np.mean(heading_errors)), 2) if heading_errors else None,
            'heading_none': heading_none,
            'max_step_deg': round(float(max(step_deltas)), 2) if step_deltas else None,
        })
    return {'count': len(items), 'skipped': False, 'items': items}


def evaluate(folder: Path) -> dict[str, Any]:
    """逐样本评估 v2 评测集，返回 4 块结构化指标。"""
    manifest = load_manifest(folder)
    validate_manifest(manifest)
    samples: list[dict[str, Any]] = manifest['samples']
    sequences: list[dict[str, Any]] = manifest.get('sequences', [])

    need_locate = any(s['locate'] is not None for s in samples) or any(
        (f.get('locate') is not None or 'sample_id' in f)
        for seq in sequences
        for f in seq.get('frames', [])
    )
    everything = load_map_locators() if need_locate else []
    layers = {layer.name: layer for layer in everything}

    heading_errs: dict[str, list[float]] = defaultdict(list)
    heading_nones: dict[str, int] = defaultdict(int)
    neg_counts: dict[str, int] = defaultdict(int)
    neg_false_ids: dict[str, list[str]] = defaultdict(list)
    loc_groups: dict[str, dict[str, list[bool]]] = defaultdict(lambda: defaultdict(list))

    sample_by_id: dict[str, dict[str, Any]] = {}
    for sample in samples:
        sample_by_id[sample['id']] = sample
        rgb = _rgb(folder, sample['file'])
        map_id = sample['map']

        if not sample['has_minimap']:
            neg_counts[map_id] += 1
            if analyze(rgb)[2] is not None:
                neg_false_ids[map_id].append(sample['id'])
            continue

        if sample['heading'] is not None:
            angle = analyze(rgb)[2]
            if angle is None:
                heading_nones[map_id] += 1
            else:
                heading_errs[map_id].append(_angle_error(float(angle), float(sample['heading'])))

        locate_label = sample['locate']
        if locate_label is not None and locate_label['layer'] in layers:
            tracked, whole = _locate(rgb, map_id, locate_label, layers, everything)
            prefix = 'hard_' if locate_label['hard'] else ''
            loc_groups[map_id][f'{prefix}track'].append(tracked)
            loc_groups[map_id][f'{prefix}global'].append(whole)

    # 1. 朝向正例（分图与总计）
    heading_maps = sorted(set(heading_errs) | set(heading_nones))
    all_heading_errs: list[float] = []
    all_heading_nones = 0
    heading_by_map: dict[str, dict[str, Any]] = {}
    for map_id in heading_maps:
        errs = heading_errs[map_id]
        nones = heading_nones[map_id]
        heading_by_map[map_id] = _summarize_heading(errs, nones)
        all_heading_errs.extend(errs)
        all_heading_nones += nones

    # 2. 无图负例（总计与分图）
    neg_maps = sorted(neg_counts)
    all_neg_total = sum(neg_counts.values())
    all_false_ids: list[str] = []
    neg_by_map: dict[str, dict[str, Any]] = {}
    for map_id in neg_maps:
        fids = sorted(neg_false_ids[map_id])
        neg_by_map[map_id] = _summarize_negatives(neg_counts[map_id], fids)
        all_false_ids.extend(fids)
    negatives_report = _summarize_negatives(all_neg_total, sorted(all_false_ids))
    negatives_report['by_map'] = neg_by_map

    # 3. 定位（分图与总计）
    loc_maps = sorted(loc_groups)
    all_track: list[bool] = []
    all_global: list[bool] = []
    all_hard_track: list[bool] = []
    all_hard_global: list[bool] = []
    locate_by_map: dict[str, dict[str, Any]] = {}
    for map_id in loc_maps:
        grp = loc_groups[map_id]
        locate_by_map[map_id] = _summarize_locate(
            grp['track'], grp['global'], grp['hard_track'], grp['hard_global']
        )
        all_track.extend(grp['track'])
        all_global.extend(grp['global'])
        all_hard_track.extend(grp['hard_track'])
        all_hard_global.extend(grp['hard_global'])

    # 4. 连续序列
    seq_report = _evaluate_sequences(folder, sequences, sample_by_id, layers, everything)

    return {
        'schema_version': EXPECTED_SCHEMA_VERSION,
        'version': manifest['version'],
        'total_samples': len(samples),
        'heading': {
            'overall': _summarize_heading(all_heading_errs, all_heading_nones),
            'by_map': heading_by_map,
        },
        'negatives': negatives_report,
        'locate': {
            'overall': _summarize_locate(all_track, all_global, all_hard_track, all_hard_global),
            'by_map': locate_by_map,
        },
        'sequences': seq_report,
    }


def _fmt(value: Any) -> str:
    return '-' if value is None else str(value)


def print_report(report: dict[str, Any]) -> None:
    print(f"评测集 {report['version']} (schema v{report['schema_version']}, 共 {report['total_samples']} 帧)")

    print('\n[1] 朝向正例')
    print('地图\t样本数\t均值\tP95\t最大\t>15°\t>30°\t拒答率')
    for map_id, row in report['heading']['by_map'].items():
        print('\t'.join(_fmt(row[k]) for k in ('count', 'mean', 'p95', 'max', 'gt15', 'gt30', 'none_rate'))
              .replace('', f'{map_id}\t', 1))
    ov = report['heading']['overall']
    print('\t'.join((
        '总计', _fmt(ov['count']), _fmt(ov['mean']), _fmt(ov['p95']), _fmt(ov['max']),
        _fmt(ov['gt15']), _fmt(ov['gt30']), _fmt(ov['none_rate']),
    )))

    print('\n[2] 无图负例')
    neg = report['negatives']
    ids_text = ', '.join(neg['false_accept_ids']) if neg['false_accept_ids'] else '无'
    print(
        f"总数={neg['count']}\t正确拒答={neg['correct_reject']}\t"
        f"false_accept={neg['false_accept']}\t误出角ID={ids_text}"
    )

    print('\n[3] 定位')
    print('地图\t普通\t追踪命中\t全图命中\t难例\t难例追踪\t难例全图')
    for map_id, row in report['locate']['by_map'].items():
        print('\t'.join((
            map_id, _fmt(row['count']), _fmt(row['track_hit']), _fmt(row['global_hit']),
            _fmt(row['hard']), _fmt(row['hard_track_hit']), _fmt(row['hard_global_hit']),
        )))
    lov = report['locate']['overall']
    print('\t'.join((
        '总计', _fmt(lov['count']), _fmt(lov['track_hit']), _fmt(lov['global_hit']),
        _fmt(lov['hard']), _fmt(lov['hard_track_hit']), _fmt(lov['hard_global_hit']),
    )))

    print('\n[4] 连续序列')
    seq = report['sequences']
    if seq['skipped']:
        print('跳过（当前评测集无连续序列）')
    else:
        print('序列\t地图\t帧数\t追踪命中\t朝向均值\t朝向拒答\t最大跳变')
        for item in seq['items']:
            print('\t'.join((
                item['id'], _fmt(item['map']), _fmt(item['frames']), _fmt(item['track_hit']),
                _fmt(item['heading_mean']), _fmt(item['heading_none']), _fmt(item['max_step_deg']),
            )))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('folder', nargs='?', type=Path, help='评测集目录（含 manifest.json）')
    parser.add_argument('--json', type=Path, help='把报告另存为 JSON')
    args = parser.parse_args(argv)
    folder = args.folder or dataset_dir('minimap')
    if folder is None:
        print('没有评测集：先运行 python tests/tools/dataset.py download minimap')
        return 2
    report = evaluate(folder)
    print_report(report)
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
