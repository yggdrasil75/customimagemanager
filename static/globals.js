// -- State ------------------------------------------------------------------
window.currentFile=null;
let currentRegions=[], currentRegionsFile=null, hasSettings=false;
// currentRegions as read from the file (JSON): the overlay asks for the saved state until they differ
let currentRegionsSaved='[]';
let autosaveTO=null, drawing=false, startX=0,startY=0,curX=0,curY=0;
let pendingBox=null, editingBoxIdx=null;
let vtTagging=false;   // true while the shared tag modal is tagging a VIDEO box
let activeRegionIdx=-1, _suppressPaste=false, currentFlag=null;
// selectedRegionIdx is the PINNED region whose tags/description are being edited
// in the per-region editor (distinct from activeRegionIdx, which is hover-only).
let selectedRegionIdx=-1;
let highlightRegionBox=null;
let highlightRegionFile=null;
let currentPage=0, totalFiles=0, currentSearch='', currentFolder='', allFolders=[];
let PAGE=200;
let _brandClearLogo = false;

// -- Canvas overlay hooks -----------------------------------------------------
// Legacy: only meta_editor still uses this; modules draw with host.register_overlay.
// Modules register a draw function here to paint on top of the image canvas. The
// core render loop (viewer.js, editor.js popout) calls runCanvasOverlays after
// drawing regions. When a module is disabled its draw fn is simply never
// registered, so the overlay vanishes with no core edit. Each fn is called as
// fn(ctx, drawW, drawH, scale).
window.canvasOverlays = window.canvasOverlays || [];
function registerCanvasOverlay(fn){
  if(typeof fn==='function' && !window.canvasOverlays.includes(fn))
    window.canvasOverlays.push(fn);
}
function runCanvasOverlays(ctx,dw,dh,scale){
  for(const fn of window.canvasOverlays){
    try{ fn(ctx,dw,dh,scale); }catch(e){ /* one bad overlay must not break render */ }
  }
}

/** @brief A client service a module offers front ends (host.offer_client_service), or null:
 *  the page knows the service's name, never the module. */
function clientService(name){
  return ((window.CIM_MODULE_UI||{}).client_services||[]).find(s=>s.name===name)||null;
}

// -- File-metadata hooks ------------------------------------------------------
// Modules register fn(meta, filename) here to pick their own fields out of the
// metadata packet each time the viewer loads a file (e.g. the pose module reads
// meta.pose). Called by selectFile before drawCanvas, so overlays see fresh state.
window.fileMetaHooks = window.fileMetaHooks || [];
function registerFileMetaHook(fn){
  if(typeof fn==='function' && !window.fileMetaHooks.includes(fn))
    window.fileMetaHooks.push(fn);
}
function runFileMetaHooks(meta, fn){
  for(const h of window.fileMetaHooks){
    try{ h(meta, fn); }catch(e){ console.error(e); }
  }
}

// -- Gallery tile hooks -------------------------------------------------------
// Modules register fn(tile, item) here to decorate an image tile of the grid
// from the fields their file enricher attached to the row (e.g. the stacks
// module marks a stack's cover). Called by renderGallery after the tile is
// built; a disabled module never registers, so its marks simply vanish.
window.galleryTileHooks = window.galleryTileHooks || [];
/** @brief Add fn(tile, item) to run on every image tile the grid renders. */
function registerGalleryTileHook(fn){
  if(typeof fn==='function' && !window.galleryTileHooks.includes(fn))
    window.galleryTileHooks.push(fn);
}
/** @brief Run every gallery tile hook on one tile; one bad hook does not break the grid. */
function runGalleryTileHooks(tile, item){
  for(const h of window.galleryTileHooks){
    try{ h(tile, item); }catch(e){ console.error(e); }
  }
}

