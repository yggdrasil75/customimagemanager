// -- Deletion flags + AI review queue ----------------------------------------
function renderFlagBanner(){
  const b=document.getElementById('flag_banner'); if(!b) return;
  if(currentFlag && currentFlag.delete){
    document.getElementById('flag_reason').innerText=currentFlag.reason||_t('review.no_reason');
    b.classList.remove('hidden');
  } else b.classList.add('hidden');
}
function deleteFlaggedCurrent(){
  if(window.currentFile && confirm(_t('review.confirm_delete_one'))) deleteCurrentFile();
}
async function clearCurrentFlag(){
  if(!window.currentFile) return;
  await fetch('/api/flag',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({filename:window.currentFile,delete:false,reason:''})});
  currentFlag=null; renderFlagBanner(); refreshReviewCount(); showToast(_t('review.flag_cleared'));
}
async function refreshReviewCount(){
  try{
    const d=await fetch('/api/review_list?offset=0&limit=1').then(r=>r.json());
    const counts=await Promise.all((window._reviewCounters||[]).map(fn=>
      Promise.race([Promise.resolve().then(fn).catch(()=>0), new Promise(r=>setTimeout(()=>r(0),5000))])));
    const extra=counts.reduce((a,n)=>a+(Number(n)||0),0);
    const grand=(d.total||0)+extra;
    const b=document.getElementById('review_badge');
    if(b){
      if(grand>0){ b.innerText=_fmtCount(grand); b.title=grand+' pending'; b.classList.remove('hidden'); }
      else b.classList.add('hidden');
    }
    // The Review TAB badge mirrors the header button's badge.
    const tb=document.getElementById('review_tab_badge');
    if(tb) tb.innerText = grand>0 ? _fmtCount(grand) : '';
  }catch(e){}
}

// Library embeddings moved to embedding module (modules/embedding/static/embedding.js)
// Use window.EmbeddingUI.refreshEmbedStatus() and window.EmbeddingUI.embedLibrary()

// -- Grouped review PANE (Review tab) -----------------------------------------
// A cleaner home for the review queue than a single flat modal: the queue is
// split into the kinds of pending work - delete / box, plus the queues modules
// add with registerReviewGroup (tagging's tag) - each shown as its own thumbnail
// group (mirroring the Faces tab layout). Clicking a
// thumbnail opens the existing full review modal positioned on that item.
const REVIEW_GROUPS=[
  {key:'delete', accent:'text-red-300', border:'border-red-800'},
  {key:'box',    accent:'text-amber-300', border:'border-amber-800'},
].map(g=>({...g, title:_t(`review.queue.${g.key}.title`), hint:_t(`review.queue.${g.key}.hint`),
          open:_t(`review.queue.${g.key}.open`)}));
const REVIEW_PANE_PER_GROUP=120;   // thumbnails shown before the "+N more" tile

/** @brief Draw a module's review queue (host.register_review_queue) as a group of the
 *  Review pane: {key, title, hint, open, accent, border, badge(item)}. `badge` returns
 *  what the item's corner badge shows ('' or 0: none). A group with a core key replaces
 *  the core's group.
 */
function registerReviewGroup(g){
  if(!g || !g.key) return;
  const grp={accent:'text-gray-300', border:'border-gray-700', title:g.key, hint:'', open:'', ...g};
  const i=REVIEW_GROUPS.findIndex(x=>x.key===grp.key);
  if(i>=0) REVIEW_GROUPS[i]=grp; else REVIEW_GROUPS.push(grp);
}
window.registerReviewGroup = registerReviewGroup;

/** @brief Module sections at the top of the Review pane (pending work that isn't a file
 *  queue - the library pipeline's plan). fn(container) renders into the element it is
 *  given and returns how many items it has pending (0 = nothing, the section is removed).
 */
