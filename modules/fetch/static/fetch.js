// The Fetch dialog (fetch_modal.html). Any URL goes to the fetch queue
// (/api/fetch/*), where the fetcher that handles it (gallery-dl, yt-dlp,
// datasets, the page scraper...) downloads it through the normal upload pipeline.
// gallery-dl adds per-site extras, shown only while its module is on
// (/api/gdl/*): paste URL -> "Check fields" discovers the site's metadata fields
// (no download) -> for EACH field pick where it goes (ignore/tags/description/
// regions/custom) -> login and raw options per site.

let _gdlFields = [];   // current site's available fields
let _gdlSite   = "";   // current site's extractor category
let _gdlTargetOpts = null;  // cached <option> HTML for the target dropdowns
let _gdlXmpTokens  = [];    // all XMP tokens, for the per-row datalist typeahead
let _fetchHasGdl   = false; // the gallery-dl fetcher is registered (its module is on)

// pip package of a fetcher that is on but not installed
const _FETCH_PIP = { gallerydl: 'gallery-dl', ytdlp: 'yt-dlp' };
// Texts: modules/fetch/locales (fetch.ui.*).
const _fetchT = (k, p) => _t('fetch.ui.' + k, p);

// Base targets every field can go to. EXIF tags are appended (grouped) and an
// "XMP property..." sentinel is added; picking it reveals a token typeahead.
const _GDL_TARGETS = [
  ['ignore', 'Ignore'],
  ['tags', 'Tags'],
  ['description', 'Description'],
  ['regions', 'Regions (translation/note boxes)'],
];
const _GDL_XMP_SENTINEL = '__xmp__';

/** @brief Build (and cache) the shared <option> markup for a target <select>: the base
 *  targets, an <optgroup> of writable EXIF tags ("exif:<Tag>"), and an "XMP
 *  property..." sentinel. Also caches the flat XMP token list for the datalist.
 */
async function _gdlTargetOptionsHTML() {
  if (_gdlTargetOpts !== null) return _gdlTargetOpts;
  let base = _GDL_TARGETS.map(([v, l]) => `<option value="${v}">${_esc(_t('fetch.ui.target.' + v, null, l))}</option>`).join('');
  let exif = '';
  try {
    const t = await fetch('/api/gdl/targets').then(r => r.json()).catch(() => null);
    for (const g of (t?.exif_groups || [])) {
      const opts = g.tags.map(tag =>
        `<option value="exif:${tag}">${tag}</option>`).join('');
      exif += `<optgroup label="EXIF | ${g.group}">${opts}</optgroup>`;
    }
    for (const g of (t?.xmp_groups || [])) _gdlXmpTokens.push(...(g.tokens || []));
    // one shared datalist for every row's XMP token input
    if (_gdlXmpTokens.length && !document.getElementById('gdl_xmp_tokens')) {
      const dl = document.createElement('datalist');
      dl.id = 'gdl_xmp_tokens';
      dl.innerHTML = _gdlXmpTokens.map(t => `<option value="${t}">`).join('');
      document.body.appendChild(dl);
    }
  } catch (_) { /* EXIF/XMP targets are optional; base targets still work */ }
  const xmpOpt = _gdlXmpTokens.length
    ? `<option value="${_GDL_XMP_SENTINEL}">${_esc(_fetchT('xmp_property'))}</option>` : '';
  _gdlTargetOpts = base + exif + xmpOpt;
  return _gdlTargetOpts;
}

function _gdlStatus(msg, kind) {
  const el = document.getElementById('gdl_status');
  if (!el) return;
  el.textContent = msg || '';
  el.className = 'text-xs ' + (kind === 'err' ? 'text-red-400'
    : kind === 'ok' ? 'text-green-400' : 'text-gray-400');
}

// -- fetchers and their per-download options -------------------------------------
// /api/fetch/fetchers: [{id, label, url, available, options:[field], presets, defaults}]
let _fetchers = [];
let _fetchDetected = null;   // {id, label} of the fetcher the URL resolves to (auto)
let _fetchOptVals = {};      // the options being edited, for _fetchOptFor
let _fetchOptFor = '';       // ...which fetcher they belong to
let _fetchPresetTouched = false;
let _fetchSections = null;   // library section ids, for the preset a folder picks

const _fById = id => _fetchers.find(f => f.id === id) || null;

/** @brief True when every [key, allowed] condition holds ("!key" = not in allowed). */
function _fetchCondOk(conds, vals) {
  for (const [key, allowed] of conds || []) {
    const neg = key.startsWith('!');
    const hit = (allowed || []).some(a => String(a) === String(vals[neg ? key.slice(1) : key]));
    if (hit === neg) return false;
  }
  return true;
}

/** @brief Render an options schema into `box` as labelled controls grouped under small
 *  headings; fields whose `show` conditions fail are hidden and re-checked on
 *  every change. Shared by the dialog and Settings > Fetch defaults.
 *  @return a getter for the current values. */
