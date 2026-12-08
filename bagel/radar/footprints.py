"""足迹：记录玩家走近过哪些宝箱点位，不依赖 Qt，只在主线程使用。

支持多楼层地图（黑水基地）：同地图跨楼层移动（如坐跨层电梯从能源层到实验层）
只重置当前连续运动片段，不清空其他楼层已到访的点位；切换地图或超时换局才会清空全部足迹。
"""

from __future__ import annotations

import math
from collections import deque
from itertools import islice
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .duke_data import TreasurePoint
    from .radar_thread import RadarFrame

WINDOW_BEFORE: float = 1.0
"""贴近点位前，轨迹要连续稳定的时长（秒）。"""

WINDOW_AFTER: float = 1.0
"""贴近点位后，轨迹要连续稳定的时长（秒）。所以点位要在走近约这么久之后才会变淡。"""

MAX_SAMPLE_GAP: float = 0.4
"""窗口内相邻两次定位的最大间隔（秒），更长说明中间丢过定位。"""

MAX_SPEED: float = 120.0
"""窗口内允许的最大位移速度（像素/秒），超过就当坐标漂移或重新定位的跳变。"""

JITTER_ALLOWANCE: float = 3.0
"""每步位移额外允许的像素数，容纳定位本身的抖动。"""

RESET_GAP: float = 60.0
"""超过这么久（秒）没有定位，就认为换了一局，清空足迹。"""

TELEPORT_GAP: float = 10.0
"""同楼层重新定位前的间隔超过这么久（秒），并且位置变化很大，也认为换了一局。"""

TELEPORT_DISTANCE: float = 40.0
"""和 ``TELEPORT_GAP`` 配合判断换局的位置变化（像素）。"""


