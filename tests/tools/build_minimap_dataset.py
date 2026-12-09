"""从实机录像和日志生成小地图评测集（定位 + 镜头朝向）。

用法::

    python tests/tools/build_minimap_dataset.py --out <输出目录> <会话目录> [<会话目录> ...]

会话目录是实机验证工具的产物：含 ``session.json``、``logs/log.txt`` 和各分段的 ``record.mp4``。
只用 1920×1080 录像和默认路线（含开房卡拼接的默认路线）；路线文件点数与日志不一致时跳过该局。

样本：

- 定位样本：路线执行日志里角色真静止（排除移动、快轮与交互，外包窗口覆盖前后 0.6 秒且位置变化不超过 1px）的时刻，
  并校验圆心角色箭头剔除非小地图画面；同地图多层重叠区在固定日志坐标下按底图相关性消歧层名；
  同分层 5px 格子按每 60 度镜头朝向各留一张。
- 难例：「定位丢失，停下等待」且前后 0.8 秒无交互/快轮的时刻，标签是最后已知位置；只收之后 3 秒内重新定位、
  且位置变化不超过 3px 的。
- 朝向样本：按住前进、冲刺前进期间（尾部收缩 0.3 秒避开松键与转向）以 10 帧/秒逐帧追踪，取 1 秒内走直线
  （位移不少于 15px、垂直偏差均方根不超过 0.6px、单调前进）的窗口，标签是位移方向，取窗口中间帧。

输出 ``<输出目录>/<名称>/manifest.json`` 和 ``frames/*.webp``（无损），再打包成同名 zip。

何时更新：新增地图或分层、改识别算法时遇到现评测集没覆盖的误判场景，或实机抽取规则变了需要补样本。
更新时重新生成，发布为本仓库递增序号的预发布 Release（tag ``dataset-<专题>-<序号>``，不设为 Latest），
再更新 ``tests/datasets.json`` 的 tag、SHA256、样本数与基线。评估报告用 ``tests/tools/eval_minimap.py``。
"""

from __future__ import annotations

import argparse
import json
import math
import pickle
import re
import shutil
import subprocess
import sys
import zipfile
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import cv2
import numpy as np

ROOT: Path = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from bagel.route.route_model import BagelRoute, join_keycard_route  # noqa: E402
from bagel.vision.map_locator import (  # noqa: E402
    ACCEPT_SCORE,
    NEAR_RADIUS,
    MapLocator,
    load_map_locators,
)
from bagel.vision.minimap_angle import analyze  # noqa: E402

ROUTE_DIR: Path = ROOT / 'bagel' / 'assets' / 'game_data' / 'bagel' / 'routes'
MINIMAP_RECT: tuple[int, int, int, int] = (1533, 206, 1734, 407)
"""1080p 画面里的小地图裁剪区域，与 screen_info 的 ``贝果-局内/定位小地图`` 一致。"""
FPS: int = 10
FRAME_SIZE: int = 201
ELEVATOR: str = 'elevator'
SEGMENT_MAX_OFFSET: float = 30.0
STATIONARY_WINDOW: float = 0.6
STATIONARY_MIN_SPAN: float = 0.4
STATIONARY_TOLERANCE: int = 1
HARD_RECOVER_SECONDS: float = 3.0
HARD_RECOVER_TOLERANCE: int = 3
HARD_INTERACT_GUARD: float = 0.8
INTERACT_NODES: frozenset[str] = frozenset({'按类型交互', '收集入箱', '拾取剩余'})
MOVING_STAGES: frozenset[str] = frozenset({'按住前进', '冲刺前进', '慢步前进', '等待本次前进短按结束', '等待松键'})
FORWARD_STAGES: frozenset[str] = frozenset({'按住前进', '冲刺前进'})
NEUTRAL_STAGES: frozenset[str] = frozenset({'等待动作后的新截图'})
HEADING_END_TRIM: float = 0.3
TRACK_CHECK_TOLERANCE: float = 3.0
TRACK_SHIFT_FRAMES: int = 5
WINDOW_FRAMES: int = 11
WINDOW_MIN_DISPLACEMENT: float = 15.0
WINDOW_MAX_PERP_RMS: float = 0.6
HEADING_GAP_FRAMES: int = 20
ARROW_RADIUS: int = 10
ARROW_MIN_PIXELS: int = 100
OVERLAP_MIN_SCORE: float = 0.30
OVERLAP_MIN_MARGIN: float = 0.10
STILL_ANGLE_BIN: int = 60