window._reviewSections = window._reviewSections || [];
function registerReviewSection(fn){
  if(typeof fn==='function' && !window._reviewSections.includes(fn)) window._reviewSections.push(fn);
}
window.registerReviewSection = registerReviewSection;
window._reviewCounters = window._reviewCounters || [];
function registerReviewCounter(fn){
  if(typeof fn==='function' && !window._reviewCounters.includes(fn)) window._reviewCounters.push(fn);
}
window.registerReviewCounter = registerReviewCounter;
async function _renderModuleSections(list){
  let pending=0;
  for(const fn of window._reviewSections){
    const box=document.createElement('section');
    box.className='review-module-section';
    list.appendChild(box);
    let n=0;
    try{ n=(await fn(box))||0; }catch(e){ n=0; }
    if(n>0) pending+=n; else box.remove();
  }
  return pending;
}

function _reviewStatus(t){
  const el=document.getElementById('review_pane_status');
  if(el) el.textContent=t||'';
}

async function loadReviewPane(){
  const list=document.getElementById('review_pane_list');
  if(!list) return;
  list.innerHTML=`<div class="text-xs text-gray-500 p-2">${_t('common.loading')}</div>`;
  _reviewStatus('');
  let counts={delete:0,box:0}, total=0;
  try{
    const head=await fetch('/api/review_list?offset=0&limit=1').then(r=>r.json());
    counts=head.counts||counts; total=head.total||0;
  }catch(e){
    list.innerHTML=`<div class="text-xs text-red-400 p-2">${_t('review.load_failed')}</div>`;
    return;
  }
  refreshReviewCount();
  list.innerHTML='';
  const mods=document.createElement('div');
  list.appendChild(mods);
  const modPending=await _renderModuleSections(mods);
  if(!total){
    if(!modPending)
      list.innerHTML=`<div class="text-xs text-gray-500 p-3">${_t('review.nothing')}</div>`;
    _reviewStatus(`${modPending} pending`);
    return;
  }
  _reviewStatus(`${total+modPending} item(s) pending`);
  // Fetch each non-empty group's first page in parallel.
  const wanted=REVIEW_GROUPS.filter(g=>(counts[g.key]||0)>0);
  const pages=await Promise.all(wanted.map(g=>
    fetch(`/api/review_list?queue=${g.key}&offset=0&limit=${REVIEW_PANE_PER_GROUP}`)
      .then(r=>r.json()).catch(()=>({items:[],total:0}))));
  list.insertAdjacentHTML('beforeend', (wanted.map((g,i)=>
    _renderReviewGroup(g, pages[i].items||[], counts[g.key]||0)).join('') || ''));
}

