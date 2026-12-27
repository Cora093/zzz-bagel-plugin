import { ROOM_PREFIX, busyReason, escapeHtml, getRoom, getSpawn, groupIdOf, isCustom, isRoomAnchor, isRoomSegment, realSpawnsOnMap, routeByKey, routeKey, segmentBadge, state } from './state.js';
import { AUTH_TOKEN, call, notify } from './api.js';
import { guardUnsaved, nextName } from './draft.js';
import { emit } from './extensions.js';

let requestToggle, selectRoute, spawnOptions, cancelResource;

export function bindModalActions(actions) {
  ({ requestToggle, selectRoute, spawnOptions } = actions);
}

// 路线用途：'' 跑刀路线；'entry:<房间>' 开房卡入口段；'room:<房间>' 开房卡房间段。
// 表单里先选大类（跑刀／开房卡），开房卡再选段和房间，提交时拼回这个字符串。
function selectOptions(options, selected) {
  return options.map(([value, label]) => '<option value="' + escapeHtml(value) + '"' + (value === selected ? ' selected' : '')
    + '>' + escapeHtml(label) + '</option>').join('');
}

function purposeFields(purpose) {
  const keycard = keycardOfPurpose(purpose);
  const rooms = state.rooms.filter(r => r.map_id === state.activeMap);
  return '<label class="field">用途<select id="formKind">'
    + selectOptions([['run', '跑刀'], ['keycard', '开房卡']], keycard ? 'keycard' : 'run') + '</select></label>'
    + '<div id="formKeycardFields">'
    + '<label class="field">段<select id="formSegment">'
    + selectOptions([['entry', '入口段'], ['room', '房间段']], keycard ? keycard.segment : 'entry') + '</select></label>'
    + '<label class="field">房间<select id="formRoom">'
    + selectOptions(rooms.map(r => [r.room_id, r.name]), keycard ? keycard.room : '') + '</select></label>'
    + '</div>';
}

function keycardOfPurpose(value) {
  if (!value) return null;
  const [segment, room] = value.split(':');
  return { room, segment };
}

// 当前选中的是房间入口时，默认用途为该房间的房间段。
function defaultPurpose(anchorId) {
  return isRoomAnchor(anchorId) ? 'room:' + anchorId.slice(ROOM_PREFIX.length) : '';
}

