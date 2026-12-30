"""仅用详情标题的 OCR 全文确认名称，不按价格、图案、相似字或部分名称推断。"""

from __future__ import annotations

import math
import re
import unicodedata
from typing import TYPE_CHECKING

import cv2
import numpy as np

from .names import NAMES

if TYPE_CHECKING:
    from cv2.typing import MatLike
    from one_dragon.base.geometry.point import Point
    from zzz_od.context.zzz_context import ZContext

MIN_CONFIDENCE = 0.90


def _key(name: str) -> str:
    text = unicodedata.normalize("NFKC", name)
    return re.sub(r"""[\s·•・‧.《》〈〉「」『』()【】\[\]?“”"‘’']+""", "", text)


def _build_index(names):
    index = {}
    for name in names:
        key = _key(name)
        if key:
            index[key] = name if key not in index else None
    return index


_INDEX = _build_index(NAMES)


def _match_title(matches, min_confidence, *, scale=1) -> str | None:
    pieces = []
    for result in sorted(matches, key=lambda result: result.x):
        text = result.data
        if not isinstance(text, str) or not text.strip():
            continue
        confidence = float(getattr(result, "confidence", 0))
        if not math.isfinite(confidence) or confidence < min_confidence:
            return None
        if pieces and abs(result.y + result.h / 2 - pieces[0][0]) > 12 * scale:
            return None
        pieces.append((result.y + result.h / 2, text))
    return _INDEX.get(_key("".join(text for _, text in pieces)))


def full_name(matches) -> str | None:
    return _match_title(matches, MIN_CONFIDENCE)


EXCLUDED = "_excluded_"


def card_top(frame: MatLike) -> int | None:
    """利用红色详情卡上沿定位。卡片会随文字长短上下移动，物品名与上沿的距离固定。"""
    if getattr(frame, "shape", None) != (1080, 1920, 3):
        return None
    # 左栏选中后，卡片位于仓库左边界，宽约 398，红色标题区高约 145。
    r, g, b = np.moveaxis(frame[:765, 898:1307].astype(np.int16), 2, 0)
    mask = ((r > 104) & (r * 10 > g * 16) & (r * 10 > b * 15)).astype(np.uint8)
    solid = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 13), np.uint8))
    rects = cv2.connectedComponentsWithStats(solid)[2][1:]
    tops = [int(y) for x, y, w, h, area in rects
            if x < 22 and 368 <= w <= 409 and 120 <= h <= 185 and area > 30000]
    return tops[0] if len(tops) == 1 else None


def selection_hits(frame: MatLike, centers: tuple[Point, ...]) -> tuple[int, ...]:
    """框色随动画在亮黄和黄绿间变化。四边分别取样，忽略格心和相邻格的单边。"""
    hits = []
    for i, p in enumerate(centers):
        x, y = p.x, p.y
        r, g, b = np.moveaxis(frame[y-65:y+64, x-55:x+54], 2, 0)
        mask = (r > 120) & (g > 140) & (b < 100)
        sides = (mask[10:-10, :9], mask[10:-10, -9:],
                 mask[:10, 9:-9], mask[-10:, 9:-9])
        counts = [side.sum() for side in sides]
        if min(counts) > 135 and sum(counts) > 1000:
            hits.append(i)
    return tuple(hits)


def selected(frame: MatLike, centers: tuple[Point, ...]) -> int | None:
    hits = selection_hits(frame, centers)
    return hits[0] if len(hits) == 1 else None


def read_card(ctx: ZContext, frame: MatLike, top: int, trace: dict | None = None) -> str | None:
    """只 OCR 名称和类型两行，不根据图案、价值或描述补全物品名。"""
    if trace is None:
        trace = {}

    def record(parts):
        return [{"文字": str(m.data or "")[:64], "置信度": round(float(m.confidence), 4)}
                for m in parts]

    def read(x1, y1, x2, y2, *, scale=1):
        crop = frame[top+y1:top+y2, x1:x2].copy()
        if scale > 1:
            crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
        return ctx.ocr_service.get_ocr_result_list(crop)

    tags = sorted(read(943, 48, 1073, 80), key=lambda m: m.x)
    trace["类别"] = record(tags)
    tag = "".join((m.data or "") for m in tags).replace(" ", "")
    if not tags or not all(float(m.confidence) >= MIN_CONFIDENCE for m in tags):
        trace["原因"] = "类别置信度不足" if tags else "未读到类别"
        return None
    if tag in ("骸影", "蓝图", "战术道具", "战术棱镜", "迷宫存盘", "数据存盘", "高速合成盘", "高速存盘"):
        trace["原因"] = "排除类别"
        return EXCLUDED
    if tag != "贵重物品":
        trace["原因"] = "类别不匹配"
        return None
    title = read(913, 5, 1171, 49)
    trace["名称"] = record(title)
    raw = "".join((m.data or "") for m in sorted(title, key=lambda m: m.x))
    if _key(raw).startswith(("骸影", "蓝图", "高速迷宫存盘", "常规迷宫存盘", "高速存盘", "高速合成盘")):
        trace["原因"] = "排除标题"
        return EXCLUDED
    value = full_name(title)
    if not raw.strip():
        trace["原因"] = "未读到名称"
    elif any(not float(m.confidence) >= MIN_CONFIDENCE for m in title):
        # 只有首读全文已经唯一命中标准名称，才允许核验同一帧的放大图。
        candidate = _match_title(title, 0.0)
        if candidate is not None:
            reread = read(913, 5, 1171, 49, scale=2)
            trace["名称放大补读"] = record(reread)
            if _match_title(reread, MIN_CONFIDENCE, scale=2) == candidate:
                trace["候选"] = candidate
                return candidate
        trace["原因"] = "名称置信度不足"
    elif not value:
        trace["原因"] = "标题未匹配唯一完整名称"
    else:
        trace["候选"] = value
    return value
