// -- Folder scope: breadcrumb + tree ----------------------------------------
// currentFolder is the single source of truth ('' = all, '/' = top level only,
// 'a/b' = that folder). #folder_select is a hidden input mirroring it for older
// callers; the toolbar shows a breadcrumb and a tree popover instead.
let folderTree=null;                    // /api/folders?tree=1 root node
let currentFolderRecursive=new URLSearchParams(location.search).get('recursive')==='1';
const _folderOpen=new Set();            // expanded tree paths

async function loadFolders(){
  try{
    const d=await fetch('/api/folders?tree=1').then(r=>r.json());
    allFolders=d.folders||[];
    folderTree=d.tree||_folderTreeFromFlat(allFolders);
    // If the remembered folder disappeared from disk, fall back to All folders.
    const has=(currentFolder==='')||(currentFolder==='/'&&folderTree.count>0)||!!_folderNode(currentFolder);
    if(!has) currentFolder='';
  }catch(e){}
  renderFolderCrumbs();
  renderFolderTree();
}

/** @brief Build a tree from the flat /api/folders list (a server without ?tree=1). */
function _folderTreeFromFlat(flat){
  const root={name:'',path:'',count:0,total:0,children:[]}, idx={'':root};
  (flat||[]).forEach(f=>{
    if(f.path==='/'){ root.count=f.count; return; }
    let parent=root;
    f.path.split('/').forEach((part,i,arr)=>{
      const p=arr.slice(0,i+1).join('/');
      if(!idx[p]){ idx[p]={name:part,path:p,count:0,total:0,children:[]}; parent.children.push(idx[p]); }
      parent=idx[p];
    });
    parent.count=f.count;
  });
  const tot=n=>(n.total=n.count+n.children.reduce((s,c)=>s+tot(c),0));
  tot(root);
  return root;
}

/** @brief The tree node for a folder path, or null. */
function _folderNode(path){
  if(!folderTree) return null;
  if(!path) return folderTree;
  let node=folderTree;
  for(const part of String(path).replace(/^\/+|\/+$/g,'').split('/')){
    node=(node.children||[]).find(c=>c.name===part);
    if(!node) return null;
  }
  return node;
}

/** @brief Scope the gallery to a folder ('' = all) and reload page 0. */
function setFolder(path, opts){
  opts=opts||{};
  currentFolder=path||'';
  if(opts.recursive!==undefined) currentFolderRecursive=!!opts.recursive;
  const sel=document.getElementById('folder_select'); if(sel) sel.value=currentFolder;
  toggleFolderTree(false);
  currentPage=0; loadGallery();
}
window.setFolder=setFolder;

function onFolderChange(){
  const sel=document.getElementById('folder_select');
  if(!sel) return;
  setFolder(sel.value);
}

/** @brief Draw the toolbar breadcrumb for currentFolder: "All / 2026 / trip".
 *  Every segment but the last goes up to that folder; the last one (and the
 *  caret) opens the tree. Long paths collapse their middle into "...".
 */
function renderFolderCrumbs(){
  const box=document.getElementById('folder_crumbs'); if(!box) return;
  const sel=document.getElementById('folder_select'); if(sel) sel.value=currentFolder;
  const segs=[{label:_t('gallery.crumb_all'),path:''}];
  if(currentFolder==='/') segs.push({label:_t('gallery.top_level'),path:'/'});
  else if(currentFolder){
    const parts=currentFolder.replace(/^\/+|\/+$/g,'').split('/');
    parts.forEach((p,i)=>segs.push({label:p,path:parts.slice(0,i+1).join('/')}));
  }
  const shown=segs.length>3 ? [segs[0],{label:'...',path:null},...segs.slice(-2)] : segs;
  const last=shown.length-1;
  box.innerHTML=shown.map((s,i)=>{
    const sep=i?'<span class="fcrumb-sep">/</span>':'';
    if(s.path===null) return `${sep}<button type="button" class="fcrumb" data-crumb-open="1" title="${_esc(currentFolder)}">...</button>`;
    const cur=i===last;
    return `${sep}<button type="button" class="fcrumb${cur?' fcrumb-cur':''}" ${cur?'data-crumb-open="1"':`data-crumb="${_esc(s.path)}"`} title="${cur?_t('gallery.choose_folder'):_t('gallery.go_to',{name:_esc(s.label)})}">${_esc(s.label)}</button>`;
  }).join('')
    +(currentFolderRecursive&&currentFolder?`<span class="fcrumb-sub" title="${_t('gallery.including_subfolders')}">+sub</span>`:'')
    +`<button type="button" class="fcrumb" data-crumb-open="1" title="${_t('gallery.choose_folder')}">&#9662;</button>`
    +(currentFolder&&currentFolder!=='/'?'<button type="button" class="fcrumb" data-crumb-move="1" data-feature="data.move" title="'+_t('gallery.move_folder_title')+'">'+_t('gallery.move')+'</button>':'');
  box.querySelectorAll('[data-crumb]').forEach(b=>b.addEventListener('click',e=>{
    e.stopPropagation(); setFolder(b.dataset.crumb);
  }));
  box.querySelectorAll('[data-crumb-open]').forEach(b=>b.addEventListener('click',e=>{
    e.stopPropagation(); toggleFolderTree();
  }));
  box.querySelectorAll('[data-crumb-move]').forEach(b=>b.addEventListener('click',e=>{
    e.stopPropagation(); moveCurrentFolder();
  }));
  if(window.applyFeatureVisibility) applyFeatureVisibility(box);
  box.title=currentFolder ? _t('gallery.folder_title',{folder:currentFolder==='/'?_t('gallery.top_level'):currentFolder}) : _t('gallery.all_folders');
}

/** @brief Render the folder tree into #folder_tree, honouring the filter box.
 *  With a filter, only matching folders and their ancestors show, expanded.
 */
function renderFolderTree(){
  const host=document.getElementById('folder_tree'); if(!host) return;
  const rec=document.getElementById('folder_recursive'); if(rec) rec.checked=currentFolderRecursive;
  if(!folderTree){ host.innerHTML=`<div class="text-gray-500 px-1">${_t('common.loading')}</div>`; return; }
  const q=(document.getElementById('folder_tree_filter')?.value||'').trim().toLowerCase();
  const match=n=>!q || n.path.toLowerCase().includes(q);
  const visible=n=>match(n) || (n.children||[]).some(visible);
  const row=(n,depth,label,path,hasKids)=>{
    const open=q ? true : _folderOpen.has(path);
    const on=(path===currentFolder);
    const n_=(n.count===n.total||!hasKids) ? `${n.count}` : `${n.count} / ${n.total}`;
    return `<div class="ftree-row${on?' ftree-on':''}" data-fpath="${_esc(path)}" style="padding-left:${4+depth*12}px" title="${_esc(path||_t('gallery.all_folders'))}">`
      +`<span class="ftree-tw" ${hasKids?`data-ftoggle="${_esc(path)}"`:''}>${hasKids?(open?'&#9662;':'&#9656;'):''}</span>`
      +`<span class="ftree-name">${_esc(label)}</span><span class="ftree-n">${n_}</span></div>`;
  };
  const walk=(n,depth)=>{
    let out='';
    for(const c of n.children||[]){
      if(!visible(c)) continue;
      const kids=(c.children||[]).some(visible);
      out+=row(c,depth,c.name,c.path,kids);
      if(kids && (q || _folderOpen.has(c.path))) out+=walk(c,depth+1);
    }
    return out;
  };
  let html=row({count:folderTree.total,total:folderTree.total},0,_t('gallery.all_folders'),'',false);
  if(folderTree.count>0 && (folderTree.children||[]).length && (!q || _t('gallery.top_level').toLowerCase().includes(q)))
    html+=row({count:folderTree.count,total:folderTree.count},1,_t('gallery.top_level'),'/',false);
  html+=walk(folderTree,1);
  host.innerHTML=html;
  if(q && !host.querySelector('[data-fpath]:not([data-fpath=""])'))
    host.insertAdjacentHTML('beforeend',`<div class="text-gray-500 px-1 py-1">${_t('gallery.no_folder_match')}</div>`);
}

/** @brief Open / close the folder tree popover. Opening expands the current folder's ancestors. */
function toggleFolderTree(force){
  const pop=document.getElementById('folder_tree_pop'); if(!pop) return;
  const open=force!==undefined ? !!force : pop.classList.contains('hidden');
  pop.classList.toggle('hidden', !open);
  if(!open) return;
  if(currentFolder && currentFolder!=='/'){
    const parts=currentFolder.split('/');
    for(let i=1;i<parts.length;i++) _folderOpen.add(parts.slice(0,i).join('/'));
  }
  renderFolderTree();
  const f=document.getElementById('folder_tree_filter');
  if(f && !('ontouchstart' in window)) f.focus();
}
window.toggleFolderTree=toggleFolderTree;

