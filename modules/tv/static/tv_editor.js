// tv_editor.js - the TV controls tab (module "tv"): edit the show, season or episode
// picked in the TV left tab (tv.js calls tvEditor.load(kind, ctx)), and re-identify it
// against the metadata sources, with a typed query or id when the automatic match was
// wrong. Talks to /api/tv/edit/* and /api/tv/identify/*; the pane is tv_editor.html.

const tvEditor = (function () {
  const T = (k, p) => _t('tv.ui.edit.' + k, p);
  const $ = id => document.getElementById(id);
  let cur = null;          // {kind: "show" | "season" | "episode", ctx, data}
  let people = [];         // the cast / guest rows being edited
  let pollTimer = null;

  /** @brief HTML-escape. */
  function esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, c =>
      ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  async function getJSON(url) {
    try { return await (await fetch(url)).json(); } catch (e) { return null; }
  }

  async function postJSON(url, body) {
    try {
      return await (await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                        body: JSON.stringify(body) })).json();
    } catch (e) { return { success: false, error: _t('errors.network_error') }; }
  }

  function say(msg) {
    const el = $('tv_edit_state');
    if (el) el.textContent = msg || '';
    if (msg && window.showToast) showToast(msg);
  }

  /** @brief A labelled input; `wide` spans the row. */
  function field(key, label, value, opts = {}) {
    const v = esc(value == null ? '' : (Array.isArray(value) ? value.join(', ') : value));
    const span = opts.cols || 6;
    const input = opts.area
      ? `<textarea data-tvk="${key}" rows="${opts.rows || 3}" class="bg-gray-700 rounded border border-gray-600 px-2 py-1">${v}</textarea>`
      : `<input data-tvk="${key}" type="${opts.type || 'text'}" value="${v}" ${opts.ph ? `placeholder="${esc(opts.ph)}"` : ''}
           class="bg-gray-700 rounded border border-gray-600 px-2 py-1 min-w-0">`;
    return `<label class="flex flex-col gap-0.5" style="grid-column:span ${span}">
      <span class="text-[10px] font-bold text-gray-400 uppercase tracking-wider">${esc(label)}</span>${input}</label>`;
  }

  function grid(html) {
    return `<div class="grid gap-x-2 gap-y-1.5" style="grid-template-columns:repeat(6,minmax(0,1fr))">${html}</div>`;
  }

  function img(rel) {
    return rel ? `<img src="/api/thumb/${encodeURIComponent(rel)}" alt="" class="h-20 rounded bg-gray-800">` : '';
  }

  function val(key) {
    const el = document.querySelector(`#tv_edit_form [data-tvk="${key}"]`);
    return el ? el.value : '';
  }

  // -- the cast / guests rows -------------------------------------------------------
  function peopleHtml(label) {
    const rows = people.map((p, i) => `<div class="flex gap-1 items-center" data-row="${i}">
        <input data-p="name" value="${esc(p.name)}" placeholder="${esc(T('person_name'))}"
          class="flex-1 min-w-0 bg-gray-700 rounded border border-gray-600 px-1 py-0.5">
        <input data-p="role" value="${esc(p.role)}" placeholder="${esc(T('person_role'))}"
          class="flex-1 min-w-0 bg-gray-700 rounded border border-gray-600 px-1 py-0.5">
        <button data-act="up" title="${esc(T('move_up'))}" class="px-1 text-gray-400 hover:text-white">&#8593;</button>
        <button data-act="down" title="${esc(T('move_down'))}" class="px-1 text-gray-400 hover:text-white">&#8595;</button>
        <button data-act="del" title="${esc(_t('common.remove'))}" class="px-1 text-red-400 hover:text-red-300">&#10005;</button>
      </div>`).join('');
    return `<div class="flex flex-col gap-1" id="tv_people">
      <div class="flex items-center"><span class="text-[10px] font-bold text-gray-400 uppercase tracking-wider">${esc(label)}</span>
        <button data-act="add" class="ml-auto text-[10px] bg-gray-700 hover:bg-gray-600 px-2 py-0.5 rounded">${esc(_t('common.add'))}</button></div>
      ${rows || `<div class="text-gray-500 text-[10px]">${esc(T('nobody'))}</div>`}</div>`;
  }

  function readPeople() {
    document.querySelectorAll('#tv_people [data-row]').forEach(r => {
      const p = people[Number(r.dataset.row)];
      if (!p) return;
      p.name = r.querySelector('[data-p="name"]').value;
      p.role = r.querySelector('[data-p="role"]').value;
    });
  }

  function bindPeople(label) {
    const box = $('tv_people');
    if (!box) return;
    box.addEventListener('click', e => {
      const b = e.target.closest('[data-act]');
      if (!b) return;
      readPeople();
      const row = b.closest('[data-row]');
      const i = row ? Number(row.dataset.row) : -1;
      if (b.dataset.act === 'add') people.push({ name: '', role: '' });
      else if (b.dataset.act === 'del') people.splice(i, 1);
      else if (b.dataset.act === 'up' && i > 0) [people[i - 1], people[i]] = [people[i], people[i - 1]];
      else if (b.dataset.act === 'down' && i < people.length - 1) [people[i + 1], people[i]] = [people[i], people[i + 1]];
      box.outerHTML = peopleHtml(label);
      bindPeople(label);
    });
  }

  // -- the three forms ----------------------------------------------------------------
  function showForm(d) {
    const f = d.fields || {};
    const ids = f.ids || {};
    people = (f.actors || []).map(a => ({ name: a.name || '', role: a.role || '', thumb: a.thumb || '' }));
    return `<div class="flex gap-2">${img(d.poster_rel)}${img(d.fanart_rel)}</div>` + grid(
      field('title', T('f_title'), f.title) +
      field('originaltitle', T('f_originaltitle'), f.originaltitle, { cols: 3 }) +
      field('sorttitle', T('f_sorttitle'), f.sorttitle, { cols: 3 }) +
      field('year', T('f_year'), f.year, { cols: 2, type: 'number' }) +
      field('premiered', T('f_premiered'), f.premiered, { cols: 2, ph: 'YYYY-MM-DD' }) +
      field('status', T('f_status'), f.status, { cols: 2 }) +
      field('genres', T('f_genres'), f.genres, { cols: 3 }) +
      field('studios', T('f_studios'), f.studios, { cols: 3 }) +
      field('plot', T('f_plot'), f.plot, { area: true, rows: 4 }) +
      field('id_imdb', 'IMDb', ids.imdb, { cols: 3 }) + field('id_tvdb', 'TVDB', ids.tvdb, { cols: 3 }) +
      field('id_tmdb', 'TMDb', ids.tmdb, { cols: 3 }) + field('id_tvmaze', 'TVmaze', ids.tvmaze, { cols: 3 }) +
      field('poster', T('f_poster_url'), '', { ph: 'https://...' }) +
      field('fanart', T('f_fanart_url'), '', { ph: 'https://...' })) +
      peopleHtml(T('cast')) +
      `<label class="flex items-center gap-1 text-[10px] text-gray-400"><input id="tv_edit_rename" type="checkbox">
        ${esc(T('rename_folder', { name: d.plex_folder || '' }))}</label>`;
  }

  function seasonForm(d) {
    const f = d.fields || {};
    return `<div class="flex gap-2">${img(d.poster_rel)}</div>` + grid(
      field('season', T('f_season'), f.season, { cols: 2, type: 'number' }) +
      field('name', T('f_season_name'), f.name, { cols: 4 }) +
      field('plot', T('f_plot'), f.plot, { area: true }) +
      field('poster', T('f_poster_url'), '', { ph: 'https://...' })) +
      `<div class="text-[10px] text-gray-500">${esc(_tn('tv.ui.episodes', d.episodes || 0))}${d.folder ? '' : ' - ' + esc(T('no_season_folder'))}</div>`;
  }

  function episodeForm(d) {
    const f = d.fields || {};
    people = (f.guests || []).map(a => ({ name: a.name || '', role: a.role || '', thumb: a.thumb || '' }));
    return `<div class="flex gap-2">${img(d.thumb_rel)}</div>` + grid(
      field('season', T('f_season'), f.season, { cols: 2, type: 'number' }) +
      field('episode', T('f_episode'), f.episode, { cols: 2, type: 'number' }) +
      field('episode_end', T('f_episode_end'), f.episode_end, { cols: 2, type: 'number' }) +
      field('episode_title', T('f_episode_title'), f.episode_title) +
      field('aired', T('f_aired'), f.aired, { cols: 3, ph: 'YYYY-MM-DD' }) +
      field('episode_plot', T('f_plot'), f.episode_plot, { area: true }) +
      field('directors', T('f_directors'), f.directors, { cols: 3 }) +
      field('writers', T('f_writers'), f.writers, { cols: 3 }) +
      field('thumb', T('f_thumb_url'), '', { ph: 'https://...' })) +
      peopleHtml(T('guests')) +
      `<label class="flex items-center gap-1 text-[10px] text-gray-400"><input id="tv_edit_rename" type="checkbox">
        ${esc(T('rename_file', { name: d.plex_rel ? d.plex_rel.split('/').pop() : '' }))}</label>`;
  }

  // -- the editor's top ----
  /** @brief Show the open show in the editor's top (gallery.js showEditorSubject): its title
   *  and plot, kept in the tvshow.nfo. A season keeps its show there. */
  function showTop() {
    if (!cur || cur.kind !== 'show' || typeof showEditorSubject !== 'function') return;
    const d = cur.data, f = d.fields || {};
    showEditorSubject({
      owner: 'tv', pane: 'tv', gate: 'tab.tv', kind: T('kind_show'),
      title: (f.title || '') + (f.year ? ` (${f.year})` : ''),
      fields: [{ key: 'plot', label: T('f_plot'), value: f.plot, rows: 4, save: async text => {
        const r = await postJSON('/api/tv/edit/show/save', { show: d.show, patch: true, fields: { plot: text } });
        if (!r || !r.success) return false;
        f.plot = text;
        const el = cur && cur.data === d && document.querySelector('#tv_edit_form [data-tvk="plot"]');
        if (el) el.value = text;
        return true;
      } }],
    });
  }

  // -- load / save --------------------------------------------------------------------
  /** @brief Show the editor of a show ({rel_path}), a season ({show, season}) or an episode ({rel_path}). */
  async function load(kind, ctx) {
    cur = null;
    const url = kind === 'show' ? '/api/tv/edit/show?show=' + encodeURIComponent(ctx.rel_path)
      : kind === 'season' ? `/api/tv/edit/season?show=${encodeURIComponent(ctx.show)}&season=${encodeURIComponent(ctx.season)}`
      : '/api/tv/edit/episode?rel_path=' + encodeURIComponent(ctx.rel_path);
    const d = await getJSON(url);
    const form = $('tv_edit_form');
    if (!form) return;
    const ok = d && d.success;
    $('tv_edit_empty').classList.toggle('hidden', ok);
    form.classList.toggle('hidden', !ok);
    $('tv_edit_actions').classList.toggle('hidden', !ok);
    $('tv_edit_lock_box').classList.toggle('hidden', !ok);
    $('tv_ident').classList.toggle('hidden', !ok || kind === 'season');
    $('tv_ident_results').innerHTML = '';
    $('tv_ident_state').textContent = '';
    say('');
    if (!ok) {
      $('tv_edit_empty').textContent = (d && d.error) || T('empty');
      return;
    }
    cur = { kind, ctx, data: d };
    $('tv_edit_kind').textContent = T('kind_' + kind);
    $('tv_edit_path').textContent = kind === 'episode' ? d.rel_path : (d.show || '');
    $('tv_edit_lock').checked = !!d.locked;
    form.innerHTML = kind === 'show' ? showForm(d) : kind === 'season' ? seasonForm(d) : episodeForm(d);
    bindPeople(kind === 'show' ? T('cast') : T('guests'));
    if (window.applyFeatureVisibility) applyFeatureVisibility($('tv_editor'));   // read-only at read
    if (kind === 'show') $('tv_ident_q').value = (d.fields && d.fields.title) || '';
    if (typeof setControlsTab === 'function') setControlsTab('tv');
    showTop();
  }

  async function save() {
    if (!cur) return;
    readPeople();
    const lock = $('tv_edit_lock').checked;
    const rename = !!($('tv_edit_rename') && $('tv_edit_rename').checked);
    const p = people.filter(x => x.name.trim()).map(x => ({ name: x.name.trim(), role: x.role.trim(), thumb: x.thumb || '' }));
    let r;
    say(_t('common.saving'));
    if (cur.kind === 'show') {
      const fields = {};
      for (const k of ['title', 'originaltitle', 'sorttitle', 'year', 'premiered', 'status', 'genres',
                       'studios', 'plot', 'poster', 'fanart']) fields[k] = val(k);
      fields.ids = { imdb: val('id_imdb'), tvdb: val('id_tvdb'), tmdb: val('id_tmdb'), tvmaze: val('id_tvmaze') };
      fields.actors = p;
      r = await postJSON('/api/tv/edit/show/save', { show: cur.data.show, fields, lock, rename });
      if (r && r.success) cur.ctx = { rel_path: r.show };
    } else if (cur.kind === 'season') {
      const fields = { season: val('season'), name: val('name'), plot: val('plot'), poster: val('poster') };
      r = await postJSON('/api/tv/edit/season/save', { show: cur.data.show, season: cur.data.season, fields, lock });
      if (r && r.success) cur.ctx = { show: r.show, season: r.season };
    } else {
      const fields = {};
      for (const k of ['season', 'episode', 'episode_end', 'episode_title', 'aired', 'episode_plot',
                       'directors', 'writers', 'thumb']) fields[k] = val(k);
      fields.guests = p;
      r = await postJSON('/api/tv/edit/episode/save', { rel_path: cur.data.rel_path, fields, lock, rename });
      if (r && r.success) cur.ctx = { rel_path: r.rel_path };
    }
    if (!r || !r.success) { say((r && r.error) || _t('errors.save_failed')); return; }
    say(r.message || _t('common.saved'));
    await load(cur.kind, cur.ctx);
    if (r.art_failed) $('tv_edit_state').textContent = r.message;
    if (window.tvRefresh) window.tvRefresh(cur && cur.kind === 'show' ? cur.ctx.rel_path : null);
  }

  // -- identify -----------------------------------------------------------------------
  function target() {
    if (!cur) return null;
    return cur.kind === 'episode' ? { rel_path: cur.data.rel_path } : { show: cur.data.show };
  }

  function follow(r) {
    const st = $('tv_ident_state');
    st.textContent = (r && (r.message || r.error)) || '';
    if (!r || !r.success || !r.job) return;
    clearInterval(pollTimer);
    pollTimer = setInterval(async () => {
      const s = await getJSON('/api/tv/identify/status');
      if (!s || !s.success) return;
      st.textContent = T('running', { done: s.job.done, total: s.job.total });
      if (s.job.running) return;
      clearInterval(pollTimer);
      const last = (s.report || []).slice(-1)[0];
      st.textContent = T('finished') + (last ? ' - ' + (last.stopped || (last.log || []).slice(-1)[0] || '') : '');
      if (cur && cur.kind === 'episode' && last && last.now) cur.ctx = { rel_path: last.now };
      if (window.tvRefresh) window.tvRefresh();
      if (cur) load(cur.kind, cur.ctx);
    }, 1500);
  }

  async function again() {
    const t = target();
    if (!t) return;
    follow(await postJSON('/api/tv/identify/again', { ...t, report: $('tv_ident_report').checked }));
  }

  async function search() {
    const t = target();
    if (!t) return;
    const q = $('tv_ident_q').value.trim();
    const kind = $('tv_ident_idkind').value;
    const body = { ...t, q: kind ? '' : q, ids: kind && q ? { [kind]: q } : {} };
    const box = $('tv_ident_results');
    $('tv_ident_state').textContent = T('searching');
    const r = await postJSON('/api/tv/identify/search', body);
    if (!r || !r.success) { $('tv_ident_state').textContent = (r && r.error) || _t('errors.request_failed'); return; }
    const c = r.candidates || [];
    $('tv_ident_state').textContent = c.length ? T('pick') : T('none_found');
    box.innerHTML = c.map((x, i) => `<div class="flex gap-2 items-start p-1 rounded hover:bg-gray-800">
        ${x.thumb ? `<img src="${esc(x.thumb)}" alt="" class="w-10 rounded flex-shrink-0">` : ''}
        <div class="flex-1 min-w-0">
          <div class="font-bold truncate">${esc(x.title)} ${x.year ? `<span class="text-gray-400 font-normal">(${x.year})</span>` : ''}</div>
          <div class="text-[10px] text-gray-500 truncate">${esc(x.source_label)} - ${esc(T('score', { s: Number(x.score).toFixed(2) }))}</div>
          <div class="text-[10px] text-gray-400 line-clamp-2">${esc(x.plot)}</div>
        </div>
        <button data-pick="${i}" class="text-[10px] bg-blue-700 hover:bg-blue-600 px-2 py-0.5 rounded flex-shrink-0">${esc(T('use'))}</button>
      </div>`).join('');
    box.querySelectorAll('[data-pick]').forEach(b => b.addEventListener('click', async () => {
      const x = c[Number(b.dataset.pick)];
      follow(await postJSON('/api/tv/identify/pick', { ...target(), source: x.source, id: x.id,
                                                       report: $('tv_ident_report').checked }));
    }));
  }

  return { load, save, search, again, showTop };
})();

window.tvEditor = tvEditor;
