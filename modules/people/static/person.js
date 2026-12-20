// Person editor (controls pane "Person" tab): bio / body fields, appearances,
// relationships, tag suggestions, and the T-pose / mesh estimate buttons.
// -- Person editor: unified body/bio fields + T-pose/mesh estimation ----------
// Bio fields that render as a specific input type; everything else is short text.
const _DATE_FIELDS = ['birthday', 'death_date'];
const _MULTILINE_FIELDS = ['notes'];
const _CHOICE_FIELDS = { gender: ['', 'male', 'female'] };
let _peopleDirectory = [];   // {uuid,name,cluster_id}, loaded once for typeahead
// Texts: modules/people/locales (people.ui.person.*); field / relation names fall back to the key.
const _personT = (k, p) => _t('people.ui.person.' + k, p);
const _personH = s => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');
const _personField = k => _t('people.ui.field.' + k, null, k.replace(/_/g, ' '));

async function _loadDirectory() {
  if (_peopleDirectory.length) return _peopleDirectory;
  const d = await (await fetch('/api/persons/directory')).json();
  _peopleDirectory = d.people || [];
  return _peopleDirectory;
}

// Which cluster's editor is currently shown in the right-pane Person tab.
let _openPersonCid = null;

/** @brief Open a person: take over the centre pane with their body mesh (+ appearance
 *  scrub bar) and fill the right-pane "Person" tab with the editor. Clicking the
 *  same person again while it's open closes back to the image view.
 */
async function openPerson(cid) {
  if (_openPersonCid === cid && typeof mediaMode !== 'undefined' && mediaMode === 'person') {
    if (typeof setMediaMode === 'function') setMediaMode('image');
    _openPersonCid = null;
    return;
  }
  const body = document.getElementById('person_editor_body');
  if (body) body.innerHTML = '<div class="text-xs text-gray-500">' + _personH(_t('common.loading')) + '</div>';
  const [d] = await Promise.all([
    (await fetch('/api/persons/' + cid)).json(), _loadDirectory()]);
  if (!d.success) {
    if (body) body.innerHTML = '<div class="text-xs text-red-400">' + (d.error || _personH(_t('errors.failed'))) + '</div>';
    return;
  }
  _openPersonCid = cid;
  // Centre pane: 3D mesh + scrub bar. This also switches the right pane to the
  // Person tab via setMediaMode('person').
  if (window.personView) window.personView.open(cid, d.person);
  // Right pane: the editor.
  _renderPersonEditor(cid, d);
  _personTop(cid, d.person);
}

let _personShown = null;     // the open person's record, as the editor's top shows it
/** @brief The open person in the editor's top (gallery.js showEditorSubject): their own tags
 *  and their notes, as the Person tab has them. */
function _personTop(cid, p) {
  if (typeof showEditorSubject !== 'function' || _openPersonCid !== cid) return;
  _personShown = p;
  showEditorSubject({
    owner: 'people', gate: 'tab.faces', kind: _t('people.controls_tabs.person'), title: p.name || _personT('unnamed'),
    fields: [{ key: 'tags', label: _personField('tags'), value: ((_personLists[cid] || {}).tags || []).join(', '), save: async text => {
      const before = _personLists[cid].tags;
      _personLists[cid].tags = [...new Set(text.split(',').map(t => t.trim()).filter(Boolean))];
      const ok = await _savePersonList(cid, 'tags', true);
      if (!ok) { _personLists[cid].tags = before; _renderPersonList(cid, 'tags'); }
      return ok;
    } }, { key: 'notes', label: _personField('notes'), value: p.bio.notes, rows: 4, save: async text => {
      const ok = await _postPersonField(cid, { section: 'bio', key: 'notes', value: text });
      const box = ok && document.querySelector('#person_editor_body [data-bio="notes"]');
      if (box && _openPersonCid === cid) box.value = text;
      if (ok) p.bio.notes = text;
      return ok;
    } }],
  });
}

