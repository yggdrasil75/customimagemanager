// Comics module front-end: the comic reader (a centre-pane media mode, like
// the book reader), the Comic controls tab (ComicInfo-shaped metadata editor
// shared by folder comics and cbz/cbr/cb7 archives), Make comic, and the
// per-comic AI actions.
let comicState = { target: null, kind: null, pages: [], thumbs: [], pageFiles: [], idx: 0,
                   values: {}, draft: {}, writable: false };
let _comicSchema = null;
const _comT = (k, p) => _t('comics.ui.' + k, p);

async function makeComic(){
  const folder=currentFolder;
  if(!folder || folder==='/'){
    alert(_comT('open_folder_first'));
    return;
  }
  if(!confirm(_comT('make_confirm', { folder }))) return;
  const d=await fetch('/api/comic_create',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({folder})}).then(r=>r.json());
  if(d.success){
    showToast(_comT('created'));
    currentFolder=''; document.getElementById('folder_select').value='';
    await loadFolders(); loadGallery(); openComic(d.folder);
  } else alert(_comT('make_failed', { error: d.error || '' }));
}



async function unpackageComic(){
  if(!confirm(_comT('unpackage_confirm'))) return;
  const d=await fetch('/api/comic_delete',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({folder:comicState.target})}).then(r=>r.json());
  if(d.success){ comicState.draft={}; closeComic(); await loadFolders(); loadGallery(); showToast(_comT('unpackaged')); }
}

// -- per-comic AI actions (folder comics: pages are library files) -----------
function _boxMethod() {
  return { method: 'detect', model: '' };          // the picked Detection model (Models tab)
}
async function comicBoxAll() {
  if (comicState.kind !== 'folder' || !comicState.pageFiles.length) return;
  const bm = _boxMethod();
  showToast(_comT('boxing', { n: comicState.pageFiles.length }));
  let d = await fetch('/api/bulk_box', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ filenames: comicState.pageFiles, method: bm.method, model: bm.model }) }).then(r => r.json());
  d = await awaitBulk(d, j => showToast(_comT('boxing_progress', { done: j.done, total: j.total })));
  if (d.background) d.boxed = (d.counts || {}).boxed || 0;
  if (d.success) showToast(_comT('boxed', { boxed: d.boxed, done: d.done }));
  else alert(_comT('box_failed', { error: d.error || '' }));
}
async function comicPipeline() {
  if (comicState.kind !== 'folder' || !comicState.pageFiles.length) return;
  if (!confirm(_comT('smart_tag_confirm', { n: comicState.pageFiles.length }))) return;
  showToast(_comT('smart_tag_running', { n: comicState.pageFiles.length }));
  try {
    const d = await fetch('/api/comic_pipeline', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ folder: comicState.target }) }).then(r => r.json());
    if (d.success) { showToast(_comT('smart_tag_done')); refreshReviewCount(); openComic(comicState.target); }
    else alert(_comT('smart_tag_failed', { error: d.error || '' }));
  } catch (e) { alert(_comT('smart_tag_network')); }
}
window.comicBoxAll = comicBoxAll; window.comicPipeline = comicPipeline;

// -- open / close (media mode "comic") ---------------------------------------
async function openComic(target) {
  const d = await fetch('/api/comics/open?target=' + encodeURIComponent(target)).then(r => r.json());
  if (!d.success) { alert(_comT('open_failed', { error: d.error || '' })); return; }
  if (comicState.target !== target) comicSettleDraft();
  comicState = { target, kind: d.kind, pages: d.pages, thumbs: d.thumbs, pageFiles: d.page_files || [], idx: 0,
                 title: d.title || target.split('/').pop(), values: d.values || {},
                 draft: comicState.target === target ? comicState.draft : {}, writable: !!d.writable, note: d.note || '' };
  document.getElementById('comic_title_h').innerText = d.title || target.split('/').pop();
  document.getElementById('comic_kind_badge').innerText = d.kind === 'archive' ? d.fmt : _comT('kind_folder');
  document.querySelectorAll('[data-comic-kind]').forEach(el =>
    el.classList.toggle('hidden', el.dataset.comicKind !== d.kind));
  // Smart Tag needs the pipeline module; the button simply isn't offered without it.
  const st = document.querySelector('#comic_pane [onclick="comicPipeline()"]');
  if (st) st.classList.toggle('hidden', d.kind !== 'folder' || !d.pipeline);
  // The comic is what the centre shows now: it takes the gallery ring and the
  // image it replaced gets it back on close.
  if (typeof mediaMode === 'undefined' || mediaMode === 'image') _comicPrevFile = window.currentFile;
  window.currentFile = target;
  if (typeof refreshSelectionUI === 'function') refreshSelectionUI();
  setMediaMode('comic');
  if (typeof applyMediaModeTabs === 'function') applyMediaModeTabs();   // kind may differ from the last comic
  if (d.kind === 'archive' && window.booksShowFor) booksShowFor(target, false);
  renderComicStrip();
  showComicPage(0);
  window.dispatchEvent(new CustomEvent('cim:comic-open'));
  await comicRenderEditor();
}
window.openComic = openComic;
window.openComicArchive = openComic;   // books shelf: cbz/cbr/cb7 open here, not in the text reader
let _comicPrevFile = null;

