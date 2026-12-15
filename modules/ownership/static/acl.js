/* acl.js - the Owner tab (controls pane) and Settings -> Permissions & audit.
 *
 * Owner tab, for the open file or any folder above it:
 *   - owner (who uploaded it, or whose users/<name>/ it is) with take / give ownership;
 *   - "Inherit permissions from the parent folder" (off = NTFS "disable inheritance",
 *     asking whether to copy the inherited entries or start empty);
 *   - its own entries: allow / deny for a user, a group, Owner, Everyone (signed in) or
 *     Everyone (public link), a simple level (Full control, Modify, Read & write, Read,
 *     Write only) or individual rights (Advanced), and for folders "Applies to";
 *   - inherited entries, read-only, with the folder they come from;
 *   - auditing entries (log successful / failed access by whom);
 *   - effective access of any account, the public-link status (and a button to make
 *     a link when the shared_links module is on), the object's audit log;
 *   - "On disk": with LDAP on, whether the file's NTFS / NFSv4 ACL matches, and
 *     buttons to write the app's permissions to disk or read the disk's into the app.
 * With no file open the tab edits a folder: the gallery's current one, or any other
 * picked by path ("Open folder"); CIMAcl.openFolder(path) opens the tab on a folder
 * (the gallery's "Folder permissions" button).
 * The tab is behind the feature acl.manage; without write on it everything is read-only.
 * Server: modules/ownership/acl_api.py.
 */
