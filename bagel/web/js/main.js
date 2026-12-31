import { $, DRAG_THRESHOLD, MAX_SCALE, canEdit, savedRoute, hud, state, wrap } from './state.js';
import { clampToMap, cycleOverlap, draw, globalToScreen, hitPoint, hitSegment, hitSpawn, localMouse, pressPoint, renderHud, toGlobal } from './canvas.js';
import { afterEdit, choosePoint, cancelInsert, deletePoint, hidePointMenu, insertPointAfter, isTypingTarget, nudgePoint, pointMenu, renderAll, renderDetail, showPointMenu } from './point_editor.js';
import { bindMapCallbacks, boot, buildMapComposites, centerPoint, layerKey, layersOfMap, mapsReady, onShownFloor, resizeCanvas, shortLayer } from './maps.js';
import { bindDraftCallbacks, guardUnsaved, recordHistory, redoEdit, saveDraft, undoEdit } from './draft.js';
import { bindListCallbacks, renderRouteList, selectMap, selectRoute, selectSpawn } from './route_list.js';
import { openCreateRoute, openManage, openRecordDialog } from './modal.js';
import { applyTheme, bindThemeRedraw } from './theme.js';
import { AUTH_TOKEN, DEFAULT_KEY_HINTS, call, notify, renderKeyHints, setTopStatus, syncTopBar } from './api.js';
import { modalOpen } from './dialogs.js';
import { startTrial } from './trial.js';
import { bindSegmentCallbacks, manageChain, pickCut } from './segments.js';
import { bindMarkers, hitMarker, markerCard } from './markers.js';
import { packs } from './packs.js';
import { connectEvents, initialState } from './events.js';

// 先装配跨模块操作，再监听输入和建立 SSE 连接。
bindThemeRedraw(() => {
  if (mapsReady) buildMapComposites();
  draw();
});
bindMapCallbacks({ draw, globalToScreen, hidePointMenu, renderAll, selectMap });
bindMarkers({ insertPointAfter, draw, globalToScreen });
bindListCallbacks({ openManage, renderAll });
bindDraftCallbacks({ selectRoute, afterEdit, renderAll });
bindSegmentCallbacks({ cancelInsert, renderAll });

function layerAt(x,y,previous) {
  if (state.region && onShownFloor(state.region)) return state.region;
  const layers = layersOfMap(state.activeMap).map(layerKey).filter(onShownFloor);
  const hits = layers.filter(key => {
    const [ox,oy] = state.byName[key].origin;
    return state.layerCanvases[key].getContext('2d').getImageData(x-ox,y-oy,1,1).data[3];
  });
  return hits.includes(previous) ? previous : hits[0] || (layers.includes(previous) ? previous : layers[0]);
}

wrap.addEventListener('contextmenu', e => {
  e.preventDefault();
  const hit = hitPoint(...localMouse(e));
  if (hit >= 0) showPointMenu(hit,e.clientX,e.clientY);
  else cancelInsert();
});
wrap.addEventListener('dblclick',e => {
  if (!canEdit() || state.drawing || hitPoint(...localMouse(e)) >= 0) return;
  const seg = hitSegment(...localMouse(e));
  if (seg && seg.index < state.draft.points.length-1) insertPointAfter(seg.index,seg.x,seg.y,seg.layer);
});
wrap.addEventListener('mousedown', e => {
  if (e.button !== 0 && e.button !== 1) return;
  const [mx,my] = localMouse(e);
  hidePointMenu();
  $('markerCard').hidden = true;
  if (e.button === 0 && !state.recording) {
    if (canEdit() && (state.drawing || state.insertAfter >= 0)) {
      const [x,y] = toGlobal(mx,my);
      const index = state.drawing ? state.draft.points.length-1 : state.insertAfter;
      const previous = state.draft.points[index]?.layer;
      const layer = layerAt(x,y,previous);
      if (previous && layer !== previous) notify('切换至 ' + shortLayer(layer));
      insertPointAfter(index,x,y,layer);
      return;
    }
    const hit = pressPoint(mx,my);
    if (hit >= 0) {
      if (state.cut) return pickCut(hit);
      const p = state.draft?.points[hit];
      if (!canEdit() || !p) return choosePoint(cycleOverlap(hit));
      state.dragPoint = hit;
      state.dragMoved = false;
      state.dragOrigin = {mx,my,x:p.x,y:p.y};
      choosePoint(hit);
      return;
    }
    const marker = hitMarker(mx,my);
    if (!state.cut && marker) return markerCard(marker);
    const spawn = hitSpawn(mx,my);
    if (spawn && !state.cut) return guardUnsaved(() => selectSpawn(spawn.spawn_id));
  }
  state.autoFit = false;
  state.dragging = true;
  state.dragStart = [e.clientX - state.offsetX, e.clientY - state.offsetY];
  wrap.classList.add('dragging');
});