function fetchRenderOptions(box, schema, values, onChange) {
  const vals = Object.assign({}, values);
  box.innerHTML = '';
  const rows = [];
  let group = null;
  for (const f of schema || []) {
    if ((f.group || '') !== group) {
      group = f.group || '';
      if (group) {
        const h = document.createElement('div');
        h.className = 'fetch-opt-group text-[10px] uppercase tracking-wide text-gray-500 pt-2';
        h.textContent = group;
        h.dataset.group = group;
        box.appendChild(h);
      }
    }
    const row = document.createElement('label');
    row.className = 'fetch-opt flex items-start gap-2 text-xs text-gray-300';
    row.dataset.key = f.key;
    row.title = f.help || '';
    const lab = document.createElement('span');
    lab.className = 'w-48 shrink-0 text-gray-400 pt-1';
    lab.textContent = f.label || f.key;
    row.appendChild(lab);
    let input;
    const cls = 'p-1 bg-gray-700 rounded border border-gray-600 text-xs text-white placeholder-gray-500 placeholder:italic';
    if (f.kind === 'select') {
      input = document.createElement('select');
      input.className = cls;
      input.innerHTML = (f.options || []).map(o =>
        `<option value="${_esc(o.value)}">${_esc(o.label)}</option>`).join('');
      input.value = String(vals[f.key] ?? f.default ?? '');
      input.addEventListener('change', () => set(f, input.value));
    } else if (f.kind === 'toggle') {
      input = document.createElement('input');
      input.type = 'checkbox';
      input.className = 'accent-green-600 mt-1.5';
      input.checked = !!(vals[f.key] ?? f.default);
      input.addEventListener('change', () => set(f, input.checked));
    } else if (f.kind === 'textarea') {
      input = document.createElement('textarea');
      input.rows = 2;
      input.className = cls + ' flex-1 font-mono';
      input.value = vals[f.key] ?? f.default ?? '';
      input.addEventListener('input', () => set(f, input.value, true));
    } else {
      input = document.createElement('input');
      input.type = f.kind === 'number' ? 'number' : 'text';
      input.className = cls + ' flex-1';
      input.value = vals[f.key] ?? f.default ?? '';
      input.addEventListener('input', () => set(f, input.value, true));
    }
    if (f.placeholder) input.placeholder = f.placeholder;
    input.dataset.optKey = f.key;
    input.title = f.help || '';
    row.appendChild(input);
    box.appendChild(row);
    rows.push([row, f]);
  }
  function set(f, v, quiet) {
    vals[f.key] = v;
    refresh();
    if (onChange) onChange(vals, f.key, quiet);
  }
  function refresh() {
    const shownGroups = new Set();
    for (const [row, f] of rows) {
      const on = _fetchCondOk(f.show, vals);
      row.classList.toggle('hidden', !on);
      if (on) shownGroups.add(f.group || '');
    }
    box.querySelectorAll('.fetch-opt-group').forEach(h =>
      h.classList.toggle('hidden', !shownGroups.has(h.dataset.group)));
  }
  refresh();
  return () => Object.assign({}, vals);
}

/** @brief The fetcher the options are for: the one picked, else the URL's. */
function _fetchEffective() {
  const pick = document.getElementById('fetch_fetcher')?.value || '';
  return pick || (_fetchDetected && _fetchDetected.id) || '';
}

/** @brief The library section a folder (template) is in: music, movies... or ''. */
function _fetchSectionOf(folder) {
  const parts = String(folder || '').split('/').filter(Boolean);
  const ids = _fetchSections || [];
  if (parts.length && ids.includes(parts[0])) return parts[0];
  if (parts.length > 2 && parts[0] === 'users' && ids.includes(parts[2])) return parts[2];
  return '';
}

/** @brief Draw the options of the effective fetcher (keeping edits for the same one). */
function _fetchShowOptions() {
  const fid = _fetchEffective();
  const f = _fById(fid);
  const box = document.getElementById('fetch_opts');
  const psel = document.getElementById('fetch_preset');
  const save = document.getElementById('fetch_save_defaults');
  if (!box) return;
  // gallery-dl's own site parts follow the effective fetcher
  _fetchShowGdl(_fetchHasGdl && (fid === 'gallerydl' || !fid));
  if (!f || !(f.options || []).length) {
    box.innerHTML = f ? `<p class="text-[10px] text-gray-600">${_esc(_fetchT('no_options', { name: f.label }))}</p>` : '';
    psel.classList.add('hidden'); psel.previousElementSibling?.classList.add('hidden');
    save.classList.add('hidden');
    document.getElementById('fetch_preset_help').textContent = '';
    _fetchOptFor = fid; _fetchOptVals = {};
    return;
  }
  if (_fetchOptFor !== fid) {
    _fetchOptFor = fid;
    _fetchOptVals = Object.assign({}, f.defaults || {});
    _fetchPresetTouched = false;
  }
  const presets = f.presets || [];
  psel.innerHTML = '<option value="">Custom</option>' +
    presets.map(p => `<option value="${_esc(p.id)}">${_esc(p.label)}</option>`).join('');
  psel.classList.toggle('hidden', !presets.length);
  psel.previousElementSibling?.classList.toggle('hidden', !presets.length);
  save.classList.remove('hidden');
  // a download into a library section starts from that section's preset (a song into Music)
  if (!_fetchPresetTouched) {
    const sec = _fetchSectionOf(document.getElementById('gdl_folder').value);
    const p = sec && presets.find(x => (x.sections || []).includes(sec));
    if (p) { Object.assign(_fetchOptVals, p.values || {}); psel.value = p.id; }
  }
  _fetchRedrawOptions();
}