(function wireFolderTree(){
  const host=document.getElementById('folder_tree');
  if(host) host.addEventListener('click',e=>{
    const tw=e.target.closest('[data-ftoggle]');
    if(tw){
      e.stopPropagation();
      const p=tw.dataset.ftoggle;
      if(_folderOpen.has(p)) _folderOpen.delete(p); else _folderOpen.add(p);
      renderFolderTree();
      return;
    }
    const r=e.target.closest('[data-fpath]');
    if(r) setFolder(r.dataset.fpath);
  });
  const f=document.getElementById('folder_tree_filter');
  if(f){
    f.addEventListener('input',renderFolderTree);
    f.addEventListener('keydown',e=>{
      if(e.key==='Escape'){ e.preventDefault(); toggleFolderTree(false); }
      else if(e.key==='Enter'){
        e.preventDefault();
        const first=host && host.querySelector('[data-fpath]:not([data-fpath=""])');
        if(first) setFolder(first.dataset.fpath);
      }
    });
  }
  const rec=document.getElementById('folder_recursive');
  if(rec) rec.addEventListener('change',()=>{
    currentFolderRecursive=rec.checked;
    renderFolderCrumbs();
    if(currentFolder){ currentPage=0; loadGallery(); }
  });
  document.addEventListener('click',e=>{
    const pop=document.getElementById('folder_tree_pop');
    const picker=document.getElementById('folder_picker');
    if(pop && !pop.classList.contains('hidden') && !(picker && picker.contains(e.target))) toggleFolderTree(false);
  });
})();
renderFolderCrumbs();

// Multi-selection
// -- Gallery ----------------------------------------------------------------
let searchDebounce=null;
/** @brief List what the search box holds now. */
function runSearch(){
  clearTimeout(searchDebounce);
  currentSearch=document.getElementById('search_input').value.trim(); currentPage=0;
  loadGallery();
}
document.getElementById('search_input').addEventListener('input',()=>{
  clearTimeout(searchDebounce);
  searchDebounce=setTimeout(runSearch,300);
});
document.getElementById('search_input').addEventListener('keydown',e=>{
  if(e.key==='Enter' && !e.isComposing) runSearch();
});

// -- Quick-filter dropdown ----------------------------------------------------
/** @brief Chips shown when the search box is focused. Their labels/queries come from the
 *  configurable `search_quick_filters` setting, so home vs. work can surface
 *  different filters. Clicking a chip drops its query into the search box.
 */
function renderQuickFilters(){
  const list=document.getElementById('quick_filters_list');
  if(!list) return;
  const filters=(typeof quick_filters_cache!=='undefined' && quick_filters_cache) || [];
  list.innerHTML='';
  if(!filters.length){
    list.innerHTML=`<span class="text-xs text-gray-500 px-1 py-1">${_t('gallery.no_quick_filters')}</span>`;
    return;
  }
  filters.forEach(f=>{
    const b=document.createElement('button');
    b.type='button';
    b.className='text-xs bg-gray-700 hover:bg-blue-600 rounded px-2 py-1';
    b.textContent=f.label;
    b.title=f.query;
    b.onclick=()=>applyQuickFilter(f.query);
    list.appendChild(b);
  });
}

function showQuickFilters(){
  renderQuickFilters();
  document.getElementById('quick_filters_pop').classList.remove('hidden');
}

function hideQuickFilters(){
  const pop=document.getElementById('quick_filters_pop');
  if(pop) pop.classList.add('hidden');
  const dp=document.getElementById('date_picker_pop');
  if(dp) dp.classList.add('hidden');
}

function applyQuickFilter(query){
  const si=document.getElementById('search_input');
  si.value=query;
  hideQuickFilters();
  si.dispatchEvent(new Event('input',{bubbles:true}));
}

function toggleDatePicker(){
  document.getElementById('date_picker_pop').classList.toggle('hidden');
}

/** @brief Strip any existing date-family token from the search box, returning the rest. */
function _stripDateTokens(value){
  const keys=['date','datetime','dateoriginal','capture_date','capturedate','datedigitized','modified'];
  return value.split(/\s+/).filter(t=>{
    const k=t.split(':')[0].toLowerCase();
    return t && !keys.includes(k);
  });
}

function applyDateFilter(){
  const field=document.getElementById('date_field').value;
  const from=document.getElementById('date_from').value;
  const to=document.getElementById('date_to').value;
  const si=document.getElementById('search_input');
  let terms=_stripDateTokens(si.value);
  if(from && to){ terms.push(field+':'+from+'..'+to); }
  else if(from){ terms.push(field+':'+from); }
  else if(to){ terms.push(field+':<='+to); }
  si.value=terms.join(' ').trim();
  hideQuickFilters();
  si.dispatchEvent(new Event('input',{bubbles:true}));
}

function clearDateFilter(){
  const si=document.getElementById('search_input');
  document.getElementById('date_from').value='';
  document.getElementById('date_to').value='';
  si.value=_stripDateTokens(si.value).join(' ').trim();
  hideQuickFilters();
  si.dispatchEvent(new Event('input',{bubbles:true}));
}

/** @brief Open / close the toolbar's "more" menu (module toolbar buttons). */
function toggleGalleryMore(force){
  const pop=document.getElementById('gallery_more_pop'); if(!pop) return;
  const open=force!==undefined ? !!force : pop.classList.contains('hidden');
  pop.classList.toggle('hidden', !open);
  pop.classList.toggle('flex', open);
  document.getElementById('gallery_more_btn')?.classList.toggle('gview-on', open);
}
window.toggleGalleryMore=toggleGalleryMore;

// Close the dropdowns when clicking outside them. The "more" menu also closes
// after one of its buttons was used.
document.addEventListener('click',e=>{
  const pop=document.getElementById('quick_filters_pop');
  const si=document.getElementById('search_input');
  const tools=si && si.parentElement && si.parentElement.querySelector('[data-ext-area="search_tools"]');
  if(pop && !pop.classList.contains('hidden') &&
     !pop.contains(e.target) && e.target!==si && !(tools && tools.contains(e.target))){
    hideQuickFilters();
  }
  const more=document.getElementById('gallery_more_pop');
  const moreBtn=document.getElementById('gallery_more_btn');
  if(more && !more.classList.contains('hidden')){
    const inside=more.contains(e.target);
    if(!inside && e.target!==moreBtn && !(moreBtn && moreBtn.contains(e.target))) toggleGalleryMore(false);
    else if(inside && e.target.closest('button')) setTimeout(()=>toggleGalleryMore(false), 0);
  }
});

// -- Gallery views ----------------------------------------------------------
// The grid is one view of the gallery's result set; modules add others
// (timeline, ...) with registerGalleryView({id, label, title, feature, mount,
// refresh, unmount}):
//   mount(host, ctx)   build the view inside `host` (#gallery_view_host)
//   refresh(ctx)       the search / folder / listing scope changed (loadGallery)
//   unmount()          leaving the view; host is emptied by the core
// ctx = galleryQuery() -> {q, folder, recursive} plus the listing scope a module
// set (see registerGalleryScope). Tiles that carry class
// "gallery-item" + data-filename get the grid's selection/current-file styling
// from refreshSelectionUI; handleGalleryClick gives them ctrl/shift select.
// A view that sets galleryFiles to what it shows gets shift-range for free.
// A view with `source` (host.add_gallery_view: archive, favorites, trash) has no
// mount: the grid itself lists that route's files - same tiles, selection, bulk bar
// and pager - with the listing's own arguments.
window._galleryViews = window._galleryViews || {};
let galleryView = 'grid';
let _wantedGalleryView = new URLSearchParams(location.search).get('view') || 'grid';

// A module that owns a listing scope argument (host.register_listing_scope; module_panels.js
// does it for every declared "scope:<arg>" panel) registers it: registerGalleryScope({arg, value, missing}),
// value() -> the value now ('' = none), missing() -> what to tell a user who runs a
// button that needs it with none set. Every listing request and galleryQuery() carry
// {arg: value} while it is set; galleryScopeChanged(arg) after a change re-reads the
// strips and drawers that follow it (event cim:scope-changed).
window._galleryScopes = window._galleryScopes || {};
function registerGalleryScope(spec){
  if(spec && spec.arg) window._galleryScopes[spec.arg]=spec;
}
window.registerGalleryScope=registerGalleryScope;
/** @brief {arg: value} of every scope set now. */
function galleryScopeArgs(){
  const out={};
  for(const arg in window._galleryScopes){
    let v='';
    try{ v=window._galleryScopes[arg].value()||''; }catch(e){ console.error(e); }
    if(v) out[arg]=v;
  }
  return out;
}
window.galleryScopeArgs=galleryScopeArgs;
/** @brief Tell the page a scope changed (cim:scope-changed {arg, value}). */
function galleryScopeChanged(arg){
  document.dispatchEvent(new CustomEvent('cim:scope-changed', {detail: {arg, value: galleryScopeArgs()[arg]||''}}));
}
window.galleryScopeChanged=galleryScopeChanged;
function _setScopeParams(params){
  for(const [k, v] of Object.entries(galleryScopeArgs())) params.set(k, v);
}

