import { $, state, canEdit, ctx, escapeHtml as esc, KIND_LABELS } from './state.js';
import { notify, read } from './api.js';
import { drawMarkerV2 } from './icons.js';
import { onShownFloor, onFocusedLayer, shortLayer } from './maps.js';
let insertPointAfter, draw, globalToScreen;

const actions = {electronic:'electronic_safe',mechanical:'mechanical_safe',gear:'weapon_box',briefcase:'briefcase',
  data_chassis:'data_chassis',server_rack:'box',workstation:'box',trash:'trash_can',medical:'medical_station',
  luggage:'suitcase',crates:'box'};
const images = new Map();
let data, selected, loading, visible = true, quiet = false;
let hits = [];

const filterKey = 'bagel.route.markerKinds';
// 只归并旧地图标记。路线动作中的 cabinet 仍指单斗柜。
const markerKind = kind => kind === 'cabinet' ? 'crates' : kind;

function readSelection(defaults) {
  let saved;
  try {
    saved = JSON.parse(sessionStorage.getItem(filterKey));
  } catch {
    return new Set(defaults);
  }
  if (!Array.isArray(saved)) return new Set(defaults);
  const kinds = saved.map(markerKind);
  return new Set(kinds.filter(k => Object.hasOwn(actions,k)));
}

function icon(kind) {
  if (!images.has(kind)) {
    const c = document.createElement('canvas');
    c.width = c.height = 64;
    const g = c.getContext('2d');
    g.translate(32,32);
    drawMarkerV2(g,kind,58);
    images.set(kind,c);
  }
  return images.get(kind);
}

export async function refreshMarkers() {
  const map = state.activeMap;
  if (!map || loading === map || data?.map_id === map) return;
  loading = map;
  $('markerCard').hidden = true;
  try {
    const result = await read('map-markers?map=' + encodeURIComponent(map));
    if (map !== state.activeMap) return;
    data = result.data;
    for (const group of data.groups) {
      group.kinds = group.kinds.filter(k => k.id !== 'cabinet');
      const crates = group.kinds.find(k => k.id === 'crates');
      if (crates) crates.name = KIND_LABELS.box;
    }
    for (const marker of data.markers) marker.kind = markerKind(marker.kind);
    selected ??= readSelection(data.default_kinds);
    update();
  } catch (error) {
    notify(error.message,true);
  } finally {
    if (loading === map) loading = null;
  }
}

function update() {
  if (!data) return;
  const panel = $('markerPanel');
  $('markerCard').hidden = true;
  const kinds = data.groups.flatMap(g => g.kinds);
  const total = data.markers.filter(m => selected.has(m.kind)).length;
  $('filters').textContent = `参考标记 ${total}/${data.markers.length}`;
  $('markerEye').classList.toggle('on',visible);
  panel.innerHTML = `<div class="strip"><strong>地图参考标记 · ${selected.size} 类</strong><button id="dismiss">×</button></div>
    <div class="strip"><button id="defaults">默认高价值</button><button id="allKinds">全选 ${kinds.length} 类</button><button id="none">清空</button></div>
    <label><input type="checkbox" id="quiet" ${quiet ? 'checked':''}>普通杂箱降噪</label>`;
  $('dismiss').onclick = () => { panel.hidden = $('markerCard').hidden = true; };
  $('quiet').onchange = e => { quiet = e.target.checked; draw(); };
  function select(ids) {
    selected = new Set(ids);
    try {
      sessionStorage.setItem(filterKey, JSON.stringify([...selected]));
    } catch {
      // 浏览器禁用存储时仅在当前页面生效。
    }
    visible = true;
    update();
  }
  $('defaults').onclick = () => select(data.default_kinds);
  $('allKinds').onclick = () => select(kinds.map(k => k.id));
  $('none').onclick = () => select([]);
  for (const group of data.groups) {
    const rows = [{name:group.name},...group.kinds];
    for (const kind of rows) {
      const ids = kind.id ? [kind.id] : group.kinds.map(k => k.id);
      const count = data.markers.filter(m => ids.includes(m.kind)).length;
      const row = document.createElement('label');
      if (!kind.id) row.className = 'group';
      row.innerHTML = `<input type="checkbox">${kind.id ? '<canvas width="20" height="20"></canvas>' : ''}${esc(kind.name)}<small>${count}</small>`;
      if (kind.id) row.querySelector('canvas').getContext('2d').drawImage(icon(kind.id),0,0,20,20);
      const check = row.firstChild;
      check.checked = ids.every(id => selected.has(id));
      check.indeterminate = !check.checked && ids.some(id => selected.has(id));
      check.onchange = () => {
        ids.forEach(id => check.checked ? selected.add(id) : selected.delete(id));
        select(selected);
      };
      panel.append(row);
    }
  }
  panel.insertAdjacentHTML('beforeend','<p>金色虚线环 · 条件点</p>');
  draw();
}

