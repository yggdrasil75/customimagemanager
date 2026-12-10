// People tab (left pane): face cluster review, naming, merge/split, body chips.
// Registered by the people module; the pane markup is faces_pane.html.
// Faces tab: cluster review + bulk naming.
// A "face chip" is the shared thumbnail, scaled up and shifted so the face box
// fills the chip - avoids a per-crop server round-trip.

let _faceClusters = [];
// Texts: modules/people/locales (people.ui.faces.*).
const _facesT = (k, p) => _t('people.ui.faces.' + k, p);
const _facesH = (k, p) => escapeHtml(_facesT(k, p));
let _faceShowHidden = false;  // list people hidden from people lists (Hide on a card)

/** @brief Hand the chips in scope to the shared thumbnail loader (CIMLazy in globals.js),
 *  which paints them near the viewport and drops them again once they are far away. It
 *  picks up added chips by itself; this covers chips rendered before it saw them.
 */
function _observeLazyThumbs(scope) {
  const root = scope || document;
  if (window.CIMLazy) { root.querySelectorAll('[data-thumb]').forEach(el => window.CIMLazy.observe(el)); return; }
  root.querySelectorAll('[data-thumb]').forEach(el => { el.style.backgroundImage = `url('${el.dataset.thumb}')`; });
}

function faceChip(f, size = 56, pad = 1.6) {
  // cut from the original (CIMPeople.cropUrl): a face that is a few pixels of the
  // gallery thumbnail stays recognisable; the box is widened by `pad` so the chin
  // and hair aren't cut off
  const url = window.CIMPeople.cropUrl(f.rel, f, pad, size);
  const relAttr = escapeHtml(f.rel || '');
  const sel = _faceSel.has(f.id);
  // An outlier (far from the cluster centroid) is the one most likely swept in by
  // mistake; ring it amber so the eye goes straight to it.
  const outlier = f._outlier ? 'ring-2 ring-amber-400' : '';
  // The chip is a positioned wrapper so the action buttons and the selection ring
  // can overlay the crop. Click the crop -> open the full image. Buttons, top to
  // bottom-right: x deny (remove from cluster), not-a-face, ? unknown/photobomber.
  return `<div class="relative flex-shrink-0 group" style="width:${size}px;height:${size}px">
      <div class="w-full h-full rounded bg-gray-900 bg-no-repeat cursor-zoom-in
                  ${sel ? 'ring-2 ring-indigo-400' : outlier}"
           title="${relAttr}\n${_facesH('chip_click')}${f.dist != null ? '\n' + _facesH('chip_dist', { d: f.dist }) : ''}"
           onclick="viewFaceImage(this.dataset.rel, ${+f.cx}, ${+f.cy}, ${+f.w}, ${+f.h})" data-rel="${relAttr}"
           data-thumb="${url}"
           style="background-size:cover;background-position:center"></div>
      <button title="${_facesH('deny')}"
              onclick="event.stopPropagation();denyFace(${f.id})"
              class="absolute -top-1 -right-1 w-4 h-4 leading-none rounded-full
                     bg-red-700 hover:bg-red-600 text-white text-[10px] font-bold
                     opacity-0 group-hover:opacity-100 transition">×</button>
      <button title="${_facesH('not_face')}"
              onclick="event.stopPropagation();notAFace(${f.id})"
              class="absolute top-3 -right-1 w-4 h-4 leading-none rounded-full
                     bg-gray-600 hover:bg-gray-500 text-white text-[10px] font-bold
                     opacity-0 group-hover:opacity-100 transition">⦸</button>
      <button title="${_facesH('unknown')}"
              onclick="event.stopPropagation();markUnknown(${f.id})"
              class="absolute top-7 -right-1 w-4 h-4 leading-none rounded-full
                     bg-amber-700 hover:bg-amber-600 text-white text-[10px] font-bold
                     opacity-0 group-hover:opacity-100 transition">?</button>
      <button title="${_facesH('change')}"
              onclick="event.stopPropagation();changeFacePerson(${f.id}, this.dataset.rel)" data-rel="${relAttr}"
              data-write-gate="tab.faces"
              class="absolute top-11 -right-1 w-4 h-4 leading-none rounded-full
                     bg-blue-700 hover:bg-blue-600 text-white text-[10px] font-bold
                     opacity-0 group-hover:opacity-100 transition">⇄</button>
      <input type="checkbox" ${sel ? 'checked' : ''}
             title="${_facesH('select')}"
             onclick="event.stopPropagation();toggleFaceSel(${f.id})"
             class="absolute -bottom-1 -left-1 w-3.5 h-3.5 accent-indigo-500
                    opacity-0 group-hover:opacity-100
                    ${sel ? '!opacity-100' : ''}">
    </div>`;
}

/** @brief A body (person box) bound to this face cluster. Bridged bodies are the ones
 *  that reach a photo where the person's face wasn't usable - the reason body
 *  embedding exists - so they get a green ring and lead the row.
 */
function bodyChip(b, size = 56) {
  const url = window.CIMPeople.cropUrl(b.rel, b, 1.12, size);
  const relAttr = escapeHtml(b.rel || '');
  return `<div class="relative flex-shrink-0 group" style="width:${Math.round(size*0.7)}px;height:${size}px">
      <div class="w-full h-full rounded bg-gray-900 bg-no-repeat cursor-zoom-in
                  ${b.bridged ? 'ring-2 ring-green-500' : 'ring-1 ring-gray-600'}"
           title="${relAttr}\n${_facesH(b.bridged ? 'body_bridged' : 'body_bound')}"
           onclick="viewFaceImage(this.dataset.rel, ${+b.cx}, ${+b.cy}, ${+b.w}, ${+b.h})" data-rel="${relAttr}"
           data-thumb="${url}"
           style="background-size:cover;background-position:center"></div>
      <button title="${_facesH('body_deny')}"
              onclick="event.stopPropagation();denyBody(${b.id})"
              class="absolute -top-1 -right-1 w-4 h-4 leading-none rounded-full
                     bg-red-700 hover:bg-red-600 text-white text-[10px] font-bold
                     opacity-0 group-hover:opacity-100 transition">×</button>
    </div>`;
}

async function denyBody(id) {
  document.getElementById('faces_status').textContent = _facesT('unbinding');
  try {
    await fetch('/api/bodies/deny', { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id }) });
  } catch (e) { document.getElementById('faces_status').textContent = _facesT('unbind_failed'); return; }
  keepScroll('faces_list', loadFaces);
}

// Faces the user has checked for "split into a new cluster", across all clusters.
let _faceSel = new Set();

/** @brief Repaint only the cluster that changed. Selection state lives entirely in the
 *  client (_faceSel), so checking a box never needs a server round-trip -- and
 *  never needs to rebuild the other clusters, which is what used to reset scroll.
 */
function _repaintFaceCluster(cid) {
  const c = _faceClusters.find(x => x.id === cid);
  const el = document.getElementById('fcluster_' + cid);
  if (!c || !el) { keepScroll('faces_list', loadFaces); return; }
  // Preserve keyboard focus/caret across the repaint: naming a cluster from the
  // input would otherwise blur it mid-typing.
  const act = document.activeElement;
  const wasName = act && act.id === 'fname_' + cid;
  const selStart = wasName ? act.selectionStart : null;
  replaceNode(el, _renderFaceCluster(c));
  _observeLazyThumbs(document.getElementById('fcluster_' + cid) || document);
  if (wasName) {
    const next = document.getElementById('fname_' + cid);
    if (next) {
      next.focus();
      try { next.setSelectionRange(selStart, selStart); } catch (e) {}
    }
  }
}
function _faceClusterOf(id) {
  const c = _faceClusters.find(x => (x.faces || []).some(f => f.id === id));
  return c ? c.id : null;
}