function galleryQuery(){
  return {q: currentSearch, folder: currentFolder, ...galleryScopeArgs(), recursive: !!(currentFolder && currentFolderRecursive)};
}

function _renderGalleryViewSwitch(){
  const sw=document.getElementById('gallery_view_switch');
  const menu=document.getElementById('gallery_view_menu');
  if(!sw || !menu) return;
  for(const id in window._galleryViews){
    if(menu.querySelector(`[data-gview="${id}"]`)) continue;
    const v=window._galleryViews[id];
    const b=document.createElement('button');
    b.type='button'; b.dataset.gview=id; b.className='gview-item';
    b.title=v.title||v.label||id; b.textContent=v.label||id;
    if(v.feature) b.setAttribute('data-feature', v.feature);
    b.addEventListener('click',()=>setGalleryView(id));
    menu.appendChild(b);
  }
  sw.classList.toggle('hidden', Object.keys(window._galleryViews).length===0);
  menu.querySelectorAll('[data-gview]').forEach(b=>b.classList.toggle('gview-item-on', b.dataset.gview===galleryView));
  const cur=menu.querySelector(`[data-gview="${galleryView}"]`);
  const btn=document.getElementById('gallery_view_btn');
  if(btn && cur) btn.innerHTML=_esc(cur.textContent)+' &#9662;';
  if(window.applyFeatureVisibility) applyFeatureVisibility(sw);
}

/** @brief Open / close the view switcher's menu. */
function toggleGalleryViewMenu(force){
  const menu=document.getElementById('gallery_view_menu'); if(!menu) return;
  const open=force!==undefined ? !!force : menu.classList.contains('hidden');
  menu.classList.toggle('hidden', !open);
  menu.classList.toggle('flex', open);
  document.getElementById('gallery_view_btn')?.classList.toggle('gview-on', open);
}
window.toggleGalleryViewMenu=toggleGalleryViewMenu;
document.addEventListener('click',e=>{
  const menu=document.getElementById('gallery_view_menu');
  const btn=document.getElementById('gallery_view_btn');
  if(!menu || menu.classList.contains('hidden')) return;
  if(menu.contains(e.target)){ setTimeout(()=>toggleGalleryViewMenu(false),0); return; }
  if(!(btn && btn.contains(e.target))) toggleGalleryViewMenu(false);
});

/** @brief A view whose files the grid lists from a module's route (spec.source). */
function _listingView(id){ return id==='grid' || !!(window._galleryViews[id]||{}).source; }

/** @brief Buttons declared for some gallery views only (add_button views=). */
function applyGalleryViewButtons(){
  document.querySelectorAll('[data-gviews]').forEach(el=>
    el.classList.toggle('hidden', !el.dataset.gviews.split(' ').includes(galleryView)));
}
window.applyGalleryViewButtons=applyGalleryViewButtons;

function registerGalleryView(spec){
  if(!spec || !spec.id || spec.id==='grid') return;
  window._galleryViews[spec.id]=spec;
  _renderGalleryViewSwitch();
  if(_wantedGalleryView===spec.id && galleryView!==spec.id) setGalleryView(spec.id);
}
window.registerGalleryView=registerGalleryView;

function setGalleryView(id){
  if(id!=='grid' && !window._galleryViews[id]) id='grid';
  _wantedGalleryView=id;
  if(id===galleryView){ _renderGalleryViewSwitch(); return; }
  const host=document.getElementById('gallery_view_host');
  const prev=window._galleryViews[galleryView];
  if(prev && prev.unmount){ try{ prev.unmount(); }catch(e){ console.error(e); } }
  if(host) host.innerHTML='';
  galleryView=id;
  const grid=_listingView(id);
  ['gallery_pager_bar','gallery_scroll','dropzone'].forEach(eid=>
    document.getElementById(eid)?.classList.toggle('view-hidden', !grid));
  host?.classList.toggle('hidden', grid);
  _renderGalleryViewSwitch();
  applyGalleryViewButtons();
  document.dispatchEvent(new CustomEvent('cim:gallery-view', {detail: id}));
  if(typeof selectedFiles!=='undefined' && selectedFiles.clear){ selectedFiles.clear(); if(typeof refreshSelectionUI==='function') refreshSelectionUI(); }
  if(grid){ currentPage=0; loadGallery(); return; }
  syncUrl();
  const v=window._galleryViews[id];
  try{ v.mount(host, galleryQuery()); }catch(e){ console.error(id+' mount', e); }
}
window.setGalleryView=setGalleryView;

function syncUrl(){
  const p=new URLSearchParams();
  if(currentPage) p.set('page',currentPage);
  if(typeof galleryView!=='undefined' && galleryView!=='grid') p.set('view',galleryView);
  if(currentSearch) p.set('q',currentSearch);
  if(currentFolder) p.set('folder',currentFolder);
  if(currentFolder && currentFolderRecursive) p.set('recursive','1');
  // Preserve ?tab= - this rebuild used to drop it, so a refresh always came
  // back to Gallery no matter which tab set it (panes.js:_syncPaneUrl).
  // A ?tab= module tab still loading (init.js _pendingPane) counts as the active one.
  const pane=window._pendingPane || (typeof currentPane!=='undefined' ? currentPane : '');
  if(pane && pane!=='gallery') p.set('tab',pane);
  const qs=p.toString();
  history.replaceState(history.state||null,'',qs?('?'+qs):location.pathname);
}

/** @brief List the current search, folder and page. The newest call wins: an earlier one
 *  still on its way is cancelled. */
async function loadGallery(){
  latestDrop('gallery');
  syncUrl();
  renderFolderCrumbs();
  if(!_listingView(galleryView)){
    // A module view owns the result set: hand it the new scope instead.
    const v=window._galleryViews[galleryView];
    if(v && v.refresh){ try{ v.refresh(galleryQuery()); }catch(e){ console.error(e); } }
    return;
  }
  const listUrl=galleryView==='grid' ? '/api/list' : window._galleryViews[galleryView].source;
  const params=new URLSearchParams({page:currentPage,q:currentSearch,folder:currentFolder});
  if(currentFolder && currentFolderRecursive) params.set('recursive','1');
  // a module's listing scope: the server ANDs it with the search and folder terms, so
  // searching within the scope works
  _setScopeParams(params);
  // A new search: remember the open file so we can tell whether it survived.
  const searchChanged=(currentSearch!==_lastListedSearch);
  const search=currentSearch;
  const prevFile=window.currentFile||'';
  if(searchChanged && prevFile) params.set('contains', prevFile);
  const grid=document.getElementById('gallery_grid');
  if(searchChanged) grid.setAttribute('aria-busy','true');
  const req=latestJson('gallery', listUrl+'?'+params), seq=latestSeq('gallery');
  const data=await req;
  if(data===undefined || seq!==latestSeq('gallery')) return;
  grid.removeAttribute('aria-busy');
  if(listUrl!==(galleryView==='grid' ? '/api/list' : (window._galleryViews[galleryView]||{}).source)) return;  // switched meanwhile
  if(data===null){
    if(typeof showToast==='function') showToast(_t('gallery.search_failed'));
    return;
  }
  _lastListedSearch=search;
  if(data.success===false){
    // Semantic search (sem:/~ prefix) can fail with a helpful message; show it
    // and clear the grid rather than silently rendering nothing.
    if(typeof showToast==='function') showToast(data.error||_t('gallery.search_failed'));
    totalFiles=0; renderGallery([]); updatePager();
    return;
  }
  totalFiles=data.total;
  _listSig=_sigOf(data);
  renderGallery(data.files);
  _gridIsListing=true;      // renderGallery alone (similar, clusters...) clears it
  updatePager();
  if(galleryView!=='grid') document.dispatchEvent(new CustomEvent('cim:gallery-listed', {detail: galleryView}));
  if(searchChanged) _autoSelectAfterSearch(prevFile, data);
}

let _gridIsListing=false, _listSig='', _libTimer=null, _libLast=0, _libPending=false;
const LIB_REFRESH_GAP=5000;
function _sigOf(data){ return JSON.stringify([data.total, data.files]); }
function onLibraryChanged(){
  if(document.hidden){ _libPending=true; return; }
  clearTimeout(_libTimer);
  _libTimer=setTimeout(_libCatchUp, Math.max(0, LIB_REFRESH_GAP-(Date.now()-_libLast)));
}
window.onLibraryChanged=onLibraryChanged;
document.addEventListener('visibilitychange', ()=>{
  if(!document.hidden && _libPending){ _libPending=false; onLibraryChanged(); }
});
let _pointerDown=false;
document.addEventListener('pointerdown', ()=>{ _pointerDown=true; }, true);
document.addEventListener('pointerup', ()=>{ _pointerDown=false; }, true);
async function _libCatchUp(){
  if(_pointerDown){ _libTimer=setTimeout(_libCatchUp, 1000); return; }  // mid-click/drag: soon
  _libLast=Date.now();
  if(typeof loadFolders==='function') loadFolders();
  if(!_listingView(galleryView) || !_gridIsListing) return;
  if(latestBusy('gallery')){ _libTimer=setTimeout(_libCatchUp, 1000); return; }
  const seq=latestSeq('gallery');
  const listUrl=galleryView==='grid' ? '/api/list' : window._galleryViews[galleryView].source;
  const params=new URLSearchParams({page:currentPage,q:currentSearch,folder:currentFolder});
  if(currentFolder && currentFolderRecursive) params.set('recursive','1');
  _setScopeParams(params);
  let data;
  try{ data=await fetch(listUrl+'?'+params).then(r=>r.json()); }catch(e){ return; }
  if(!data || data.success===false || !_gridIsListing || seq!==latestSeq('gallery')) return;
  const sig=_sigOf(data);
  if(sig===_listSig) return;                 // the change was elsewhere
  _listSig=sig;
  const sc=document.getElementById('gallery_scroll'), top=sc?sc.scrollTop:0;
  totalFiles=data.total;
  renderGallery(data.files);
  _gridIsListing=true;
  updatePager();
  if(sc) sc.scrollTop=top;
}

