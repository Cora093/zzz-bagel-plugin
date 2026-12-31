import { $, BOX_SUBTYPES, KIND_LABELS, NUDGE_MERGE_MS, canEdit, escapeHtml as esc, hasUnsavedEdits, state,
  routeKey, savedRoute, shownRoute, partsOf, viewPoints, isCustom } from './state.js';
import { notify, syncTopBar } from './api.js';
import { draw, clampToMap } from './canvas.js';
import { canRedo, canUndo, guardUnsaved, recordHistory } from './draft.js';
import { centerPoint, layerKey, layersOfMap, mapsReady, panIntoView, renderMapTabs, shortLayer, syncFloor } from './maps.js';
import { renderRouteList, selectRoute } from './route_list.js';
import { cutLabel, inCut, pickCut, renderCut, startCut } from './segments.js';
import { options } from './dialogs.js';
import { kindColor } from './theme.js';
import { startTrial } from './trial.js';
import { refreshMarkers } from './markers.js';

export function choosePoint(index, zoom = false) {
  if (state.cut) return pickCut(index);
  const p = viewPoints(shownRoute())[index];
  if (!p) return;
  state.selectedPoint = index;
  if (zoom) centerPoint(p,Math.max(2.6,state.scale));
  else panIntoView(p.x,p.y);
  renderDetail();
  draw();
}

function section(range, count) {
  const {part} = range;
  const room = part.role === 'room';
  const label = room ? '室内路段' : part.role === 'segment' ? '共用路段' : part.role === 'entry' ? '入口路段' : '完整路线';
  const header = document.createElement('div');
  header.className = 'strip segment';
  header.innerHTML = `<strong>${label} · ${esc(part.name)}</strong>`;
  header.title = part.name;
  function action(text,fn) {
    const button = document.createElement('button');
    button.textContent = text;
    button.disabled = state.recording || state.trial || !!state.cut || state.saving;
    button.onclick = fn;
    header.append(button);
  }
  if (!room && part.points.length > 1) action('截取共用段',() => startCut(range));
  if (routeKey(part) !== routeKey(savedRoute())) action('去编辑',() => guardUnsaved(() => selectRoute(routeKey(part),state.selectedKey)));
  if (count > 1 && !state.creating) action('试跑此段',() => startTrial(part));
  $('detailList').append(header);
}

export function renderDetail() {
  const route = shownRoute();
  const list = $('detailList');
  const scroll = list.scrollTop;
  const points = state.recording ? state.livePoints : route ? viewPoints(route) : [];
  $('routeSummary').textContent = state.recording ? '录制中' : route?.name || '贝果路线编辑器';
  $('routeSummary').title = $('routeSummary').textContent;
  $('detailHint').textContent = '连续点位 ' + points.length;
  $('back').hidden = !state.backKey;
  $('drawMode').disabled = !canEdit();
  $('drawMode').classList.toggle('on',state.drawing);
  $('drawMode').textContent = state.drawing ? '结束画点' : '✎ 画点';
  $('nodeForm').hidden = true;
  list.replaceChildren();
  renderSaveBar();
  if (!route && !state.recording) return;
  const ranges = state.recording ? [] : partsOf(route);
  let selected;
  points.forEach((p,i) => {
    ranges.filter(range => range.start === i).forEach(range => section(range,ranges.length));
    if (i && p.layer !== points[i-1].layer) {
      const separator = document.createElement('div');
      separator.className = 'separator';
      separator.textContent = '↳ 切换至 ' + shortLayer(p.layer);
      list.append(separator);
    }
    const row = document.createElement('button');
    row.className = 'point' + (inCut(i) ? ' interval' : '');
    row.dataset.index = i;
    if (i === state.selectedPoint) {
      row.classList.add('selected');
      selected = row;
    }
    row.innerHTML = `<b>${i+1}</b><i class="kind-dot" style="background:var(--${kindColor(p.kind)})"></i>
      ${esc(KIND_LABELS[p.kind] || p.kind)} <small>${esc(cutLabel(i) || p.note || '')}</small><code>${p.x}, ${p.y}</code>`;
    row.title = shortLayer(p.layer) + ' ' + (p.note || '');
    row.disabled = state.recording;
    row.onclick = () => choosePoint(i);
    row.oncontextmenu = e => { e.preventDefault(); showPointMenu(i,e.clientX,e.clientY); };
    list.append(row);
  });
  if (!points.length) list.innerHTML = '<p>等待第一个落点</p>';
  if (canEdit() && route.points[state.selectedPoint]) renderNodeForm(route);
  list.scrollTop = scroll;
  selected?.scrollIntoView({block:'nearest'});
}

