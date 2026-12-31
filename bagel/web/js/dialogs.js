import { $, escapeHtml as esc } from './state.js';

export function options(items, current) {
  return items.map(([id, name]) => `<option value="${esc(id)}" ${id === current ? 'selected' : ''}>${esc(name)}</option>`).join('');
}

export function closeModal() { $('modal').close(); }
export function modalOpen() { return $('modal').open; }
export function showModal(html) {
  const box = $('modal');
  box.innerHTML = '<button class="close" aria-label="关闭">×</button>' + html + '<div class="error"></div>';
  box.firstChild.onclick = closeModal;
  box.oncancel = null;
  box.showModal();
}

export function form(title, body, action, submit) {
  showModal(`<h2>${esc(title)}</h2><form>${body}<div class="modal-actions"><button type="button" id="cancel">取消</button>
    <button class="primary" type="submit">${esc(action)}</button></div></form>`);
  $('cancel').onclick = closeModal;
  const el = $('modal').querySelector('form');
  el.onsubmit = async e => {
    e.preventDefault();
    if (el.inert) return;
    el.inert = true;
    $('modal').oncancel = event => event.preventDefault();
    $('modal').firstChild.disabled = true;
    try {
      if (await submit(new FormData(el)) && el.isConnected) closeModal();
    } finally {
      if (el.isConnected) {
        el.inert = false;
        $('modal').oncancel = null;
        $('modal').firstChild.disabled = false;
      }
    }
  };
}

export function confirmAction(title, text, action) {
  return new Promise(resolve => {
    form(title, '<p>' + esc(text) + '</p>', action, () => { resolve(true); return true; });
    $('modal').addEventListener('close', () => resolve(false), {once:true});
  });
}