function routeForm(title, intro, spawnId, nameValue, actionText, onSubmit, extraNote, purpose) {
  const hasRooms = state.rooms.some(r => r.map_id === state.activeMap);
  showModal(
    '<h2>' + title + '</h2><p>' + intro + '</p>'
    + '<label class="field">路线名称<input id="formName" maxlength="40" value="' + escapeHtml(nameValue) + '"></label>'
    + (hasRooms ? purposeFields(purpose || '') : '')
    + '<label class="field" id="formSpawnField">绑定出生点<select id="formSpawn">' + spawnOptions(spawnId) + '</select></label>'
    + '<label class="check"><input id="formActivate" type="checkbox">完成后开启；同一位置原来开启的路线会关闭</label>'
    + (extraNote ? '<div class="note">' + extraNote + '</div>' : '')
    + '<div class="note" id="formKeycardNote" hidden></div>'
    + '<div id="formError" class="form-error"></div>'
    + '<div class="modal-actions"><button id="formCancel">取消</button>'
    + '<button class="primary" id="formSubmit">' + actionText + '</button></div>'
  );
  document.getElementById('formCancel').onclick = closeModal;
  const kindBox = document.getElementById('formKind');
  const segmentBox = document.getElementById('formSegment');
  const roomBox = document.getElementById('formRoom');
  const currentPurpose = () => (
    kindBox && kindBox.value === 'keycard' && roomBox.value ? segmentBox.value + ':' + roomBox.value : ''
  );
  const syncPurpose = () => {
    if (kindBox) document.getElementById('formKeycardFields').hidden = kindBox.value !== 'keycard';
    const keycard = keycardOfPurpose(currentPurpose());
    const room = keycard ? getRoom(keycard.room) : null;
    document.getElementById('formSpawnField').hidden = !!keycard && keycard.segment === 'room';
    const note = document.getElementById('formKeycardNote');
    note.hidden = !room;
    if (room) {
      note.textContent = keycard.segment === 'room'
        ? '房间段从房间入口 (' + room.x + ', ' + room.y + ') 开始，首点须在入口 ' + room.radius + ' 像素内，段内要有房卡门点。'
        : '入口段从出生点走到房间入口 (' + room.x + ', ' + room.y + ')，末点须在入口 ' + room.radius + ' 像素内，段内不能有房卡门点。';
    }
  };
  [kindBox, segmentBox, roomBox].forEach(box => { if (box) box.onchange = syncPurpose; });
  syncPurpose();
  const submit = async () => {
    const name = document.getElementById('formName').value.trim();
    const spawnId = document.getElementById('formSpawn').value;
    const keycard = keycardOfPurpose(currentPurpose());
    const error = document.getElementById('formError');
    if (!name) { error.textContent = '请输入路线名称'; return; }
    if (state.routes.some(r => r.name === name)) { error.textContent = '已经有同名路线'; return; }
    if (!(keycard && keycard.segment === 'room') && !getSpawn(spawnId)) { error.textContent = '请选择出生点'; return; }
    const result = await onSubmit(name, spawnId, document.getElementById('formActivate').checked, keycard);
    if (result.ok) closeModal(); else error.textContent = result.message || '操作失败';
  };
  document.getElementById('formSubmit').onclick = submit;
  document.getElementById('formName').onkeydown = (ev) => { if (ev.key === 'Enter') submit(); };
  document.getElementById('formName').focus();
}

function openCreateRoute(spawnId) {
  const reason = busyReason();
  if (reason) { notify(reason); return; }
  guardUnsaved(() => {
    const anchorId = spawnId || state.activeSpawnId;
    const anchor = getSpawn(anchorId);
    const spawn = (anchor && !anchor.isRoom ? anchor : null) || realSpawnsOnMap(state.activeMap)[0];
    if (!spawn && !(anchor && anchor.isRoom)) { notify('当前地图暂无出生点，不能新增路线'); return; }
    const base = anchor && anchor.isRoom ? anchor.name + '-房间段' : spawn.name + '-自定义';
    routeForm('新增路线', '创建一条自定义路线，首点放在出生点坐标（房间段放在房间入口），之后在地图上添加和编辑节点。',
      spawn ? spawn.spawn_id : '', nextName(base), '创建路线', async (name, id, activate, keycard) => {
        const result = await call('create', { name, spawn_id: id, activate, keycard });
        if (result.ok && result.data) selectRoute(routeKey(result.data));
        return result;
      }, '', defaultPurpose(anchorId));
  });
}

function openRecordDialog() {
  const reason = busyReason();
  if (reason) { notify(reason); return; }
  guardUnsaved(() => {
    const anchor = getSpawn(state.activeSpawnId);
    const spawn = (anchor && !anchor.isRoom ? anchor : null) || realSpawnsOnMap(state.activeMap)[0];
    if (!spawn && !(anchor && anchor.isRoom)) { notify('当前地图暂无出生点，不能录制'); return; }
    const base = anchor && anchor.isRoom ? anchor.name + '-房间段录制' : spawn.name + '-录制';
    routeForm('录制路线', '录制前先选定出生点（房间段选定房间）。停止录制后保存为自定义路线。',
      spawn ? spawn.spawn_id : '', nextName(base), '开始录制', async (name, id, activate, keycard) => (
        call('record', { name, spawn_id: id, activate, keycard })
      ), '首个点必须在出生点识别半径内按 1 打途径点（房间段在房间入口半径内），其他首点会被拒绝。',
      defaultPurpose(state.activeSpawnId));
  });
}