export function drawMarkers() {
  hits = [];
  if (!visible || data?.map_id !== state.activeMap) return;
  const size = Math.min(32,Math.max(15,14 + state.scale * 2));
  for (const p of data.markers) {
    if (!selected.has(p.kind) || !onShownFloor(p.layer) || !onFocusedLayer(p.layer)) continue;
    const [x,y] = globalToScreen(p.x,p.y);
    const dot = quiet && ['luggage','crates'].includes(p.kind);
    const r = dot ? 4 : size / 2;
    ctx.save();
    ctx.globalAlpha = state.scale < 1.6 ? 0.64 : 0.94;
    if (dot) {
      ctx.fillStyle = '#cb9958';
      ctx.beginPath();
      ctx.arc(x,y,3,0,2*Math.PI);
      ctx.fill();
    } else {
      ctx.imageSmoothingEnabled = true;
      ctx.drawImage(icon(p.kind),x-r,y-r,size,size);
    }
    if (p.status === 'rotating') {
      ctx.beginPath();
      ctx.strokeStyle = '#ebaf28';
      ctx.lineWidth = 1.6;
      ctx.setLineDash([3,2]);
      ctx.arc(x,y,r+1,0,2*Math.PI);
      ctx.stroke();
    }
    ctx.restore();
    hits.push({p,x,y,r});
  }
}

export function hitMarker(mx,my) {
  let nearest, distance = Infinity;
  for (const hit of hits) {
    const d = Math.hypot(mx-hit.x,my-hit.y);
    if (d <= hit.r+2 && d < distance) {
      nearest = hit.p;
      distance = d;
    }
  }
  return nearest;
}

export function markerCard(p) {
  $('markerPanel').hidden = true;
  const card = $('markerCard');
  const kind = data.groups.flatMap(g => g.kinds).find(k => k.id === p.kind);
  let action = actions[p.kind];
  if (p.status === 'rotating' && action.endsWith('_safe')) action += '_optional';
  const points = state.draft?.points || [];
  let index = state.selectedPoint < 0 ? points.length - 1 : Math.min(state.selectedPoint,points.length - 1);
  const distance = q => q.layer === p.layer ? Math.hypot(q.x-p.x,q.y-p.y) : Infinity;
  if (points.length && distance(points[index]) > 120) {
    points.forEach((q,i) => { if (distance(q) < distance(points[index])) index = i; });
  }
  card.hidden = false;
  card.innerHTML = `<div class="strip"><canvas width="30" height="30"></canvas><strong>${esc(kind.name)} · ${p.status === 'rotating' ? '条件点' : '固定点'}</strong><button>×</button></div>
    <p>${esc(shortLayer(p.layer))} · ${p.x}, ${p.y}</p>
    <button class="primary" id="addMarker">一键加点 · ${index < 0 ? '起点' : '第 '+(index+1)+' 点后'} · ${KIND_LABELS[action]}</button>`;
  card.querySelector('canvas').getContext('2d').drawImage(icon(p.kind),0,0,30,30);
  card.querySelector('button').onclick = () => { card.hidden = true; };
  $('addMarker').disabled = !canEdit();
  $('addMarker').onclick = () => {
    if (onShownFloor(p.layer)) insertPointAfter(index,p.x,p.y,p.layer,action);
    card.hidden = true;
  };
}

export function bindMarkers(callbacks) {
  ({insertPointAfter, draw, globalToScreen} = callbacks);
  $('markerEye').onclick = () => { visible = !visible; update(); };
  $('filters').onclick = () => {
    $('markerCard').hidden = true;
    $('markerPanel').hidden = !$('markerPanel').hidden;
    $('markerCard').hidden = true;
    refreshMarkers();
  };
}
