import { layerKey, layersOfMap, mapsReady, onFocusedLayer, onOtherFloor, renderMapTabs, shortLayer, syncFloor } from './maps.js';
import { KIND_GROUPS, KIND_LABELS, NUDGE_MERGE_MS, UNGROUPED_KINDS, canEdit, escapeHtml, getSpawn, groupIdOf, hasUnsavedEdits, isCustom, savedRoute, segmentBadge, shownRoute, spawnsOnMap, state } from './state.js';
import { clampToMap, draw } from './canvas.js';
import { kindColor } from './theme.js';
import { canRedo, canUndo, locatePoint, recordHistory } from './draft.js';
import { notify, syncTopBar } from './api.js';
import { renderRouteList } from './route_list.js';

// ---------- 右下：路线内容 ----------

function renderDetail() {
  syncFloor();
  const route = shownRoute();
  const summary = document.getElementById('routeSummary');
  const box = document.getElementById('detailList');
  const hint = document.getElementById('detailHint');
  const form = document.getElementById('nodeForm');
  form.innerHTML = '';
  if (state.recording) {
    summary.innerHTML = '';
    hint.textContent = state.livePoints.length + ' 点';
    box.innerHTML = '<div class="empty">正在录制路线，停止后保存。</div>';
    renderSaveBar();
    return;
  }
  if (!route) {
    summary.innerHTML = '';
    hint.textContent = '';
    const spawn = getSpawn(state.activeSpawnId);
    box.innerHTML = '<div class="empty">' + (spawn && spawn.map_id === state.activeMap
      ? escapeHtml(spawn.name) + '暂无路线。可以新增、录制或复制路线。'
      : spawnsOnMap(state.activeMap).length ? '选择一个出生点查看路线。' : '这张地图暂无已登记出生点。') + '</div>';
    renderSaveBar();
    return;
  }
  const editable = canEdit();
  const spawn = getSpawn(groupIdOf(route));
  hint.textContent = route.points.length + ' 个节点';
  summary.innerHTML = '<div class="route-summary"><strong title="' + escapeHtml(route.name) + '">' + escapeHtml(route.name)
    + '</strong><span class="sub">' + escapeHtml(spawn ? spawn.name : route.spawn_id)
    + (route.keycard ? ' · ' + escapeHtml(segmentBadge(route)) : '') + '</span>'
    + '<span class="badge' + (isCustom(route) ? ' custom' : '') + '">' + (isCustom(route) ? '自定义' : '默认 · 只读') + '</span>'
    + (editable ? '<button class="small" id="addNode">＋ 添加节点</button>' : '') + '</div>';
  if (editable) document.getElementById('addNode').onclick = () => {
    startInsert(state.selectedPoint >= 0 ? state.selectedPoint : route.points.length - 1);
  };
  box.innerHTML = '';
  let selectedRow = null;
  const multiLayer = new Set(route.points.map(pt => pt.layer)).size > 1;
  route.points.forEach((d, index) => {
    const row = document.createElement('div');
    row.className = 'row' + (index === state.selectedPoint ? ' selected' : '') + (onFocusedLayer(d.layer) && !onOtherFloor(d.layer) ? '' : ' dim');
    row.onclick = () => {
      state.selectedPoint = index;
      renderDetail();
      draw();
    };
    const order = document.createElement('span');
    order.className = 'order';
    order.textContent = index + 1;
    row.appendChild(order);
    const dot = document.createElement('span');
    dot.className = 'dot';
    dot.style.background = 'var(--' + kindColor(d.kind) + ')';
    row.appendChild(dot);
    // 首点必须是出生点附近的途径点，类型不可改。
    if (editable && index > 0) {
      const sel = document.createElement('select');
      const addKind = (parent, kind) => {
        const opt = document.createElement('option');
        opt.value = kind;
        opt.textContent = KIND_LABELS[kind] || kind;
        if (kind === d.kind) opt.selected = true;
        parent.appendChild(opt);
      };
      KIND_GROUPS.forEach(group => {
        if (!group.label) {
          group.kinds.forEach(kind => addKind(sel, kind));
          return;
        }
        const holder = document.createElement('optgroup');
        holder.label = group.label;
        group.kinds.forEach(kind => addKind(holder, kind));
        sel.appendChild(holder);
      });
      UNGROUPED_KINDS.forEach(kind => addKind(sel, kind));
      sel.onclick = (ev) => ev.stopPropagation();
      sel.onchange = () => {
        recordHistory();
        const p = state.draft.points[index];
        p.kind = sel.value;
        if (p.kind === 'elevator') {
          if (p.elevator_option === undefined) p.elevator_option = '';
          if (!p.elevator_exit) p.elevator_exit = 'forward';
        } else {
          delete p.transfer;
          delete p.elevator_option;
          delete p.elevator_exit;
        }
        state.selectedPoint = index;
        afterEdit();
      };
      row.appendChild(sel);
    } else {
      const label = document.createElement('span');
      label.className = 'kind-label';
      label.innerHTML = escapeHtml(KIND_LABELS[d.kind] || d.kind) + (index === 0 ? '<span class="first-mark">起点</span>' : '');
      row.appendChild(label);
    }
    if (multiLayer) {
      const tag = document.createElement('span');
      tag.className = 'layer-tag';
      tag.textContent = shortLayer(d.layer);
      tag.title = d.layer;
      row.appendChild(tag);
    }
    const coord = document.createElement('span');
    coord.className = 'coord';
    coord.textContent = '(' + d.x.toFixed(0) + ', ' + d.y.toFixed(0) + ')';
    row.appendChild(coord);
    if (editable) {
      const locate = document.createElement('button');
      locate.className = 'small';
      locate.textContent = '定位';
      locate.title = '切到游戏定位一次，把这一点的坐标换成角色当前位置';
      locate.onclick = (ev) => { ev.stopPropagation(); locatePoint(index); };
      row.appendChild(locate);
    }
    box.appendChild(row);
    if (index === state.selectedPoint) selectedRow = row;
  });
  if (selectedRow) selectedRow.scrollIntoView({ block: 'nearest' });
  if (editable && state.selectedPoint >= 0 && route.points[state.selectedPoint]) renderNodeForm(route);
  renderSaveBar();
}

