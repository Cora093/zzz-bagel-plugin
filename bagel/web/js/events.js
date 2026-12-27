import { trialLog, trialStatus, leave, disconnectTrial } from './trial.js';
import { ROOM_PREFIX, activeRouteOf, getSpawn, hasUnsavedEdits, resetDraft, routeByKey, routeKey, routesForSpawn, state, wrap } from './state.js';
import { defaultFloor, fitMap, floorOf, focusRoute, followFloor, locatedText, renderMapTabs } from './maps.js';
import { cancelInsert, hidePointMenu, renderAll, renderDetail } from './point_editor.js';
import { openCreateRoute, openManage, openRecordDialog } from './modal.js';
import { AUTH_TOKEN, read, notify, renderKeyHints, setTopStatus, syncTopBar } from './api.js';
import { draw, toMapCanvas } from './canvas.js';
import { selectRoute } from './route_list.js';
import { applyTheme } from './theme.js';

let eventSource = null;
let initialSynced = false;
// ---------- 供事件流与内部调用 ----------
window.bagelEditor = {
  // 推送全部出生点与路线；保住当前选择和未保存的草稿。
  setData(data) {
    state.spawns = data.spawns || [];
    state.rooms = data.rooms || [];
    state.roomAnchors = state.rooms.map(r => ({
      spawn_id: ROOM_PREFIX + r.room_id, room_id: r.room_id, name: r.name, layer: r.layer, map_id: r.map_id,
      x: r.x, y: r.y, radius: r.radius, problem: r.problem, isRoom: true,
    }));
    const dirty = hasUnsavedEdits();
    state.routes = data.routes || [];
    state.anchors = data.anchors || {};
    state.chains = data.chains || [];
    for (const chain of state.chains) {
      const r = routeByKey(routeKey({kind:'chain',source:'custom',id:chain.id}));
      const room = routeByKey(routeKey(chain.segments.at(-1)));
      if (r && room?.role === 'room') r.keycard = {room:room.keycard.room,segment:'entry'};
    }
    if (state.creating) { renderAll(); return; }
    const keptDraft = state.draft;
    if (!routeByKey(state.selectedKey) && (!state.activeSpawnId || !getSpawn(state.activeSpawnId))) {
      const first = state.spawns.find(s => s.map_id === state.activeMap) || state.spawns[0];
      state.activeSpawnId = first ? first.spawn_id : null;
      if (first && !state.activeMap) state.activeMap = first.map_id;
    }
    if (!state.selectedKey || !routeByKey(state.selectedKey)) {
      const route = state.activeSpawnId
        ? (activeRouteOf(state.activeSpawnId) || routesForSpawn(state.activeSpawnId)[0]) : null;
      state.selectedKey = route ? routeKey(route) : null;
      state.cut = null;
      state.drawing = false;
      state.partsTab = !!route && route.role === 'room';
      state.selectedPoint = -1;
      resetDraft();
      state.activeFloor = defaultFloor();
    } else if ((dirty || state.saving) && keptDraft && keptDraft.key === state.selectedKey) {
      state.draft = keptDraft;
    } else {
      resetDraft(true);
    }
    renderAll();
  },
  setBusy(busy) {
    state.trial = !!busy.trial;
    if (busy.recording !== undefined) state.recording = !!busy.recording;
    if (state.trial || state.recording) cancelInsert();
    renderAll();
  },
  isDirty() { return hasUnsavedEdits(); },
  openCreate() { openCreateRoute(); },
  openRecord() { openRecordDialog(); },
  openManage() { openManage(); },
  startRecording(name) {
    const already = state.recording;
    state.recording = true;
    if (!already) state.livePoints = [];
    state.insertAfter = -1;
    hidePointMenu();
    notify('开始录制「' + name + '」');
    renderAll();
  },
  stopRecording(select) {
    // 录制态必须连同点与角色位置一起清掉：draw() 只看 livePoints
    // 非空就画，残留下来会在图上留一圈点不掉的「死点」。
    state.recording = false;
    state.stoppingRecord = false;
    state.livePoints = [];
    state.livePosition = null;
    if (select && routeByKey(routeKey(select))) selectRoute(routeKey(select));
    else renderAll();
  },
  addPoint(point) {
    state.livePoints.push(point);
    const layer = state.byName[point.layer];
    if (layer && state.activeMap !== layer.map_id) { state.activeMap = layer.map_id; renderMapTabs(); }
    followFloor(point.layer);
    renderDetail();
    draw();
  },
  popPoint() {
    state.livePoints.pop();
    renderDetail();
    draw();
  },
  setPosition(layerName, localXY) {
    const layer = layerName ? state.byName[layerName] : null;
    if (!layer || !localXY) { state.livePosition = null; draw(); return; }
    if (state.activeMap !== layer.map_id) { state.activeMap = layer.map_id; renderAll(); }
    followFloor(layerName);
    state.livePosition = toMapCanvas(localXY[0] + layer.origin[0], localXY[1] + layer.origin[1]);
    draw();
  },
  // 持续定位的一次结果：更新工具栏坐标和地图标记。开关打开后的第一次结果把视野移过去（不改缩放），
  // 之后不再动视野，免得拖不动地图。
  updateLocated(layerName, globalXY) {
    const layer = state.byName[layerName];
    if (!state.tracking || !layer || !globalXY) return;
    const first = !state.located;
    // 角色换了楼层才跟过去，平时可以切到别的楼层看。
    const floorChanged = first || floorOf(state.located.layer) !== floorOf(layerName);
    state.located = { layer: layerName, x: Math.round(globalXY[0]), y: Math.round(globalXY[1]) };
    if (floorChanged) followFloor(layerName);
    const span = document.getElementById('locatedText');
    // 已有坐标文字时原地改字，不重建工具栏，正在选中的文字不会丢。
    if (span && !first) span.textContent = locatedText();
    else renderMapTabs();
    if (!state.trackCentered) {
      state.trackCentered = true;
      if (layer.map_id !== state.activeMap) {
        notify('角色在' + layer.map_id + '，切到该地图可看到位置标记');
      } else {
        const m = state.maps[state.activeMap];
        const rect = wrap.getBoundingClientRect();
        if (m && rect.width) {
          state.autoFit = false;
          state.offsetX = rect.width / 2 - (state.located.x - m.x0) * state.scale;
          state.offsetY = rect.height / 2 - (state.located.y - m.y0) * state.scale;
        }
      }
    }
    draw();
  },
  // 持续定位结束：开关复原；出错时提示原因。坐标保留最后一次结果，方便复制。
  trackStopped(ok, message) {
    state.tracking = false;
    if (!ok && message) notify(message, true);
    renderMapTabs();
  }
};