_YY, _XX = np.mgrid[:FRAME_SIZE, :FRAME_SIZE]
_ARROW_MASK: np.ndarray = np.hypot(_XX - FRAME_SIZE // 2, _YY - FRAME_SIZE // 2) <= ARROW_RADIUS

LOG_TIME = re.compile(r'^\[(\d\d):(\d\d):(\d\d)\.(\d{3})\]')
ROUTE_LINE = re.compile(r'执行路线「[^」]+」（(?P<ref>[^）]+)），共 (?P<count>\d+) 点')
DECISION = re.compile(
    r'贝果执行 (?P<merged>↑ 同上 \d+ 轮 [\d.]+s · 最后：)?\[(?P<node>[^\]]+)\] · (?P<stage>[^·]+?) · '
    r'第(?P<point>\d+)点 .*?位置 \((?P<x>-?\d+),(?P<y>-?\d+)\) · 用时(?:中位)? (?P<cost>\d+)ms'
)


@dataclass
class Event:
    """一条路线执行日志。时间是截图时刻（日志时刻减本轮用时），合并行取日志时刻。"""

    time: float
    node: str
    stage: str
    point: int
    position: tuple[int, int]
    merged: bool


@dataclass
class Round:
    """一局里一条路线的执行记录。"""

    ref: str
    route: BagelRoute
    events: list[Event] = field(default_factory=list)


@dataclass
class Job:
    """一个录像分段要取的样本。"""

    run: str
    video: str
    start: float
    end: float
    stills: list[dict[str, Any]]
    intervals: list[dict[str, Any]]


def _route_file(route_id: str) -> Path:
    return ROUTE_DIR / f'{route_id}.sample.route.json'


def load_route(ref: str) -> BagelRoute | None:
    """按日志里的引用读默认路线；开房卡路线按「入口段+房间段」拼接。"""
    source, _, route_id = ref.partition(':')
    if source != 'default':
        return None
    parts = route_id.split('+')
    routes = []
    for part in parts:
        path = _route_file(part)
        if not path.is_file():
            return None
        routes.append(BagelRoute.from_dict(json.loads(path.read_text(encoding='utf-8')), 'default'))
    if len(routes) == 1:
        return routes[0]
    if len(routes) == 2:
        return join_keycard_route(routes[0], routes[1])
    return None


def _clock(line: str, base: datetime, start: float) -> float | None:
    """把日志的本地时分秒换成时间戳；跨零点时按离录像开始最近的一天算。"""
    match = LOG_TIME.match(line)
    if match is None:
        return None
    hour, minute, second, milli = (int(value) for value in match.groups())
    moment = base.replace(hour=hour, minute=minute, second=second, microsecond=milli * 1000)
    stamp = moment.timestamp()
    for shift in (0, 1, -1):
        candidate = stamp + shift * 86400
        if start - 3600 <= candidate < start + 23 * 3600:
            return candidate
    return stamp


def parse_log(log: Path, base: datetime, start: float) -> list[Round]:
    """解析日志里的路线执行记录；不能复现路线的局跳过。"""
    rounds: list[Round] = []
    current: Round | None = None
    with log.open(encoding='utf-8', errors='ignore') as file:
        for line in file:
            if '贝果' not in line:
                continue
            route_match = ROUTE_LINE.search(line)
            if route_match is not None:
                route = load_route(route_match.group('ref'))
                if route is None or len(route.points) != int(route_match.group('count')):
                    current = None
                    continue
                current = Round(route_match.group('ref'), route)
                rounds.append(current)
                continue
            if current is None:
                continue
            match = DECISION.search(line)
            if match is None:
                continue
            stamp = _clock(line, base, start)
            if stamp is None:
                continue
            merged = match.group('merged') is not None
            if not merged:
                stamp -= int(match.group('cost')) / 1000
            current.events.append(Event(
                time=stamp,
                node=match.group('node'),
                stage=match.group('stage').strip(),
                point=int(match.group('point')),
                position=(int(match.group('x')), int(match.group('y'))),
                merged=merged,
            ))
    return rounds


def _segment_distance(point: tuple[int, int], first: tuple[int, int], second: tuple[int, int]) -> float:
    px, py = point
    ax, ay = first
    bx, by = second
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    ratio = 0.0 if length == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length))
    return math.hypot(px - ax - ratio * dx, py - ay - ratio * dy)