function toggleFaceSel(id) {
  if (_faceSel.has(id)) _faceSel.delete(id); else _faceSel.add(id);
  const cid = _faceClusterOf(id);
  if (cid != null) _repaintFaceCluster(cid); else keepScroll('faces_list', loadFaces);
}

function clamp01(v) { return v < 0 ? 0 : v > 1 ? 1 : v; }

// Faces whose centroid distance is at least this fraction of the cluster's worst,
// AND above a floor, are treated as "least certain" and shown in a separate row at
// the bottom so a wrong one or two are easy to pick out and deny.
const _OUTLIER_FRAC = 0.6;
const _OUTLIER_FLOOR = 0.25;

function _splitConfidentOutliers(c) {
  const faces = c.faces || [];
  const haveDist = faces.some(f => f.dist != null);
  if (!haveDist || faces.length < 4) return { main: faces, tail: [] };
  const worst = c.max_dist || Math.max(...faces.map(f => f.dist || 0));
  if (worst < _OUTLIER_FLOOR) return { main: faces, tail: [] };
  const cut = Math.max(_OUTLIER_FLOOR, worst * _OUTLIER_FRAC);
  const main = [], tail = [];
  for (const f of faces) {
    if ((f.dist || 0) >= cut) { f._outlier = true; tail.push(f); }
    else { f._outlier = false; main.push(f); }
  }
  // Never send the whole cluster to the tail; if everything is "far", keep the
  // closest half up top so there's a reference to compare against.
  if (!main.length && tail.length) {
    tail.sort((a, b) => (a.dist || 0) - (b.dist || 0));
    const half = Math.ceil(tail.length / 2);
    for (let i = 0; i < half; i++) tail[i]._outlier = false;
    return { main: tail.slice(0, half), tail: tail.slice(half) };
  }
  return { main, tail };
}

/** @brief Gender (only when confident faces agree) and birth-year range chips. */
/** @brief A gender value in the page language (the stored value when the catalog has none). */
function _facesGender(g) { return _t('people.ui.choice.gender.' + g, null, g); }

function _personAttrs(c) {
  const out = [];
  if (c.gender && c.gender_src === 'user') {
    out.push(`<span class="text-[10px] text-gray-200" title="${_facesH('gender_user')}${
      c.gender_est ? _facesH('gender_user_est', { est: _facesGender(c.gender_est) }) : ''}">${escapeHtml(_facesGender(c.gender))}${c.gender_est ? ' !' : ''}</span>`);
  } else if (c.gender) {
    const pct = Math.round((c.gender_share || 0) * 100);
    const sure = c.gender !== '?';
    out.push(`<span class="text-[10px] ${sure ? 'text-gray-300' : 'text-gray-500'}"
      title="${sure ? _facesH('gender_sure', { pct, n: c.gender_faces })
        : _facesH('gender_unsure', { n: c.gender_faces, pct, lean: c.gender_lean ? _facesGender(c.gender_lean) : _facesT('neither_way') })}">${
      sure ? escapeHtml(_facesGender(c.gender)) : '?' + (c.gender_lean ? ' ' + escapeHtml(_facesGender(c.gender_lean)) + ' ' + pct + '%' : '')}</span>`);
  }
  if (c.born != null && c.born_src === 'user') {
    out.push(`<span class="text-[10px] text-gray-200" title="${_facesH('born_user')}${
      c.born_est ? _facesH('born_user_est', { est: c.born_est }) : ''}">${_facesH('born', { year: c.born })}${c.born_est ? ' !' : ''}</span>`);
  } else if (c.born != null) {
    const range = c.born_lo !== c.born_hi ? `${c.born_lo}-${c.born_hi}` : `${c.born}`;
    out.push(`<span class="text-[10px] text-gray-400"
      title="${_facesH('born_est', { n: c.born_faces })}${c.born_faces < 3 ? _facesH('born_few') : ''}">${_facesH('born', { year: range })}</span>`);
  }
  return out.join(' ');
}

