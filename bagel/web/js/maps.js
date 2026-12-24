import { MAX_SCALE, canvas, ctx, getSpawn, shownRoute, state, wrap } from './state.js';
import { call } from './api.js';
import { colors } from './theme.js';

let draw, globalToScreen, hidePointMenu, renderAll, selectMap;

export function bindMapCallbacks(callbacks) {
  ({ draw, globalToScreen, hidePointMenu, renderAll, selectMap } = callbacks);
}

// ---------- 地图 ----------

function layerKey(layer) { return layer.map_id + '/' + layer.name; }

function resizeCanvas() {
  const rect = wrap.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.max(1, Math.floor(rect.width * dpr));
  canvas.height = Math.max(1, Math.floor(rect.height * dpr));
  canvas.style.width = rect.width + 'px';
  canvas.style.height = rect.height + 'px';
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  if (state.autoFit && state.activeMap) fitMap();
  draw();
}

function loadImage(layer) {
  const key = layerKey(layer);
  if (state.images[key]) return Promise.resolve(state.images[key]);
  return new Promise((resolve) => {
    const img = new Image();
    img.onload = () => { state.images[key] = img; resolve(img); };
    img.onerror = () => { state.images[key] = null; resolve(null); };
    img.src = 'assets/game_data/map_locator/' + layer.image;
  });
}

// 分层所属楼层；没写楼层的分层归到名字为空串的唯一楼层。
function floorOf(layerName) {
  const layer = state.byName[layerName];
  return layer && layer.floor ? layer.floor : '';
}

// 把同一张地图、同一楼层的分块按 origin 贴到一块离屏画布上，每个楼层一张，
// 不同楼层平面上重叠，不能叠在一起画。所有楼层的画布同尺寸、同原点，坐标换算不分楼层。
// 每次都从 state.images 的原图生成两套缓存，避免反复处理已反相的像素。
function buildMapComposites() {
  const groups = {};
  state.layers.forEach(l => {
    if (!groups[l.map_id]) groups[l.map_id] = [];
    groups[l.map_id].push(l);
  });
  state.maps = {};
  state.layerCanvases = {};
  Object.keys(groups).forEach(mid => {
    const items = groups[mid];
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    items.forEach(l => {
      const img = state.images[layerKey(l)];
      if (!img) return;
      x0 = Math.min(x0, l.origin[0]);
      y0 = Math.min(y0, l.origin[1]);
      x1 = Math.max(x1, l.origin[0] + img.width);
      y1 = Math.max(y1, l.origin[1] + img.height);
    });
    if (!isFinite(x0)) return;
    const floors = {};
    const floorBounds = {};
    items.forEach(l => {
      const img = state.images[layerKey(l)];
      if (!img) return;
      const floor = l.floor || '';
      if (!floors[floor]) {
        const c = document.createElement('canvas');
        c.width = x1 - x0;
        c.height = y1 - y0;
        c.getContext('2d').imageSmoothingEnabled = false;
        floors[floor] = c;
        floorBounds[floor] = { x0: Infinity, y0: Infinity, x1: -Infinity, y1: -Infinity };
      }
      floors[floor].getContext('2d').drawImage(img, l.origin[0] - x0, l.origin[1] - y0);
      const b = floorBounds[floor];
      b.x0 = Math.min(b.x0, l.origin[0]);
      b.y0 = Math.min(b.y0, l.origin[1]);
      b.x1 = Math.max(b.x1, l.origin[0] + img.width);
      b.y1 = Math.max(b.y1, l.origin[1] + img.height);
    });
    Object.values(floors).forEach(c => styleMap(c, false));
    // floorNames 按清单里首次出现的顺序排。
    state.maps[mid] = { mapId: mid, x0, y0, x1, y1, floors, floorBounds, floorNames: Object.keys(floors), layers: items };
    items.forEach(l => {
      const img = state.images[layerKey(l)];
      if (!img) return;
      const lc = document.createElement('canvas');
      lc.width = img.width;
      lc.height = img.height;
      const lcc = lc.getContext('2d');
      lcc.imageSmoothingEnabled = false;
      lcc.drawImage(img, 0, 0);
      // 透明区保持透明：盖在压淡的楼层底图上时，这一层没有底图的地方仍能看到同楼层别的分层。
      styleMap(lc, true);
      state.layerCanvases[layerKey(l)] = lc;
    });
  });
}

// ---------- 工具栏定位 ----------

