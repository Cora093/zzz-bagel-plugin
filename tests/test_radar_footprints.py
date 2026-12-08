"""多楼层足迹追踪单测：同图跨层保留足迹、换图清空、叠层防误标与暂停恢复。"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[1]
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from bagel.radar.duke_data import TreasurePoint  # noqa: E402
from bagel.radar.footprints import (  # noqa: E402
    RESET_GAP,
    TELEPORT_DISTANCE,
    TELEPORT_GAP,
    FootprintTracker,
)
from bagel.radar.radar_thread import RadarFrame  # noqa: E402


def _walk_steady(
    tracker: FootprintTracker,
    map_id: str,
    start_t: float,
    duration: float,
    pos: tuple[float, float],
    points: list[TreasurePoint],
    *,
    floor: str = '',
    layer: str = '',
    step: float = 0.2,
) -> float:
    """按固定采样间隔在某点附近平稳驻留/行走，返回最后一次采样时刻。"""
    t = start_t
    end_t = start_t + duration
    i = 0
    while t <= end_t + 1e-9:
        dx = 0.5 * (i % 2)
        tracker.update(
            map_id, (pos[0] + dx, pos[1]), t, floor=floor, points=points, layer=layer,
        )
        t += step
        i += 1
    return t - step


def test_single_floor_stable_visit_and_gap_rejection() -> None:
    """只有前后连续稳定窗口内的贴近才记为到访，出现断档不记为到访。"""
    points = [TreasurePoint('J-1', 'electronic', '电子箱', 100.0, 200.0)]
    tracker = FootprintTracker(visit_radius=8.0)

    # 窗口不足 2 秒，不判定
    _walk_steady(tracker, '雅努斯幻境', 0.0, 1.4, (100.0, 200.0), points)
    assert not tracker.is_visited('J-1')

    # 继续平稳走到 2.6 秒，覆盖 WINDOW_BEFORE + WINDOW_AFTER 后记为到访
    _walk_steady(tracker, '雅努斯幻境', 1.6, 1.0, (100.0, 200.0), points)
    assert tracker.is_visited('J-1')
    assert tracker.map_id == '雅努斯幻境'
    assert tracker.floor == ''

    # 窗口中出现超过 MAX_SAMPLE_GAP 的断档时，新点位不会在断档期被误判
    p2 = TreasurePoint('J-2', 'electronic', '电子箱2', 120.0, 200.0)
    tracker.update('雅努斯幻境', (120.0, 200.0), 3.0, points=[*points, p2])
    tracker.update('雅努斯幻境', (120.0, 200.0), 4.0, points=[*points, p2])
    assert not tracker.is_visited('J-2')


def test_blackwater_floor_switch_preserves_visited_and_blocks_vertical_overlap() -> None:
    """黑水跨楼层只重置当前运动片段、不清空其他楼层足迹；上下叠层互不误标。"""
    p_l1 = TreasurePoint('BW-L1', 'electronic', '能源层一层箱', 100.0, 100.0, floor='能源层', layer='黑水基地/Layer01_1')
    p_l3 = TreasurePoint('BW-L3', 'electronic', '能源层高台箱', 100.0, 100.0, floor='能源层', layer='黑水基地/Layer01_3')
    p_f2 = TreasurePoint('BW-F2', 'data_chassis', '实验层机箱', 420.0, 620.0, floor='实验层', layer='黑水基地/Layer02_1')
    all_points = [p_l1, p_l3, p_f2]

    tracker = FootprintTracker(visit_radius=8.0)

    # 1. 在能源层 Layer01_1 走近 (100, 100)：标记 BW-L1，但不应误标正上方 Layer01_3 的 BW-L3
    t_end = _walk_steady(
        tracker, '黑水基地', 0.0, 2.6, (100.0, 100.0), all_points,
        floor='能源层', layer='黑水基地/Layer01_1',
    )
    assert tracker.is_visited('BW-L1')
    assert not tracker.is_visited('BW-L3')
    assert not tracker.is_visited('BW-F2')

    # 2. 坐跨层电梯 15 秒切到实验层 (420, 620)（超过 TELEPORT_GAP 且距离 > TELEPORT_DISTANCE）
    # 同地图换楼层不应清空能源层足迹，只重置运动片段并继续累计实验层足迹
    t_f2 = t_end + TELEPORT_GAP + 5.0
    t_end2 = _walk_steady(
        tracker, '黑水基地', t_f2, 2.6, (420.0, 620.0), all_points,
        floor='实验层', layer='黑水基地/Layer02_1',
    )
    assert tracker.floor == '实验层'
    assert tracker.is_visited('BW-L1')
    assert tracker.is_visited('BW-F2')

    # 3. 切回能源层并上到 Layer01_3 高台，此时才标记 BW-L3，且保留实验层 BW-F2
    t_back = t_end2 + 3.0
    _walk_steady(
        tracker, '黑水基地', t_back, 2.6, (100.0, 100.0), all_points,
        floor='能源层', layer='黑水基地/Layer01_3',
    )
    assert tracker.visited == frozenset({'BW-L1', 'BW-L3', 'BW-F2'})

    # 4. 切换地图（黑水基地 -> 雅努斯幻境）时清空全部足迹
    tracker.update_frame(
        RadarFrame('雅努斯幻境', (500.0, 500.0), timestamp=t_back + 5.0),
        [],
    )
    assert tracker.map_id == '雅努斯幻境'
    assert tracker.floor == ''
    assert tracker.visited == frozenset()


def test_pause_resume_and_same_floor_reset_rules() -> None:
    """打开大地图暂停期间不计入换局超时；同楼层超时或远距离跳变才清空足迹。"""
    p1 = TreasurePoint('BW-1', 'electronic', '电子箱', 50.0, 60.0, floor='能源层', layer='黑水基地/Layer01_1')
    tracker = FootprintTracker(visit_radius=8.0)

    t1 = _walk_steady(
        tracker, '黑水基地', 0.0, 2.6, (50.0, 60.0), [p1],
        floor='能源层', layer='黑水基地/Layer01_1',
    )
    assert tracker.is_visited('BW-1')

    # 暂停 120 秒（远大于 RESET_GAP），恢复后继续定位不应清空足迹
    tracker.pause(t1 + 0.2)
    tracker.resume(t1 + 120.2)
    tracker.update(
        '黑水基地', (52.0, 60.0), t1 + 120.4, floor='能源层', points=[p1], layer='黑水基地/Layer01_1',
    )
    assert tracker.is_visited('BW-1')

    # 未暂停时同楼层隔了超过 TELEPORT_GAP 且位置大跳变 -> 判定新一局，清空足迹
    t_jump = t1 + 120.4 + TELEPORT_GAP + 2.0
    tracker.update(
        '黑水基地',
        (52.0 + TELEPORT_DISTANCE + 20.0, 60.0),
        t_jump,
        floor='能源层',
        points=[p1],
        layer='黑水基地/Layer01_1',
    )
    assert not tracker.is_visited('BW-1')

    # 重新到访后，超过 RESET_GAP 未定位也清空足迹
    t2 = _walk_steady(
        tracker, '黑水基地', t_jump + 1.0, 2.6, (50.0, 60.0), [p1],
        floor='能源层', layer='黑水基地/Layer01_1',
    )
    assert tracker.is_visited('BW-1')
    tracker.update(
        '黑水基地', (50.0, 60.0), t2 + RESET_GAP + 5.0,
        floor='能源层', points=[p1], layer='黑水基地/Layer01_1',
    )
    assert not tracker.is_visited('BW-1')