def layer_of(route: BagelRoute, event: Event) -> str | None:
    """事件所在分层：取当前目标点的分层；电梯段、跨层段和偏离路段太远的位置返回 None。"""
    index = event.point - 1
    if not 0 <= index < len(route.points) or event.node == '进出电梯':
        return None
    target = route.points[index]
    previous = route.points[index - 1] if index > 0 else target
    if ELEVATOR in (target.kind, previous.kind) or target.layer != previous.layer:
        return None
    distance = _segment_distance(event.position, (previous.x, previous.y), (target.x, target.y))
    return target.layer if distance <= SEGMENT_MAX_OFFSET else None


def _near(first: tuple[int, int], second: tuple[int, int], tolerance: int) -> bool:
    return abs(first[0] - second[0]) <= tolerance and abs(first[1] - second[1]) <= tolerance


def stills_of(round_: Round) -> list[dict[str, Any]]:
    """静止时刻的定位样本和定位丢失难例。

    静止判定要求：排除移动与交互/快轮阶段，把 ``t ± 0.6s`` 窗口外紧邻的前后各一条事件
    也包进来检查（防止冲刺合并日志漏检移动），且两端覆盖超过 ``t ± 0.4s``、位置变化
    不超过 1px、区间内无交互或定位丢失。
    """
    events = round_.events
    times = [event.time for event in events]
    found: list[dict[str, Any]] = []
    for index, event in enumerate(events):
        if event.merged:
            continue
        layer = layer_of(round_.route, event)
        if layer is None:
            continue
        lost = event.stage.startswith('定位丢失')
        if lost:
            if event.node in INTERACT_NODES or event.stage.startswith('快轮'):
                continue
            low = bisect_left(times, event.time - HARD_INTERACT_GUARD)
            high = bisect_right(times, event.time + HARD_INTERACT_GUARD)
            if any(
                other.node in INTERACT_NODES or other.stage.startswith('快轮')
                for other in events[low:high]
            ):
                continue
            recovered = next((
                later for later in events[index + 1:]
                if not later.stage.startswith('定位丢失')
            ), None)
            if (
                recovered is None
                or recovered.time - event.time > HARD_RECOVER_SECONDS
                or not _near(recovered.position, event.position, HARD_RECOVER_TOLERANCE)
            ):
                continue
        else:
            if (
                event.node in INTERACT_NODES
                or event.stage in MOVING_STAGES
                or event.stage.startswith('快轮')
            ):
                continue
            low = max(0, bisect_left(times, event.time - STATIONARY_WINDOW) - 1)
            high = min(len(events), bisect_right(times, event.time + STATIONARY_WINDOW) + 1)
            span = events[low:high]
            if (
                not span
                or span[0].time > event.time - STATIONARY_MIN_SPAN
                or span[-1].time < event.time + STATIONARY_MIN_SPAN
            ):
                continue
            if any(
                other.node in INTERACT_NODES
                or other.stage.startswith('快轮')
                or other.stage.startswith('定位丢失')
                or not _near(other.position, event.position, STATIONARY_TOLERANCE)
                for other in span
            ):
                continue
        found.append({
            'time': event.time, 'layer': layer, 'x': event.position[0], 'y': event.position[1], 'hard': lost,
        })
    return found