// -- Control-button extension areas -------------------------------------------
// Named regions in the UI that modules can append buttons to, instead of the
// core template reserving a slot per feature. An area is any element carrying
// data-ext-area="<name>" (there can be several with the same name, e.g. the
// gallery bulk bar exists in both the pane and the modal). A module calls
//   registerControlButton('ai_tools', {label: 'Pose', onclick: 'runPose()', variant: 'tertiary'})
// (a cimButton spec; raw HTML is still accepted for non-button controls)
// and the HTML is appended to every current AND future element of that area.
// Registrations are remembered so areas rendered later (or re-rendered) still
// receive them; data-feature on the injected markup is honoured.
window._extButtons = window._extButtons || {};   // area -> [html, ...]
function _applyExtButtonsTo(el){
  const area = el.getAttribute('data-ext-area');
  const htmls = window._extButtons[area] || [];
  for(const html of htmls){
    // Skip if this exact button was already appended to this element.
    if(el.querySelector(`[data-ext-key="${_extKey(html)}"]`)) continue;
    const tmp=document.createElement('template'); tmp.innerHTML=html.trim();
    const node=tmp.content.firstElementChild;
    if(!node) continue;
    node.setAttribute('data-ext-key', _extKey(html));
    el.appendChild(node);
  }
  if(window.applyFeatureVisibility) applyFeatureVisibility(el);
}
function _extKey(html){
  // cheap stable-ish key so the same registration isn't duplicated on re-scan
  let h=0; for(let i=0;i<html.length;i++){ h=(h*31+html.charCodeAt(i))|0; }
  return 'e'+(h>>>0);
}
// The core button. Every module button is built here so a palette, a size or a
// style change reaches all of them at once (colours: theming.css, cim-btn-*).
//   cimButton({label, onclick, variant, size, id, feature, title, cls, attrs, hidden})
//   variant: primary | secondary | tertiary | ok | warn | danger | neutral
//            (accent / accent2 / accent3 / green / amber / red / gray)
//   size:    block (full-width panel button) | sm (bar button) | xs (inline chip)
// registerControlButton(area, {...}) takes the same object and picks the size
// that suits the area.
const _CIM_AREA_SIZE = {ai_tools: 'block', gallery_bulk: 'sm', gallery_tools: 'sm', search_tools: 'xs', comic_tools: 'sm',
                        viewer_toggles: 'sm', edit_tools: 'sm', editor_actions: 'xs', popout_tools: 'sm', review_actions: 'xs', description_tools: 'xs',
                        header_tools: 'sm', editor_fields: 'xs', bulk_primary: 'sm',
                        bulk_more_top: 'sm'};
/** @brief The button size of `area`: its entry above, else "xs" for any other "<x>_tools"
 *  area (a module's or a listing scope's tool strip), else "sm". */
function _cimAreaSize(area){
  return _CIM_AREA_SIZE[area] || (/_tools$/.test(area || '') ? 'xs' : 'sm');
}
function cimButton(o){
  o = o || {};
  const a = [`type="button"`, `class="cim-btn cim-btn-${o.variant || 'primary'} cim-btn-${o.size || 'sm'}${o.cls ? ' ' + o.cls : ''}"`];
  if(o.id) a.push(`id="${_esc(o.id)}"`);
  if(o.onclick) a.push(`onclick="${_esc(o.onclick)}"`);
  if(o.feature) a.push(`data-feature="${_esc(o.feature)}"`);
  if(o.title) a.push(`title="${_esc(o.title)}"`);
  if(o.hidden) a.push(`style="display:none"`);
  for(const [k, v] of Object.entries(o.attrs || {})) a.push(`${k}="${_esc(v)}"`);
  return `<button ${a.join(' ')}>${o.html != null ? o.html : _esc(o.label || '')}</button>`;
}
function registerControlButton(area, html){
  if(html && typeof html === 'object') html = cimButton({size: _cimAreaSize(area), ...html});
  (window._extButtons[area] = window._extButtons[area] || []).push(html);
  document.querySelectorAll(`[data-ext-area="${area}"]`).forEach(_applyExtButtonsTo);
}
/** @brief Re-apply all registrations to every area now in the DOM. Call after markup
 *  that contains extension areas is (re)rendered - e.g. opening the gallery modal.
 */