function applyFullState(snapshot) {
  if (!snapshot) return;
  applyTheme(snapshot.theme);
  if (snapshot.key_hints) renderKeyHints(snapshot.key_hints);
  setTopStatus(snapshot.status || '就绪', !!snapshot.status_error);
  state.recording = !!snapshot.recording;
  state.trial = !!snapshot.trial;
  trialStatus(snapshot.trial_status);
  state.tracking = !!snapshot.tracking;
  const pos = state.recording ? snapshot.live_position : null;
  let recLayerName = '';
  if (state.recording) {
    state.livePoints = Array.isArray(snapshot.live_points) ? snapshot.live_points : [];
    if (pos && pos.layer && state.byName[pos.layer]) {
      recLayerName = pos.layer;
    } else if (state.livePoints.length) {
      const lastPt = state.livePoints[state.livePoints.length - 1];
      if (lastPt && lastPt.layer && state.byName[lastPt.layer]) recLayerName = lastPt.layer;
    }
    if (recLayerName) {
      const recLayer = state.byName[recLayerName];
      if (recLayer && state.maps[recLayer.map_id]) state.activeMap = recLayer.map_id;
    }
  } else {
    state.stoppingRecord = false;
    state.livePoints = [];
    state.livePosition = null;
  }
  if (snapshot.located) state.located = snapshot.located;
  window.bagelEditor.setData(snapshot);
  if (state.recording && recLayerName) {
    const recLayer = state.byName[recLayerName];
    if (recLayer && state.maps[recLayer.map_id]) {
      state.activeMap = recLayer.map_id;
      state.activeFloor = floorOf(recLayerName);
    }
    if (pos && pos.layer && pos.local_xy && state.byName[pos.layer]) {
      const posLayer = state.byName[pos.layer];
      state.livePosition = toMapCanvas(pos.local_xy[0] + posLayer.origin[0], pos.local_xy[1] + posLayer.origin[1]);
    } else {
      state.livePosition = null;
    }
    if (!initialSynced) {
      state.autoFit = true;
      fitMap();
    }
    renderAll();
  }
  if (!initialSynced) {
    initialSynced = true;
    if (!state.recording) focusRoute();
  }
}

