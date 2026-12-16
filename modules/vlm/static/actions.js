/* AI actions (vlm module): the comic reader's "Run AI" picker (the bulk Run AI and the
   settings tab's actions editor are declared in module.py). */
(function () {
  const T = (k, p) => _t('vlm.ui.' + k, p);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  let actions = [];

  async function refresh() {
    try {
      const d = await fetch('/api/ai_actions').then(r => r.json());
      actions = d.actions || [];
    } catch (e) { actions = []; }
    fillSelects();
  }
  window.aiActionsRefresh = refresh;

  function fillSelects() {
    document.querySelectorAll('select[data-ai-actions]').forEach(sel => {
      const prev = sel.value;
      sel.innerHTML = '';
      actions.forEach(a => { const o = document.createElement('option'); o.value = a.id; o.text = a.name; sel.appendChild(o); });
      if (prev && [...sel.options].some(o => o.value === prev)) sel.value = prev;
    });
  }

  function visibleSelect(selId) {
    // The bulk bar exists in both the pane and the fullscreen modal; use the
    // one the user can see.
    const all = [...document.querySelectorAll('#' + selId)];
    return all.find(el => el.offsetParent !== null) || all[0];
  }
  async function bulkRun(selId, files, what) {
    const sel = visibleSelect(selId);
    const aid = sel && sel.value;
    if (!aid) { alert(T('no_action')); return false; }
    const name = sel.selectedOptions[0]?.text || T('ai');
    showToast(T('running', { name, n: files.length, what: T(what + '_word') }));
    const d = await fetch('/api/bulk_llm', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filenames: files, action_id: aid }) }).then(r => r.json());
    if (d.success) {
      showToast(T('applied', { name, applied: d.applied, done: d.done, what: T(what + '_word'),
        errors: d.errors.length ? T('errors', { n: d.errors.length }) : '' }));
      return true;
    }
    alert(T('run_failed', { error: d.error || '' }));
    return false;
  }
  window.comicRunAI = async function () {
    if (typeof comicState === 'undefined' || !comicState.pages.length) return;
    await refresh();                       // the actions as saved now (Settings may have changed them)
    if (await bulkRun('comic_action_select', comicState.pages, 'pages')) showToast(T('open_page'));
  };

  // the actions editor in the settings tab is a declared rows field (module.py)

  // -- wiring ---------------------------------------------------------------
  function init() {
    if (window.registerControlButton) {
      // One wrapper element: an area appends the registration's first element only.
      // Run AI on the selection is declared in module.py (host.add_button with its options)
      registerControlButton('comic_tools',
        '<span class="inline-flex items-center gap-1" data-feature="ai.llm" data-write-gate="ai.llm">' +
        '<select id="comic_action_select" data-ai-actions data-feature="ai.llm" title="' + esc(T('comic_select_tip')) + '" ' +
        'class="text-xs bg-gray-700 text-white rounded border border-gray-600 px-1 py-1 max-w-[130px]"></select>' +
        cimButton({label: T('run_ai'), onclick: 'comicRunAI()', feature: 'ai.llm', variant: 'warn',
                   title: T('comic_run_tip')}) + '</span>');
    }
    refresh();
  }
  if (document.readyState === 'loading') window.addEventListener('DOMContentLoaded', init);
  else init();
})();