// 定位结果的文字，显示和复制用同一段。
function locatedText() {
  const l = state.located;
  return l ? '(' + l.x + ', ' + l.y + ') ' + l.layer : '';
}

function toggleTracking() {
  if (state.tracking) {
    call('track_stop', {});
    return;
  }
  state.tracking = true;
  state.trackCentered = false;
  renderMapTabs();
  call('track_start', {}).then(result => {
    // 命令被拒（录制、试跑中）时不会开始定位，这里把开关复原。
    if (!result.ok) { state.tracking = false; renderMapTabs(); }
  });
}

// ---------- 楼层 ----------

// 地图的楼层名，按清单里首次出现的顺序；分层都没写楼层时只有一个空串。
function floorsOfMap(mid) {
  const m = state.maps[mid];
  return m ? m.floorNames : [];
}

// 分层在当前地图的当前楼层上。地图只显示当前楼层的底图、节点、连线和出生点。
function onShownFloor(layerName) {
  const layer = state.byName[layerName];
  return !!layer && layer.map_id === state.activeMap && floorOf(layerName) === state.activeFloor;
}

// 分层在当前地图、但不在当前楼层上。节点列表里这些行变淡。
function onOtherFloor(layerName) {
  const layer = state.byName[layerName];
  return !!layer && layer.map_id === state.activeMap && floorOf(layerName) !== state.activeFloor;
}

// 切到分层所在的楼层；分层不在当前地图上时不动。
function showFloorOf(layerName) {
  const layer = state.byName[layerName];
  if (layer && layer.map_id === state.activeMap) state.activeFloor = floorOf(layerName);
}

// 跟到分层所在的楼层（录制、试跑、持续定位跟着角色走）；楼层变了重画工具栏。
function followFloor(layerName) {
  const before = state.activeFloor;
  showFloorOf(layerName);
  if (state.activeFloor !== before && mapsReady) renderMapTabs();
}

// 进地图或换路线时的楼层：路线在本图的第一个点所在楼层，没有就取出生点所在楼层，再没有取第一个楼层。
function defaultFloor() {
  const route = shownRoute();
  const first = route ? route.points.find(p => onActiveMap(p.layer)) : null;
  if (first) return floorOf(first.layer);
  const spawn = getSpawn(state.activeSpawnId);
  if (spawn && onActiveMap(spawn.layer)) return floorOf(spawn.layer);
  return floorsOfMap(state.activeMap)[0] || '';
}

// 分层在当前地图上，不管楼层。
function onActiveMap(layerName) {
  const layer = state.byName[layerName];
  return !!layer && layer.map_id === state.activeMap;
}

// 校正当前楼层：选中节点（或它的分层）变了就跟到它的楼层；当前楼层不在本图上时取默认楼层。
// 楼层变了会重画工具栏。
function syncFloor() {
  const floors = floorsOfMap(state.activeMap);
  const before = state.activeFloor;
  const route = shownRoute();
  const p = route && state.selectedPoint >= 0 ? route.points[state.selectedPoint] : null;
  const key = p ? state.selectedKey + '#' + state.selectedPoint + '#' + p.layer : '';
  if (key !== state.floorSyncKey) {
    state.floorSyncKey = key;
    if (p) showFloorOf(p.layer);
  }
  if (!floors.includes(state.activeFloor)) state.activeFloor = defaultFloor();
  if (state.activeFloor !== before && mapsReady) renderMapTabs();
}

// 点楼层页签：选中节点不在这个楼层时取消选中，免得马上又跟回去。
function selectFloor(floor) {
  if (floor === state.activeFloor) return;
  state.activeFloor = floor;
  const route = shownRoute();
  const p = route && state.selectedPoint >= 0 ? route.points[state.selectedPoint] : null;
  if (p && !onShownFloor(p.layer)) {
    state.selectedPoint = -1;
    hidePointMenu();
  }
  state.floorSyncKey = '';
  if (state.currentLayer && !onShownFloor(state.currentLayer)) state.currentLayer = null;
  state.autoFit = true;
  fitMap();
  renderAll();
}

// ---------- 只看当前层 ----------

// 开关打开时生效的当前层：选中点所在的层；没有选中点时沿用上一次的层。
// 不在当前地图当前楼层上的层不生效。
function focusedLayer() {
  if (!state.followLayer) return null;
  const route = shownRoute();
  const p = route && state.selectedPoint >= 0 ? route.points[state.selectedPoint] : null;
  if (p && onShownFloor(p.layer)) state.currentLayer = p.layer;
  return state.currentLayer && onShownFloor(state.currentLayer) ? state.currentLayer : null;
}