export async function initialState() { applyFullState(await read('state')); }
function connectEvents() {
  if (eventSource) {
    eventSource.close();
    eventSource = null;
  }
  const client = crypto.randomUUID();
  const query = new URLSearchParams({token: AUTH_TOKEN, client});
  const url = '/api/events?' + query;
  let left = false;
  function disconnect() {
    if (left) return;
    left = true;
    eventSource?.close();
    leave(client);
  }
  window.onbeforeunload = e => {
    if (hasUnsavedEdits()) { e.preventDefault(); e.returnValue = ''; }
    else disconnect();
  };
  window.onpagehide = disconnect;
  eventSource = new EventSource(url);
  eventSource.addEventListener('trial_status', e => trialStatus(JSON.parse(e.data)));
  eventSource.addEventListener('trial_log', e => trialLog(JSON.parse(e.data)));
  eventSource.addEventListener('state', (ev) => {
    applyFullState(JSON.parse(ev.data));
  });
  eventSource.addEventListener('theme', (ev) => {
    applyTheme(JSON.parse(ev.data).theme);
  });
  eventSource.addEventListener('data', (ev) => {
    window.bagelEditor.setData(JSON.parse(ev.data));
  });
  eventSource.addEventListener('status', (ev) => {
    const d = JSON.parse(ev.data);
    if (d && d.message) setTopStatus(d.message, !!d.error);
  });
  eventSource.addEventListener('busy', (ev) => {
    window.bagelEditor.setBusy(JSON.parse(ev.data));
  });
  eventSource.addEventListener('recording_started', (ev) => {
    const d = JSON.parse(ev.data);
    state.stoppingRecord = false;
    window.bagelEditor.startRecording((d && d.name) || '');
  });
  eventSource.addEventListener('recording_stopped', (ev) => {
    const d = JSON.parse(ev.data);
    window.bagelEditor.stopRecording((d && d.select) || null);
    if (d && d.message) {
      setTopStatus(d.message, !d.ok);
      notify(d.message, !d.ok);
    }
  });
  eventSource.addEventListener('point_added', (ev) => {
    const d = JSON.parse(ev.data);
    if (d && d.point) window.bagelEditor.addPoint(d.point);
  });
  eventSource.addEventListener('point_popped', () => {
    window.bagelEditor.popPoint();
  });
  eventSource.addEventListener('position', (ev) => {
    const d = JSON.parse(ev.data);
    window.bagelEditor.setPosition(d ? d.layer : null, d ? d.local_xy : null);
  });
  eventSource.addEventListener('located', (ev) => {
    const d = JSON.parse(ev.data);
    if (d) window.bagelEditor.updateLocated(d.layer, d.xy);
  });
  eventSource.addEventListener('track_stopped', (ev) => {
    const d = JSON.parse(ev.data);
    window.bagelEditor.trackStopped(!!(d && d.ok), (d && d.message) || '');
  });
  eventSource.addEventListener('server_closing', (ev) => {
    state.serverClosed = true;
    disconnectTrial('编辑器服务已关闭，试跑已停止');
    if (eventSource) {
      eventSource.close();
      eventSource = null;
    }
    const d = JSON.parse(ev.data || '{}');
    setTopStatus((d && d.message) || '主程序已关闭路线编辑器，可关闭此标签页', true);
    syncTopBar();
  });
  eventSource.onerror = () => {
    if (state.serverClosed || left) return;
    disconnectTrial('与主程序连接断开，试跑确认已取消');
    setTopStatus(eventSource.readyState === EventSource.CLOSED ? '与主程序连接已关闭' : '与主程序连接断开，正在重连…', true);
    syncTopBar();
  };
}

window.addEventListener('pageshow', (event) => {
  if (event.persisted && !state.serverClosed && eventSource) connectEvents();
});

export { connectEvents };
