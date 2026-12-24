import { DRAG_THRESHOLD, MAX_SCALE, canEdit, hasUnsavedEdits, hud, state, wrap } from './state.js';
import { clampToMap, cycleOverlap, draw, globalToScreen, hitPoint, hitSegment, hitSpawn, localMouse, pressPoint, renderHud, toGlobal } from './canvas.js';
import { afterEdit, cancelInsert, deletePoint, hidePointMenu, insertPointAfter, isTypingTarget, nudgePoint, pointMenu, renderAll, renderDetail, showPointMenu } from './point_editor.js';
import { bindMapCallbacks, boot, buildMapComposites, focusedLayer, mapsReady, onFocusedLayer, resizeCanvas } from './maps.js';
import { bindDraftCallbacks, guardUnsaved, recordHistory, redoEdit, saveDraft, undoEdit } from './draft.js';
import { bindListRender, requestToggle, selectMap, selectRoute, selectSpawn, spawnOptions } from './route_list.js';
import { bindModalActions, closeModal, modalOpen, openCreateRoute, openManage, openRecordDialog, showModal } from './modal.js';
import { bindThemeRedraw } from './theme.js';
import { AUTH_TOKEN, DEFAULT_KEY_HINTS, call, renderKeyHints, setTopStatus, syncTopBar } from './api.js';
import { emit } from './extensions.js';
import { connectEvents } from './events.js';

// 先装配跨模块操作，再监听输入和建立 SSE 连接。
bindThemeRedraw(() => {
  if (mapsReady) buildMapComposites();
  draw();
});
bindMapCallbacks({ draw, globalToScreen, hidePointMenu, renderAll, selectMap });
bindDraftCallbacks({ afterEdit, renderAll, closeModal, showModal });
bindModalActions({ requestToggle, selectRoute, spawnOptions });
bindListRender(renderAll);

wrap.addEventListener('mousedown', (e) => {
  if (e.button !== 0) return;
  const [mx, my] = localMouse(e);
  hidePointMenu();

  if (canEdit()) {
    // 插入模式：点地图落点，不进入拖动
    if (state.insertAfter >= 0) {
      const g = toGlobal(mx, my);
      if (g) {
        const at = insertPointAfter(state.insertAfter, g[0], g[1], focusedLayer());
        state.insertAfter = -1;
        state.selectedPoint = at;
        afterEdit();
      }
      return;
    }
    const hit = pressPoint(mx, my);
    if (hit >= 0 && !onFocusedLayer(state.draft.points[hit].layer)) {
      state.selectedPoint = hit;
      renderDetail();
      draw();
      return;
    }
    if (hit >= 0) {
      const p = state.draft.points[hit];
      state.dragPoint = hit;
      state.dragMoved = false;
      state.dragOrigin = { mx, my, x: p.x, y: p.y };
      state.selectedPoint = hit;
      draw();
      return;
    }
    // 点在线上就插一个途径点，不然就是平移底图
    const seg = hitSegment(mx, my);
    if (seg) {
      const at = insertPointAfter(seg.index, seg.x, seg.y, seg.layer);
      state.selectedPoint = at;
      afterEdit();
      return;
    }
  } else if (!state.recording) {
    let hit = pressPoint(mx, my);
    if (hit >= 0) {
      hit = cycleOverlap(hit);
      state.selectedPoint = hit;
      renderDetail();
      draw();
      return;
    }
  }

  if (!state.recording) {
    const spawn = hitSpawn(mx, my);
    if (spawn && spawn.spawn_id !== state.activeSpawnId) {
      guardUnsaved(() => selectSpawn(spawn.spawn_id));
      return;
    }
  }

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
    state.draft.revision++;
    draw();
    return;
  }

  state.hoverMap = toGlobal(mx, my);
  if (state.insertAfter >= 0) {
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
      showPointMenu(index, e.clientX, e.clientY);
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
    if (modalOpen()) { closeModal(); return; }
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
  if (state.insertAfter >= 0) {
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

window.addEventListener('resize', resizeCanvas);
window.addEventListener('beforeunload', (e) => {
  if (hasUnsavedEdits()) {
    e.preventDefault();
    e.returnValue = '';
  }
});
document.getElementById('saveButton').onclick = () => saveDraft();
document.getElementById('undoButton').onclick = () => undoEdit();
document.getElementById('redoButton').onclick = () => redoEdit();
document.getElementById('btnCreate').onclick = () => openCreateRoute();
document.getElementById('btnRecord').onclick = () => openRecordDialog();
document.getElementById('btnManage').onclick = () => openManage();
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
document.getElementById('btnStopTrial').onclick = () => call('test_stop', {});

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
  emit('pack', {state});
  connectEvents();
}

startEditor();