function openCopyRoute(key) {
  const reason = busyReason();
  if (reason) { notify(reason); return; }
  const source = routeByKey(key);
  if (!source) return;
  guardUnsaved(() => {
    const base = source.name.replace(/-默认$/, '') + '-副本';
    showModal(
      '<h2>复制路线</h2><p>复制「' + escapeHtml(source.name) + '」的全部节点，生成一条自定义路线。'
      + '副本绑定同一个出生点，初始关闭，不影响原路线。</p>'
      + '<label class="field">新路线名称<input id="copyName" maxlength="40" value="' + escapeHtml(nextName(base)) + '"></label>'
      + '<div id="copyError" class="form-error"></div>'
      + '<div class="modal-actions"><button id="copyCancel">取消</button><button class="primary" id="copySubmit">复制</button></div>'
    );
    document.getElementById('copyCancel').onclick = closeModal;
    document.getElementById('copySubmit').onclick = async () => {
      const name = document.getElementById('copyName').value.trim();
      const error = document.getElementById('copyError');
      if (!name) { error.textContent = '请输入路线名称'; return; }
      if (state.routes.some(r => r.name === name)) { error.textContent = '已经有同名路线'; return; }
      const result = await call('copy', { ref: { source: source.source, route_id: source.route_id }, name });
      if (!result.ok) { error.textContent = result.message || '复制失败'; return; }
      closeModal();
      if (result.data) selectRoute(routeKey(result.data));
    };
  });
}

function openRename(key) {
  const route = routeByKey(key);
  if (!isCustom(route)) return;
  const reason = busyReason();
  if (reason) { notify(reason); return; }
  guardUnsaved(() => {
    showModal(
      '<h2>修改路线名称</h2><p>只改显示名称，路线仍绑定原出生点，开启状态不变。</p>'
      + '<label class="field">路线名称<input id="renameName" maxlength="40" value="' + escapeHtml(route.name) + '"></label>'
      + '<div id="renameError" class="form-error"></div>'
      + '<div class="modal-actions"><button id="renameCancel">取消</button><button class="primary" id="renameSubmit">保存名称</button></div>'
    );
    document.getElementById('renameCancel').onclick = () => { closeModal(); openManage(); };
    document.getElementById('renameSubmit').onclick = async () => {
      const name = document.getElementById('renameName').value.trim();
      const error = document.getElementById('renameError');
      if (!name) { error.textContent = '请输入路线名称'; return; }
      if (state.routes.some(r => r.name === name && routeKey(r) !== key)) { error.textContent = '已经有同名路线'; return; }
      const result = await call('rename', { route_id: route.route_id, name });
      if (!result.ok) { error.textContent = result.message || '改名失败'; return; }
      openManage();
    };
  });
}

function openDelete(key) {
  const route = routeByKey(key);
  if (!isCustom(route)) return;
  const reason = busyReason();
  if (reason) { notify(reason); return; }
  guardUnsaved(() => {
    showModal(
      '<h2>删除自定义路线？</h2><p>删除「' + escapeHtml(route.name) + '」后文件会被移除。'
      + (route.active ? '它当前处于开启状态，删除后该出生点不开启任何路线，不会自动开启其他路线。' : '其他路线保持原状。')
      + '</p><div class="modal-actions"><button id="deleteCancel">取消</button>'
      + '<button class="danger" id="deleteConfirm">删除路线</button></div>'
    );
    document.getElementById('deleteCancel').onclick = () => { closeModal(); openManage(); };
    document.getElementById('deleteConfirm').onclick = async () => {
      const result = await call('delete', { route_id: route.route_id });
      if (result.ok) openManage(); else closeModal();
    };
  });
}

