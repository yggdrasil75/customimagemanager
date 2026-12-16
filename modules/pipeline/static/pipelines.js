/* pipelines.js - several per-photo pipelines (Settings -> Pipeline).
 *
 * window.CIMPipelines.panel(el, api, id) fills the strip under the graph editor
 * for one pipeline: its name, its scope (gallery search syntax + folder +
 * album: which photos it takes), on / off, its order among the others, its
 * mode (graph / semi / full agent), the agent's goal and step budget, the tools
 * the agent has (and why any are missing), and the agent's memory - the
 * selections of its last run, the steps that recur, and "Adopt learned graph".
 * CIMPipelines.create() asks for a name and makes one.
 *
 * Edits save themselves (a moment after a change); the Settings dialog's Save and
 * the graph's "Save pipeline" also flush whatever is still pending.
 * The graph editor (pipeline_graph.js) lists one graph per pipeline; without
 * it a picker and the same panel mount at the end of the Pipeline tab.
 */
(function () {
  "use strict";
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const toast = m => { if (window.showToast) showToast(m); };
  const T = (k, p) => _t('pipeline.ui.' + k, p);
  const btn = o => (typeof cimButton === "function") ? cimButton(o)
    : `<button type="button" id="${esc(o.id || "")}" class="px-2 py-0.5 rounded bg-blue-600 text-white text-xs">${esc(o.label)}</button>`;
  const MODES = [["graph", T("mode.graph")], ["semi", T("mode.semi")], ["full", T("mode.full")]];
  const input = "bg-gray-900 border border-gray-700 rounded px-2 py-1 text-xs text-white";

  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    return r.json().catch(() => ({ success: false, error: "HTTP " + r.status }));
  }
  async function list() {
    const d = await fetch("/api/pipelines").then(r => r.json()).catch(() => null);
    return (d && d.success && d.pipelines) || [];
  }

  /** @brief Ask for a name and create a pipeline (a copy of the default's graph). @return its id */
  async function create() {
    const name = prompt(T("new_prompt"));
    if (!name || !name.trim()) return null;
    const d = await post("/api/pipelines/save", { pipeline: { name: name.trim(), q: "", enabled: true, mode: "graph" } });
    if (!d.success) { toast(d.error || T("create_failed")); return null; }
    const made = (d.pipelines || []).find(p => p.name === name.trim());
    toast(T("created"));
    return made ? made.id : null;
  }

  function fmt(t) { return t ? new Date(t * 1000).toLocaleString() : ""; }

  // -- saving ---------------------------------------------------------------------
  // The open panel's unsaved edits: {id, body, timer}. save() flushes them; the dialog's
  // Save runs it (registerSettingsPersist) and so does the graph editor before its save.
  const pending = { id: null, body: null, timer: null };
  const AUTOSAVE_MS = 700;
  async function flush() {
    clearTimeout(pending.timer); pending.timer = null;
    if (!pending.id || !pending.body) return { ok: true };
    const id = pending.id, body = pending.body;
    pending.body = null;
    const d = await post("/api/pipelines/save", { old_id: id, pipeline: body });
    const msg = $("plp_saved");
    if (!d.success) {
      if (msg) { msg.textContent = T("not_saved", { error: d.error || T("error") }); msg.className = "text-[11px] text-red-400"; }
      return { ok: false, error: T("settings_error", { error: d.error || _t("errors.save_failed") }) };
    }
    if (msg) { msg.textContent = _t("common.saved"); msg.className = "text-[11px] text-green-400"; }
    return { ok: true, pipelines: d.pipelines };
  }
  if (window.registerSettingsPersist) window.registerSettingsPersist(flush);
  else (window._settingsPersistSteps = window._settingsPersistSteps || []).push({ fn: flush, tab: null });

  /** @brief The settings + agent strip of pipeline `id` (api: the graph editor, or null). */
  async function panel(el, api, id) {
    const all = await list();
    const p = all.find(x => x.id === id);
    if (!p) { el.innerHTML = `<p class="text-xs text-red-400">${esc(T("no_such"))}</p>`; return; }
    const isDefault = id === "default";
    const idx = all.findIndex(x => x.id === id), movable = !isDefault;
    el.className = "plp-panel";
    el.innerHTML = `
      <div class="plp-grid">
        <label>${esc(T("name"))} <input id="plp_name" class="${input}" value="${esc(p.name)}"></label>
        ${isDefault ? `<div class="text-[11px] text-gray-400 self-center">${esc(T("default_takes"))}</div>` : `
        <label title="${esc(T("q_tip"))}">${esc(T("q_label"))}
          <input id="plp_q" class="${input}" value="${esc(p.q)}" placeholder="${esc(T("q_ph"))}"></label>
        <label>${esc(T("in_folder"))} <input id="plp_folder" class="${input}" value="${esc(p.folder)}" placeholder="${esc(T("any"))}"></label>
        <label>${esc(T("in_album"))} <input id="plp_album" class="${input}" value="${esc(p.album)}" placeholder="${esc(T("any"))}"></label>`}
        <label>${esc(T("mode_label"))} <select id="plp_mode" class="${input}">${MODES.map(([v, l]) => `<option value="${v}"${p.mode === v ? " selected" : ""}>${esc(l)}</option>`).join("")}</select></label>
        <div class="flex items-end gap-2 flex-wrap">
          ${isDefault ? "" : `<label class="inline-flex items-center gap-1 text-xs text-gray-300"><input type="checkbox" id="plp_enabled"${p.enabled ? " checked" : ""}> ${esc(T("on"))}</label>`}
          <span id="plp_saved" class="text-[11px] text-gray-500">${esc(T("autosave"))}</span>
          ${movable ? btn({ id: "plp_up", label: T("earlier"), variant: "neutral", size: "xs", title: T("earlier_tip") }) : ""}
          ${movable ? btn({ id: "plp_down", label: T("later"), variant: "neutral", size: "xs" }) : ""}
          ${isDefault ? "" : btn({ id: "plp_delete", label: _t("common.delete"), variant: "danger", size: "xs" })}
        </div>
      </div>
      <div id="plp_agent_opts" class="plp-grid mt-1 ${p.mode === "graph" ? "hidden" : ""}">
        <label class="plp-wide">${esc(T("goal"))}
          <textarea id="plp_goal" rows="2" class="${input}" placeholder="${esc(T("goal_ph"))}">${esc(p.goal)}</textarea></label>
        <label title="${esc(T("min_steps_tip"))}">${esc(T("min_steps"))}
          <input id="plp_min_steps" type="number" min="0" max="30" class="${input}" value="${p.min_steps || 0}"></label>
        <label title="${esc(T("max_steps_tip"))}">${esc(T("max_steps"))}
          <input id="plp_steps" type="number" min="1" max="30" class="${input}" value="${p.max_steps}"></label>
      </div>
      <div class="text-[11px] text-gray-500 mt-1"><span id="plp_count"></span> <span id="plp_current"></span>
        <span class="ml-1">${esc(T("order", { n: idx + 1, total: all.length }))}</span></div>
      <div id="plp_agent" class="mt-1"></div>`;
    const val = k => { const e = $(k); return e ? (e.type === "checkbox" ? e.checked : e.value) : undefined; };
    $("plp_mode").addEventListener("change", () => $("plp_agent_opts").classList.toggle("hidden", val("plp_mode") === "graph"));
    // every field saves itself a moment after it changes (no button to forget)
    const collect = () => {
      const body = { name: val("plp_name"), mode: val("plp_mode"), goal: val("plp_goal"), max_steps: val("plp_steps"), min_steps: val("plp_min_steps") };
      if (!isDefault) Object.assign(body, { q: val("plp_q"), folder: val("plp_folder"), album: val("plp_album"), enabled: val("plp_enabled") });
      return body;
    };
    const changed = () => {
      if (pending.id && pending.id !== id) flush();      // another pipeline's edits first
      pending.id = id; pending.body = collect();
      const msg = $("plp_saved"); if (msg) { msg.textContent = _t("common.saving"); msg.className = "text-[11px] text-gray-400"; }
      clearTimeout(pending.timer);
      pending.timer = setTimeout(async () => {
        const nameBefore = p.name;
        const r = await flush();
        // a rename shows in the graph picker
        if (r.ok && api && api.reloadSources && val("plp_name") !== nameBefore) { p.name = val("plp_name"); api.reloadSources("photo:" + id); }
        if (r.ok) countScope();
      }, AUTOSAVE_MS);
    };
    el.querySelectorAll("input, select, textarea").forEach(f => {
      f.addEventListener(f.tagName === "SELECT" || f.type === "checkbox" ? "change" : "input", changed);
    });
    const move = async dir => {
      const ids = all.map(x => x.id).filter(x => x !== "default");
      const i = ids.indexOf(id), j = i + dir;
      if (j < 0 || j >= ids.length) return;
      [ids[i], ids[j]] = [ids[j], ids[i]];
      const d = await post("/api/pipelines/order", { ids });
      if (!d.success) { toast(d.error || T("reorder_failed")); return; }
      if (api && api.open) api.open("photo:" + id); else panel(el, api, id);
    };
    if ($("plp_up")) $("plp_up").addEventListener("click", () => move(-1));
    if ($("plp_down")) $("plp_down").addEventListener("click", () => move(1));
    if ($("plp_delete")) $("plp_delete").addEventListener("click", async () => {
      if (!confirm(T("delete_confirm", { name: p.name }))) return;
      const d = await post("/api/pipelines/delete", { id });
      if (!d.success) { toast(d.error || _t("errors.delete_failed")); return; }
      if (api && api.open) api.open("photo:default"); else mountStandalone();
    });
    // how many photos it takes, and where the open photo goes
    const countScope = () => fetch("/api/pipelines/match?counts=1" + (window.currentFile ? "&filename=" + encodeURIComponent(window.currentFile) : ""))
      .then(r => r.json()).then(m => {
        if (!m || !m.success) return;
        const c = (m.counts || {})[id];
        if ($("plp_count")) $("plp_count").textContent = isDefault ? "" : (typeof c === "number" ? T("scope_count", { n: c }) : T("scope_error", { error: c }));
        if (m.pipeline && $("plp_current")) $("plp_current").textContent = T("open_goes_to", { name: m.pipeline.name });
      }).catch(() => {});
    countScope();
    renderAgent(id, api, p);
  }

  /** @brief The agent's memory: last run's selections, recurring steps, adopt / forget. */
  async function renderAgent(id, api, p) {
    const box = $("plp_agent"); if (!box) return;
    const d = await fetch("/api/pipelines/agent?id=" + encodeURIComponent(id)).then(r => r.json()).catch(() => null);
    if (!d || !d.success) return;
    const t = d.tools || { available: {}, missing: {} };
    const tools = `<details class="mt-1"><summary class="text-[11px] text-gray-500 cursor-pointer">${esc(T("tools", { n: Object.keys(t.available).length }))}${
        Object.keys(t.missing).length ? `, <span class="text-amber-300">${esc(T("tools_missing", { n: Object.keys(t.missing).length }))}</span>` : ""}</summary>
      <ul class="text-[11px] pl-4">${Object.entries(t.available).map(([k, v]) => `<li><b>${esc(k)}</b> <span class="text-gray-500">${esc(v)}</span></li>`).join("")}
      ${Object.entries(t.missing).map(([k, v]) => `<li class="text-amber-300"><b>${esc(k)}</b>: ${esc(T("missing", { why: v }))}</li>`).join("")}</ul></details>`;
    if (!d.runs) {
      box.innerHTML = p.mode === "graph" ? "" : tools + `<p class="text-[11px] text-gray-500">${esc(T("agent_not_run"))}</p>`;
      return;
    }
    const steps = (d.last_history || []).map((h, i) => `<li><b>${esc(h.tool)}</b> <span class="text-gray-500">${esc(JSON.stringify(h.params || {}))}</span>
        ${h.why ? `<span class="text-gray-400">- ${esc(h.why)}</span>` : ""}<div class="text-gray-500 truncate">${esc(h.result || "")}</div></li>`).join("");
    const rec = (d.recurring || []).map(r => `<span class="plp-chip">${esc(r.tool)}${r.label ? ": " + esc(r.label) : ""} x${r.runs}</span>`).join("");
    box.innerHTML = `
      <div class="flex items-center gap-2 flex-wrap">
        <span class="text-xs font-bold text-sky-300">${esc(T("agent"))}</span>
        <span class="text-[11px] text-gray-400">${esc(T("agent_runs", { n: d.runs, path: d.last_run.rel_path, when: fmt(d.last_run.at) }))}
          ${esc(T("agent_learned", { n: (d.learned_steps || []).length }))}</span>
        ${btn({ id: "plp_adopt", label: T("adopt"), variant: "ok", size: "xs", title: T("adopt_tip") })}
        ${btn({ id: "plp_forget", label: T("forget"), variant: "neutral", size: "xs", title: T("forget_tip") })}
      </div>
      ${rec ? `<div class="mt-1 text-[11px]"><span class="text-gray-500">${esc(T("recur"))}</span> ${rec}</div>` : ""}
      ${tools}
      <details class="mt-1"><summary class="text-[11px] text-gray-500 cursor-pointer">${esc(T("last_selections", { n: (d.last_history || []).length }))}</summary>
        <ol class="text-[11px] list-decimal pl-5 space-y-0.5">${steps}</ol></details>`;
    $("plp_adopt").addEventListener("click", async () => {
      if (!confirm(T("adopt_confirm"))) return;
      const r = await post("/api/pipelines/adopt", { id });
      if (!r.success) { toast(r.error || T("adopt_failed")); return; }
      toast(T("adopted"));
      if (api && api.open) api.open("photo:" + id);
    });
    $("plp_forget").addEventListener("click", async () => {
      if (!confirm(T("forget_confirm"))) return;
      await post("/api/pipelines/forget", { id });
      renderAgent(id, api, p);
    });
  }

  /** @brief Without the graph editor: a picker and the panel at the end of the Pipeline tab. */
  async function mountStandalone(pick) {
    const host = $("module_settings_fields_pipeline"); if (!host) return;
    let el = $("plp_standalone");
    if (!el) {
      el = document.createElement("section");
      el.id = "plp_standalone";
      el.className = "mt-3 pt-3 border-t border-gray-700";
      host.prepend(el);
    }
    const all = await list();
    const cur = pick || (all[0] && all[0].id) || "default";
    el.innerHTML = `<div class="flex items-center gap-2 mb-1"><span class="text-sm font-bold text-amber-300">${esc(T("per_photo"))}</span>
        <select id="plp_pick" class="${input}">${all.map(p => `<option value="${esc(p.id)}"${p.id === cur ? " selected" : ""}>${esc(p.name)}</option>`).join("")}</select>
        ${btn({ id: "plp_new", label: T("new"), variant: "secondary", size: "xs" })}</div><div id="plp_body"></div>`;
    $("plp_pick").addEventListener("change", e => mountStandalone(e.target.value));
    $("plp_new").addEventListener("click", async () => { const nid = await create(); if (nid) mountStandalone(nid); });
    panel($("plp_body"), null, cur);
  }
  document.addEventListener("module-settings-tab", ev => {
    if (ev.detail === "pipeline" && !window.CIMPipelineGraph) setTimeout(() => mountStandalone(), 0);
  });

  window.CIMPipelines = { panel, create, list, flush };
})();