function _fetchRedrawOptions() {
  const f = _fById(_fetchOptFor);
  const box = document.getElementById('fetch_opts');
  if (!f || !box) return;
  fetchRenderOptions(box, f.options, _fetchOptVals, vals => {
    _fetchOptVals = vals;
    // a hand edit leaves the preset: show Custom unless the values still match it
    const psel = document.getElementById('fetch_preset');
    const p = (f.presets || []).find(x => x.id === psel.value);
    if (p && Object.entries(p.values || {}).some(([k, v]) => String(vals[k]) !== String(v))) psel.value = '';
    _fetchPresetTouched = true;
    _fetchPresetHelp();
  });
  _fetchPresetHelp();
}

function _fetchPresetHelp() {
  const f = _fById(_fetchOptFor);
  const id = document.getElementById('fetch_preset').value;
  const p = f && (f.presets || []).find(x => x.id === id);
  document.getElementById('fetch_preset_help').textContent = p ? (p.help || '') : '';
}

function fetchPresetChanged() {
  const f = _fById(_fetchOptFor);
  const id = document.getElementById('fetch_preset').value;
  const p = f && (f.presets || []).find(x => x.id === id);
  _fetchPresetTouched = true;
  if (p) Object.assign(_fetchOptVals, p.values || {});
  _fetchRedrawOptions();
}

function fetchFetcherChanged() {
  _fetchShowOptions();
}

function fetchFolderChanged() {
  if (!_fetchPresetTouched) _fetchShowOptions();
}

async function fetchSaveDefaults() {
  const fid = _fetchOptFor;
  if (!fid) return;
  const r = await fetch('/api/fetch/defaults', { method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ fetcher: fid, values: _fetchOptVals }) })
    .then(x => x.json()).catch(() => null);
  if (r && r.success) {
    const i = _fetchers.findIndex(f => f.id === fid);
    if (i >= 0) _fetchers[i] = r.fetcher;
    _gdlStatus(_fetchT('defaults_saved', { name: r.fetcher.label }), 'ok');
  } else {
    _gdlStatus((r && r.error) || _fetchT('defaults_failed'), 'err');
  }
}

/** @brief Show / hide the gallery-dl-only parts of the dialog. */
function _fetchShowGdl(on) {
  document.querySelectorAll('#gdl_modal [data-fetcher-only="gallerydl"]').forEach(el => {
    if (el.id === 'gdl_mapping') { if (!on) el.classList.add('hidden'); }   // shown by Check fields
    else el.classList.toggle('hidden', !on);
  });
}

async function gdlOpen() {
  const modal = document.getElementById('gdl_modal');
  if (!modal) return;
  modal.classList.remove('hidden');
  _gdlStatus('');
  const f = document.getElementById('gdl_folder');
  if (!f.value) { try { f.value = localStorage.getItem('gdl_folder') || ''; } catch (_) {} }
  // which fetchers this server has: the dialog works with any of them
  const [fr, sr] = await Promise.all([
    fetch('/api/fetch/fetchers').then(r => r.json()).catch(() => null),
    _fetchSections ? null : fetch('/api/sections').then(r => r.json()).catch(() => null)]);
  if (sr) _fetchSections = (sr.sections || []).map(x => x.id);
  _fetchers = ((fr && fr.fetchers) || []).filter(x => x.url !== false);
  _fetchHasGdl = _fetchers.some(x => x.id === 'gallerydl');
  const on = _fetchers.filter(x => x.available);
  const off = _fetchers.filter(x => !x.available);
  document.getElementById('fetch_fetchers').textContent =
    on.length ? _fetchT('fetchers', { list: on.map(x => x.label || x.id).join(', ') }) : '';
  const miss = document.getElementById('gdl_missing');
  miss.innerHTML = (on.length ? '' : _esc(_fetchT('none_available')) + ' ') +
    off.map(x => _esc(_fetchT('not_installed', { name: x.label || x.id })) +
      (_FETCH_PIP[x.id] ? ' ' + _fetchT('pip_hint', { cmd: `<code class="bg-gray-900 px-1 rounded">pip install ${_FETCH_PIP[x.id]}</code>` }) : '') + '.')
      .join(' ');
  miss.classList.toggle('hidden', !miss.innerHTML);
  const sel = document.getElementById('fetch_fetcher');
  const keep = sel.value;
  sel.innerHTML = `<option value="">${_esc(_fetchT('automatic'))}</option>` +
    on.map(x => `<option value="${_esc(x.id)}">${_esc(x.label || x.id)}</option>`).join('');
  sel.value = on.some(x => x.id === keep) ? keep : '';
  _fetchShowOptions();
  gdlQueueStartPolling();
}

/** @brief The first URL in the dialog (the single box, else the list). */
function _fetchFirstUrl() {
  const single = document.getElementById('gdl_url').value.trim();
  if (single) return single;
  return (document.getElementById('gdl_urls').value.split('\n').map(x => x.trim()).filter(Boolean)[0]) || '';
}

