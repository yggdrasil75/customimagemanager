// -- State ------------------------------------------------------------------
window.currentFile=null;
let currentRegions=[], currentRegionsFile=null, hasSettings=false;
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
let currentTags=[];
let PAGE=200;
let _brandClearLogo = false;

// -- Canvas overlay hooks -----------------------------------------------------
// Modules register a draw function here to paint on top of the image canvas
// (e.g. the pose module's skeleton). The core render loop (viewer.js, editor.js
// popout) calls runCanvasOverlays after drawing regions. When a module is
// disabled its draw fn is simply never registered, so the overlay vanishes with
// no core edit. Each fn is called as fn(ctx, drawW, drawH, scale).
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
                        viewer_toggles: 'sm', editor_actions: 'xs', popout_tools: 'sm', review_actions: 'xs', description_tools: 'xs',
                        book_tools: 'xs', music_tools: 'xs', ai_tooling_links: 'sm', album_tools: 'xs',
                        header_tools: 'sm'};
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
  if(html && typeof html === 'object') html = cimButton({size: _CIM_AREA_SIZE[area] || 'sm', ...html});
  (window._extButtons[area] = window._extButtons[area] || []).push(html);
  document.querySelectorAll(`[data-ext-area="${area}"]`).forEach(_applyExtButtonsTo);
}
/** @brief Re-apply all registrations to every area now in the DOM. Call after markup
 *  that contains extension areas is (re)rendered - e.g. opening the gallery modal.
 */
function refreshControlButtons(){
  document.querySelectorAll('[data-ext-area]').forEach(_applyExtButtonsTo);
}

// -- Tags list box ------------------------------------------------------------
function syncTagMirror(){
  const m=document.getElementById('meta_tags');
  if(m) m.value=currentTags.join(', ');
}
/** @brief A tag prefixed with '?' is an unconfirmed (AI/auto) suggestion.
 *  HTML-escape for innerHTML templates. Core-owned: gallery.js/globals.js use it,
 *  so it must not depend on a module script (books/fetch/pipeline redefine it
 *  identically for their own files).
 */
