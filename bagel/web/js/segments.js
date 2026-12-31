import { $, state, routeKey, routeByKey, savedRoute, chainOf, partsOf, escapeHtml as esc } from './state.js';
import { call, notify } from './api.js';
import { guardUnsaved, nextName } from './draft.js';
import { form, options } from './dialogs.js';
import { focusRoute } from './maps.js';
import { selectRoute } from './route_list.js';
let cancelInsert, renderAll;
export function bindSegmentCallbacks(callbacks) {
  ({cancelInsert, renderAll} = callbacks);
}

export function cutLabel(i) {
  const cut = state.cut;
  if (!cut) return '';
  return i === cut.start ? '截起' : i === cut.end ? '截终' : '';
}
export function inCut(i) {
  const cut = state.cut;
  return cut && i >= cut.start && i <= (cut.end ?? cut.start);
}

export function startCut(range, index = null) {
  const creating = state.creating;
  guardUnsaved(saved => {
    const route = savedRoute();
    if (!route || (creating && !saved) || state.trial || state.recording || range.part.role === 'room') return;
    const current = partsOf(route).find(item => item.start === range.start && item.part.role === range.part.role);
    if (!current || (index !== null && index >= current.end)) return notify('请重新选择截取范围');
    range = current;
    cancelInsert();
    state.cut = {range,start:index,end:null};
    $('toast').hidden = true;
    $('cutName').value = nextName('共用路段');
    $('linkCut').checked = route.role !== 'segment';
    $('markerPanel').hidden = $('markerCard').hidden = true;
    $('positionBar').hidden = true;
    state.selectedPoint = index ?? -1;
    renderAll();
    focusRoute();
  });
}

export function pickCut(i) {
  const cut = state.cut;
  if (!cut || cut.busy) return;
  if (i < cut.range.start || i > cut.range.end) return notify('请选择同一分段内的点位',true);
  if (cut.start === null || cut.end !== null) {
    cut.start = i;
    cut.end = null;
  } else if (i <= cut.start) {
    return notify('请在起点之后选择终点，至少截取两个点',true);
  } else cut.end = i;
  state.selectedPoint = i;
  renderAll();
}

export function renderCut() {
  const cut = state.cut;
  $('cutBar').hidden = !cut;
  if (!cut) return;
  $('cutBar').inert = !!cut.busy;
  $('cutRange').textContent = cut.start === null ? '请选择截取起点' :
    `第 ${cut.start+1} 点 → ${cut.end === null ? '请选择终点' : '第 ' + (cut.end+1) + ' 点'}`;
  $('finishCut').disabled = cut.end === null;
  $('resetStart').onclick = () => { cut.start = cut.end = null; renderAll(); };
  $('resetEnd').onclick = () => { cut.end = null; renderAll(); };
  $('cancelCut').onclick = () => { if (!cut.busy) { state.cut = null; renderAll(); } };
  $('finishCut').onclick = async () => {
    cut.busy = true;
    renderCut();
    const result = await call('extract',{ref:savedRoute().ref, name:$('cutName').value.trim(),
      start_idx:cut.start,end_idx:cut.end,link:$('linkCut').checked});
    cut.busy = false;
    if (result.ok) selectRoute(routeKey(result.data.chain || result.data.ref));
    else renderCut();
  };
}

export function manageChain(route) {
  const chain = chainOf(route);
  const parts = chain ? chain.segments.map(ref => routeByKey(routeKey(ref))) : [route];
  const original = parts[0];
  const title = chain ? route.name : nextName(route.name + ' 多段');
  form('接入与调整共用路段', `<label>路线名称<input name="name" required maxlength="40" value="${esc(title)}"></label>
    <div id="sequence"></div><label>接入路段<select id="candidate"></select><button id="append" type="button">接入</button></label>
    ${chain ? '<label><input type="checkbox" name="copy">另存为新路线</label>' : ''}`,
    '保存链路', async data => {
      if (!parts.length || (original.spawn_id && parts[0] !== original)) return false;
      const result = await call('chain',{ref:chain && !data.has('copy') ? route.ref : undefined,
        name:data.get('name').trim(), segments:parts.map(r => r.ref)});
      if (result.ok) selectRoute(routeKey(result.data));
      return result.ok;
    });
  function refresh() {
    const box = $('sequence');
    box.replaceChildren();
    parts.forEach((part,i) => {
      const row = document.createElement('div');
      row.className = 'strip';
      row.innerHTML = `<span>${i+1}. ${esc(part.name)}</span><button type="button">移除</button>`;
      const locked = !i && (!!original.spawn_id || parts.length === 1);
      row.lastChild.disabled = locked;
      row.lastChild.title = locked ? '保留首段与出生点' : '';
      row.lastChild.onclick = () => { if (!locked) { parts.splice(i,1); refresh(); } };
      box.append(row);
    });
    const end = parts.at(-1).anchors.end;
    const choices = state.routes.filter(r => end && !parts.includes(r) && !chainOf(r) && r.map_id === route.map_id &&
      r.mode === route.mode && r.anchors.start === end);
    $('candidate').innerHTML = options(choices.map(r => [routeKey(r), r.name])) || '<option>暂无可衔接路段</option>';
    $('append').disabled = !choices.length;
    $('append').onclick = () => { parts.push(routeByKey($('candidate').value)); refresh(); };
  }
  refresh();
}
