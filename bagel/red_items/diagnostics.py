"""只保留读名最终失败时的详情区域及逐帧诊断，不保存全屏或发送附件。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING

import cv2
from one_dragon.utils.log_utils import log

from ..defs import get_plugin_data_dir
from ..vision.slots import WAREHOUSE_SAFE_CENTERS
from .recognition import MIN_CONFIDENCE

if TYPE_CHECKING:
    from one_dragon.base.geometry.point import Point
    from zzz_od.context.zzz_context import ZContext


class ReadTrace:
    def __init__(self, round_no: int, point: Point, index: int) -> None:
        self.round_no = round_no
        self.slot = f"安全箱第{index+1}格" if index < len(WAREHOUSE_SAFE_CENTERS) else f"携带格({point.x},{point.y})"
        self.point = (point.x, point.y)
        self.attempts = []
        self._crop = None
        self._best = -1
        self._origin = None

    def frame(self, screen, top, index, selected_index, record):
        # 首选实际目标的详情帧。若连卡片都未出现，记录本应显示卡片的区域。
        rank = 2 if top is not None and selected_index == index else int(top is not None)
        if rank < self._best:
            return
        self._best = rank
        y = max(0, top - 14) if top is not None else 45
        self._crop = screen[y:973, 898:1316].copy()
        self._origin = {"尝试": len(self.attempts), "帧": record["帧"],
                        "裁剪区域": [898, y, 1316, 973], "检测到卡片": top is not None,
                        "黄框匹配": selected_index == index}

    def save(self, ctx: ZContext) -> None:
        try:
            from ..route.route_stats import plugin_version

            folder = get_plugin_data_dir(ctx) / 'red_items' / 'failures'
            folder.mkdir(parents=True, exist_ok=True)
            now = datetime.now().astimezone()
            stem = now.strftime("%Y%m%d_%H%M%S_%f") + f"_r{self.round_no}_{self.point[0]}_{self.point[1]}"
            data = {"时间": now.isoformat(), "版本": plugin_version(), "入场序号": self.round_no,
                    "位置": self.slot, "格心": self.point, "最低置信度": MIN_CONFIDENCE,
                    "尝试记录": self.attempts, "截图来源": self._origin, "截图": None}
            if self._crop is not None:
                try:
                    ok, buf = cv2.imencode(".png", cv2.cvtColor(self._crop, cv2.COLOR_RGB2BGR))
                    if not ok:
                        raise ValueError("PNG 编码失败")
                    image = folder / (stem + ".png")
                    image.write_bytes(buf.tobytes())
                    data["截图"] = image.name
                except Exception as exc:
                    data["截图错误"] = str(exc)
            else:
                data["截图错误"] = "没有可确认的详情画面，未保存其他窗口"
            path = folder / (stem + ".json")
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            log.warning("贝果红色物品：第 %s 次入场，%s 未识别，诊断日志 %s，截图 %s",
                        self.round_no, self.slot, path, data["截图"] or data.get("截图错误"))
        except Exception as exc:
            log.warning("贝果红色物品：无法保存本次诊断文件，继续原结算，%s", exc)
