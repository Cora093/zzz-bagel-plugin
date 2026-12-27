import { escapeHtml, isRoomSegment, state } from './state.js';
import { kindColor } from './theme.js';

// ---------- 与本机 HTTP / SSE 服务通信 ----------

const AUTH_TOKEN = new URLSearchParams(window.location.search).get('token') || '';
const CMD_ENDPOINTS = {
  impact: '/api/routes/impact',
  extract: '/api/routes/extract-segment',
  chain: '/api/chains/save',
  detach: '/api/chains/detach',
  export: '/api/packs/export',
  preview: '/api/packs/preview',
  import: '/api/packs/import',
  create: '/api/routes',
  save: '/api/routes/save',
  copy: '/api/routes/copy',
  rename: '/api/routes/rename',
  delete: '/api/routes/delete',
  activate: '/api/routes/activate',
  activate_keycard: '/api/routes/activate-keycard',
  record: '/api/record/start',
  record_stop: '/api/record/stop',
  test: '/api/trial/start',
  test_stop: '/api/trial/stop',
  trial_heartbeat: '/api/trial/heartbeat',
  trial_confirm: '/api/trial/confirm',
  locate: '/api/locate',
  track_start: '/api/track/start',
  track_stop: '/api/track/stop',
  copy_text: '/api/clipboard'
};
const DEFAULT_KEY_HINTS = [
  { key: '1', kind: 'beacon', label: '途径点' },
  { key: '2', kind: 'electronic_safe', label: '电子保险箱' },
  { key: '3', kind: 'mechanical_safe', label: '机械保险箱' },
  { key: '4', kind: 'box', label: '普通箱子' },
  { key: '5', kind: 'door', label: '门' },
  { key: '6', kind: 'elevator', label: '电梯' },
  { key: '7', kind: 'keycard_door', label: '房卡门' },
  { key: '退格', kind: '', label: '删上一个点' }
];

function setTopStatus(text, isError) {
  const el = document.getElementById('topStatus');
  if (!el) return;
  const content = text || '就绪';
  el.textContent = content;
  el.title = content;
  el.classList.toggle('error', !!isError);
}

function renderKeyHints(hints) {
  const box = document.getElementById('keyHints');
  if (!box) return;
  const items = Array.isArray(hints) && hints.length ? hints : DEFAULT_KEY_HINTS;
  box.innerHTML = items.map(item => (
    '<span class="key-hint-item">'
    + '<span class="key-cap">' + escapeHtml(item.key) + '</span>'
    + (item.kind ? '<span class="kind-dot" style="background:var(--' + kindColor(item.kind) + ')"></span>' : '')
    + '<span class="key-name">' + escapeHtml(item.label) + '</span>'
    + '</span>'
  )).join('');
}

function syncTopBar() {
  document.getElementById('keyHints').hidden = !state.recording;
  document.getElementById('btnStopRecord').hidden = !state.recording;
  document.getElementById('btnRecord').hidden = state.recording;
  const busy = state.serverClosed || state.saving || !!state.cut || state.recording || state.trial;
  document.getElementById('btnCreate').disabled = busy;
  document.getElementById('btnRecord').disabled = busy;
  document.getElementById('btnManage').disabled = busy;
  document.getElementById('btnStopRecord').disabled = state.serverClosed || !state.recording || state.stoppingRecord;
  for (const id of ['pack', 'locate', 'chain', 'trialStart']) {
    document.getElementById(id).disabled = busy;
  }
}

// 发一条命令给本机 HTTP 接口，同步应用返回快照后再把结果交给调用方。
export async function read(path) {
  const response = await fetch('/api/' + path, { headers: { 'X-Bagel-Token': AUTH_TOKEN } });
  const json = await response.json();
  if (!json.ok) throw Error(json.message);
  return json;
}

async function call(cmd, payload) {
  if (!AUTH_TOKEN) {
    notify('缺少访问令牌，请从设置页重新打开路线编辑器。', true);
    return { ok: false, message: '缺少访问令牌', data: null };
  }
  if (state.serverClosed) {
    notify('主程序已关闭路线编辑器服务，请从设置页重新打开。', true);
    return { ok: false, message: '服务已关闭', data: null };
  }
  const endpoint = CMD_ENDPOINTS[cmd];
  if (!endpoint) {
    notify('不支持的命令：' + cmd, true);
    return { ok: false, message: '不支持的命令', data: null };
  }
  try {
    const resp = await fetch(endpoint, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Bagel-Token': AUTH_TOKEN
      },
      body: JSON.stringify(payload || {})
    });
    const result = await resp.json().catch(() => ({
      ok: false,
      message: '服务返回异常（HTTP ' + resp.status + '）',
      data: null
    }));
    if (result && result.snapshot) {
      window.bagelEditor.setData(result.snapshot);
    }
    const ok = !!(resp.ok && result && result.ok);
    const message = (result && result.message) || '';
    if (message && !['trial_heartbeat', 'trial_confirm'].includes(cmd)) {
      setTopStatus(message, !ok);
      // 单次定位成功后还要校验草稿和地图，由 locatePoint 合并提示。
      if (!ok || cmd !== 'locate') notify(message, !ok);
    }
    return { ok, message, data: result && result.data !== undefined ? result.data : null };
  } catch (error) {
    const message = '无法连接本机路线编辑器服务，请确认一条龙仍在运行';
    setTopStatus(message, true);
    notify(message, true);
    return { ok: false, message, data: null };
  }
}

let toastTimer = null;
function notify(text, error) {
  const el = document.getElementById('toast');
  if (error && document.querySelector('dialog[open] .error')) {
    document.querySelector('dialog[open] .error').textContent = text;
    return;
  }
  el.textContent = text;
  el.classList.toggle('error', !!error);
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 3500);
}

function activateCall(route, enabled) {
  const ref = enabled ? route.ref : null;
  if (!route.keycard) return call('activate', { spawn_id: route.spawn_id, ref });
  return call('activate_keycard', {
    room_id: route.keycard.room, spawn_id: isRoomSegment(route) ? null : route.spawn_id, ref,
  });
}

export { AUTH_TOKEN, DEFAULT_KEY_HINTS, setTopStatus, renderKeyHints, syncTopBar, call, notify, activateCall };
