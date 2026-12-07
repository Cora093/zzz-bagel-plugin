"""在小地图评测集上评估定位与镜头朝向，按地图输出指标。

用法::

    python tests/tools/eval_minimap.py [<评测集目录>] [--json <输出文件>]

不给目录时用 ``tests/tools/dataset.py download minimap`` 下载到缓存目录的版本。

指标：

- 追踪命中率：在标签位置附近（``NEAR_RADIUS``）搜索，命中且误差不超过 3px 的比例。
- 全图命中率：锁定地图后不给先验位置搜索全部分层，分层正确且误差不超过 5px 的比例。
- 难例另算，不进上面两项。
- 朝向：平均误差、P95 误差、读不到的比例。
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
    from .dataset import dataset_dir, load_manifest
else:
    TOOLS: Path = Path(__file__).resolve().parent
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    from dataset import dataset_dir, load_manifest  # noqa: E402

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


def _locate(
    rgb: np.ndarray, sample: dict[str, Any], layers: dict[str, MapLocator], everything: list[MapLocator],
) -> tuple[bool, bool]:
    """返回 (追踪命中, 全图命中)。"""
    label = (sample['x'], sample['y'])
    hit = layers[sample['layer']].locate(rgb, label, NEAR_RADIUS)
    tracked = hit is not None and hit[0] >= ACCEPT_SCORE and math.dist(hit[1], label) <= TRACK_TOLERANCE
    search = MultiMapLocator(everything)
    search.lock_map(sample['map'])
    found = search.locate(rgb)
    whole = (
        found is not None and found[0].name == sample['layer'] and math.dist(found[2], label) <= GLOBAL_TOLERANCE
    )
    return tracked, whole


def evaluate(folder: Path) -> dict[str, Any]:
    """逐样本评估，返回按地图汇总的指标。"""
    manifest = load_manifest(folder)
    samples = manifest['samples']
    everything = load_map_locators()
    layers = {layer.name: layer for layer in everything}
    groups: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for sample in samples:
        rgb = _rgb(folder, sample['file'])
        group = groups[sample['map']]
        if sample['task'] == 'locate':
            if sample['layer'] not in layers:
                continue
            tracked, whole = _locate(rgb, sample, layers, everything)
            prefix = 'hard_' if sample['hard'] else ''
            group[f'{prefix}track'].append(tracked)
            group[f'{prefix}global'].append(whole)
        else:
            angle = analyze(rgb)[2]
            if angle is None:
                group['heading_none'].append(sample['id'])
            else:
                group['heading_error'].append(_angle_error(angle, sample['angle']))
            group['heading_total'].append(1)

    report: dict[str, Any] = {'dataset': manifest.get('name'), 'maps': {}}
    for map_id, group in sorted(groups.items()):
        errors = group['heading_error']
        total = len(group['heading_total'])
        report['maps'][map_id] = {
            'locate': len(group['track']),
            'track_hit': round(float(np.mean(group['track'])), 4) if group['track'] else None,
            'global_hit': round(float(np.mean(group['global'])), 4) if group['global'] else None,
            'hard': len(group['hard_track']),
            'hard_track_hit': round(float(np.mean(group['hard_track'])), 4) if group['hard_track'] else None,
            'heading': total,
            'heading_mean': round(float(np.mean(errors)), 2) if errors else None,
            'heading_p95': round(_quantile(errors, 0.95), 2) if errors else None,
            'heading_none': round(len(group['heading_none']) / total, 4) if total else None,
        }
    return report


def print_report(report: dict[str, Any]) -> None:
    print(f"评测集 {report['dataset']}")
    print('地图\t定位\t追踪命中\t全图命中\t难例\t难例追踪\t朝向\t平均误差\tP95\t读不到')
    for map_id, row in report['maps'].items():
        print('\t'.join(str(value) for value in (
            map_id, row['locate'], row['track_hit'], row['global_hit'], row['hard'], row['hard_track_hit'],
            row['heading'], row['heading_mean'], row['heading_p95'], row['heading_none'],
        )))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('folder', nargs='?', type=Path, help='评测集目录（含 manifest.json）')
    parser.add_argument('--json', type=Path, help='把报告另存为 JSON')
    args = parser.parse_args()
    folder = args.folder or dataset_dir('minimap')
    if folder is None:
        print('没有评测集：先运行 python tests/tools/dataset.py download minimap')
        return 2
    report = evaluate(folder)
    print_report(report)
    if args.json is not None:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
