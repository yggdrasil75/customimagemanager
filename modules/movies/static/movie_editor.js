// movie_editor.js - the Movie controls pane (module "movies"). Talks to /api/movies/editor.
//
// The pane (movie_editor.html) edits the movie open in the Movies tab: its fields,
// the cast and ids as rows, poster / fanart (a picture of the folder, a URL or an
// upload), Lock (<lockdata>: the identify pipeline leaves it alone) and Rename
// (file it as Title (Year)). Re-identify and the manual search run the movie
// identify pipeline; a picked candidate becomes its match.

let _meRel = null;           // the movie file the pane shows
let _meCands = [];           // the last search's candidates

const _meT = (k, p) => _t('movies.editor.' + k, p);
const _meQ = id => document.getElementById(id);

/** @brief HTML-escape for the pane's rows. */
function _meEsc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/** @brief POST JSON; a network failure answers {success: false}. */
async function _mePost(url, body) {
  return fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                      body: JSON.stringify(body || {}) })
    .then(r => r.json()).catch(() => ({ success: false, error: _t('errors.network_error') }));
}

function _meToast(msg) {
  if (typeof showToast === 'function') showToast(msg);
  const st = _meQ('me_status'); if (st) st.textContent = msg || '';
}

/** @brief One cast row: name, role, photo URL, up / down / remove. */
function _meActorRow(a) {
  const row = document.createElement('div');
  row.className = 'me-actor flex gap-1 items-center';
  row.innerHTML = `
    <input data-a="name" type="text" value="${_meEsc(a.name)}" placeholder="${_meEsc(_meT('ui.actor_name'))}"
      class="flex-1 min-w-0 bg-gray-700 rounded border border-gray-600 px-1 py-0.5 text-xs">
    <input data-a="role" type="text" value="${_meEsc(a.role)}" placeholder="${_meEsc(_meT('ui.actor_role'))}"
      class="flex-1 min-w-0 bg-gray-700 rounded border border-gray-600 px-1 py-0.5 text-xs">
    <input data-a="thumb" type="text" value="${_meEsc(a.thumb)}" placeholder="${_meEsc(_meT('ui.actor_thumb'))}"
      class="w-16 bg-gray-700 rounded border border-gray-600 px-1 py-0.5 text-xs">
    <button data-mv="-1" title="${_meEsc(_meT('ui.up'))}" class="text-[10px] bg-gray-700 hover:bg-gray-600 px-1 rounded">&#8593;</button>
    <button data-mv="1" title="${_meEsc(_meT('ui.down'))}" class="text-[10px] bg-gray-700 hover:bg-gray-600 px-1 rounded">&#8595;</button>
    <button data-rm title="${_meEsc(_t('common.remove'))}" class="text-[10px] bg-gray-700 hover:bg-red-700 px-1 rounded">&#215;</button>`;
  row.querySelectorAll('[data-mv]').forEach(b => b.addEventListener('click', () => {
    const box = row.parentNode;
    if (b.dataset.mv === '-1' && row.previousElementSibling) box.insertBefore(row, row.previousElementSibling);
    else if (b.dataset.mv === '1' && row.nextElementSibling) box.insertBefore(row.nextElementSibling, row);
  }));
  row.querySelector('[data-rm]').addEventListener('click', () => row.remove());
  return row;
}

/** @brief One id row: type and value. */
function _meIdRow(k, v) {
  const row = document.createElement('div');
  row.className = 'me-id flex gap-1 items-center';
  row.innerHTML = `
    <input data-i="k" type="text" value="${_meEsc(k)}" placeholder="imdb"
      class="w-20 bg-gray-700 rounded border border-gray-600 px-1 py-0.5 text-xs">
    <input data-i="v" type="text" value="${_meEsc(v)}" placeholder="tt0113277"
      class="flex-1 min-w-0 bg-gray-700 rounded border border-gray-600 px-1 py-0.5 text-xs">
    <button data-rm title="${_meEsc(_t('common.remove'))}" class="text-[10px] bg-gray-700 hover:bg-red-700 px-1 rounded">&#215;</button>`;
  row.querySelector('[data-rm]').addEventListener('click', () => row.remove());
  return row;
}

function movieEditorAddActor() { const b = _meQ('me_actors'); if (b) b.appendChild(_meActorRow({})); }
function movieEditorAddId() { const b = _meQ('me_ids'); if (b) b.appendChild(_meIdRow('', '')); }