function _esc(s){ return String(s ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
/** @brief A value as a JS string argument inside an inline handler attribute:
 *  onclick="openBook(${_jsArg(path)})". JSON-quoted, then HTML-escaped, so a quote
 *  or apostrophe in the value can't end the string or the attribute. */
function _jsArg(s){ return _esc(JSON.stringify(String(s ?? ''))); }
function tagIsConfirmed(t){ return !String(t).startsWith('?'); }
function tagName(t){ t=String(t); return t.startsWith('?')?t.slice(1):t; }
function renderTags(){
  const box=document.getElementById('tag_list'); if(!box) return;
  if(!currentTags.length){
    box.innerHTML=`<div class="text-[11px] text-gray-600 italic px-1 py-0.5">${_t('tags.none')}</div>`;
  }else{
    box.innerHTML=currentTags.map((t,i)=>{
      const name=tagName(t);
      const conf=tagIsConfirmed(t);
      // Inline-editable input (mirrors the box list) so a typo is a one-click fix
      // instead of delete-and-re-add. Confirmed dot is blue, suggestions amber.
      return `<div class="rrow tag-row ${conf?'':'tag-unconfirmed'} flex items-center gap-1"
          title="${conf?'':_t('tags.unconfirmed_title')}">
        <span class="inline-block w-2 h-2 rounded-full flex-shrink-0" style="background:${conf?'#3B82F6':'#F59E0B'}"></span>
        <input class="tag-edit flex-1 min-w-0 bg-transparent border-b border-transparent focus:border-gray-500 focus:outline-none"
          value="${_esc(name)}" onchange="renameTag(${i}, this.value)">
        ${conf?'':`<span class="tag-ok flex-shrink-0" onclick="acceptTag(${i})" title="${_t('tags.confirm')}">✓</span>`}
        <span class="tag-x flex-shrink-0" onclick="removeTag(${i})" title="${_t('common.remove')}">✕</span>
      </div>`;
    }).join('');
  }
  // Append a read-only rollup of every region's tags so the whole-image Tags
  // box is the combined view (image tags + region tags). Region tags are edited
  // in the per-region editor; here they're shown with their region name and are
  // click-to-jump into that region's editor.
  const regionRows=[];
  (currentRegions||[]).forEach((b,ri)=>{
    (b.region_tags||[]).forEach(t=>{
      const name=rtagName(t), conf=rtagIsConfirmed(t), pending=rtagIsPending(t);
      const dot=conf?'#3B82F6':(pending?'#F59E0B':'#6B7280');
      regionRows.push(`<div class="rrow tag-row flex items-center gap-1 opacity-90 cursor-pointer"
          title="${_esc(_t('tags.region_tag_title',{region:b.class_name||_t('tags.region')}))}"
          onclick="selectRegion(${ri})">
        <span class="inline-block w-2 h-2 rounded-full flex-shrink-0" style="background:${dot}"></span>
        <span class="flex-1 min-w-0 truncate">${_esc(name)}</span>
        <span class="text-[9px] text-indigo-400 flex-shrink-0">${_esc(b.class_name||_t('tags.region'))}</span>
      </div>`);
    });
  });
  if(regionRows.length){
    const box2=document.getElementById('tag_list');
    if(box2 && !currentTags.length) box2.innerHTML='';
    if(box2) box2.innerHTML += '<div class="text-[9px] text-gray-600 uppercase tracking-wider px-1 pt-1 border-t border-gray-800 mt-1">'+_t('tags.region_tags')+'</div>'
                              + regionRows.join('');
  }
  const rtCount=regionRows.length;
  const total=currentTags.length;
  const unconf=currentTags.filter(t=>!tagIsConfirmed(t)).length;
  const c=document.getElementById('tag_count');
  if(c){
    const parts=[];
    if(total) parts.push(_t('tags.count_image',{n:total}));
    if(rtCount) parts.push(_t('tags.count_region',{n:rtCount}));
    let txt=parts.join(' + ');
    if(unconf) txt+=' | '+_t('tags.count_unconfirmed',{n:unconf});
    c.textContent=txt;
  }
  const btn=document.getElementById('btn_confirm_all_tags');
  if(btn) btn.style.display=unconf?'inline-block':'none';
  syncTagMirror();
  if(window.CIMFeatures) window.CIMFeatures.apply(box);
}
/** @brief Edit a tag's text in place, preserving its confirmed/unconfirmed state. */
function renameTag(i,name){
  if(i<0||i>=currentTags.length) return;
  const nm=tagName((name||'').trim());
  if(!nm){ removeTag(i); return; }                 // cleared -> delete
  const conf=tagIsConfirmed(currentTags[i]);
  // If the new name collides with another existing tag, merge (drop this one,
  // keeping the more-confirmed of the two).
  const other=currentTags.findIndex((t,j)=>j!==i && tagName(t).toLowerCase()===nm.toLowerCase());
  if(other>=0){
    if(conf && !tagIsConfirmed(currentTags[other])) currentTags[other]=nm;
    currentTags.splice(i,1);
  }else{
    currentTags[i]=conf?nm:('?'+nm);
  }
  renderTags(); triggerAutosave();
}
/** @brief Confirm one suggested tag (strip the '?' sentinel) and persist. */
function acceptTag(i){
  if(i<0||i>=currentTags.length) return;
  currentTags[i]=tagName(currentTags[i]);
  renderTags(); triggerAutosave();
}
/** @brief Reject one suggested tag: remove it and persist. */
function rejectTag(i){
  currentTags.splice(i,1); renderTags(); triggerAutosave();
}
/** @brief Confirm every suggested tag on the current file at once. */
function confirmAllTags(){
  currentTags=currentTags.map(tagName);
  renderTags(); triggerAutosave();
}
function setTags(arr){
  // Dedupe by bare name. If both a confirmed and unconfirmed version of the same
  // name arrive, keep the confirmed one.
  const idx=new Map(); currentTags=[];
  (arr||[]).forEach(t=>{
    t=(t||'').trim(); if(!t) return;
    const key=tagName(t).toLowerCase();
    if(!idx.has(key)){ idx.set(key,currentTags.length); currentTags.push(t); }
    else if(tagIsConfirmed(t)){ currentTags[idx.get(key)]=t; }   // upgrade to confirmed
  });
  renderTags();
}
function removeTag(i){
  currentTags.splice(i,1); renderTags(); triggerAutosave();
}
function addTagsFromInput(){
  const inp=document.getElementById('tag_add_input'); if(!inp) return;
  const parts=inp.value.split(',').map(s=>tagName(s.trim())).filter(Boolean);
  let changed=false;
  parts.forEach(name=>{
    const i=currentTags.findIndex(t=>tagName(t).toLowerCase()===name.toLowerCase());
    if(i<0){ currentTags.push(name); changed=true; }               // new confirmed tag
    else if(!tagIsConfirmed(currentTags[i])){ currentTags[i]=name; changed=true; } // confirm suggestion
  });
  inp.value='';
  if(changed){ renderTags(); triggerAutosave(); }
}
/** @brief Adopt whatever legacy code wrote into the hidden mirror (#meta_tags) back into
 *  the list box. Call after AI/auto-tag flows that set meta_tags.value directly.
 */
function adoptMirrorTags(){
  const m=document.getElementById('meta_tags');
  if(!m) return;
  setTags(m.value.split(',').map(s=>s.trim()).filter(Boolean));
}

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

// -- Sync with disk ----------------------------------------------------------
/** @brief Start a library sync and follow it until it ends: a quick sync re-reads
 *  changed files, purges rows of deleted ones and rewrites files whose last metadata
 *  write failed; shift-click runs a full sync (every file re-read). Progress shows in
 *  #status_text; the gallery reloads when it is done.
 *  @param ev  the click event (shiftKey picks a full sync).
 */
async function reconcileLibrary(ev){
  const btn=document.getElementById('btn_reconcile');
  const st=document.getElementById('status_text');
  const say=t=>{ if(st) st.innerText=t; };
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

  // Ctrl+V on gallery (no input focused) -> paste clipboard as bulk tag
  if((e.ctrlKey||e.metaKey) && e.key==='v' && !inInput && selectedFiles.size>0){
    e.preventDefault();
    try{
      const text=(await navigator.clipboard.readText()).trim();
      if(text){
        document.getElementById('bulk_tag_input').value=text;
        applyBulkTag();
      }
    }catch(_){ showToast(_t('tags.clipboard_denied')); }
    return;
  }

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