(function () {
  "use strict";
  const esc = s => (window.escapeHtml ? escapeHtml(s) : String(s == null ? '' : s)
    .replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const T = (k, p) => _t('ownership.ui.acl.' + k, p);
  // label getters: the page language is known only once the catalog is loaded
  const PRESET_LABEL = new Proxy({ full: 1, modify: 1, read_write: 1, read: 1, write: 1 },
    { get: (o, k) => (k in o ? _t('ownership.ui.acl.preset.' + String(k)) : undefined) });
  const APPLIES_LABEL = new Proxy({ this_subfolders_files: 1, this_only: 1, this_subfolders: 1, this_files: 1,
    subfolders_files: 1, subfolders: 1, files: 1 },
    { get: (o, k) => (k in o ? _t('ownership.ui.acl.applies.' + String(k)) : undefined) });

  /** @brief Whether the requester may change permissions here: the server's rights on the
   *  object (data.can) and write on acl.manage, which every changing route checks. */
  const canWrite = key => !window.CIMFeatures || CIMFeatures.canWrite(key);
  const mayEdit = can => !!can.write_acl && canWrite('acl.manage');

  let meta = null;            // /api/acl/principals
  let target = null;          // {path, kind}
  let data = null;            // /api/acl payload
  let draft = null;           // [{type, who, mask, flags, ...}] being edited
  let draftProtected = false;
  let dirty = false;
  let openAdv = new Set();
  let pendingFolder = null;   // openFolder(): the folder the next load shows

  const j = (url, body) => fetch(url, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    .then(r => r.json().then(d => (r.ok ? d : Object.assign({ success: false }, d)), () => ({ success: false, error: r.statusText })));

  async function principals() {
    if (!meta) {
      const d = await j('/api/acl/principals');
      if (d.success) meta = d;
    }
    return meta;
  }
  const presetMask = name => (meta.presets.find(p => p.name === name) || {}).mask || 0;
  function principalLabel(who) {
    if (!meta) return who;
    const sp = meta.special.find(s => s.who === who);
    if (sp) return sp.label;
    const [kind, id] = who.split(':');
    if (kind === 'user') { const u = meta.users.find(x => String(x.id) === id); return u ? (u.display_name || u.username) : who; }
    if (kind === 'group') { const g = meta.groups.find(x => String(x.id) === id); return g ? T('group_label', { name: g.name }) : who; }
    return who;
  }
  const rightsText = (mask, isDir) => {
    const p = Object.keys(PRESET_LABEL).find(k => presetMask(k) === mask);
    if (p) return PRESET_LABEL[p];
    const names = meta.rights.filter(r => mask & r.bit).map(r => isDir ? r.dir : r.file);
    return names.join(', ') || T('nothing');
  };

  // -- loading ----------------------------------------------------------------------
  /** @brief The gallery's current folder ('' = library root). */
  function galleryFolder() {
    const f = typeof currentFolder === 'string' ? currentFolder : '';
    return f.replace(/^\/+|\/+$/g, '');
  }
  /** @brief Every folder path the gallery knows (folders with files and the ones above them). */
  function knownFolders() {
    const out = new Set(['']);
    for (const f of (typeof allFolders !== 'undefined' && allFolders) || []) {
      const p = String(f.path || f || '').replace(/^\/+|\/+$/g, '');
      const parts = p ? p.split('/') : [];
      for (let i = 1; i <= parts.length; i++) out.add(parts.slice(0, i).join('/'));
    }
    return [...out].sort();
  }
  /** @brief The tab's onShow: the open file, or with none open the gallery's folder. */
  async function load(fn) {
    const pane = document.getElementById('acl_pane');
    if (!pane) return;
    if (pendingFolder !== null) { target = { path: pendingFolder, kind: 'dir' }; pendingFolder = null; }
    else if (fn) target = { path: fn, kind: 'file' };
    else target = { path: galleryFolder(), kind: 'dir' };
    await refresh();
  }
  /** @brief Open the Owner tab on a folder (default: the gallery's current one). */
  function openFolder(path) {
    if (dirty && !confirm(T('discard_confirm'))) return;
    pendingFolder = String(path == null ? galleryFolder() : path).replace(/^\/+|\/+$/g, '');
    if (window.setControlsTab) window.setControlsTab('owner');
    if (pendingFolder !== null) load(null);        // the tab was already loaded: no onShow
  }
  async function refresh() {
    const pane = document.getElementById('acl_pane');
    if (!pane || !target) return;
    await principals();
    const d = await j('/api/acl?path=' + encodeURIComponent(target.path) + '&kind=' + target.kind);
    if (!d.success) { pane.innerHTML = '<div class="text-gray-500">' + esc(d.error || T('not_available')) + '</div>'; return; }
    data = d;
    // a comic / folder-as-item opens with its folder as "file"
    if (d.is_dir) target.kind = 'dir';
    draft = d.entries.map(e => ({ type: e.type, who: e.who, mask: e.mask, flags: e.flags }));
    draftProtected = d.protected;
    dirty = false; openAdv = new Set();
    render();
  }

  // -- rendering --------------------------------------------------------------------
  function render() {
    const pane = document.getElementById('acl_pane');
    const d = data, isDir = d.is_dir, edit = mayEdit(d.can);
    const fileName = target.kind === 'file' ? target.path : null;
    const opts = [];
    if (window.currentFile && !(d.is_dir && target.path === window.currentFile))
      opts.push(`<option value="file:${esc(window.currentFile)}" ${target.kind === 'file' ? 'selected' : ''}>${esc(T('this_file'))}</option>`);
    // the open file's folders, then the folder being edited and the ones above it
    const anc = [...new Set([...(window.currentFile ? ancestorsOf(window.currentFile) : []),
      ...(target.kind === 'dir' ? [target.path, ...(target.path ? ancestorsOf(target.path) : [])] : [])])];
    for (const p of anc)
      opts.push(`<option value="dir:${esc(p)}" ${target.kind === 'dir' && target.path === p ? 'selected' : ''}>` +
        `${esc(T('folder_option', { path: p || T('library_root') }))}</option>`);
    const own = d.owner;
    const ownerHtml = own
      ? `<span class="flex items-center gap-1"><img class="cim-avatar" alt="" src="${esc(own.picture_url || '')}">${esc(own.display_name || own.username)}</span>
         <span class="text-gray-500">${esc(T(d.owner_source === 'upload' ? 'uploaded_it' : 'owns_folder'))}</span>`
      : `<span class="text-gray-500">${esc(T('nobody_owner'))}</span>`;
    const me = (window.CIMAuth && window.CIMAuth.user) || {};
    const canTake = d.can.write_owner && canWrite('acl.manage') && (!own || own.id !== me.id);
    const canGive = canWrite('acl.manage') && (d.can.admin || (own && own.id === me.id && d.can.write_acl));
    pane.innerHTML = `
      <div class="flex items-center gap-2">
        <select id="acl_target" class="bg-gray-700 rounded px-1 py-1 flex-1 min-w-0">${opts.join('')}</select>
      </div>
      <div class="flex items-center gap-1">
        <input id="acl_folder_pick" list="acl_folder_list" placeholder="${esc(T('folder_pick_ph'))}"
          class="bg-gray-700 rounded px-1 py-0.5 flex-1 min-w-0">
        <datalist id="acl_folder_list">${knownFolders().filter(Boolean).map(p => `<option value="${esc(p)}">`).join('')}</datalist>
        <button id="acl_folder_go" class="acl-btn" title="${esc(T('folder_pick_tip'))}">${esc(T('folder_pick_go'))}</button>
      </div>
      <div class="acl-box">
        <div class="flex items-center gap-2 flex-wrap"><b>${esc(T('owner'))}</b> ${ownerHtml}</div>
        <div class="flex gap-2 mt-1">
          ${canTake ? `<button id="acl_take" class="acl-btn">${esc(T('take_ownership'))}</button>` : ''}
          ${canGive ? `<button id="acl_give" class="acl-btn">${esc(T('change_owner'))}</button>` : ''}
        </div>
        <div class="text-gray-400 mt-1">${esc(T('your_access', { access: d.mine_preset ? PRESET_LABEL[d.mine_preset] : rightsText(maskOf(d.mine), isDir) }))}</div>
      </div>
      <div class="acl-box">
        <div class="flex items-center justify-between"><b>${esc(T('permissions'))}</b>
          <span id="acl_dirty" class="text-amber-400 ${dirty ? '' : 'hidden'}">${esc(T('unsaved'))}</span></div>
        <label class="flex items-center gap-2 mt-1 ${target.path === '' ? 'hidden' : ''}">
          <input type="checkbox" id="acl_inherit" ${draftProtected ? '' : 'checked'} ${edit ? '' : 'disabled'}>
          ${esc(T('inherit'))}</label>
        <table class="acl-table mt-1"><tbody id="acl_rows"></tbody></table>
        ${edit ? `<div class="flex gap-1 mt-1"><select id="acl_add_who" class="bg-gray-700 rounded px-1 py-0.5 flex-1 min-w-0">${principalOptions()}</select>
          <select id="acl_add_type" class="bg-gray-700 rounded px-1 py-0.5"><option value="allow">${esc(T('type.allow'))}</option><option value="deny">${esc(T('type.deny'))}</option><option value="audit">${esc(T('type.audit'))}</option></select>
          <button id="acl_add" class="acl-btn">${esc(_t('common.add'))}</button></div>` : ''}
        ${edit ? `<div class="flex gap-2 mt-2"><button id="acl_save" class="acl-btn acl-primary" ${dirty ? '' : 'disabled'}>${esc(_t('common.save'))}</button>
          <button id="acl_revert" class="acl-btn" ${dirty ? '' : 'disabled'}>${esc(T('revert'))}</button></div>` : `<div class="text-gray-500 mt-1">${esc(T('read_only'))}</div>`}
      </div>
      <div class="acl-box">
        <b>${esc(T('inherited'))}</b> ${draftProtected ? `<span class="text-gray-500">${esc(T('inherited_off'))}</span>` : ''}
        <div id="acl_inherited" class="mt-1 flex flex-col gap-0.5"></div>
      </div>
      ${fileName ? `<div class="acl-box"><b>${esc(T('public_link'))}</b>
        <div class="mt-1">${esc(T(d.public_link.allowed ? 'public_link_yes' : 'public_link_no'))}</div>
        ${d.public_link.allowed && d.public_link.links_module && canWrite('shared_links') ? `<button id="acl_mklink" class="acl-btn mt-1">${esc(T('create_link'))}</button><div id="acl_link" class="mt-1 break-all"></div>` : ''}
      </div>` : ''}
      <div class="acl-box" id="acl_disk_box"><b>${esc(T('on_disk'))}</b> <span id="acl_disk" class="text-gray-400">${esc(T('checking'))}</span></div>
      <div class="acl-box"><b>${esc(T('effective'))}</b>
        <div class="flex gap-1 mt-1"><select id="acl_eff_who" class="bg-gray-700 rounded px-1 py-0.5 flex-1 min-w-0">
          <option value="">${esc(T('check_account'))}</option><option value="anonymous">${esc(T('everyone_public'))}</option>
          ${meta.users.map(u => `<option value="${u.id}">${esc(u.display_name || u.username)}</option>`).join('')}</select></div>
        <div id="acl_eff" class="mt-1 text-gray-300"></div>
      </div>
      <div class="acl-box"><div class="flex items-center justify-between"><b>${esc(T('audit_log'))}</b>
        <span class="flex gap-2"><button id="acl_log_btn" class="acl-btn">${esc(T('show'))}</button>
        <a class="acl-btn" href="/api/acl/audit?format=csv&path=${encodeURIComponent(target.path)}">CSV</a></span></div>
        <div id="acl_log" class="mt-1"></div></div>`;
    renderRows(); renderInherited(); renderDisk();
    const $ = id => pane.querySelector('#' + id);
    $('acl_target').onchange = e => {
      if (dirty && !confirm(T('discard_confirm'))) { e.target.value = target.kind + ':' + target.path; return; }
      const v = e.target.value, i = v.indexOf(':');
      target = { kind: v.slice(0, i), path: v.slice(i + 1) }; refresh();
    };
    const pick = () => {
      const v = $('acl_folder_pick').value.trim().replace(/^\/+|\/+$/g, '');
      if (!v && !$('acl_folder_pick').value) return;
      if (dirty && !confirm(T('discard_confirm'))) return;
      target = { kind: 'dir', path: v }; refresh();
    };
    $('acl_folder_go').onclick = pick;
    $('acl_folder_pick').onkeydown = e => { if (e.key === 'Enter') pick(); };
    if ($('acl_take')) $('acl_take').onclick = () => setOwner(me.id);
    if ($('acl_give')) $('acl_give').onclick = giveDialog;
    if ($('acl_inherit')) $('acl_inherit').onchange = e => toggleInherit(!e.target.checked);
    if ($('acl_add')) $('acl_add').onclick = () => {
      const who = $('acl_add_who').value, type = $('acl_add_type').value;
      if (!who) return;
      draft.push({ type, who, mask: presetMask(type === 'audit' ? 'modify' : 'read'),
        flags: (isDir ? 3 : 0) | (type === 'audit' ? 0x30 : 0) });
      markDirty(); renderRows();
    };
    if ($('acl_save')) $('acl_save').onclick = save;
    if ($('acl_revert')) $('acl_revert').onclick = refresh;
    if ($('acl_mklink')) $('acl_mklink').onclick = makeLink;
    $('acl_eff_who').onchange = effective;
    $('acl_log_btn').onclick = showLog;
  }
  function maskOf(rights) { return meta.rights.filter(r => rights.includes(r.name)).reduce((m, r) => m | r.bit, 0); }
  function ancestorsOf(p) {
    const parts = p.split('/'); const out = [];
    for (let i = parts.length - 1; i >= 1; i--) out.push(parts.slice(0, i).join('/'));
    out.push(''); return out;
  }
  function principalOptions() {
    return `<option value="">${esc(T('add_entry_for'))}</option>` +
      meta.special.map(s => `<option value="${s.who}">${esc(s.label)}</option>`).join('') +
      (meta.groups.length ? `<optgroup label="${esc(T('groups'))}">` + meta.groups.map(g => `<option value="group:${g.id}">${esc(g.name)}</option>`).join('') + '</optgroup>' : '') +
      `<optgroup label="${esc(T('users'))}">` + meta.users.map(u => `<option value="user:${u.id}">${esc(u.display_name || u.username)}</option>`).join('') + '</optgroup>';
  }
  function markDirty() {
    dirty = true;
    const pane = document.getElementById('acl_pane');
    pane.querySelector('#acl_dirty')?.classList.remove('hidden');
    ['acl_save', 'acl_revert'].forEach(id => { const b = pane.querySelector('#' + id); if (b) b.disabled = false; });
  }

  function renderRows() {
    const tb = document.getElementById('acl_rows');
    if (!tb) return;
    const isDir = data.is_dir, edit = mayEdit(data.can);
    if (!draft.length) { tb.innerHTML = '<tr><td class="text-gray-500 py-1">' +
      esc(T(draftProtected ? 'no_entries_protected' : 'no_entries_inherited')) + '</td></tr>'; return; }
    tb.innerHTML = '';
    draft.forEach((e, i) => {
      const tr = document.createElement('tr');
      const preset = Object.keys(PRESET_LABEL).find(k => presetMask(k) === e.mask) || 'custom';
      const at = Object.keys(APPLIES_LABEL).find(k => ({ this_subfolders_files: 3, this_only: 0, this_subfolders: 2,
        this_files: 1, subfolders_files: 11, subfolders: 10, files: 9 })[k] === (e.flags & 11)) || 'this_only';
      const dis = edit ? '' : 'disabled';
      tr.innerHTML = `<td class="py-1 pr-1">
          <div class="flex items-center gap-1 flex-wrap">
            <select data-k="type" ${dis} class="bg-gray-700 rounded px-1">${['allow', 'deny', 'audit'].map(t =>
              `<option value="${t}" ${t === e.type ? 'selected' : ''}>${esc(T('type.' + t))}</option>`).join('')}</select>
            <span class="font-semibold">${esc(principalLabel(e.who))}</span>
            ${edit ? `<button data-k="del" class="ml-auto text-red-400 hover:text-red-300" title="${esc(T('remove_entry'))}">&times;</button>` : ''}
          </div>
          <div class="flex items-center gap-1 flex-wrap mt-0.5">
            <select data-k="preset" ${dis} class="bg-gray-700 rounded px-1">${Object.keys(PRESET_LABEL).map(k =>
              `<option value="${k}" ${k === preset ? 'selected' : ''}>${esc(PRESET_LABEL[k])}</option>`).join('')}
              <option value="custom" ${preset === 'custom' ? 'selected' : ''}>${esc(T('custom'))}</option></select>
            ${isDir ? `<select data-k="applies" ${dis} class="bg-gray-700 rounded px-1">${Object.keys(APPLIES_LABEL).map(k =>
              `<option value="${k}" ${k === at ? 'selected' : ''}>${esc(APPLIES_LABEL[k])}</option>`).join('')}</select>
              <label class="flex items-center gap-1" title="${esc(T('children_only_title'))}"><input type="checkbox" data-k="nop" ${dis} ${e.flags & 4 ? 'checked' : ''}>${esc(T('children_only'))}</label>` : ''}
            ${e.type === 'audit' ? `<label class="flex items-center gap-1"><input type="checkbox" data-k="succ" ${dis} ${e.flags & 0x10 ? 'checked' : ''}>${esc(T('success'))}</label>
              <label class="flex items-center gap-1"><input type="checkbox" data-k="fail" ${dis} ${e.flags & 0x20 ? 'checked' : ''}>${esc(T('failure'))}</label>` : ''}
            <button data-k="adv" class="text-blue-400 hover:text-blue-300">${esc(T(openAdv.has(i) ? 'less' : 'advanced'))}</button>
          </div>
          <div data-k="advbox" class="${openAdv.has(i) ? '' : 'hidden'} acl-adv mt-0.5">${meta.rights.filter(r => isDir || r.name !== 'delete_child').map(r =>
            `<label class="flex items-center gap-1"><input type="checkbox" data-bit="${r.bit}" ${dis} ${e.mask & r.bit ? 'checked' : ''}>${esc(isDir ? r.dir : r.file)}</label>`).join('')}</div>
        </td>`;
      const q = k => tr.querySelector(`[data-k="${k}"]`);
      q('type').onchange = ev => { e.type = ev.target.value; e.flags = (e.flags & ~0x30) | (e.type === 'audit' ? 0x30 : 0); markDirty(); renderRows(); };
      q('preset').onchange = ev => { if (ev.target.value !== 'custom') e.mask = presetMask(ev.target.value); else openAdv.add(i); markDirty(); renderRows(); };
      if (q('applies')) q('applies').onchange = ev => {
        const v = { this_subfolders_files: 3, this_only: 0, this_subfolders: 2, this_files: 1, subfolders_files: 11, subfolders: 10, files: 9 }[ev.target.value];
        e.flags = (e.flags & ~11) | v; markDirty();
      };
      if (q('nop')) q('nop').onchange = ev => { e.flags = ev.target.checked ? e.flags | 4 : e.flags & ~4; markDirty(); };
      if (q('succ')) q('succ').onchange = ev => { e.flags = ev.target.checked ? e.flags | 0x10 : e.flags & ~0x10; markDirty(); };
      if (q('fail')) q('fail').onchange = ev => { e.flags = ev.target.checked ? e.flags | 0x20 : e.flags & ~0x20; markDirty(); };
      if (q('del')) q('del').onclick = () => { draft.splice(i, 1); openAdv = new Set(); markDirty(); renderRows(); };
      q('adv').onclick = () => { openAdv.has(i) ? openAdv.delete(i) : openAdv.add(i); renderRows(); };
      tr.querySelectorAll('[data-bit]').forEach(cb => cb.onchange = () => {
        const b = +cb.dataset.bit; e.mask = cb.checked ? e.mask | b : e.mask & ~b; markDirty();
        const p = tr.querySelector('[data-k="preset"]');
        p.value = Object.keys(PRESET_LABEL).find(k => presetMask(k) === e.mask) || 'custom';
      });
      tb.appendChild(tr);
    });
  }

  function renderInherited() {
    const box = document.getElementById('acl_inherited');
    if (!box) return;
    if (draftProtected || !data.inherited.length) { box.innerHTML = `<div class="text-gray-500">${esc(T('none'))}</div>`; return; }
    box.innerHTML = data.inherited.map(e =>
      `<div class="acl-inh"><span class="${e.type === 'deny' ? 'text-red-400' : e.type === 'audit' ? 'text-amber-400' : 'text-green-400'}">${esc(e.type)}</span>
        <b>${esc(e.principal ? e.principal.label : principalLabel(e.who))}</b> ${esc(rightsText(e.mask, data.is_dir))}
        <span class="text-gray-500">${esc(T('from', { source: e.source == null ? T('library_defaults') : (e.source || T('library_root')) }))}</span></div>`).join('');
  }

  /** @brief The "On disk" box: host ACL status of the object, push / import buttons. */
  async function renderDisk(prefetched) {
    const box = document.getElementById('acl_disk_box');
    if (!box) return;
    const d = prefetched || await j('/api/acl/disk?path=' + encodeURIComponent(target.path) + '&kind=' + target.kind);
    const out = box.querySelector('#acl_disk');
    if (!d.success) { out.textContent = d.error || T('not_available'); return; }
    const st = d.status;
    if (!st.active) {
      out.textContent = T('not_enforced', { reason: st.reason || T('off_lc') });
      if (!st.ldap) box.classList.add('hidden');
      return;
    }
    const edit = data && mayEdit(data.can);
    const state = d.in_sync === null ? esc(T('could_not_read', { error: d.error || '' }))
      : d.in_sync ? '<span class="text-green-400">' + esc(T('matches', { backend: st.backend })) + '</span>'
      : '<span class="text-amber-400">' + esc(T('differs')) + '</span>';
    out.innerHTML = state +
      (d.in_sync === false && d.disk ? '<div class="text-gray-400 mt-0.5">' + esc(T('disk_prefix')) + (d.disk.protected ? esc(T('disk_not_inheriting')) : '') +
        (d.disk.entries.map(e => esc(e.type + ' ' + e.principal.label + ' ' + rightsText(e.mask, data.is_dir))).join('; ') || esc(T('no_own_entries'))) + '</div>' : '') +
      (d.unmapped && d.unmapped.length ? '<div class="text-amber-400 mt-0.5">' + esc(T('unmapped', { list: d.unmapped.join(', ') })) + '</div>' : '') +
      (d.app_only && d.app_only.length ? '<div class="text-amber-400 mt-0.5">' + esc(T('app_only', { list: d.app_only.join(', ') })) + '</div>' : '') +
      (edit ? `<div class="flex gap-2 mt-1"><button id="acl_disk_push" class="acl-btn" title="${esc(T('disk_push_title'))}">${esc(T('disk_push'))}</button>` +
        `<button id="acl_disk_import" class="acl-btn" title="${esc(T('disk_import_title'))}">${esc(T('disk_import'))}</button></div>` : '');
    const pb = out.querySelector('#acl_disk_push'), ib = out.querySelector('#acl_disk_import');
    if (pb) pb.onclick = async () => {
      const r = await j('/api/acl/disk/push', { path: target.path, kind: target.kind });
      if (!r.success) { alert(r.error || T('disk_push_failed')); return; }
      if (r.warnings && r.warnings.length) alert(T('written_warnings', { list: r.warnings.join('\n') }));
      renderDisk(r);
    };
    if (ib) ib.onclick = async () => {
      if (dirty && !confirm(T('disk_import_confirm'))) return;
      const r = await j('/api/acl/disk/import', { path: target.path, kind: target.kind });
      if (!r.success) { alert(r.error || T('disk_import_failed')); return; }
      data = r; draft = r.entries.map(e => ({ type: e.type, who: e.who, mask: e.mask, flags: e.flags }));
      draftProtected = r.protected; dirty = false; render();
    };
  }

  // -- actions ------------------------------------------------------------------------
  function toggleInherit(protect) {
    if (protect) {
      const copy = confirm(T('stop_inherit_confirm'));
      draftProtected = true;
      data._copy = copy;
    } else { draftProtected = false; data._copy = false; }
    markDirty(); renderRows(); renderInherited();
  }
  async function save() {
    const d = await j('/api/acl/set', { path: target.path, kind: target.kind, protected: draftProtected,
      entries: draft, copy_inherited: !!data._copy });
    if (!d.success) { alert(d.error || T('save_failed')); return; }
    if (window.showToast) showToast(T('saved_perms'));
    data = d; draft = d.entries.map(e => ({ type: e.type, who: e.who, mask: e.mask, flags: e.flags }));
    draftProtected = d.protected; dirty = false; render();
  }
  async function setOwner(uid) {
    const d = await j('/api/acl/owner', { path: target.path, kind: target.kind, user_id: uid });
    if (!d.success) { alert(d.error || T('owner_failed')); return; }
    data = d; render();
  }
  function giveDialog() {
    const names = meta.users.map(u => u.username).join(', ');
    const name = prompt(T('give_prompt', { names }));
    if (!name) return;
    const u = meta.users.find(x => x.username.toLowerCase() === name.trim().toLowerCase());
    if (!u) { alert(T('no_such_account')); return; }
    setOwner(u.id);
  }
  async function makeLink() {
    const d = await j('/api/shared_links/create', { kind: 'files', files: [target.path] });
    const out = document.getElementById('acl_link');
    if (!d.success) { out.textContent = d.error || T('link_failed'); return; }
    out.innerHTML = `<a class="text-blue-400" href="${esc(d.link.url)}" target="_blank" rel="noopener">${esc(d.link.url)}</a>`;
    try { navigator.clipboard.writeText(d.link.url); } catch (e) {}
  }
  async function effective(ev) {
    const v = ev.target.value, out = document.getElementById('acl_eff');
    if (!v) { out.textContent = ''; return; }
    const d = await j('/api/acl/effective?path=' + encodeURIComponent(target.path) + '&kind=' + target.kind + '&user_id=' + v);
    if (!d.success) { out.textContent = d.error || T('check_failed'); return; }
    const r = d.admin ? T('full_admin') : (d.preset ? PRESET_LABEL[d.preset] : rightsText(maskOf(d.rights), data.is_dir));
    out.innerHTML = `<b>${esc(d.label)}</b>: ${esc(r)}` + (d.because.length ? '<div class="text-gray-500 mt-0.5">' +
      d.because.map(e => `${esc(e.type)} ${esc(e.principal.label)} (${esc(e.source == null ? T('library_defaults') : (e.source || T('root')))})`).join('; ') + '</div>' : '');
  }
  async function showLog() {
    const out = document.getElementById('acl_log');
    const d = await j('/api/acl/audit?limit=50&path=' + encodeURIComponent(target.path));
    if (!d.success) { out.textContent = d.error || T('not_available'); return; }
    out.innerHTML = logTable(d.entries) || `<div class="text-gray-500">${esc(T('nothing_logged_yet'))}</div>`;
  }
  function logTable(rows) {
    if (!rows.length) return '';
    return '<table class="acl-log">' + rows.map(r => `<tr class="${r.ok ? '' : 'text-red-300'}">
      <td>${esc(new Date(r.ts * 1000).toLocaleString())}</td><td>${esc(r.username || '')}</td>
      <td>${esc(r.action)}</td><td class="break-all">${esc(r.path || '')}</td><td class="break-all text-gray-400">${esc(r.detail || '')}</td></tr>`).join('') + '</table>';
  }

  // -- Settings -> Permissions & audit (admin) ------------------------------------------
  async function renderAdmin() {
    const pane = document.getElementById('settings_pane_module_permissions');
    if (!pane) return;
    await principals();
    const cfg = await j('/api/acl/config');
    pane.innerHTML = `
      <div class="text-sm font-bold mb-1">${esc(T('permissions'))}</div>
      <p class="text-[11px] text-gray-500 mb-2">${T('admin_intro', { feature: '<code>acl.manage</code>' })}</p>
      <div id="acl_objects" class="text-xs mb-3"></div>
      <div class="text-sm font-bold mb-1">${esc(T('enforce_heading'))}</div>
      <div id="acl_fs" class="text-xs mb-3"></div>
      <div class="text-sm font-bold mb-1">${esc(T('audit_log'))}</div>
      <div class="flex gap-2 flex-wrap items-center text-xs mb-2">
        <input id="acl_f_user" placeholder="${esc(T('f_user'))}" class="bg-gray-700 rounded px-2 py-1 w-24">
        <input id="acl_f_action" placeholder="${esc(T('f_action'))}" class="bg-gray-700 rounded px-2 py-1 w-40">
        <input id="acl_f_q" placeholder="${esc(T('f_q'))}" class="bg-gray-700 rounded px-2 py-1 flex-1 min-w-[120px]">
        <label class="flex items-center gap-1"><input type="checkbox" id="acl_f_failed">${esc(T('refused_only'))}</label>
        <button id="acl_f_go" class="acl-btn">${esc(T('search'))}</button><a id="acl_f_csv" class="acl-btn" href="#">CSV</a>
      </div>
      <div id="acl_admin_log" class="text-xs"></div>
      <div class="flex items-center gap-2 text-xs mt-3">${esc(T('keep_for'))}
        <input id="acl_days" type="number" min="0" value="${esc(cfg.audit_days)}" class="bg-gray-700 rounded px-2 py-1 w-20"> ${esc(T('days_forever'))}
        <button id="acl_days_save" class="acl-btn">${esc(_t('common.save'))}</button></div>`;
    const objs = await j('/api/acl/objects');
    const ob = pane.querySelector('#acl_objects');
    ob.innerHTML = objs.success && objs.objects.length
      ? `<div class="text-gray-400 mb-1">${esc(T('items_own'))}</div>` + objs.objects.map(o =>
        `<div class="acl-inh"><b>${o.is_dir ? '📁' : '📄'} ${esc(o.path || T('library_root'))}</b>${o.protected ? ` <span class="text-amber-400">${esc(T('not_inheriting'))}</span>` : ''}
          <span class="text-gray-400">${esc(o.entries.map(e => e.type + ' ' + e.principal.label + ': ' + rightsText(e.mask, o.is_dir)).join('; ') || T('no_entries'))}</span></div>`).join('')
      : `<div class="text-gray-500">${esc(T('no_objects'))}</div>`;
    renderFs(pane.querySelector('#acl_fs'));
    let offset = 0;
    const qs = () => {
      const p = new URLSearchParams();
      const v = id => pane.querySelector('#' + id).value.trim();
      if (v('acl_f_user')) p.set('user', v('acl_f_user'));
      if (v('acl_f_action')) p.set('action', v('acl_f_action'));
      if (v('acl_f_q')) p.set('q', v('acl_f_q'));
      if (pane.querySelector('#acl_f_failed').checked) p.set('failed', '1');
      return p;
    };
    const go = async () => {
      const p = qs(); p.set('limit', 100); p.set('offset', offset);
      const d = await j('/api/acl/audit?' + p);
      const box = pane.querySelector('#acl_admin_log');
      if (!d.success) { box.textContent = d.error || T('not_available'); return; }
      box.innerHTML = (logTable(d.entries) || `<div class="text-gray-500">${esc(T('nothing_logged'))}</div>`) +
        `<div class="flex gap-2 items-center mt-1 text-gray-400">${esc(_tn('ownership.ui.acl.entries', d.total))}
          ${offset ? `<button id="acl_prev" class="acl-btn">${esc(T('newer'))}</button>` : ''}
          ${offset + 100 < d.total ? `<button id="acl_next" class="acl-btn">${esc(T('older'))}</button>` : ''}</div>`;
      const pv = box.querySelector('#acl_prev'), nx = box.querySelector('#acl_next');
      if (pv) pv.onclick = () => { offset = Math.max(0, offset - 100); go(); };
      if (nx) nx.onclick = () => { offset += 100; go(); };
      const c = qs(); c.set('format', 'csv'); pane.querySelector('#acl_f_csv').href = '/api/acl/audit?' + c;
    };
    pane.querySelector('#acl_f_go').onclick = () => { offset = 0; go(); };
    pane.querySelector('#acl_days_save').onclick = async () => {
      const d = await j('/api/acl/config', { audit_days: +pane.querySelector('#acl_days').value });
      if (!d.success) alert(d.error || T('save_failed_short')); else if (window.showToast) showToast(_t('common.saved'));
    };
    go();
  }

  /** @brief Settings -> Permissions & audit: the host-ACL block (status, settings, jobs). */
  async function renderFs(box) {
    const d = await j('/api/acl/disk/config');
    if (!d.success) { box.textContent = d.error || T('not_available'); return; }
    const st = d.status, c = d.config;
    const job = st.job || {};
    box.innerHTML = `
      <p class="text-[11px] text-gray-500 mb-1">${esc(T('fs_intro'))}</p>
      <div class="mb-1">${esc(T('status'))} ${st.active ? '<span class="text-green-400">' + esc(T('fs_on', { backend: st.backend, domain: st.domain || '-' })) + '</span>'
        : '<span class="text-amber-400">' + esc(T('off_lc')) + '</span> - ' + esc(st.reason || '')}</div>
      <div class="grid gap-1" style="grid-template-columns:auto 1fr">
        <label>${esc(T('enforce'))}</label><select id="fs_mode" class="bg-gray-700 rounded px-1 py-0.5">
          <option value="auto" ${c.mode === 'auto' ? 'selected' : ''}>${esc(T('when_ldap'))}</option>
          <option value="off" ${c.mode === 'off' ? 'selected' : ''}>${esc(T('off'))}</option></select>
        <label>${esc(T('backend'))}</label><select id="fs_backend" class="bg-gray-700 rounded px-1 py-0.5">
          ${['auto', 'windows', 'nfs4'].map(v => `<option value="${v}" ${c.backend === v ? 'selected' : ''}>${esc(T('backend_' + v))}</option>`).join('')}</select>
        <label>${esc(T('domain'))}</label><input id="fs_domain" value="${esc(c.domain || '')}" placeholder="${esc(T('domain_ph'))}" class="bg-gray-700 rounded px-2 py-0.5">
        <label>${esc(T('everyone_disk'))}</label><input id="fs_everyone" value="${esc(c.everyone || '')}" placeholder="${esc(T('everyone_ph'))}" class="bg-gray-700 rounded px-2 py-0.5">
        <label>${esc(T('server_account'))}</label><input id="fs_service" value="${esc(c.service || '')}" placeholder="${esc(T('server_account_ph'))}" class="bg-gray-700 rounded px-2 py-0.5">
        <label>${esc(T('import_on_sync'))}</label><input type="checkbox" id="fs_sync" ${c.import_on_sync ? 'checked' : ''}>
      </div>
      <div class="flex gap-2 mt-2 flex-wrap items-center">
        <button id="fs_save" class="acl-btn acl-primary">${esc(_t('common.save'))}</button>
        <button id="fs_push" class="acl-btn" ${st.active ? '' : 'disabled'}>${esc(T('fs_push'))}</button>
        <button id="fs_import" class="acl-btn" ${st.active ? '' : 'disabled'}>${esc(T('fs_import'))}</button>
        <label class="flex items-center gap-1"><input type="checkbox" id="fs_files">${esc(T('and_files'))}</label>
      </div>
      <div class="mt-1 text-gray-400">${job.kind ? esc(T('job_last', { kind: job.kind }) + (job.running ? T('job_running') : '') + _tn('ownership.ui.acl.job_objects', job.done || 0)) +
        `${job.changed ? esc(T('job_changed', { n: job.changed })) : ''}${(job.errors || []).length ? esc(T('job_errors', { n: job.errors.length })) : ''}` +
        `${(job.warnings || []).length ? esc(T('job_warnings', { n: job.warnings.length })) : ''}` : ''}</div>
      ${(job.errors || []).concat(job.warnings || []).length ? '<div class="text-amber-400 break-all max-h-32 overflow-y-auto">' +
        (job.errors || []).concat(job.warnings || []).slice(-30).map(esc).join('<br>') + '</div>' : ''}`;
    const $ = id => box.querySelector('#' + id);
    $('fs_save').onclick = async () => {
      const r = await j('/api/acl/disk/config', { mode: $('fs_mode').value, backend: $('fs_backend').value,
        domain: $('fs_domain').value, everyone: $('fs_everyone').value, service: $('fs_service').value,
        import_on_sync: $('fs_sync').checked });
      if (!r.success) alert(r.error || T('save_failed_short'));
      renderFs(box);
    };
    const run = async (url, body) => {
      const r = await j(url, body);
      if (!r.success) { alert(r.error || _t('errors.failed')); return; }
      const poll = async () => { await renderFs(box); const s = await j('/api/acl/disk/config');
        if (s.success && s.status.job && s.status.job.running) setTimeout(poll, 1500); };
      setTimeout(poll, 500);
    };
    $('fs_push').onclick = () => { if (confirm(T('fs_push_confirm'))) run('/api/acl/disk/push', {}); };
    $('fs_import').onclick = () => run('/api/acl/disk/import', { files: $('fs_files').checked });
  }

  document.addEventListener('module-settings-tab', ev => { if (ev.detail === 'permissions') renderAdmin(); });
  function reg() {
    if (!window.registerControlsTab) { setTimeout(reg, 100); return; }
    registerControlsTab({ id: 'owner', onShow: load, noFile: true });
    // gallery "More" popover: this folder's owner and permissions
    if (window.registerControlButton)
      registerControlButton('gallery_tools', { label: T('folder_permissions'), onclick: 'CIMAcl.openFolder()',
                                               variant: 'secondary', feature: 'acl.manage', title: T('folder_permissions_tip') });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', reg); else reg();
  window.CIMAcl = { load, refresh, openFolder };
})();