/** @brief Save one field of a person. @return whether the server kept it. */
async function _postPersonField(cid, body) {
  const r = await fetch('/api/persons/' + cid + '/field', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    .then(x => x.json()).catch(() => null);
  return !!(r && r.success);
}

/** @brief Build the person editor markup into the right-pane Person tab body. */
function _renderPersonEditor(cid, d) {
  const el = document.getElementById('person_editor_body');
  if (!el) return;
  const p = d.person;
  const esc = v => (v || '').replace(/"/g, '&quot;');

  /** @brief Typed person-level bio field. */
  const bioField = k => {
    const label = `<span class="text-[10px] text-gray-400">${_personH(_personField(k))}</span>`;
    if (_DATE_FIELDS.includes(k))
      return `<label class="flex flex-col gap-0.5">${label}
        <input type="date" value="${esc(p.bio[k])}"
               onchange="savePersonField(${cid},'bio','${k}',this.value,null)"
               class="p-1 bg-gray-700 rounded border border-gray-600 text-xs text-white"></label>`;
    if (_MULTILINE_FIELDS.includes(k))
      return `<label class="flex flex-col gap-0.5 col-span-2">${label}
        <textarea rows="3" data-bio="${k}" onchange="savePersonField(${cid},'bio','${k}',this.value,null)"
               class="p-1 bg-gray-700 rounded border border-gray-600 text-xs text-white">${esc(p.bio[k])}</textarea></label>`;
    if (_CHOICE_FIELDS[k]) {
      const cur = p.bio[k] || '';
      const opts = _CHOICE_FIELDS[k].map(o =>
        `<option value="${o}"${o === cur ? ' selected' : ''}>${o ? _personH(_t('people.ui.choice.' + k + '.' + o, null, o)) : '-'}</option>`).join('');
      return `<label class="flex flex-col gap-0.5">${label}
        <select onchange="savePersonField(${cid},'bio','${k}',this.value,null)"
                class="p-1 bg-gray-700 rounded border border-gray-600 text-xs text-white">${opts}</select></label>`;
    }
    return `<label class="flex flex-col gap-0.5">${label}
      <input value="${esc(p.bio[k])}"
             onchange="savePersonField(${cid},'bio','${k}',this.value,null)"
             class="p-1 bg-gray-700 rounded border border-gray-600 text-xs text-white"></label>`;
  };
  const bioRows = d.bio_fields.map(bioField).join('');

  // Hold each list (aliases, tags) in memory so chip add/remove mutate state
  // directly, then persist the whole list - the same pattern relationships use.
  _personLists[cid] = {};
  (d.list_fields || []).forEach(k => { _personLists[cid][k] = (p.lists[k] || []).slice(); });

  // List fields (aliases, tags) as chip editors (the person's own list, not file tags):
  // one chip per entry with an inline-editable name and an x to remove, plus an
  // adder that splits on comma/Enter. tags additionally gets a suggestions panel.
  const listRows = (d.list_fields || []).map(k => {
    const suggest = (k === 'tags')
      ? `<div id="person_tagsuggest_${cid}" class="mt-1"></div>` : '';
    return `<div class="col-span-2">
        <span class="text-[10px] text-gray-400">${_personH(_personField(k))}</span>
        <div id="person_list_${cid}_${k}" class="mt-0.5"></div>
        <input placeholder="${_personH(_personT('add_list', { name: _personField(k) }))}"
               onkeydown="if(event.key==='Enter'){event.preventDefault();addPersonListItems(${cid},'${k}',this.value);this.value='';}"
               onblur="if(this.value.trim()){addPersonListItems(${cid},'${k}',this.value);this.value='';}"
               class="mt-0.5 w-full p-1 bg-gray-800 rounded border border-gray-600 text-xs text-white">
        ${suggest}
      </div>`;
  }).join('');

  // Hold this person's relationships in memory so add/remove mutate state
  // directly instead of scraping it back off the DOM.
  _relState[cid] = p.relationships || {};
  const singles = new Set(d.single_relations || []);
  const relTree = (d.relation_lines || []).map(line =>
    _renderRelationLine(cid, line, _relState[cid][line] || [], singles.has(line))).join('');

  const flagBanner = (d.date_flags && d.date_flags.length)
    ? `<div class="mt-2 p-1.5 bg-amber-900/40 border border-amber-700 rounded text-[10px] text-amber-200">
         ⚠ ${_personH(_personT('date_flags', { n: d.date_flags.length }))}
       </div>` : '';

  const eras = (p.appearances || []).map(a => {
    const bodyRows = d.body_fields.map(k =>
      `<label class="flex flex-col gap-0.5">
         <span class="text-[10px] text-gray-400">${_personH(_personField(k))}</span>
         <input value="${esc(a.body[k])}"
                onchange="savePersonField(${cid},'body','${k}','${a.id}')"
                class="p-1 bg-gray-700 rounded border border-gray-600 text-xs text-white"></label>`).join('');
    return `<div class="mt-2 pt-2 border-t border-gray-700">
        <div class="text-[11px] text-blue-300 font-bold mb-1">${a.label || a.id}
          <span class="text-gray-500 font-normal">| ${_personH(_personT('photos', { n: a.rel_paths.length }))}</span></div>
        <div class="grid grid-cols-2 gap-1.5">${bodyRows}</div>
        <div class="flex items-center gap-2 mt-2">
          <button onclick="estimatePose(${cid},'${a.id}')"
            class="text-xs bg-sky-700 hover:bg-sky-600 px-2 py-1 rounded font-bold"
            title="${_personH(_personT('tpose_title'))}">
            ${_personH(_personT(a.has_tpose ? 'tpose_again' : 'tpose'))}</button>
          <button onclick="estimateMesh(${cid},'${a.id}')" ${d.mesh_estimator ? '' : 'disabled'}
            class="text-xs bg-sky-700 hover:bg-sky-600 disabled:opacity-40 px-2 py-1 rounded font-bold"
            title="${d.mesh_estimator ? '' : _personH(_personT('no_mesh_estimator'))}">
            ${_personH(_personT(a.has_mesh ? 'mesh_again' : 'mesh'))}</button>
          <button onclick="estimateFaceMesh(${cid},'${a.id}')"
            class="text-xs bg-indigo-700 hover:bg-indigo-600 px-2 py-1 rounded font-bold"
            title="${_personH(d.face_estimator ? _personT('face_via', { name: d.face_estimator_name || _personT('estimator') }) : _personT('face_title'))}">
            ${_personH(_personT(a.has_face_mesh ? 'face_again' : 'face'))}</button>
          <span id="person_status_${cid}_${a.id}" class="text-[10px] text-gray-400"></span>
        </div>
      </div>`;
  }).join('');

  _personFlags[cid] = { favorite: !!p.favorite, hidden: !!p.hidden };
  const head = `<div class="flex items-center gap-2 mb-2">
      <button id="person_fav_${cid}" onclick="togglePersonFav(${cid})"
        title="${_personH(_personT(p.favorite ? 'fav_on' : 'fav_off'))}"
        class="text-lg leading-none ${p.favorite ? 'text-amber-400' : 'text-gray-500 hover:text-amber-300'}">${p.favorite ? '★' : '☆'}</button>
      <span class="flex-1 truncate text-sm font-bold text-gray-100">${(p.name || _personT('unnamed')).replace(/</g, '&lt;')}</span>
      <label class="flex items-center gap-1 text-[11px] text-gray-400 cursor-pointer select-none" data-write-gate="tab.faces"
             title="${_personH(_personT('hidden_title'))}">
        <input type="checkbox" ${p.hidden ? 'checked' : ''} onchange="togglePersonHidden(${cid}, this.checked)"
               class="accent-blue-500"> ${_personH(_personT('hidden'))}</label>
    </div>`;

  el.innerHTML = `${head}
    <div class="grid grid-cols-2 gap-1.5">${bioRows}${listRows}</div>
    <div class="mt-2 pt-2 border-t border-gray-700">
      <div class="text-[11px] text-blue-300 font-bold mb-1">${_personH(_personT('relationships'))}</div>
      <datalist id="peopledir_${cid}">
        ${_peopleDirectory.map(pp => `<option value="${esc(pp.name)}">`).join('')}
      </datalist>
      ${relTree}
    </div>
    ${flagBanner}
    ${eras || '<div class="text-[10px] text-gray-500 mt-2">' + _personH(_personT('no_appearances')) + '</div>'}`;

  // Paint the chip lists now the containers exist, then load tag suggestions.
  (d.list_fields || []).forEach(k => _renderPersonList(cid, k));
  _loadTagSuggestions(cid);
  if (window.CIMFeatures) window.CIMFeatures.apply(el);
}

// Favourite / hidden state of each open person, as the editor last showed it.
let _personFlags = {};

/** @brief Star / unstar the open person for the current user (the star repaints in place). */
async function togglePersonFav(cid) {
  const f = _personFlags[cid] || (_personFlags[cid] = {});
  const d = await CIMPeople.setFavorite({ cluster_id: cid }, !f.favorite).catch(() => null);
  if (!d || !d.success) return;
  f.favorite = d.favorite;
  const b = document.getElementById('person_fav_' + cid);
  if (b) {
    b.textContent = f.favorite ? '★' : '☆';
    b.classList.toggle('text-amber-400', f.favorite);
    b.classList.toggle('text-gray-500', !f.favorite);
  }
  window.dispatchEvent(new CustomEvent('cim:people-changed', { detail: { cluster_id: cid } }));
}

/** @brief Hide / show the open person in people lists and pickers. */
async function togglePersonHidden(cid, hidden) {
  const d = await CIMPeople.setHidden({ cluster_id: cid }, hidden).catch(() => null);
  if (!d || !d.success) return;
  (_personFlags[cid] || (_personFlags[cid] = {})).hidden = d.hidden;
  _peopleDirectory = [];          // the relationship typeahead follows
  window.dispatchEvent(new CustomEvent('cim:people-changed', { detail: { cluster_id: cid } }));
}

// In-memory list fields (aliases, tags) per open person.
let _personLists = {};
// Chosen threshold per person for the tag-suggestions panel; persisted only in
// memory for the session. {mode:'count'|'frac', value:number}.
let _tagSuggestState = {};

/** @brief Render one list field as chips (blue dot, inline-edit, x), styled here so the
 *  person card does not depend on any tag box styling. */
function _renderPersonList(cid, key) {
  const box = document.getElementById('person_list_' + cid + '_' + key);
  if (!box) return;
  const items = (_personLists[cid] && _personLists[cid][key]) || [];
  const esc = v => (v || '').replace(/"/g, '&quot;');
  if (!items.length) {
    box.innerHTML = `<div class="text-[11px] text-gray-600 italic px-1 py-0.5">${_personH(_personT('no_items', { name: _personField(key) }))}</div>`;
    return;
  }
  box.innerHTML = items.map((t, i) =>
    `<div class="flex items-center gap-1.5 px-1.5 py-0.5 mb-0.5 bg-gray-800 border border-gray-700 hover:border-gray-600 rounded text-xs text-gray-200">
       <span class="inline-block w-2 h-2 rounded-full flex-shrink-0 bg-blue-500"></span>
       <input class="flex-1 min-w-0 p-0 text-xs text-gray-200 bg-transparent border-b border-transparent focus:border-gray-500 focus:outline-none"
              value="${esc(t)}" onchange="renamePersonListItem(${cid},'${key}',${i},this.value)">
       <span class="flex-shrink-0 px-0.5 cursor-pointer font-bold leading-none text-gray-400 hover:text-red-400" onclick="removePersonListItem(${cid},'${key}',${i})" title="${_personH(_t('common.remove'))}">✕</span>
     </div>`).join('');
}

/** @brief Save a list as the chips hold it. @param fromTop  the edit was made in the editor's
 *  top, which then needs no redraw. @return whether the server kept it. */
async function _savePersonList(cid, key, fromTop) {
  const value = (_personLists[cid][key] || []).slice();
  const ok = await _postPersonField(cid, { section: 'list', key, value });
  _renderPersonList(cid, key);
  if (key === 'tags') {
    _paintTagSuggestions(cid);                     // grey out newly-added ones
    if (!fromTop && _personShown) _personTop(cid, _personShown);
  }
  return ok;
}

/** @brief Add one or more items (split on comma), case-insensitive dedupe, then persist. */
function addPersonListItems(cid, key, raw) {
  const cur = _personLists[cid][key] || (_personLists[cid][key] = []);
  const have = new Set(cur.map(t => t.toLowerCase()));
  let changed = false;
  (raw || '').split(',').map(s => s.trim()).filter(Boolean).forEach(name => {
    if (!have.has(name.toLowerCase())) { cur.push(name); have.add(name.toLowerCase()); changed = true; }
  });
  if (changed) _savePersonList(cid, key);
}

function renamePersonListItem(cid, key, i, name) {
  const cur = _personLists[cid][key] || [];
  name = (name || '').trim();
  if (i < 0 || i >= cur.length) return;
  if (!name) { cur.splice(i, 1); _savePersonList(cid, key); return; }
  // Merge on collision with a different entry.
  const other = cur.findIndex((t, j) => j !== i && t.toLowerCase() === name.toLowerCase());
  if (other >= 0) cur.splice(i, 1);
  else cur[i] = name;
  _savePersonList(cid, key);
}

function removePersonListItem(cid, key, i) {
  const cur = _personLists[cid][key] || [];
  cur.splice(i, 1);
  _savePersonList(cid, key);
}

// -- Tag suggestions ---------------------------------------------------------
/** @brief Suggestions come from the tags on every image this person appears in. The
 *  server returns each tag with its occurrence count and total tagged images;
 *  the threshold (an absolute count, or a fraction of those images) is applied
 *  here so moving the slider is instant and needs no round-trip.
 */
async function _loadTagSuggestions(cid) {
  const wrap = document.getElementById('person_tagsuggest_' + cid);
  if (!wrap) return;
  wrap.innerHTML = '<div class="text-[10px] text-gray-500">' + _personH(_personT('tags_loading')) + '</div>';
  let d;
  try { d = await (await fetch('/api/persons/' + cid + '/tag_suggestions')).json(); }
  catch (e) { wrap.innerHTML = ''; return; }
  if (!d.success) { wrap.innerHTML = ''; return; }
  _tagSuggestData = _tagSuggestData || {};
  _tagSuggestData[cid] = d;
  if (!_tagSuggestState[cid]) _tagSuggestState[cid] = { mode: 'count', value: 2 };
  _paintTagSuggestions(cid);
}
let _tagSuggestData = {};

function _suggestPasses(s, st, imageTotal) {
  if (st.mode === 'frac') return imageTotal > 0 && (s.count / imageTotal) >= st.value;
  return s.count >= st.value;
}

function _paintTagSuggestions(cid) {
  const wrap = document.getElementById('person_tagsuggest_' + cid);
  const d = _tagSuggestData[cid];
  if (!wrap || !d) return;
  const st = _tagSuggestState[cid];
  const all = d.suggestions || [];
  const imgTotal = d.image_total || 0;
  // Recompute "present" live against in-memory tags so chips grey out on add.
  const have = new Set((_personLists[cid] && _personLists[cid].tags || []).map(t => t.toLowerCase()));
  const maxCount = all.reduce((m, s) => Math.max(m, s.count), 0);

  if (!all.length) {
    wrap.innerHTML = `<div class="text-[10px] text-gray-600 italic">${_personH(_personT('tags_none'))}</div>`;
    return;
  }

  const passing = all.filter(s => _suggestPasses(s, st, imgTotal));
  const addable = passing.filter(s => !have.has(s.tag.toLowerCase()));

  const esc = v => (v || '').replace(/"/g, '&quot;').replace(/</g, '&lt;');
  const chip = s => {
    const present = have.has(s.tag.toLowerCase());
    return `<span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] ${present ? 'bg-gray-800 text-gray-500' : 'bg-gray-700 text-gray-200 cursor-pointer hover:bg-blue-700'}"
        ${present ? `title="${_personH(_personT('tag_present'))}"` : `onclick="addPersonListItems(${cid},'tags',${_jsArg(s.tag)})" title="${_personH(_personT('tag_add'))}"`}>
        ${present ? '' : '<span class="text-blue-300">+</span>'}${esc(s.tag)}
        <span class="text-gray-500">${s.count}</span></span>`;
  };

  // Slider: count mode steps 1..max; fraction mode 0..1. A toggle switches which.
  const sliderMax = st.mode === 'frac' ? 100 : Math.max(1, maxCount);
  const sliderVal = st.mode === 'frac' ? Math.round(st.value * 100) : st.value;
  const thLabel = st.mode === 'frac'
    ? _personT('th_frac', { pct: Math.round(st.value * 100) })
    : _personT('th_count', { n: st.value });

  wrap.innerHTML = `
    <div class="mt-1 pt-1 border-t border-gray-700">
      <div class="flex items-center justify-between mb-1">
        <span class="text-[10px] text-gray-400">${_personH(_personT('suggested_from', { n: imgTotal }))}</span>
        <button onclick="toggleTagSuggestMode(${cid})"
          class="text-[9px] px-1 py-0.5 bg-gray-700 hover:bg-gray-600 rounded">
          ${_personH(_personT(st.mode === 'frac' ? 'mode_frac' : 'mode_count'))}</button>
      </div>
      <div class="flex items-center gap-2 mb-1">
        <input type="range" min="${st.mode === 'frac' ? 1 : 1}" max="${sliderMax}" value="${sliderVal}"
          oninput="setTagSuggestThreshold(${cid}, this.value)"
          class="flex-1 accent-blue-500">
        <span class="text-[10px] text-gray-400 w-28 text-right">${_personH(thLabel)}</span>
      </div>
      <div class="flex flex-wrap gap-1">${passing.map(chip).join('') || '<span class="text-[10px] text-gray-600 italic">' + _personH(_personT('none_above')) + '</span>'}</div>
      ${addable.length ? `<button onclick="addAllSuggestedTags(${cid})"
          class="mt-1 text-[10px] px-2 py-0.5 bg-sky-700 hover:bg-sky-600 rounded font-bold">
          ${_personH(_personT('add_all', { n: addable.length }))}</button>` : ''}
    </div>`;
}

function setTagSuggestThreshold(cid, v) {
  const st = _tagSuggestState[cid];
  v = parseInt(v, 10) || 0;
  st.value = st.mode === 'frac' ? (v / 100) : v;
  _paintTagSuggestions(cid);
}

function toggleTagSuggestMode(cid) {
  const st = _tagSuggestState[cid];
  st.mode = st.mode === 'frac' ? 'count' : 'frac';
  st.value = st.mode === 'frac' ? 0.5 : 2;   // sensible default per mode
  _paintTagSuggestions(cid);
}

function addAllSuggestedTags(cid) {
  const d = _tagSuggestData[cid], st = _tagSuggestState[cid];
  if (!d) return;
  const have = new Set((_personLists[cid].tags || []).map(t => t.toLowerCase()));
  const toAdd = (d.suggestions || [])
    .filter(s => _suggestPasses(s, st, d.image_total || 0))
    .filter(s => !have.has(s.tag.toLowerCase()))
    .map(s => s.tag);
  if (toAdd.length) addPersonListItems(cid, 'tags', toAdd.join(','));
}

// In-memory relationships per open person, so add/remove mutate state directly.
let _relState = {};

/** @brief One relationship line. Single lines (mother/father/spouse) show a single slot:
 *  a filled chip that can only be cleared, or one adder. Multi lines (siblings,
 *  children, ex-spouses, step-family) show all chips plus an always-present adder.
 */
function _renderRelationLine(cid, line, edges, single) {
  const label = _personH(_t('people.ui.relation.' + line, null, line.replace(/_/g, ' ')));
  const chip = (e, i) =>
    `<span class="inline-flex items-center gap-1 px-1.5 py-0.5 bg-gray-700 rounded text-[10px]">
       ${e.uuid ? '' : '<span class="text-gray-500" title="' + _personH(_personT('external')) + '">◇</span>'}
       ${(e.name || '?').replace(/</g, '&lt;')}
       <button onclick="removeRelation(${cid},'${line}',${i})"
               class="text-gray-500 hover:text-red-400">×</button>
     </span>`;
  const adder =
    `<input list="peopledir_${cid}" placeholder="${_personH(_personT('add'))}"
            onkeydown="if(event.key==='Enter'){addRelation(${cid},'${line}',this.value);this.value='';}"
            class="px-1 py-0.5 bg-gray-800 rounded border border-gray-600 text-[10px] text-white w-24">`;
  // A single line shows its one chip OR the adder; multi shows all chips AND the adder.
  const body = single
    ? (edges.length ? chip(edges[0], 0) : adder)
    : edges.map(chip).join('') + adder;
  return `<div class="mb-1.5">
      <div class="flex items-center gap-1 flex-wrap">
        <span class="text-[10px] text-gray-400 w-20">${label}</span>${body}
      </div>
    </div>`;
}

/** @brief Add an edge: match the typed name to a known person, else store as external. */
async function addRelation(cid, line, name) {
  name = (name || '').trim();
  if (!name) return;
  const match = _peopleDirectory.find(p => p.name.toLowerCase() === name.toLowerCase());
  const edge = { uuid: match ? match.uuid : null, name: match ? match.name : name };
  const edges = (_relState[cid][line] || []).slice();
  if (!edges.some(e => e.name.toLowerCase() === edge.name.toLowerCase())) edges.push(edge);
  await _saveRelation(cid, line, edges);
}

async function removeRelation(cid, line, idx) {
  const edges = (_relState[cid][line] || []).slice();
  edges.splice(idx, 1);
  await _saveRelation(cid, line, edges);
}

async function _saveRelation(cid, line, edges) {
  _relState[cid][line] = edges;
  await fetch('/api/persons/' + cid + '/relationship', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ line, edges })
  });
  // Repaint chips and reflect any reciprocal edges written server-side by
  // reloading the record into the right-pane editor (no centre-pane reset).
  const dd = await (await fetch('/api/persons/' + cid)).json();
  if (dd.success) _renderPersonEditor(cid, dd);
}

async function saveListField(cid, key, raw) {
  const value = raw.split(',').map(s => s.trim()).filter(Boolean);
  await fetch('/api/persons/' + cid + '/field', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ section: 'list', key, value })
  });
}

