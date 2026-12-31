import { $, state, savedRoute, escapeHtml as esc } from './state.js';
import { AUTH_TOKEN, call, read, notify } from './api.js';
import { guardUnsaved } from './draft.js';
import { showModal, closeModal } from './dialogs.js';

let owned, heartbeat, request, current;
let generation = 0;
const phases = {running:'试跑中',waiting:'等待确认',completed:'已完成',cancelled:'已拒绝',failed:'试跑失败',stopped:'已停止',disconnected:'连接中断'};

export function startTrial(part) {
  guardUnsaved(async () => {
    const route = part || savedRoute();
    if (!route?.ref || state.trial || owned) return;
    const started = generation;
    const result = await call('test',{ref:route.ref});
    if (!result.ok || started !== generation || state.serverClosed) return;
    owned = result.data.run_id;
    const run_id = owned;
    heartbeat = setInterval(() => call('trial_heartbeat',{run_id}),400);
    try {
      const {data} = await read('trial/status');
      if (owned === run_id && data.run_id === run_id) trialStatus(data);
    } catch (error) {
      notify(error.message,true);
      if (owned === run_id && current?.run_id !== run_id) trialStatus(result.data);
    }
  });
}

function confirmSpend(pending) {
  const run_id = owned;
  const {request_id} = pending;
  request = request_id;
  $('toast').hidden = true;
  showModal(`<h2 class="danger">确认本次资源消耗？</h2><p>${esc(pending.message)}</p>
    <div class="modal-actions"><button id="reject">拒绝并停止</button><button id="allow" class="primary">仅同意本次</button></div>`);
  const decide = async confirmed => {
    if (request !== request_id || run_id !== owned) return;
    closeModal();
    const result = await call('trial_confirm',{run_id,request_id,confirmed});
    if (!result.ok && !result.data?.stale && run_id === owned && request === request_id) {
      await call('test_stop',{run_id});
    }
  };
  $('reject').onclick = $('modal').firstChild.onclick = () => decide(false);
  $('modal').oncancel = e => { e.preventDefault(); decide(false); };
  $('allow').onclick = () => decide(true);
}

export function trialLog(log) {
  if (log.run_id !== current?.run_id || current.logs.some(l => l.seq === log.seq)) return;
  current.logs.push(log);
  current.logs = current.logs.slice(-100);
  renderLogs();
}
function renderLogs() {
  $('lastLog').textContent = current.logs.at(-1)?.message || '';
  $('trialLogs').textContent = current.logs.map(l => l.message).join('\n');
  $('trialLogs').scrollTop = $('trialLogs').scrollHeight;
}
export function trialStatus(trial) {
  if (!trial?.run_id || (owned && owned !== trial.run_id)) return;
  current = trial;
  const running = ['running','waiting'].includes(trial.phase);
  const bar = $('trialBar');
  bar.hidden = false;
  const progress = bar.querySelector('progress');
  const p = trial.progress;
  $('phase').textContent = phases[trial.phase] + (p ? ' · '+(p.index+1)+'/'+p.total : '');
  progress.max = p?.total || 1;
  progress.value = p ? p.index+1 : 0;
  renderLogs();
  $('showLogs').onclick = () => { $('trialLogs').hidden = !$('trialLogs').hidden; };
  $('btnStopTrial').textContent = running ? '停止试跑' : '关闭';
  $('btnStopTrial').onclick = () => {
    if (running) call('test_stop',{run_id:trial.run_id});
    else bar.hidden = $('trialLogs').hidden = true;
  };
  if (owned !== trial.run_id) return;
  if (request && trial.pending?.request_id !== request) {
    if ($('allow')) closeModal();
    request = null;
  }
  if (!running) {
    clearTrial();
  } else if (trial.pending && !request) confirmSpend(trial.pending);
}

function clearTrial() {
  clearInterval(heartbeat);
  if (request && $('allow')) closeModal();
  heartbeat = owned = request = null;
}

export function disconnectTrial(message) {
  generation++;
  clearTrial();
  state.trial = false;
  if (!current || !['running','waiting'].includes(current.phase)) return;
  trialStatus({...current, phase:'disconnected', pending:null,
    logs:[...current.logs, {message, phase:'disconnected'}]});
}

export function leave(client) {
  const post = (url,body) => fetch(url,{method:'POST',keepalive:true,
    headers:{'X-Bagel-Token':AUTH_TOKEN,'Content-Type':'application/json'},body:JSON.stringify(body)}).catch(() => {});
  if (owned) post('/api/trial/stop',{run_id:owned});
  disconnectTrial('已离开页面，试跑连接已关闭');
  post('/api/client/disconnect?client='+encodeURIComponent(client),{});
}