function renderNodeForm(route) {
  const index = state.selectedPoint;
  const p = route.points[index];
  const form = document.getElementById('nodeForm');
  form.innerHTML = '<div class="line"><span>节点 ' + (index + 1) + '</span>'
    + '<label>X <input id="pointX" type="number" value="' + p.x + '"></label>'
    + '<label>Y <input id="pointY" type="number" value="' + p.y + '"></label>'
    + '<button class="small" id="pointApply">应用坐标</button>'
    + (index > 0 ? '<button class="small danger" id="pointDelete">删除节点</button>' : '') + '</div>'
    + (index > 0 ? '<div class="line"><label>分层 <select class="layerSelect" id="pointLayer">'
      + layerOptions(p.layer) + '</select></label></div>' : '')
    + (p.kind === 'elevator' ? '<div class="line"><input class="elevOption" id="elevOption" placeholder="楼层文字，留空表示不选" value="'
      + escapeHtml(p.elevator_option || '') + '"><select id="elevExit"><option value="forward"'
      + (p.elevator_exit !== 'backward' ? ' selected' : '') + '>出梯向前</option><option value="backward"'
      + (p.elevator_exit === 'backward' ? ' selected' : '') + '>出梯向后</option></select></div>' : '');
  document.getElementById('pointApply').onclick = () => {
    const x = Number(document.getElementById('pointX').value);
    const y = Number(document.getElementById('pointY').value);
    if (!Number.isFinite(x) || !Number.isFinite(y)) { notify('请填写有效的节点坐标', true); return; }
    recordHistory();
    state.draft.points[index].x = Math.round(x);
    state.draft.points[index].y = Math.round(y);
    afterEdit();
  };
  const del = document.getElementById('pointDelete');
  if (del) del.onclick = () => deletePoint(index);
  const layerSel = document.getElementById('pointLayer');
  if (layerSel) layerSel.onchange = () => {
    recordHistory();
    state.draft.points[index].layer = layerSel.value;
    afterEdit();
  };
  if (p.kind === 'elevator') {
    document.getElementById('elevOption').onchange = (ev) => {
      recordHistory();
      state.draft.points[index].elevator_option = ev.target.value.trim();
      afterEdit();
    };
    document.getElementById('elevExit').onchange = (ev) => {
      recordHistory();
      state.draft.points[index].elevator_exit = ev.target.value;
      afterEdit();
    };
  }
}