// 完整分层名去掉地图前缀，用于界面显示。
function shortLayer(name) {
  const layer = state.byName[name];
  return layer ? layer.name : name;
}

function toggleFollowLayer() {
  state.followLayer = !state.followLayer;
  renderAll();
}

// 只看当前层时，别的层的节点和连线变淡。
function onFocusedLayer(layerName) {
  const focus = focusedLayer();
  return !focus || layerName === focus;
}

// 当前地图的分层，按清单顺序。
function layersOfMap(mid) {
  return state.layers.filter(l => l.map_id === mid && state.images[layerKey(l)]);
}

// 原图是深底浅线，只有亮色需要反相。楼层合图补底色，分块保留透明区。
function styleMap(canvas, keepTransparent) {
  const { width, height } = canvas;
  if (!width || !height) return;
  const cc = canvas.getContext('2d');
  if (document.documentElement.dataset.theme === 'light') {
    const data = cc.getImageData(0, 0, width, height);
    const px = data.data;
    for (let i = 0; i < px.length; i += 4) {
      if (px[i + 3]) px[i] = px[i + 1] = px[i + 2] = 255 - px[i];
    }
    cc.putImageData(data, 0, 0);
  }
  if (!keepTransparent) {
    cc.globalCompositeOperation = 'destination-over';
    cc.fillStyle = colors.page;
    cc.fillRect(0, 0, width, height);
  }
}

let mapsReady = false;

async function boot() {
  const resp = await fetch('assets/game_data/map_locator/layers.json');
  const data = await resp.json();
  state.layers = data.layers;
  state.byName = {};
  data.layers.forEach(l => { state.byName[layerKey(l)] = l; });
  await Promise.all(state.layers.map(l => loadImage(l)));
  buildMapComposites();
  mapsReady = true;
  if (!state.activeMap || !state.maps[state.activeMap]) {
    state.activeMap = state.maps['雅努斯幻境'] ? '雅努斯幻境' : Object.keys(state.maps)[0] || null;
  }
  state.activeFloor = defaultFloor();
  state.autoFit = true;
  fitMap();
  renderAll();
  focusRoute();
}

function renderMapTabs() {
  const box = document.getElementById('mapTabs');
  box.innerHTML = '';
  Object.keys(state.maps).forEach(mid => {
    const el = document.createElement('button');
    el.className = 'mapTab' + (mid === state.activeMap ? ' active' : '');
    el.textContent = mid;
    el.onclick = () => selectMap(mid);
    box.appendChild(el);
  });
  // 有多个楼层的地图一次只显示一个楼层：不同楼层在平面上重叠，叠在一起分不清。
  const floors = floorsOfMap(state.activeMap);
  if (floors.length > 1) {
    const group = document.createElement('div');
    group.className = 'floor-tabs';
    floors.forEach(floor => {
      const b = document.createElement('button');
      b.className = 'small' + (floor === state.activeFloor ? ' on' : '');
      b.textContent = floor;
      b.title = '只显示' + floor + '的底图、节点和出生点';
      b.onclick = () => selectFloor(floor);
      group.appendChild(b);
    });
    box.appendChild(group);
  }
  const tools = document.createElement('div');
  tools.className = 'map-tools';
  const layers = layersOfMap(state.activeMap).filter(l => (l.floor || '') === state.activeFloor);
  const locate = document.createElement('button');
  locate.className = 'small' + (state.tracking ? ' on' : '');
  locate.textContent = state.tracking ? '停止定位' : '定位';
  locate.title = state.tracking ? '停止持续定位'
    : '切到游戏持续定位，实时显示角色的全局坐标与分层；回到编辑器时暂停，再点一下停止';
  locate.disabled = !state.tracking && (state.recording || state.trial);
  locate.onclick = toggleTracking;
  tools.appendChild(locate);
  if (state.located) {
    const span = document.createElement('span');
    span.className = 'located';
    span.id = 'locatedText';
    span.textContent = locatedText();
    span.title = '可以选中复制，也可以点「复制」';
    tools.appendChild(span);
    const copy = document.createElement('button');
    copy.className = 'small';
    copy.textContent = '复制';
    copy.title = '把坐标与分层复制到剪贴板';
    copy.onclick = () => {
      const text = locatedText();
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).catch(() => {});
      }
      call('copy_text', { text });
    };
    tools.appendChild(copy);
  }
  if (layers.length > 1) {
    const b = document.createElement('button');
    b.className = 'small' + (state.followLayer ? ' on' : '');
    b.textContent = '只看当前层';
    b.title = '只看选中节点所在的层：同楼层别的层的底图、节点和连线变淡；选到别的层的节点时跟着切过去';
    b.onclick = toggleFollowLayer;
    tools.appendChild(b);
  }
  [['−', '缩小', () => zoomMap(1 / 1.25)], ['＋', '放大', () => zoomMap(1.25)],
    ['适应', '显示当前楼层的整张地图', () => { state.autoFit = true; fitMap(); draw(); }],
    ['看路线', '缩放到当前路线', () => focusRoute()]].forEach(([text, title, fn]) => {
    const b = document.createElement('button');
    b.className = 'small';
    b.textContent = text;
    b.title = title;
    b.onclick = fn;
    tools.appendChild(b);
  });
  box.appendChild(tools);
}

