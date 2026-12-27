import { $, state, savedRoute, routeKey, routeByKey, escapeHtml as esc } from './state.js';
import { call, notify } from './api.js';
import { form } from './dialogs.js';
import { selectRoute } from './route_list.js';

export function packs() {
  const rows = state.routes.map(r => `<label><input name="ref" type="checkbox" value="${esc(routeKey(r))}"
    ${r === savedRoute() ? 'checked' : ''}>${esc(r.map_id + ' · ' + r.name)}</label>`);
  form('导入 / 导出路线包', `<label>导入<input type="file" id="file" accept=".json"></label>
    <h3>导出路线</h3><label>包名称<input name="name" required value="我的路线"></label>
    <section class="choices">${rows.join('')}</section>`, '导出所选路线', async values => {
      const refs = values.getAll('ref').map(routeByKey).filter(Boolean).map(r => r.ref);
      const result = await call('export',{refs,pack_id:'bagel_'+Date.now(),name:values.get('name')});
      if (!result.ok) return false;
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob([result.data.raw],{type:'application/json'}));
      a.download = result.data.filename;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href),1000);
      return true;
    });
  $('file').onchange = async e => {
    const file = e.target.files[0];
    if (!file) return;
    if (file.size > 4*1024*1024) return notify('路线包超过 4 MiB',true);
    try {
      const raw = await file.text();
      const result = await call('preview',{raw});
      if (result.ok && e.target.isConnected) preview(raw,result.data);
    } catch (error) { notify(error.message,true); }
  };
}

function preview(raw,pack) {
  const conflicts = pack.conflicts.map(c => `<p>${esc(c.name)} → ${esc(c.existing_name)}</p>`).join('');
  form('路线包预览', `<h3>${esc(pack.name)} · ${esc(pack.version)}</h3>
    <p>${esc(pack.map_ids.join('、'))} · ${esc(pack.meta.author || '')}</p><p>${esc(pack.meta.summary || '')}</p>
    ${conflicts ? `<strong>发现 ${pack.conflicts.length} 项冲突</strong><section class="choices">${conflicts}</section>` : ''}
    ${pack.needs_choice ? `<label>应用到以上冲突<select required name="conflict"><option value="">请选择</option>
      <option value="rename">另存副本</option><option value="overwrite">覆盖自定义</option><option value="skip">跳过</option></select></label>` : ''}`,
    pack.needs_choice ? '确认导入' : '继续导入', async values => {
      const result = await call('import',{raw,conflict:values.get('conflict') || undefined});
      if (!result.ok) return false;
      const data = result.data;
      if (data.needs_choice) { preview(raw,data); return false; }
      const first = data.imported[0] || data.overwritten[0];
      if (first) selectRoute(routeKey(first));
      notify(`导入 ${data.imported.length} · 覆盖 ${data.overwritten.length} · 跳过 ${data.skipped.length}`);
      return true;
    });
}