function _reviewThumb(it, queue, group){
  const rel=(it.filename||'');
  const relAttr=rel.replace(/"/g,'&quot;').replace(/'/g,'&#39;');
  const url='/api/thumb/'+encodeURI(rel);
  // A small corner badge shows how much is pending on THIS item for the group.
  let badge='';
  if(group && typeof group.badge==='function'){
    try{ badge=group.badge(it)||''; }catch(e){ badge=''; }
    if(badge!=='') badge=_esc(badge);
  }
  else if(queue==='box' && it.unconfirmed>0) badge=it.unconfirmed;
  const badgeHtml = badge!=='' ?
    `<span class="absolute -top-1 -right-1 min-w-4 h-4 px-1 leading-4 text-center
       rounded-full bg-gray-900/90 border border-gray-600 text-[10px] text-gray-200">${badge}</span>` : '';
  const flagRing = queue==='delete' ? 'ring-1 ring-red-600' : '';
  return `<div class="relative flex-shrink-0 group" style="width:72px;height:72px"
       title="${relAttr}\n${_t('review.click_to_open')}">
      <div class="w-full h-full rounded bg-gray-900 bg-center bg-cover cursor-zoom-in ${flagRing}"
           onclick="selectFile(${_jsArg(rel)})"
           data-thumb="${url}"></div>
      ${badgeHtml}
    </div>`;
}

function _renderReviewGroup(g, items, total){
  const shown=items.length;
  const more=total-shown;
  const chips=items.map(it=>_reviewThumb(it,g.key,g)).join('');
  const moreTile = more>0 ?
    `<div class="w-[72px] h-[72px] flex items-center justify-center text-[11px]
       text-gray-500 bg-gray-900 rounded cursor-pointer hover:text-gray-300"
       onclick="openReviewQueue('${g.key}')" title="${g.open}">
       +${_fmtCount(more)}</div>` : '';
  return `<div class="bg-gray-800 rounded border ${g.border} p-2">
      <div class="flex items-center gap-2 mb-2">
        <span class="font-bold text-sm ${g.accent}">${g.title}</span>
        <span class="text-[10px] text-gray-500">${_fmtCount(total)}</span>
        <span class="text-[10px] text-gray-500 ml-1 truncate">${g.hint}</span>
        <button onclick="openReviewQueue('${g.key}')"
          class="ml-auto text-[11px] bg-gray-700 hover:bg-gray-600 px-2 py-0.5 rounded">
          ${_t('review.review_all')}</button>
      </div>
      <div class="flex gap-1.5 flex-wrap">${chips}${moreTile}</div>
    </div>`;
}

/** @brief Open the modal scoped to one queue (delete, box or a module's queue). Reuses the modal's
 *  paging machinery but seeds it from the queue-filtered endpoint so the user
 *  only steps through that bucket.
 */
async function openReviewQueue(queue){
  reviewQueueFilter=queue||'';
  reviewOffset=0;
  const q=reviewQueueFilter?`&queue=${reviewQueueFilter}`:'';
  const d=await fetch(`/api/review_list?offset=0&limit=${REVIEW_PAGE}${q}`).then(r=>r.json());
  reviewItems=d.items||[]; reviewIdx=0; reviewTotal=d.total||reviewItems.length;
  refreshReviewCount();
  if(!reviewItems.length){ showToast(_t('review.queue_empty')); return; }
  document.getElementById('review_modal').classList.remove('hidden');
  showReviewItem(0);
}

let reviewItems=[], reviewIdx=0, reviewTotal=0, reviewOffset=0;
// When the modal was opened from a single queue group (delete, box or a module's queue) this
// holds that queue key so paging stays within the same bucket; '' = all.
let reviewQueueFilter='';
const REVIEW_PAGE=500;

/** @brief Counter cap that climbs 1k -> 10k -> 100k -> 1M ... so the badge never lies. */
function _scaleCap(n){
  let cap=1000;
  while(n>cap) cap*=10;
  return cap;
}
function _fmtCount(n){
  if(n>=1e6) return (n/1e6).toFixed(n%1e6?1:0)+'M';
  if(n>=1e3) return (n/1e3).toFixed(n%1e3?1:0)+'k';
  return ''+n;
}

async function openReview(){
  reviewQueueFilter='';
  reviewOffset=0;
  const d=await fetch(`/api/review_list?offset=0&limit=${REVIEW_PAGE}`).then(r=>r.json());
  reviewItems=d.items||[]; reviewIdx=0; reviewTotal=d.total||reviewItems.length;
  refreshReviewCount();
  if(!reviewItems.length){ showToast(_t('review.no_suggestions')); return; }
  document.getElementById('review_modal').classList.remove('hidden');
  showReviewItem(0);
}
function closeReview(){
  document.getElementById('review_modal').classList.add('hidden');
  loadGallery(); refreshReviewCount();
  // If the Review tab is the one on screen, re-render its groups so counts and
  // thumbnails reflect whatever was just decided in the modal.
  if(typeof currentPane!=='undefined' && currentPane==='review'
     && typeof loadReviewPane==='function') keepScroll('review_pane_list', loadReviewPane);
}

/** @brief Pull the next page when the cursor nears the end of the loaded slice. */
async function _maybePageReview(){
  if(reviewItems.length>=reviewTotal) return;
  if(reviewIdx < reviewItems.length-50) return;
  reviewOffset+=REVIEW_PAGE;
  const q=reviewQueueFilter?`&queue=${reviewQueueFilter}`:'';
  const d=await fetch(`/api/review_list?offset=${reviewOffset}&limit=${REVIEW_PAGE}${q}`).then(r=>r.json());
  if(d.items&&d.items.length){ reviewItems=reviewItems.concat(d.items); reviewTotal=d.total||reviewTotal; }
}

async function showReviewItem(i){
  if(!reviewItems.length){ closeReview(); return; }
  reviewIdx=Math.max(0,Math.min(reviewItems.length-1,i));
  await _maybePageReview();
  const it=reviewItems[reviewIdx];
  document.getElementById('review_filename').innerText=it.filename;
  // progress now reflects the TRUE total, not just the loaded page
  const pos=reviewOffset>0?reviewIdx+1:reviewIdx+1;
  document.getElementById('review_progress').innerText=
    `${_fmtCount(reviewIdx+1)} / ${_fmtCount(reviewTotal)}`;
  const fl=document.getElementById('review_flag');
  if(it.flagged){ document.getElementById('review_reason').innerText=it.reason||_t('review.no_reason'); fl.classList.remove('hidden'); }
  else fl.classList.add('hidden');
  // load the actual boxes for in-place review (no editor trip)
  await loadReviewBoxes(it);
}

// -- in-place box review ------------------------------------------------------
// The review flow now renders through the SHARED media viewer (reviewViewer,
// prefix 'rv_') instead of a bespoke <canvas id="review_canvas">. _rvRegions /
// _rvDecisions stay the source of truth for the box-decision panel; we hand
// them to the viewer, which owns the actual canvas/video draw (including the
// per-decision box colours) and gives review video playback for free.
let _rvRegions=[], _rvDecisions={};
async function loadReviewBoxes(it){
  _rvRegions=[]; _rvDecisions={};
  try{
    const d=await fetch('/api/metadata',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action:'read',filename:it.filename})}).then(r=>r.json());
    if(document.getElementById('review_filename').innerText!==it.filename) return;
    _rvRegions=(d.metadata&&d.metadata.regions)||[];
  }catch(e){ _rvRegions=[]; }
  // default decision: unconfirmed boxes pending, confirmed ones left alone
  _rvRegions.forEach((r,idx)=>{ _rvDecisions[idx]=r.confirmed?'keep':'pending'; });
  const url=`/api/file/${encodeURIComponent(it.filename)}?ts=${Date.now()}`;
  if(reviewViewer.isVideoFile(it.filename)){
    reviewViewer.showVideo(url, it.filename);
  }else{
    reviewViewer.showImage(url, _rvRegions, _rvDecisions);
  }
  renderReviewBoxPanel();
}

