/** @file
 *  @brief Settings -> Media: output format and encoding per media kind (images,
 *  animations, video, audio, raws, books), thumbnails, and filename cleanup.
 *  The fields come from GET /api/encoding/schema (modules/encoding/schema.py),
 *  each with a hover hint and `show` conditions evaluated here live, so an option
 *  that doesn't affect the chosen output is hidden. A Simple / Expert switch at
 *  the top (remembered per user) shows either the output formats plus one quality
 *  slider per kind, or every option. Edits are buffered and written by the
 *  modal's Save; admins also get "Re-encode existing files" and "Regenerate
 *  thumbnails" background jobs. Asset of the core encoding module, mounted into
 *  #media_settings_root of the core Settings -> Media pane.
 */
(function () {
  const ROW = 'flex flex-wrap items-center gap-2 text-sm text-gray-300';
  // Re-encode existing files: "keep originals" is a saved setting per kind
  // (enc_reencode_keep_originals_<kind>), so videos can be kept while images are not
  const KEEP = 'enc_reencode_keep_originals';
  const keepKey = kind => `${KEEP}_${kind}`;
  const INPUT = 'p-1 bg-gray-700 rounded border border-gray-600 text-sm text-white';
  const S = window.CIMMediaSettings = {
    schema: null, values: {}, dirty: new Set(), sliders: {}, names: null, view: 'simple', root: null, poll: null,
  };
  /** @brief This module's UI text (modules/encoding/locales, under "encoding.ui."). */
  const T = (k, p) => _t("encoding.ui." + k, p);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  /** @brief True when every [key, allowed] condition holds ("!key" = not in allowed). */
  function condOk(conds) {
    for (const [key, allowed] of conds || []) {
      const neg = key.startsWith('!');
      const v = S.values[neg ? key.slice(1) : key];
      const hit = allowed.some(a => String(a) === String(v));
      if (hit === neg) return false;
    }
    return true;
  }
  S.condOk = condOk;

  /** @brief The options of a select field that apply to the current values. */
  function liveOptions(f) { return (f.options || []).filter(o => condOk(o.show)); }

  /** @brief Is a field shown in the current view for the current values? */
  function fieldVisible(f, group) {
    if (!group.available) return false;
    if (f.expert && S.view !== 'expert') return false;
    // a field whose tool is missing (mkvtoolnix for separate streams) stays in view,
    // greyed out with the reason, so it is clear why it can't be used here
    if (!condOk(f.show)) return false;
    if (f.kind === 'select' && !liveOptions(f).length) return false;
    return true;
  }

  /** @brief Keys of every field shown right now (tests use it). */
  S.visibleKeys = function () {
    const out = [];
    for (const g of (S.schema && S.schema.groups) || [])
      for (const f of g.fields) if (fieldVisible(f, g)) out.push(f.key);
    return out;
  };

  /** @brief Buffer a changed value and re-evaluate what is shown. */
  function setValue(key, value) {
    S.values[key] = value;
    S.dirty.add(key);
    refresh();
  }
  S.setValue = setValue;

  /** @brief One field row: label (hint on hover) + input. */
  function fieldRow(f) {
    const row = document.createElement('label');
    row.className = ROW + ' media-field';
    row.dataset.key = f.key;
    const hint = f.hint + (f.long_hint ? '\n' + f.long_hint : '');
    row.title = hint;
    const lab = document.createElement('span');
    lab.className = 'w-44 shrink-0 text-xs text-gray-400';
    lab.textContent = f.label;
    row.appendChild(lab);
    let input;
    if (f.kind === 'select') {
      input = document.createElement('select');
      input.className = INPUT;
      input.addEventListener('change', () => {
        const o = (f.options || []).find(x => String(x.value) === input.value);
        setValue(f.key, o ? o.value : input.value);
      });
    } else if (f.kind === 'toggle') {
      input = document.createElement('input');
      input.type = 'checkbox';
      input.className = 'accent-amber-500';
      input.addEventListener('change', () => setValue(f.key, input.checked));
    } else if (f.kind === 'checks') {
      // several choices at once (the libraries a setting applies to)
      input = document.createElement('span');
      input.className = 'flex flex-wrap gap-x-3 gap-y-1 text-xs';
      input.innerHTML = (f.options || []).map(o => `<label class="inline-flex items-center gap-1" title="${esc(o.hint || '')}">
        <input type="checkbox" class="accent-amber-500" value="${esc(o.value)}"> ${esc(o.label)}</label>`).join('');
      input.addEventListener('change', () => setValue(f.key,
        [...input.querySelectorAll('input:checked')].map(x => x.value)));
    } else {
      input = document.createElement('input');
      input.type = 'number';
      input.className = INPUT + ' w-28';
      if (f.min != null) input.min = f.min;
      if (f.max != null) input.max = f.max;
      if (f.step != null) input.step = f.step;
      input.addEventListener('change', () => {
        let v = parseFloat(input.value);
        if (isNaN(v)) v = f.default;
        if (f.min != null) v = Math.max(f.min, v);
        if (f.max != null) v = Math.min(f.max, v);
        input.value = v;
        setValue(f.key, v);
      });
    }
    input.title = hint;
    input.dataset.mediaKey = f.key;
    row.appendChild(input);
    if (f.available === false) {
      row.classList.add('opacity-60', 'flex-wrap');
      (input.matches('input, select') ? [input] : [...input.querySelectorAll('input, select')])
        .forEach(x => { x.disabled = true; });
      const na = document.createElement('span');
      na.className = 'basis-full text-[11px] text-gray-400 media-field-unavailable';
      na.textContent = _t('encoding.media.unavailable', { reason: f.reason || '' });
      row.appendChild(na);
    }
    if ((f.unavailable || []).length) {
      const na = document.createElement('span');
      na.className = 'text-[10px] text-gray-500 cursor-help media-unavailable';
      na.textContent = T('n_unavailable', { n: f.unavailable.length });
      na.title = f.unavailable.map(u => `${u.label}: ${u.reason}`).join('\n');
      row.appendChild(na);
    }
    if (f.notice) {
      // always shown, not only on hover: a consequence to know before turning it on
      const w = document.createElement('span');
      w.className = 'basis-full text-[11px] text-amber-400 media-notice';
      w.textContent = '\u26a0 ' + f.notice;
      row.classList.add('flex-wrap');
      row.appendChild(w);
    }
    if (f.warn) {
      const w = document.createElement('span');
      w.className = 'text-[11px] text-amber-400 media-warn hidden';
      w.textContent = f.warn;
      row.appendChild(w);
    }
    if (f.key === 'enc_video_codec') {
      const n = document.createElement('span');
      n.className = 'text-[11px] text-gray-500 media-remux-note hidden';
      n.textContent = T('remux_note');
      row.appendChild(n);
    }
    return row;
  }

  /** @brief Bring one row's input in line with the buffered value and its live options. */
  function syncRow(row, f) {
    const input = row.querySelector('[data-media-key]');
    const v = S.values[f.key];
    if (f.kind === 'select') {
      const opts = liveOptions(f);
      const html = opts.map(o => `<option value="${esc(o.value)}" title="${esc(o.hint || '')}">${esc(o.label)}</option>`).join('');
      if (input.dataset.opts !== html) { input.innerHTML = html; input.dataset.opts = html; }
      if (opts.length && !opts.some(o => String(o.value) === String(v))) {
        // the current choice doesn't apply any more (a codec the container can't hold)
        S.values[f.key] = opts[0].value;
        S.dirty.add(f.key);
      }
      input.value = String(S.values[f.key]);
    } else if (f.kind === 'toggle') {
      input.checked = !!v;
    } else if (f.kind === 'checks') {
      const on = new Set(Array.isArray(v) ? v.map(String) : []);
      input.querySelectorAll('input[type=checkbox]').forEach(c => { c.checked = on.has(c.value); });
    } else if (document.activeElement !== input) {
      input.value = v;
    }
    const w = row.querySelector('.media-warn');
    if (w) w.classList.toggle('hidden', !(f.warn_above != null && Number(v) > f.warn_above));
    const n = row.querySelector('.media-remux-note');
    if (n) n.classList.toggle('hidden', v !== 'copy');
  }

  /** @brief Turn a moved slider into the settings it stands for. It stays in S.sliders until
   *  the server has answered, so Save waits for it. @return whether it was applied. */
  async function applySlider(id) {
    const quality = S.sliders[id], values = S.values;
    const d = await fetch('/api/encoding/simple', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ group: id, quality, values }),
    }).then(x => x.json()).catch(() => null);
    if (S.values !== values || S.sliders[id] !== quality) return true;
    if (!d || !d.success) return false;
    delete S.sliders[id];
    for (const [k, v] of Object.entries(d.values || {})) { S.values[k] = v; S.dirty.add(k); }
    refresh();
    return true;
  }

  /** @brief The simple view's quality slider for a group. */
  function simpleRow(g) {
    const row = document.createElement('label');
    row.className = ROW + ' media-simple';
    row.dataset.group = g.id;
    row.title = g.simple.hint;
    row.innerHTML = `<span class="w-44 shrink-0 text-xs text-gray-400">${esc(g.simple.label)}</span>
      <input type="range" min="0" max="100" step="1" class="w-48 accent-amber-500" title="${esc(g.simple.hint)}">
      <span class="text-xs text-gray-400 w-10 media-simple-val"></span>`;
    const r = row.querySelector('input'), out = row.querySelector('.media-simple-val');
    r.value = g.simple.value; out.textContent = g.simple.value;
    r.addEventListener('input', () => { out.textContent = r.value; });
    r.addEventListener('change', () => {
      g.simple.value = S.sliders[g.id] = Number(r.value);
      applySlider(g.id);
    });
    return row;
  }

  /** @brief Admin tools of a group: re-encode existing files, regenerate thumbnails. */
  function toolsRow(g) {
    const isAdmin = S.schema.is_admin;
    if (!isAdmin) return null;
    const box = document.createElement('div');
    box.className = 'flex flex-wrap items-center gap-2 mt-1 media-tools';
    if ((S.schema.reencode_kinds || []).includes(g.id)) {
      box.innerHTML = cimButton({ label: T('reencode'), variant: 'neutral', size: 'xs',
          cls: 'media-reencode', title: T('reencode_tip') }) +
        `<label class="text-[11px] text-gray-400 flex items-center gap-1" title="${esc(T('keep_orig_tip'))}">
           <input type="checkbox" class="accent-amber-500 media-keep-orig"> ${esc(T('keep_orig', { what: g.id === 'video' ? T('kind.videos') : g.id === 'image' ? T('kind.images') : g.id }))}</label>`;
      const keep = box.querySelector('.media-keep-orig');
      keep.dataset.kind = g.id;
      keep.checked = S.values[keepKey(g.id)] !== false;
      keep.addEventListener('change', () => setValue(keepKey(g.id), keep.checked));
      box.querySelector('.media-reencode').addEventListener('click', () => reencode(g.id, box));
      if (g.id === 'video' && S.schema.streams_available) {
        box.insertAdjacentHTML('beforeend',
          cimButton({ label: T('split'), variant: 'neutral', size: 'xs', cls: 'media-split',
            title: T('split_tip') }) +
          cimButton({ label: T('join'), variant: 'neutral', size: 'xs', cls: 'media-join',
            title: T('join_tip') }));
        box.querySelector('.media-split').addEventListener('click', () => streams('demux'));
        box.querySelector('.media-join').addEventListener('click', () => streams('mux'));
      }
    } else if (g.id === 'thumb') {
      box.innerHTML = cimButton({ label: T('regen'), variant: 'neutral', size: 'xs', cls: 'media-regen',
        title: T('regen_tip') });
      box.querySelector('.media-regen').addEventListener('click', regenThumbs);
    } else return null;
    return box;
  }

  /** @brief Count, confirm, then queue a re-encode of one kind. */
  async function reencode(kind, box) {
    if ([...S.dirty].some(k => !k.startsWith(KEEP))) { window.showToast && showToast(T('save_first')); return; }
    const post = body => fetch('/api/encoding/reencode', { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(r => r.json());
    const d = await post({ kind, dry_run: true }).catch(() => null);
    if (!d || !d.success) { window.showToast && showToast((d && d.error) || T('reencode_check_failed')); return; }
    if (!d.convert && !d.check) { window.showToast && showToast(T('already', { kind, target: d.target })); return; }
    const msg = T('reencode_confirm.convert', { n: d.convert, target: d.target }) +
      (d.check ? T('reencode_confirm.check', { n: d.check, target: d.target }) : '') +
      T('reencode_confirm.rest', { skip: d.skip });
    if (!window.confirm(msg)) return;
    const r = await post({ kind, dry_run: false, keep_originals: S.values[keepKey(kind)] !== false }).catch(() => null);
    if (!r || !r.success) { window.showToast && showToast((r && r.error) || T('not_started')); return; }
    watchJob();
  }

  /** @brief Count, confirm, then queue splitting existing videos (demux) or putting them back (mux). */
  async function streams(action) {
    if ([...S.dirty].some(k => !k.startsWith(KEEP))) { window.showToast && showToast(T('save_first')); return; }
    const post = body => fetch('/api/encoding/streams', { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(r => r.json());
    const d = await post({ action, dry_run: true }).catch(() => null);
    if (!d || !d.success) { window.showToast && showToast((d && d.error) || T('check_failed')); return; }
    if (!d.todo) {
      window.showToast && showToast(action === 'demux'
        ? ((S.values.enc_video_demux || []).length ? T('streams.none_to_split')
          : T('streams.choose_libraries')) : T('streams.none_split'));
      return;
    }
    const msg = action === 'demux'
      ? T('streams.split_confirm', { n: d.todo, skip: d.skip })
      : T('streams.join_confirm', { n: d.todo });
    if (!window.confirm(msg)) return;
    const r = await post({ action, dry_run: false, keep_originals: action === 'demux' && S.values[keepKey('video')] !== false }).catch(() => null);
    if (!r || !r.success) { window.showToast && showToast((r && r.error) || T('not_started')); return; }
    watchJob();
  }

  /** @brief Queue a thumbnail regeneration. */
  async function regenThumbs() {
    if (S.dirty.size) { window.showToast && showToast(T('save_first')); return; }
    const r = await fetch('/api/encoding/thumbs/regenerate', { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: '{}' }).then(x => x.json()).catch(() => null);
    if (!r || !r.success) { window.showToast && showToast((r && r.error) || T('not_started')); return; }
    watchJob();
  }

  /** @brief Show the background job's progress; poll while it runs. */
  function renderJob(job) {
    const el = S.root && S.root.querySelector('#media_job');
    if (!el) return;
    const active = job && (job.running || job.queued);
    el.classList.toggle('hidden', !active && !(job && job.finished));
    if (!job) return;
    const what = job.action === 'thumbs' ? T('job.thumbs') : job.action === 'demux' ? T('job.demux')
      : job.action === 'mux' ? T('job.mux') : T('job.reencode', { kind: job.kind || '' });
    const counts = { what, done: job.done, total: job.total, converted: job.converted, skipped: job.skipped, errors: job.errors.length };
    el.querySelector('.media-job-text').textContent = active
      ? T('job.running', counts)
      : T('job.finished', counts) + (job.cancel ? T('job.cancelled') : '');
    el.querySelector('.media-job-cancel').classList.toggle('hidden', !active);
    el.title = (job.errors || []).map(e => `${e.rel_path}: ${e.error}`).join('\n');
  }
  async function watchJob() {
    clearTimeout(S.poll);
    const d = await fetch('/api/encoding/job').then(r => r.json()).catch(() => null);
    const job = d && d.job;
    renderJob(job);
    if (job && (job.running || job.queued) && document.body.contains(S.root)) S.poll = setTimeout(watchJob, 1500);
  }
  S.watchJob = watchJob;

  /** @brief Re-evaluate visibility and inputs after any change. */
  function refresh() {
    if (!S.root || !S.schema) return;
    S.root.querySelectorAll('.media-view-btn').forEach(b => {
      const on = b.dataset.view === S.view;
      b.classList.toggle('bg-gray-600', on);
      b.classList.toggle('text-white', on);
      b.classList.toggle('text-gray-400', !on);
    });
    for (const g of S.schema.groups) {
      const sec = S.root.querySelector(`[data-media-group="${g.id}"]`);
      if (!sec) continue;
      for (const f of g.fields) {
        const row = sec.querySelector(`.media-field[data-key="${f.key}"]`);
        if (!row) continue;
        const vis = fieldVisible(f, g);
        row.classList.toggle('hidden', !vis);
        if (vis) syncRow(row, f);
      }
      const simple = sec.querySelector('.media-simple');
      if (simple) simple.classList.toggle('hidden', S.view === 'expert' || !g.available || !condOk(g.simple.show));
    }
    S.root.querySelectorAll('.media-keep-orig').forEach(c => { c.checked = S.values[keepKey(c.dataset.kind)] !== false; });
  }
  S.refresh = refresh;

  /** @brief Switch Simple / Expert and remember it for this user. */
  function setView(view) {
    S.view = view === 'expert' ? 'expert' : 'simple';
    refresh();
    fetch('/api/user/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ media_settings_view: S.view }) }).catch(() => {});
  }
  S.setView = setView;

  /** @brief Build the pane from a schema payload. */
  function render(schema) {
    S.schema = schema;
    S.values = Object.assign({}, schema.values);
    S.dirty = new Set();
    S.sliders = {};
    S.view = schema.view === 'expert' ? 'expert' : 'simple';
    const root = S.root;
    root.innerHTML = `<div class="flex items-center gap-3 mb-3">
        <div class="inline-flex rounded border border-gray-600 overflow-hidden text-xs" role="group">
          <button type="button" class="media-view-btn px-3 py-1" data-view="simple" data-gate-keep
            title="${esc(T('view.simple_tip'))}">${esc(T('view.simple'))}</button>
          <button type="button" class="media-view-btn px-3 py-1" data-view="expert" data-gate-keep
            title="${esc(T('view.expert_tip'))}">${esc(T('view.expert'))}</button>
        </div>
        <span class="text-[11px] text-gray-500">${esc(T('view.applies'))}</span>
      </div>
      <div id="media_job" class="hidden text-xs text-gray-300 mb-2 flex items-center gap-2">
        <span class="media-job-text"></span>
        ${cimButton({ label: _t('common.cancel'), variant: 'warn', size: 'xs', cls: 'media-job-cancel' })}
      </div>`;
    root.querySelectorAll('.media-view-btn').forEach(b => b.addEventListener('click', () => setView(b.dataset.view)));
    // browser copies of videos browsers can't play (HEVC / ProRes, .mov / .mkv): made when
    // a video is opened, or for the whole library from here
    root.insertAdjacentHTML('beforeend', `<div class="flex items-center gap-2 text-[11px] text-gray-400 mb-2" id="media_video_copies">
        ${cimButton({ label: T('copies.button'), variant: 'secondary', size: 'xs', cls: 'media-video-prepare',
                      title: T('copies.tip') })}
        <span class="media-video-msg">${esc(T('copies.note'))}</span></div>`);
    root.querySelector('.media-video-prepare').addEventListener('click', async () => {
      const d = await fetch('/api/encoding/video/prepare', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
        .then(r => r.json()).catch(() => null);
      root.querySelector('.media-video-msg').textContent = d && d.success
        ? T('copies.queued', { n: d.queued }) : T('copies.failed');
    });
    root.querySelector('.media-job-cancel').addEventListener('click', async () => {
      await fetch('/api/encoding/job/cancel', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }).catch(() => {});
      watchJob();
    });
    for (const g of schema.groups) {
      const sec = document.createElement('section');
      sec.className = 'border-t border-gray-700 pt-2 pb-2 space-y-1.5';
      sec.dataset.mediaGroup = g.id;
      sec.innerHTML = `<h3 class="font-bold text-amber-300 text-sm" title="${esc(g.hint)}">${esc(g.label)}</h3>`;
      if (!g.available) {
        const p = document.createElement('p');
        p.className = 'text-[11px] text-gray-500 cursor-help';
        p.textContent = T('group_unavailable');
        p.title = g.reason;
        sec.appendChild(p);
      }
      for (const f of g.fields) sec.appendChild(fieldRow(f));
      if (g.simple) {
        const out = sec.querySelector('.media-field');  // the slider goes after the output choice(s)
        const rows = [...sec.querySelectorAll('.media-field')].filter(r => !(g.fields.find(f => f.key === r.dataset.key) || {}).expert);
        const after = rows[rows.length - 1] || out;
        const sr = simpleRow(g);
        if (after) after.after(sr); else sec.appendChild(sr);
      }
      if (g.available) {
        const tools = toolsRow(g);
        if (tools) sec.appendChild(tools);
      }
      // other modules' settings for this kind (pane "media", section = the group id:
      // the music module's waveform covers under Audio, the books module's covers under Books)
      const mount = document.createElement('div');
      mount.id = `module_settings_fields_media_${g.id}`;
      mount.className = 'settings-compact';
      mount.setAttribute('data-compact', '');
      sec.appendChild(mount);
      root.appendChild(sec);
    }
    if (window.remountSettingsFields) remountSettingsFields('media');
    refresh();
    renderJob(schema.job);
    if (schema.job && (schema.job.running || schema.job.queued)) watchJob();
  }
  S.render = render;

  window.loadMediaSettings = async function () {
    if (window._mediaLoaded) return;
    S.root = document.getElementById('media_settings_root');
    const [schema, s] = await Promise.all([
      fetch('/api/encoding/schema').then(r => r.json()).catch(() => null),
      fetch('/api/state').then(r => r.json()).catch(() => null)]);
    if (S.root && schema && schema.groups) render(schema);
    else if (S.root) S.root.innerHTML = `<p class="text-xs text-gray-500">${esc(T('load_failed'))}</p>`;
    const fc = (s && s.filename_cleanup) || {};
    const el = id => document.getElementById(id);
    if (el('fn_clean_bad')) {
      el('fn_clean_bad').checked = !!fc.bad;
      el('fn_clean_web').checked = !!fc.web;
      el('fn_clean_storage').value = fc.storage || 'windows';
      S.names = JSON.stringify(fileNames());
    }
    if (window.applyFeatureVisibility && S.root) applyFeatureVisibility(S.root.closest('[data-settings-pane]'));
    window._mediaLoaded = true;
  };

  /** @brief The filename cleanup fields' values. */
  function fileNames() {
    const el = id => document.getElementById(id);
    return { bad: el('fn_clean_bad').checked, web: el('fn_clean_web').checked, storage: el('fn_clean_storage').value };
  }

  /** @brief The buffered edits as an /api/update_settings body. */
  S.payload = function () {
    const body = {};
    const kinds = new Set();
    for (const k of S.dirty) {
      if (k.startsWith('media_storage.')) kinds.add(k.split('.')[1]);
      else body[k] = S.values[k];
    }
    if (kinds.size) {
      const ms = {};
      for (const kind of ['image', 'video', 'audio', 'book'])
        ms[kind] = { target: S.values[`media_storage.${kind}.target`], mode: S.values[`media_storage.${kind}.mode`] };
      body.media_storage = ms;
    }
    return { body };
  };

  /** @brief Save the buffered edits. What the server refuses, or what changes during the
   *  save, stays buffered. */
  async function persistMediaSettings() {
    if (!window._mediaLoaded) return { ok: true };
    while (Object.keys(S.sliders).length)
      if (!await applySlider(Object.keys(S.sliders)[0])) return { ok: false, error: T('save_error', { error: T('slider_failed') }) };
    const { body } = S.payload(), sent = [...S.dirty].map(k => [k, JSON.stringify(S.values[k])]);
    const names = document.getElementById('fn_clean_bad') ? fileNames() : null;
    if (names && JSON.stringify(names) !== S.names) body.filename_cleanup = names;
    if (!Object.keys(body).length) return { ok: true };
    const res = await window.postSettings(body);
    if (!res.ok && !res.refused) return { ok: false, error: T('save_error', { error: res.error }) };
    const kept = k => !((k.startsWith('media_storage.') ? 'media_storage' : k) in res.refused);
    for (const [k, v] of sent) if (kept(k) && JSON.stringify(S.values[k]) === v) S.dirty.delete(k);
    if (body.filename_cleanup && kept('filename_cleanup')) S.names = JSON.stringify(names);
    return res.ok ? { ok: true } : { ok: false, error: T('save_error', { error: res.error }) };
  }
  if (window.registerSettingsPersist) window.registerSettingsPersist(persistMediaSettings, 'media');
})();