async function savePersonField(cid, section, key, value, appearance_id) {
  if (section === 'body') { appearance_id = value; value = event.target.value; }
  const ok = await _postPersonField(cid, { section, key, value, appearance_id });
  if (ok && section === 'bio' && key === 'notes' && _personShown && _openPersonCid === cid) {
    _personShown.bio.notes = value;
    _personTop(cid, _personShown);
  }
}

async function _personTask(cid, appearanceId, path, label) {
  const s = document.getElementById('person_status_' + cid + '_' + appearanceId);
  if (s) s.textContent = _personT('task_running', { label });
  const d = await (await fetch('/api/persons/' + cid + path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ appearance_id: appearanceId })
  })).json();
  if (s) {
    if (d.success) {
      s.textContent = _personT('task_done', { label });
      s.className = 'text-[10px] text-green-400';
      s.title = '';
    } else {
      const why = d.reason || _personT('task_unavailable', { label });
      s.textContent = why;
      s.className = 'text-[10px] text-amber-400';
      s.title = why;
    }
  }
  // Re-pull the record so the mesh viewer + editor reflect the new tpose/mesh.
  if (d.success) {
    const dd = await (await fetch('/api/persons/' + cid)).json();
    if (dd.success) {
      if (window.personView) window.personView.open(cid, dd.person);
      _renderPersonEditor(cid, dd);
    }
  }
}
const estimatePose = (cid, aid) => _personTask(cid, aid, '/tpose', _personT('task_tpose'));
const estimateMesh = (cid, aid) => _personTask(cid, aid, '/mesh', _personT('task_mesh'));
/** @brief After estimating a face mesh, flip the viewer to Face mode so the result shows
 *  without the user having to hit the toggle.
 */
async function estimateFaceMesh(cid, aid) {
  const s = document.getElementById('person_status_' + cid + '_' + aid);
  if (s) { s.className = 'text-[10px] text-gray-400'; s.textContent = _personT('task_running', { label: _personT('task_face') }); }
  await _personTask(cid, aid, '/face_mesh', _personT('task_face'));
  if (window.personView && window.personView.setView) window.personView.setView('face');
}