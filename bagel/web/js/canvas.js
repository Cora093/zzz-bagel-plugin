import { LINE_HIT_RADIUS, POINT_HIT_RADIUS, SPAWN_HIT_RADIUS, busyReason, canEdit, ctx, getSpawn, hud, isCustom, shownRoute, spawnsOnMap, state, wrap } from './state.js';
import { focusedLayer, onFocusedLayer, onShownFloor, shortLayer, syncFloor } from './maps.js';
import { notify } from './api.js';
import { colors, kindColor } from './theme.js';
import { emit } from './extensions.js';

// ---------- 地图坐标与编辑 ----------

function toScreen(x, y) {
  return [state.offsetX + x * state.scale, state.offsetY + y * state.scale];
}

// 全局坐标 → 当前大地图画布坐标
function toMapCanvas(x, y) {
  const m = state.maps[state.activeMap];
  if (!m) return null;
  return [x - m.x0, y - m.y0];
}

// 屏幕坐标 → 全局坐标，取整并夹到底图范围内。
// 必须取整：定位返回的是整数像素，点坐标若带小数，
// 距离会出现 0.5px 这种值，到达判定就永远对不上。
function toGlobal(sx, sy) {
  const m = state.maps[state.activeMap];
  if (!m) return null;
  const x = (sx - state.offsetX) / state.scale + m.x0;
  const y = (sy - state.offsetY) / state.scale + m.y0;
  return [
    Math.round(Math.min(Math.max(x, m.x0), m.x1)),
    Math.round(Math.min(Math.max(y, m.y0), m.y1))
  ];
}

function globalToScreen(x, y) {
  const c = toMapCanvas(x, y);
  return c ? toScreen(c[0], c[1]) : null;
}

function localMouse(e) {
  const rect = wrap.getBoundingClientRect();
  return [e.clientX - rect.left, e.clientY - rect.top];
}

function visibleRoutePoints() {
  const route = shownRoute();
  const out = [];
  if (!route) return out;
  route.points.forEach((p, index) => {
    if (!onShownFloor(p.layer)) return;
    const s = globalToScreen(p.x, p.y);
    if (s) out.push({ index: index, p: p, s: s });
  });
  return out;
}

// 命中半径内的全部点，按距离由近到远排。几个点叠在一起时靠它轮流选中。
// 只看当前层时，当前层的点优先：这里有当前层的点就只返回它们，别的层的点压在下面也点不到。
function hitPoints(mx, my) {
  const hits = visibleRoutePoints()
    .map(it => ({ index: it.index, d: Math.hypot(it.s[0] - mx, it.s[1] - my), on: onFocusedLayer(it.p.layer) }))
    .filter(it => it.d <= POINT_HIT_RADIUS)
    .sort((a, b) => a.d - b.d);
  const own = hits.filter(it => it.on);
  return (own.length ? own : hits).map(it => it.index);
}

function hitPoint(mx, my) {
  const hits = hitPoints(mx, my);
  return hits.length ? hits[0] : -1;
}

// 按下节点：已选中的点在命中里就继续用它（好拖动），否则取最近的点。
function pressPoint(mx, my) {
  const hits = hitPoints(mx, my);
  state.pressHits = hits;
  state.pressWasSelected = hits.includes(state.selectedPoint);
  if (!hits.length) return -1;
  return state.pressWasSelected ? state.selectedPoint : hits[0];
}

// 点了已选中的点而没拖动：如果这里叠着别的点，就切到下一个。
function cycleOverlap(index) {
  const hits = state.pressHits;
  if (!state.pressWasSelected || hits.length < 2) return index;
  const next = hits[(hits.indexOf(index) + 1) % hits.length];
  notify('这里叠着 ' + hits.length + ' 个点，已切到第 ' + (next + 1) + ' 点');
  return next;
}

// 把全局坐标夹到当前地图范围内。
function clampToMap(x, y) {
  const m = state.maps[state.activeMap];
  if (!m) return [x, y];
  return [Math.min(Math.max(x, m.x0), m.x1), Math.min(Math.max(y, m.y0), m.y1)];
}

function hitSpawn(mx, my) {
  let best = null;
  let bestDist = SPAWN_HIT_RADIUS;
  spawnsOnMap(state.activeMap).filter(s => onShownFloor(s.layer)).forEach(s => {
    const xy = globalToScreen(s.x, s.y);
    if (!xy) return;
    const d = Math.hypot(xy[0] - mx, xy[1] - my);
    if (d <= bestDist) { bestDist = d; best = s; }
  });
  return best;
}