// 节点所在地图的全部分层，做成下拉选项。
function layerOptions(current) {
  const layer = state.byName[current];
  const mid = layer ? layer.map_id : state.activeMap;
  return layersOfMap(mid).map(l => {
    const key = layerKey(l);
    return '<option value="' + escapeHtml(key) + '"' + (key === current ? ' selected' : '') + '>' + escapeHtml(l.name) + '</option>';
  }).join('');
}

function renderSaveBar() {
  const status = document.getElementById('saveStatus');
  const button = document.getElementById('saveButton');
  const route = savedRoute();
  const dirty = hasUnsavedEdits();
  button.disabled = !canEdit() || !dirty;
  document.getElementById('undoButton').disabled = !canUndo();
  document.getElementById('redoButton').disabled = !canRedo();
  status.classList.toggle('dirty', dirty);
  if (!route) status.textContent = '';
  else if (!isCustom(route)) status.textContent = '默认路线只读，复制后再修改';
  else status.textContent = dirty ? '未保存（Ctrl+S 保存）' : '已保存';
}

// 草稿变更后的统一刷新；不写盘。
function afterEdit() {
  state.draft.revision++;
  renderRouteList();
  renderDetail();
  draw();
}

function renderAll() {
  syncFloor();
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

// 在第 index 点后面插一个途径点；layer 不给时沿用第 index 点的分层。只改草稿。
function insertPointAfter(index, gx, gy, layer) {
  if (!canEdit()) return -1;
  const ref = state.draft.points[index];
  if (!ref) return -1;
  recordHistory();
  state.draft.points.splice(index + 1, 0, { x: gx, y: gy, layer: layer || ref.layer, kind: 'beacon' });
  return index + 1;
}

// 起点不能删：路线必须从出生点附近的途径点开始。
function deletePoint(index) {
  if (!canEdit() || index <= 0 || index >= state.draft.points.length) return;
  recordHistory();
  state.draft.points.splice(index, 1);
  state.selectedPoint = -1;
  afterEdit();
}

function startInsert(index) {
  if (!canEdit()) return;
  state.insertAfter = index;
  draw();
}

function cancelInsert() {
  if (state.insertAfter < 0) return;
  state.insertAfter = -1;
  draw();
}

const pointMenu = document.getElementById('pointMenu');

function hidePointMenu() { pointMenu.style.display = 'none'; }

function showPointMenu(index, clientX, clientY) {
  if (!canEdit()) return;
  pointMenu.innerHTML = '';
  const del = document.createElement('div');
  del.className = 'item danger' + (index === 0 ? ' disabled' : '');
  del.textContent = index === 0 ? '起点不能删除' : '删除这个点';
  del.onclick = () => { if (index === 0) return; hidePointMenu(); deletePoint(index); };
  pointMenu.appendChild(del);
  const sep = document.createElement('div');
  sep.className = 'sep';
  pointMenu.appendChild(sep);
  const add = document.createElement('div');
  add.className = 'item';
  add.textContent = '在这后面加一个点';
  add.onclick = () => { hidePointMenu(); startInsert(index); };
  pointMenu.appendChild(add);
  pointMenu.style.display = 'block';
  pointMenu.style.left = Math.min(clientX, window.innerWidth - 180) + 'px';
  pointMenu.style.top = Math.min(clientY, window.innerHeight - 90) + 'px';
}

export { renderDetail, afterEdit, renderAll, nudgePoint, isTypingTarget, insertPointAfter, deletePoint, cancelInsert, pointMenu, hidePointMenu, showPointMenu };