function closeComic() {
  comicSettleDraft();
  comicState = { target: null, kind: null, pages: [], thumbs: [], pageFiles: [], idx: 0, values: {}, draft: {}, writable: false };
  setMediaMode('image');
  const prev = _comicPrevFile; _comicPrevFile = null;
  if (prev && typeof selectFile === 'function') selectFile(prev);
  else { window.currentFile = null; if (typeof refreshSelectionUI === 'function') refreshSelectionUI(); }
}
window.closeComic = closeComic;

function showComicPage(i) {
  if (!comicState.pages.length) return;
  comicState.idx = Math.max(0, Math.min(comicState.pages.length - 1, i));
  const src = comicState.pages[comicState.idx];
  // Folder pages are library images that may have just been edited, so they skip
  // the browser cache; archive / PDF pages are fixed for the file and cache fine.
  const img = document.getElementById('comic_page_img');
  img.src = comicState.kind === 'folder' ? src + (src.includes('?') ? '&' : '?') + 'ts=' + Date.now() : src;
  // Prefetch the next page once this one is in, so a page turn doesn't wait.
  const ahead = comicState.pages[comicState.idx + 1];
  if (ahead && comicState.kind !== 'folder') {
    const pre = () => { new Image().src = ahead; };
    if (img.complete) pre(); else img.addEventListener('load', pre, { once: true });
  }
  _comicThumbBump(comicState.idx);
  // Folder comic pages are library images: put the page in the editor so the
  // Editor/EXIF/IPTC/XMP tabs work on it, without leaving the reader.
  const pf = comicState.kind === 'folder' ? comicState.pageFiles[comicState.idx] : null;
  if (pf && typeof selectFile === 'function' && window.currentFile !== pf) selectFile(pf, { keepCentre: true });
  document.getElementById('comic_pageinfo').innerText = _comT('page_of', { page: comicState.idx + 1, pages: comicState.pages.length });
  [...document.querySelectorAll('#comic_strip .cstrip')].forEach((el, j) => {
    el.classList.toggle('ring-2', j === comicState.idx);
    el.classList.toggle('ring-indigo-400', j === comicState.idx);
  });
}
function comicPage(d) { showComicPage(comicState.idx + d); }
/* Thumbnail strip. Each thumb of a PDF / archive is a server render, and the
 * browser has only ~6 connections to the server: a strip that asked for every
 * thumb at once queued the page itself, the metadata editor and every click
 * behind hundreds of renders. So thumbs load only as they scroll into view, at
 * most two at a time, nearest the open page first. */
const _COMIC_THUMB_PARALLEL = 2;
let _comicThumbQueue = [], _comicThumbBusy = 0, _comicThumbObs = null, _comicThumbGen = 0;

function _comicThumbPump() {
  const gen = _comicThumbGen;
  while (_comicThumbBusy < _COMIC_THUMB_PARALLEL && _comicThumbQueue.length) {
    // nearest to the open page first
    const here = comicState.idx;
    _comicThumbQueue.sort((a, b) => Math.abs(a.j - here) - Math.abs(b.j - here));
    const { im } = _comicThumbQueue.shift();
    if (!im.dataset.src) continue;
    _comicThumbBusy++;
    const done = () => {
      if (gen !== _comicThumbGen) return;   // a different comic opened meanwhile
      _comicThumbBusy--; _comicThumbPump();
    };
    im.addEventListener('load', done, { once: true });
    im.addEventListener('error', done, { once: true });
    im.src = im.dataset.src; delete im.dataset.src;
  }
}

function _comicThumbWant(im) {
  if (!im.dataset.src || im.dataset.queued) return;
  im.dataset.queued = '1';
  _comicThumbQueue.push({ im, j: parseInt(im.dataset.j, 10) });
  _comicThumbPump();
}

/** @brief Make sure the open page's own thumb (and its neighbours) load soon, and
 * keep it in view in the strip. */
function _comicThumbBump(i) {
  const s = document.getElementById('comic_strip');
  const el = s?.children[i];
  if (!el) return;
  for (let j = Math.max(0, i - 2); j <= i + 2; j++) if (s.children[j]) _comicThumbWant(s.children[j]);
  el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}

