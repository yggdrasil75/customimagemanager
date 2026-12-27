// -- Applying an action's result to the open file -----------------------------------
// The actions module lists and runs every action (its picker and favorites in the Edit
// tab); a declared button with on_done "apply" lands here too.
/** @brief Apply a run result to the open editor (saved by autosave, like any edit).
 *  The core applies regions, description and flag; every other field (a module's
 *  tags...) goes to listeners of the window event `cim:ai-result` {result, applied}:
 *  a listener that applied something sets detail.applied = true so the editor autosaves.
 *  @param d   the run's reply.
 *  @param fn  the file it ran on; when another is open by now, the boxes and the
 *             description are stored to `fn` instead (the server keeps the flag itself). */
function applyAiResult(d, fn){
  if(fn && fn!==currentRegionsFile){ storeAiResult(fn,d); return; }
  if(d.regions&&d.regions.length){ currentRegions=currentRegions.concat(d.regions); drawCanvas();
    if(typeof popoutOpen!=='undefined'&&popoutOpen&&typeof drawPopout==='function') drawPopout();
    renderRegionsList(); }
  if(d.description){ const ta=document.getElementById('meta_desc');
    ta.value=(ta.value?ta.value.trim()+'\n\n':'')+d.description; }
  if(d.flag){ currentFlag=d.flag.delete?{delete:true,reason:d.flag.reason}:null;
    if(typeof renderFlagBanner==='function') renderFlagBanner();
    if(typeof refreshReviewCount==='function') refreshReviewCount(); }
  const detail={result:d, applied:false};
  window.dispatchEvent(new CustomEvent('cim:ai-result',{detail}));
  if(d.regions||d.description||d.flag||detail.applied) triggerAutosave();
  if(d.note) showToast(d.note);
}
/** @brief Store a run's boxes and description to a file that is no longer open. */
async function storeAiResult(fn,d){
  const post=(url,body)=>fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({filename:fn,...body})}).then(r=>r.json());
  let ok=true;
  try{
    if(_metaSaves.has(fn)) await _metaSaves.get(fn);
    if((d.regions&&d.regions.length) || d.description){
      const cur=await post('/api/metadata',{action:'read'}), m=cur.metadata||{};
      const desc=(m.description||'').trim();
      ok=!!cur.success && (await post('/api/metadata',{action:'write',regions:(m.regions||[]).concat(d.regions||[]),
        description:d.description ? (desc ? desc+'\n\n' : '')+d.description : m.description||''})).success;
    }
  }catch(e){ ok=false; }
  showToast(ok ? _t('editor.result_stored',{file:fn}) : _t('editor.result_not_applied',{file:fn}));
}
// -- AI box (bulk): the picked Detection model (Models tab) ------------------
function _boxMethod(){
  return {method:'detect', model:''};
}
async function comicBoxAll(){
  if(!comicState.pages.length) return;
  const bm=_boxMethod();
  showToast(_tn('ai.boxing_pages',comicState.pages.length));
  let d=await fetch('/api/bulk_box',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({filenames:comicState.pages, method:bm.method, model:bm.model})}).then(r=>r.json());
  d=await awaitBulk(d, j=>showToast(_t('ai.boxing_progress',{done:j.done,total:j.total})));
  if(d.background) d.boxed=(d.counts||{}).boxed||0;
  if(d.success) showToast(_t('ai.boxed_pages',{boxed:d.boxed,done:d.done}));
  else alert(_t('ai.box_failed',{error:d.error||''}));
}