wrap.addEventListener('mousemove', (e) => {
  const [mx, my] = localMouse(e);

  if (state.dragPoint >= 0 && canEdit()) {
    const o = state.dragOrigin;
    const p = state.draft.points[state.dragPoint];
    if (!p || !o) return;
    if (!state.dragMoved) {
      if (Math.hypot(mx - o.mx, my - o.my) < DRAG_THRESHOLD) return;
      recordHistory();
      state.dragMoved = true;
    }
    // 按鼠标位移移动，不把点吸到光标上：从点边缘按下也不会先跳一下。
    [p.x, p.y] = clampToMap(
      o.x + Math.round((mx - o.mx) / state.scale),
      o.y + Math.round((my - o.my) / state.scale)
    );
    $('pointX').value = p.x;
    $('pointY').value = p.y;
    state.draft.revision++;
    draw();
    return;
  }

  state.hoverMap = toGlobal(mx, my);
  if (state.drawing || state.insertAfter >= 0) {
    state.mouseMap = state.hoverMap;
    draw();
    return;
  }

  if (state.dragging) return;
  renderHud();

  if (canEdit() && hitPoint(mx, my) >= 0) { wrap.style.cursor = 'move'; return; }
  if (canEdit() && hitSegment(mx, my)) { wrap.style.cursor = 'copy'; return; }
  if (!state.recording && hitSpawn(mx, my)) { wrap.style.cursor = 'pointer'; return; }
  wrap.style.cursor = '';
});

// 松开事件挂在 window 上：拖点时鼠标可能已经移出画布，
// 挂在画布上会收不到 mouseup，点位就一直跟着鼠标走。
window.addEventListener('mouseup', (e) => {
  if (state.dragPoint >= 0) {
    const moved = state.dragMoved;
    let index = state.dragPoint;
    state.dragPoint = -1;
    state.dragMoved = false;
    state.dragOrigin = null;
    if (moved) {
      afterEdit();
    } else if (e.button === 0) {
      index = cycleOverlap(index);
      state.selectedPoint = index;
      renderDetail();
      draw();

    }
    return;
  }
  if (state.dragging) {
    state.dragging = false;
    wrap.classList.remove('dragging');
    wrap.style.cursor = '';
  }
});

// 点在菜单外面就收起菜单
window.addEventListener('mousedown', (e) => {
  if (!pointMenu.contains(e.target)) hidePointMenu();
}, true);

window.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
    e.preventDefault();
    if (!modalOpen()) saveDraft();
    return;
  }
  if (e.key === 'Escape') {
    if (modalOpen()) return;
    if (state.cut) return $('cancelCut').click();
    $('markerCard').hidden = $('markerPanel').hidden = $('positionBar').hidden = true;
    cancelInsert();
    hidePointMenu();
    return;
  }
  // 输入框和下拉框里的按键留给它们自己（比如在坐标框里撤销输入）。
  if (modalOpen() || isTypingTarget(e.target)) return;
  const key = e.key.toLowerCase();
  if ((e.ctrlKey || e.metaKey) && (key === 'y' || (key === 'z' && e.shiftKey))) {
    e.preventDefault();
    redoEdit();
    return;
  }
  if ((e.ctrlKey || e.metaKey) && key === 'z') {
    e.preventDefault();
    undoEdit();
    return;
  }
  if (!canEdit() || state.selectedPoint < 0 || e.ctrlKey || e.metaKey || e.altKey) return;
  const step = e.shiftKey ? 5 : 1;
  const moves = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
  if (moves[e.key]) {
    e.preventDefault();
    hidePointMenu();
    nudgePoint(moves[e.key][0], moves[e.key][1]);
    return;
  }
  if (e.key === 'Delete' && state.selectedPoint > 0) {
    e.preventDefault();
    hidePointMenu();
    deletePoint(state.selectedPoint);
  }
});

wrap.addEventListener('mouseleave', () => {
  state.hoverMap = null;
  renderHud();
  if (state.drawing || state.insertAfter >= 0) {
    state.mouseMap = null;
    draw();
  }
});

window.addEventListener('mousemove', (e) => {
  if (!state.dragging) return;
  state.offsetX = e.clientX - state.dragStart[0];
  state.offsetY = e.clientY - state.dragStart[1];
  draw();
});