/** @brief Fill the pane from a /api/movies/editor reply. */
function _meFill(d) {
  _meRel = d.rel_path;
  const m = d.movie || {};
  _meQ('me_empty').classList.add('hidden');
  _meQ('me_body').classList.remove('hidden');
  _meQ('me_path').textContent = d.rel_path || '';
  _meQ('me_plex').textContent = _meT('ui.plex_name', { name: d.plex_name || '' });
  _meQ('me_lock_badge').classList.toggle('hidden', !m.lockdata);
  document.querySelectorAll('#movie_editor [data-me]').forEach(inp => {
    const k = inp.getAttribute('data-me');
    const v = m[k];
    if (inp.type === 'checkbox') inp.checked = !!v;
    else inp.value = Array.isArray(v) ? v.join(', ') : (v ?? '');
  });
  const rn = _meQ('me_rename'); if (rn) rn.checked = false;
  const ab = _meQ('me_actors'); ab.innerHTML = '';
  (m.actors || []).forEach(a => ab.appendChild(_meActorRow(a)));
  const ib = _meQ('me_ids'); ib.innerHTML = '';
  Object.entries(m.ids || {}).forEach(([k, v]) => ib.appendChild(_meIdRow(k, v)));
  document.querySelectorAll('#movie_editor [data-me-art]').forEach(box => {
    const kind = box.dataset.meArt;
    const cur = d[kind + '_rel'];
    const img = box.querySelector('[data-me-img]');
    img.classList.toggle('hidden', !cur);
    if (cur) img.src = '/api/thumb/' + encodeURIComponent(cur);
    const sel = box.querySelector('[data-me-pick]');
    sel.innerHTML = `<option value="">${_meEsc(_meT('ui.pick_folder'))}</option>` + (d.images || []).map(r =>
      `<option value="${_meEsc(r)}"${r === cur ? ' selected' : ''}>${_meEsc(r.split('/').pop())}</option>`).join('');
    box.querySelector('[data-me-url]').value = '';
    box.querySelector('[data-me-file]').value = '';
  });
  _meQ('me_candidates').innerHTML = '';
  if (window.applyFeatureVisibility) applyFeatureVisibility(_meQ('me_body'));   // read-only at read
}

/** @brief Show a movie file in the pane. */
async function movieEditorLoad(rel) {
  if (!rel || !_meQ('movie_editor')) return;
  let d = null;
  try {
    d = await (await fetch('/api/movies/editor?rel_path=' + encodeURIComponent(rel))).json();
  } catch (e) { d = null; }
  if (!d || !d.success) {
    _meRel = null;
    _meQ('me_body').classList.add('hidden');
    _meQ('me_empty').classList.remove('hidden');
    return;
  }
  _meFill(d);
}

/** @brief The pane's fields as the save route takes them. */
function _meFields() {
  const f = {};
  document.querySelectorAll('#movie_editor [data-me]').forEach(inp => {
    f[inp.getAttribute('data-me')] = inp.type === 'checkbox' ? inp.checked : inp.value;
  });
  f.actors = [...document.querySelectorAll('#me_actors .me-actor')].map(r => ({
    name: r.querySelector('[data-a="name"]').value, role: r.querySelector('[data-a="role"]').value,
    thumb: r.querySelector('[data-a="thumb"]').value })).filter(a => a.name.trim());
  f.ids = {};
  document.querySelectorAll('#me_ids .me-id').forEach(r => {
    const k = r.querySelector('[data-i="k"]').value.trim(), v = r.querySelector('[data-i="v"]').value.trim();
    if (k && v) f.ids[k] = v;
  });
  return f;
}

/** @brief The list and the player follow a renamed movie. */
function _meAfter(d) {
  if (!d || !d.rel_path) return;
  if (typeof window.moviesReload === 'function') window.moviesReload();
  if (d.movie) _meFill(d);
}

async function movieEditorSave() {
  if (!_meRel) return;
  const rename = !!(_meQ('me_rename') && _meQ('me_rename').checked);
  const d = await _mePost('/api/movies/editor/save', { rel_path: _meRel, fields: _meFields(), rename });
  if (!d.success) { _meToast(d.error || _t('errors.save_failed')); return; }
  _meToast([d.message, d.note].filter(Boolean).join('\n'));
  _meAfter(d);
}