function movable(index) {
  const route = shownRoute();
  return index > 0 && index < route.points.length - (route.anchors.end ? 1 : 0);
}

function renderNodeForm(route) {
  const i = state.selectedPoint;
  const p = route.points[i];
  const form = $('nodeForm');
  form.hidden = false;
  const kinds = Object.entries(KIND_LABELS).filter(([k]) =>
    !BOX_SUBTYPES.includes(k) && (k !== 'keycard_door' || route.role === 'room'));
  const action = BOX_SUBTYPES.includes(p.kind) ? 'box' : p.kind;
  const subtypes = [['box','不限'], ...BOX_SUBTYPES.map(k => [k,KIND_LABELS[k]])];
  const layers = layersOfMap(route.map_id).map(l => [layerKey(l),shortLayer(layerKey(l))]);
  form.innerHTML = `<div class="strip"><strong>点位 ${i+1}</strong><button id="up">↑</button><button id="down">↓</button>
    <button id="before">前插</button><button id="after">后插</button><button id="pointDelete" class="danger">删除</button></div>
    <div class="line"><label>X<input id="pointX" type="number" value="${p.x}"></label><label>Y<input id="pointY" type="number" value="${p.y}"></label></div>
    <label>所在区域<select id="pointLayer">${options(layers,p.layer)}</select></label>
    <label>点位动作<select id="kind">${options(kinds,action)}</select></label>
    ${action === 'box' ? `<label>具体类型<select id="boxSubtype">${options(subtypes,p.kind)}</select></label>` : ''}
    ${p.kind === 'elevator' ? `<div class="line"><input id="elevOption" placeholder="目标楼层" value="${esc(p.elevator_option || '')}">
      <select id="elevExit">${options([['forward','出梯向前'],['backward','出梯向后']],p.elevator_exit)}</select></div>` : ''}
    <label>备注<input id="note" value="${esc(p.note || '')}"></label>`;
  function change(id,key,number=false) {
    $(id).oninput = event => {
      const value = event.target.value;
      if (number && !value) return;
      recordHistory();
      p[key] = number ? Math.round(Number(value)) : value;
      if (key === 'kind' && value !== 'elevator') {
        delete p.elevator_exit;
        delete p.elevator_option;
        delete p.transfer;
      }
      if (event.target.tagName === 'SELECT') afterEdit();
      else {
        state.draft.revision++;
        renderSaveBar();
        draw();
        const item = $('detailList').querySelector('.selected');
        item.querySelector('code').textContent = p.x + ', ' + p.y;
        item.querySelector('small').textContent = p.note || '';
      }
    };
  }
  change('pointX','x',true);
  change('pointY','y',true);
  change('pointLayer','layer');
  change('kind','kind');
  if (action === 'box') change('boxSubtype','kind');
  change('note','note');
  if (p.kind === 'elevator') {
    change('elevOption','elevator_option');
    change('elevExit','elevator_exit');
  }
  $('kind').disabled = !i && !!(route.spawn_id || route.role === 'room');
  for (const [id,target] of [['up',i-1],['down',i+1]]) {
    $(id).disabled = !movable(i) || !movable(target);
    $(id).onclick = () => {
      recordHistory();
      route.points.splice(i,1);
      route.points.splice(target,0,p);
      state.selectedPoint = target;
      afterEdit();
    };
  }
  $('pointDelete').disabled = !movable(i);
  $('pointDelete').onclick = () => deletePoint(i);
  $('before').disabled = !i;
  $('before').onclick = () => startInsert(i-1);
  $('after').onclick = () => startInsert(i);
}