wrap.addEventListener('wheel', (e) => {
  e.preventDefault();
  const rect = wrap.getBoundingClientRect();
  const mx = e.clientX - rect.left;
  const my = e.clientY - rect.top;
  const before = [(mx - state.offsetX) / state.scale, (my - state.offsetY) / state.scale];
  const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
  state.scale = Math.min(Math.max(state.scale * factor, 0.05), MAX_SCALE);
  state.autoFit = false;
  state.offsetX = mx - before[0] * state.scale;
  state.offsetY = my - before[1] * state.scale;
  draw();
}, { passive: false });

new ResizeObserver(resizeCanvas).observe(wrap);
let lastClick;
$('detailList').addEventListener('click', e => {
  const point = e.target.closest('.point');
  if (!point || state.cut || state.recording) return;
  const i = Number(point.dataset.index);
  if (lastClick?.i === i && e.timeStamp - lastClick.time < 400) choosePoint(i,true);
  lastClick = {i,time:e.timeStamp};
});
$('theme').onclick = () => applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
$('foldLeft').onclick = () => { $('routeSection').hidden = !$('routeSection').hidden; };
$('foldRight').onclick = () => { $('right').hidden = !$('right').hidden; };
$('search').oninput = renderRouteList;
$('routesTab').onclick = () => { state.partsTab = false; renderRouteList(); };
$('partsTab').onclick = () => { state.partsTab = true; renderRouteList(); };
$('drawMode').onclick = () => {
  state.drawing = !state.drawing;
  state.insertAfter = -1;
  renderDetail();
  draw();
};
$('pack').onclick = () => guardUnsaved(packs);
$('chain').onclick = () => guardUnsaved(() => manageChain(savedRoute()));
$('back').onclick = () => guardUnsaved(() => selectRoute(state.backKey));
$('trialStart').onclick = () => startTrial();
$('locate').onclick = async () => {
  const route = savedRoute();
  const draft = state.draft;
  const result = await call('locate',route?.ref ? {ref:route.ref} : {map_id:state.activeMap});
  if (!result.ok || savedRoute() !== route || state.draft !== draft) return;
  const p = result.data;
  if (state.byName[p.layer]?.map_id !== state.activeMap) return notify('定位地图不一致',true);
  state.located = p;
  const bar = $('positionBar');
  bar.hidden = false;
  bar.innerHTML = '<strong></strong><button id="place">插入新点</button><button id="move">移动选中点</button><button>取消</button>';
  bar.firstChild.textContent = shortLayer(p.layer) + ' · ' + p.x + ', ' + p.y;
  $('place').disabled = !canEdit() || !draft;
  if (!draft?.points.length) $('place').textContent = '落第 1 起点';
  $('place').onclick = () => {
    if (!canEdit() || !draft) return;
    const index = draft.points[state.selectedPoint] ? state.selectedPoint : draft.points.length-1;
    insertPointAfter(index,p.x,p.y,p.layer);
    bar.hidden = true;
  };
  $('move').disabled = !canEdit() || !draft?.points[state.selectedPoint];
  $('move').onclick = () => {
    if (!canEdit() || !draft.points[state.selectedPoint]) return;
    recordHistory();
    Object.assign(draft.points[state.selectedPoint],p);
    bar.hidden = true;
    afterEdit();
  };
  bar.lastChild.onclick = () => { state.located = null; bar.hidden = true; renderAll(); };
  centerPoint(p);
};
$('saveButton').onclick = () => saveDraft();
document.getElementById('undoButton').onclick = () => undoEdit();
document.getElementById('redoButton').onclick = () => redoEdit();
document.getElementById('btnCreate').onclick = () => openCreateRoute();
document.getElementById('btnRecord').onclick = () => openRecordDialog();
document.getElementById('btnManage').onclick = () => guardUnsaved(() => openManage());
document.getElementById('btnStopRecord').onclick = async () => {
  if (!state.recording || state.stoppingRecord) return;
  state.stoppingRecord = true;
  syncTopBar();
  const res = await call('record_stop', {});
  if (!res.ok) {
    state.stoppingRecord = false;
    syncTopBar();
  }
};

async function startEditor() {
  renderKeyHints(DEFAULT_KEY_HINTS);
  syncTopBar();
  resizeCanvas();
  if (!AUTH_TOKEN) {
    setTopStatus('缺少访问令牌，请从绝区零一条龙设置页重新打开路线编辑器', true);
    hud.textContent = '缺少访问令牌，请从设置页重新打开';
    state.serverClosed = true;
    syncTopBar();
    return;
  }
  try {
    await boot();
  } catch (err) {
    const msg = err && err.message ? err.message : String(err);
    setTopStatus('地图底图载入失败：' + msg, true);
    hud.textContent = '地图底图载入失败';
    return;
  }
  try { await initialState(); } catch (error) { notify(error.message,true); }
  connectEvents();
}

startEditor();