async function movieEditorIdentify() {
  if (!_meRel) return;
  _meToast(_meT('ui.identifying'));
  const d = await _mePost('/api/movies/editor/identify', { rel_path: _meRel });
  _meToast([d.message || d.error, ...(d.log || [])].filter(Boolean).join('\n'));
  _meAfter(d);
}

/** @brief Search the sources by the typed title or id and list the candidates. */
async function movieEditorSearch() {
  if (!_meRel) return;
  const q = (_meQ('me_q').value || '').trim();
  const isId = /^(tt\d{6,9}|[qQ]\d+|\d+)$/.test(q);
  const box = _meQ('me_candidates');
  box.innerHTML = `<div class="text-[10px] text-gray-500">${_meEsc(_meT('ui.searching'))}</div>`;
  const d = await _mePost('/api/movies/editor/search', { rel_path: _meRel, q: isId ? '' : q, id: isId ? q : '' });
  _meCands = (d && d.candidates) || [];
  if (!d.success || !_meCands.length) {
    box.innerHTML = `<div class="text-[10px] text-gray-500">${_meEsc(d.error || _meT('no_candidates'))}</div>`;
    return;
  }
  box.innerHTML = _meCands.map((c, i) => `
    <div class="flex gap-2 items-center bg-gray-800 rounded p-1">
      ${c.thumb ? `<img src="${_meEsc(c.thumb)}" alt="" class="w-8 h-12 object-cover rounded" referrerpolicy="no-referrer">` : ''}
      <div class="flex-1 min-w-0 text-[11px]">
        <div class="truncate">${_meEsc(c.title)}${c.year ? ' (' + _meEsc(c.year) + ')' : ''}</div>
        <div class="text-[10px] text-gray-500 truncate">${_meEsc(c.source_label)} - ${Math.round((c.score || 0) * 100)}% ${_meEsc(c.subtitle || '')}</div>
      </div>
      <button data-pick="${i}" class="text-[10px] bg-blue-700 hover:bg-blue-600 px-2 py-0.5 rounded">${_meEsc(_meT('pick'))}</button>
    </div>`).join('');
  box.querySelectorAll('[data-pick]').forEach(b => b.addEventListener('click', () => _mePick(_meCands[Number(b.dataset.pick)])));
}

/** @brief A picked candidate becomes the movie's match (rename as the Rename box says). */
async function _mePick(c) {
  if (!c || !_meRel) return;
  _meToast(_meT('ui.identifying'));
  const rename = !!(_meQ('me_rename') && _meQ('me_rename').checked);
  const d = await _mePost('/api/movies/editor/apply', { rel_path: _meRel, source: c.source, id: c.id,
                                                       fields: c.fields, rename });
  _meToast([d.message || d.error, ...(d.log || [])].filter(Boolean).join('\n'));
  _meAfter(d);
}

/** @brief Set a poster / fanart from the box's picker, URL or file (the first given). */
async function _meSetArt(box) {
  if (!_meRel) return;
  const kind = box.dataset.meArt;
  const file = box.querySelector('[data-me-file]').files[0];
  let d;
  if (file) {
    const fd = new FormData();
    fd.append('rel_path', _meRel); fd.append('kind', kind); fd.append('file', file);
    d = await fetch('/api/movies/editor/art', { method: 'POST', body: fd })
      .then(r => r.json()).catch(() => ({ success: false, error: _t('errors.network_error') }));
  } else {
    const url = box.querySelector('[data-me-url]').value.trim();
    const from = box.querySelector('[data-me-pick]').value;
    if (!url && !from) { _meToast(_meT('art_missing')); return; }
    d = await _mePost('/api/movies/editor/art', url ? { rel_path: _meRel, kind, url } : { rel_path: _meRel, kind, from_rel: from });
  }
  _meToast(d.success ? d.message : (d.error || _t('errors.save_failed')));
  if (d.success) _meAfter(d);
}

window.movieEditorLoad = movieEditorLoad;
window.movieEditorSave = movieEditorSave;
window.movieEditorIdentify = movieEditorIdentify;
window.movieEditorSearch = movieEditorSearch;
window.movieEditorAddActor = movieEditorAddActor;
window.movieEditorAddId = movieEditorAddId;

(function () {
  function init() {
    document.querySelectorAll('#movie_editor [data-me-art]').forEach(box =>
      box.querySelector('[data-me-set]').addEventListener('click', () => _meSetArt(box)));
  }
  if (document.readyState === 'loading') window.addEventListener('DOMContentLoaded', init);
  else init();
})();