/** @brief After a search: keep the open image if the results still include it,
 *  otherwise open the first result. A changed folder or page alone never moves
 *  the selection - only a new search does. */
let _lastListedSearch=(typeof currentSearch!=='undefined')?currentSearch:'';
function _autoSelectAfterSearch(prevFile, data){
  if(prevFile && data.contains) return;            // still in the results: leave it selected
  const first=(galleryFiles||[])[0];
  if(!first || first.filename===prevFile) return;
  if(typeof selectedFiles!=='undefined' && selectedFiles.size){ selectedFiles.clear(); refreshSelectionUI(); }
  selectFile(first.filename);
}

/** @brief Render a fixed result set (cluster members / similar / outliers) in the grid. */
function renderGallery(files){
  latestDrop('gallery');
  document.getElementById('gallery_grid').removeAttribute('aria-busy');
  _gridIsListing=false;     // loadGallery sets it again after a regular listing
  window._tileActs=[];      // the tiles' own buttons (_tileCaption), redrawn below
  // Books and comics are not part of the image multi-select / bulk-op set:
  // "confirm all boxes" or "run pose" over an epub is meaningless, and letting
  // them into galleryFiles would put them in range of every bulk action.
  galleryFiles = files.filter(x=>x.kind!=='comic' && x.kind!=='book' && x.kind!=='audio');
  const grid=document.getElementById('gallery_grid');
  grid.querySelectorAll('.gallery-item').forEach(el=>io.unobserve(el));
  grid.innerHTML='';
  files.forEach(item=>{
    if(item.kind==='comic'){
      const div=document.createElement('div');
      div.className='gallery-item';
      div.dataset.kind='comic';
      div.dataset.folder=item.folder;
      div.dataset.filename=item.folder;   // what currentFile holds while the comic is open
      const cover=item.cover;
      if(cover) div.dataset.src=`/api/thumb/${encodeURIComponent(cover)}${window.CIM_THUMB_V?'?v='+window.CIM_THUMB_V:''}`;
      div.addEventListener('click',()=>{ if(window.openComic) openComic(item.folder); });
      div.style.aspectRatio=(item.width&&item.height)?`${item.width}/${item.height}`:'2/3';
      div.innerHTML=`<div class="skeleton"></div>
        ${cover?'<img alt="">':'<div class="absolute inset-0 flex items-center justify-center text-4xl">📚</div>'}
        <span class="comic-badge">📚 ${item.page_count}</span>
        <span class="label">${_esc(item.title)}</span>`;
      grid.appendChild(div);
      if(cover) io.observe(div);
      return;
    }
    if(item.kind==='audio'){
      // A track (music module): plays in the centre-pane player, like a book
      // opens in the reader. The module draws its own tile.
      if(typeof window.musicGalleryTile==='function') grid.appendChild(window.musicGalleryTile(item));
      return;
    }
    if(item.kind==='book'){
      // A book tile in the folder browser. Clicking it opens the reader in the
      // centre pane rather than loading it into the image editor - that's the
      // whole point of the media-mode swap.
      const div=document.createElement('div');
      div.className='gallery-item';
      div.dataset.kind='book';
      div.dataset.filename=item.rel_path;
      // the cover and the reader come from the module that listed the book
      if(item.cover_url) div.dataset.src=item.cover_url;
      div.addEventListener('click',()=>{ if(typeof window.openBook==='function') window.openBook(item.rel_path); });
      div.style.aspectRatio='2/3';
      const icon=item.book_kind==='comic'?'📚':'📖';
      div.innerHTML=`<div class="skeleton"></div>
        ${item.cover_url?'<img alt="">':`<div class="absolute inset-0 flex items-center justify-center text-4xl">${icon}</div>`}
        <span class="comic-badge">${icon} ${(item.fmt||'').toUpperCase()}</span>
        <span class="label">${_esc(item.title)}</span>`;
      grid.appendChild(div);
      if(item.cover_url) io.observe(div);
      return;
    }
    const div=_imageTile(item);
    grid.appendChild(div);
    if(div.dataset.src) io.observe(div);
  });
  refreshSelectionUI();
}

/** @brief An image / video tile from its listing row: the thumbnail, label, caption,
 *  selection mark and every module's tile hooks (badges). refreshTiles draws it again. */
function _imageTile(item){
  const f=item.filename;
  const sid=f.replace(/[^a-zA-Z0-9]/g,'_');
  const div=document.createElement('div');
  div.className='gallery-item';
  div.id=`t_${sid}`;
  div.dataset.filename=f;
  div.dataset.kind=isVideoFile(f)?'video':'image';
  // a module's entry may bring its own thumbnail route; a kind declared opens "select"
  // (host.add_entry_kind: nothing to open, a packed archive entry) only selects
  const ek=item.kind && ((window.CIM_MODULE_UI||{}).entry_kinds||[]).find(k=>k.kind===item.kind);
  if(!isSoundFile(f) || item.thumb_url) div.dataset.src=(typeof item.thumb_url==='string' && item.thumb_url.startsWith('/api/')) ? item.thumb_url
    : `/api/thumb/${encodeURIComponent(f)}${window.CIM_THUMB_V?'?v='+window.CIM_THUMB_V:''}`;
  if(ek && ek.opens==='select') div.addEventListener('click', e => {
    if(e.target.closest('[data-tile-act]')) return;
    if(e.ctrlKey || e.metaKey || (e.shiftKey && lastClickedFile)) return handleGalleryClick(e, f);
    // plain click: this one alone (again: none), as the trash's own grid did
    const only=selectedFiles.size===1 && selectedFiles.has(f);
    selectedFiles.clear(); if(!only) selectedFiles.add(f);
    lastClickedFile=f; refreshSelectionUI();
  });
  else div.addEventListener('click', e => { if(!e.target.closest('[data-tile-act]')) handleGalleryClick(e, f); });
  div.style.aspectRatio=(item.width&&item.height)?`${item.width}/${item.height}`:'1/1';
  if(item.hint) div.title=item.hint;      // a module entry's tooltip (a trash item's path)
  div.innerHTML=`${div.dataset.src?'<div class="skeleton"></div>':''}
    <img alt="">
    ${isVideoFile(f)?'<span class="absolute inset-0 flex items-center justify-center text-4xl text-white/80 pointer-events-none drop-shadow-lg">▶</span>':isSoundFile(f)?'<span class="absolute inset-0 flex items-center justify-center text-4xl text-white/80 pointer-events-none drop-shadow-lg">♪</span>':''}
    <span class="label">${_esc(item.title||f.split('/').pop())}</span>
    ${_tileCaption(item)}
    <span class="sel-check hidden absolute top-1 left-1 w-4 h-4 rounded-full bg-blue-500 border-2 border-white flex items-center justify-center text-[8px] font-bold text-white">✓</span>`;
  div.querySelectorAll('[data-tile-act]').forEach(btn=>btn.addEventListener('click', ev=>{ ev.stopPropagation(); tileAction(btn); }));
  if(typeof runGalleryTileHooks==='function') runGalleryTileHooks(div, item);
  return div;
}

/** @brief Draw some tiles again with changed row fields ({filename: {field: value}}): a
 *  reply's `tiles` (a rating set, a flag cleared) shows on its tile without listing
 *  again. A file the grid does not show is skipped. */
function refreshTiles(changes){
  const grid=document.getElementById('gallery_grid');
  for(const [fn, fields] of Object.entries(changes||{})){
    const item=(galleryFiles||[]).find(x=>x.filename===fn);
    const old=document.getElementById('t_'+fn.replace(/[^a-zA-Z0-9]/g,'_'));
    if(!item || !old || !grid || !grid.contains(old)) continue;
    Object.assign(item, fields||{});
    const div=_imageTile(item);
    io.unobserve(old);
    old.replaceWith(div);
    if(div.dataset.src) io.observe(div);
  }
  refreshSelectionUI();
}
window.refreshTiles=refreshTiles;