function _renderFaceCluster(c) {
  const exp = _faceExpanded[c.id];
  if (exp) {                 // while expanded c.faces IS the shown list: the face tools edit it
    if (!c._sample) { c._sample = c.faces; c.faces = exp.faces; }
    exp.faces = c.faces;
  }
  const { main, tail } = exp ? { main: [], tail: [] } : _splitConfidentOutliers(c);
  return `
      <div id="fcluster_${c.id}" class="bg-gray-800 rounded border ${c.confirmed
          ? 'border-green-700' : 'border-gray-700'} p-2${c.hidden ? ' opacity-60' : ''}" data-name="${(c.name||'').replace(/"/g,'&quot;')}">
        <div class="flex flex-wrap items-center gap-x-2 gap-y-1 mb-2">
          <button onclick="toggleClusterFav(${c.id})" data-fav="${c.favorite ? 1 : 0}"
            title="${escapeHtml(_t(c.favorite ? 'people.ui.person.fav_on' : 'people.ui.person.fav_off'))}"
            class="text-base leading-none ${c.favorite ? 'text-amber-400' : 'text-gray-500 hover:text-amber-300'}">${c.favorite ? '★' : '☆'}</button>
          <input value="${(c.name || '').replace(/"/g, '&quot;')}"
                 placeholder="${_facesH('who')}" id="fname_${c.id}"
                 onkeydown="if(event.key==='Enter')nameCluster(${c.id})"
                 class="flex-1 min-w-[10rem] p-1.5 bg-gray-700 rounded border border-gray-600
                        text-sm text-white">
          <span class="text-[10px] text-gray-500">${c.count}</span>
          ${_personAttrs(c)}
          ${!c.name && c.name_hint ? `<button onclick="useNameHint(${c.id})"
              title="${_facesH('hint_title', { n: c.name_hint_n })}"
              class="text-[10px] bg-green-800 hover:bg-green-700 px-1.5 py-0.5 rounded whitespace-nowrap">${_facesH('hint_use', { name: (c.name_hint || '').replace(/[<>"&]/g, '') })}</button>` : ''}
          <button onclick="nameCluster(${c.id})"
            class="text-xs bg-indigo-700 hover:bg-indigo-600 px-2 py-1 rounded font-bold whitespace-nowrap">
            ${_facesH('name_all')}
          </button>
          <button onclick="mergeInto(${c.id})" title="${_facesH('merge_title')}"
            class="text-xs bg-sky-700 hover:bg-sky-600 px-2 py-1 rounded font-bold whitespace-nowrap">
            ${_facesH('merge')}
          </button>
          <button onclick="regroupPerson(${c.id})" title="${_facesH('regroup_title')}" data-write-gate="tab.faces"
            class="text-xs bg-sky-700 hover:bg-sky-600 px-2 py-1 rounded font-bold whitespace-nowrap">
            ${_facesH('regroup')}
          </button>
          <button onclick="openPerson(${c.id})"
            class="text-xs bg-blue-700 hover:bg-blue-600 px-2 py-1 rounded font-bold whitespace-nowrap">
            ${_facesH('person')}
          </button>
          <button onclick="markClusterUnknown(${c.id})"
            title="${_facesH('mark_unknown_title')}"
            class="text-xs bg-amber-700 hover:bg-amber-600 px-2 py-1 rounded font-bold whitespace-nowrap">
            ${_facesH('mark_unknown')}
          </button>
          <button onclick="toggleClusterHidden(${c.id})" data-write-gate="tab.faces"
            title="${_facesH(c.hidden ? 'unhide_title' : 'hide_title')}"
            class="text-xs bg-gray-700 hover:bg-gray-600 px-2 py-1 rounded font-bold whitespace-nowrap">
            ${_facesH(c.hidden ? 'unhide' : 'hide')}
          </button>
          <button onclick="markClusterNotReal(${c.id})"
            title="${_facesH('not_real_title')}"
            class="text-xs bg-red-800 hover:bg-red-700 px-2 py-1 rounded font-bold whitespace-nowrap">
            ${_facesH('not_real')}
          </button>
        </div>
        ${_faceExpanded[c.id] ? _renderAllFaces(c) : `
        <div class="flex gap-1.5 flex-wrap">
          ${main.map(f => faceChip(f)).join('')}
          ${c.count > c.faces.length
            ? `<div onclick="expandPersonFaces(${c.id})" title="${_facesH('show_all', { n: c.count })}"
                    class="w-14 h-14 flex items-center justify-center text-[10px] cursor-pointer
                           text-gray-400 bg-gray-900 hover:bg-gray-700 rounded">
                 +${c.count - c.faces.length}</div>` : ''}
        </div>`}
        ${(c.bodies && c.bodies.length) ? `
        <div class="mt-2 pt-2 border-t border-gray-700">
          <div class="text-[10px] text-gray-400 mb-1 flex items-center gap-2">
            ${_facesH('bodies')}
            ${c.body_only ? `<span onclick="filterGalleryByPerson(${c.id})"
                 title="${_facesH('via_body_title')}"
                 class="cursor-pointer bg-green-900/60 border border-green-700 text-green-200 px-1.5 rounded">
                 ${_facesH('via_body', { n: c.body_only })}</span>` : ''}
          </div>
          <div class="flex gap-1.5 flex-wrap">${c.bodies.map(b => bodyChip(b)).join('')}</div>
        </div>` : ''}
        ${tail.length && !_faceExpanded[c.id] ? `
        <div class="mt-2 pt-2 border-t border-amber-800/60">
          <div class="text-[10px] text-amber-300 mb-1">
            ${_facesH('least_certain')}
          </div>
          <div class="flex gap-1.5 flex-wrap">
            ${tail.map(f => faceChip(f)).join('')}
          </div>
        </div>` : ''}
        ${(() => {
          const n = c.faces.filter(f => _faceSel.has(f.id)).length;
          return n ? `<div class="flex items-center gap-2 mt-2 pt-2
                              border-t border-gray-700">
              <span class="text-[10px] text-indigo-300">${_facesH('n_selected', { n })}</span>
              <button onclick="splitSelected(${c.id})"
                class="text-xs bg-indigo-700 hover:bg-indigo-600 px-2 py-1 rounded font-bold">
                ${_facesH('split')}
              </button>
              <button onclick="clearFaceSel()"
                class="text-xs text-gray-400 hover:text-gray-200 px-1">${_facesH('clear')}</button>
            </div>` : '';
        })()}
      </div>`;
}

// -- every face of one person -------------------------------------------------
// The listing carries a sample of each person; "+n" pages through all of their
// faces right here, least certain first, so the face tools (deny, not a face,
// unknown, change person, select + split) reach a person with thousands of photos.
const _ALL_FACES_PAGE = 200;
const _faceExpanded = {};            // cluster id -> {order, faces, total, loading}

async function _fetchPersonFaces(cid, offset, limit) {
  const exp = _faceExpanded[cid];
  const q = `/api/faces/cluster_faces?cluster_id=${cid}&order=${exp.order}&offset=${offset}&limit=${limit}`;
  const d = await (await fetch(q)).json();
  if (!d || !d.success) throw new Error((d && d.error) || 'failed');
  exp.total = d.total;
  (d.faces || []).forEach(f => exp.seen.add(f.id));
  return d.faces || [];
}

function _setPersonFaces(cid, faces) {
  const exp = _faceExpanded[cid], c = _faceClusters.find(x => x.id === cid);
  if (exp) exp.faces = faces;
  if (c && c._sample) c.faces = faces;
}

async function expandPersonFaces(cid, order) {
  const c = _faceClusters.find(x => x.id === cid);
  if (!c) return;
  const prev = _faceExpanded[cid];
  const exp = _faceExpanded[cid] = { order: order || (prev && prev.order) || 'uncertain',
                                     faces: (prev && prev.faces) || c.faces, total: c.count, loading: true,
                                     seen: (prev && prev.seen) || new Set() };
  _repaintFaceCluster(cid);
  try {
    _setPersonFaces(cid, await _fetchPersonFaces(cid, 0, Math.max(_ALL_FACES_PAGE, prev ? prev.faces.length : 0)));
  } catch (e) {
    document.getElementById('faces_status').textContent = _facesT('load_failed', { error: e.message });
  }
  exp.loading = false;
  if (_faceExpanded[cid] === exp) _repaintFaceCluster(cid);
}

async function morePersonFaces(cid) {
  const exp = _faceExpanded[cid];
  if (!exp || exp.loading) return;
  exp.loading = true;
  _repaintFaceCluster(cid);
  try {
    const more = await _fetchPersonFaces(cid, exp.faces.length, _ALL_FACES_PAGE);
    const have = new Set(exp.faces.map(f => f.id));
    _setPersonFaces(cid, exp.faces.concat(more.filter(f => !have.has(f.id))));
  } catch (e) {
    document.getElementById('faces_status').textContent = _facesT('more_failed', { error: e.message });
  }
  exp.loading = false;
  _repaintFaceCluster(cid);
}

function collapsePersonFaces(cid) {
  const c = _faceClusters.find(x => x.id === cid);
  const exp = _faceExpanded[cid];
  delete _faceExpanded[cid];
  if (c && c._sample) {
    // a face removed while expanded stays removed from the sample
    const now = new Set(c.faces.map(f => f.id));
    const removed = id => exp && exp.seen.has(id) && !now.has(id);
    const shown = c._sample.filter(f => !removed(f.id));
    c.faces = shown.length ? shown : c.faces.slice(0, 60);
    delete c._sample;
  }
  _repaintFaceCluster(cid);
  const el = document.getElementById('fcluster_' + cid);
  if (el && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' });
}

function _renderAllFaces(c) {
  const exp = _faceExpanded[c.id];
  const faces = exp.faces;
  // the same outlier ring as the sample view, over everything loaded
  const worst = Math.max(0, ...faces.map(f => f.dist || 0));
  const cut = Math.max(_OUTLIER_FLOOR, worst * _OUTLIER_FRAC);
  faces.forEach(f => { f._outlier = worst >= _OUTLIER_FLOOR && (f.dist || 0) >= cut; });
  const total = Math.max(exp.total || 0, faces.length);
  const left = total - faces.length;
  const opt = (v, t) => `<option value="${v}"${exp.order === v ? ' selected' : ''}>${escapeHtml(t)}</option>`;
  return `
        <div class="flex items-center gap-2 mb-1.5 text-[11px] text-gray-400 flex-wrap">
          <span>${_facesH('n_of_total', { n: faces.length, total })}</span>
          <select onchange="expandPersonFaces(${c.id}, this.value)"
                  class="bg-gray-700 border border-gray-600 rounded px-1 py-0.5 text-[11px]">
            ${opt('uncertain', _facesT('order_uncertain'))}${opt('newest', _facesT('order_newest'))}${opt('oldest', _facesT('order_oldest'))}
          </select>
          <button onclick="filterGalleryByPerson(${c.id})" title="${_facesH('gallery_title')}"
                  class="text-sky-400 hover:text-sky-300">${_facesH('gallery')}</button>
          <button onclick="collapsePersonFaces(${c.id})" class="text-gray-400 hover:text-gray-200">${_facesH('fewer')}</button>
          ${exp.loading ? `<span>${escapeHtml(_t('common.loading'))}</span>` : ''}
        </div>
        <div class="flex gap-1.5 flex-wrap">${faces.map(f => faceChip(f)).join('')}</div>
        ${left > 0 ? `<button onclick="morePersonFaces(${c.id})" ${exp.loading ? 'disabled' : ''}
            class="mt-2 text-xs bg-gray-700 hover:bg-gray-600 px-3 py-1 rounded">
            ${_facesH('show_more', { n: Math.min(_ALL_FACES_PAGE, left), left })}</button>` : ''}`;
}

/** @brief Clicking a cluster's "+n" filters the gallery to that person's photos. */
function filterGalleryByPerson(clusterId) {
  const si = document.getElementById('search_input');
  if (si) {
    si.value = 'person:' + clusterId;
    si.dispatchEvent(new Event('input', { bubbles: true }));
  }
  if (typeof setPane === 'function') setPane('gallery');
}

async function loadFaces() {
  const el = document.getElementById('faces_list');
  if (!el) return;
  // a reload keeps the old list until the new one is in, so the scroll position survives
  if (!el.children.length) el.innerHTML = '<div class="text-xs text-gray-500 p-2">' + escapeHtml(_t('common.loading')) + '</div>';
  try {
    const qs = _faceShowHidden ? 'show_hidden=1' : '';
    const r = await fetch('/api/faces/clusters' + (qs ? '?' + qs : ''));
    const d = await r.json();
    _faceClusters = d.clusters || [];

    const warn = document.getElementById('faces_warn');
    if (warn) {
      warn.classList.toggle('hidden', !!d.identity);
      if (!d.identity) {
        warn.textContent = _facesT('no_identity', { cmd: 'pip install insightface onnxruntime' });
      }
    }
    const badge = document.getElementById('face_count_badge');
    if (badge) badge.textContent = _faceClusters.length || '';
    document.getElementById('faces_status').textContent =
      _facesT('status', { n: _faceClusters.length, u: d.unclustered });
    const hbar = document.getElementById('faces_hidden_bar');
    if (hbar) {
      const n = d.hidden_people || 0;
      hbar.classList.toggle('hidden', !n && !_faceShowHidden);
      hbar.innerHTML = `<label class="flex items-center gap-1 cursor-pointer select-none">
          <input type="checkbox" id="faces_show_hidden" ${_faceShowHidden ? 'checked' : ''}
                 onchange="toggleHiddenPeople(this.checked)" class="accent-blue-500">
          ${_facesH('show_hidden', { n })}</label>`;
    }

    if (!_faceClusters.length) {
      // Distinguish "nothing scanned yet" from "scanned, found nothing" --
      // previously both showed the same dead-end message.
      let p = null;
      try { p = await (await fetch('/api/faces/progress')).json(); } catch (e) {}
      if (p && p.pending > 0 && p.running) {
        el.innerHTML = `<div class="text-xs text-gray-500 p-3">
          ${_facesH('scan_progress', { done: p.done, total: p.total })}</div>`;
        if (!_facePoll) _facePoll = setInterval(pollFaceProgress, 2000);
      } else if (p && p.pending > 0 && !p.model_error) {
        // Unscanned images, but nothing is working the queue (background switch off,
        // no forced run): say so instead of a "scan in progress" that never moves.
        el.innerHTML = `<div class="text-xs text-gray-500 p-3">
          ${_facesT('scan_paused', { pending: p.pending, total: p.total, rescan: '<b>' + _facesH('rescan_all') + '</b>' })}</div>`;
      } else if (p && p.faces > 0) {
        el.innerHTML = `<div class="text-xs text-gray-500 p-3">
          ${_facesT('no_cluster', { n: p.faces, recluster: '<b>' + _facesH('recluster') + '</b>', eps: '<b>face_cluster_eps</b>' })}</div>`;
      } else if (p && p.model_error) {
        // The whole library can scan "clean" with zero faces simply because the
        // detector never downloaded. That used to render as the cheerful
        // "Hit Rescan all" message below, so a dead weights URL was invisible:
        // every image got marked done, the table stayed empty, and the pane
        // implied the user just hadn't started yet.
        el.innerHTML = `<div class="text-xs text-red-300 p-3 bg-red-950/40
            border border-red-800 rounded">
          <b>${_facesH('detector_down')}</b> ${_facesH('detector_down_detail')}
          <div class="text-red-400/80 mt-1 font-mono text-[10px]">
            ${p.model_error}</div>
          <div class="text-gray-400 mt-1">${_facesT('detector_fix', { file: '<code>*-face.pt</code>', dir: '<code>./models</code>', setting: '<b>' + _facesH('face_model') + '</b>' })}</div></div>`;
      } else if (p && p.done > 0 && p.pending === 0) {
        el.innerHTML = `<div class="text-xs text-gray-500 p-3">
          ${_facesT('scanned_none', { n: p.done, size: '<b>' + _facesH('face_size') + '</b>', rescan: '<b>' + _facesH('rescan_all') + '</b>' })}</div>`;
      } else {
        el.innerHTML = `<div class="text-xs text-gray-500 p-3">
          ${_facesT('no_faces', { rescan: '<b>' + _facesH('rescan_all') + '</b>' })}</div>`;
      }
      return;
    }

    for (const cid of Object.keys(_faceExpanded))
      if (!_faceClusters.some(c => c.id === +cid)) delete _faceExpanded[cid];
    el.innerHTML = _faceClusters.map(c => _renderFaceCluster(c)).join('');
    _observeLazyThumbs(el);
    for (const cid of Object.keys(_faceExpanded)) expandPersonFaces(+cid);
  } catch (e) {
    el.innerHTML = '<div class="text-xs text-red-400 p-2">' + _facesH('load_all_failed') + '</div>';
  }
}

/** @brief Accept the person pipeline's suggested name for a cluster. */
function useNameHint(cid) {
  const c = _faceClusters.find(x => x.id === cid);
  const input = document.getElementById('fname_' + cid);
  if (!c || !c.name_hint || !input) return;
  input.value = c.name_hint;
  return nameCluster(cid);
}

async function nameCluster(cid) {
  const input = document.getElementById('fname_' + cid);
  const name = (input?.value || '').trim();
  if (!name) return;
  document.getElementById('faces_status').textContent = _facesT('writing');
  const r = await fetch('/api/faces/name', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ cluster_id: cid, name })
  });
  const d = await r.json();
  document.getElementById('faces_status').textContent =
    d.success ? _facesT('named', { n: d.named }) : (d.error || _t('errors.failed'));
  // Naming touches exactly one cluster: update it locally and repaint just that
  // card, so the list doesn't rebuild (and scroll back to the top) under you.
  const c = _faceClusters.find(x => x.id === cid);
  if (d.success && c) { c.name = name; c.confirmed = true; _repaintFaceCluster(cid); }
  else if (!d.success) keepScroll('faces_list', loadFaces);
}

async function denyFace(id) {
  // Kick one wrong face out of its cluster (back to unclustered).
  document.getElementById('faces_status').textContent = _facesT('removing');
  let d = null;
  try {
    d = await (await fetch('/api/faces/split', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id })
    })).json();
  } catch (e) { d = null; }
  // only take it off the screen when the server took it out of the person
  if (!d || !d.success) {
    document.getElementById('faces_status').textContent = (d && d.error) || _facesT('remove_failed');
    return;
  }
  _faceSel.delete(id);
  // Remove the face locally rather than refetching everything: the server has
  // already applied the change, and a full reload would jump us to the top.
  const cid = _faceClusterOf(id);
  const c = cid != null ? _faceClusters.find(x => x.id === cid) : null;
  if (c) {
    c.faces = c.faces.filter(f => f.id !== id);
    c.count = Math.max(0, (c.count || 1) - 1);
    _faceLeftPerson(cid);
    document.getElementById('faces_status').textContent = _facesT('removed');
    if (c.faces.length) _repaintFaceCluster(cid);
    else keepScroll('faces_list', loadFaces);   // cluster is gone; full reload
  } else {
    keepScroll('faces_list', loadFaces);
  }
}

/** @brief A face left this person: the "n of total" of an expanded person counts down
 *  too (it stayed at the starting total, so "show more" asked for faces past the end). */
function _faceLeftPerson(cid) {
  const exp = _faceExpanded[cid];
  if (exp && exp.total) exp.total = Math.max(0, exp.total - 1);
}

function _dropFaceLocal(id, statusMsg) {
  // Shared local update for deny/not-a-face/unknown: remove the chip without a
  // full reload so scroll position holds.
  _faceSel.delete(id);
  const cid = _faceClusterOf(id);
  const c = cid != null ? _faceClusters.find(x => x.id === cid) : null;
  if (c) {
    c.faces = c.faces.filter(f => f.id !== id);
    c.count = Math.max(0, (c.count || 1) - 1);
    _faceLeftPerson(cid);
    document.getElementById('faces_status').textContent = statusMsg;
    if (c.faces.length) _repaintFaceCluster(cid);
    else keepScroll('faces_list', loadFaces);
  } else {
    keepScroll('faces_list', loadFaces);
  }
}

async function notAFace(id) {
  // Declare a detection to be not a face at all: drops it, tombstones it so a
  // rescan won't bring it back, and removes the box from the image metadata.
  document.getElementById('faces_status').textContent = _facesT('dropping');
  try {
    await fetch('/api/faces/not_face', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id })
    });
  } catch (e) {
    document.getElementById('faces_status').textContent = _t('errors.failed'); return;
  }
  _dropFaceLocal(id, _facesT('marked_not_face'));
}

async function markUnknown(id) {
  // A real face, but a person you don't want to identify (photobomber). Kept as a
  // valid face, pulled out of clustering so it can't merge into a named person.
  document.getElementById('faces_status').textContent = _facesT('marking_unknown');
  try {
    await fetch('/api/faces/unknown', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id })
    });
  } catch (e) {
    document.getElementById('faces_status').textContent = _t('errors.failed'); return;
  }
  _dropFaceLocal(id, _facesT('marked_unknown'));
}

async function markClusterUnknown(cid) {
  // Mark an entire person (cluster) as unknown in one shot - for the 30+ shots of
  // one stranger a convention dump leaves you with.
  const c = _faceClusters.find(x => x.id === cid);
  const label = c && c.name ? `"${c.name}"` : _facesT('this_person', { n: c ? c.count : '?' });
  if (!confirm(_facesT('unknown_confirm', { label }))) return;
  document.getElementById('faces_status').textContent = _facesT('marking_person_unknown');
  let d;
  try {
    d = await (await fetch('/api/faces/unknown_cluster', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cluster_id: cid })
    })).json();
  } catch (e) {
    document.getElementById('faces_status').textContent = _t('errors.failed'); return;
  }
  if (!d || !d.success) {
    document.getElementById('faces_status').textContent =
      _t('errors.failed_with', { error: (d && d.error) || _t('errors.unknown') }); return;
  }
  document.getElementById('faces_status').textContent =
    _facesT('marked_n_unknown', { n: d.marked });
  keepScroll('faces_list', loadFaces);   // cluster is gone; full reload
}

function toggleHiddenPeople(on) {
  _faceShowHidden = !!on;
  keepScroll('faces_list', loadFaces);
}

/** @brief Star / unstar a person for the current user; favourites lead the list. */
async function toggleClusterFav(cid) {
  const c = _faceClusters.find(x => x.id === cid);
  const on = !(c && c.favorite);
  const d = await CIMPeople.setFavorite({ cluster_id: cid }, on).catch(() => null);
  if (!d || !d.success) { document.getElementById('faces_status').textContent = _t('errors.failed'); return; }
  keepScroll('faces_list', loadFaces);
}

/** @brief Hide a person from people lists and pickers, or show them again. */
async function toggleClusterHidden(cid) {
  const c = _faceClusters.find(x => x.id === cid);
  const d = await CIMPeople.setHidden({ cluster_id: cid }, !(c && c.hidden)).catch(() => null);
  if (!d || !d.success) { document.getElementById('faces_status').textContent = _t('errors.failed'); return; }
  document.getElementById('faces_status').textContent = _facesT(d.hidden ? 'person_hidden' : 'person_shown');
  keepScroll('faces_list', loadFaces);
}

/** @brief Move one face to another person (or take it off its person) via the picker. */
let _faceChangingHere = false;   // a change made from this tab: updated in place, no reload

async function changeFacePerson(id, rel) {
  const fromCid = _faceClusterOf(id);
  const from = fromCid != null ? _faceClusters.find(x => x.id === fromCid) : null;
  const face = from && from.faces.find(f => f.id === id);
  _faceChangingHere = true;
  let res;
  try { res = await CIMPeople.changeFace({ filename: rel, face_id: id }); }
  finally { _faceChangingHere = false; }
  if (!res || !res.success) return;
  _faceSel.delete(id);
  const msg = res.name ? _facesT('moved_to', { name: res.name }) : _facesT('removed_from');
  const to = res.cluster_id != null ? _faceClusters.find(x => x.id === res.cluster_id) : null;
  if (to && face && to !== from) {
    to.faces = [face].concat(to.faces || []);
    to.count = (to.count || 0) + 1;
    _repaintFaceCluster(to.id);
  }
  if (from && to !== from) _dropFaceLocal(id, msg);
  else if (!to && !from) keepScroll('faces_list', loadFaces);
  else document.getElementById('faces_status').textContent = msg;
}

async function markClusterNotReal(cid) {
  const c = _faceClusters.find(x => x.id === cid);
  const label = c && c.name ? `"${c.name}"` : _facesT('this_cluster', { n: c ? c.count : '?' });
  if (!confirm(_facesT('not_real_confirm', { label }))) return;
  document.getElementById('faces_status').textContent = _facesT('marking_not_real');
  let d;
  try {
    d = await (await fetch('/api/faces/not_real_cluster', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cluster_id: cid })
    })).json();
  } catch (e) {
    document.getElementById('faces_status').textContent = _t('errors.failed'); return;
  }
  if (!d || !d.success) {
    document.getElementById('faces_status').textContent =
      _t('errors.failed_with', { error: (d && d.error) || _t('errors.unknown') }); return;
  }
  document.getElementById('faces_status').textContent =
    _facesT(d.remembered ? 'dropped_remembered' : 'dropped', { n: d.marked });
  keepScroll('faces_list', loadFaces);
}

// -- merge picker ------------------------------------------------------------
// Names decide nothing by themselves (three friends can share a first name), so
// the picker only ranks: same / similar names first, then the clusters whose faces
// look most alike, and the confirm step puts both people's faces side by side.

/** @brief A name for comparing: lower case, no accents, single spaces. */
function _mergeNorm(n) {
  return String(n || '').normalize('NFD').replace(/[̀-ͯ]/g, '')
    .toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
}

function _editDistance(a, b) {
  if (Math.abs(a.length - b.length) > 3) return 99;
  let prev = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    for (let j = 1; j <= b.length; j++)
      cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    prev = cur;
  }
  return prev[b.length];
}

/** @brief How two names relate: 'same', 'first' (same first name only), 'similar'
 *  (a typo, a nickname that starts the other, one name inside the other) or ''. */
function _nameRelation(a, b) {
  const x = _mergeNorm(a), y = _mergeNorm(b);
  if (!x || !y) return '';
  if (x === y) return 'same';
  const xs = x.split(' '), ys = y.split(' ');
  if (xs[0] === ys[0]) return xs.length > 1 && ys.length > 1 ? 'first' : 'similar';
  if (Math.min(x.length, y.length) >= 4 && _editDistance(x, y) <= (Math.min(x.length, y.length) >= 8 ? 2 : 1))
    return 'similar';
  if (xs[0].length >= 3 && ys[0].length >= 3 && (xs[0].startsWith(ys[0]) || ys[0].startsWith(xs[0]))) return 'similar';
  if (ys.every(t => xs.includes(t)) || xs.every(t => ys.includes(t))) return 'similar';
  return '';
}

const _MERGE_REASON = { same: 'same_name', first: 'same_first', similar: 'similar_name' };

/** @brief A plain face crop (no buttons) for the merge dialog. */
function _mergeFace(f, size = 44) {
  return `<span class="inline-block rounded bg-gray-700 shrink-0" style="width:${size}px;height:${size}px;` +
    `${window.CIMPeople.cropCss(f.rel, f, 1.6, size)}"></span>`;
}

function _mergeFaces(c, n, size) {
  return (c.faces || []).slice(0, n).map(f => _mergeFace(f, size)).join('');
}

function _mergeLabel(c) {
  return c.name ? escapeHtml(c.name) : `<span class="text-gray-400">${_facesH('unnamed')}</span>`;
}

/** @brief The other clusters, ranked for merging into `dstC`, each with its reason. */
function _mergeRanked(dstC, similar) {
  const order = { same: 0, first: 1, similar: 2 };
  return _faceClusters.filter(c => c.id !== dstC.id).map(c => {
    const rel = dstC.name ? _nameRelation(dstC.name, c.name) : '';
    const sim = similar[c.id];
    return { c, rel, sim: typeof sim === 'number' ? sim : null };
  }).sort((a, b) => {
    const ra = a.rel ? order[a.rel] : 9, rb = b.rel ? order[b.rel] : 9;
    if (ra !== rb) return ra - rb;
    return (b.sim ?? -2) - (a.sim ?? -2) || b.c.count - a.c.count;
  });
}

function _mergeRow(r) {
  const sim = r.sim == null ? '' : `<span class="text-[10px] ${r.sim >= 0.5 ? 'text-green-400' : 'text-gray-500'}"
      title="${_facesH('alike_title')}">${_facesH('alike', { pct: Math.round(Math.max(0, r.sim) * 100) })}</span>`;
  const why = r.rel ? `<span class="text-[10px] px-1.5 py-0.5 rounded ${r.rel === 'same' ? 'bg-sky-800' : 'bg-gray-700'}">${_facesH(_MERGE_REASON[r.rel])}</span>` : '';
  return `<button type="button" data-merge-src="${r.c.id}"
      class="w-full flex items-center gap-2 p-1.5 rounded hover:bg-gray-700 text-left">
      <span class="flex gap-1">${_mergeFaces(r.c, 4, 40)}</span>
      <span class="flex-1 min-w-0"><span class="block truncate text-sm">${_mergeLabel(r.c)}</span>
        <span class="text-[10px] text-gray-500">${_facesH('n_faces', { n: r.c.count })}</span></span>
      <span class="flex flex-col items-end gap-1">${why}${sim}</span></button>`;
}

function _mergeDialog() {
  let ov = document.getElementById('merge_dialog');
  if (ov) ov.remove();
  ov = document.createElement('div');
  ov.id = 'merge_dialog';
  ov.className = 'fixed inset-0 z-[200] bg-black/60 flex items-center justify-center p-4';
  ov.innerHTML = `<div class="bg-gray-800 border border-gray-600 rounded-lg shadow-xl w-full max-w-xl max-h-[85vh] flex flex-col text-gray-100"></div>`;
  ov.addEventListener('click', e => { if (e.target === ov) ov.remove(); });
  document.addEventListener('keydown', function esc(e) {
    if (e.key === 'Escape') { ov.remove(); document.removeEventListener('keydown', esc); }
  });
  document.body.appendChild(ov);
  return ov;
}

// -- split a person (undo a wrong merge) ---------------------------------------
// The server groups the person's faces by look (/api/faces/regroup); the dialog shows a
// sample of each group, which one keeps the person's name, and a name for the others.
async function regroupPerson(cid) {
  const c = _faceClusters.find(x => x.id === cid);
  if (!c) return;
  const ov = _mergeDialog();
  const box = ov.firstElementChild;
  let groups = [];
  const load = async (k) => {
    box.innerHTML = `<div class="p-4 text-sm text-gray-400">${_facesH('regroup_working')}</div>`;
    let d;
    try {
      d = await (await fetch('/api/faces/regroup', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ cluster_id: cid, k })
      })).json();
    } catch (e) { d = null; }
    if (!d || !d.success) {
      box.innerHTML = `<div class="p-4 text-sm text-red-400">${escapeHtml((d && d.error) || _t('errors.failed'))}</div>`;
      return;
    }
    groups = d.groups || [];
    render(k);
  };
  const render = (k) => {
    const opts = [0, 2, 3, 4, 5].map(n => `<option value="${n}" ${n === k ? 'selected' : ''}>${
      n ? _facesH('regroup_n', { n }) : _facesH('regroup_auto')}</option>`).join('');
    const one = groups.length < 2;
    box.innerHTML = `
      <div class="p-3 border-b border-gray-700 flex items-center gap-2">
        <span class="text-sm flex-1">${_facesT('regroup_head', { name: '<b>' + _mergeLabel(c) + '</b>', n: c.count })}</span>
        <select id="regroup_k" class="bg-gray-700 rounded px-1 py-1 text-xs">${opts}</select></div>
      <div class="flex-1 overflow-y-auto p-3 space-y-3">${one
        ? `<div class="text-sm text-gray-400">${_facesH('regroup_one')}</div>`
        : groups.map((g, i) => `<div class="border border-gray-700 rounded p-2" data-group="${i}">
          <div class="flex items-center gap-2 mb-1 text-xs">
            <label class="flex items-center gap-1"><input type="radio" name="regroup_keep" value="${i}" ${i === 0 ? 'checked' : ''}>
              ${_facesH('regroup_keep', { name: c.name || _facesT('unnamed') })}</label>
            <span class="text-gray-500">${_facesH('n_faces', { n: g.count })}</span>
            ${Object.keys(g.names || {}).length ? `<span class="text-gray-500 truncate">${escapeHtml(
              Object.entries(g.names).map(([n, x]) => `${n} (${x})`).join(', '))}</span>` : ''}</div>
          <div class="flex flex-wrap gap-1 mb-1">${(g.faces || []).map(f => _mergeFace(f, 48)).join('')}</div>
          <input data-group-name="${i}" placeholder="${_facesH('regroup_name_ph')}"
            class="w-full p-1 bg-gray-700 rounded border border-gray-600 text-xs"></div>`).join('')}</div>
      <div class="p-2 border-t border-gray-700 flex justify-end gap-2">
        <button type="button" data-rg-close class="text-xs bg-gray-700 hover:bg-gray-600 px-3 py-1.5 rounded">${escapeHtml(_t('common.cancel'))}</button>
        ${one ? '' : `<button type="button" data-rg-go class="text-xs bg-sky-700 hover:bg-sky-600 px-3 py-1.5 rounded font-bold">${_facesH('regroup_go', { n: groups.length })}</button>`}</div>`;
    box.querySelector('#regroup_k').onchange = e => load(+e.target.value);
    box.querySelector('[data-rg-close]').onclick = () => ov.remove();
    const keepSel = () => +(box.querySelector('input[name=regroup_keep]:checked') || { value: 0 }).value;
    const syncNames = () => box.querySelectorAll('[data-group-name]').forEach(inp => {
      // the group that stays keeps the person's name unless one is typed
      inp.placeholder = +inp.dataset.groupName === keepSel() ? (c.name || _facesT('regroup_name_ph')) : _facesT('regroup_name_ph');
    });
    box.querySelectorAll('input[name=regroup_keep]').forEach(r => r.onchange = syncNames);
    syncNames();
    const go = box.querySelector('[data-rg-go]');
    if (go) go.onclick = async () => {
      const names = {};
      box.querySelectorAll('[data-group-name]').forEach(inp => { if (inp.value.trim()) names[inp.dataset.groupName] = inp.value.trim(); });
      ov.remove();
      document.getElementById('faces_status').textContent = _facesT('regroup_working');
      let d;
      try {
        d = await (await fetch('/api/faces/regroup', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ cluster_id: cid, groups: groups.map(g => g.ids), keep: keepSel(), names })
        })).json();
      } catch (e) { d = null; }
      document.getElementById('faces_status').textContent = d && d.success
        ? _facesT('regroup_done', { n: (d.made || []).length }) : ((d && d.error) || _t('errors.failed'));
      keepScroll('faces_list', loadFaces);
    };
  };
  load(0);
}