// 命中相邻两点之间的连线，返回插到哪一对之间以及落点全局坐标
function hitSegment(mx, my) {
  const route = shownRoute();
  if (!route) return null;
  let best = null;
  let bestDist = LINE_HIT_RADIUS;
  for (let i = 1; i < route.points.length; i++) {
    const a = route.points[i - 1];
    const b = route.points[i];
    if (!onShownFloor(a.layer) || !onShownFloor(b.layer)) continue;
    if (!onFocusedLayer(a.layer) && !onFocusedLayer(b.layer)) continue;
    const sa = globalToScreen(a.x, a.y);
    const sb = globalToScreen(b.x, b.y);
    if (!sa || !sb) continue;
    const vx = sb[0] - sa[0];
    const vy = sb[1] - sa[1];
    const len2 = vx * vx + vy * vy;
    if (!len2) continue;
    let t = ((mx - sa[0]) * vx + (my - sa[1]) * vy) / len2;
    t = Math.max(0, Math.min(1, t));
    const px = sa[0] + vx * t;
    const py = sa[1] + vy * t;
    const d = Math.hypot(px - mx, py - my);
    if (d > bestDist) continue;
    bestDist = d;
    best = {
      index: i - 1, x: Math.round(a.x + (b.x - a.x) * t), y: Math.round(a.y + (b.y - a.y) * t),
      layer: focusedLayer() || a.layer
    };
  }
  return best;
}

// 序号加描边，避免与墙线或路径重合时看不清。
function drawPointNumber(order, x, y) {
  ctx.save();
  ctx.font = '13px "Microsoft YaHei UI", sans-serif';
  ctx.strokeStyle = colors.page;
  ctx.lineWidth = 3;
  ctx.strokeText(String(order), x, y);
  ctx.fillStyle = colors.number;
  ctx.fillText(String(order), x, y);
  ctx.restore();
}

function drawSpawns() {
  emit('layers', {ctx, state});
  const rect = wrap.getBoundingClientRect();
  spawnsOnMap(state.activeMap).filter(s => onShownFloor(s.layer)).forEach(s => {
    const xy = globalToScreen(s.x, s.y);
    if (!xy) return;
    const [x, y] = xy;
    const active = s.spawn_id === state.activeSpawnId;
    // 识别半径：只给当前出生点画，避免满图圆圈。
    if (active) {
      ctx.beginPath();
      ctx.arc(x, y, s.radius * state.scale, 0, Math.PI * 2);
      ctx.strokeStyle = colors.radius;
      ctx.setLineDash([5, 4]);
      ctx.lineWidth = 1.2;
      ctx.stroke();
      ctx.setLineDash([]);
    }
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(Math.PI / 4);
    ctx.fillStyle = s.isRoom ? (active ? colors['room-marker'] : colors['room-bg']) : (active ? colors.spawn : colors.surface);
    ctx.strokeStyle = s.isRoom ? colors.keycard : colors['spawn-border'];
    ctx.lineWidth = active ? 2 : 1.5;
    ctx.fillRect(-7, -7, 14, 14);
    ctx.strokeRect(-7, -7, 14, 14);
    ctx.restore();
    ctx.save();
    ctx.font = '12px "Microsoft YaHei UI", sans-serif';
    const w = ctx.measureText(s.name).width + 16;
    const lx = Math.min(rect.width - w - 6, Math.max(6, x - w / 2));
    const ly = y + 14;
    ctx.fillStyle = active ? colors['warning-bg'] : colors.surface;
    ctx.strokeStyle = active ? colors['warning-border'] : colors.border;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.rect(lx, ly, w, 22);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = active ? colors.warning : colors.secondary;
    ctx.fillText(s.name, lx + 8, ly + 15);
    ctx.restore();
  });
}