function updatePager(){
  const pages=Math.max(1,Math.ceil(totalFiles/PAGE));
  document.getElementById('page_info').innerText=_t('gallery.page_of',{page:currentPage+1,pages});
  document.getElementById('file_count').innerText=_tn('gallery.files',totalFiles);
  const start=currentPage*PAGE+1, end=Math.min((currentPage+1)*PAGE,totalFiles);
  document.getElementById('showing_info').innerText=_t('gallery.showing',{start,end});
  document.getElementById('btn_prev').disabled=currentPage===0;
  document.getElementById('btn_next').disabled=(currentPage+1)>=pages;
}

function changePage(dir){
  const pages=Math.ceil(totalFiles/PAGE);
  currentPage=Math.max(0,Math.min(pages-1,currentPage+dir));
  document.getElementById('gallery_scroll').scrollTop=0;
  loadGallery();
}

// -- Viewer navigation (window.CIMNav) ----------------------------------------
// prev / next / first / last over the gallery's current order (galleryFiles).
// At a page edge of the grid the neighbouring page is loaded and navigation
// continues on it; a module view (timeline, ...) navigates what it shows.
// Modules (slideshow, ...) reuse it: CIMNav.next(), CIMNav.prev(), ...
window.CIMNav=(function(){
  let busy=false;
  const swipeBlockers=[];
  const list=()=>Array.isArray(galleryFiles)?galleryFiles:[];
  const idx=()=>list().findIndex(x=>x.filename===window.currentFile);
  const paged=()=>typeof galleryView==='undefined' || galleryView==='grid';
  const pages=()=>Math.max(1,Math.ceil((totalFiles||0)/PAGE));

  /** @brief Open one file the way a plain tile click does, and keep its tile in view. */
  function open(f){
    if(!f) return false;
    if(selectedFiles.size){ selectedFiles.clear(); refreshSelectionUI(); }
    lastClickedFile=openedFile=f;
    window.selectFile(f);
    const t=[...document.querySelectorAll('.gallery-item')].find(el=>el.dataset.filename===f);
    if(t && typeof t.scrollIntoView==='function') t.scrollIntoView({block:'nearest'});
    return true;
  }
  /** @brief Load grid page p, then open its first or last file. */
  async function toPage(p, pick){
    if(!paged() || p<0 || p>=pages()) return false;
    busy=true;
    try{
      currentPage=p;
      const sc=document.getElementById('gallery_scroll'); if(sc) sc.scrollTop=0;
      await loadGallery();
      const l=list();
      return l.length ? open(pick==='last' ? l[l.length-1].filename : l[0].filename) : false;
    }finally{ busy=false; }
  }
  /** @brief Move by dir (+1 / -1); crosses a page edge in the grid. @return a promise of whether it moved. */
  async function step(dir){
    if(busy) return false;
    const l=list(), i=idx();
    if(i<0) return l.length ? open((dir>0 ? l[0] : l[l.length-1]).filename) : false;
    const j=i+dir;
    if(j>=0 && j<l.length) return open(l[j].filename);
    return toPage(currentPage+(dir>0?1:-1), dir>0?'first':'last');
  }
  async function first(){
    if(busy) return false;
    if(paged() && currentPage!==0) return toPage(0,'first');
    const l=list(); return l.length ? open(l[0].filename) : false;
  }
  async function last(){
    if(busy) return false;
    if(paged() && currentPage!==pages()-1) return toPage(pages()-1,'last');
    const l=list(); return l.length ? open(l[l.length-1].filename) : false;
  }
  /** @brief Is there a file before / after the current one (on this page or another)? */
  function hasPrev(){ const i=idx(); return i>0 || (i===0 && paged() && currentPage>0); }
  function hasNext(){
    const l=list(), i=idx();
    return (i>=0 && i<l.length-1) || (i===l.length-1 && i>=0 && paged() && currentPage<pages()-1);
  }
  /** @brief Is a modal (popout, settings, a module dialog) showing? Keys then belong to it. */
  function modalOpen(){
    const els=document.querySelectorAll('[id$="_modal"]:not(.hidden), [role="dialog"]:not(.hidden), .fixed.inset-0:not(.hidden)');
    return [...els].some(el=>el.style.display!=='none' && !el.closest('.hidden') && !el.classList.contains('cim-feature-hidden'));
  }
  /** @brief Swipe direction for a gesture: +1 next (finger moved left), -1 prev, 0 none.
   *  It counts when it is longer than 50 px and mostly horizontal.
   */
  function swipeDir(dx, dy){
    if(Math.abs(dx)<=50 || Math.abs(dx)<2*Math.abs(dy)) return 0;
    return dx<0 ? 1 : -1;
  }
  /** @brief Add fn() -> true while a swipe must not navigate (a box / crop tool is active). */
  function addSwipeBlocker(fn){ if(typeof fn==='function') swipeBlockers.push(fn); }
  function swipeBlocked(){
    if(typeof drawing!=='undefined' && drawing) return true;
    if(window.visualViewport && window.visualViewport.scale>1.01) return true;   // page pinch-zoomed
    return swipeBlockers.some(fn=>{ try{ return !!fn(); }catch(e){ return false; } });
  }
  /** @brief Make el navigate on a touch swipe (pointer events).
   *  @param opts.canSwipe  fn() -> false to ignore a gesture (zoomed in, ...).
   *  @param opts.onSwipe   fn(dir) instead of step(dir).
   */
  function attachSwipe(el, opts){
    if(!el || el.__cimSwipe) return;
    el.__cimSwipe=true;
    opts=opts||{};
    el.style.touchAction='pan-y pinch-zoom';
    let g=null;
    el.addEventListener('pointerdown',e=>{
      if(e.pointerType!=='touch') return;
      g = (!e.isPrimary || g) ? null : {id:e.pointerId, x:e.clientX, y:e.clientY};
    });
    el.addEventListener('pointerup',e=>{
      if(!g || e.pointerId!==g.id) return;
      const dir=swipeDir(e.clientX-g.x, e.clientY-g.y); g=null;
      if(!dir || swipeBlocked() || (opts.canSwipe && !opts.canSwipe())) return;
      if(opts.onSwipe) opts.onSwipe(dir); else step(dir);
    });
    el.addEventListener('pointercancel',()=>{ g=null; });
  }
  return {next:()=>step(1), prev:()=>step(-1), first, last, step, hasPrev, hasNext,
          modalOpen, swipeDir, attachSwipe, addSwipeBlocker, swipeBlocked,
          get busy(){ return busy; }};
})();
if(typeof attachViewerSwipe==='function') attachViewerSwipe();

// -- Selection --------------------------------------------------------------
/** @brief A module entry's own lines and buttons on its tile (a trash item's name, date
 *  and size with Restore / Delete forever): `caption` [text], `actions` [row action
 *  {label, url, body, confirm, variant}] - a button posts and the listing reloads. */
function _tileCaption(item){
  const lines=Array.isArray(item.caption)?item.caption:[], acts=Array.isArray(item.actions)?item.actions:[];
  if(!lines.length && !acts.length) return '';
  window._tileActs=window._tileActs||[];
  const btns=acts.map(a=>{ window._tileActs.push(a);
    return `<button type="button" data-tile-act="${window._tileActs.length-1}"
      class="px-1.5 py-0.5 rounded text-[10px] ${a.variant==='danger'?'bg-red-700 hover:bg-red-600':a.variant==='ok'?'bg-green-700 hover:bg-green-600':'bg-gray-700 hover:bg-gray-600'} text-white">${_esc(a.label)}</button>`; }).join('');
  return `<div class="absolute inset-x-0 bottom-0 bg-gray-900/85 px-1.5 py-1 text-[10px] leading-tight text-gray-300 pointer-events-none">`
    + lines.map((l,i)=>`<div class="truncate ${i?'text-gray-500':''}">${_esc(l)}</div>`).join('')
    + (btns?`<div class="flex gap-1 mt-0.5 pointer-events-auto">${btns}</div>`:'')+`</div>`;
}
/** @brief Run a tile action button (confirming first when it asks), then reload. */
async function tileAction(el){
  const a=(window._tileActs||[])[+el.dataset.tileAct]; if(!a || !a.url) return;
  if(a.confirm && !confirm(a.confirm)) return;
  el.disabled=true;
  let d=null;
  try{ d=await fetch(a.url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(a.body||{})}).then(r=>r.json()); }
  catch(e){ d={success:false,error:String(e)}; }
  el.disabled=false;
  if(typeof showToast==='function') showToast(d.success===false ? (d.error||_t('errors.request_failed')) : (d.message||''));
  if(d.success!==false) loadGallery();
}
window.tileAction=tileAction;