/** @brief Under the URL box: the fetcher that will take it. */
async function _fetchShowWho(url) {
  const el = document.getElementById('fetch_url_who');
  if (!el) return null;
  if (!url) { el.textContent = ''; _fetchDetected = null; _fetchShowOptions(); return null; }
  const w = await fetch('/api/fetch/which', { method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ target: url }) }).then(r => r.json()).catch(() => null);
  _fetchDetected = w && w.id ? { id: w.id, label: w.label } : null;
  el.className = 'text-[10px] mt-1 ' + (w && w.label ? 'text-gray-500' : 'text-amber-400');
  el.textContent = w && w.label ? _fetchT('fetched_with', { name: w.label }) : _fetchT('no_fetcher_url');
  _fetchShowOptions();
  return w;
}

/** @brief Jump to a fetch settings tab (default: Fetch sites - per-site mapping/login/options). */
async function gdlOpenSettings(tab = 'module_gdl_sites') {
  document.getElementById('gdl_modal').classList.add('hidden');
  await openSettings(tab);
  // the module tab button also fires the event that renders the pane
  document.querySelector(`[data-settings-tab="${tab}"]`)?.click();
}

/** @brief Guess a sensible default target for a field the first time a site is seen. */
function _gdlGuessTarget(field) {
  const f = field.toLowerCase();
  if (/(^|[._])notes?$/.test(f)) return 'regions';         // e621-style boxes
  if (/tag/.test(f)) return 'tags';
  if (/desc|caption|title|body|comment/.test(f)) return 'description';
  return 'ignore';
}

/** @brief One mapping row: "<field>  ->  [target dropdown] [xmp token | tag prefix]".
 *  `chosen` is the saved target. A target of "xmp:<Token>" selects the "XMP
 *  property..." sentinel and pre-fills the token input; on save the input's
 *  value is re-prefixed with "xmp:". Shared by the fetch modal and the
 *  Settings > Fetch sites tab (gdl_sites.js).
 */
function _gdlFieldRow(field, chosen, optsHTML) {
  const isXmp = typeof chosen === 'string' && chosen.startsWith('xmp:');
  const isTags = chosen === 'tags' || (typeof chosen === 'string' && chosen.startsWith('tags:'));
  const row = document.createElement('div');
  row.className = 'gdl-map-row flex items-center gap-2 py-0.5';
  row.dataset.field = field;
  row.innerHTML =
    `<code class="flex-1 text-xs text-gray-300 truncate" title="${_esc(field)}">${_esc(field)}</code>` +
    `<select data-field="${_esc(field)}"
       class="gdl-map-sel w-52 p-1 bg-gray-700 rounded border border-gray-600 text-xs text-white">
       ${optsHTML}</select>` +
    `<input class="gdl-xmp-tok w-52 p-1 bg-gray-700 rounded border border-gray-600 text-xs text-white font-mono hidden"
       list="gdl_xmp_tokens" placeholder="Xmp.dc.creator">` +
    `<input class="gdl-tag-pfx w-28 p-1 bg-gray-700 rounded border border-gray-600 text-xs text-white font-mono hidden"
       title="${_esc(_fetchT('prefix_title'))}" placeholder="${_esc(_fetchT('prefix'))}">`;
  const sel = row.querySelector('select');
  const tok = row.querySelector('.gdl-xmp-tok');
  const pfx = row.querySelector('.gdl-tag-pfx');
  // reveal the right extra input for the current target
  sel.addEventListener('change', () => {
    tok.classList.toggle('hidden', sel.value !== _GDL_XMP_SENTINEL);
    pfx.classList.toggle('hidden', sel.value !== 'tags');
  });
  if (isXmp) {
    sel.value = _GDL_XMP_SENTINEL;
    tok.value = chosen.slice('xmp:'.length);
    tok.classList.remove('hidden');
  } else if (isTags) {
    sel.value = 'tags';                              // base option carries the prefix separately
    pfx.value = chosen.startsWith('tags:') ? chosen.slice('tags:'.length) : '';
    pfx.classList.remove('hidden');
  } else {
    sel.value = chosen;
    if (sel.value !== chosen) sel.value = 'ignore';  // saved target no longer offered
  }
  return row;
}

/** @brief Target to show for a field: its saved one; for a site with no mapping yet,
 *  a guess. A site that HAS a mapping keeps unmapped fields ignored (they were
 *  ignored on purpose - don't re-guess them every time).
 */
function _gdlTargetFor(field, saved) {
  if (saved[field]) return saved[field];
  return Object.keys(saved).length ? 'ignore' : _gdlGuessTarget(field);
}

/** @brief Build the modal's rows for the current site, skipping hidden fields. */
async function _gdlRenderRows(saved, hidden) {
  const wrap = document.getElementById('gdl_rows');
  wrap.innerHTML = '';
  const optsHTML = await _gdlTargetOptionsHTML();
  const hide = new Set(hidden || []);
  _gdlFields.filter(f => !hide.has(f)).forEach(field =>
    wrap.appendChild(_gdlFieldRow(field, _gdlTargetFor(field, saved), optsHTML)));
}