/** @brief Thin shim: keep the old name working for callers, delegating the draw to the
 *  shared viewer (it reads _rvRegions/_rvDecisions we pushed in).
 */
function drawReviewCanvas(){ reviewViewer.setRegions(_rvRegions, _rvDecisions); }

function renderReviewBoxPanel(){
  // box review is a module's (the "region_review" client service): without it the panel is hidden
  const rr=clientService('region_review');
  const panel=document.getElementById('review_boxpanel');
  if(panel) panel.classList.toggle('hidden', !rr);
  const el=document.getElementById('review_boxlist');
  if(!el || !rr) return;
  if(!_rvRegions.length){ el.innerHTML=`<div class="text-xs text-gray-500">${_t('review.no_boxes')}</div>`; return; }
  el.innerHTML=_rvRegions.map((r,idx)=>{
    const dec=_rvDecisions[idx];
    const badge=dec==='deny'?'✕ '+_t('review.deny'):dec==='accept'?'✓ '+_t('review.accept'):dec==='keep'?_t('review.kept'):_t('review.pending');
    const bcol=dec==='deny'?'text-red-400':dec==='accept'?'text-green-400':dec==='keep'?'text-blue-400':'text-amber-400';
    return `<div class="flex items-center gap-1 mb-1">
      <span class="text-[10px] w-4 text-gray-500">${idx+1}</span>
      <input value="${_esc(r.class_name||'')}" oninput="rvName(${idx},this.value)"
        class="text-[11px] bg-gray-900 border border-gray-700 rounded px-1 py-0.5 flex-1 min-w-0">
      <button onclick="rvDecide(${idx},'accept')" title="${_t('review.accept')}"
        class="text-[11px] bg-green-800 hover:bg-green-700 px-1.5 rounded">✓</button>
      <button onclick="rvDecide(${idx},'deny')" title="${_t('review.deny')}"
        class="text-[11px] bg-red-800 hover:bg-red-700 px-1.5 rounded">✕</button>
      <span class="text-[10px] ${bcol} w-12 text-right">${badge}</span>
    </div>`;
  }).join('');
}
function rvDecide(idx,act){ _rvDecisions[idx]=act; drawReviewCanvas(); renderReviewBoxPanel(); }
function rvName(idx,v){ _rvRegions[idx].class_name=v; drawReviewCanvas(); }
function rvAll(act){ _rvRegions.forEach((_,i)=>_rvDecisions[i]=act); drawReviewCanvas(); renderReviewBoxPanel(); }