def intervals_of(round_: Round) -> list[dict[str, Any]]:
    """按住前进、冲刺前进的连续区间，尾部收缩 0.3s 避开松键/转向/快轮与时间轴偏差。"""
    found: list[dict[str, Any]] = []
    run: list[Event] = []

    def close() -> None:
        forward = [event for event in run if event.stage in FORWARD_STAGES]
        if len(forward) >= 2 and forward[-1].time - forward[0].time >= 1.2 + HEADING_END_TRIM:
            layer = layer_of(round_.route, forward[0])
            if layer is not None and all(layer_of(round_.route, event) == layer for event in forward):
                checks = [(event.time, event.position) for event in forward if not event.merged]
                found.append({
                    'start': forward[0].time, 'end': forward[-1].time - HEADING_END_TRIM, 'layer': layer,
                    'origin': forward[0].position, 'checks': checks,
                })
        run.clear()

    for event in round_.events:
        keep = event.node == '导航移动' and (event.stage in FORWARD_STAGES or event.stage in NEUTRAL_STAGES)
        if run and (not keep or event.point != run[-1].point):
            close()
        if keep:
            run.append(event)
    close()
    return found


def _has_player_arrow(rgb: np.ndarray) -> bool:
    """检查小地图圆心 r<=10 内是否存在橙黄色角色箭头，用来剔除非小地图 UI/黑屏帧。

    定位（黑水挖掉 r<=12）与朝向（只采 r in [16, 48]）均不依赖圆心箭头区域。
    """
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    hue, sat, val = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    pixels = int((_ARROW_MASK & (hue >= 12) & (hue <= 32) & (sat >= 140) & (val >= 160)).sum())
    return pixels >= ARROW_MIN_PIXELS


def _encode(rgb: np.ndarray) -> bytes:
    ok, data = cv2.imencode('.webp', cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_WEBP_QUALITY, 101])
    if not ok:
        raise ValueError('WebP 编码失败')
    return data.tobytes()


def _frames(video: str) -> Iterator[tuple[int, np.ndarray]]:
    """逐帧产出 (序号, 小地图 RGB)，第 k 帧对应录像开始后 k/10 秒。"""
    left, top, right, bottom = MINIMAP_RECT
    # 先按偶数边界粗裁缩小画面，再转 rgb24 精裁奇数宽高，像素与直接转 rgb24 一致且更快。
    even_left = left - (left % 2)
    even_top = top - (top % 2)
    even_width = right - even_left + ((right - even_left) % 2)
    even_height = bottom - even_top + ((bottom - even_top) % 2)
    command = [
        'ffmpeg', '-v', 'error', '-i', video,
        '-vf', (
            f'fps={FPS},crop={even_width}:{even_height}:{even_left}:{even_top},'
            f'format=rgb24,crop={right - left}:{bottom - top}:{left - even_left}:{top - even_top}'
        ),
        '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-',
    ]
    size = FRAME_SIZE * FRAME_SIZE * 3
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        index = 0
        while True:
            data = process.stdout.read(size)
            if len(data) < size:
                break
            yield index, np.frombuffer(data, np.uint8).reshape(FRAME_SIZE, FRAME_SIZE, 3)
            index += 1
    finally:
        process.kill()
        process.stdout.close()
        process.wait()


def _straight_window(points: np.ndarray) -> float | None:
    """窗口走直线时返回位移方向（右 0 度、逆时针为正），否则返回 None。"""
    centered = points - points.mean(axis=0)
    _, _, vectors = np.linalg.svd(centered, full_matrices=False)
    direction = vectors[0]
    displacement = points[-1] - points[0]
    if float(np.dot(direction, displacement)) < 0:
        direction = -direction
    along = centered @ direction
    perpendicular = centered @ np.array([-direction[1], direction[0]])
    if float(np.linalg.norm(displacement)) < WINDOW_MIN_DISPLACEMENT:
        return None
    if float(np.sqrt(np.mean(perpendicular ** 2))) > WINDOW_MAX_PERP_RMS:
        return None
    if np.any(np.diff(along) < -0.5):
        return None
    return math.degrees(math.atan2(-float(direction[1]), float(direction[0]))) % 360.0