function renderComicStrip() {
  const s = document.getElementById('comic_strip'); s.innerHTML = '';
  _comicThumbGen++; _comicThumbQueue = []; _comicThumbBusy = 0;
  if (_comicThumbObs) _comicThumbObs.disconnect();
  const folder = comicState.kind === 'folder';
  _comicThumbObs = 'IntersectionObserver' in window ? new IntersectionObserver(entries => {
    entries.forEach(e => { if (e.isIntersecting) { _comicThumbWant(e.target); _comicThumbObs.unobserve(e.target); } });
  }, { root: s, rootMargin: '0px 300px' }) : null;
  comicState.thumbs.forEach((src, j) => {
    const im = document.createElement('img');
    im.dataset.j = j;
    // a fixed width until it loads, so off-screen thumbs really are off screen
    im.className = 'cstrip h-full object-cover rounded cursor-pointer flex-shrink-0 bg-gray-800';
    im.style.minWidth = '3rem';
    im.alt = _comT('page_alt', { n: j + 1 });
    im.onclick = () => showComicPage(j);
    if (folder) { im.src = src; im.loading = 'lazy'; }      // cheap cached thumbnails
    else {
      im.dataset.src = src;
      if (_comicThumbObs) _comicThumbObs.observe(im); else _comicThumbWant(im);
    }
    s.appendChild(im);
  });
}

// -- Comic controls tab: grouped editor rendered from /api/comics/schema -----
function _cEsc(v) { return String(v == null ? '' : v).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])); }
async function comicRenderEditor() {
  const mount = document.getElementById('comic_meta_groups'); if (!mount) return;
  if (!_comicSchema) {
    try { _comicSchema = (await fetch('/api/comics/schema').then(r => r.json())).schema; } catch (e) { return; }
  }
  const vals = { ...comicState.values, ...comicState.draft };
  const showEmpty = document.getElementById('comic_show_empty')?.checked;
  const folderOnly = new Set(['Title', 'Writer', 'Summary', 'Tags', 'Characters']);
  const isFolder = comicState.kind === 'folder';
  document.getElementById('comic_meta_source').innerText =
    isFolder ? _comT('source_folder') : 'ComicInfo.xml';
  const note = document.getElementById('comic_meta_note');
  note.classList.toggle('hidden', !comicState.note); note.innerText = comicState.note || '';
  // a read-only user (comics.edit at read) gets the values but no editable field
  const writable = comicState.writable && (!window.CIMFeatures || CIMFeatures.canWrite('comics.edit'));
  document.getElementById('comic_meta_save').disabled = !writable;
  mount.innerHTML = '';
  for (const g of _comicSchema.groups) {
    // Tags come from the tagging module: absent from the values while it is off
    const fields = g.fields.filter(f => (!isFolder || folderOnly.has(f.name)) && (f.name !== 'Tags' || 'Tags' in vals));
    const rows = fields.filter(f => showEmpty || (vals[f.name] || '') !== '' || folderOnly.has(f.name));
    if (!rows.length) continue;
    const sec = document.createElement('section');
    sec.className = 'border border-gray-700 rounded p-2';
    sec.innerHTML = `<div class="text-[11px] font-bold text-indigo-200/80 mb-1">${_cEsc(g.title)}</div>
      <div class="grid grid-cols-2 gap-x-3 gap-y-1.5">${rows.map(f => {
        const v = _cEsc(vals[f.name] ?? '');
        const ro = !f.writable || !writable;
        const cls = 'w-full bg-gray-900 border border-gray-700 rounded px-2 py-1 text-xs' + (ro ? ' opacity-60' : '');
        let input;
        if (f.dtype === 'enum') {
          input = `<select data-cmeta="${f.name}" class="${cls}" ${ro ? 'disabled' : ''}>` +
            Object.entries(f.values).map(([k, l]) => `<option value="${_cEsc(k)}"${k === (vals[f.name] || 'Unknown') ? ' selected' : ''}>${_cEsc(l)}</option>`).join('') + '</select>';
        } else if (f.multiline) {
          input = `<textarea data-cmeta="${f.name}" rows="3" class="${cls} col-span-2 resize-y" ${ro ? 'readonly' : ''}>${v}</textarea>`;
        } else {
          input = `<input data-cmeta="${f.name}" type="${f.dtype === 'int' || f.dtype === 'float' ? 'number' : 'text'}" value="${v}" class="${cls}" ${ro ? 'readonly' : ''}>`;
        }
        return `<label class="${f.multiline ? 'col-span-2' : ''}"><span class="text-[10px] text-gray-500 block">${_cEsc(f.name)}${f.note ? ` <span class="text-gray-600">| ${_cEsc(f.note)}</span>` : ''}</span>${input}</label>`;
      }).join('')}</div>`;
    mount.appendChild(sec);
  }
}
/** @brief Keep what is typed in the editor apart from the comic's values until it is saved. */
function _comicTyped(e) {
  const el = e.target.closest('[data-cmeta]');
  if (!el || el.disabled || el.readOnly) return;
  const name = el.dataset.cmeta;
  if (el.value === String(comicState.values[name] ?? '')) delete comicState.draft[name];
  else comicState.draft[name] = el.value;
}
/** @brief Ask what to do with unsaved edits before the comic goes: save them or drop them. */
function comicSettleDraft() {
  if (!Object.keys(comicState.draft).length) return;
  if (confirm(_comT('unsaved_confirm', { title: comicState.title || '' }))) comicSaveMeta();
  else comicState.draft = {};
}
/** @brief Save the edited fields, and only those: the others may have been changed elsewhere
 *  meanwhile (the Book tab). */