async function mergeInto(dst) {
  const dstC = _faceClusters.find(c => c.id === dst);
  if (!dstC) return;
  if (_faceClusters.length < 2) { alert(_facesT('merge_none')); return; }
  let similar = {};
  try {
    const d = await (await fetch('/api/faces/merge_candidates?cluster_id=' + dst)).json();
    if (d && d.success) similar = d.similar || {};
  } catch (e) { /* names still rank */ }
  const ranked = _mergeRanked(dstC, similar);
  const ov = _mergeDialog();
  const box = ov.firstElementChild;

  const pick = () => {
    box.innerHTML = `
      <div class="p-3 border-b border-gray-700">
        <div class="flex items-center gap-2 mb-2"><span class="flex gap-1">${_mergeFaces(dstC, 3, 36)}</span>
          <span class="text-sm">${_facesT('merge_into', { name: '<b>' + _mergeLabel(dstC) + '</b>' })}</span></div>
        <input id="merge_filter" placeholder="${_facesH('search_name')}" autocomplete="off"
          class="w-full p-1.5 bg-gray-700 rounded border border-gray-600 text-sm">
      </div>
      <div id="merge_list" class="flex-1 overflow-y-auto p-2"></div>
      <div class="p-2 border-t border-gray-700 text-right">
        <button type="button" data-merge-close class="text-xs bg-gray-700 hover:bg-gray-600 px-3 py-1.5 rounded">${escapeHtml(_t('common.cancel'))}</button></div>`;
    const list = box.querySelector('#merge_list');
    const render = q => {
      const nq = _mergeNorm(q);
      const rows = nq ? ranked.filter(r => _mergeNorm(r.c.name).includes(nq) || String(r.c.id) === nq) : ranked;
      const named = rows.filter(r => r.rel), rest = rows.filter(r => !r.rel);
      const head = t => `<div class="text-[11px] uppercase tracking-wide text-gray-500 px-1.5 pt-2 pb-1">${_facesH(t)}</div>`;
      list.innerHTML = (named.length ? head('same_or_similar') + named.map(_mergeRow).join('') : '') +
        (rest.length ? head(similar && Object.keys(similar).length ? 'most_alike' : 'everyone_else') +
                       rest.slice(0, nq ? 200 : 60).map(_mergeRow).join('') : '') ||
        `<div class="p-3 text-sm text-gray-400">${_facesH('nobody_matches')}</div>`;
    };
    render('');
    const f = box.querySelector('#merge_filter');
    f.addEventListener('input', () => render(f.value));
    f.focus();
    box.querySelector('[data-merge-close]').onclick = () => ov.remove();
    list.addEventListener('click', e => {
      const b = e.target.closest('[data-merge-src]');
      if (b) confirmStep(ranked.find(r => r.c.id === +b.dataset.mergeSrc));
    });
  };

  const confirmStep = r => {
    const srcC = r.c;
    let warn = '';
    if (srcC.name && dstC.name && r.rel !== 'same')
      warn = r.rel === 'first'
        ? _facesH('warn_first', { a: srcC.name, b: dstC.name })
        : _facesH('warn_names', { a: srcC.name, b: dstC.name });
    else if (r.sim != null && r.sim < 0.3)
      warn = _facesH('warn_faces');
    const side = (c, label) => `<div class="flex-1 min-w-0"><div class="text-xs text-gray-400 mb-1">${_facesH(label)}</div>
        <div class="text-sm mb-1 truncate">${_mergeLabel(c)} <span class="text-[10px] text-gray-500">${_facesH('n_faces', { n: c.count })}</span></div>
        <div class="flex flex-wrap gap-1">${_mergeFaces(c, 8, 56)}</div></div>`;
    box.innerHTML = `
      <div class="p-3 flex gap-4 overflow-y-auto">${side(srcC, 'side_merge')}${side(dstC, 'side_into')}</div>
      ${warn ? `<div class="mx-3 mb-2 p-2 rounded bg-amber-900/50 border border-amber-700 text-xs">${warn}</div>` : ''}
      <div class="p-2 border-t border-gray-700 flex justify-end gap-2">
        <button type="button" data-merge-back class="text-xs bg-gray-700 hover:bg-gray-600 px-3 py-1.5 rounded">${escapeHtml(_t('common.back'))}</button>
        <button type="button" data-merge-go class="text-xs bg-sky-700 hover:bg-sky-600 px-3 py-1.5 rounded font-bold">${_facesH('merge_go')}</button></div>`;
    box.querySelector('[data-merge-back]').onclick = pick;
    box.querySelector('[data-merge-go]').onclick = async () => {
      ov.remove();
      document.getElementById('faces_status').textContent = _facesT('merging');
      let d;
      try {
        d = await (await fetch('/api/faces/merge', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ src: srcC.id, dst, confirm: true })
        })).json();
      } catch (e) {
        document.getElementById('faces_status').textContent = _facesT('merge_failed'); return;
      }
      document.getElementById('faces_status').textContent =
        d.success ? _facesT('merged', { n: d.moved }) : (d.error || _t('errors.failed'));
      keepScroll('faces_list', loadFaces);
    };
  };
  pick();
}