async function gdlDiscover() {
  const url = document.getElementById('gdl_url').value.trim();
  if (!url) { _gdlStatus(_fetchT('enter_url'), 'err'); return; }
  _gdlStatus(_fetchT('checking'));
  const r = await fetch('/api/gdl/fields', { method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url }) }).then(r => r.json()).catch(() => null);
  if (!r || !r.success) { _gdlStatus(r?.error || _fetchT('fields_failed'), 'err'); return; }

  _gdlFields = r.fields;
  _gdlSite   = r.site;
  document.getElementById('gdl_site').textContent = r.site || _fetchT('unknown');
  const saved = r.mapping || {};
  document.getElementById('gdl_mapping_known').classList.toggle(
    'hidden', Object.keys(saved).length === 0);
  await _gdlRenderRows(saved, r.hidden);
  document.getElementById('gdl_opts').value = (r.opts || []).join('\n');
  _gdlLoadAuth(r.auth || { method: 'none' });
  document.getElementById('gdl_mapping').classList.remove('hidden');
  const hiddenN = (r.hidden || []).length;
  _gdlStatus(_fetchT(hiddenN ? 'fields_known_hidden' : 'fields_known', { n: _gdlFields.length, hidden: hiddenN }), 'ok');
}

// -- auth UI -----------------------------------------------------------------
/** @brief Show only the fields for the chosen method. */
function gdlAuthMethodChange() {
  const m = document.getElementById('gdl_auth_method').value;
  document.getElementById('gdl_auth_userpass').classList.toggle('hidden', m !== 'userpass');
  document.getElementById('gdl_auth_cookies').classList.toggle('hidden', m !== 'cookies_text');
  document.getElementById('gdl_auth_browser').classList.toggle('hidden', m !== 'cookies_browser');
}

/** @brief Populate from the redacted auth the server returned. Secrets aren't sent
 *  back, so we show a note that they're on file instead of prefilling them.
 */
function _gdlLoadAuth(a) {
  document.getElementById('gdl_auth_method').value = a.method || 'none';
  document.getElementById('gdl_auth_user').value = a.username || '';
  document.getElementById('gdl_auth_pass').value = '';
  document.getElementById('gdl_auth_pass').placeholder = _fetchT(a.has_password ? 'password_on_file' : 'password');
  document.getElementById('gdl_auth_cookies_text').value = '';
  document.getElementById('gdl_auth_cookies_state').textContent =
    a.has_cookies ? _fetchT('cookies_on_file') : '';
  if (a.browser) document.getElementById('gdl_auth_browser_sel').value = a.browser;
  gdlAuthMethodChange();
}

async function gdlPasteCookies() {
  try {
    const text = await navigator.clipboard.readText();
    if (text) {
      document.getElementById('gdl_auth_cookies_text').value = text;
      document.getElementById('gdl_auth_cookies_state').textContent =
        _fetchT('pasted', { n: text.length });
    }
  } catch (e) {
    document.getElementById('gdl_auth_cookies_state').textContent =
      _fetchT('clipboard_blocked');
  }
}

/** @brief Resolve the URL's site without a network fetch/discovery, so login can be
 *  saved before the first field check (required for login-only sites). Caches
 *  onto _gdlSite and pre-loads any saved auth for that site.
 *  Called on URL blur: resolve the site (no network) and prefill any saved
 *  login for it, so a login-only site shows its auth before Check fields.
 */
async function gdlUrlChanged() {
  _gdlSite = '';                                   // force re-resolve for new URL
  const url = _fetchFirstUrl();
  const who = await _fetchShowWho(url);
  if (!url || !_fetchHasGdl || (who && who.id && who.id !== 'gallerydl')) return;
  const r = await fetch('/api/gdl/site', { method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url }) }).then(r => r.json()).catch(() => null);
  if (r && r.success) {
    _gdlSite = r.site;
    const siteEl = document.getElementById('gdl_site');
    if (siteEl) siteEl.textContent = r.site || _fetchT('unknown');
    const authSiteEl = document.getElementById('gdl_auth_site');
    if (authSiteEl) authSiteEl.textContent = r.site ? '- ' + r.site : '';
    _gdlLoadAuth(r.auth || { method: 'none' });
    const optsEl = document.getElementById('gdl_opts');
    if (optsEl && (r.opts || []).length) optsEl.value = (r.opts || []).join('\n');
  }
}

async function _gdlResolveSite() {
  if (_gdlSite) return _gdlSite;
  const url = document.getElementById('gdl_url').value.trim();
  if (!url || !_fetchHasGdl) return '';
  const r = await fetch('/api/gdl/site', { method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url }) }).then(r => r.json()).catch(() => null);
  if (r && r.success) {
    _gdlSite = r.site;
    const siteEl = document.getElementById('gdl_site');
    if (siteEl) siteEl.textContent = r.site || _fetchT('unknown');
    return r.site;
  }
  return '';
}