function draw() {
  const rect = wrap.getBoundingClientRect();
  ctx.clearRect(0, 0, rect.width, rect.height);
  ctx.fillStyle = colors.canvas;
  ctx.fillRect(0, 0, rect.width, rect.height);

  const m = state.maps[state.activeMap];
  if (!m) return;

  syncFloor();
  ctx.imageSmoothingEnabled = false;
  const floorCanvas = m.floors[state.activeFloor];
  const focus = focusedLayer();
  const focusCanvas = focus ? state.layerCanvases[focus] : null;
  if (focusCanvas) {
    // 当前楼层压淡当参照，再按 origin 把这一层盖上：这一层有底图的地方只看得到它自己的墙。
    const layer = state.byName[focus];
    ctx.globalAlpha = 0.3;
    ctx.drawImage(floorCanvas, state.offsetX, state.offsetY,
      floorCanvas.width * state.scale, floorCanvas.height * state.scale);
    ctx.globalAlpha = 1;
    ctx.drawImage(focusCanvas,
      state.offsetX + (layer.origin[0] - m.x0) * state.scale, state.offsetY + (layer.origin[1] - m.y0) * state.scale,
      focusCanvas.width * state.scale, focusCanvas.height * state.scale);
  } else {
    ctx.drawImage(floorCanvas, state.offsetX, state.offsetY,
      floorCanvas.width * state.scale, floorCanvas.height * state.scale);
  }

  drawSpawns();

  const route = state.recording ? null : shownRoute();
  if (route) {
    const pts = route.points
      .map((p, i) => ({ p, order: i + 1 }))
      .filter(it => onShownFloor(it.p.layer));
    // 相邻点连成折线。跨层的一段（上下楼）画虚线；只看一层时，两端都不在这层的连线变淡。
    for (let i = 1; i < pts.length; i++) {
      const a = pts[i - 1], b = pts[i];
      const sa = globalToScreen(a.p.x, a.p.y);
      const sb = globalToScreen(b.p.x, b.p.y);
      if (!sa || !sb) continue;
      ctx.save();
      if (a.p.layer !== b.p.layer) ctx.setLineDash([6, 5]);
      ctx.globalAlpha = onFocusedLayer(a.p.layer) || onFocusedLayer(b.p.layer) ? 1 : 0.25;
      ctx.strokeStyle = colors.path;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(sa[0], sa[1]);
      ctx.lineTo(sb[0], sb[1]);
      ctx.stroke();
      ctx.restore();
    }
    // 选中点最后画，几个点叠在一起时它在最上面。
    const ordered = pts.filter(it => it.order - 1 !== state.selectedPoint)
      .concat(pts.filter(it => it.order - 1 === state.selectedPoint));
    ordered.forEach(it => {
      const s = globalToScreen(it.p.x, it.p.y);
      if (!s) return;
      ctx.globalAlpha = onFocusedLayer(it.p.layer) ? 1 : 0.3;
      if (it.order - 1 === state.selectedPoint) {
        ctx.beginPath();
        ctx.arc(s[0], s[1], 12, 0, Math.PI * 2);
        ctx.strokeStyle = colors.marker;
        ctx.lineWidth = 2.5;
        ctx.stroke();
      }
      ctx.beginPath();
      ctx.arc(s[0], s[1], 7, 0, Math.PI * 2);
      ctx.fillStyle = colors[kindColor(it.p.kind)];
      ctx.fill();
      drawPointNumber(it.order, s[0] + 10, s[1] - 8);
      ctx.globalAlpha = 1;
    });
  }

  // 插入模式：从锚点拉一条跟着鼠标走的虚线，提示下一个点会落在哪
  if (state.insertAfter >= 0 && route && state.mouseMap) {
    const anchor = route.points[state.insertAfter];
    if (anchor && onShownFloor(anchor.layer)) {
      const sa = globalToScreen(anchor.x, anchor.y);
      const mp = globalToScreen(state.mouseMap[0], state.mouseMap[1]);
      if (sa && mp) {
        ctx.save();
        ctx.setLineDash([6, 4]);
        ctx.beginPath();
        ctx.moveTo(sa[0], sa[1]);
        ctx.lineTo(mp[0], mp[1]);
        ctx.strokeStyle = colors.marker;
        ctx.lineWidth = 2;
        ctx.stroke();
        ctx.restore();
        ctx.beginPath();
        ctx.arc(mp[0], mp[1], 4, 0, Math.PI * 2);
        ctx.fillStyle = colors.marker;
        ctx.fill();
      }
    }
  }

  // 录制态的临时图形只在录制中画：停止后即使状态没清干净也不留残影。
  if (state.recording) {
    state.livePoints.forEach((p, i) => {
      if (!onShownFloor(p.layer)) return;
      const s = globalToScreen(p.x, p.y);
      if (!s) return;
      const prev = i > 0 ? state.livePoints[i - 1] : null;
      if (prev && prev.layer === p.layer) {
        const ps = globalToScreen(prev.x, prev.y);
        if (ps) {
          ctx.beginPath();
          ctx.moveTo(ps[0], ps[1]);
          ctx.lineTo(s[0], s[1]);
          ctx.strokeStyle = colors.path;
          ctx.lineWidth = 1.5;
          ctx.stroke();
        }
      }
      ctx.beginPath();
      ctx.arc(s[0], s[1], 7, 0, Math.PI * 2);
      ctx.strokeStyle = colors[kindColor(p.kind)];
      ctx.lineWidth = 2.5;
      ctx.stroke();
      drawPointNumber(i + 1, s[0] + 10, s[1] - 8);
    });
    // 最后一个点到角色当前位置的引导线，跟着角色移动。
    if (state.livePoints.length && state.livePosition) {
      const last = state.livePoints[state.livePoints.length - 1];
      if (onShownFloor(last.layer)) {
        const ls = globalToScreen(last.x, last.y);
        const ps = toScreen(state.livePosition[0], state.livePosition[1]);
        if (ls) {
          ctx.save();
          ctx.setLineDash([5, 4]);
          ctx.beginPath();
          ctx.moveTo(ls[0], ls[1]);
          ctx.lineTo(ps[0], ps[1]);
          ctx.strokeStyle = colors.marker;
          ctx.lineWidth = 1.5;
          ctx.stroke();
          ctx.restore();
        }
      }
    }
    if (state.livePosition) {
      const s = toScreen(state.livePosition[0], state.livePosition[1]);
      ctx.beginPath();
      ctx.arc(s[0], s[1], 5, 0, Math.PI * 2);
      ctx.strokeStyle = colors.marker;
      ctx.lineWidth = 2;
      ctx.stroke();
    }
  }

  // 工具栏「定位」的角色位置：红色十字加圆圈。
  if (state.located && onShownFloor(state.located.layer)) {
    const s = globalToScreen(state.located.x, state.located.y);
    if (s) {
      ctx.save();
      ctx.strokeStyle = colors.marker;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(s[0], s[1], 9, 0, Math.PI * 2);
      ctx.moveTo(s[0] - 15, s[1]); ctx.lineTo(s[0] + 15, s[1]);
      ctx.moveTo(s[0], s[1] - 15); ctx.lineTo(s[0], s[1] + 15);
      ctx.stroke();
      ctx.restore();
    }
  }

  renderHud();
}