def _heading_samples(
    interval: dict[str, Any], track: list[tuple[int, tuple[int, int] | None, np.ndarray]], start: float,
) -> list[dict[str, Any]]:
    """核对追踪轨迹与日志位置，再从直线窗口里取朝向样本。

    录像帧时刻与日志时刻有零点几秒的偏差，核对时在 ±0.5 秒内找误差最小的平移，
    平移后每个核对点都要在 3px 内。朝向标签只用轨迹形状，不受这个偏差影响。
    """
    by_index = {index: center for index, center, _ in track}
    best: float | None = None
    for shift in range(-TRACK_SHIFT_FRAMES, TRACK_SHIFT_FRAMES + 1):
        errors = []
        for moment, position in interval['checks']:
            center = by_index.get(round((moment - start) * FPS) + shift)
            if center is not None:
                errors.append(math.dist(center, position))
        if len(errors) >= 2 and max(errors) <= TRACK_CHECK_TOLERANCE:
            score = sum(errors) / len(errors)
            best = score if best is None else min(best, score)
    if best is None:
        return []
    found: list[dict[str, Any]] = []
    last_taken = -HEADING_GAP_FRAMES
    for offset in range(len(track) - WINDOW_FRAMES + 1):
        window = track[offset:offset + WINDOW_FRAMES]
        if any(center is None for _, center, _ in window):
            continue
        indices = [index for index, _, _ in window]
        if indices[-1] - indices[0] != WINDOW_FRAMES - 1:
            continue
        middle = window[WINDOW_FRAMES // 2]
        if middle[0] - last_taken < HEADING_GAP_FRAMES:
            continue
        angle = _straight_window(np.array([center for _, center, _ in window], dtype=np.float64))
        if angle is None or not _has_player_arrow(middle[2]):
            continue
        last_taken = middle[0]
        found.append({
            'time': start + middle[0] / FPS, 'layer': interval['layer'],
            'x': middle[1][0], 'y': middle[1][1], 'angle': round(angle, 2), 'image': _encode(middle[2]),
        })
    return found


def run_job(job: Job) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """解码一个分段，返回 (静止样本, 朝向样本)，图像已编码。"""
    maps = {sample['layer'].split('/')[0] for sample in job.stills}
    maps |= {interval['layer'].split('/')[0] for interval in job.intervals}
    locators: dict[str, MapLocator] = {}
    for map_id in maps:
        for locator in load_map_locators(map_id=map_id):
            locators[locator.name] = locator

    wanted: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for sample in job.stills:
        if sample['layer'] in locators:
            wanted[round((sample['time'] - job.start) * FPS)].append(sample)
    spans = sorted(
        (
            (math.ceil((interval['start'] - job.start) * FPS), math.floor((interval['end'] - job.start) * FPS), interval)
            for interval in job.intervals if interval['layer'] in locators
        ),
        key=lambda item: item[0],
    )
    last_frame = max([*wanted, *(span[1] for span in spans), -1])

    stills: list[dict[str, Any]] = []
    headings: list[dict[str, Any]] = []
    active: list[tuple[int, int, dict[str, Any], list, list]] = []
    next_span = 0
    for index, frame in _frames(job.video):
        if index > last_frame:
            break
        for sample in wanted.get(index, []):
            if _has_player_arrow(frame):
                stills.append({**sample, 'image': _encode(frame)})
        while next_span < len(spans) and spans[next_span][0] <= index:
            first, last, interval = spans[next_span]
            active.append((first, last, interval, [], [interval['origin']]))
            next_span += 1
        remaining = []
        for first, last, interval, track, prior in active:
            locator = locators[interval['layer']]
            radius = NEAR_RADIUS + (5 if not track else 0)
            hit = locator.locate(frame, prior[0], radius) if prior[0] is not None else None
            center = hit[1] if hit is not None and hit[0] >= ACCEPT_SCORE else None
            track.append((index, center, frame.copy()))
            if center is not None:
                prior[0] = center
            if index >= last:
                headings.extend(_heading_samples(interval, track, job.start))
            else:
                remaining.append((first, last, interval, track, prior))
        active = remaining
    for sample in stills + headings:
        sample['run'] = job.run
    return stills, headings


def jobs_of(session_dir: Path, run_name: str) -> list[Job]:
    """读一个会话目录，按录像分段整理要取的样本。"""
    session = json.loads((session_dir / 'session.json').read_text(encoding='utf-8'))
    log = session_dir / 'logs' / 'log.txt'
    if not log.is_file():
        return []
    offset = timezone(timedelta(seconds=session.get('timezone', {}).get('utc_offset_seconds', 0)))
    jobs: list[Job] = []
    for segment in session.get('segments', []):
        video = session_dir / segment.get('folder', '') / 'record.mp4'
        if segment.get('status') != 'valid' or not video.is_file():
            continue
        if list(segment.get('video_size') or []) != [1920, 1080]:
            continue
        start = float(segment['valid_from'])
        end = float(segment['valid_until'])
        base = datetime.fromtimestamp(start, offset)
        rounds = parse_log(log, base, start)
        stills = [s for r in rounds for s in stills_of(r) if start <= s['time'] < end]
        intervals = [i for r in rounds for i in intervals_of(r) if start <= i['start'] and i['end'] < end]
        if stills or intervals:
            jobs.append(Job(run_name, str(video), start, end, stills, intervals))
    return jobs


def _decode_rgb(data: bytes) -> np.ndarray:
    bgr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if bgr is None:
        raise ValueError('WebP 解码失败')
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)


