/* Smart Tag pipeline front-end: the AI Analysis panel in the editor (the Smart Tag
   buttons and the Pipeline settings tab's JSON field are declared in module.py). */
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

// -- the AI Analysis box in the editor (Settings -> Pipeline's JSON is a declared field:
//    module.py) -----------------------------------------------------------------------
(function () {
  function init() {
    if (window.registerControlButton) {
      // Smart Tag is an action (module.py register_action: the actions module's picker)
      registerControlButton('ai_tools',
        '<div id="analysis_panel" class="hidden">' +
        '<label class="block text-[10px] font-bold text-gray-400 uppercase tracking-wider mb-1">' + _esc(_plT('ai_analysis')) + '</label>' +
        '<div id="analysis_body" class="text-xs bg-gray-900 border border-gray-700 rounded p-2 space-y-2 max-h-48 overflow-y-auto"></div></div>');
    }
  }
  if (document.readyState === 'loading') window.addEventListener('DOMContentLoaded', init);
  else init();
})();