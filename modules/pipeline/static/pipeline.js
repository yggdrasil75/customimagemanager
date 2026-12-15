/* Smart Tag pipeline front-end: the Smart Tag button (editor + bulk), the
   AI Analysis panel in the editor, and the Pipeline settings tab that hosts
   the JSON textarea the visual node editor (pipeline_editor.js) mounts on. */
window.currentAnalysis = window.currentAnalysis || null;
// Filled from meta.analysis (this module's enricher) on every selectFile.
if (window.registerFileMetaHook) registerFileMetaHook((meta) => {
  window.currentAnalysis = (meta && meta.analysis) || null;
  renderAnalysis();
});
if (typeof window._esc !== 'function') {
  window._esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
const _plT = (k, p) => _t('pipeline.ui.' + k, p);
async function runPipeline(){
  if(!window.currentFile){ alert(_plT('select_image')); return; }
  const btn=document.getElementById('btn_smarttag'); const og=btn.innerText;
  btn.innerText=_plT('running'); btn.disabled=true;
  try{
    const d=await fetch('/api/run_pipeline',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({filename:window.currentFile})}).then(r=>r.json());
    if(d.success){
      // the run's tags were added as suggestions by the tagging module: reload its box
      if(window.CIMTagging) window.CIMTagging.load(window.currentFile);
      document.getElementById('meta_desc').value=d.description||'';
      currentRegions=d.regions||[];
      window.currentAnalysis=d.analysis||null;
      activeRegionIdx=-1;
      drawCanvas(); if(popoutOpen) drawPopout(); renderAnalysis(); renderRegionsList();
      refreshReviewCount();
      const pl=(d.analysis&&d.analysis.pipeline)||null;
      showToast(_plT('st_complete', { which: pl ? _plT(pl.mode!=='graph' ? 'st_which_agent' : 'st_which', { name: pl.name }) : '' }));
    } else { alert(_plT('pipeline_error', { error: d.error||_plT('unknown') })); }
  }catch(e){ alert(_plT('network_error')); }
  btn.innerText=og; btn.disabled=false;
}
function renderAnalysis(){
  const panel=document.getElementById('analysis_panel');
  const body=document.getElementById('analysis_body');
  const a=window.currentAnalysis;
  const hasContent = a && (a.summary || (a.subjects&&a.subjects.length));
  if(!hasContent){ panel.classList.add('hidden'); body.innerHTML=''; return; }
  panel.classList.remove('hidden');
  let html='';
  if(a.pipeline) html+=`<div class="text-gray-400">${_esc(_plT('a_pipeline'))} <b class="text-gray-200">${_esc(a.pipeline.name)}</b>${a.pipeline.mode!=='graph'?' '+_esc(_plT('a_agent')):''}</div>`;
  if(a.agent_steps&&a.agent_steps.length) html+=`<details><summary class="text-gray-500 cursor-pointer">${_esc(_plT('a_steps', { n: a.agent_steps.length }))}</summary><ol class="list-decimal pl-5">${
    a.agent_steps.map(st=>`<li><b>${_esc(st.tool)}</b>${st.why?` <span class="text-gray-500">- ${_esc(st.why)}</span>`:''}</li>`).join('')}</ol></details>`;
  if(a.image_type) html+=`<div class="text-sky-300 font-bold">${_esc(_plT('a_type', { type: a.image_type }))}</div>`;
  (a.subjects||[]).forEach(s=>{
    html+=`<div class="border-t border-gray-700 pt-1">
      <div class="text-blue-300 font-bold">${_esc(s.label||_plT('a_subject'))}${s.is_animal?' '+_esc(_plT('a_animal')):''}</div>
      ${s.appearance?`<div><span class="text-gray-500">${_esc(_plT('a_appearance'))}</span> ${_esc(s.appearance)}</div>`:''}
      ${s.outfit?`<div><span class="text-gray-500">${_esc(_plT('a_outfit'))}</span> ${_esc(s.outfit)}</div>`:''}
      ${s.detail?`<div><span class="text-gray-500">${_esc(_plT('a_detail'))}</span> ${_esc(s.detail)}</div>`:''}
      ${(s.tags&&s.tags.length)?`<div class="text-gray-400">${s.tags.map(_esc).join(', ')}</div>`:''}
    </div>`;
  });
  body.innerHTML=html;
}