function handleGalleryClick(e, f){
  if(e.ctrlKey || e.metaKey){
    // Ctrl/Cmd: toggle this file in the selection set
    if(!selectedFiles.size && openedFile && openedFile!==f && openedFile===window.currentFile
       && [...document.querySelectorAll('.gallery-item')].some(t=>t.dataset.filename===openedFile)) selectedFiles.add(openedFile);
    openedFile = null;
    toggleSelect(f);
    lastClickedFile = f;
  } else if(e.shiftKey && lastClickedFile){
    // Shift: select range from lastClicked to this
    const idx1 = galleryFiles.findIndex(x=>x.filename===lastClickedFile);
    const idx2 = galleryFiles.findIndex(x=>x.filename===f);
    if(idx1>=0 && idx2>=0){
      const lo=Math.min(idx1,idx2), hi=Math.max(idx1,idx2);
      galleryFiles.slice(lo, hi+1).forEach(x => selectedFiles.add(x.filename));
    }
    refreshSelectionUI();
  } else {
    // Plain click: open in editor (but also track as last clicked)
    selectedFiles.clear();
    lastClickedFile = openedFile = f;
    selectFile(f);
    return;
  }
}

function toggleSelect(f){
  if(selectedFiles.has(f)) selectedFiles.delete(f);
  else selectedFiles.add(f);
  refreshSelectionUI();
}

function clearSelection(){
  selectedFiles.clear();
  refreshSelectionUI();
}

/** @brief Open / close (or flip, with no argument) the bulk bar's "More" popover. */
function toggleBulkMore(open){
  const p=document.getElementById('bulk_more'), b=document.getElementById('bulk_more_btn');
  if(!p) return;
  const on = (open===undefined) ? p.classList.contains('hidden') : !!open;
  p.classList.toggle('hidden', !on);
  if(b) b.setAttribute('aria-expanded', on ? 'true' : 'false');
}
// a click outside the popover (and not on its button) closes it; so does Escape
document.addEventListener('click', e=>{
  const p=document.getElementById('bulk_more');
  if(!p || p.classList.contains('hidden')) return;
  if(e.target.closest('#bulk_more_btn')) return;
  // inside: a button ran its action, so close; inputs / selects keep it open
  if(p.contains(e.target) && !e.target.closest('button')) return;
  toggleBulkMore(false);
});
document.addEventListener('keydown', e=>{ if(e.key==='Escape') toggleBulkMore(false); });

// -- The editor's top follows the open file -----------------------------------------
// selectFile fills the top (description, tags, albums, quality) for the file it opens.
// A media mode that opens its own item without it (a track, a book, a comic page) sets
// window.currentFile and calls refreshSelectionUI; the top follows here. While a mode
// shows nothing of its own yet (Music with nothing playing, a person), the file left
// over from the gallery is not what the centre shows: the top says no file is open.
let _topFile;             // the file the top shows (null: none)
let _topSeq=0;
let _viewerFile=null;     // the file selectFile last put in the image viewer
/** @brief The file the top should show: the open file, unless another media mode has the
 *  centre and that file is still the image viewer's (the mode opened nothing yet). A mode
 *  that shows the viewer's own file (registerMediaMode keepsFile) keeps it. */
function editorTopTarget(){
  const fn=window.currentFile||null;
  const mode=(typeof mediaMode!=='undefined')?mediaMode:'image';
  if(mode!=='image' && fn===_viewerFile && !(window._mediaModes[mode]||{}).keepsFile) return null;
  return fn;
}
/** @brief Bring the top in line with editorTopTarget() (no-op when it already is). */
function syncEditorTop(){
  const fn=editorTopTarget();
  if(fn===(_topFile===undefined?null:_topFile)) return;
  // a file in the image viewer is selectFile's to load (it fills the boxes too)
  const mode=(typeof mediaMode!=='undefined')?mediaMode:'image';
  if(mode==='image' && fn) return;
  loadEditorTop(fn);
}
window.syncEditorTop=syncEditorTop;
/** @brief Fill the top for `fn` (its description, the modules' fields through the
 *  file-meta hooks; its boxes and flag too), or show it empty for null. */
async function loadEditorTop(fn){
  _topFile=fn;
  if(!fn){ leaveEditorFile(); setEditorLoading(false); setEditorEnabled(false); return false; }
  clearEditorSubject();
  return loadEditorFields(fn);
}
/** @brief Do the editor's fields hold the open file? False while they load: an edit made
 *  then would belong to neither file. */
function editorReady(){ return !!window.currentFile && currentRegionsFile===window.currentFile; }
/** @brief The fields stop belonging to a file: a waiting edit is saved to the file it was
 *  made on, and a box still being named is dropped. */
function leaveEditorFile(){
  flushAutosave();
  _topSeq++;
  currentRegionsFile=null;
  if(vtTagging || pendingBox || editingBoxIdx!==null) cancelRegion();
}
/** @brief Lock the fields while a file's metadata loads. */
function setEditorLoading(on){
  for(const id of ['editor_panel','editor_tools']) document.getElementById(id)?.classList.toggle('editor-loading',on);
  const ta=document.getElementById('meta_desc');
  if(ta) ta.disabled=on;
}
/** @brief Load a file's description, boxes and flag into the editor's fields. Overtaken by
 *  another file, or failing, it leaves nothing that could be saved to this one.
 *  @return true when the fields hold the file. */
async function loadEditorFields(fn){
  leaveEditorFile();
  const seq=_topSeq;
  setEditorLoading(true);
  let d=null;
  try{
    if(_metaSaves.has(fn)) await _metaSaves.get(fn);
    if(seq!==_topSeq) return false;
    d=await fetch('/api/metadata',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action:'read',filename:fn})}).then(r=>r.json());
  }catch(e){ d=null; }
  if(seq!==_topSeq) return false;
  setEditorLoading(false);
  if(window.currentFile!==fn) return false;
  const ok=!!(d && d.success);
  setEditorEnabled(ok, _t('viewer.details_failed', {name: fn.split('/').pop(), error: (d && d.error) || _t('errors.network_error')}));
  const m=ok ? d.metadata : {};
  if(ok) currentRegionsFile=fn;
  document.getElementById('meta_desc').value=m.description||'';
  currentRegions=m.regions||[];
  currentRegionsSaved=JSON.stringify(currentRegions);
  currentFlag=m.flag||null;
  activeRegionIdx=-1; selectedRegionIdx=-1;
  if(typeof closeRegionEditor==='function') closeRegionEditor();
  if(ok) runFileMetaHooks(m, fn);
  if(typeof renderRegionsList==='function') renderRegionsList();
  if(typeof renderFlagBanner==='function') renderFlagBanner();
  return ok;
}

// -- The editor's top for something that is no file ------------------------------------
let _subject=null;        // what the top shows in place of a file (showEditorSubject's argument)
/** @brief Show something that is no file in the editor's top, in place of the open file's
 *  fields, until a file opens, the centre changes mode, or clearEditorSubject. The core
 *  knows nothing of what it is: it draws the title and the fields a module hands it, and
 *  hands back what was typed (when a field is left, or when something else opens).
 *  @param s  {owner: the module's id, kind: a word for what it is, title,
 *            fields: [{key, label, value (text), rows (a text area of that many lines;
 *                      none: one line), save(text) (a promise of whether it was kept;
 *                      none: read-only)}],
 *            gate: the permission needed at write to edit,
 *            pane: the left tab it belongs to, when leaving that tab ends it}. */
function showEditorSubject(s){
  const box=document.getElementById('editor_subject'); if(!box || !s) return;
  clearEditorSubject();
  _subject=s;
  const el=document.createElement('div');
  el.className='flex flex-col gap-2';
  if(s.gate) el.dataset.writeGate=s.gate;
  const cls='w-full p-2 bg-gray-700 rounded border border-gray-600 text-sm text-white';
  el.innerHTML=`<div><div class="text-[10px] text-gray-500 uppercase" data-subject="kind">${_esc(s.kind||'')}</div>
      <div class="text-sm font-bold text-gray-200 break-words" data-subject="title">${_esc(s.title||'')}</div></div>`;
  const inputs=(s.fields||[]).map(f=>{
    const row=document.createElement('label');
    row.innerHTML=`<span class="text-[10px] font-bold text-gray-400 uppercase tracking-wider">${_esc(f.label||'')}</span>`
      +(f.rows ? `<textarea rows="${+f.rows}" class="${cls} resize-y"></textarea>` : `<input class="${cls}">`);
    const input=row.lastElementChild;
    input.dataset.subjectField=f.key;
    input.value=f.value||''; input.readOnly=!f.save;
    el.appendChild(row);
    return {f, input, was:input.value};
  });
  const save=async x=>{
    if(!x.f.save || x.input.value===x.was) return;
    const before=x.was; x.was=x.input.value;
    let ok=false;
    try{ ok=await x.f.save(x.was); }catch(e){ ok=false; }
    if(!ok) x.was=before;                      // still unsaved: leaving the field tries again
    if(typeof showToast==='function') showToast(_t(ok?'common.saved':'errors.save_failed'));
  };
  s.flush=()=>inputs.forEach(save);
  el.addEventListener('change',s.flush);
  box.replaceChildren(el);
  document.getElementById('editor_panel').classList.add('editor-subject');
  if(window.CIMFeatures) window.CIMFeatures.apply(el);
}
/** @brief Give the top back to the open file (an unsaved edit is saved first).
 *  @param owner  only when this module's subject shows (default: whoever's). */
