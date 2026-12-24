import { activeRouteOf, busyReason, escapeHtml, getSpawn, groupIdOf, isCustom, realSpawnsOnMap, resetDraft, routeByKey, routeKey, routesForSpawn, segmentBadge, slotName, slotPeers, spawnsOnMap, state } from './state.js';
import { defaultFloor, fitMap, focusRoute, renderMapTabs } from './maps.js';
import { activateCall, notify } from './api.js';
import { guardUnsaved } from './draft.js';
import { emit } from './extensions.js';
import { closeModal, openCopyRoute, openCreateRoute, openTrial, showModal } from './modal.js';

let renderAll;

export function bindListRender(callback) {
  renderAll = callback;
}

// ---------- 选择 ----------

function selectSpawn(id, focus) {
  const spawn = getSpawn(id);
  if (!spawn) return;
  const route = activeRouteOf(id) || routesForSpawn(id)[0] || null;
  const mapChanged = state.activeMap !== spawn.map_id;
  state.activeMap = spawn.map_id;
  state.activeSpawnId = id;
  state.selectedKey = route ? routeKey(route) : null;
  state.selectedPoint = -1;
  state.insertAfter = -1;
  resetDraft();
  state.activeFloor = defaultFloor();
  renderAll();
  if (mapChanged || focus) focusRoute();
}

function selectRoute(key) {
  const route = routeByKey(key);
  if (!route) return;
  const spawn = getSpawn(groupIdOf(route));
  const mapChanged = spawn && state.activeMap !== spawn.map_id;
  if (spawn) state.activeMap = spawn.map_id;
  state.activeSpawnId = groupIdOf(route);
  state.selectedKey = key;
  state.selectedPoint = -1;
  state.currentLayer = null;
  state.insertAfter = -1;
  resetDraft();
  state.activeFloor = defaultFloor();
  renderAll();
  focusRoute();
  if (mapChanged) renderMapTabs();
}

function selectMap(mid) {
  if (!state.maps[mid] || state.activeMap === mid) return;
  if (state.recording) { notify('录制中不能切换地图'); return; }
  guardUnsaved(() => {
    state.activeMap = mid;
    state.currentLayer = null;
    const first = spawnsOnMap(mid)[0];
    state.activeSpawnId = first ? first.spawn_id : null;
    const route = first ? (activeRouteOf(first.spawn_id) || routesForSpawn(first.spawn_id)[0]) : null;
    state.selectedKey = route ? routeKey(route) : null;
    state.selectedPoint = -1;
    state.insertAfter = -1;
    resetDraft();
    state.activeFloor = defaultFloor();
    state.autoFit = true;
    fitMap();
    renderAll();
  });
}

// ---------- 右上：出生点与路线 ----------

function renderRouteList() {
  emit('chains', {state});
  const list = document.getElementById('routeList');
  const spawns = spawnsOnMap(state.activeMap);
  const routes = state.routes.filter(r => spawns.some(s => s.spawn_id === groupIdOf(r)));
  const roomCount = spawns.filter(s => s.isRoom).length;
  document.getElementById('routeCount').textContent = (spawns.length - roomCount) + ' 个出生点 · '
    + (roomCount ? roomCount + ' 个房间 · ' : '')
    + routes.length + ' 条路线 · ' + routes.filter(r => r.active).length + ' 条已开启';
  if (!spawns.length) {
    list.innerHTML = '<div class="empty">这张地图暂无已登记出生点，也没有路线。</div>';
    return;
  }
  list.innerHTML = '';
  spawns.forEach((s, i) => {
    const head = document.createElement('div');
    const expanded = s.spawn_id === state.activeSpawnId;
    head.className = 'group-head' + (expanded ? ' active' : '');
    const owned = routesForSpawn(s.spawn_id);
    head.innerHTML = '<span class="spawnNumber' + (s.isRoom ? ' room' : '') + '">' + (s.isRoom ? '卡' : i + 1) + '</span>'
      + '<strong>' + escapeHtml(s.name) + '</strong>'
      + (s.rally_only ? '<span class="rally-tag" title="仅拉力调查模式出现">拉力</span>' : '')
      + '<span class="coord-hint">(' + s.x + ', ' + s.y + ')</span>'
      + (s.problem ? '<span class="problem" title="' + escapeHtml(s.problem) + '">选择无效</span>' : '')
      + '<span class="count">' + owned.length + (s.isRoom ? ' 条房间段 ' : ' 条路线 ') + (expanded ? '▾' : '▸') + '</span>';
    const add = document.createElement('button');
    add.className = 'small';
    add.textContent = '＋';
    add.title = s.isRoom ? '给这个房间新增房间段' : '在这个出生点新增路线';
    add.onclick = (ev) => { ev.stopPropagation(); openCreateRoute(s.spawn_id); };
    head.appendChild(add);
    head.onclick = () => {
      if (expanded) return;
      guardUnsaved(() => selectSpawn(s.spawn_id, true));
    };
    list.appendChild(head);
    if (!expanded) return;
    if (!owned.length) {
      const empty = document.createElement('div');
      empty.className = 'group-empty';
      empty.textContent = s.isRoom ? '暂无房间段，开房卡模式去不了这个房间。' : '暂无路线，抽到这个出生点时退出重开。';
      list.appendChild(empty);
      return;
    }
    owned.forEach(r => list.appendChild(routeRow(r)));
  });
}

