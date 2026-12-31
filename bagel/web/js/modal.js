import { $, state, routeKey, savedRoute, realSpawnsOnMap, chainOf, escapeHtml as esc, resetDraft } from './state.js';
import { call } from './api.js';
import { nextName, guardUnsaved } from './draft.js';
import { selectRoute } from './route_list.js';
import { renderAll } from './point_editor.js';
import { showModal, form, options, closeModal } from './dialogs.js';
import { manageChain } from './segments.js';
import { defaultFloor, focusRoute } from './maps.js';

function create(recording) {
  const map_id = state.activeMap;
  const rooms = state.rooms.filter(r => r.map_id === map_id);
  const roles = [['standalone', '完整路线']];
  if (!recording) roles.push(['segment', '共用路段']);
  if (rooms.length) roles.push(['room', '房卡室内路段']);
  const starts = realSpawnsOnMap(map_id).map(s => [s.spawn_id, s.name]);
  const anchors = Object.entries(state.anchors).filter(([,a]) => a.map_id === map_id)
    .map(([id,a]) => [id, a.name + ' (' + a.x + ', ' + a.y + ')']);
  if (!recording) starts.push(['', '自由落点'], ...anchors);
  const title = recording ? '录制路线' : '新建';
  form(title + ' · ' + map_id, `
    <label>名称<input name="name" maxlength="40" required value="${esc(nextName('我的路线'))}"></label>
    <label>类型<select id="role">${options(roles)}</select></label>
    <label>模式<select id="mode"><option value="run">跑刀</option><option value="keycard">开房卡</option></select></label>
    <label>起点<select id="start">${options(starts,state.activeSpawnId)}</select></label>
    <label>房间<select id="room">${options(rooms.map(r => [r.room_id, r.name]))}</select></label>
    <label>终点<select id="end">${options([['','自由落点'],...anchors])}</select></label>
    <p id="tip"></p>
    ${recording ? '<label><input type="checkbox" name="activate">完成后启用</label>' : ''}`,
    recording ? '开始录制' : '开始画点', async data => {
      const role = $('role').value;
      const mode = role === 'room' ? 'keycard' : $('mode').value;
      const args = {name:data.get('name').trim(), map_id, role, mode};
      const start = $('start').value;
      if (start && role !== 'room') args[Object.hasOwn(state.anchors,start) ? 'start_anchor' : 'spawn_id'] = start;
      if (!$('end').parentElement.hidden && $('end').value) args.end_anchor = $('end').value;
      if (mode === 'keycard' && role !== 'segment') args.room_id = $('room').value;
      if (recording) {
        const keycard = args.room_id ? {room:args.room_id,segment:role === 'room' ? 'room' : 'entry'} : null;
        return (await call('record',{name:args.name, spawn_id:args.spawn_id,keycard,activate:data.has('activate')})).ok;
      }
      const result = await call('create',args);
      if (!result.ok || !result.data.draft) return false;
      const keycard = args.room_id ? {room:args.room_id,segment:result.data.role} : null;
      state.creating = {...args,...result.data,args,keycard,source:'custom',route_id:'',anchors:{start:args.start_anchor,end:args.end_anchor}};
      state.activeSpawnId = args.spawn_id;
      state.selectedPoint = result.data.points.length - 1;
      state.drawing = true;
      state.backKey = null;
      state.region = '';
      state.followLayer = false;
      state.insertAfter = -1;
      resetDraft();
      state.activeFloor = defaultFloor();
      renderAll();
      focusRoute();
      return true;
    });
  function sync() {
    const role = $('role').value;
    const room = role === 'room';
    const segment = role === 'segment';
    const keycard = room || $('mode').value === 'keycard';
    $('start').parentElement.hidden = room;
    $('mode').parentElement.hidden = room || !rooms.length;
    $('room').parentElement.hidden = !keycard || segment;
    $('end').parentElement.hidden = !anchors.length || (!segment && keycard);
    $('tip').textContent = room ? '从房间入口出发，室内段需包含房卡门。' : segment ? '共用路段至少需要两个点。'
      : keycard ? '路线终点应在房间入口附近。' : !recording && !$('start').value ? '自由起点可独立试跑。' : '';
  }
  $('role').onchange = $('mode').onchange = $('start').onchange = sync;
  sync();
}

export function openCreateRoute() { guardUnsaved(() => create(false)); }
export function openRecordDialog() { guardUnsaved(() => create(true)); }

async function remove(route) {
  const impact = await call('impact',{ref:route.ref});
  if (!impact.ok) return;
  const refs = impact.data.filter(item => item.direct);
  const warning = refs.length ? '以下路线正在使用此段，将分别改用独立副本。' : '删除后无法恢复。';
  form(refs.length ? '此段仍被引用' : '删除路线',
    `<p>${esc(route.name)} · ${warning}</p>${refs.map(item => '<p>'+esc(item.name)+'</p>').join('')}`,
    refs.length ? '解绑后删除' : '确认删除', async () => {
      while (refs.length) {
        if (!(await call('detach',{ref:refs[0].ref,segment:route.ref})).ok) return false;
        refs.shift();
      }
      return (await call('delete',{route_id:route.route_id})).ok;
    });
}

export function openManage(route = savedRoute()) {
  if (!route) return;
  if (chainOf(route)) return manageChain(route);
  const custom = route.source === 'custom';
  showModal(`<h2>路线管理</h2><p>${esc(route.name)}</p><div class="modal-actions">
    ${custom ? '<button class="danger" id="remove">删除</button><button id="rename">重命名</button>' : ''}
    <button id="copy" class="primary">复制为自定义路线</button></div>`);
  function edit(copy) {
    const name = copy ? nextName(route.name + ' 副本') : route.name;
    form(copy ? '复制路线' : '重命名', `<label>名称<input required name="name" maxlength="40" value="${esc(name)}"></label>`, '确定', async values => {
      const name = values.get('name').trim();
      const result = copy ? await call('copy',{ref:route.ref,name}) : await call('rename',{route_id:route.route_id,name});
      if (result.ok) selectRoute(routeKey(result.data || route));
      return result.ok;
    });
  }
  $('copy').onclick = () => edit(true);
  if (custom) {
    $('rename').onclick = () => edit(false);
    $('remove').onclick = () => { closeModal(); remove(route); };
  }
}