function openTrial(key) {
  emit('trial', {key});
  const route = routeByKey(key);
  if (!route) return;
  const reason = busyReason();
  if (reason) { notify(reason); return; }
  guardUnsaved(() => {
    const spawn = getSpawn(groupIdOf(route));
    let extra = '试跑只执行这一条路线，不改变正式运行的开启选择；关闭的路线也可以试跑。';
    if (isRoomSegment(route)) {
      extra = '只跑这一段房间段：从房间入口开始，刷卡进门、搜完容器。关闭的房间段也可以试跑。';
    } else if (route.keycard) {
      const roomSeg = state.routes.find(r => isRoomSegment(r) && r.keycard.room === route.keycard.room && r.active);
      extra = roomSeg
        ? '入口段走完后接上当前开启的房间段「' + escapeHtml(roomSeg.name) + '」一起跑，不改变开启选择。'
        : '该房间还没有开启房间段，入口段不能单独试跑，请先开启一条房间段。';
    }
    showModal(
      '<h2>试跑「' + escapeHtml(route.name) + '」？</h2>'
      + '<p>' + (isRoomSegment(route) ? '房间入口：' : '绑定出生点：') + escapeHtml(spawn ? spawn.name : route.spawn_id)
      + (spawn ? ' (' + spawn.x + ', ' + spawn.y + ')' : '') + ' · ' + route.points.length + ' 个节点</p>'
      + '<div class="note">先让角色站在' + (isRoomSegment(route) ? '房间入口' : '该出生点') + '附近（'
      + (spawn ? spawn.radius : 100) + ' 像素内），确认后切到游戏，按已保存的节点走一遍。' + extra + '</div>'
      + '<div class="modal-actions"><button id="trialCancel">取消</button><button class="primary" id="trialConfirm">开始试跑</button></div>'
    );
    document.getElementById('trialCancel').onclick = closeModal;
    document.getElementById('trialConfirm').onclick = () => {
      closeModal();
      startTrial(route.ref);
    };
  });
}

async function startTrial(ref) {
  const result = await call('test', { ref });
  if (!result.ok) return;
  const run_id = result.data.run_id;
  let shown = null;
  let left = false;
  function leave() {
    left = true;
    clearTimeout(timer);
    fetch('/api/trial/stop', {
      method: 'POST', keepalive: true,
      headers: { 'Content-Type': 'application/json', 'X-Bagel-Token': AUTH_TOKEN },
      body: JSON.stringify({ run_id })
    }).catch(() => {});
  }
  async function heartbeat() {
    const reply = await call('trial_heartbeat', { run_id });
    if (left) return;
    if (!reply.ok) {
      window.removeEventListener('pagehide', leave);
      if (shown && document.getElementById('allowResource')?.dataset.request === shown) {
        cancelResource = null;
        closeModal();
      }
      return;
    }
    const pending = reply.data.pending;
    if (pending && pending.request_id !== shown) {
      shown = pending.request_id;
      showModal('<h2>' + escapeHtml(pending.message) + '</h2>'
        + '<div class="modal-actions"><button id="denyResource">取消试跑</button>'
        + '<button id="allowResource" class="primary">仅允许这一次</button></div>');
      function answer(confirmed) {
        cancelResource = null;
        closeModal();
        call('trial_confirm', { run_id, request_id: pending.request_id, confirmed });
      }
      cancelResource = () => answer(false);
      document.getElementById('denyResource').onclick = cancelResource;
      document.getElementById('allowResource').dataset.request = shown;
      document.getElementById('allowResource').onclick = () => answer(true);
    }
    timer = setTimeout(heartbeat, 1200);
  }
  let timer = setTimeout(heartbeat, 1200);
  window.addEventListener('pagehide', leave, { once: true });
}