function clearEditorSubject(owner){
  if(!_subject || (owner && _subject.owner!==owner)) return;
  const s=_subject; _subject=null;
  if(s.flush) s.flush();
  document.getElementById('editor_panel')?.classList.remove('editor-subject');
  document.getElementById('editor_subject')?.replaceChildren();
}
/** @brief The left tab changed: a subject that belongs to another tab goes with it. */
function leaveEditorSubjectPane(pane){ if(_subject && _subject.pane && _subject.pane!==pane) clearEditorSubject(); }
window.showEditorSubject=showEditorSubject;
window.clearEditorSubject=clearEditorSubject;
window.leaveEditorSubjectPane=leaveEditorSubjectPane;

function refreshSelectionUI(){
  syncEditorTop();
  // Update item borders
  document.querySelectorAll('.gallery-item').forEach(el=>{
    const f=el.dataset.filename;
    const chk=el.querySelector('.sel-check');
    if(selectedFiles.has(f)){
      el.classList.add('multi-selected');
      chk?.classList.remove('hidden');
    } else {
      el.classList.remove('multi-selected');
      chk?.classList.add('hidden');
    }
    // Keep single-select highlight: whatever the centre is showing (image, book,
    // comic - a comic tile also rings while one of its pages is in the editor)
    const cf=window.currentFile||'';
    const isCur=f===cf || (el.dataset.kind==='comic' && cf.startsWith(f+'/'));
    if(isCur && selectedFiles.size===0)
      el.classList.add('selected-item');
    else
      el.classList.remove('selected-item');
  });
  // Bulk bar
  const bar=document.getElementById('bulk_bar');
  const cnt=document.getElementById('bulk_count');
  if(selectedFiles.size>0){
    bar.classList.remove('hidden');
    cnt.innerText=_t('gallery.selected',{n:selectedFiles.size});
  } else {
    bar.classList.add('hidden');
    toggleBulkMore(false);
  }
  const sa=document.getElementById('btn_select_all');
  if(sa){
    sa.classList.toggle('hidden', !(totalFiles>0 && selectedFiles.size<totalFiles));
    sa.innerText=_t('gallery.select_all_n',{n:totalFiles});
  }
}

/** @brief Select every image matching the current search/folder/scope, across all
 *  pages, so any bulk button (core or module) runs over the whole result set.
 */
async function selectAllMatching(){
  const params=new URLSearchParams({q:currentSearch,folder:currentFolder});
  if(currentFolder && currentFolderRecursive) params.set('recursive','1');
  _setScopeParams(params);
  // a module's gallery view (archive, trash...) lists every file of its own with all=1
  const src=galleryView!=='grid' && (window._galleryViews[galleryView]||{}).source;
  if(src) params.set('all','1');
  const seq=latestSeq('gallery');
  const d=await fetch((src||'/api/list_all')+'?'+params).then(r=>r.json());
  if(seq!==latestSeq('gallery')) return;
  if(!d.success){ showToast(d.error||_t('gallery.select_all_failed')); return; }
  d.filenames.forEach(f=>selectedFiles.add(f));
  refreshSelectionUI();
  showToast(_tn('gallery.selected_all',selectedFiles.size));
}

// -- File select (single) ---------------------------------------------------
/** @brief opts.keepCentre: load the file into the editor/controls without swapping the
 *  centre back to the image viewer - a comic page shown by the comic reader.
 */
async function selectFile(fn, opts){
  opts = opts || {};
  // A book is not an image. Everything below this line assumes a decodable
  // pixel surface - it reads /api/metadata (which decodes the file), pokes the
  // canvas, and enables the YOLO controls. Handing it an epub produces a broken
  // editor and a 500 in the log, so route to the reader and stop here.
  if(typeof isBookFile==='function' && isBookFile(fn)){
    if(typeof openBook==='function') openBook(fn);
    return;
  }
  // A track goes to the music player, for the same reason.
  if(typeof window.isAudioFile==='function' && window.isAudioFile(fn) && typeof window.musicOpenFile==='function'){
    window.musicOpenFile(fn);
    return;
  }
  leaveEditorFile();
  // Coming from book/person mode, the centre pane is showing the reader or the
  // 3d mesh; switch it back to the image viewer or the load below lands in a
  // hidden #image_pane and nothing appears to change.
  if(!opts.keepCentre && typeof setMediaMode==='function') setMediaMode('image');
  clearEditorSubject();
  window.currentFile=fn;
  _viewerFile=opts.keepCentre ? null : fn;
  _topFile=fn;            // the top shows this file: loaded below, not by syncEditorTop
  if(window.cimOverlay && cimOverlay.forget) cimOverlay.forget(fn);
  if(typeof highlightRegionFile!=='undefined' && highlightRegionFile!==fn){
    highlightRegionBox=null; highlightRegionFile=null;
  }
  // Clear multi-selection visual when opening single file
  document.querySelectorAll('.gallery-item').forEach(e=>{
    e.classList.remove('selected-item','multi-selected');
    e.querySelector('.sel-check')?.classList.add('hidden');
  });
  document.getElementById('t_'+fn.replace(/[^a-zA-Z0-9]/g,'_'))?.classList.add('selected-item');
  document.getElementById('selected_filename').innerText=fn;
  setEditorEnabled(true);
  document.getElementById('btn_delete').classList.remove('hidden');
  document.getElementById('save_indicator').classList.add('hidden');
  // Fill the region-name datalist (vt_labels) with existing box labels so the
  // still-image box editor has a searchable dropdown, like the video path does.
  if(typeof fillBoxLabels==='function') fillBoxLabels();
  if(isVideoFile(fn) || isSoundFile(fn)){
    // Native video: use the <video> element, hide the image canvas. Image
    // region boxes stay hidden; time-indexed video boxes render via vtOverlay.
    canvas.classList.add('hidden');
    // Clear any leftover animated-JXL <img>; otherwise it stays stacked on top
    // of the <video> (absolute, object-fit:contain) and hides it entirely.
    if(typeof mediaAnim!=='undefined'&&mediaAnim){ mediaAnim.classList.add('hidden'); mediaAnim.removeAttribute('src'); }
    mediaVideo.classList.remove('hidden');
    CIMVideo.load(mediaVideo, fn);
    imgObj.removeAttribute('src');
    if(isVideoFile(fn)) vtOverlay.enable(fn); else vtOverlay.disable();
  }else{
    vtOverlay.disable();
    if(typeof mainViewer!=='undefined'&&mainViewer.strip) mainViewer.strip.disable();
    mediaVideo.pause();
    mediaVideo.removeAttribute('src');
    CIMVideo.clear(mediaVideo);
    mediaVideo.classList.add('hidden');
    const url=`/api/file/${encodeURIComponent(fn)}?ts=${Date.now()}`;
    // Show the still on the canvas immediately (fast, and it's what most files
    // are), then ask the backend whether this asset animates and how long it is.
    // Routing:
    //   still            -> stays on the canvas (already shown)
    //   animated <=cutoff -> boxable filmstrip (showAnimatedStrip)
    //   animated >cutoff  -> treated as a video (showVideo)
    // Guard against the user having moved on before the probe returns.
    if(typeof mediaAnim!=='undefined'&&mediaAnim){ mediaAnim.classList.add('hidden'); mediaAnim.removeAttribute('src'); }
    canvas.classList.remove('hidden');
    imgObj.dataset.file=fn;
    imgObj.src=url;
    fetch(`/api/is_animated/${encodeURIComponent(fn)}`)
      .then(r=>r.json())
      .then(d=>{
        if(!d || !d.animated || window.currentFile!==fn || typeof mainViewer==='undefined') return;
        // Long animations are transcoded to real video at UPLOAD, so any animated
        // JXL still in the library is short enough for the boxable filmstrip.
        mainViewer.showAnimatedStrip(fn);
      })
      .catch(()=>{});
  }
  if(await loadEditorFields(fn)) drawCanvas();
}

// -- Autosave ---------------------------------------------------------------
/** @property _metaSaves  File -> the promise of its last save, while it runs. */
const _metaSaves=new Map();
/** @brief Save the fields' file a moment from now. */
function triggerAutosave(){
  if(!editorReady()) return;
  renderRegionsList();
  const ind=document.getElementById('save_indicator');
  ind.classList.remove('hidden','text-green-400'); ind.classList.add('text-amber-400');
  ind.innerText=_t('common.saving');
  clearTimeout(autosaveTO);
  const fn=currentRegionsFile;
  autosaveTO=setTimeout(()=>{ autosaveTO=null; if(window.currentFile===fn) saveMetadata(fn); },900);
}
/** @brief Save a waiting edit at once, to the file it was made on.
 *  @return the promise of that save, or of one still running. */
function flushAutosave(){
  if(!autosaveTO) return _metaSaves.get(currentRegionsFile) || Promise.resolve(true);
  clearTimeout(autosaveTO); autosaveTO=null;
  return saveMetadata(currentRegionsFile);
}
/** @brief Save the fields to `fn` (default: the open file), after a save of it still running.
 *  Nothing is written unless the fields are that file's.
 *  @return a promise of whether it was kept. */