// 把当前楼层的底图范围缩放到视野中间。
function fitMap() {
  const m = state.maps[state.activeMap];
  const rect = wrap.getBoundingClientRect();
  if (!m || !rect.width || !rect.height) return;
  const b = m.floorBounds[state.activeFloor] || m;
  const pad = 24;
  const w = b.x1 - b.x0;
  const h = b.y1 - b.y0;
  state.scale = Math.min((rect.width - pad * 2) / w, (rect.height - pad * 2) / h, 4);
  state.offsetX = (rect.width - w * state.scale) / 2 - (b.x0 - m.x0) * state.scale;
  state.offsetY = (rect.height - h * state.scale) / 2 - (b.y0 - m.y0) * state.scale;
}

// 把全局坐标范围缩放到视野中间。
function frameBounds(x0, y0, x1, y1, pad) {
  const m = state.maps[state.activeMap];
  const rect = wrap.getBoundingClientRect();
  if (!m || !rect.width || !rect.height) return;
  const width = Math.max(x1 - x0, 150);
  const height = Math.max(y1 - y0, 150);
  state.scale = Math.min((rect.width - pad * 2) / width, (rect.height - pad * 2) / height, 3.5);
  state.offsetX = rect.width / 2 - ((x0 + x1) / 2 - m.x0) * state.scale;
  state.offsetY = rect.height / 2 - ((y0 + y1) / 2 - m.y0) * state.scale;
  state.autoFit = false;
  draw();
}

function focusRoute() {
  const route = shownRoute();
  const pts = route ? route.points.filter(p => onShownFloor(p.layer)) : [];
  if (pts.length) {
    frameBounds(
      Math.min(...pts.map(p => p.x)) - 25, Math.min(...pts.map(p => p.y)) - 25,
      Math.max(...pts.map(p => p.x)) + 25, Math.max(...pts.map(p => p.y)) + 25, 70
    );
    return;
  }
  const spawn = getSpawn(state.activeSpawnId);
  if (spawn && spawn.map_id === state.activeMap) {
    frameBounds(spawn.x - 120, spawn.y - 90, spawn.x + 120, spawn.y + 90, 48);
    return;
  }
  state.autoFit = true;
  fitMap();
  draw();
}

// 只把视野外的节点移到画布中心，保留当前缩放。
function panIntoView(x, y) {
  const screen = globalToScreen(x, y);
  const { width, height } = wrap.getBoundingClientRect();
  if (!screen || !width || !height) return;
  const [sx, sy] = screen;
  if (sx >= 0 && sx < width && sy >= 0 && sy < height) return;
  state.autoFit = false;
  state.offsetX += width / 2 - sx;
  state.offsetY += height / 2 - sy;
}

function zoomMap(factor) {
  const rect = wrap.getBoundingClientRect();
  const x = rect.width / 2, y = rect.height / 2;
  const bx = (x - state.offsetX) / state.scale;
  const by = (y - state.offsetY) / state.scale;
  state.scale = Math.min(Math.max(state.scale * factor, 0.05), MAX_SCALE);
  state.offsetX = x - bx * state.scale;
  state.offsetY = y - by * state.scale;
  state.autoFit = false;
  draw();
}

export { layerKey, resizeCanvas, floorOf, buildMapComposites, locatedText, onShownFloor, onOtherFloor, showFloorOf, followFloor, defaultFloor, syncFloor, focusedLayer, shortLayer, onFocusedLayer, layersOfMap, mapsReady, boot, renderMapTabs, fitMap, focusRoute, panIntoView };