async function rvSave(advance){
  const it=reviewItems[reviewIdx], rr=clientService('region_review'); if(!it || !rr) return;
  const decisions=[];
  _rvRegions.forEach((r,idx)=>{
    const dec=_rvDecisions[idx];
    if(dec==='accept') decisions.push({index:idx,action:'accept',name:r.class_name});
    else if(dec==='deny') decisions.push({index:idx,action:'deny'});
    else if(dec==='keep') decisions.push({index:idx,action:'rename',name:r.class_name});
  });
  if(decisions.length){
    try{
      const res=await fetch(rr.url,{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({filename:it.filename,decisions})}).then(r=>r.json());
      if(!res.success){ showToast(res.error||_t('errors.save_failed')); return; }
      it.unconfirmed=res.remaining_unconfirmed??0;
      if(window.currentFile===it.filename) selectFile(it.filename);
    }catch(e){ showToast(_t('errors.save_failed')); return; }
  }
  showToast(_t('review.boxes_saved'));
  if(advance){
    if(!it.flagged && (it.unconfirmed||0)<=0){ _reviewRemoveCurrent(); }
    else showReviewItem(reviewIdx+1);
  } else { renderReviewBoxPanel(); }
}

function reviewStep(d){ showReviewItem(reviewIdx+d); }
function _reviewRemoveCurrent(){
  reviewItems.splice(reviewIdx,1); reviewTotal=Math.max(0,reviewTotal-1);
  if(!reviewItems.length){ closeReview(); return; }
  if(reviewIdx>=reviewItems.length) reviewIdx=reviewItems.length-1;
  showReviewItem(reviewIdx);
}
async function reviewDelete(){
  const it=reviewItems[reviewIdx]; if(!it) return;
  if(!confirm(_t('review.confirm_delete_named', {name: it.filename.split('/').pop()}))) return;
  await fetch('/api/delete',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({filename:it.filename})});
  if(window.currentFile===it.filename){ window.currentFile=null;
    setEditorEnabled(false); }
  showToast(_t('review.deleted')); _reviewRemoveCurrent();
}
async function reviewKeep(){
  const it=reviewItems[reviewIdx]; if(!it) return;
  await fetch('/api/flag',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({filename:it.filename,delete:false,reason:''})});
  it.flagged=false; document.getElementById('review_flag').classList.add('hidden');
  if(window.currentFile===it.filename){ currentFlag=null; renderFlagBanner(); }
  if((it.unconfirmed||0)<=0) _reviewRemoveCurrent();
  showToast(_t('review.kept_toast'));
}
async function reviewDeleteAllFlagged(){
  const flagged=reviewItems.filter(x=>x.flagged);
  if(!flagged.length){ showToast(_t('review.no_flagged')); return; }
  if(!confirm(_tn('review.confirm_delete_flagged', flagged.length))) return;
  await postChunked('/api/bulk_delete',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({filenames:flagged.map(x=>x.filename)})});
  showToast(_tn('review.deleted_flagged', flagged.length));
  openReview();
}
document.addEventListener('keydown',e=>{
  if(document.getElementById('review_modal').classList.contains('hidden')) return;
  const tag=document.activeElement.tagName; if(tag==='INPUT'||tag==='TEXTAREA') return;
  if(e.key==='ArrowRight') reviewStep(1);
  else if(e.key==='ArrowLeft') reviewStep(-1);
  else if(e.key==='a'||e.key==='A') rvSave(true);
  else if(e.key==='Escape') closeReview();
});