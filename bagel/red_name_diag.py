"""只保留读名最终失败时的详情区域及逐帧诊断，不保存全屏或发送附件。"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import cv2
from one_dragon.utils.log_utils import log

from .defs import get_plugin_data_dir
from .vision.red_names import MIN_CONFIDENCE
from .vision.slots import WAREHOUSE_SAFE_CENTERS

if TYPE_CHECKING:
    from one_dragon.base.geometry.point import Point
    from zzz_od.context.zzz_context import ZContext

RETENTION_DAYS: int = 7
"""读名失败诊断保留天数；超过后在任务启动时自动清理。"""

MAX_FAILURE_PAIRS: int = 200
"""读名失败诊断保留的对数上限（每对含同名 JSON 与可选 PNG），超限从最旧的开始删。"""

MAX_TOTAL_BYTES: int = 100 * 1024 * 1024
"""读名失败诊断目录总大小上限（100 MB），超限从最旧的开始删。"""

_FAILURE_NAME: re.Pattern[str] = re.compile(r'^(\d{8}_\d{6}_\d{6}_r\d+_\d+_\d+)\.(?:json|png)$')
"""程序写入的诊断文件名，分组 1 为共享前缀（同一次失败的 JSON 与 PNG）；其他文件清理时不动。"""


def red_name_failure_dir(ctx: ZContext) -> Path:
    """红色贵重物品读名失败诊断目录，位于插件运行期数据目录下。"""
    return get_plugin_data_dir(ctx) / 'red_name_failures'


def prune_red_name_failures(ctx: ZContext, now: float | None = None) -> None:
    """按保留期、对数上限和总大小上限清理过期的读名失败诊断；出错只记警告。

    Args:
        ctx: 运行上下文，用来取插件数据目录。
        now: 当前时间戳（秒）；None 表示本机当前时间。
    """
    try:
        directory = red_name_failure_dir(ctx)
        if not directory.is_dir():
            return
        groups: dict[str, list[tuple[float, int, Path]]] = {}
        for path in directory.iterdir():
            match = _FAILURE_NAME.fullmatch(path.name)
            if match is None or not path.is_file():
                continue
            stat = path.stat()
            groups.setdefault(match.group(1), []).append((stat.st_mtime, stat.st_size, path))
    except OSError:
        log.warning('读取贝果红色物品诊断目录失败，本次不清理', exc_info=True)
        return

    if not groups:
        return

    pairs: list[tuple[float, str, int, list[tuple[int, Path]]]] = []
    for stem, entries in groups.items():
        mtime = min(item[0] for item in entries)
        pair_size = sum(item[1] for item in entries)
        pairs.append((mtime, stem, pair_size, [(item[1], item[2]) for item in entries]))
    pairs.sort(key=lambda item: (item[0], item[1]))

    cutoff = (time.time() if now is None else now) - RETENTION_DAYS * 86400
    remaining_pairs = len(pairs)
    total_bytes = sum(item[2] for item in pairs)
    removed_files = 0
    for mtime, _stem, _pair_size, files in pairs:
        if mtime >= cutoff and remaining_pairs <= MAX_FAILURE_PAIRS and total_bytes <= MAX_TOTAL_BYTES:
            break
        all_removed = True
        for file_size, path in files:
            try:
                path.unlink()
            except OSError:
                log.warning('删除贝果红色物品诊断文件失败：%s', path, exc_info=True)
                all_removed = False
                continue
            total_bytes -= file_size
            removed_files += 1
        if all_removed:
            remaining_pairs -= 1
    if removed_files > 0:
        log.info('贝果红色物品诊断：删除 %s 个过期或超限的诊断文件', removed_files)


class ReadTrace:
    """单格读名过程的内存诊断记录，仅在最终识别失败时按需落盘。"""

    def __init__(self, round_no: int, point: Point, index: int) -> None:
        self.round_no = round_no
        self.slot = f'安全箱第{index + 1}格' if index < len(WAREHOUSE_SAFE_CENTERS) else f'携带格({point.x},{point.y})'
        self.point = (point.x, point.y)
        self.attempts: list[dict] = []
        self._crop = None
        self._best = -1
        self._origin = None

    def frame(self, screen, top, index, selected_index, record) -> None:
        """首选实际目标的详情帧。若连卡片都未出现，记录本应显示卡片的区域。"""
        rank = 2 if top is not None and selected_index == index else int(top is not None)
        if rank < self._best:
            return
        self._best = rank
        y = max(0, top - 14) if top is not None else 45
        self._crop = screen[y:973, 898:1316].copy()
        self._origin = {
            '尝试': len(self.attempts),
            '帧': record['帧'],
            '裁剪区域': [898, y, 1316, 973],
            '检测到卡片': top is not None,
            '黄框匹配': selected_index == index,
        }

    def save(self, ctx: ZContext) -> None:
        """保存本次读名失败的详情裁剪与逐帧诊断 JSON。"""
        try:
            from .route.route_stats import plugin_version

            folder = red_name_failure_dir(ctx)
            folder.mkdir(parents=True, exist_ok=True)
            now = datetime.now().astimezone()
            stem = now.strftime('%Y%m%d_%H%M%S_%f') + f'_r{self.round_no}_{self.point[0]}_{self.point[1]}'
            data = {
                '时间': now.isoformat(),
                '版本': plugin_version(),
                '入场序号': self.round_no,
                '位置': self.slot,
                '格心': self.point,
                '最低置信度': MIN_CONFIDENCE,
                '尝试记录': self.attempts,
                '截图来源': self._origin,
                '截图': None,
            }
            if self._crop is not None:
                try:
                    ok, buf = cv2.imencode('.png', cv2.cvtColor(self._crop, cv2.COLOR_RGB2BGR))
                    if not ok:
                        raise ValueError('PNG 编码失败')
                    image = folder / (stem + '.png')
                    image.write_bytes(buf.tobytes())
                    data['截图'] = image.name
                except Exception as exc:
                    data['截图错误'] = str(exc)
            else:
                data['截图错误'] = '没有可确认的详情画面，未保存其他窗口'
            path = folder / (stem + '.json')
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
            log.warning(
                '贝果红色物品：第 %s 次入场，%s 未识别，诊断日志 %s，截图 %s',
                self.round_no, self.slot, path, data['截图'] or data.get('截图错误'),
            )
        except Exception as exc:
            log.warning('贝果红色物品：无法保存本次诊断文件，继续原结算，%s', exc)