function clearFaceSel() {
  const touched = _faceClusters
    .filter(c => (c.faces || []).some(f => _faceSel.has(f.id)))
    .map(c => c.id);
  _faceSel.clear();
  touched.forEach(_repaintFaceCluster);
}

async function splitSelected(cid) {
  // Carve the checked faces out of this cluster into a fresh one - for when
  // insightface merged two similar people. Only send ids from THIS cluster.
  const cluster = _faceClusters.find(c => c.id === cid);
  const ids = (cluster ? cluster.faces : [])
    .map(f => f.id).filter(id => _faceSel.has(id));
  if (!ids.length) return;
  document.getElementById('faces_status').textContent = _facesT('splitting');
  let d;
  try {
    d = await (await fetch('/api/faces/split', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids, mode: 'new' })
    })).json();
  } catch (e) {
    document.getElementById('faces_status').textContent = _facesT('split_failed');
    return;
  }
  ids.forEach(id => _faceSel.delete(id));
  document.getElementById('faces_status').textContent =
    d.success ? _facesT('split_done', { n: d.moved }) : (d.error || _t('errors.failed'));
  keepScroll('faces_list', loadFaces);
}

// -- Open a face's source image in the app's main viewer ---------------------
/** @brief A face crop rarely gives you enough to name someone confidently, so clicking
 *  a chip loads the whole image into the same viewer the gallery uses - with its
 *  region boxes, editor panel, etc. No separate lightbox.
 */