class FootprintTracker:
    """判定哪些宝箱点位玩家已经走近过。

    只认可靠的靠近：靠近那一刻前后各一段时间窗口内，定位必须连续、没有跳变。
    窗口里出现丢定位或坐标突然跳开，说明那一刻的位置不可信，不记为到访。
    """

    def __init__(self, visit_radius: float) -> None:
        """
        Args:
            visit_radius: 与点位的距离不超过它（贝果画布像素）才算走近过。
        """
        self.visit_radius: float = visit_radius
        self._map_id: str | None = None
        self._floor: str = ''
        self._visited: set[str] = set()
        self._samples: deque[tuple[float, float, float, str]] = deque()
        """当前楼层连续运动窗口内的 (时刻, x, y, layer)，最老的一条在窗口起点之前。"""
        self._last_sample: tuple[float, float, float] | None = None
        self._checked_until: float = float('-inf')
        """已经判定过的最晚时刻，每个定位样本只做一次「是否贴近点位」的判定。"""
        self._paused_at: float | None = None
        """暂停开始的时刻；None 表示没有暂停。"""

    @property
    def map_id(self) -> str | None:
        """已到访点位所属的地图；还没记录过为 None。点位 ID 只在同一张地图里唯一。"""
        return self._map_id

    @property
    def floor(self) -> str:
        """当前连续运动片段所在的楼层名；单层地图或未定位为空字符串。"""
        return self._floor

    @property
    def visited(self) -> frozenset[str]:
        """当前地图上已到访的点位 ID（跨楼层保留）。"""
        return frozenset(self._visited)

    def is_visited(self, point_id: str) -> bool:
        """点位是否已到访。"""
        return point_id in self._visited

    def clear(self) -> None:
        """清空足迹和轨迹缓存。"""
        self._map_id = None
        self._floor = ''
        self._visited.clear()
        self._samples.clear()
        self._last_sample = None
        self._checked_until = float('-inf')
        self._paused_at = None

    def mark_lost(self) -> None:
        """丢失定位时中断当前连续轨迹窗口，不清空已有足迹。"""
        self._samples.clear()

    def pause(self, now: float) -> None:
        """小地图被大地图等界面盖住时调用：暂停「多久没定位」的计时，已有足迹保留。

        Args:
            now: 暂停开始的时刻（``time.monotonic`` 秒）。
        """
        if self._paused_at is None:
            self._paused_at = now
            # 轨迹在这里断开，和丢定位一样要重新积累窗口
            self._samples.clear()

    def resume(self, now: float) -> None:
        """恢复计时；暂停期间的时间不计入「多久没定位」，所以不会因为开得久而被当成换了一局。

        Args:
            now: 恢复的时刻（``time.monotonic`` 秒）。
        """
        paused_at = self._paused_at
        if paused_at is None:
            return
        self._paused_at = None
        if self._last_sample is not None:
            t, x, y = self._last_sample
            self._last_sample = (t + max(0.0, now - paused_at), x, y)

    def update(
        self,
        map_id: str,
        position: tuple[float, float],
        timestamp: float,
        floor: str = '',
        points: Sequence[TreasurePoint] = (),
        layer: str = '',
    ) -> None:
        """接收一次定位样本并更新足迹。

        同地图切换楼层时仅重置当前连续运动片段，保留其他楼层的已到访点位；
        切换地图或超时换局时清空全部足迹。

        Args:
            map_id: 命中的贝果地图标识。
            position: 玩家在该楼层统一画布上的坐标 ``(x, y)``。
            timestamp: 截图时刻（秒）。
            floor: 所属楼层名，单层地图为空字符串。
            points: 当前地图上的点位集合（可包含多楼层点位，本方法按楼层/分层筛选）。
            layer: 命中的贝果分层名（如 ``黑水基地/Layer01_1``），用于避免上下叠层误标。
        """
        x, y = position
        now = timestamp
        if self._should_reset_map(map_id, floor, now, x, y):
            self.clear()
            self._map_id = map_id
            self._floor = floor
        elif floor != self._floor:
            # 同地图换楼层（如跨层电梯）：保留其他楼层足迹，只重置当前连续运动片段
            self._samples.clear()
            self._floor = floor

        self._samples.append((now, x, y, layer))
        self._last_sample = (now, x, y)

        span = WINDOW_BEFORE + WINDOW_AFTER
        while len(self._samples) >= 2 and self._samples[1][0] <= now - span:
            self._samples.popleft()

        # 走过了「靠近之后」这段时间的样本才能判定；窗口不稳时它们直接作废，不留到以后补判
        center_limit = now - WINDOW_AFTER
        checked_until = self._checked_until
        self._checked_until = max(checked_until, center_limit)
        if not self._window_is_stable(now, span):
            return

        floor_points = [point for point in points if point.floor == floor]
        if not floor_points:
            return
        radius_sq = self.visit_radius ** 2
        for t, sx, sy, sample_layer in self._samples:
            if t <= checked_until or t > center_limit:
                continue
            for point in floor_points:
                if sample_layer and point.layer and point.layer != sample_layer:
                    continue
                if (point.x - sx) ** 2 + (point.y - sy) ** 2 <= radius_sq:
                    self._visited.add(point.point_id)

    def update_frame(
        self, frame: RadarFrame | None, points: Sequence[TreasurePoint],
    ) -> None:
        """从 ``RadarFrame`` 更新足迹；``frame`` 为 None 表示丢失定位。"""
        if frame is None:
            self.mark_lost()
            return
        self.update(
            frame.map_id,
            frame.position,
            frame.timestamp,
            floor=frame.floor,
            points=points,
            layer=frame.layer,
        )

    def _should_reset_map(
        self, map_id: str, floor: str, now: float, x: float, y: float,
    ) -> bool:
        """换地图、隔了很久，或同楼层久别后位置大变（新一局出生点），都要清空足迹。"""
        if map_id != self._map_id:
            return True
        last = self._last_sample
        if last is None:
            return False
        gap = now - last[0]
        if gap > RESET_GAP:
            return True
        if floor != self._floor:
            return False
        return (
            gap > TELEPORT_GAP
            and math.hypot(x - last[1], y - last[2]) > TELEPORT_DISTANCE
        )

    def _window_is_stable(self, now: float, span: float) -> bool:
        """最近 ``span`` 秒的轨迹是否完整覆盖、没有断档和跳变。"""
        samples = self._samples
        if len(samples) < 2 or samples[0][0] > now - span:
            return False
        previous = samples[0]
        for current in islice(samples, 1, None):
            dt = current[0] - previous[0]
            if dt > MAX_SAMPLE_GAP:
                return False
            step = math.hypot(current[1] - previous[1], current[2] - previous[2])
            if step > JITTER_ALLOWANCE + MAX_SPEED * dt:
                return False
            previous = current
        return True