async function gdlSaveAuth() {
  if (!_gdlSite) {
    // No successful check yet - resolve the site straight from the URL so an
    // API/login-only site can have credentials saved first, then checked.
    await _gdlResolveSite();
  }
  if (!_gdlSite) {
    _gdlStatus(_fetchT('enter_valid_url'), 'err');
    return;
  }
  const m = document.getElementById('gdl_auth_method').value;
  const auth = { method: m };
  if (m === 'userpass') {
    auth.username = document.getElementById('gdl_auth_user').value.trim();
    const p = document.getElementById('gdl_auth_pass').value;
    if (p) auth.password = p;          // blank = keep existing on file
  } else if (m === 'cookies_text') {
    const t = document.getElementById('gdl_auth_cookies_text').value;
    if (t.trim()) auth.cookies_text = t;   // blank = keep what's on file (it is never sent back to prefill)
  } else if (m === 'cookies_browser') {
    auth.browser = document.getElementById('gdl_auth_browser_sel').value;
  }
  const payload = { site: _gdlSite, auth };
  // Only send a mapping if rows are actually on screen; otherwise the server
  // keeps whatever mapping is already saved for this site.
  if (document.querySelector('#gdl_rows .gdl-map-sel')) payload.mapping = _gdlCurrentMapping();
  const r = await fetch('/api/gdl/config', { method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload) })
    .then(r => r.json()).catch(() => null);
  _gdlStatus(r?.success ? _fetchT('login_saved') : _t('errors.save_failed'),
             r?.success ? 'ok' : 'err');
}

/** @brief Read {field: target} from the rows under `root` (default: the modal).
 *  "ignore" is sent explicitly: the server MERGES mappings, so a field that
 *  isn't mentioned keeps its saved target.
 */
function _gdlCurrentMapping(root) {
  const out = {};
  (root || document.getElementById('gdl_rows')).querySelectorAll('.gdl-map-sel').forEach(sel => {
    const field = sel.dataset.field;
    if (!sel.value || sel.value === 'ignore') { out[field] = 'ignore'; return; }
    if (sel.value === _GDL_XMP_SENTINEL) {
      const tok = sel.parentElement.querySelector('.gdl-xmp-tok');
      const t = (tok?.value || '').trim();
      out[field] = t ? 'xmp:' + t : 'ignore';
    } else if (sel.value === 'tags') {
      // a non-empty prefix input turns "tags" into "tags:<prefix>"
      const p = (sel.parentElement.querySelector('.gdl-tag-pfx')?.value || '').trim();
      out[field] = p ? 'tags:' + p : 'tags';
    } else {
      out[field] = sel.value;
    }
  });
  return out;
}

async function gdlSaveMapping() {
  if (!_gdlSite) { _gdlStatus(_fetchT('check_first'), 'err'); return; }
  const r = await fetch('/api/gdl/config', { method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ site: _gdlSite, mapping: _gdlCurrentMapping(),
      opts: document.getElementById('gdl_opts').value }) })
    .then(r => r.json()).catch(() => null);
  _gdlStatus(r?.success ? _fetchT('mapping_saved') : _t('errors.save_failed'), r?.success ? 'ok' : 'err');
}

async function gdlFetch() {
  // Prefer the multi-URL textarea; fall back to the single discovery URL.
  const multi = document.getElementById('gdl_urls').value
    .split('\n').map(s => s.trim()).filter(Boolean);
  const single = document.getElementById('gdl_url').value.trim();
  const urls = multi.length ? multi : (single ? [single] : []);
  if (!urls.length) { _gdlStatus(_fetchT('enter_one_url'), 'err'); return; }
  const folder = document.getElementById('gdl_folder').value.trim();
  try { localStorage.setItem('gdl_folder', folder); } catch (_) {}
  // If a mapping is on screen, persist it so this fetch uses the latest
  // choice. Without rows (URL pasted, Check fields skipped) there is nothing
  // to save - saving here used to wipe the site's stored mapping.
  if (_fetchHasGdl && _gdlSite && document.querySelector('#gdl_rows .gdl-map-sel')) await gdlSaveMapping();

  // the fetcher picked (none: by URL) and this download's options for it
  const fetcher = document.getElementById('fetch_fetcher').value || '';
  const options = _fetchOptFor && _fetchOptFor === _fetchEffective() ? _fetchOptVals : {};
  const btn = document.getElementById('gdl_fetch_btn');
  btn.disabled = true; btn.classList.add('opacity-50');
  const r = await fetch('/api/fetch/add', { method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ targets: urls, folder, fetcher, options }) }).then(r => r.json()).catch(() => null);
  btn.disabled = false; btn.classList.remove('opacity-50');

  if (!r || !r.success) { _gdlStatus(r?.error || _fetchT('queue_failed'), 'err'); return; }
  let msg = _tn('fetch.ui.added', r.added);
  const none = Object.entries(r.fetchers || {}).filter(([, who]) => !who).map(([t]) => t);
  if (none.length) msg += ' ' + _fetchT('no_fetcher_for', { what: none.length === 1 ? none[0] : _fetchT('n_of_them', { n: none.length }) });
  if (document.getElementById('gdl_watch').checked) {
    const every_h = Math.max(1, parseFloat(document.getElementById('gdl_watch_h').value) || 24);
    const w = await fetch('/api/fetch/watch', { method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ targets: urls, folder, every_h, queued_now: true, fetcher, options }) })
      .then(r => r.json()).catch(() => null);
    msg += ' ' + (w?.success ? _fetchT('watching', { n: w.added, h: every_h }) : _fetchT('watch_failed'));
  }
  _gdlStatus(msg, none.length ? 'err' : 'ok');
  document.getElementById('gdl_urls').value = '';
  gdlQueueRefresh();
}

