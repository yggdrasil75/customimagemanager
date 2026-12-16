/* library_pipeline.js - running the library pipeline, its plan, and its graph.
 *
 * Running it: "Library pipeline" in the Review tab's actions plans over the whole
 * library, "Auto albums" in the gallery bulk bar over the selection. The plan is
 * pending work, so it shows as the first section of the Review tab until it is
 * applied: every proposed album / tag / move / per-photo run with its dates,
 * places, people and sample thumbnails, ticked entries applied with one click.
 *
 * Editing it: it is the "library" task pipeline (modules/task_pipeline), drawn on
 * the pipeline graph editor in Settings -> Pipeline with the other task pipelines;
 * this module's plan panel sits under that canvas (TaskPipelinePanels.library), and
 * Preview there runs the graph on screen, unsaved changes included. Without the
 * graph editor the panel still mounts at the end of the Pipeline tab.
 */
(function () {
  "use strict";
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const toast = m => { if (window.showToast) showToast(m); };
  const btn = o => (typeof cimButton === "function") ? cimButton(o)
    : `<button type="button" id="${esc(o.id || "")}" class="px-2 py-0.5 rounded bg-blue-600 text-white text-xs">${esc(o.label)}</button>`;
  const thumb = rel => `/api/thumb/${encodeURIComponent(rel)}${window.CIM_THUMB_V ? "?v=" + window.CIM_THUMB_V : ""}`;
  const T = (k, p) => _t("library_pipeline.ui." + k, p);
  const OPS = { album: T("op.album"), tag: T("op.tag"), move: T("op.move"), photo: T("op.photo") };
  const POLL_MS = 1500;

  const S = { el: null, api: null, run: null, state: {}, timer: null, picked: new Set() };

  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
                                 body: JSON.stringify(body || {}) });
    return r.json().catch(() => ({ success: false, error: "HTTP " + r.status }));
  }

  /** @brief The graph editor's id of this pipeline (a task pipeline). */
  const SOURCE = "task:library";

  // -- the run panel ---------------------------------------------------------------
  /** @brief Build the panel into `el`; `api` is the graph editor (for the graph on screen). */
  function mountPanel(el, api) {
    S.el = el; S.api = api || null;
    el.className = "lp-panel";
    el.innerHTML = `
      <div class="flex flex-wrap items-center gap-2">
        <span class="text-xs font-bold text-sky-300">${esc(T("plan"))}</span>
        ${btn({ id: "lp_preview", label: T("preview"), variant: "primary", size: "xs", title: T("preview_tip") })}
        ${btn({ id: "lp_apply", label: T("apply_ticked"), variant: "ok", size: "xs", title: T("apply_ticked_tip") })}
        ${btn({ id: "lp_apply_all", label: T("apply_all"), variant: "warn", size: "xs" })}
        ${btn({ id: "lp_cancel", label: _t("common.cancel"), variant: "neutral", size: "xs" })}
        <span id="lp_state" class="text-[11px] text-gray-400"></span>
        <span id="lp_flags" class="text-[11px] text-gray-500 ml-auto"></span>
        ${api ? "" : btn({ id: "lp_edit", label: T("edit_graph"), variant: "neutral", size: "xs", title: T("edit_graph_tip"), attrs: { "data-gate-keep": "1" } })}
      </div>
      <details id="lp_log_box" class="mt-1"><summary class="text-[11px] text-gray-500 cursor-pointer">${esc(T("run_log"))}</summary>
        <pre id="lp_log" class="text-[10px] text-gray-400 whitespace-pre-wrap max-h-32 overflow-y-auto"></pre></details>
      <div id="lp_plan" class="mt-1"></div>`;
    $("lp_preview").addEventListener("click", preview);
    $("lp_apply").addEventListener("click", () => apply([...S.picked]));
    $("lp_apply_all").addEventListener("click", () => apply(null));
    $("lp_cancel").addEventListener("click", async () => { await post("/api/library_pipeline/cancel"); refresh(); });
    if ($("lp_edit")) $("lp_edit").addEventListener("click", open);
    $("lp_plan").addEventListener("change", ev => {
      const cb = ev.target.closest("[data-lp-pick]");
      if (cb) { if (cb.checked) S.picked.add(+cb.dataset.lpPick); else S.picked.delete(+cb.dataset.lpPick); }
      const all = ev.target.closest("#lp_pick_all");
      if (all) {
        S.picked = new Set(all.checked ? pickable().map(e => e.id) : []);
        S.el.querySelectorAll("[data-lp-pick]").forEach(c => { c.checked = S.picked.has(+c.dataset.lpPick); });
      }
    });
    refresh();
  }

  function pickable() {
    const run = S.run; if (!run) return [];
    return (run.plan || []).filter(e => !e.blocked && !(run.applied || {})[String(e.id)]);
  }

  async function preview() {
    const body = {};
    if (S.api && S.api.current && S.api.current() === SOURCE && S.api.graph()) body.graph = S.api.graph();
    const d = await post("/api/library_pipeline/run", body);
    if (!d.success) { toast(d.error || T("start_failed")); return; }
    S.picked = new Set();
    refresh(d.run_id);
  }

  async function apply(ids) {
    if (!S.run) return;
    if (ids && !ids.length) { toast(T("tick_first")); return; }
    const n = ids ? ids.length : pickable().length;
    if (!confirm(_tn("library_pipeline.ui.apply_confirm", n))) return;
    const d = await post("/api/library_pipeline/apply", { run_id: S.run.id, ids });
    if (!d.success) { toast(d.error || T("apply_failed")); return; }
    refresh(S.run.id);
  }

  /** @brief Fetch the status (and the run), redraw, keep polling while something runs. */
  async function refresh(runId) {
    if (S.timer) { clearTimeout(S.timer); S.timer = null; }
    if (!S.el || !document.body.contains(S.el)) return;
    let d;
    try { d = await fetch("/api/library_pipeline/status" + (runId ? "?run_id=" + runId : "")).then(r => r.json()); }
    catch (e) { return; }
    if (!d || !d.success) return;
    S.state = d.state || {};
    if (d.run) S.run = d.run;
    draw(d);
    if (S.state.running) S.timer = setTimeout(() => refresh(S.state.run_id || runId), POLL_MS);
    else if (S.wasRunning) {
      refreshCount();
      // the Review section was mounted mid-run: redraw the pane with the finished plan
      if (S.el.closest("#review_pane_list") && typeof loadReviewPane === "function") { S.wasRunning = false; loadReviewPane(); return; }
    }
    S.wasRunning = !!S.state.running;
  }

  function fmtDate(t) { return t ? new Date(t * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }) : ""; }

  function draw(d) {
    const st = S.state, run = S.run;
    $("lp_state").textContent = st.running ? `${st.phase}... ${st.progress || ""}`
      : run ? T("run_state", { id: run.id, status: run.status, finished: run.finished ? ", " + new Date(run.finished * 1000).toLocaleString() : "" }) : T("no_run");
    $("lp_flags").innerHTML = `LLM ${d.llm ? `<span class="text-green-400">${esc(T("llm_on"))}</span>` : `<span class="text-amber-300">${esc(T("llm_off"))}</span>`}
      | ${esc(T("automatic", { mode: d.auto }))} | ${esc(T(d.allow_moves ? "moves_allowed" : "moves_off"))}`;
    ["lp_preview", "lp_apply", "lp_apply_all"].forEach(id => { const b = $(id); if (b) b.disabled = !!st.running; });
    $("lp_log").textContent = (run && run.log || []).join("\n");
    const plan = (run && run.plan) || [];
    const box = $("lp_plan");
    if (!plan.length) {
      box.innerHTML = run && run.status !== "running" ? `<p class="text-[11px] text-gray-500 mt-1">${esc(T("plan_empty"))}</p>` : "";
      return;
    }
    const applied = run.applied || {};
    const rows = plan.map(e => {
      const f = e.facts || {};
      const res = applied[String(e.id)];
      const where = [...(f.cities || []).slice(0, 2), ...(f.countries || []).slice(0, 1)].join(", ");
      const when = f.start ? (fmtDate(f.start) + (f.end && f.days > 1 ? " - " + fmtDate(f.end) : "")) : "";
      const target = e.op === "album" ? esc(e.album) : e.op === "tag" ? esc(T("target_tag", { tag: e.tag })) : e.op === "move" ? esc(T("target_move", { folder: e.folder })) : esc(T("target_context"));
      const state = res ? (res.ok ? `<span class="text-green-400" title="${esc(JSON.stringify(res))}">${esc(T("done"))}${res.album && res.album !== e.album ? ": " + esc(res.album) : ""}</span>`
                                 : `<span class="text-red-400" title="${esc(res.error || "")}">${esc(_t("errors.failed"))}</span>`)
        : e.blocked ? `<span class="text-amber-300" title="${esc(e.blocked)}">${esc(T("blocked"))}</span>` : "";
      const pick = (res || e.blocked) ? "" : `<input type="checkbox" data-lp-pick="${e.id}" ${S.picked.has(e.id) ? "checked" : ""}>`;
      return `<tr class="border-b border-gray-800 align-top">
        <td class="py-1 pr-1">${pick}</td>
        <td class="py-1 pr-2 whitespace-nowrap"><span class="lp-op lp-op-${esc(e.op)}">${esc(OPS[e.op] || e.op)}</span></td>
        <td class="py-1 pr-2"><div class="font-bold text-gray-200">${esc(e.name)} <span class="font-normal text-gray-500">${target !== esc(e.name) ? target : ""}</span></div>
          <div class="text-gray-500">${e.facts ? `${esc(T("n_files", { n: f.count }))}${when ? " | " + esc(when) : ""}${where ? " | " + esc(where) : ""}${(f.people || []).length ? " | " + esc(f.people.join(", ")) : ""}` : ""}</div>
          ${e.description ? `<div class="text-gray-400">${esc(e.description)}</div>` : ""}
          ${e.reason ? `<div class="text-gray-600 italic">${esc(e.reason)}</div>` : ""}</td>
        <td class="py-1 pr-2"><div class="lp-thumbs">${(e.samples || []).map(r => `<img loading="lazy" src="${thumb(r)}" title="${esc(r)}" alt="">`).join("")}</div></td>
        <td class="py-1 whitespace-nowrap">${state}</td></tr>`;
    }).join("");
    box.innerHTML = `<table class="w-full text-[11px]"><thead class="text-gray-500"><tr>
        <th class="text-left"><input type="checkbox" id="lp_pick_all" title="${esc(T("tick_all"))}"></th><th class="text-left">${esc(T("col_action"))}</th>
        <th class="text-left">${esc(T("col_group"))}</th><th class="text-left">${esc(T("col_samples"))}</th><th></th></tr></thead><tbody>${rows}</tbody></table>`;
  }

  // -- registration ----------------------------------------------------------------------
  // the plan panel under the "library" task pipeline's canvas
  (window.TaskPipelinePanels = window.TaskPipelinePanels || {}).library = (el, api) => mountPanel(el, api);

  // No graph editor (pipeline_graph off): the panel goes at the end of the Pipeline tab.
  document.addEventListener("module-settings-tab", ev => {
    if (ev.detail !== "pipeline" || window.CIMPipelineGraph) return;
    setTimeout(() => {
      const host = $("module_settings_fields_pipeline"); if (!host) return;
      let el = $("lp_standalone");
      if (!el) {
        el = document.createElement("section");
        el.id = "lp_standalone";
        el.className = "mt-3 pt-3 border-t border-gray-700";
        host.appendChild(el);
        el.insertAdjacentHTML("beforebegin", `<h3 class="text-sm font-bold text-amber-300 mt-3">${esc(T("title"))}</h3>`);
      }
      mountPanel(el, null);
    }, 0);
  });

  /** @brief Open Settings -> Pipeline on the library task pipeline (the gallery's "Organise library" entry). */
  async function open() {
    if (window.CIMPipelineGraph) window.CIMPipelineGraph.select(SOURCE);
    if (typeof openSettings === "function") await openSettings("module_pipeline");
    const tab = document.querySelector('.settings-tab[data-settings-tab="module_pipeline"]');
    if (tab) tab.click();
  }
  /** @brief Plan over the whole library (Review) or the selection (bulk bar), then show
   *  the plan where it is reviewed: the Review tab. */
  async function runOn(files) {
    const body = files ? { files } : {};
    const d = await post("/api/library_pipeline/run", body);
    if (!d.success) { toast(d.error || T("start_lp_failed")); return; }
    toast(files ? T("planning_files", { n: files.length }) : T("planning_library"));
    if (typeof setPane === "function") setPane("review");
    if (typeof loadReviewPane === "function") loadReviewPane();
  }
  function runLibrary() { return runOn(null); }
  function runSelection() {
    const sel = window.selectedFiles ? [...window.selectedFiles] : [];
    if (!sel.length) { toast(T("select_files")); return; }
    return runOn(sel);
  }
  function refreshCount() { if (typeof refreshReviewCount === "function") refreshReviewCount(); }

  /** @brief The plan as a Review section: shown while a run goes or while it has entries left. */
  async function reviewSection(box) {
    let d;
    try { d = await fetch("/api/library_pipeline/status").then(r => r.json()); } catch (e) { return 0; }
    if (!d || !d.success) return 0;
    const run = d.run, st = d.state || {};
    const left = run ? (run.plan || []).filter(e => !e.blocked && !(run.applied || {})[String(e.id)]).length : 0;
    if (!st.running && !(run && run.status === "planned" && left)) return 0;
    box.className = "mb-3";
    box.innerHTML = `<div class="text-xs text-sky-300 font-bold mb-1">${esc(T("title"))} | ${esc(st.running ? T("running") : T("proposed", { n: left }))}</div>`;
    const el = document.createElement("div");
    box.appendChild(el);
    mountPanel(el, null);
    return st.running ? 1 : left;
  }

  // the Review and bulk-bar buttons are declared in module.py (web_call runLibrary / runSelection)
  if (window.registerReviewSection) window.registerReviewSection(reviewSection);
  else (window._reviewSections = window._reviewSections || []).push(reviewSection);

  window.CIMLibraryPipeline = { refresh, mountPanel, open, runLibrary, runSelection, reviewSection };
})();