async function bulkPipeline(){
  const files=[...selectedFiles]; if(!files.length){ showToast(_plT('select_some')); return; }
  if(!confirm(_plT('bulk_confirm', { n: files.length }))) return;
  showToast(_plT('bulk_running', { n: files.length }));
  try{
    const d=await fetch('/api/bulk_pipeline',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({filenames:files})}).then(r=>r.json());
    if(d.success){
      const per=Object.entries(d.by_pipeline||{}).map(([n,c])=>`${n} ${c}`).join(', ');
      showToast(_plT('bulk_done', { done: d.done, total: files.length, per: per?' ('+per+')':'',
        errors: d.errors.length ? _plT('bulk_errors', { n: d.errors.length }) : '' }));
      if(window.currentFile && files.includes(window.currentFile)) selectFile(window.currentFile);
      loadGallery(); refreshReviewCount();
    } else alert(_plT('bulk_failed', { error: d.error||'' }));
  }catch(e){ alert(_plT('bulk_network_error')); }
}

// -- settings tab: the tree as JSON + the node editor; saves on change --------
(function () {
  let _saveTimer = null;
  async function savePipeline() {
    const ta = document.getElementById('cfg_pipeline'); const err = document.getElementById('cfg_pipeline_err');
    if (!ta) return;
    let tree;
    try { tree = JSON.parse(ta.value.trim() || '{}'); err.classList.add('hidden'); }
    catch (e) { err.innerText = _plT('invalid_json', { error: e.message }); err.classList.remove('hidden'); return; }
    // Buffered with the other module settings; written by Settings > Save.
    if (window.queueSetting) window.queueSetting('pipeline_tree', tree);
  }
  function renderTab(mount) {
    mount.innerHTML = `<div class="flex items-center justify-between mb-2">
        <h2 class="font-bold text-sky-300 text-sm">${_esc(_plT('tab_title'))}</h2>
        <span class="text-[10px] text-gray-500">${_esc(_plT('tab_hint'))}</span>
      </div>
      <div class="border border-gray-600 rounded p-3">
        <label class="text-xs font-bold text-gray-400 block mb-1">${_esc(_plT('tab_json'))}</label>
        <p class="text-[10px] text-gray-500 mb-1">${_esc(_plT('tab_json_hint'))}</p>
        <textarea id="cfg_pipeline" rows="10"
          class="w-full p-2 bg-gray-900 rounded border border-gray-600 text-xs text-white font-mono resize-y"></textarea>
        <p id="cfg_pipeline_err" class="text-[10px] text-red-400 mt-1 hidden"></p>
      </div>`;
    const ta = mount.querySelector('#cfg_pipeline');
    ta.addEventListener('input', () => { clearTimeout(_saveTimer); _saveTimer = setTimeout(savePipeline, 600); });
    ta.addEventListener('change', savePipeline);
    fetch('/api/pipeline_tree').then(r => r.json()).then(s => {
      ta.value = JSON.stringify(s.pipeline_tree || {}, null, 2);
      if (window.mountPipelineEditor) mountPipelineEditor();
    }).catch(() => {});
  }
  function init() {
    if (window.registerControlButton) {
      registerControlButton('ai_tools', {label: _plT('smart_tag'), onclick: 'runPipeline()', id: 'btn_smarttag',
        feature: 'ai.smarttag', variant: 'tertiary', attrs: {'data-write-gate': 'ai.smarttag'},
        title: _plT('smart_tag_tip')});
      registerControlButton('gallery_bulk', {label: _plT('smart_tag'), onclick: 'bulkPipeline()', feature: 'ai.smarttag',
        variant: 'tertiary', attrs: {'data-write-gate': 'ai.smarttag'}, title: _plT('smart_tag_bulk_tip')});
      registerControlButton('ai_tools',
        '<div id="analysis_panel" class="hidden">' +
        '<label class="block text-[10px] font-bold text-gray-400 uppercase tracking-wider mb-1">' + _esc(_plT('ai_analysis')) + '</label>' +
        '<div id="analysis_body" class="text-xs bg-gray-900 border border-gray-700 rounded p-2 space-y-2 max-h-48 overflow-y-auto"></div></div>');
    }
    document.addEventListener('module-settings-tab', ev => {
      if (ev.detail !== 'pipeline') return;
      const mount = document.getElementById('module_settings_fields_pipeline');
      if (mount && !mount.querySelector('#cfg_pipeline')) {
        const box = document.createElement('div'); mount.appendChild(box); renderTab(box);
      }
    });
  }
  if (document.readyState === 'loading') window.addEventListener('DOMContentLoaded', init);
  else init();
})();