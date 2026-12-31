import { $, state, routeKey, routeByKey, resetDraft, realSpawnsOnMap, getSpawn, groupIdOf,
  isRoomSegment, activeRouteOf, routesForSpawn, chainOf, slotPeers, escapeHtml as esc } from './state.js';
import { defaultFloor, focusRoute } from './maps.js';
import { activateCall, notify } from './api.js';
import { guardUnsaved } from './draft.js';
let openManage, renderAll;
export function bindListCallbacks(callbacks) {
  ({openManage, renderAll} = callbacks);
}

const folded = new Set();
const isPart = r => r.role === 'segment' || isRoomSegment(r);

export function selectRoute(key, backKey = null) {
  const route = routeByKey(key);
  if (!route) return;
  state.creating = null;
  state.selectedKey = key;
  state.activeMap = route.map_id;
  state.activeSpawnId = groupIdOf(route);
  state.backKey = backKey;
  state.partsTab = isPart(route);
  state.selectedPoint = -1;
  state.cut = null;
  state.drawing = false;
  state.insertAfter = -1;
  state.region = '';
  state.followLayer = false;
  $('search').value = '';
  $('markerCard').hidden = true;
  $('positionBar').hidden = true;
  resetDraft();
  state.activeFloor = defaultFloor();
  renderAll();
  const selected = $('routeList').querySelector('.selected');
  if (selected) {
    selected.parentElement.open = true;
    folded.delete(selected.parentElement.dataset.group);
    selected.scrollIntoView({block:'nearest'});
  }
  focusRoute();
}

export function selectSpawn(id) {
  const route = activeRouteOf(id) || routesForSpawn(id)[0];
  if (route) selectRoute(routeKey(route));
  else notify(getSpawn(id).name + ' 暂无路线');
}

export function selectMap(mid) {
  if (state.recording || state.cut || mid === state.activeMap) return;
  guardUnsaved(() => {
    const route = state.routes.find(r => r.map_id === mid && !isPart(r));
    if (route) selectRoute(routeKey(route));
  });
}

export async function requestToggle(route, enabled) {
  const replaced = enabled && slotPeers(route).find(r => r.active);
  const result = await activateCall(route, enabled);
  renderRouteList();
  if (result.ok && replaced) {
    const row = [...$('routeList').querySelectorAll('.route')].find(el => el.dataset.key === routeKey(replaced));
    row?.classList.add('replaced');
    notify('已替换「' + replaced.name + '」');
  }
}

function rowFor(r, spawn) {
  const row = document.createElement('div');
  const key = routeKey(r);
  row.dataset.key = key;
  row.className = 'route' + (!state.creating && state.selectedKey === key ? ' selected' : '');
  const title = r.name.replaceAll('_', ' ').replace(/-默认$/, '').replace(/-入口段$/, '');
  const short = spawn && title.startsWith(spawn.name.replace('·', ' '))
    ? title.slice(spawn.name.length).replace(/^-/, '→ ') : title;
  const tag = chainOf(r) ? '多段' : r.source === 'default' ? '内置' : '自定义';
  row.innerHTML = `<input type="checkbox" aria-label="启用 ${esc(r.name)}"><button class="name">${esc(short || title)}</button>
    <small>${tag}</small>${spawn?.rally_only ? '<small>仅拉力</small>' : ''}<button title="路线操作">⋯</button>`;
  row.title = r.name;
  const check = row.firstChild;
  check.hidden = r.role === 'segment' || (!r.spawn_id && !isRoomSegment(r));
  check.checked = r.active;
  check.disabled = state.recording || state.trial || !!state.cut || state.saving;
  check.onchange = () => {
    const enabled = check.checked;
    check.checked = r.active;
    guardUnsaved(() => requestToggle(r, enabled));
  };
  row.querySelector('.name').onclick = () => {
    if (!state.cut && !state.recording) guardUnsaved(() => selectRoute(key));
  };
  row.lastChild.onclick = row.oncontextmenu = e => {
    e.preventDefault();
    if (!check.disabled) guardUnsaved(() => openManage(routeByKey(key)));
  };
  return row;
}

export function renderRouteList() {
  const box = $('routeList');
  const scroll = box.scrollTop;
  box.replaceChildren();
  const query = $('search').value.trim().toLowerCase();
  const routes = state.routes.filter(r => r.map_id === state.activeMap);
  const parts = routes.filter(isPart);
  $('routesTab').textContent = '路线 (' + (routes.length - parts.length) + ')';
  $('partsTab').textContent = (state.rooms.some(r => r.map_id === state.activeMap) ? '共用 / 室内路段' : '共用路段') + ' (' + parts.length + ')';
  $('routesTab').classList.toggle('on', !state.partsTab);
  $('partsTab').classList.toggle('on', state.partsTab);
  function group(name, list, spawn) {
    const rows = list.filter(r => (name + r.name).toLowerCase().includes(query));
    if (!rows.length && (!spawn || query)) return;
    const d = document.createElement('details');
    const key = state.activeMap + name;
    d.dataset.group = key;
    d.open = !!query || !folded.has(key);
    d.innerHTML = `<summary>${esc(name)} · ${rows.length}</summary>`;
    if (spawn?.problem) d.firstChild.title = spawn.problem;
    d.ontoggle = () => {
      if (d.isConnected && !query) d.open ? folded.delete(key) : folded.add(key);
    };
    rows.forEach(r => d.append(rowFor(r, spawn)));
    box.append(d);
  }
  if (state.partsTab) {
    group('共用路段', parts.filter(r => !isRoomSegment(r)));
    group('房卡室内路段', parts.filter(isRoomSegment));
  } else {
    for (const spawn of realSpawnsOnMap(state.activeMap)) group(spawn.name, routesForSpawn(spawn.spawn_id), spawn);
    group('其他路线', routes.filter(r => !isPart(r) && !getSpawn(r.spawn_id)));
  }
  if (!box.childElementCount) box.innerHTML = '<p>暂无匹配路线</p>';
  box.scrollTop = scroll;
}