function saveMetadata(fn){
  fn=fn||window.currentFile;
  if(!fn || fn!==currentRegionsFile) return Promise.resolve(false);
  const body=JSON.stringify({action:'write',filename:fn,regions:currentRegions,
    description:document.getElementById('meta_desc').value});
  const job=(_metaSaves.has(fn) ? _metaSaves.get(fn).then(()=>_postMetadata(fn,body)) : _postMetadata(fn,body))
    .finally(()=>{ if(_metaSaves.get(fn)===job) _metaSaves.delete(fn); });
  _metaSaves.set(fn,job);
  return job;
}
/** @brief Post one save of a file's fields and report how it went. @return whether it was kept. */
async function _postMetadata(fn,body){
  let r=null;
  try{
    r=await fetch('/api/metadata',{method:'POST',headers:{'Content-Type':'application/json'},body}).then(r=>r.json());
  }catch(e){ r=null; }
  const ok=!!(r && r.success), ind=document.getElementById('save_indicator');
  if(!ok){
    if(window.currentFile===fn){ ind.classList.remove('text-green-400','hidden'); ind.innerText=_t('errors.save_failed'); }
    if(typeof showToast==='function') showToast(_t('editor.save_failed',{file:fn}));
    return false;
  }
  if(window.currentFile===fn){
    ind.classList.remove('text-amber-400'); ind.classList.add('text-green-400');
    ind.innerText='✓ '+_t('common.saved');
    setTimeout(()=>{ if(ind.innerText==='✓ '+_t('common.saved')){ ind.classList.remove('text-green-400');
      ind.classList.add('text-gray-500'); } },2000);
  }
  if(typeof window.onBoxesSaved==='function') window.onBoxesSaved(fn);
  return true;
}

// -- File ops ---------------------------------------------------------------
async function moveCurrentFile(){
  if(!window.currentFile) return;
  const cur=window.currentFile.split('/').slice(0,-1).join('/');
  const np=prompt(_t('gallery.move_file_prompt'),cur);
  if(np===null) return;
  await flushAutosave();
  const r=await fetch('/api/move',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({filename:window.currentFile,new_folder:np})}).then(r=>r.json());
  if(r.success){ window.currentFile=null; loadGallery(); }
  else alert(_t('gallery.move_failed'));
}
/** @brief Move or rename the folder the gallery shows, with everything in it. */
async function moveCurrentFolder(){
  const from=currentFolder;
  if(!from || from==='/') return;
  const to=prompt(_t('gallery.move_folder_prompt',{folder:from}), from);
  if(to===null) return;
  const dest=to.trim().replace(/^\/+|\/+$/g,'');
  if(!dest || dest===from) return;
  await flushAutosave();
  const r=await fetch('/api/move_folder',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({folder:from,new_folder:dest})}).then(r=>r.json()).catch(()=>({success:false,error:_t('errors.network_error')}));
  if(!r.success){ alert(_t('gallery.move_failed_reason',{error:r.error||''})); return; }
  const skipped=r.skipped||[];
  if(skipped.length) alert(_tn('gallery.moved_some',r.moved,{skipped:skipped.length,folder:from})+'\n'
    +skipped.slice(0,10).map(s=>`${s.rel_path}: ${s.error}`).join('\n')+(skipped.length>10?'\n...':''));
  else if(typeof showToast==='function') showToast(_tn('gallery.moved',r.moved,{folder:r.folder}));
  // show the folder at once; the folder tree follows in the background
  setFolder(r.folder);
  loadFolders();
}
window.moveCurrentFolder=moveCurrentFolder;

async function deleteCurrentFile(){
  if(!window.currentFile) return;
  await fetch('/api/delete',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({filename:window.currentFile})});
  window.currentFile=null;
  setEditorEnabled(false);
  document.getElementById('save_indicator').classList.add('hidden');
  loadGallery();
}

// -- Bulk operations --------------------------------------------------------
const BULK_CHUNK=200;
/** @brief POST a body with many `filenames` BULK_CHUNK at a time and merge the replies.
 *  @note Only for a route that answers after going through its files one by one, never for
 *        one that makes one thing of the selection (a zip, a stack, a link).
 *  @return a response as fetch() gives. */
async function postChunked(url,init){
  const body=JSON.parse(init.body), names=body.filenames||[];
  if(names.length<=BULK_CHUNK) return fetch(url,init);
  let acc=null;
  for(let i=0;i<names.length;i+=BULK_CHUNK){
    const part=names.slice(i,i+BULK_CHUNK);
    const r=await fetch(url,{...init, body:JSON.stringify({...body, filenames:part})});
    let d; try{ d=await awaitBulk(await r.json()); }catch(_){ d={success:false,error:'HTTP '+r.status}; }
    acc=acc ? mergeReplies(acc,d) : d;
    showToast(`${String(url).replace(/^.*\//,'')}: ${i+part.length}/${names.length}...`);
    if(d.success===false && d.error) break;
  }
  return {ok:true,status:200,headers:{get:()=>'application/json'},json:async()=>acc};
}
/** @brief Add reply `d` to `acc`. Fields named total* count the library, not the request: the
 *  last one stands. */
function mergeReplies(acc,d){
  for(const [k,v] of Object.entries(d)){
    const a=acc[k];
    if(k==='success') acc[k]=!!a && !!v;
    else if(Array.isArray(v)) acc[k]=(Array.isArray(a)?a:[]).concat(v);
    else if(typeof v==='number' && typeof a==='number' && !k.startsWith('total')) acc[k]=a+v;
    else acc[k]=v;
  }
  return acc;
}
async function bulkDelete(){
  const files=[...selectedFiles];
  if(!files.length) return;
  if(files.length>PAGE && !confirm(_t('gallery.confirm_delete',{n:files.length}))) return;
  const d=await postChunked('/api/bulk_delete',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({filenames:files})}).then(r=>r.json());
  if(d.success){
    showToast(_tn('gallery.deleted',d.deleted));
    if(window.currentFile && files.includes(window.currentFile)){
      window.currentFile=null;
      setEditorEnabled(false);
      document.getElementById('save_indicator').classList.add('hidden');
    }
    selectedFiles.clear();
    loadGallery();
  } else {
    alert(_t('errors.delete_failed'));
  }
}

/** @brief Videos the browser can't play natively (HEVC / ProRes, or a .mov / .mkv container)
 *  are served as a browser copy the encoding module makes. A remux is made on request;
 *  a transcode takes a while, so CIMVideo.load shows a notice with its progress over the
 *  player and sets the source once the copy is ready.
 *    CIMVideo.load(videoEl, rel)   set videoEl's source to rel, waiting for its copy if needed
 */
window.CIMVideo = (function(){
  const POLL_MS = 2000;
  const timers = new WeakMap();
  function notice(el, html){
    const host = el.parentElement; if(!host) return;
    let n = host.querySelector(':scope > .cim-video-notice');
    if(!html){ if(n) n.remove(); return; }
    if(!n){
      n = document.createElement('div');
      n.className = 'cim-video-notice';
      host.appendChild(n);
    }
    n.innerHTML = html;
  }
  function setSrc(el, rel){
    notice(el, '');
    el.src = `/api/file/${encodeURIComponent(rel)}?ts=${Date.now()}`;
  }
  async function load(el, rel){
    clearTimeout(timers.get(el));
    el.dataset.cimVideo = rel;
    let st = null;
    try{ st = await fetch('/api/encoding/video?rel=' + encodeURIComponent(rel)).then(r => r.ok ? r.json() : null); }catch(e){ st = null; }
    if(el.dataset.cimVideo !== rel) return;          // another file was opened meanwhile
    if(!st || !st.success || ['original', 'ready'].includes(st.state) || st.verdict === 'remux'){ setSrc(el, rel); return; }
    if(st.state === 'failed'){
      notice(el, `<b>${_t('video.cannot_play')}</b><br>${_esc(st.reason || '')}<br>
        ${_esc(_t('video.copy_failed', {error: st.error || ''}))}<br>
        <a href="/api/file/${encodeURIComponent(rel)}?original=1" download>${_t('video.download_original')}</a>`);
      return;
    }
    if(st.state === 'missing'){
      // asking for the file queues the copy
      fetch(`/api/file/${encodeURIComponent(rel)}`, {method: 'HEAD'}).catch(() => {});
    }
    el.removeAttribute('src');
    notice(el, `<b>${_t('video.preparing')}</b> ${st.progress ? st.progress + '%' : ''}<br>
      <span>${_esc(st.reason || '')}. ${_t('video.original_kept')}</span>`);
    timers.set(el, setTimeout(() => { if(el.dataset.cimVideo === rel) load(el, rel); }, POLL_MS));
  }
  /** @brief Stop waiting and remove the notice (another, non-video file was opened). */
  function clear(el){ clearTimeout(timers.get(el)); delete el.dataset.cimVideo; notice(el, ''); }
  return { load, clear };
})();