function viewFaceImage(rel, cx, cy, w, h) {
  if (cx != null) {
    highlightRegionBox = { cx: +cx, cy: +cy, w: +w, h: +h };
    highlightRegionFile = rel;
  } else {
    highlightRegionBox = null;
    highlightRegionFile = null;
  }
  if (typeof selectFile === 'function') {
    selectFile(rel);
  } else {
    // Should not happen in the app, but don't die silently if faces.js somehow
    // loads without the gallery viewer present.
    window.open('/api/file/' + encodeURIComponent(rel), '_blank');
  }
}

async function reclusterFaces() {
  document.getElementById('faces_status').textContent = _facesT('reclustering');
  await fetch('/api/faces/scan', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({})
  });
  loadFaces();
}

async function recoverFaces() {
  document.getElementById('faces_status').textContent = _facesT('recovering');
  const r = await (await fetch('/api/faces/recover', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })).json();
  document.getElementById('faces_status').textContent =
    _facesT('recovered', { named: r.named, clusters: r.clusters, people: r.persons_relinked });
  loadFaces();
}

// Rescan is a BACKGROUND job -- firing it and stopping is why the status text
// looked frozen. Poll /api/faces/progress until the queue drains, then reload.
let _facePoll = null;

function stopFacePoll() {
  if (_facePoll) { clearInterval(_facePoll); _facePoll = null; }
}