// -- download queue ----------------------------------------------------------
let _gdlQueueTimer = null;

function gdlQueueStartPolling() {
  gdlQueueRefresh();
  if (_gdlQueueTimer) return;
  // Poll while the modal is open; stop when it's hidden to avoid idle traffic.
  _gdlQueueTimer = setInterval(() => {
    if (document.getElementById('gdl_modal').classList.contains('hidden')) {
      clearInterval(_gdlQueueTimer); _gdlQueueTimer = null; return;
    }
    gdlQueueRefresh();
  }, 2000);
}

async function gdlQueueRefresh() {
  const r = await fetch('/api/fetch/queue').then(r => r.json()).catch(() => null);
  if (!r || !r.success) return;
  const counts = {};
  (r.queue||[]).forEach(it => { counts[it.status]=(counts[it.status]||0)+1; });
  document.getElementById('gdl_q_counts').textContent =
    Object.keys(counts).length
      ? '| ' + Object.entries(counts).map(([k, v]) => `${v} ${_fetchStatus(k)}`).join(', ')
      : '';
  const wrap = document.getElementById('gdl_queue');
  const _items = r.queue || [];
  if (!_items.length) {
    wrap.innerHTML = `<div class="text-gray-600 text-[10px]">${_esc(_fetchT('modal.nothing_queued'))}</div>`;
    return;
  }
  wrap.innerHTML = _items.map(_gdlQueueRow).join('');
}

/** @brief A queue status (pending, done, ...) in the page language. */
const _fetchStatus = s => _t('fetch.ui.status.' + s, null, s);

const _GDL_STATUS_COLOR = {
  pending: 'text-gray-400', downloading: 'text-amber-400',
  done: 'text-green-400', error: 'text-red-400', canceled: 'text-gray-500',
};

function _gdlQueueRow(it) {
  const color = _GDL_STATUS_COLOR[it.status] || 'text-gray-400';
  // progress: "12 / 47" once total is known, else just the running count
  const prog = it.total ? `${it.downloaded} / ${it.total}`
             : (it.downloaded ? `${it.downloaded}` : '');
  const stopabble = it.status === 'pending' || it.status === 'downloading';
  const rerunnable = it.status === 'done' || it.status === 'error' || it.status === 'canceled';
  const err = it.error ? `<div class="text-[10px] text-red-400 truncate" title="${_esc(it.error)}">${_esc(it.error)}</div>` : '';
  const where = it.folder ? `<div class="text-[10px] text-gray-500 truncate" title="${_esc(it.folder)}">→ ${_esc(it.folder)}</div>` : '';
  return `<div class="flex items-center gap-2 bg-gray-900/40 rounded px-2 py-1">
    <div class="flex-1 min-w-0">
      <div class="truncate text-gray-300" title="${_esc(it.target||it.url)}">${_esc(it.target||it.url)}${
        it.fetcher ? ` <span class="text-[10px] text-gray-500">(${_esc((_fById(it.fetcher) || {}).label || it.fetcher)})</span>` : ''}</div>
      ${where}${err}
    </div>
    <span class="${color} whitespace-nowrap">${_esc(_fetchStatus(it.status))}</span>
    <span class="text-gray-500 whitespace-nowrap w-16 text-right">${prog}</span>
    ${stopabble ? `<button onclick="gdlQueueCancel(${it.id})"
       class="text-[10px] text-gray-500 hover:text-red-400">${_esc(_t('common.cancel'))}</button>`
     : rerunnable ? `<button onclick="gdlQueueRetry(${it.id})"
       class="text-[10px] text-gray-500 hover:text-sky-400">${_esc(_t('common.retry'))}</button>`
     : '<span class="w-10"></span>'}
  </div>`;
}

if (typeof window._esc !== 'function') {
  window._esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

async function gdlQueueCancel(id) {
  await fetch('/api/fetch/cancel', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({id}) }).catch(() => {});
  gdlQueueRefresh();
}

async function gdlQueueRetry(id) {
  await fetch('/api/fetch/add', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({retry_id:id}) }).catch(() => {});
  gdlQueueRefresh();
}

async function gdlQueueClear() {
  await fetch('/api/fetch/clear', { method: 'POST' }).catch(() => {});
  gdlQueueRefresh();
}

