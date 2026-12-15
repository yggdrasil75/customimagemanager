/* ownership.js - front-end of the ownership & sharing module.
 *
 * Touch points, all additive (album privacy is declared in module.py: the badge and
 * the Share dialog in the albums module's Albums tab):
 *   - upload box: a Public / Private / Personal selector next to the folder field,
 *     posted as the `scope` form field;
 *   - Settings -> Account & sharing (the module's settings tab): your profile
 *     picture and password at the top, then partner sharing of your whole
 *     personal library, and who shared theirs with you;
 *   - avatars: in the header user badge (core's #cim-user-badge, decorated
 *     here), next to names in sharing rows, and in Settings -> Users where a
 *     "password" button (admin reset) is added to every local account row. */
(function () {
  "use strict";
  const esc = s => (window.escapeHtml ? escapeHtml(s) : String(s));
  const T = (k, p) => _t('ownership.ui.' + k, p);

  // -- avatars -------------------------------------------------------------
  /** @brief The picture URL of a user id, cache-busted with `v` (an mtime or Date.now()). */
  function avatarUrl(id, v) { return '/api/profile/picture/' + id + '.jpg?v=' + (v || 0); }

  /** @brief An <img class="cim-avatar"> for a user row ({id|user_id, picture_url, username}). */
  function avatarImg(u, cls) {
    const img = document.createElement('img');
    img.className = 'cim-avatar' + (cls ? ' ' + cls : '');
    img.src = u.picture_url || avatarUrl(u.user_id != null ? u.user_id : u.id);
    img.alt = ''; img.title = u.display_name || u.username || '';
    img.loading = 'lazy';
    return img;
  }

  /** @brief Point every avatar of a user at a fresh URL after an upload / removal. */
  function refreshAvatars(id, url) {
    const fresh = url ? url.replace(/v=\d+/, 'v=' + Date.now()) : avatarUrl(id, Date.now());
    document.querySelectorAll('img.cim-avatar[data-uid="' + id + '"]').forEach(i => { i.src = fresh; });
  }

  /** @brief Prepend the signed-in user's avatar to the core's header badge once it exists. */
  function decorateBadge() {
    const auth = window.CIMAuth;
    if (!auth) return;
    let tries = 0;
    const tick = () => {
      const b = document.getElementById('cim-user-badge');
      const u = auth.user;
      if (b && u && u.id) {
        if (!b.querySelector('img.cim-avatar')) {
          const img = avatarImg(u);
          img.dataset.uid = u.id;
          b.prepend(img);
        }
        return;
      }
      if (++tries < 100) setTimeout(tick, 100);
    };
    (auth.ready || Promise.resolve()).then(tick, tick);
  }

  // -- upload scope --------------------------------------------------------
  /** @brief Add the Public / Private / Personal selector next to the upload folder field.
   *  The choices and the default come from /api/acl/me (the account's "Uploads default
   *  to" setting; personal only for accounts that may keep a personal folder). */
  const SCOPE_LABEL = { public: () => T('scope.public'), private: () => T('scope.private'),
                        personal: () => T('scope.personal') };
  let _scopes = null;
  function addScopeSelects() {
    if (_scopes === null) {
      _scopes = ['public', 'private'];
      fetch('/api/acl/me').then(r => r.json()).then(d => {
        if (d && d.success && d.scopes) { _scopes = d.scopes; document.querySelectorAll('.upload-scope').forEach(fillScope); }
      }).catch(() => {});
    }
    document.querySelectorAll('#upload_folder, [id="upload_folder"]').forEach(inp => {
      if (inp.nextElementSibling && inp.nextElementSibling.classList.contains('upload-scope')) return;
      const sel = document.createElement('select');
      sel.className = 'upload-scope bg-gray-700 text-xs px-1 py-1 rounded border border-gray-600';
      sel.title = T('scope.title');
      fillScope(sel);
      inp.insertAdjacentElement('afterend', sel);
    });
    // The core uploader posts FormData; add the scope to every /api/upload post.
    if (!window._ownershipFetchPatched) {
      window._ownershipFetchPatched = true;
      const _fetch = window.fetch.bind(window);
      window.fetch = function (input, init) {
        const url = typeof input === 'string' ? input : (input && input.url) || '';
        if (url === '/api/upload' && init && init.body instanceof FormData && !init.body.has('scope')) {
          const sel = document.querySelector('.upload-scope');
          if (sel) init.body.append('scope', sel.value);
        }
        return _fetch(input, init);
      };
    }
  }

  function fillScope(sel) {
    const cur = sel.dataset.touched ? sel.value : null;
    sel.innerHTML = _scopes.map(v => `<option value="${v}">${SCOPE_LABEL[v] ? esc(SCOPE_LABEL[v]()) : v}</option>`).join('');
    if (cur && _scopes.includes(cur)) sel.value = cur;
    sel.onchange = () => { sel.dataset.touched = '1'; };
  }

  // -- Settings -> Account & sharing: profile section --------------------------
  /** @brief Post a profile picture (or its removal) for the signed-in user. */
  async function postPicture(file, remove) {
    const init = { method: 'POST' };
    let url = '/api/profile/picture';
    if (remove) { url += '/delete'; init.body = new FormData(); }
    else { init.body = new FormData(); init.body.append('file', file); }
    const r = await fetch(url, init).then(x => x.json());
    if (!r.success) throw new Error(r.error || T('picture_failed'));
    return r;
  }

  /** @brief Render the Profile block (avatar + upload / remove + password form) into `mount`. */
  function renderProfile(mount, me) {
    const auth = (window.CIMAuth && window.CIMAuth.user) || {};
    const local = me.password_local != null ? me.password_local : auth.source === 'local';
    mount.className = 'cim-profile-section';
    mount.innerHTML =
      `<div class="font-bold text-sm mb-2">${esc(T('profile'))}</div>
       <div class="flex items-center gap-3">
         <img class="cim-avatar cim-avatar-lg" alt="" data-uid="${me.id}" src="${esc(me.picture_url || avatarUrl(me.id))}">
         <div class="flex flex-col gap-1 text-xs">
           <div class="text-gray-300">${esc(me.display_name || me.username)}</div>
           <div class="flex gap-2" data-write-gate="account.profile">
             <button type="button" id="cim_profile_upload" class="text-xs bg-blue-600 hover:bg-blue-500 px-2 py-1 rounded">${esc(T('upload_picture'))}</button>
             <button type="button" id="cim_profile_remove" class="text-xs bg-gray-700 hover:bg-gray-600 px-2 py-1 rounded ${me.has_picture ? '' : 'hidden'}">${esc(_t('common.remove'))}</button>
             <input type="file" id="cim_profile_file" accept="image/png,image/jpeg,image/webp,image/heic,.heic" class="hidden">
           </div>
           <div class="text-[10px] text-gray-500">${esc(T('picture_hint'))}</div>
         </div>
       </div>
       <div id="cim_profile_msg" class="text-[11px] text-gray-400 mt-1 min-h-[14px]"></div>
       <div class="font-bold text-sm mt-3 mb-1">${esc(T('password'))}</div>
       ${local
         ? `<form id="cim_pw_form" class="flex flex-col gap-1 text-xs max-w-xs" autocomplete="off">
              <input type="password" id="cim_pw_old" placeholder="${esc(T('pw_current'))}" autocomplete="current-password" class="bg-gray-700 rounded px-2 py-1">
              <input type="password" id="cim_pw_new" placeholder="${esc(T('pw_new'))}" autocomplete="new-password" class="bg-gray-700 rounded px-2 py-1">
              <input type="password" id="cim_pw_confirm" placeholder="${esc(T('pw_confirm'))}" autocomplete="new-password" class="bg-gray-700 rounded px-2 py-1">
              <div class="flex items-center gap-2">
                <button type="submit" class="text-xs bg-blue-600 hover:bg-blue-500 px-3 py-1 rounded font-bold">${esc(T('pw_change'))}</button>
                <span id="cim_pw_msg" class="text-[11px] text-gray-400"></span>
              </div>
            </form>`
         : `<p class="text-[11px] text-gray-500">${esc(T('pw_ldap'))}</p>`}`;
    const msg = mount.querySelector('#cim_profile_msg');
    const fileInp = mount.querySelector('#cim_profile_file');
    const removeBtn = mount.querySelector('#cim_profile_remove');
    mount.querySelector('#cim_profile_upload').onclick = () => fileInp.click();
    fileInp.onchange = async () => {
      const f = fileInp.files && fileInp.files[0];
      fileInp.value = '';
      if (!f) return;
      msg.textContent = T('uploading');
      try {
        const r = await postPicture(f, false);
        refreshAvatars(me.id, r.url);
        removeBtn.classList.remove('hidden');
        msg.textContent = T('picture_updated');
      } catch (e) { msg.textContent = e.message; }
    };
    removeBtn.onclick = async () => {
      msg.textContent = '';
      try {
        const r = await postPicture(null, true);
        refreshAvatars(me.id, r.url);
        removeBtn.classList.add('hidden');
        msg.textContent = T('picture_removed');
      } catch (e) { msg.textContent = e.message; }
    };
    const form = mount.querySelector('#cim_pw_form');
    if (form) form.onsubmit = async ev => {
      ev.preventDefault();
      const pm = form.querySelector('#cim_pw_msg');
      const oldPw = form.querySelector('#cim_pw_old').value;
      const newPw = form.querySelector('#cim_pw_new').value;
      const confirm = form.querySelector('#cim_pw_confirm').value;
      if (!newPw) { pm.textContent = T('pw_enter'); return; }
      if (newPw !== confirm) { pm.textContent = T('pw_mismatch'); return; }
      pm.textContent = _t('common.saving');
      try {
        const r = await fetch('/api/auth/password', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ old_password: oldPw, new_password: newPw }),
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || j.error) { pm.textContent = j.error || T('pw_failed', { status: r.status }); return; }
        form.reset();
        pm.textContent = T('pw_changed');
        if (window.showToast) showToast(T('pw_changed_toast'));
      } catch (e) { pm.textContent = T('pw_network'); }
    };
  }

  // -- Settings -> Account & sharing ---------------------------------------
  /** @brief This module's section of the shared "sharing" tab (shared_links adds its own);
   *  `first` puts it at the top. */
  function sharingSection(id, first) {
    const pane = document.getElementById('settings_pane_module_sharing');
    if (!pane) return null;
    let sec = document.getElementById('sharing_section_' + id);
    if (!sec) {
      sec = document.createElement('section');
      sec.id = 'sharing_section_' + id;
      sec.className = 'mb-4';
      if (first) pane.insertBefore(sec, pane.firstChild); else pane.appendChild(sec);
    }
    return sec;
  }
  /** @brief Fill the module's settings pane: profile block, then partner sharing. */
  async function renderSharingPane() {
    const pane = sharingSection('ownership', true);
    if (!pane) return;
    let d;
    try { d = await fetch('/api/share/library').then(r => r.json()); } catch (e) { return; }
    if (!d || !d.success) return;
    if (!d.personal_folder) {
      pane.innerHTML = `<p class="text-xs text-gray-500">${esc(T('sign_in'))}</p>`;
      return;
    }
    const cur = Object.fromEntries((d.partners || []).map(p => [p.user_id, p.level]));
    pane.innerHTML =
      `<div id="cim_profile_section"></div>
      <div class="font-bold text-sm mb-1">${esc(T('sharing'))}</div>
      <p class="text-[11px] text-gray-500 mb-2">${T('sharing_intro', { folder: `<code class="text-gray-300">${esc(d.personal_folder)}/</code>` })}</p>
      <div id="library_sharing_rows" class="space-y-1"></div>
      <div id="library_sharing_with_me" class="text-[11px] text-gray-400 mt-3"></div>`;
    if (d.me) renderProfile(pane.querySelector('#cim_profile_section'), d.me);
    const rows = pane.querySelector('#library_sharing_rows');
    if (!(d.users || []).length)
      rows.innerHTML = `<p class="text-xs text-gray-500 italic">${esc(T('no_accounts_server'))}</p>`;
    for (const u of d.users || []) {
      const row = document.createElement('label');
      row.className = 'flex items-center justify-between gap-2 text-xs';
      const name = document.createElement('span');
      name.className = 'truncate flex items-center gap-2';
      const av = avatarImg(u); av.dataset.uid = u.id;
      name.append(av, document.createTextNode(u.display_name || u.username));
      const sel = document.createElement('select');
      sel.className = 'bg-gray-700 rounded px-1 py-0.5 text-xs';
      for (const [v, label] of [['', '-'], ['read', T('level.can_view')], ['write', T('level.can_edit')]]) {
        const o = document.createElement('option');
        o.value = v; o.textContent = label; o.selected = (cur[u.id] || '') === v;
        sel.appendChild(o);
      }
      sel.onchange = async () => {
        try {
          const r = await fetch('/api/share/library', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_id: u.id, level: sel.value || null }),
          }).then(x => x.json());
          if (!r.success) alert(r.error || T('sharing_failed'));
        } catch (e) { alert(T('sharing_network')); }
      };
      row.append(name, sel);
      rows.appendChild(row);
    }
    const list = (d.shared_with_me || []).map(p =>
      T('shared_with_me_item', { name: p.display_name || p.username, level: T(p.level === 'write' ? 'level.can_edit' : 'level.view') }));
    pane.querySelector('#library_sharing_with_me').textContent =
      list.length ? T('shared_with_me', { list: list.join(', ') }) : '';
  }

  // -- Settings -> Users (admin): avatars + a password-reset button per row ------
  /** @brief Decorate one user row of the core's #cim-um-table (auth.js keeps the
   *  user on tr._user): avatar before the name, "password" button for local accounts. */
  function decorateUserRow(tr) {
    const u = tr._user;
    if (!u || tr.dataset.ownershipDone) return;
    tr.dataset.ownershipDone = '1';
    const first = tr.querySelector('td');
    if (first) {
      const av = avatarImg(u); av.dataset.uid = u.id;
      av.style.cssText = 'display:inline-block;margin-right:6px;vertical-align:middle';
      first.prepend(av);
    }
    if (u.source !== 'local') return;
    const last = tr.querySelector('td:last-child');
    if (!last) return;
    const btn = document.createElement('button');
    btn.textContent = T('reset_pw'); btn.title = T('reset_pw_title');
    btn.style.cssText = 'background:var(--cim-gray-600, #4b5563);color:var(--cim-gray-200, #e5e7eb);border:0;border-radius:5px;padding:3px 8px;cursor:pointer;margin-right:4px';
    btn.onclick = async () => {
      const pw = prompt(T('reset_pw_prompt', { name: u.display_name || u.username }));
      if (!pw) return;
      try {
        const r = await fetch('/api/auth/users/set_password', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: u.id, password: pw }),
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || j.error) { alert(j.error || T('reset_pw_failed')); return; }
        if (window.showToast) showToast(T('reset_pw_done', { name: u.username }));
        else alert(T('reset_pw_done_plain'));
      } catch (e) { alert(T('reset_pw_network')); }
    };
    last.prepend(btn);
  }

  /** @brief Watch for the Users table being (re)rendered by auth.js; it has no row hook. */
  function watchUsersTable() {
    const scan = () => document.querySelectorAll('#cim-um-table tr').forEach(decorateUserRow);
    if (typeof MutationObserver === 'undefined') return;
    new MutationObserver(muts => {
      for (const m of muts) {
        for (const n of m.addedNodes) {
          if (n.nodeType !== 1) continue;
          if (n.id === 'cim-um-table' || n.closest('#cim-um-table') || n.querySelector('#cim-um-table')) { scan(); return; }
        }
      }
    }).observe(document.body, { childList: true, subtree: true });
    scan();
  }

  document.addEventListener('module-settings-tab', ev => { if (ev.detail === 'sharing') renderSharingPane(); });
  function init() { addScopeSelects(); decorateBadge(); watchUsersTable(); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();