def _resolve_overlap_layers(stills: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """在固定日志坐标 (x, y) 下消歧同地图多层重叠区的分层名；难例不改层。"""
    everything = load_map_locators()
    by_map: dict[str, list[MapLocator]] = defaultdict(list)
    solids: dict[str, np.ndarray] = {}
    for locator in everything:
        by_map[locator.map_id].append(locator)
        rgba = np.array(Image.open(locator.image_path).convert('RGBA'))
        solids[locator.name] = rgba[:, :, 3] > 128

    kept: list[dict[str, Any]] = []
    for sample in stills:
        if sample['hard']:
            kept.append(sample)
            continue
        map_id = sample['layer'].split('/')[0]
        x, y = sample['x'], sample['y']
        covering = [
            locator for locator in by_map[map_id]
            if 0 <= x - locator.origin[0] < locator.width
            and 0 <= y - locator.origin[1] < locator.height
            and solids[locator.name][y - locator.origin[1], x - locator.origin[0]]
        ]
        if len(covering) <= 1:
            kept.append(sample)
            continue
        rgb = _decode_rgb(sample['image'])
        scored = []
        for locator in covering:
            hit = locator.locate(rgb, (x, y), 0)
            scored.append((hit[0] if hit is not None else -1.0, locator.name))
        scored.sort(key=lambda item: item[0], reverse=True)
        best_score, best_layer = scored[0]
        second_score = scored[1][0] if len(scored) > 1 else -1.0
        if best_score >= OVERLAP_MIN_SCORE and best_score - second_score >= OVERLAP_MIN_MARGIN:
            kept.append({**sample, 'layer': best_layer})
    return kept


def _dedupe_stills(stills: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同一分层 5px 格子里按每 60 度镜头朝向各留一张；难例单独去重。"""
    seen: set[tuple[Any, ...]] = set()
    kept = []
    for sample in stills:
        angle = analyze(_decode_rgb(sample['image']))[2]
        angle_bin = -1 if angle is None else int(angle // STILL_ANGLE_BIN)
        key = (sample['hard'], sample['layer'], sample['x'] // 5, sample['y'] // 5, angle_bin)
        if key in seen:
            continue
        seen.add(key)
        kept.append(sample)
    return kept


def _balance_headings(headings: list[dict[str, Any]], per_bin: int) -> list[dict[str, Any]]:
    """每张地图每 10 度一格最多留 per_bin 张，格内按位置分散取。"""
    bins: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for sample in headings:
        bins[(sample['layer'].split('/')[0], int(sample['angle'] // 10))].append(sample)
    kept = []
    for items in bins.values():
        seen: set[tuple[str, int, int]] = set()
        spread = []
        for sample in items:
            key = (sample['layer'], sample['x'] // 10, sample['y'] // 10)
            if key not in seen:
                seen.add(key)
                spread.append(sample)
        spread.extend(sample for sample in items if sample not in spread)
        kept.extend(spread[:per_bin])
    return kept


def write_dataset(out: Path, name: str, stills: list[dict[str, Any]], headings: list[dict[str, Any]]) -> Path:
    """写 manifest 与图片并打包；返回 zip 路径。"""
    folder = out / name
    if folder.exists():
        shutil.rmtree(folder)
    frames = folder / 'frames'
    frames.mkdir(parents=True, exist_ok=True)
    items = []
    for task, samples in (('locate', stills), ('heading', headings)):
        samples.sort(key=lambda s: (s['layer'], s['run'], s['time']))
        for number, sample in enumerate(samples, 1):
            sample_id = f'{task}-{number:05d}'
            file = f'frames/{sample_id}.webp'
            (folder / file).write_bytes(sample['image'])
            item = {
                'id': sample_id, 'file': file, 'task': task,
                'map': sample['layer'].split('/')[0], 'layer': sample['layer'],
                'x': sample['x'], 'y': sample['y'],
                'source': {'run': sample['run'], 'time': round(sample['time'], 3)},
            }
            if task == 'locate':
                item['hard'] = sample['hard']
            else:
                item['angle'] = sample['angle']
            items.append(item)
    manifest = {
        'name': name,
        'minimap_rect': list(MINIMAP_RECT),
        'conventions': {
            'position': '地图全局坐标，分层名含地图前缀',
            'angle': '镜头朝向，右为 0 度，逆时针为正，标签是 1 秒直线位移方向',
        },
        'samples': items,
    }
    (folder / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding='utf-8')
    archive = out / f'{name}.zip'
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_STORED) as bundle:
        for path in sorted(folder.rglob('*')):
            if path.is_file():
                bundle.write(path, path.relative_to(out).as_posix())
    return archive


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('sessions', nargs='+', type=Path, help='实机会话目录（含 session.json）')
    parser.add_argument('--out', type=Path, required=True, help='输出目录')
    parser.add_argument('--name', default='minimap-1', help='评测集名称，即 zip 文件名')
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--heading-per-bin', type=int, default=40, help='每张地图每 10 度最多几张朝向样本')
    parser.add_argument('--cache', type=Path, help='解码结果缓存；文件已存在时跳过解码，只重新筛选和打包')
    args = parser.parse_args()

    if args.cache is not None and args.cache.is_file():
        stills, headings = pickle.loads(args.cache.read_bytes())
        return _finish(args, stills, headings)

    jobs: list[Job] = []
    for session_dir in args.sessions:
        run_name = session_dir.resolve().name
        if session_dir.resolve().parent.name[:8].isdigit():
            run_name = f'{session_dir.resolve().parent.name}/{run_name}'
        found = jobs_of(session_dir, run_name)
        print(f'{run_name}: {len(found)} 段，静止 {sum(len(j.stills) for j in found)}，'
              f'前进区间 {sum(len(j.intervals) for j in found)}', flush=True)
        jobs.extend(found)

    # 大录像先跑，避免最大的文件排在队尾拖长总耗时。
    jobs.sort(key=lambda job: Path(job.video).stat().st_size, reverse=True)
    stills: list[dict[str, Any]] = []
    headings: list[dict[str, Any]] = []
    with ProcessPoolExecutor(args.workers) as pool:
        pending = {pool.submit(run_job, job): job for job in jobs}
        for future in as_completed(pending):
            job = pending[future]
            found_stills, found_headings = future.result()
            print(f'完成 {job.run}：静止 {len(found_stills)}，朝向 {len(found_headings)}', flush=True)
            stills.extend(found_stills)
            headings.extend(found_headings)
    if args.cache is not None:
        args.cache.write_bytes(pickle.dumps((stills, headings)))
    return _finish(args, stills, headings)


def _finish(args: argparse.Namespace, stills: list[dict[str, Any]], headings: list[dict[str, Any]]) -> int:
    print(f'筛选前：静止 {len(stills)}，朝向 {len(headings)}')
    stills = _resolve_overlap_layers(stills)
    stills = _dedupe_stills(stills)
    headings = _balance_headings(headings, args.heading_per_bin)
    archive = write_dataset(args.out, args.name, stills, headings)
    print(f'定位 {len(stills)}（难例 {sum(s["hard"] for s in stills)}），朝向 {len(headings)}，'
          f'{archive}（{archive.stat().st_size / 1e6:.1f} MB）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
