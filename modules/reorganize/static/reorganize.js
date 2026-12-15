/* Reorganize module front-end.
 *
 * Fills the Settings -> Reorganize pane: one template per library (music, books,
 * movies, tv: relative to the library's folder, empty = leave it alone), the
 * per-kind templates of "Photos and other files", a live example (the first files
 * of the chosen scope rendered through /preview), a scope picker (one library,
 * every library, current folder, current search), Preview
 * (from -> to table), Run (confirm, dry-run toggle) with progress polled from
 * /status, Cancel and Undo last run. Also a "Reorganize selected" button in the
 * gallery bulk bar. */
(function () {
  const TAB = "reorganize";
  const KINDS = ["image", "video", "audio", "book"];
  const esc = (s) => (window._esc ? _esc(s) : String(s == null ? "" : s));
  const $ = (id) => document.getElementById(id);
  const T = (k, p) => _t("reorganize.ui." + k, p);
  let templates = {}, defaults = {}, tokens = [], filters = [];
  let libraries = [], libTemplates = {}, libDefaults = {};
  let pollTimer = null, debounce = null;

  /** @brief JSON POST with the core's CSRF handling (fetch is wrapped by the auth script). */
  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
                                 body: JSON.stringify(body || {}) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok && !j.error) j.error = `HTTP ${r.status}`;
    return j;
  }

  /** @brief The scope body for /preview and /run from the pane's picker. */
  function scopeBody() {
    const sel = $("reorg_scope");
    const q = (window.galleryQuery ? galleryQuery() : {}) || {};
    const v = sel ? sel.value : "all";
    if (v === "folder") return { folder: q.folder || "" };
    if (v === "search") return { q: q.q || "", folder: q.folder || "" };
    if (v.startsWith("lib:")) return { library: v.slice(4) };
    return {};
  }

  /** @brief The template values as currently typed (unsaved edits included). */
  function typedTemplates() {
    const out = {};
    for (const k of KINDS) {
      const inp = $("reorg_tpl_" + k);
      out[k] = inp ? inp.value : (templates[k] || "");
    }
    out.libraries = {};
    for (const l of libraries) {
      if (l.id === "photos") continue;
      const inp = $("reorg_lib_" + l.id);
      out.libraries[l.id] = inp ? inp.value : (libTemplates[l.id] || "");
    }
    return out;
  }

  /** @brief Re-render the example lines under the template fields (debounced). */
  function scheduleExamples() {
    clearTimeout(debounce);
    debounce = setTimeout(renderExamples, 350);
  }

  async function renderExamples() {
    const box = $("reorg_examples");
    if (!box) return;
    const j = await post("/api/reorganize/preview", Object.assign({ limit: 3, templates: typedTemplates() }, scopeBody()));
    if (!j.success) { box.textContent = j.error || T("preview_failed"); return; }
    if (!j.items.length) { box.textContent = T("no_files"); return; }
    box.innerHTML = j.items.map((it) =>
      `<div class="font-mono text-[11px] truncate" title="${esc(it.from)} -> ${esc(it.to)}">` +
      `<span class="text-gray-500">${esc(it.from)}</span> <span class="text-gray-600">-&gt;</span> ` +
      `<span class="${it.changed ? "text-gray-200" : "text-gray-500"}">${esc(it.to)}</span>` +
      (it.reason ? ` <span class="text-gray-500">(${esc(it.reason)})</span>` : "") + `</div>`).join("");
  }

  /** @brief The from -> to table for the chosen scope (first 500). */
  async function preview() {
    const out = $("reorg_preview");
    if (!out) return;
    out.innerHTML = `<div class="text-xs text-gray-500">${esc(T("computing"))}</div>`;
    const j = await post("/api/reorganize/preview", Object.assign({ limit: 500, templates: typedTemplates() }, scopeBody()));
    if (!j.success) { out.innerHTML = `<div class="text-xs text-red-400">${esc(j.error || T("preview_failed"))}</div>`; return; }
    const rows = j.items.map((it) => {
      const mark = it.reason === "collision" ? `<span class="text-amber-400" title="${esc(T("collision"))}">!</span>`
        : it.changed ? '<span class="text-green-400">*</span>' : '<span class="text-gray-600">=</span>';
      return `<tr class="${it.changed ? "" : "text-gray-500"}"><td class="pr-2 align-top">${mark}</td>` +
        `<td class="pr-3 font-mono text-[11px] break-all">${esc(it.from)}</td>` +
        `<td class="font-mono text-[11px] break-all">${esc(it.to)}` +
        (it.reason ? ` <span class="text-gray-500">(${esc(it.reason)})</span>` : "") + `</td></tr>`;
    });
    out.innerHTML = `<div class="text-xs text-gray-400 mb-1">${esc(T("would_move", { n: j.changed, total: j.total }))}` +
      (j.total >= 500 ? esc(T("first_500")) : "") + `</div>` +
      `<table class="w-full text-left text-xs"><tbody>${rows.join("")}</tbody></table>`;
  }

  /** @brief Start a run for the chosen scope after a confirmation. */
  async function run() {
    const dry = $("reorg_dry") ? $("reorg_dry").checked : true;
    if (!confirm(T(dry ? "dry_confirm" : "run_confirm"))) return;
    const j = await post("/api/reorganize/run", Object.assign({ dry_run: dry }, scopeBody()));
    if (!j.success) { if (window.showToast) showToast(j.error || T("run_failed")); return; }
    startPolling();
  }

  async function cancel() { await post("/api/reorganize/cancel", {}); }

  async function undo() {
    if (!confirm(T("undo_confirm"))) return;
    const j = await post("/api/reorganize/undo", {});
    if (window.showToast) showToast(j.success ? T("restored", { n: j.restored, skipped: j.skipped }) : (j.error || T("undo_failed")));
    if (j.success && window.loadGallery) loadGallery();
  }

  /** @brief Poll /status while a run is in progress and show the progress line. */
  function startPolling() {
    clearInterval(pollTimer);
    pollTimer = setInterval(pollStatus, 1000);
    pollStatus();
  }

  async function pollStatus() {
    const line = $("reorg_progress");
    const r = await fetch("/api/reorganize/status").then((x) => x.json()).catch(() => null);
    if (!r || !line) { clearInterval(pollTimer); return; }
    const errs = (r.errors || []).length;
    if (r.running) {
      line.textContent = T(r.dry_run ? "running_dry" : "running", { done: r.done, total: r.total, moved: r.moved, skipped: r.skipped }) + (errs ? T("n_errors", { n: errs }) : "");
    } else {
      clearInterval(pollTimer);
      const l = r.last_run;
      line.textContent = l ? T(l.dry_run ? "last_dry" : "last", { moved: l.moved, skipped: l.skipped, errors: l.errors }) + (l.cancelled ? T("cancelled") : "") : T("no_run");
      if (errs) line.textContent += " - " + (r.errors || []).slice(0, 3).map((e) => `${e.from}: ${e.error}`).join("; ");
      if (l && !l.dry_run && window.loadGallery) loadGallery();
    }
    const c = $("reorg_cancel"); if (c) c.disabled = !r.running;
  }

  /** @brief Build the pane: template fields, examples, scope, actions. */
  async function render() {
    const pane = $("settings_pane_module_" + TAB);
    if (!pane) return;
    const info = await fetch("/api/reorganize/tokens").then((r) => r.json()).catch(() => null);
    if (!info || !info.success) return;
    templates = info.templates; defaults = info.defaults; tokens = info.tokens; filters = info.filters;
    libraries = info.libraries || []; libTemplates = info.library_templates || {}; libDefaults = info.library_defaults || {};
    let box = $("reorg_pane");
    if (!box) {
      box = document.createElement("div"); box.id = "reorg_pane"; box.className = "space-y-3 text-xs text-gray-300";
      pane.insertBefore(box, pane.firstChild);
    }
    const tplInput = (id, val, reset, label, ph) =>
      `<label class="block"><div class="font-bold mb-1">${esc(label)}` +
      `<button type="button" class="text-[10px] text-sky-400 hover:text-sky-300 ml-2" data-reset="${reset}">${esc(T("reset"))}</button></div>` +
      `<input id="${id}" type="text" class="w-full bg-gray-900 border border-gray-700 rounded px-2 py-1 font-mono" ` +
      `placeholder="${esc(ph || "")}" value="${esc(val || "")}"></label>`;
    const libFields = libraries.filter((l) => l.id !== "photos").map((l) =>
      tplInput("reorg_lib_" + l.id, libTemplates[l.id], "lib:" + l.id, T("library_template", { library: l.label }), T("library_off"))).join("");
    const photos = libraries.find((l) => l.id === "photos");
    const fields = KINDS.map((k) =>
      `<label class="block"><div class="font-bold mb-1">${esc(T("template", { kind: _t("reorganize.ui.kind." + k, null, k) }))}` +
      `<button type="button" class="text-[10px] text-sky-400 hover:text-sky-300 ml-2" data-reset="${k}">${esc(T("reset"))}</button></div>` +
      `<input id="reorg_tpl_${k}" type="text" class="w-full bg-gray-900 border border-gray-700 rounded px-2 py-1 font-mono" value="${esc(templates[k] || "")}"></label>`).join("");
    box.innerHTML =
      `<p class="text-[11px] text-gray-500">${T("help", { tokens: tokens.map((t) => `<code>{${esc(t)}}</code>`).join(" "),
        filters: filters.map((f) => `<code>|${esc(f)}</code>`).join(" "), name: "<code>{name}</code>", ext: "<code>{ext}</code>" })}</p>` +
      (libFields ? `<div class="space-y-2"><div class="text-[11px] text-gray-500">${esc(T("libraries_help"))}</div>${libFields}</div>` : "") +
      (photos ? `<div class="font-bold text-gray-200 pt-1">${esc(photos.label)}</div>` : "") +
      fields +
      `<div><div class="font-bold mb-1">${esc(T("example"))}</div><div id="reorg_examples" class="space-y-0.5"></div></div>` +
      `<div class="flex flex-wrap items-center gap-2">` +
      `<label>${esc(T("scope"))} <select id="reorg_scope" class="bg-gray-900 border border-gray-700 rounded px-2 py-1 ml-1">` +
      libraries.map((l) => `<option value="lib:${esc(l.id)}">${esc(T("scope_one_library", { library: l.label }))}</option>`).join("") +
      `<option value="all">${esc(T("scope_library"))}</option><option value="folder">${esc(T("scope_folder"))}</option><option value="search">${esc(T("scope_search"))}</option></select></label>` +
      `<label><input id="reorg_dry" type="checkbox"> ${esc(T("dry_run"))}</label>` +
      cimButton({ label: T("preview"), id: "reorg_preview_btn", variant: "secondary" }) +
      `<span class="contents" data-write-gate="reorganize">` +
      cimButton({ label: T("run"), id: "reorg_run_btn", variant: "primary" }) +
      cimButton({ label: _t("common.cancel"), id: "reorg_cancel", variant: "neutral" }) +
      cimButton({ label: T("undo"), id: "reorg_undo", variant: "warn" }) + `</span>` +
      `</div>` +
      `<div id="reorg_progress" class="text-xs text-gray-400"></div>` +
      `<div id="reorg_preview" class="max-h-80 overflow-y-auto"></div>`;
    $("reorg_dry").checked = info.dry_run_default !== false;
    for (const k of KINDS) {
      const inp = $("reorg_tpl_" + k);
      inp.addEventListener("input", () => { if (window.queueSetting) queueSetting("reorganize_template_" + k, inp.value); scheduleExamples(); });
    }
    const saveLibs = () => { if (window.queueSetting) queueSetting("reorganize_library_templates", typedTemplates().libraries); };
    for (const l of libraries) {
      const inp = $("reorg_lib_" + l.id);
      if (inp) inp.addEventListener("input", () => { saveLibs(); scheduleExamples(); });
    }
    $("reorg_scope").addEventListener("change", scheduleExamples);
    box.querySelectorAll("[data-reset]").forEach((b) => b.addEventListener("click", () => {
      const k = b.dataset.reset;
      const inp = k.startsWith("lib:") ? $("reorg_lib_" + k.slice(4)) : $("reorg_tpl_" + k);
      inp.value = (k.startsWith("lib:") ? libDefaults[k.slice(4)] : defaults[k]) || "";
      inp.dispatchEvent(new Event("input"));
    }));
    $("reorg_preview_btn").addEventListener("click", preview);
    $("reorg_run_btn").addEventListener("click", run);
    $("reorg_cancel").addEventListener("click", cancel);
    $("reorg_undo").addEventListener("click", undo);
    renderExamples();
    pollStatus();
  }

  /** @brief Gallery bulk bar: preview + run for the selected files. */
  window.reorganizeSelected = async function () {
    const files = [...(window.selectedFiles || [])];
    if (!files.length) { if (window.showToast) showToast(_t("errors.nothing_selected")); return; }
    const j = await post("/api/reorganize/preview", { filenames: files });
    if (!j.success) { if (window.showToast) showToast(j.error || T("preview_failed")); return; }
    const moving = j.items.filter((i) => i.changed);
    if (!moving.length) { if (window.showToast) showToast(T("in_place")); return; }
    const sample = moving.slice(0, 5).map((i) => `${i.from} -> ${i.to}`).join("\n");
    if (!confirm(T("move_confirm", { n: moving.length, total: files.length }) + `\n\n${sample}${moving.length > 5 ? "\n..." : ""}`)) return;
    const r = await post("/api/reorganize/run", { filenames: files, dry_run: false });
    if (!r.success) { if (window.showToast) showToast(r.error || T("run_failed")); return; }
    if (window.showToast) showToast(T("reorganizing", { n: r.queued }));
    const wait = setInterval(async () => {
      const s = await fetch("/api/reorganize/status").then((x) => x.json()).catch(() => null);
      if (!s || s.running) return;
      clearInterval(wait);
      if (window.showToast) showToast(T("done", { moved: s.moved, skipped: s.skipped }) + (s.errors.length ? T("n_errors", { n: s.errors.length }) : ""));
      if (window.selectedFiles) selectedFiles.clear();
      if (window.loadGallery) loadGallery();
    }, 1000);
  };

  if (window.registerControlButton) {
    registerControlButton("gallery_bulk", { label: T("bulk"), onclick: "reorganizeSelected()",
                                            variant: "secondary", feature: "reorganize",
                                            attrs: { "data-write-gate": "reorganize" }, title: T("bulk_title") });
  }
  document.addEventListener("module-settings-tab", (ev) => { if (ev.detail === TAB) render(); });
})();