function openManage() {
  const reason = busyReason();
  if (reason) { notify(reason); return; }
  guardUnsaved(() => {
    const rows = state.routes.filter(r => state.manageFilter === 'all' || groupIdOf(r) === state.manageFilter);
    showModal(
      '<div class="manager-head"><div><h2>路线管理</h2><p>' + state.routes.length
      + ' 条路线 · 每个出生点最多开启一条跑刀路线；开房卡每个房间开启一条房间段、每个出生点开启一条入口段</p></div><div class="actions"><button id="manageCreate" class="primary">＋ 新增路线</button> '
      + '<button id="manageRecord">录制路线</button></div></div>'
      + '<div class="manager-tools"><span>出生点</span><select id="manageFilter"><option value="all">全部出生点</option>'
      + state.spawns.concat(state.roomAnchors).map(s => '<option value="' + s.spawn_id + '"' + (state.manageFilter === s.spawn_id ? ' selected' : '')
        + '>' + escapeHtml(s.name) + '</option>').join('') + '</select></div>'
      + '<table class="manager-table"><thead><tr><th>路线名称</th><th>来源</th><th>出生点</th><th>节点</th><th>开启</th><th>操作</th></tr></thead><tbody>'
      + (rows.length ? rows.map((r, i) => {
        const spawn = getSpawn(groupIdOf(r));
        return '<tr><td class="name" title="' + escapeHtml(r.name) + '">' + escapeHtml(r.name) + '</td>'
          + '<td><span class="badge' + (isCustom(r) ? ' custom' : '') + '">' + (isCustom(r) ? '自定义' : '默认') + '</span></td>'
          + '<td>' + escapeHtml(spawn ? spawn.name : r.spawn_id) + (r.keycard ? ' · ' + escapeHtml(segmentBadge(r)) : '')
          + '</td><td>' + r.points.length + '</td>'
          + '<td><label class="switch"><input type="checkbox" data-toggle="' + i + '"' + (r.active ? ' checked' : '') + '></label></td>'
          + '<td><div class="actions"><button class="small" data-act="view" data-i="' + i + '">' + (isCustom(r) ? '编辑' : '查看') + '</button>'
          + '<button class="small" data-act="trial" data-i="' + i + '">试跑</button>'
          + '<button class="small" data-act="copy" data-i="' + i + '">复制</button>'
          + (isCustom(r) ? '<button class="small" data-act="rename" data-i="' + i + '">改名</button>'
            + '<button class="small danger" data-act="delete" data-i="' + i + '">删除</button>' : '')
          + '</div></td></tr>';
      }).join('') : '<tr><td colspan="6" class="hint">没有路线</td></tr>')
      + '</tbody></table><div class="modal-actions"><button id="manageClose">关闭</button></div>',
      true
    );
    document.getElementById('manageClose').onclick = closeModal;
    document.getElementById('manageCreate').onclick = () => { closeModal(); openCreateRoute(); };
    document.getElementById('manageRecord').onclick = () => { closeModal(); openRecordDialog(); };
    document.getElementById('manageFilter').onchange = (ev) => { state.manageFilter = ev.target.value; openManage(); };
    document.querySelectorAll('#modal [data-toggle]').forEach(box => {
      box.onchange = () => {
        const r = rows[Number(box.dataset.toggle)];
        box.checked = r.active;
        closeModal();
        requestToggle(routeKey(r), !r.active);
      };
    });
    document.querySelectorAll('#modal [data-act]').forEach(btn => {
      btn.onclick = () => {
        const r = rows[Number(btn.dataset.i)];
        const key = routeKey(r);
        const act = btn.dataset.act;
        if (act === 'view') { closeModal(); selectRoute(key); }
        else if (act === 'trial') { closeModal(); openTrial(key); }
        else if (act === 'copy') { closeModal(); openCopyRoute(key); }
        else if (act === 'rename') openRename(key);
        else if (act === 'delete') openDelete(key);
      };
    });
  });
}

function showModal(html, wide) {
  const modal = document.getElementById('modal');
  modal.classList.toggle('wide', !!wide);
  modal.innerHTML = html;
  document.getElementById('modalBackdrop').hidden = false;
}

function closeModal() {
  if (cancelResource) return cancelResource();
  document.getElementById('modalBackdrop').hidden = true;
  document.getElementById('modal').innerHTML = '';
}

function modalOpen() { return !document.getElementById('modalBackdrop').hidden; }

export { openCreateRoute, openRecordDialog, openCopyRoute, openTrial, openManage, showModal, closeModal, modalOpen };