function renderSaveBar() {
  const dirty = hasUnsavedEdits();
  $('saveButton').disabled = !canEdit() || !dirty;
  $('saveButton').classList.toggle('primary',dirty);
  $('saveButton').textContent = !dirty ? '已保存' : isCustom(savedRoute()) ? '保存' : '另存副本';
  $('undoButton').disabled = !canUndo();
  $('redoButton').disabled = !canRedo();
  $('saveStatus').textContent = dirty ? '未保存' : '';
}

function afterEdit() {
  state.draft.revision++;
  renderRouteList();
  renderDetail();
  draw();
}

function renderAll() {
  syncFloor();
  renderCut();
  refreshMarkers();
  syncTopBar();
  if (mapsReady) renderMapTabs();
  renderRouteList();
  renderDetail();
  draw();
}

// 方向键微调选中点；连续微调同一点合并成一步撤销。
function nudgePoint(dx, dy) {
  const index = state.selectedPoint;
  const p = state.draft && state.draft.points[index];
  if (!canEdit() || !p) return;
  const now = Date.now();
  const merge = state.lastNudge && state.lastNudge.index === index && now - state.lastNudge.time <= NUDGE_MERGE_MS;
  if (!merge) recordHistory();
  state.lastNudge = { index, time: now };
  [p.x, p.y] = clampToMap(p.x + dx, p.y + dy);
  afterEdit();
}

function isTypingTarget(el) {
  if (!el) return false;
  const tag = el.tagName;
  return tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA' || el.isContentEditable;
}

export function insertPointAfter(index, x, y, layer, kind = 'beacon') {
  if (!canEdit() || state.byName[layer]?.map_id !== savedRoute().map_id) return;
  recordHistory();
  state.draft.points.splice(index+1,0,{x,y,layer,kind});
  state.selectedPoint = index+1;
  state.insertAfter = -1;
  afterEdit();
}

function deletePoint(index) {
  if (!canEdit() || !movable(index)) return;
  recordHistory();
  state.draft.points.splice(index,1);
  state.selectedPoint = -1;
  afterEdit();
}

function startInsert(i) {
  state.drawing = false;
  state.insertAfter = i;
  renderDetail();
  draw();
}
function cancelInsert() {
  state.insertAfter = -1;
  state.drawing = false;
  renderDetail();
  draw();
}
const pointMenu = document.getElementById('pointMenu');
function hidePointMenu() { pointMenu.hidden = true; }
function showPointMenu(index,x,y) {
  if (state.recording || state.trial || state.cut || !shownRoute()) return;
  choosePoint(index);
  const ranges = partsOf(shownRoute());
  const range = ranges.find(r => index >= r.start && index < r.end && r.part.role !== 'room');
  pointMenu.replaceChildren();
  function item(label,handler) {
    const button = document.createElement('button');
    button.textContent = label;
    button.onclick = () => { hidePointMenu(); handler(); };
    pointMenu.append(button);
  }
  item('聚焦点位',() => choosePoint(index,true));
  if (canEdit() && state.draft.points[index]) {
    if (index) item('在此前插入途经点',() => startInsert(index-1));
    item('在此后插入途经点',() => startInsert(index));
    if (movable(index)) item('删除节点',() => deletePoint(index));
  }
  if (range) item('从此处截取共用段',() => startCut(range,index));
  pointMenu.hidden = false;
  pointMenu.style.left = Math.min(x,innerWidth-pointMenu.offsetWidth-6)+'px';
  pointMenu.style.top = Math.min(y,innerHeight-pointMenu.offsetHeight-6)+'px';
}
export {afterEdit,renderAll,nudgePoint,isTypingTarget,deletePoint,cancelInsert,pointMenu,hidePointMenu,showPointMenu};
