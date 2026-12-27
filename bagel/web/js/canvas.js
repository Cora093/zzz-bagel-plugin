import { LINE_HIT_RADIUS, POINT_HIT_RADIUS, SPAWN_HIT_RADIUS, $, ctx, hud, viewPoints, shownRoute, spawnsOnMap, state, wrap } from './state.js';
import { focusedLayer, onFocusedLayer, onShownFloor, shortLayer, syncFloor } from './maps.js';
import { notify } from './api.js';
import { colors, kindColor } from './theme.js';
import { drawMarkers } from './markers.js';
import { cutLabel, inCut } from './segments.js';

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
  viewPoints(route).forEach((p, index) => {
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
  const points = viewPoints(route);
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1];
    const b = points[i];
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
  drawMarkers();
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
    if (x < 0 || x > rect.width || y < 0 || y > rect.height) { ctx.restore(); return; }
    const ly = y + 70 < rect.height ? y + 46 : y - 64;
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
    const pts = viewPoints(route)
      .map((p, i) => ({ p, order: i + 1 }))
      .filter(it => onShownFloor(it.p.layer));
    // 相邻点连成折线。跨层的一段（上下楼）画虚线；只看一层时，两端都不在这层的连线变淡。
    for (let i = 1; i < pts.length; i++) {
      const a = pts[i - 1], b = pts[i];
      const sa = globalToScreen(a.p.x, a.p.y);
      const sb = globalToScreen(b.p.x, b.p.y);
      if (!sa || !sb || b.order !== a.order + 1) continue;
      ctx.save();
      if (a.p.layer !== b.p.layer) ctx.setLineDash([6, 5]);
      ctx.globalAlpha = onFocusedLayer(a.p.layer) || onFocusedLayer(b.p.layer) ? 1 : 0.25;
      const highlight = inCut(a.order - 1) && inCut(b.order - 1);
      ctx.strokeStyle = highlight ? '#00ddea' : colors.path;
      ctx.lineWidth = highlight ? 5 : 2.4;
      ctx.beginPath();
      ctx.moveTo(sa[0], sa[1]);
      ctx.lineTo(sb[0], sb[1]);
      ctx.stroke();
      ctx.restore();
    }
    // 选中点最后画，几个点叠在一起时它在最上面。
    const ordered = pts.filter(it => it.order - 1 !== state.selectedPoint)
      .concat(pts.filter(it => it.order - 1 === state.selectedPoint));
    const labels = [];
    ordered.forEach(it => {
      const s = globalToScreen(it.p.x, it.p.y);
      if (!s) return;
      ctx.globalAlpha = onFocusedLayer(it.p.layer) ? 1 : 0.3;
      const i = it.order - 1;
      const selected = i === state.selectedPoint;
      if (selected || inCut(i)) {
        ctx.beginPath();
        ctx.arc(s[0], s[1], 12, 0, Math.PI * 2);
        ctx.strokeStyle = inCut(i) ? '#00ddea' : colors.marker;
        ctx.lineWidth = 2.5;
        ctx.stroke();
      }
      ctx.beginPath();
      ctx.arc(s[0], s[1], selected ? 7 : 5, 0, Math.PI * 2);
      ctx.fillStyle = colors[kindColor(it.p.kind)];
      ctx.fill();
      const first = i === 0 && !route.spawn_id && route.role !== 'room';
      const tag = state.dragMoved && selected ? '('+it.p.x+', '+it.p.y+')' : cutLabel(i) || (first ? '自定义起点' : '');
      const gap = Math.max(14,44 - 8 * state.scale);
      if (selected || tag || !i || state.scale > 3 || labels.every(([x,y]) => Math.hypot(x-s[0],y-s[1]) > gap)) {
        labels.push(s);
        drawPointNumber(it.order, s[0] + 8, s[1] - 6);
      }
      if (tag) {
        ctx.save();
        ctx.font = 'bold 12px Microsoft YaHei UI';
        const width = ctx.measureText(tag).width + 14;
        const x = s[0] + width + 28 < rect.width ? s[0] + 23 : s[0] - width - 23;
        const y = Math.max(2, Math.min(rect.height - 23, s[1] - 10));
        ctx.fillStyle = cutLabel(i) ? '#43f2fc' : colors.spawn;
        ctx.beginPath();
        ctx.roundRect(x,y,width,21,6);
        ctx.fill();
        ctx.fillStyle = '#152334';
        ctx.fillText(tag,x+7,y+15);
        ctx.restore();
      }
      ctx.globalAlpha = 1;
    });
  }

  // 插入模式：从锚点拉一条跟着鼠标走的虚线，提示下一个点会落在哪
  if ((state.drawing || state.insertAfter >= 0) && route && state.mouseMap) {
    const anchor = state.drawing ? route.points.at(-1) : route.points[state.insertAfter];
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
  if ($('zoom')) $('zoom').textContent = Math.round(state.scale*100)+'%';
  const p = route && viewPoints(route)[state.selectedPoint];
  const cursor = state.hoverMap ? ' · ('+state.hoverMap.join(', ')+')' : '';
  const mode = state.drawing ? '连续画点 · Esc 结束' : state.insertAfter >= 0 ? '插入途经点 · Esc 取消' : state.activeMap;
  hud.textContent = mode + cursor + (p ? ' · 点位 '+(state.selectedPoint+1)+' · '+shortLayer(p.layer)+' · ('+p.x+', '+p.y+')' : '');
}

export { toMapCanvas, toGlobal, globalToScreen, localMouse, hitPoint, pressPoint, cycleOverlap, clampToMap, hitSpawn, hitSegment, draw, renderHud };
