import { HISTORY_LIMIT, canEdit, clone, escapeHtml, routeKey, isCustom, hasUnsavedEdits, resetDraft, savedRoute, state } from './state.js';
import { call, notify } from './api.js';
import { showModal, closeModal, confirmAction } from './dialogs.js';

let selectRoute, afterEdit, renderAll;
export function bindDraftCallbacks(callbacks) {
  ({selectRoute, afterEdit, renderAll} = callbacks);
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
  base = Array.from(base).slice(0,40).join('');
  const names = new Set(state.routes.map(r => r.name));
  if (!names.has(base)) return base;
  let index = 2;
  while (true) {
    const name = Array.from(base).slice(0,40-String(index).length).join('') + index;
    if (!names.has(name)) return name;
    index++;
  }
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
    state.creating = null;
    state.drawing = false;
    state.insertAfter = -1;
    state.activeSpawnId = savedRoute()?.spawn_id;
    resetDraft();
    state.selectedPoint = -1;
    renderAll();
    next(false);
  };
  document.getElementById('draftSave').onclick = async () => {
    closeModal();
    if (await saveDraft()) next(true);
  };
}

const editSession = crypto.randomUUID();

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
    const route = savedRoute();
    if (state.creating || !isCustom(route)) {
      const args = route.args || { name:nextName(route.name + ' 副本'), map_id:route.map_id, role:route.role,
        mode:route.mode, spawn_id:route.spawn_id, room_id:route.keycard?.room };
      const result = await call('create',{...args,points:draft.points});
      if (!result.ok || !result.data.ref) return false;
      selectRoute(routeKey(result.data.ref),state.backKey);
      return true;
    }
    const payload = {route_id:route.route_id,points:draft.points,edit_session:editSession};
    let result = await call('save',payload);
    if (result.ok && result.data?.needs_confirmation) {
      const names = result.data.affected.map(item => item.name).join('\n');
      if (!await confirmAction('确认同步修改关联路线？',names,'确认保存')) return false;
      if (state.draft !== draft || draft.revision !== revision) return false;
      const impactToken = result.data.impact_token;
      result = await call('save',{...payload,confirm_impact:true,impact_token:impactToken});
      if (result.ok && result.data?.needs_confirmation) {
        notify('关联路线已变化，请重新确认保存', true);
        return false;
      }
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
    renderAll();
  }
}

export { recordHistory, canUndo, canRedo, undoEdit, redoEdit, nextName, guardUnsaved, saveDraft };
