// -- AI picker: class -> action -> run (classes come from /api/ai/actions) -----
let _aiGroups=[];
async function loadAiActions(){
  try{
    const d=await fetch('/api/ai/actions').then(r=>r.json());
    _aiGroups=(d&&d.groups)||[];
  }catch(e){ _aiGroups=[]; }
  const g=document.getElementById('ai_group'); if(!g) return;
  const prev=g.value; g.innerHTML='';
  _aiGroups.forEach(x=>{const o=document.createElement('option');o.value=x.target;o.text=x.label;g.appendChild(o);});
  if(!_aiGroups.length){const o=document.createElement('option');o.value='';o.text=_t('ai.none');g.appendChild(o);}
  if(prev&&[...g.options].some(o=>o.value===prev)) g.value=prev;
  aiGroupChanged();
}
function aiGroupChanged(){
  const g=document.getElementById('ai_group'), a=document.getElementById('ai_action'); if(!g||!a) return;
  const grp=_aiGroups.find(x=>x.target===g.value); const acts=(grp&&grp.actions)||[];
  const prev=a.value; a.innerHTML='';
  acts.forEach(x=>{const o=document.createElement('option');o.value=x.id;o.text=x.label;a.appendChild(o);});
  if(prev&&[...a.options].some(o=>o.value===prev)) a.value=prev;
  a.classList.toggle('hidden', acts.length<2);          // one action for this target: the target IS the action
  const btn=document.getElementById('btn_ai_run');
  if(btn) btn.innerText=acts.length===1?acts[0].label:_t('editor.run_on_this_image');
}
/** @brief Apply a run result to the open editor (saved by autosave, like any edit).
 *  The core applies regions, description and flag; every other field (a module's
 *  tags...) goes to listeners of the window event `cim:ai-result` {result, applied}:
 *  a listener that applied something sets detail.applied = true so the editor autosaves.
 *  @param d  the run's reply. */
function applyAiResult(d){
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
async function runAiAction(){
  if(!window.currentFile) return;
  const a=document.getElementById('ai_action').value;
  if(!a) return;
  const btn=document.getElementById('btn_ai_run'); const og=btn.innerText; btn.innerText='...'; btn.disabled=true;
  try{
    const d=await fetch('/api/ai/run',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({filename:window.currentFile,action:a})}).then(r=>r.json());
    if(d.success) applyAiResult(d); else alert(_t('ai.failed',{error:d.error||''}));
  }catch(e){ alert(_t('ai.network_error')); }
  btn.innerText=og; btn.disabled=false;
}
if(document.readyState==='loading') document.addEventListener('DOMContentLoaded',loadAiActions); else loadAiActions();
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
async function bulkBox(){
  const files=[...selectedFiles]; if(!files.length) return;
  const bm=_boxMethod();
  showToast(_tn('ai.boxing_images',files.length));
  let d=await fetch('/api/bulk_box',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({filenames:files, method:bm.method, model:bm.model})}).then(r=>r.json());
  d=await awaitBulk(d, j=>showToast(_t('ai.boxing_progress',{done:j.done,total:j.total})));
  if(d.background) d.boxed=(d.counts||{}).boxed||0;
  if(d.success){
    showToast(_t('ai.boxed_images',{boxed:d.boxed,done:d.done})+(d.errors.length?' '+_t('ai.errors',{n:d.errors.length}):''));
    if(window.currentFile && files.includes(window.currentFile)) selectFile(window.currentFile);
    loadGallery(); refreshReviewCount();
  } else alert(_t('ai.box_failed',{error:d.error||''}));
}