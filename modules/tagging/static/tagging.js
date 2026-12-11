/** @file tagging.js
 *  @brief The tagging module on the web page: the editor's tag box (editor_fields area:
 *  chips with their namespace, suggestions to confirm or reject, an add box with
 *  autocomplete), bulk tag (bulk_primary) and bulk untag (bulk_more_top), AI results
 *  (cim:ai-result with result.tags) and the Review group "tag". Every change is saved
 *  at once through the module's routes (/api/tagging/...); each saved change fires
 *  `cim:tags-changed` on window with {filename, tags}.
 *
 *  window.CIMTagging: {load(filename), add(tags, opts), remove(tags), confirm(tags?),
 *  reject(tags?), bulk(filenames, {add, remove}), display(text), split(text),
 *  state} for other modules' scripts.
 */
(function () {
  "use strict";

  const S = { filename: null, tags: [], namespaces: ["general"], canWrite: true, gen: 0, sugTimer: null };
  const T = (k, p) => _t("tagging.ui." + k, p);
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const toast = m => (typeof showToast === "function") ? showToast(m) : console.log(m);

  /** @brief POST JSON to a route of the module; the reply's JSON (or {success: false}). */
  async function post(url, body) {
    try {
      const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
                                   body: JSON.stringify(body) });
      return await r.json().catch(() => ({ success: false, error: "HTTP " + r.status }));
    } catch (e) {
      return { success: false, error: String(e && e.message || e) };
    }
  }

  /** @brief A tag's namespace and body: {ns, body}; a text without a known namespace is general. */
  function split(text) {
    const s = String(text || "").trim();
    const i = s.indexOf(":");
    if (i > 0) {
      const head = s.slice(0, i).trim().toLowerCase();
      const ns = S.namespaces.find(n => n.toLowerCase() === head);
      if (ns) return { ns, body: s.slice(i + 1).trim() };
    }
    return { ns: "general", body: s };
  }

  /** @brief A tag as the UI shows it: general tags without "general:" unless the rest reads
   *  as another namespace. */
  function display(text) {
    const p = split(text);
    if (p.ns !== "general") return p.ns + ":" + p.body;
    const inner = split(p.body);
    return inner.ns !== "general" ? "general:" + p.body : p.body;
  }

  /** @brief Comma-separated input as a list of tag texts. */
  function parseInput(raw) {
    return String(raw || "").split(",").map(s => s.trim()).filter(Boolean);
  }

  /** @brief The boxes on the page (the area may be drawn in several places). */
  function boxes() { return [...document.querySelectorAll(".tg-box")]; }

  /** @brief One tag as a chip. */
  function chip(t) {
    const p = split(t.tag);
    const ns = p.ns !== "general" ? `<span class="tg-ns">${esc(p.ns)}</span>` : "";
    const name = p.ns !== "general" ? p.body : display(t.tag);
    const sug = !t.confirmed;
    const acts = sug
      ? `<button type="button" class="tg-act tg-ok" data-tg-confirm="${esc(t.tag)}" title="${esc(T("confirm"))}">&#10003;</button>
         <button type="button" class="tg-act tg-x" data-tg-reject="${esc(t.tag)}" title="${esc(T("reject"))}">&#10005;</button>`
      : `<button type="button" class="tg-act tg-x" data-tg-remove="${esc(t.tag)}" title="${esc(_t("common.remove"))}">&#10005;</button>`;
    return `<span class="tg-chip${sug ? " tg-sug" : ""}" title="${esc(t.tag + (sug ? " - " + T("suggestion") : ""))}">
      ${ns}<span class="tg-name">${esc(name)}</span><span class="tg-acts" data-write-gate="tagging">${acts}</span></span>`;
  }

  /** @brief Draw the state into every box. */
  function render() {
    const confirmed = S.tags.filter(t => t.confirmed), sug = S.tags.filter(t => !t.confirmed);
    for (const box of boxes()) {
      if (!S.filename) { box.innerHTML = ""; box.classList.add("tg-empty-box"); continue; }
      box.classList.remove("tg-empty-box");
      const count = _tn("tagging.ui.n_tags", confirmed.length, { n: confirmed.length })
        + (sug.length ? " - " + _tn("tagging.ui.n_suggestions", sug.length, { n: sug.length }) : "");
      box.innerHTML = `
        <div class="tg-head"><span class="tg-title">${esc(T("title"))}</span>
          <span class="tg-count">${esc(count)}</span>
          ${sug.length ? `<span class="tg-bulkacts" data-write-gate="tagging">
            <button type="button" class="tg-link" data-tg-confirm-all>${esc(T("confirm_all"))}</button>
            <button type="button" class="tg-link" data-tg-reject-all>${esc(T("reject_all"))}</button></span>` : ""}
        </div>
        <div class="tg-chips">${confirmed.map(chip).join("") || `<span class="tg-none">${esc(T("none"))}</span>`}</div>
        ${sug.length ? `<div class="tg-chips tg-sugs"><span class="tg-label">${esc(T("suggestions"))}</span>${sug.map(chip).join("")}</div>` : ""}
        <div class="tg-add" data-write-gate="tagging">
          <input type="text" class="tg-input" list="tg_suggest_list" placeholder="${esc(T("add_placeholder"))}"
                 aria-label="${esc(T("add"))}" autocomplete="off">
          <button type="button" class="tg-link" data-tg-add>${esc(_t("common.add"))}</button>
        </div>`;
      if (window.CIMFeatures) window.CIMFeatures.apply(box);
    }
  }

  /** @brief Take a reply's tags as the state and tell the page. */
  function apply(d) {
    if (!d || !d.success) { toast(T("save_failed", { error: (d && d.error) || "" })); return false; }
    if (d.filename && d.filename !== S.filename) return true;
    S.tags = d.tags || [];
    render();
    window.dispatchEvent(new CustomEvent("cim:tags-changed", { detail: { filename: S.filename, tags: S.tags } }));
    return true;
  }

  /** @brief Load a file's tags into the box. */
  async function load(filename) {
    S.filename = filename || null;
    S.tags = [];
    const gen = ++S.gen;
    if (!S.filename) { render(); return; }
    try {
      const d = await fetch("/api/tagging/file?filename=" + encodeURIComponent(S.filename)).then(r => r.json());
      if (gen !== S.gen) return;
      if (d.success) {
        S.tags = d.tags || [];
        if (Array.isArray(d.namespaces) && d.namespaces.length) S.namespaces = d.namespaces;
        S.canWrite = d.can_write !== false;
      }
    } catch (e) { /* the box stays empty */ }
    if (gen === S.gen) render();
  }

  /** @brief Save one change of the open file through a route of the module. */
  async function change(action, body) {
    if (!S.filename) return false;
    return apply(await post("/api/tagging/" + action, { filename: S.filename, ...body }));
  }

  const add = (tags, opts) => change("add", { tags, confirmed: !(opts && opts.confirmed === false),
                                              ns: (opts && opts.ns) || undefined });
  const remove = tags => change("remove", { tags });
  const confirm = tags => change("confirm", tags ? { tags } : {});
  const reject = tags => change("reject", tags ? { tags } : {});

  /** @brief Add what the box's input holds. */
  function addFromInput(input) {
    const tags = parseInput(input && input.value);
    if (!tags.length) { if (input) input.focus(); return; }
    input.value = "";
    add(tags);
  }

  /** @brief Fill the shared autocomplete list for the typed text (debounced). */
  function suggest(q) {
    clearTimeout(S.sugTimer);
    S.sugTimer = setTimeout(async () => {
      let list = document.getElementById("tg_suggest_list");
      if (!list) {
        list = document.createElement("datalist");
        list.id = "tg_suggest_list";
        document.body.appendChild(list);
      }
      // the last comma-separated part is what is being typed
      const parts = String(q || "").split(",");
      const cur = parts.pop().trim();
      if (!cur) { list.innerHTML = ""; return; }
      try {
        const d = await fetch("/api/tagging/suggest?limit=15&q=" + encodeURIComponent(cur)).then(r => r.json());
        if (!d.success) return;
        const pre = parts.length ? parts.join(",") + ", " : "";
        list.innerHTML = (d.tags || []).map(t => `<option value="${esc(pre + display(t.tag))}">${esc(t.tag)} (${t.files})</option>`).join("");
      } catch (e) { /* no suggestions */ }
    }, 150);
  }

  /** @brief Clicks in a tag box or on a bulk button. */
  function onClick(e) {
    const bb = e.target.closest("[data-tg-bulk]");
    if (bb) { bulkFrom(bb, bb.dataset.tgBulk); return; }
    const t = e.target.closest("[data-tg-confirm],[data-tg-reject],[data-tg-remove],[data-tg-confirm-all],[data-tg-reject-all],[data-tg-add]");
    if (!t || !t.closest(".tg-box")) return;
    const d = t.dataset;
    if (d.tgConfirm !== undefined) confirm([d.tgConfirm]);
    else if (d.tgReject !== undefined) reject([d.tgReject]);
    else if (d.tgRemove !== undefined) remove([d.tgRemove]);
    else if (d.tgConfirmAll !== undefined) confirm();
    else if (d.tgRejectAll !== undefined) reject();
    else if (d.tgAdd !== undefined) addFromInput(t.closest(".tg-box").querySelector(".tg-input"));
  }

  /** @brief Enter in the add box or a bulk input. */
  function onKey(e) {
    if (e.key !== "Enter" || !e.target.classList) return;
    if (e.target.classList.contains("tg-input")) { e.preventDefault(); addFromInput(e.target); }
    else if (e.target.dataset && e.target.dataset.tgBulkInput) {
      e.preventDefault();
      bulkFrom(e.target, e.target.dataset.tgBulkInput);
    }
  }

  /** @brief Typing in an add box asks for suggestions. */
  function onInput(e) {
    const c = e.target.classList;
    if (c && (c.contains("tg-input") || c.contains("tg-bulk-input"))) suggest(e.target.value);
  }

  // -- bulk ------------------------------------------------------------------------------
  /** @brief Add / remove tags on many files: {add, remove}; follows a background job. */
  async function bulk(filenames, ops) {
    let d = await post("/api/tagging/bulk", { filenames, add: ops.add || undefined, remove: ops.remove || undefined });
    if (typeof awaitBulk === "function") d = await awaitBulk(d, j => toast(T("bulk_progress", { done: j.done, total: j.total })));
    return d;
  }

  /** @brief The bulk bar's input next to a button. */
  async function bulkFrom(btn, kind) {
    const wrap = btn.closest(".tg-bulk");
    const input = wrap && wrap.querySelector("input");
    const tags = parseInput(input && input.value);
    const files = (typeof selectedFiles !== "undefined") ? [...selectedFiles] : [];
    if (!tags.length) { if (input) input.focus(); return; }
    if (!files.length) { toast(_t("errors.nothing_selected")); return; }
    input.value = "";
    const d = await bulk(files, kind === "add" ? { add: tags } : { remove: tags });
    if (!d || !d.success) { toast(T("save_failed", { error: (d && d.error) || "" })); return; }
    toast(_tn(kind === "add" ? "tagging.ui.bulk_tagged" : "tagging.ui.bulk_untagged", d.updated || d.done || 0,
              { n: d.updated || d.done || 0, tags: tags.join(", ") }));
    if (S.filename && files.includes(S.filename)) load(S.filename);
    if (typeof loadGallery === "function") loadGallery();
  }

  /** @brief The bulk bar's controls: an input and its button, in one element. */
  function bulkHtml(kind) {
    const ph = esc(T(kind === "add" ? "bulk_add_placeholder" : "bulk_remove_placeholder"));
    const label = esc(T(kind === "add" ? "bulk_add" : "bulk_remove"));
    return `<span class="tg-bulk tg-bulk-${kind}" data-feature="tagging" data-write-gate="tagging">
      <input type="text" class="tg-bulk-input" list="tg_suggest_list" placeholder="${ph}" aria-label="${label}"
             data-tg-bulk-input="${kind}">
      ${cimButton({ label: T(kind === "add" ? "bulk_add" : "bulk_remove"), size: "sm",
                    variant: kind === "add" ? "primary" : "danger", attrs: { "data-tg-bulk": kind } })}
    </span>`;
  }

  // -- AI results ----------------------------------------------------------------------
  /** @brief An AI / module result with tags: add them to the open file as suggestions. */
  function onAiResult(e) {
    const det = e.detail || {};
    const r = det.result || {};
    if (!S.filename || !Array.isArray(r.tags) || !r.tags.length) return;
    det.applied = true;
    add(r.tags, { confirmed: false });
  }

  // -- wiring --------------------------------------------------------------------------
  /** @brief Register the box, the bulk controls, the hooks and the listeners. */
  function init() {
    if (window.registerControlButton) {
      registerControlButton("editor_fields", '<div class="tg-box tg-empty-box" data-feature="tagging"></div>');
      registerControlButton("bulk_primary", bulkHtml("add"));
      registerControlButton("bulk_more_top", bulkHtml("remove"));
    }
    if (window.registerFileMetaHook) registerFileMetaHook((meta, filename) => load(filename));
    if (window.registerReviewGroup) {
      registerReviewGroup({ key: "tag", title: T("review_title"), hint: T("review_hint"), open: T("review_open"),
                            accent: "text-green-300", border: "border-green-800",
                            badge: it => Array.isArray(it.unconfirmed_tags) ? (it.unconfirmed_tags.length || "")
                                                                             : (it.unconfirmed_tags || "") });
    }
    document.addEventListener("click", onClick);
    document.addEventListener("keydown", onKey);
    document.addEventListener("input", onInput);
    window.addEventListener("cim:ai-result", onAiResult);
    render();
  }

  window.CIMTagging = { load, add, remove, confirm, reject, bulk, bulkFrom, suggest, display, split,
                        get state() { return { filename: S.filename, tags: S.tags.slice() }; } };
  if (document.readyState === "loading") window.addEventListener("DOMContentLoaded", init);
  else init();
})();