async function pollFaceProgress() {
  let d;
  try {
    d = await (await fetch('/api/faces/progress')).json();
  } catch (e) { return; }

  const st = document.getElementById('faces_status');
  const app = document.getElementById('status_text');
  if (!st) { stopFacePoll(); return; }

  if (d.pending > 0 && d.running === false) {
    // the forced run finished or was never on, and the background switch is off:
    // nothing will move the count, so stop polling rather than show a frozen "Scanning"
    stopFacePoll();
    st.textContent = _facesT('scan_paused', { pending: d.pending, total: d.total, rescan: _facesT('rescan_all') });
    loadFaces();
  } else if (d.pending > 0) {
    let msg = _facesT('scanning', { done: d.done, total: d.total, faces: d.faces });
    // Only the opportunistic scanner waits for idle. A forced run (Rescan all)
    // never does, so never tell the user we're waiting when we aren't.
    if (!d.forced && d.idle_wait > 0) msg += _facesT('idle_wait', { s: d.idle_wait });
    st.textContent = msg;
    if (app) app.textContent = d.status || msg;
  } else {
    stopFacePoll();
    st.textContent = _facesT('scan_complete');
    loadFaces();
  }
}

async function rescanFaces() {
  const reset = !!(document.getElementById('faces_reset') || {}).checked;
  const msg = reset
    ? _facesT('rescan_reset_confirm')
    : _facesT('rescan_confirm');
  if (!confirm(msg)) return;
  const st = document.getElementById('faces_status');
  st.textContent = _facesT('queueing');
  let d;
  try {
    d = await (await fetch('/api/faces/scan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      // reset -> the old behaviour (clear + live priority); without reset ->
      // just force the existing queue to run as the current foreground task.
      body: JSON.stringify({ reset: reset })
    })).json();
  } catch (e) {
    st.textContent = _facesT('scan_start_failed');
    return;
  }
  st.textContent = _facesT('scanning_n', { n: d.pending || 0 });
  stopFacePoll();
  _facePoll = setInterval(pollFaceProgress, 2000);
  pollFaceProgress();
}

// -- registration with the core UI -------------------------------------------
(function () {
  function init() {
    if (window.registerLeftTab) {
      registerLeftTab({            // the tab itself (label, feature, controls tab): module.py
        id: "faces",
        onShow: () => {
          const l = document.getElementById("faces_list");
          if (!l || !l.children.length) loadFaces();
        },
      });
    }
    if (window.registerMediaMode) {
      registerMediaMode({ id: "person", centreId: "person_pane", controlsTab: "person" });
    }
  }
  if (document.readyState === "loading") window.addEventListener("DOMContentLoaded", init);
  else init();
  // a face moved anywhere (viewer, this tab): refresh the list if it is showing
  window.addEventListener("cim:people-changed", () => {
    if (_faceChangingHere) return;
    const l = document.getElementById("faces_list");
    if (l && l.children.length) keepScroll("faces_list", loadFaces);
  });
})();