// 地图左上角的状态行；鼠标移动时只刷新这一行，不重画地图。
function renderHud() {
  const route = state.recording ? null : shownRoute();
  const spawn = getSpawn(state.activeSpawnId);
  const focus = focusedLayer();
  const cursor = state.hoverMap ? ' · 光标 (' + state.hoverMap[0] + ', ' + state.hoverMap[1] + ')' : '';
  if (state.recording) {
    hud.textContent = '录制中 · 1 途径点 2 电子保险箱 3 机械保险箱 4 普通箱子 5 门 6 电梯 7 房卡门 · 退格 删上一个点';
  } else if (state.dragPoint >= 0 && state.dragMoved && route && route.points[state.dragPoint]) {
    const p = route.points[state.dragPoint];
    hud.textContent = '拖动第 ' + (state.dragPoint + 1) + ' 点 → (' + p.x + ', ' + p.y + ')';
  } else if (state.insertAfter >= 0) {
    hud.textContent = '插入模式 · 点击地图落下第 ' + (state.insertAfter + 2) + ' 点（途径点） · Esc 取消' + cursor;
  } else {
    const mode = !route ? '未选择路线'
      : canEdit() ? '拖点移动 · 点连线插点 · 方向键微调 · Del 删点 · Ctrl+Z 撤销'
        : isCustom(route) ? busyReason() : '默认路线只读';
    const only = !state.followLayer ? '' : focus ? ' · 只看 ' + shortLayer(focus) : ' · 只看当前层：先选一个节点';
    const floor = state.activeFloor ? ' · ' + state.activeFloor : '';
    hud.textContent = state.activeMap + floor + cursor + only
      // 房间入口锚点的名称已带「入口」，不再加「出生点」前缀。
      + (spawn && spawn.map_id === state.activeMap ? ' · ' + (spawn.isRoom ? '' : '出生点 ') + spawn.name : '')
      + ' · ' + mode;
  }
}

export { toMapCanvas, toGlobal, globalToScreen, localMouse, hitPoint, pressPoint, cycleOverlap, clampToMap, hitSpawn, hitSegment, draw, renderHud };