function refreshControlButtons(){
  document.querySelectorAll('[data-ext-area]').forEach(_applyExtButtonsTo);
}

/** @brief Requests by key where only the newest counts: {seq, ctl of the one on its way}. */
const _latest = {};
function _latestOf(key){ return _latest[key] = _latest[key] || {seq: 0, ctl: null}; }
/** @brief Drop the request of `key` that is on its way: its answer is ignored. */
function latestDrop(key){
  const s = _latestOf(key);
  s.seq++;
  if(s.ctl) s.ctl.abort();
  s.ctl = null;
}
/** @brief Which request of `key` is the newest: a number that changes with every one. */
function latestSeq(key){ return _latestOf(key).seq; }
/** @brief Is a request of `key` on its way? */
function latestBusy(key){ return !!_latestOf(key).ctl; }
/** @brief fetch() a JSON answer for something shown in one place (a search's results), so a
 *  slow answer never replaces a newer one's: a new request of the same key cancels the last.
 *  @return the answer; null when it failed; undefined when a newer request took over (leave
 *          the page as it is). */
async function latestJson(key, url, init){
  latestDrop(key);
  const s = _latestOf(key), mine = s.seq, ctl = s.ctl = new AbortController();
  let data = null;
  try{ data = await (await fetch(url, {...init, signal: ctl.signal})).json(); }catch(e){ data = null; }
  if(mine !== s.seq) return undefined;
  s.ctl = null;
  return data;
}
Object.assign(window, {latestJson, latestDrop, latestSeq, latestBusy});

// -- HTML helpers ---------------------------------------------------------------
/** @brief HTML-escape for innerHTML templates. Core-owned: gallery.js/globals.js use it,
 *  so it must not depend on a module script (books/fetch/pipeline redefine it
 *  identically for their own files).
 */