// -- Settings > Watched fetches ----------------------------------------------
// Pane element: #settings_pane_module_fetch_watch (created by static/modules.js).
(function () {
  const $ = (id) => document.getElementById(id);
  const post = (url, body) => fetch(url, { method: 'POST',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) })
    .then(r => r.json()).catch(() => null);

  function when(ts) {
    if (!ts) return _fetchT('never');
    const d = new Date(ts * 1000);
    return d.toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' });
  }

  async function render() {
    const pane = $('settings_pane_module_fetch_watch');
    if (!pane) return;
    const r = await fetch('/api/fetch/watch').then(x => x.json()).catch(() => null);
    const ws = (r && r.watches) || [];
    pane.innerHTML = `
<p class="text-xs text-gray-400 mb-2">${_esc(_fetchT('watch_intro'))}</p>
${ws.length ? '' : `<p class="text-xs text-gray-600">${_esc(_fetchT('no_watches'))}</p>`}
<div class="space-y-1 text-xs">${ws.map(w => `
<div class="flex items-center gap-2 bg-gray-900/40 rounded px-2 py-1" data-id="${w.id}">
  <input type="checkbox" class="fw-on accent-green-600" ${w.enabled ? 'checked' : ''} title="${_esc(_fetchT('enabled'))}">
  <div class="flex-1 min-w-0">
    <div class="truncate text-gray-300" title="${_esc(w.target)}">${_esc(w.target)}</div>
    <div class="text-[10px] text-gray-500 truncate">${w.folder ? '→ ' + _esc(w.folder) + ' | ' : ''}
      ${_esc(_fetchT('last_next', { last: when(w.last_run), next: w.enabled ? when(w.last_run + w.every_h * 3600) : '-' }))}</div>
  </div>
  <span class="text-gray-500">${_esc(_fetchT('every'))}</span>
  <input type="number" min="1" step="1" value="${w.every_h}"
    class="fw-h w-16 p-1 bg-gray-700 rounded border border-gray-600 text-xs text-white">
  <span class="text-gray-500">h</span>
  <button class="fw-run text-[10px] text-gray-500 hover:text-sky-400">${_esc(_fetchT('run_now'))}</button>
  <button class="fw-del text-[10px] text-gray-500 hover:text-red-400">${_esc(_t('common.delete'))}</button>
</div>`).join('')}</div>`;
    pane.querySelectorAll('[data-id]').forEach(row => {
      const id = +row.dataset.id;
      row.querySelector('.fw-on').addEventListener('change', async e => {
        await post('/api/fetch/watch', { id, enabled: e.target.checked }); render(); });
      row.querySelector('.fw-h').addEventListener('change', async e => {
        await post('/api/fetch/watch', { id, every_h: e.target.value }); render(); });
      row.querySelector('.fw-run').addEventListener('click', async () => {
        await post('/api/fetch/watch/run', { id }); render(); });
      row.querySelector('.fw-del').addEventListener('click', async () => {
        if (!window.confirm(_fetchT('stop_watch_confirm'))) return;
        await post('/api/fetch/watch/delete', { id }); render(); });
    });
  }

  // -- Settings > Fetch defaults: each fetcher's starting download options -----------
  async function renderDefaults() {
    const pane = $('settings_pane_module_fetch_defaults');
    if (!pane) return;
    const r = await fetch('/api/fetch/fetchers').then(x => x.json()).catch(() => null);
    const fs = ((r && r.fetchers) || []).filter(f => (f.options || []).length);
    pane.innerHTML = `<p class="text-xs text-gray-400 mb-3">${_esc(_fetchT('defaults_intro'))}</p>` +
      (fs.length ? '' : `<p class="text-xs text-gray-600">${_esc(_fetchT('no_defaults'))}</p>`) +
      fs.map(f => `<section class="mb-4 border border-gray-700 rounded p-2" data-fetcher="${_esc(f.id)}">
        <div class="flex items-center gap-2 mb-1">
          <h3 class="text-sm font-bold text-green-400 flex-1">${_esc(f.label)}${f.available ? '' :
            ` <span class="text-[10px] text-amber-400 font-normal">${_esc(_fetchT('not_installed_short'))}</span>`}</h3>
          <button class="fd-reset text-[10px] text-gray-500 hover:text-gray-300">${_esc(_fetchT('reset'))}</button>
          <button class="fd-save text-[10px] bg-gray-700 hover:bg-gray-600 px-2 py-1 rounded">${_esc(_t('common.save'))}</button>
        </div>
        <div class="fd-opts space-y-1"></div>
        <p class="fd-msg text-[10px] text-gray-500"></p></section>`).join('');
    fs.forEach(f => {
      const sec = pane.querySelector(`section[data-fetcher="${CSS.escape(f.id)}"]`);
      const get = fetchRenderOptions(sec.querySelector('.fd-opts'), f.options, f.defaults);
      const msg = t => { sec.querySelector('.fd-msg').textContent = t; };
      sec.querySelector('.fd-save').addEventListener('click', async () => {
        const res = await post('/api/fetch/defaults', { fetcher: f.id, values: get() });
        msg(res && res.success ? _t('common.saved') : ((res && res.error) || _fetchT('could_not_save')));
      });
      sec.querySelector('.fd-reset').addEventListener('click', async () => {
        await post('/api/fetch/defaults', { fetcher: f.id, reset: true });
        renderDefaults();
      });
    });
  }
  window.fetchRenderDefaults = renderDefaults;

  document.addEventListener('module-settings-tab', ev => {
    if (ev.detail === 'fetch_watch') render();
    if (ev.detail === 'fetch_defaults') renderDefaults();
  });
})();