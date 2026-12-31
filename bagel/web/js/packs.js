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
  const items = pack.conflicts || [];
  const conflicts = items.map(c => `<p>${esc(c.reason || (c.name + ' → ' + c.existing_name))}</p>`).join('');
  const affectedActive = pack.affected_active || [];
  const affectedExternal = pack.affected_external_routes || [];
  const protectedOverwrite = !!pack.active_error || affectedActive.length > 0 || affectedExternal.length > 0
    || items.some(c => c.existing_kind && c.existing_kind !== c.kind);
  const impact = [
    pack.active_error ? `<p>无法读取已启用路线：${esc(pack.active_error)}</p>` : '',
    affectedActive.length ? `<p><strong>覆盖会影响已启用或自由配置保留的路线：</strong>${affectedActive.map(item => esc(item.name)).join('、')}</p>` : '',
    affectedExternal.length ? `<p><strong>覆盖会影响包外共享路线：</strong>${affectedExternal.map(item => esc(item.name)).join('、')}</p>` : '',
    protectedOverwrite ? '<p>请改选「另存副本」或「跳过」。</p>' : ''
  ].join('');
  const needsChoice = !!(pack.needs_choice || (pack.conflicts && pack.conflicts.length));
  const policies = protectedOverwrite
    ? '<option value="rename">另存副本</option><option value="skip">跳过</option>'
    : '<option value="rename">另存副本</option><option value="overwrite">覆盖自定义</option><option value="skip">跳过</option>';
  form('路线包预览', `<h3>${esc(pack.name)} · ${esc(pack.version)}</h3>
    <p>${esc(pack.map_ids.join('、'))} · ${esc(pack.meta.author || '')}</p><p>${esc(pack.meta.summary || '')}</p>
    ${impact}
    ${conflicts ? `<strong>发现 ${pack.conflicts.length} 项冲突</strong><section class="choices">${conflicts}</section>` : ''}
    ${needsChoice ? `<label>应用到以上冲突<select required name="conflict"><option value="">请选择</option>
      ${policies}</select></label>` : ''}`,
    needsChoice ? '确认导入' : '继续导入', async values => {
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