async function comicSaveMeta() {
  const comic = comicState, patch = { ...comic.draft };
  if (!comic.target || !comic.writable) return;
  if (!Object.keys(patch).length) { showToast(_t('common.saved')); return; }
  comic.draft = {};
  if (comic.kind === 'archive' && window.booksFlush) await booksFlush();
  const d = await fetch('/api/comics/write', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ target: comic.target, patch }) }).then(r => r.json()).catch(() => ({ success: false }));
  const open = comicState.target === comic.target;
  if (!d.success) {
    if (open) comicState.draft = { ...patch, ...comicState.draft };
    alert(_comT('save_failed', { error: d.error || _t('errors.save_failed') }));
    return;
  }
  Object.assign(comic.values, patch);
  if (open) {
    Object.assign(comicState.values, patch);
    if (patch.Title) document.getElementById('comic_title_h').innerText = patch.Title;
    if (comic.kind === 'archive' && window.booksShowFor) booksShowFor(comic.target, false);
  }
  showToast(_comT('meta_saved', { n: (d.written || []).length }));
  if (comic.kind === 'folder') loadGallery();
  else if (typeof booksReload === 'function') booksReload();
}
window.comicSaveMeta = comicSaveMeta;
/** @brief The Book tab saved the open archive: its values here follow, the unsaved edits stay. */
async function _comicFollowBook(e) {
  const target = comicState.target;
  if (comicState.kind !== 'archive' || !e.detail || e.detail.rel_path !== target) return;
  const d = await fetch('/api/comics/open?target=' + encodeURIComponent(target)).then(r => r.json()).catch(() => null);
  if (!d || !d.success || comicState.target !== target) return;
  comicState.values = d.values || {};
  comicRenderEditor();
}

async function setComicCover() {
  if (comicState.kind !== 'folder') return;
  const cover = comicState.pageFiles[comicState.idx].split('/').pop();
  const d = await fetch('/api/comic_update', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ folder: comicState.target, cover }) }).then(r => r.json());
  if (d.success) { showToast(_comT('cover_updated')); loadGallery(); }
}
function openComicPageInEditor() {
  if (comicState.kind !== 'folder') return;
  const p = comicState.pageFiles[comicState.idx];
  closeComic(); selectFile(p);
}
document.addEventListener('keydown', e => {
  if (typeof mediaMode === 'undefined' || mediaMode !== 'comic') return;
  const tag = document.activeElement.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
  if (e.key === 'ArrowRight') comicPage(1);
  else if (e.key === 'ArrowLeft') comicPage(-1);
  else if (e.key === 'Escape') closeComic();
});

// -- registration with the core UI -------------------------------------------
(function () {
  function init() {
    if (window.registerMediaMode)
      // Archives are also books: their Book tab (books module) rides along.
      // Folder comics are pages in the library: the image tabs edit the page
      // showing in the reader (showComicPage loads it with keepCentre).
      registerMediaMode({ id: 'comic', centreId: 'comic_pane', onLeave: comicSettleDraft,
                          tabs: () => comicState.kind === 'archive' && window.booksShowFor ? ['book'] : [],
                          kinds: () => comicState.kind === 'folder' ? ['image'] : [] });
    if (window.registerControlsTab) registerControlsTab({ id: 'comic', onShow: comicRenderEditor });   // the tab itself: module.py
    document.getElementById('comic_show_empty')?.addEventListener('change', comicRenderEditor);
    const groups = document.getElementById('comic_meta_groups');
    groups?.addEventListener('input', _comicTyped);
    groups?.addEventListener('change', _comicTyped);
    window.addEventListener('cim:book-saved', _comicFollowBook);
    window.addEventListener('beforeunload', e => { if (Object.keys(comicState.draft).length) e.preventDefault(); });
  }
  if (document.readyState === 'loading') window.addEventListener('DOMContentLoaded', init);
  else init();
})();