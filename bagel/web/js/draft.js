import { HISTORY_LIMIT, canEdit, clone, escapeHtml, getSpawn, groupIdOf, hasUnsavedEdits, resetDraft, savedRoute, state } from './state.js';
import { call, notify } from './api.js';
import { panIntoView, renderMapTabs, showFloorOf } from './maps.js';

let afterEdit, renderAll, closeModal, showModal;

export function bindDraftCallbacks(callbacks) {
  ({ afterEdit, renderAll, closeModal, showModal } = callbacks);
}

// ---------- 撤销与重做 ----------

function historyOfDraft() {
  const key = state.draft ? state.draft.key : null;
  if (!state.history || state.history.key !== key) state.history = { key, undo: [], redo: [] };
  return state.history;
}

// 改草稿之前调用：记下改之前的点位。新的修改会清空重做记录。
function recordHistory() {
  if (!state.draft) return;
  const h = historyOfDraft();
  h.undo.push(clone(state.draft.points));
  if (h.undo.length > HISTORY_LIMIT) h.undo.shift();
  h.redo = [];
  state.lastNudge = null;
}

function canUndo() { return canEdit() && !!state.draft && historyOfDraft().undo.length > 0; }
function canRedo() { return canEdit() && !!state.draft && historyOfDraft().redo.length > 0; }

function undoEdit() {
  if (!canUndo()) return;
  const h = historyOfDraft();
  h.redo.push(clone(state.draft.points));
  state.draft.points = h.undo.pop();
  state.lastNudge = null;
  if (state.selectedPoint >= state.draft.points.length) state.selectedPoint = -1;
  afterEdit();
}

function redoEdit() {
  if (!canRedo()) return;
  const h = historyOfDraft();
  h.undo.push(clone(state.draft.points));
  state.draft.points = h.redo.pop();
  state.lastNudge = null;
  if (state.selectedPoint >= state.draft.points.length) state.selectedPoint = -1;
  afterEdit();
}

function nextName(base) {
  const names = new Set(state.routes.map(r => r.name));
  if (!names.has(base)) return base;
  let index = 2;
  while (names.has(base + index)) index += 1;
  return base + index;
}

// ---------- 未保存修改的保护 ----------

// 有未保存的节点修改时，先让用户选择保存、放弃或取消，再执行 next。
function guardUnsaved(next) {
  if (state.saving) { notify('正在保存，请等保存完成后再操作'); return; }
  if (!hasUnsavedEdits()) { next(); return; }
  const route = savedRoute();
  showModal(
    '<h2>有未保存的修改</h2><p>「' + escapeHtml(route.name) + '」的节点修改还没有保存。</p>'
    + '<div class="modal-actions"><button id="draftCancel">取消</button>'
    + '<button id="draftDiscard">不保存</button>'
    + '<button class="primary" id="draftSave">保存并继续</button></div>'
  );
  document.getElementById('draftCancel').onclick = closeModal;
  document.getElementById('draftDiscard').onclick = () => {
    closeModal();
    resetDraft();
    state.selectedPoint = -1;
    renderAll();
    next();
  };
  document.getElementById('draftSave').onclick = async () => {
    closeModal();
    if (await saveDraft()) next();
  };
}

async function saveDraft() {
  if (state.saving) return false;
  if (!hasUnsavedEdits()) return true;
  if (!canEdit()) return false;
  const draft = state.draft;
  const revision = draft.revision;
  state.saving = true;
  const form = document.getElementById('nodeForm');
  form.disabled = true;
  try {
    const payload = { route_id: savedRoute().route_id, points: draft.points };
    let result = await call('save', payload);
    if (result.data?.needs_confirmation) {
      const names = result.data.affected.map(item => item.name).join('、');
      if (state.draft !== draft || draft.revision !== revision) return false;
      if (!window.confirm('本次保存会更新关联路线：' + names + '。继续保存？')) return false;
      result = await call('save', { ...payload, confirm_impact: true });
    }
    if (!result.ok || state.draft !== draft) return false;
    if (draft.revision !== revision) {
      notify('已保存提交时的节点，当前草稿仍可继续编辑');
      return false;
    }
    resetDraft(true);
    renderAll();
    return true;
  } finally {
    state.saving = false;
    form.disabled = false;
  }
}

async function locatePoint(index) {
  const draft = state.draft;
  if (!canEdit() || !draft || !draft.points[index]) return;
  const revision = draft.revision;
  const result = await call('locate', {ref: savedRoute().ref});
  if (!result.ok) return;
  if (state.draft !== draft || draft.revision !== revision || !canEdit()) {
    notify('定位期间路线或节点已改变，请重新定位');
    return;
  }
  const anchor = getSpawn(groupIdOf(savedRoute()));
  const routeMap = anchor ? anchor.map_id : state.activeMap;
  const { x, y, layer } = result.data || {};
  const hit = typeof layer === 'string' && state.byName[layer];
  const hasCoords = Number.isFinite(x) && Number.isFinite(y);
  // 服务端消息包含完整分层、坐标和匹配分数。缺少分层时用返回的数据补齐。
  let detail = result.message || '';
  if (typeof layer === 'string' && layer && !detail.includes(layer)) {
    const position = hasCoords ? layer + ' · 坐标 (' + x + ', ' + y + ')' : layer;
    detail = detail ? position + ' · ' + detail : position;
  }
  const valid = hit && hit.map_id && hasCoords;
  if (!valid || hit.map_id !== routeMap) {
    const reason = valid ? '地图不符' : '分层或坐标无效';
    notify('路线地图为' + routeMap + '，定位结果为' + (detail || '未知')
      + '，' + reason + '，未修改节点', true);
    return;
  }
  recordHistory();
  const point = draft.points[index];
  point.x = x;
  point.y = y;
  point.layer = layer;
  state.selectedPoint = index;
  // 持续定位可能已切到别的楼层，即使选中点和分层没变也要切回来。
  const mapChanged = state.activeMap !== routeMap;
  const before = state.activeFloor;
  state.activeMap = routeMap;
  showFloorOf(layer);
  if (mapChanged || state.activeFloor !== before) renderMapTabs();
  panIntoView(x, y);
  afterEdit();
  notify('第 ' + (index + 1) + ' 点已定位到 ' + detail + '，保存后生效');
}

export { recordHistory, canUndo, canRedo, undoEdit, redoEdit, nextName, guardUnsaved, saveDraft, locatePoint };