function _esc(s){ return String(s ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
/** @brief A value as a JS string argument inside an inline handler attribute:
 *  onclick="openBook(${_jsArg(path)})". JSON-quoted, then HTML-escaped, so a quote
 *  or apostrophe in the value can't end the string or the attribute. */
function _jsArg(s){ return _esc(JSON.stringify(String(s ?? ''))); }

// window.* (not `let`) so module scripts can read it as window.selectedFiles
// as well as bare selectedFiles. Never reassigned - mutate in place.
/** @brief A Set that redraws the selection UI (bulk bar, tile rings) after any change,
 *  batched to one redraw per tick, so a caller that clears or edits the selection
 *  without calling refreshSelectionUI (a plain tile click, archive, trash, stacks,
 *  reorganize) can't leave the bulk bar up with a stale count. */
class _CIMSelection extends Set {
  _changed(){
    if(this._queued) return;
    this._queued=true;
    queueMicrotask(()=>{
      this._queued=false;
      if(typeof refreshSelectionUI==='function'){ try{ refreshSelectionUI(); }catch(e){} }
    });
  }
  add(v){ const had=this.has(v); super.add(v); if(!had) this._changed(); return this; }
  delete(v){ const r=super.delete(v); if(r) this._changed(); return r; }
  clear(){ const had=this.size>0; super.clear(); if(had) this._changed(); }
}
window.selectedFiles = new _CIMSelection();   // rel_paths currently selected
let lastClickedFile = null;      // for shift-range selection
/** @brief The file last opened by a plain click or an arrow key: a Ctrl+click after it selects both. */
let openedFile = null;
let galleryFiles = [];           // current page's file list, in render order

/** @brief Thumbnails load near the viewport and are dropped again once they are well out
 *  of it (scrolled away, or their pane hidden), so a long grid keeps a bounded number of
 *  images decoded instead of growing until the tab crashes. Three shapes:
 *   - a tile with data-src and an <img> child (gallery, favorites, memories, timeline: io.observe)
 *   - a chip with data-thumb painted as its background (people, review)
 *   - any <img loading="lazy"> (the browser's own lazy loading never unloads)
 *  Chips and lazy images are picked up by themselves when they are added to the page.
 */
const CIMLazy=(()=>{
  const NEAR='300px', FAR='1500px';
  const tracked=new Set();
  // thumbnails that failed: shown as such, not fetched again on every scroll past
  const failed=new Set();
  function markFailed(el){
    el.querySelector('.skeleton')?.remove();
    if(el.querySelector('.cim-thumb-failed')) return;
    const m=document.createElement('div');
    if(getComputedStyle(el).position==='static') el.style.position='relative';
    m.className='cim-thumb-failed absolute inset-0 flex items-center justify-center text-center p-1 text-[10px] text-gray-500 bg-gray-800';
    m.textContent=_t('gallery.thumb_failed');
    el.appendChild(m);
  }
  const hasIO=typeof IntersectionObserver!=='undefined';
  function show(el){
    if(el.tagName==='IMG'){
      const u=el.dataset.lazySrc;
      if(u && !el.getAttribute('src')) el.src=u;
      el.style.minWidth=el.style.minHeight='';
      return;
    }
    if(el.dataset.thumb){ el.style.backgroundImage=`url('${el.dataset.thumb}')`; return; }
    const img=el.querySelector('img'), u=el.dataset.src;
    if(!img || !u || img.getAttribute('src')) return;
    if(failed.has(u)){ markFailed(el); return; }
    img.onload=()=>{ img.classList.add('loaded'); el.querySelector('.skeleton')?.remove(); };
    img.onerror=()=>{ failed.add(u); markFailed(el); };
    img.src=u;
  }
  function hide(el, r){
    if(el.tagName==='IMG'){
      const s=el.getAttribute('src');
      if(!s || s.startsWith('blob:') || s.startsWith('data:')) return;
      // keep the box while it is empty so nothing around it moves
      if(r && r.width && r.height){ el.style.minWidth=r.width+'px'; el.style.minHeight=r.height+'px'; }
      el.dataset.lazySrc=s; el.removeAttribute('src');
      return;
    }
    if(el.dataset.thumb){ el.style.backgroundImage=''; return; }
    const img=el.querySelector('img');
    if(!img || !img.getAttribute('src')) return;
    img.onload=img.onerror=null;
    img.removeAttribute('src'); img.classList.remove('loaded');
  }
  const near=hasIO ? new IntersectionObserver(es=>{
    for(const e of es) if(e.isIntersecting) show(e.target);
  },{rootMargin:NEAR}) : null;
  const far=hasIO ? new IntersectionObserver(es=>{
    for(const e of es){
      if(!e.target.isConnected){ forget(e.target); continue; }
      if(!e.isIntersecting) hide(e.target, e.boundingClientRect);
    }
  },{rootMargin:FAR}) : null;
  function observe(el){
    if(!el || tracked.has(el)) return;
    if(!near){ show(el); return; }
    tracked.add(el); near.observe(el); far.observe(el);
  }
  function forget(el){
    if(!tracked.delete(el)) return;
    near.unobserve(el); far.unobserve(el);
  }
  /** @brief Track every chip and lazy image in root (root included). A lazy image inside a
   *  tile that is already tracked is left to the tile. */
  function scan(root){
    if(!root || root.nodeType!==1) return;
    const sel='img[loading="lazy"],[data-thumb]';
    const els=root.matches(sel) ? [root] : [];
    els.push(...root.querySelectorAll(sel));
    for(const el of els){
      if(el.tagName==='IMG' && el.parentElement && tracked.has(el.parentElement)) continue;
      observe(el);
    }
  }
  if(typeof MutationObserver!=='undefined'){
    new MutationObserver(ms=>{
      for(const m of ms) for(const n of m.addedNodes) scan(n);
    }).observe(document.documentElement,{childList:true,subtree:true});
  }
  // tiles removed from the page (a re-render) stop being tracked
  setInterval(()=>{ for(const el of tracked) if(!el.isConnected) forget(el); }, 20000);
  return {observe, forget, scan, tracked};
})();
window.CIMLazy=CIMLazy;
const io={ observe: el=>CIMLazy.observe(el), unobserve: el=>CIMLazy.forget(el) };

// -- Editor enable ------------------------------------------------------------
/** @brief Enable or grey out the parts of the editor pane that act on the open file:
 *  the top (#editor_panel: description, tags, albums, quality; with no file it shows
 *  a "No file selected" line instead of its fields) and the Edit tab's tools
 *  (#editor_tools: rotate, crop, boxes...).
 *  @param on   true while a file is open.
 *  @param why  what the line says in place of "No file selected" (the open file could not be read). */
function setEditorEnabled(on, why){
  const note=document.querySelector('#editor_panel > .editor-idle-note');
  if(note) note.textContent=why||_t('viewer.no_file_selected');
  ['editor_panel','editor_tools'].forEach(id=>{
    const el=document.getElementById(id); if(!el) return;
    el.classList.toggle('opacity-50',!on);
    el.classList.toggle('pointer-events-none',!on);
  });
  document.getElementById('editor_panel')?.classList.toggle('editor-idle',!on);
}
window.setEditorEnabled=setEditorEnabled;

// -- Sync with disk ----------------------------------------------------------
/** @brief Start a library sync and follow it until it ends: a quick sync re-reads
 *  changed files, purges rows of deleted ones and rewrites files whose last metadata
 *  write failed; shift-click runs a full sync (every file re-read). Progress shows in
 *  #status_text (the editor's footer) and #sync_status (beside the button in Settings >
 *  Storage); the gallery reloads when it is done.
 *  @param ev  the click event (shiftKey picks a full sync).
 */
async function reconcileLibrary(ev){
  const btn=document.getElementById('btn_reconcile');
  // progress goes to the status footer and beside the button (Settings > Storage)
  const say=t=>['status_text','sync_status'].forEach(id=>{
    const el=document.getElementById(id); if(el) el.innerText=t; });
  const mode=(ev&&ev.shiftKey)?'full':'quick';
  const done=()=>{ if(btn){btn.disabled=false;btn.classList.remove('opacity-50');} };
  if(btn){btn.disabled=true;btn.classList.add('opacity-50');}
  try{
    const r=await fetch('/api/sync',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({mode})});
    const d=await r.json();
    if(!d.success && !(d.status&&d.status.running)){ say(_t('sync.failed',{error:d.error||r.status})); done(); return; }
    if(!d.success) say(_t('sync.already_running'));
  }catch(e){ say(_t('sync.failed',{error:e})); done(); return; }
  const poll=async()=>{
    let s=null;
    try{ s=await fetch('/api/sync/status').then(r=>r.json()); }catch(e){ s=null; }
    if(s && s.running){
      say(_t('sync.progress',{mode:_t('sync.mode.'+s.mode,null,s.mode),phase:s.phase})+(s.total?` ${s.done}/${s.total}`:'')+'...');
      setTimeout(poll,1500);
      return;
    }
    if(s){
      const res=s.result||{};
      say(s.error?_t('sync.failed',{error:s.error}):
        _t('sync.done',{mode:_t('sync.mode.'+s.mode,null,s.mode),purged:res.purged||0,pushed:res.pushed||0,indexed:res.indexed||0}));
    }
    done();
    if(typeof loadGallery==='function') loadGallery();
  };
  setTimeout(poll,300);
}

/** @brief Tells the server whether somebody uses the page: a cookie each input renews for a
 *  minute, and one while a video plays. A page that is only open holds up no background job
 *  (client_use.py). */
(()=>{
  const cookie=(name,secs)=>{ document.cookie=`${name}=1; path=/; max-age=${secs}; SameSite=Lax`; };
  let used=0, played=0;
  const use=(e)=>{
    if(e && e.type==='pointermove' && !e.movementX && !e.movementY) return;
    if(Date.now()-used>5000){ used=Date.now(); cookie('cim_active',60); }
  };
  for(const ev of ['pointermove','pointerdown','keydown','wheel','touchstart'])
    window.addEventListener(ev,use,{capture:true,passive:true});
  if(!document.hidden) use();
  const film=(e)=>e.target.videoWidth>0 && !(e.target.loop && e.target.muted);
  document.addEventListener('timeupdate',(e)=>{
    if(film(e) && !e.target.paused && Date.now()-played>2000){ played=Date.now(); cookie('cim_video',8); }
  },true);
  for(const ev of ['pause','ended'])
    document.addEventListener(ev,(e)=>{ if(film(e)){ played=0; cookie('cim_video',0); } },true);
})();

// -- Polling ----------------------------------------------------------------
async function fetchState(){
  try{
    const s=await fetch('/api/state').then(r=>r.json());
    document.getElementById('status_text').innerText=s.status_text;
    applyBranding(s);
    if(s.thumb_v) window.CIM_THUMB_V=s.thumb_v;  // thumbnail settings version (Settings > Media)
    // the library's version: files added, removed or moved - here, by a background job
    // (queued uploads, sync, downloads) or by someone else. The gallery catches up.
    if(s.lib_v!==undefined){
      if(window._libV!==undefined && s.lib_v!==window._libV && typeof window.onLibraryChanged==='function')
        window.onLibraryChanged(s.lib_v);
      window._libV=s.lib_v;
    }
    // While the settings modal is open we FREEZE its working copy: the 2.5s poll
    // must not touch the quick-filter cache/editor or re-render anything the user
    // is editing - not even if another user saves settings meanwhile. The modal
    // took a fresh snapshot on open; it's released on save/close. The chips under
    // the search box are only refreshed when settings are closed (they mirror the
    // live cache, which is frozen while editing anyway).
    if(!window._settingsOpen){
      quick_filters_cache = s.search_quick_filters || [];
      if(typeof renderQuickFilters==='function') renderQuickFilters();
    }
    if(!hasSettings){ populateSettingsForm(s); hasSettings=true; }
  }catch(e){}
}

function populateSettingsForm(s){
  try{
      const _set=(id,v)=>{const e=document.getElementById(id); if(e) e.value=v;};
      // faces / people
      const _g=s.model_groups||{};
      const _fill=(id,cur,list,label)=>{
        const el=document.getElementById(id); if(!el) return;
        el.querySelectorAll('option:not(:first-child)').forEach(o=>o.remove());
        (list||[]).forEach(p=>{
          const o=document.createElement('option');
          o.value=p; o.textContent=p.split('/').pop();
          if(p===cur) o.selected=true; el.appendChild(o);
        });
      };
      const bn=document.getElementById('cfg_brand_name');
      if(bn) bn.value=s.brand_name||'';
      const bp=document.getElementById('cfg_brand_logo_preview');
      if(bp){ if(s.brand_logo){ bp.src=s.brand_logo; bp.classList.remove('hidden'); }
              else bp.classList.add('hidden'); }
      gateBrandingSection();
  }catch(e){}
}
setInterval(fetchState,2500); fetchState();

// -- Toast ------------------------------------------------------------------
function showToast(msg){
  let t=document.getElementById('toast');
  if(!t){
    t=document.createElement('div');
    t.id='toast';
    t.className='fixed bottom-6 left-1/2 -translate-x-1/2 bg-gray-700 border border-gray-500 text-white text-sm px-5 py-2 shadow-xl z-[100] transition-opacity text-center';
    t.style.maxWidth='min(90vw, 40rem)';
    t.style.cursor='pointer'; t.style.userSelect='text';
    // text selected in it: being copied
    const selected=()=>{ const sel=window.getSelection();
      return !!(sel && !sel.isCollapsed && t.contains(sel.anchorNode)); };
    const hide=()=>{ t.style.opacity='0'; t.style.pointerEvents='none'; };
    // never while the pointer is on it or its text is selected (checked again later),
    // also when a new message comes in meanwhile
    const timeout=()=>{ if(selected()){ t._to=setTimeout(timeout, 1500); return; } hide(); };
    const later=()=>{ clearTimeout(t._to); if(!t._hover) t._to=setTimeout(timeout, t._ms); };
    t.addEventListener('mouseenter', ()=>{ t._hover=true; clearTimeout(t._to); });
    t.addEventListener('mouseleave', ()=>{ t._hover=false; later(); });
    t.addEventListener('click', ()=>{ if(selected()) return;   // the end of a drag-select
      clearTimeout(t._to); t._hover=false; hide(); });
    t._later=later;
    document.body.appendChild(t);
  }
  const text=String(msg==null?'':msg);
  t.innerText=text;
  t.style.borderRadius = text.length>60 ? '0.75rem' : '9999px';
  t.style.opacity='1'; t.style.pointerEvents='';
  t._ms=Math.min(20000, Math.max(2500, 1000+60*text.length));
  t._later();
}

// -- Background bulk jobs ------------------------------------------------------
/** @brief Resolve a bulk endpoint's reply to a finished result. A reply with
 * `background: true` carries a job; this polls /api/job/<id> until it ends and
 * returns {success, done, errors, counts, total, updated}, so callers treat the
 * inline and background cases alike. */
async function awaitBulk(d, onProgress){
  if(!d || !d.background || !d.job) return d;
  let job=d.job;
  while(job.running){
    if(onProgress) onProgress(job);
    await new Promise(r=>setTimeout(r, Math.min(2000, 300+job.total*5)));
    const r=await fetch(`/api/job/${encodeURIComponent(job.id)}`).then(r=>r.json()).catch(()=>null);
    if(!r || !r.success){ return {success:false, error:'job lost'}; }
    job=r.job;
  }
  return {success:true, background:true, done:job.done, updated:job.done, errors:job.errors||[],
          counts:job.counts||{}, total:job.total, label:job.label};
}

// -- Global keyboard shortcuts ----------------------------------------------
document.addEventListener('keydown', async e=>{
  const tag=document.activeElement.tagName;
  const inInput = tag==='INPUT'||tag==='TEXTAREA'||tag==='SELECT';

  const mode = (typeof mediaMode==='undefined') ? 'image' : mediaMode;

  if(e.key==='Delete' && !inInput && mode==='book'){
    e.preventDefault();
    if(typeof deleteCurrentBook==='function') deleteCurrentBook();
    return;
  }

  // Delete key with selection (and no input focused)
  if(e.key==='Delete' && !inInput && mode==='image' && selectedFiles.size>0){
    e.preventDefault();
    bulkDelete();
    return;
  }

  // Delete key for single current file
  if(e.key==='Delete' && !inInput && mode==='image' && window.currentFile && selectedFiles.size===0){
    e.preventDefault();
    deleteCurrentFile();
    return;
  }

  // Left / Right / Home / End: previous / next / first / last file in the gallery
  // order (CIMNav crosses page edges). Not while typing or while a modal (the
  // popout, where the Simple layout's viewer has its own arrows) owns the keys.
  if(['ArrowLeft','ArrowRight','Home','End'].includes(e.key) && !inInput && !e.defaultPrevented
     && !e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey && mode==='image' && window.CIMNav && galleryFiles.length
     && !(document.activeElement && document.activeElement.isContentEditable) && !CIMNav.modalOpen()){
    e.preventDefault();
    if(e.key==='ArrowRight') CIMNav.next();
    else if(e.key==='ArrowLeft') CIMNav.prev();
    else if(e.key==='Home') CIMNav.first();
    else CIMNav.last();
    return;
  }

  // Escape: clear selection or close popout
  if(e.key==='Escape'){
    if(!document.getElementById('popout_modal').classList.contains('hidden')){
      closePopout(); return;
    }
    if(selectedFiles.size>0){ clearSelection(); return; }
  }
});