function routeRow(r) {
  const key = routeKey(r);
  const el = document.createElement('div');
  el.className = 'group-route' + (key === state.selectedKey ? ' active' : '');
  el.innerHTML = '<span class="routeName" title="' + escapeHtml(r.name) + '">' + escapeHtml(r.name) + '</span>'
    + (r.keycard ? '<span class="badge keycard">' + escapeHtml(segmentBadge(r)) + '</span>' : '')
    + '<span class="badge' + (isCustom(r) ? ' custom' : '') + '">' + (isCustom(r) ? '自定义' : '默认') + '</span>';
  el.onclick = () => {
    if (key === state.selectedKey) return;
    guardUnsaved(() => selectRoute(key));
  };
  const toggle = document.createElement('label');
  toggle.className = 'switch';
  toggle.title = r.keycard
    ? (r.active ? '开房卡模式使用这一段；点击关闭' : '点击开启，开房卡模式使用这一段')
    : (r.active ? '正式运行使用这条路线；点击关闭' : '点击开启，正式运行使用这条路线');
  toggle.innerHTML = '<input type="checkbox"' + (r.active ? ' checked' : '') + '>';
  toggle.onclick = (ev) => ev.stopPropagation();
  const box = toggle.querySelector('input');
  box.onchange = () => {
    box.checked = r.active;
    requestToggle(key, !r.active);
  };
  el.appendChild(toggle);
  const copy = document.createElement('button');
  copy.className = 'small';
  copy.textContent = '复制';
  copy.onclick = (ev) => { ev.stopPropagation(); openCopyRoute(key); };
  el.appendChild(copy);
  const test = document.createElement('button');
  test.className = 'small';
  test.textContent = '试跑';
  test.onclick = (ev) => { ev.stopPropagation(); openTrial(key); };
  el.appendChild(test);
  return el;
}

// ---------- 开启、复制、新增、录制、管理 ----------

function requestToggle(key, enabled) {
  const route = routeByKey(key);
  if (!route) return;
  const reason = busyReason();
  if (reason) { notify(reason); return; }
  guardUnsaved(() => {
    if (!enabled) {
      activateCall(route, false);
      return;
    }
    const current = slotPeers(route).find(r => r.active && routeKey(r) !== key);
    if (!current) {
      activateCall(route, true);
      return;
    }
    showModal(
      '<h2>切换开启的路线？</h2><p>' + escapeHtml(slotName(route)) + '当前开启「'
      + escapeHtml(current.name) + '」。切换后改为「' + escapeHtml(route.name) + '」，原路线关闭。</p>'
      + '<div class="modal-actions"><button id="switchCancel">取消</button>'
      + '<button class="primary" id="switchConfirm">切换</button></div>'
    );
    document.getElementById('switchCancel').onclick = closeModal;
    document.getElementById('switchConfirm').onclick = () => {
      closeModal();
      activateCall(route, true);
    };
  });
}

function spawnOptions(selectedId) {
  return realSpawnsOnMap(state.activeMap).map(s => '<option value="' + s.spawn_id + '"'
    + (s.spawn_id === selectedId ? ' selected' : '') + '>' + escapeHtml(s.name) + ' (' + s.x + ', ' + s.y + ') · 已有 '
    + routesForSpawn(s.spawn_id).length + ' 条路线</option>').join('');
}

export { selectSpawn, selectRoute, selectMap, renderRouteList, requestToggle, spawnOptions };
