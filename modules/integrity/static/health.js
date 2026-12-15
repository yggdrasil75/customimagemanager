/* health.js - the integrity module's Review sections: "Corrupt files" (health.py's
 * decoded damage: images / videos worst first, with a level filter, a damage bar and
 * Open / Repair / Re-check / Ignore / Delete per file), "Wrong metadata" (size tags vs
 * pixels) and "Library issues" (integrity's own findings grouped by category, with
 * bulk Fix / Purge / Re-check / Dismiss per group; admins only). Counts join the Review
 * badge. Texts: modules/integrity/locales (under "integrity."). */
(function () {
  "use strict";
  const LEVELS = ["minor", "moderate", "major", "severe", "unreadable"];
  // "unknown": the check did not finish (killed, timed out, reader failed) - "?", never deletable
  const LEVEL_CLS = { unknown: "#60a5fa", minor: "#a3a3a3", moderate: "#facc15", major: "#fb923c", severe: "#ef4444",
                      unreadable: "#b91c1c" };
  const PAGE = 200;
  const esc = s => (typeof _esc === "function") ? _esc(s) : String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let minLevel = "minor";
  let showIgnored = false;
  let limit = PAGE;

  /** @brief POST JSON; the parsed reply (an error object on failure). */
  async function post(url, body) {
    try {
      const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
                                   body: JSON.stringify(body || {}) });
      return await r.json();
    } catch (e) { return { success: false, error: String(e) }; }
  }
  function toast(t) { if (typeof showToast === "function") showToast(t); }
  const pct = d => {
    if (d === null || d === undefined || Number(d) < 0) return "?%";
    const p = 100 * (Number(d) || 0);
    return p >= 10 ? p.toFixed(0) + "%" : p >= 1 ? p.toFixed(1) + "%" : p.toFixed(2) + "%";
  };
  const isAdmin = () => !!(window.CIMAuth && CIMAuth.user && CIMAuth.user.is_admin);

  // Integrity's own findings ("Library issues", admins), grouped by the server's category
  // (checks.CATEGORIES): what is wrong decides what can be done, so every group carries
  // its own bulk buttons - purge the empty files without touching the unreadable ones.
  /** @brief GET /api/integrity/issues: {issues, categories} (empty for non-admins: 403). */
  async function fetchIssues() {
    try {
      const r = await fetch("/api/integrity/issues");
      if (!r.ok) return { issues: [], categories: [] };
      const d = await r.json();
      return d && d.success ? { issues: d.issues || [], categories: d.categories || [] } : { issues: [], categories: [] };
    } catch (e) { return { issues: [], categories: [] }; }
  }
  /** @brief Replace box's content, keeping where each [data-keep] list was scrolled to
   *  (a rebuild would put every list back at its top after each button press). */
  function setHTML(box, html) {
    const keep = {};
    box.querySelectorAll("[data-keep]").forEach(e => { keep[e.dataset.keep] = e.scrollTop; });
    box.innerHTML = html;
    box.querySelectorAll("[data-keep]").forEach(e => { if (keep[e.dataset.keep]) e.scrollTop = keep[e.dataset.keep]; });
    if (window.applyFeatureVisibility) applyFeatureVisibility(box);   // the sections' write gates
  }
  const BTN = "bg-gray-700 hover:bg-gray-600 px-1.5 py-0.5 rounded flex-shrink-0";
  /** @brief This module's text (modules/integrity/locales, under "integrity."). */
  const T = (k, p) => _t("integrity." + k, p);
  /** @brief A category's text: label, about, fix, fix_all. */
  const C = (g, k) => T("category." + g.key + "." + k);
  const FIXBTN = "bg-sky-800 hover:bg-sky-700 px-1.5 py-0.5 rounded flex-shrink-0";
  const DELBTN = "bg-red-800 hover:bg-red-700 px-1.5 py-0.5 rounded flex-shrink-0";

  /** @brief What Delete / Purge does to an issue of this kind: [label, title]. */
  const delWhat = i => i.kind === "missing" ? [_t("common.remove"), T("row.remove_title")]
    : i.kind === "invalid_row" ? [T("row.remove_row"), T("row.remove_row_title")]
    : [_t("common.delete"), T(i.indexed ? "row.delete_title_sidecars" : "row.delete_title")];

  /** @brief One integrity issue: thumbnail (opens it), name, detail and what can be done:
   *  the category's Fix, Re-check, Accept / Dismiss, Delete. */
  function issueRow(i, g) {
    const thumb = i.indexed && i.kind !== "missing"
      ? `<div class="flex-shrink-0 w-8 h-8 rounded bg-gray-900 bg-center bg-cover cursor-pointer" data-thumb="/api/thumb/${encodeURI(i.rel_path)}" data-ii-act="open" title="${esc(T("row.open_title"))}"></div>`
      : `<div class="flex-shrink-0 w-8 h-8 rounded bg-gray-900 flex items-center justify-center text-[9px] text-gray-500">${esc((i.rel_path.split(".").pop() || "").slice(0, 4))}</div>`;
    const fix = g && g.actions.includes("fix")
      ? `<button type="button" data-ii-act="fix" class="${FIXBTN}" title="${esc(C(g, "about"))}">${esc(C(g, "fix"))}</button>` : "";
    const del = delWhat(i);
    return `<div class="border-b border-gray-700/60" data-ii-row="${esc(i.rel_path)}">
      <div class="flex items-center gap-2 py-0.5 text-[11px]">
        ${thumb}
        <span class="truncate text-gray-200 flex-1 min-w-0" title="${esc(i.rel_path)}">${esc(i.rel_path)}</span>
        <span class="truncate text-[10px] text-gray-500 max-w-[40%]" title="${esc(i.detail || "")}">${esc(i.detail || "")}</span>
        ${fix}
        <button type="button" data-ii-act="recheck" class="${BTN}">${esc(T("row.recheck"))}</button>
        <button type="button" data-ii-act="accept" class="${BTN}"
          title="${esc(T(i.kind === "corrupt" ? "row.accept_title" : "row.dismiss_title"))}">${esc(T(i.kind === "corrupt" ? "row.accept" : "row.dismiss"))}</button>
        <button type="button" data-ii-act="delete" class="${DELBTN}" title="${esc(del[1])}">${esc(del[0])}</button>
      </div>
    </div>`;
  }

  /** @brief A group's bulk button label. */
  function bulkLabel(g, a) {
    if (a === "fix") return C(g, "fix_all");
    if (a === "purge") return T(g.key === "missing" ? "bulk.remove_all" : "bulk.purge_all");
    return T(a === "recheck" ? "bulk.recheck_all" : "bulk.dismiss_all");
  }
  const BULK_CLS = { fix: FIXBTN, purge: DELBTN, recheck: BTN, dismiss: BTN };

  /** @brief A group's bulk action: batches of POST /api/integrity/bulk until every one was tried. */
  async function runBulk(b) {
    const action = b.getAttribute("data-ii-bulk"), cat = b.getAttribute("data-cat"), label = b.getAttribute("data-label");
    if (action === "purge" && !confirm(T("bulk.confirm_purge", { action: b.textContent.trim(), group: label }))) return;
    if (action === "dismiss" && !confirm(T("bulk.confirm_dismiss", { group: label }))) return;
    if (action === "fix" && cat === "changed" && !confirm(T("bulk.confirm_read"))) return;
    const text = b.textContent;
    b.closest("[data-ii-box]").querySelectorAll("[data-ii-bulk]").forEach(x => { x.disabled = true; });
    let after = "", done = 0, failed = 0, firstErr = "";
    for (;;) {
      const r = await post("/api/integrity/bulk", { category: cat, action, after });
      if (!r.success) { firstErr = firstErr || r.error || "error"; failed += 1; break; }
      done += r.done || 0; failed += r.failed || 0;
      if (!firstErr && (r.errors || []).length) firstErr = r.errors[0].rel_path + ": " + r.errors[0].error;
      b.textContent = T("bulk.progress", { n: done });
      if (!r.remaining || r.after === after) break;
      after = r.after;
    }
    b.textContent = text;
    toast(failed ? T("bulk.result_failed", { action: text.trim(), group: label, n: done, failed, error: firstErr })
                 : T("bulk.result", { action: text.trim(), group: label, n: done }));
  }

  /** @brief An issue section's buttons; then `again()` redraws it. */
  async function issueAction(ev, again) {
    const bulk = ev.target.closest("[data-ii-bulk]");
    if (bulk) {
      ev.preventDefault();  // a button in a <summary> would also fold the group
      await runBulk(bulk);
      if (typeof refreshReviewCount === "function") refreshReviewCount();
      again(); return true;
    }
    const b = ev.target.closest("[data-ii-act]");
    if (!b) return false;
    const rel = b.closest("[data-ii-row]").getAttribute("data-ii-row");
    const act = b.getAttribute("data-ii-act");
    if (act === "open") { if (typeof selectFile === "function") selectFile(rel); return true; }
    if (act === "delete" && !confirm(T("row.confirm", { action: b.textContent.trim(), name: rel.split("/").pop() }))) return true;
    b.disabled = true;
    let res;
    if (act === "fix") {
      res = await post("/api/integrity/fix", { rel_path: rel });
      if (res.success) toast(T("row.fixed", { name: rel.split("/").pop(), how: res.how || "" }));
    } else if (act === "delete") {
      res = await post("/api/integrity/purge", { rel_paths: [rel] });
      const p = (res.purged || [])[0];
      if (p) { res.success = true; toast(p.to === "trash" ? T("row.moved_trash") : p.to === "rows" || p.to === "gone" ? T("row.removed") : T("row.moved_to", { where: p.to })); }
      else res = { success: false, error: ((res.errors || [])[0] || {}).error || res.error || T("row.nothing_purged") };
    } else {
      res = await post(act === "recheck" ? "/api/integrity/recheck" : "/api/integrity/accept", { rel_path: rel });
    }
    if (!res.success) toast(T("row.failed", { action: b.textContent.trim(), error: res.error || "" }));
    if (typeof refreshReviewCount === "function") refreshReviewCount();
    again();
    return true;
  }

  /** @brief One damaged file: thumbnail, name, level + bar, detail, actions. */
  const levelName = l => T("level." + l);
  function row(it) {
    const rel = esc(it.filename);
    const col = LEVEL_CLS[it.level] || "#a3a3a3";
    const unknown = it.damage === null || it.damage === undefined || Number(it.damage) < 0;
    const w = unknown ? 0 : Math.max(2, Math.min(100, 100 * (Number(it.damage) || 0)));
    const b = (act, cls, label, title, attrs) =>
      `<button type="button" data-cf-act="${act}" class="${cls} px-1.5 py-0.5 rounded"${title ? ` title="${esc(title)}"` : ""}` +
      `${attrs ? " " + attrs : ""}>${esc(label)}</button>`;
    return `<div class="flex items-center gap-2 py-1 border-b border-gray-700/60" data-cf-row="${rel}">
      <div class="flex-shrink-0 w-12 h-12 rounded bg-gray-900 bg-center bg-cover cursor-pointer"
           data-thumb="/api/thumb/${encodeURI(it.filename)}" data-cf-act="open" title="${esc(T("row.open_title"))}"></div>
      <div class="min-w-0 flex-1">
        <div class="flex items-center gap-2 text-[11px]">
          <span class="truncate text-gray-200" title="${rel}">${rel}</span>
          <span class="flex-shrink-0 text-gray-500">${esc(it.kind)}</span>
        </div>
        <div class="flex items-center gap-2 mt-0.5">
          <span class="text-[10px] font-bold uppercase w-16 flex-shrink-0" style="color:${col}">${esc(levelName(it.level))}</span>
          <div class="h-1.5 rounded bg-gray-700 overflow-hidden w-24 flex-shrink-0">
            <div class="h-full" style="width:${w}%;background:${col}"></div></div>
          <span class="text-[10px] text-gray-400 w-12 flex-shrink-0">${pct(it.damage)}</span>
          <span class="text-[10px] text-gray-500 truncate" title="${esc(it.detail)}">${esc(it.detail)}</span>
        </div>
      </div>
      <div class="flex gap-1 flex-shrink-0 text-[11px] items-center">
        ${repairLabel(it)}
        ${unknown || (it.repair && it.repair.state === "running") || !["image", "video"].includes(it.kind) ? "" :
          b("repair", "bg-sky-800 hover:bg-sky-700", T("damage.repair"), T("damage.repair_title"))}
        ${b("check", "bg-gray-700 hover:bg-gray-600", T("row.recheck"), T("damage.recheck_title"))}
        ${b("ignore", "bg-gray-700 hover:bg-gray-600", T(showIgnored ? "damage.unignore" : "damage.ignore"),
            T(showIgnored ? "damage.unignore_title" : "damage.ignore_title"))}
        ${unknown ? `<span class="text-[10px] text-blue-300 px-1" title="${esc(T("damage.recheck_first_title"))}">${esc(T("damage.recheck_first"))}</span>`
          : b("delete", "bg-red-800 hover:bg-red-700", _t("common.delete"), "",
              'data-feature="data.delete" data-write-gate="data.delete"')}
      </div>
    </div>`;
  }

  /** @brief The state of a repair of this file, if one ran this session. */
  function repairLabel(it) {
    const r = it.repair;
    if (!r) return "";
    const col = r.state === "running" ? "text-sky-300" : r.state === "done" ? "text-green-300" : "text-red-300";
    const txt = T(r.state === "running" ? "damage.repairing" : r.state === "done" ? "damage.repaired" : "damage.repair_failed_short");
    return `<span class="text-[10px] ${col}" title="${esc(r.detail || "")}">${esc(txt)}</span>`;
  }

  /** @brief The scan line: how much of the library has been checked. */
  function progressLine(p) {
    if (!p) return "";
    const state = !p.enabled ? T("damage.state_off") : p.scanning ? T(p.idle_only ? "damage.state_idle" : "damage.state_scanning")
      : p.cycle_finished ? T("damage.state_last", { when: new Date(p.cycle_finished * 1000).toLocaleString() })
      : T("damage.state_waiting");
    return T("damage.progress", { checked: p.checked, total: p.total, state });
  }

  /** @brief Draw the section into `box`; returns the number of damaged files listed. */
  async function render(box) {
    const q = `/api/corrupt/list?min=${encodeURIComponent(minLevel)}&limit=${limit}&ignored=${showIgnored ? 1 : 0}`;
    let d;
    try { d = await fetch(q).then(r => r.json()); } catch (e) { return 0; }
    if (!d || !d.success) return 0;
    const counts = d.counts || {};
    const all = LEVELS.reduce((n, l) => n + (counts[l] || 0), 0) + (counts.unknown || 0);
    if (!all && !showIgnored) { box.innerHTML = ""; return 0; }
    box.className = "mb-3";
    const opts = LEVELS.map(l => {
      const n = LEVELS.slice(LEVELS.indexOf(l)).reduce((m, x) => m + (counts[x] || 0), 0) + (l === "minor" ? (counts.unknown || 0) : 0);
      const text = T(l === "unreadable" ? "damage.min_only" : "damage.min_or_worse", { level: levelName(l), n });
      return `<option value="${l}"${l === minLevel ? " selected" : ""}>${esc(text)}</option>`;
    }).join("") +
      `<option value="unknown"${minLevel === "unknown" ? " selected" : ""}>${esc(T("damage.min_unknown", { n: counts.unknown || 0 }))}</option>`;
    const chips = LEVELS.concat(["unknown"]).filter(l => counts[l]).map(l =>
      `<span class="text-[10px]" style="color:${LEVEL_CLS[l]}">${esc(levelName(l))} ${counts[l]}</span>`).join(" ");
    const more = d.total > d.items.length
      ? `<button type="button" data-cf-act="more" data-gate-keep class="text-[11px] text-gray-400 hover:text-gray-200 mt-1">${esc(T("damage.show_more", { n: d.total - d.items.length }))}</button>` : "";
    setHTML(box, `<div class="bg-gray-800 rounded border border-red-800 p-2" data-write-gate="tab.review">
      <div class="flex flex-wrap items-center gap-2 mb-1">
        <span class="font-bold text-sm text-red-300">${esc(T("damage.title"))}</span>
        <span class="text-[10px] text-gray-500">${all}</span>
        ${chips}
        <span class="ml-auto flex items-center gap-2 text-[11px]">
          <select data-cf-min data-gate-keep class="bg-gray-900 border border-gray-700 rounded px-1 py-0.5 text-[11px]">${opts}</select>
          <label class="flex items-center gap-1 text-gray-400"><input type="checkbox" data-cf-ign data-gate-keep${showIgnored ? " checked" : ""}> ${esc(T("damage.show_ignored"))}</label>
          ${isAdmin() ? `<button type="button" data-cf-act="scan" class="bg-gray-700 hover:bg-gray-600 px-2 py-0.5 rounded" title="${esc(T("damage.scan_title"))}">${esc(T("damage.scan"))}</button>` : ""}
        </span>
      </div>
      <div class="text-[10px] text-gray-500 mb-1">${esc(progressLine(d.progress))} ${esc(T("damage.explain"))}</div>
      <div class="max-h-96 overflow-y-auto pr-1" data-keep="cf">${d.items.map(row).join("") ||
        `<div class="text-[11px] text-gray-500 py-1">${esc(T("damage.nothing"))}</div>`}</div>${more}
    </div>`);
    wire(box);
    // while a repair runs, look again in a few seconds
    clearTimeout(box._repairPoll);
    if (d.items.some(it => it.repair && it.repair.state === "running")) {
      box._repairPoll = setTimeout(() => { if (box.isConnected) render(box); }, 4000);
    }
    return showIgnored ? Math.max(1, all) : all;
  }

  /** @brief Hook the section's controls (re-wired on every render). */
  function wire(box) {
    const sel = box.querySelector("[data-cf-min]");
    if (sel) sel.addEventListener("change", () => { minLevel = sel.value; limit = PAGE; render(box); });
    const ign = box.querySelector("[data-cf-ign]");
    if (ign) ign.addEventListener("change", () => { showIgnored = ign.checked; limit = PAGE; render(box); });
    box.onclick = async ev => {
      const b = ev.target.closest("[data-cf-act]");
      if (!b || !box.contains(b)) return;
      const act = b.getAttribute("data-cf-act");
      const r = b.closest("[data-cf-row]");
      const rel = r ? r.getAttribute("data-cf-row") : "";
      if (act === "more") { limit += PAGE; render(box); return; }
      if (act === "scan") {
        const d = await post("/api/corrupt/scan", {});
        toast(d.success ? T("damage.scan_started") : T("damage.scan_failed", { error: d.error || "" }));
        render(box); return;
      }
      if (act === "open") { if (typeof selectFile === "function") selectFile(rel); return; }
      if (act === "repair") {
        b.disabled = true; b.textContent = "...";
        const d = await post("/api/corrupt/repair", { filename: rel });
        toast(d.success ? T(d.started ? "damage.repair_started" : "damage.repair_running")
                        : T("damage.repair_failed", { error: d.error || "" }));
        render(box); return;
      }
      if (act === "check") {
        b.disabled = true; b.textContent = "...";
        const d = await post("/api/corrupt/check", { filenames: [rel] });
        const res = d.success && d.results ? d.results[rel] : null;
        toast(!res ? T("damage.recheck_failed")
          : res.damage ? T("damage.result", { level: levelName(res.level), pct: pct(res.damage) })
          : res.damage === 0 ? T("damage.clean")
          : res.invalid ? T("damage.unfinished", { detail: res.detail }) : res.detail);
      } else if (act === "ignore") {
        await post("/api/corrupt/ignore", { filename: rel, ignored: !showIgnored });
      } else if (act === "delete") {
        if (!confirm(T("damage.confirm_delete", { name: rel.split("/").pop() }))) return;
        await post("/api/delete", { filename: rel });
        toast(T("damage.deleted"));
      }
      if (typeof refreshReviewCount === "function") refreshReviewCount();
      render(box);
    };
  }

  /** @brief Review section entry point (review.js calls it with a fresh container). */
  async function reviewSection(box) {
    limit = PAGE;
    return render(box);
  }
  /** @brief Badge counter: damaged files not ignored. */
  async function counter() {
    let n = 0;
    try {
      const d = await fetch("/api/corrupt/list?limit=0").then(r => r.json());
      n = d && d.success ? d.total || 0 : 0;
    } catch (e) { n = 0; }
    return n;
  }

  // -- Wrong metadata: size tags that disagree with the pixels -------------------------
  let metaIgnored = false;
  let metaLimit = PAGE;

  /** @brief One file with wrong size tags: what they say, what the image is. */
  function metaRow(it) {
    const rel = esc(it.filename);
    const tags = (it.tags || []).map(t => {
      const name = String(t.key || "").replace(/^Exif\.(Image|Photo)\./, "EXIF ").replace(/^Xmp\.(\w+)\./, "XMP $1:");
      return `<span class="whitespace-nowrap">${esc(name)} <s class="text-red-300">${esc(t.value < 0 ? "?" : t.value)}</s>
        &rarr; <span class="text-green-300">${esc(t.want)}</span>${t.in === "sidecar" ? ` <span class="text-gray-500">${esc(T("meta.in_sidecar"))}</span>` : ""}</span>`;
    }).join(" &middot; ");
    return `<div class="flex items-center gap-2 py-1 border-b border-gray-700/60" data-cm-row="${rel}">
      <div class="flex-shrink-0 w-12 h-12 rounded bg-gray-900 bg-center bg-cover cursor-pointer"
           data-thumb="/api/thumb/${encodeURI(it.filename)}" data-cm-act="open" title="${esc(T("row.open_title"))}"></div>
      <div class="min-w-0 flex-1">
        <div class="flex items-center gap-2 text-[11px]">
          <span class="truncate text-gray-200" title="${rel}">${rel}</span>
          <span class="flex-shrink-0 text-gray-500">${esc(T("meta.real_size", { w: it.width, h: it.height }))}</span>
        </div>
        <div class="text-[10px] text-gray-400 mt-0.5 flex flex-wrap gap-x-2" title="${esc(it.detail)}">${tags}</div>
      </div>
      <div class="flex gap-1 flex-shrink-0 text-[11px]">
        ${metaIgnored ? "" : `<button type="button" data-cm-act="fix" class="bg-green-800 hover:bg-green-700 px-1.5 py-0.5 rounded" title="${esc(T("meta.fix_title"))}">${esc(T("meta.fix"))}</button>`}
        <button type="button" data-cm-act="ignore" class="bg-gray-700 hover:bg-gray-600 px-1.5 py-0.5 rounded">${esc(T(metaIgnored ? "damage.unignore" : "damage.ignore"))}</button>
      </div>
    </div>`;
  }

  /** @brief Draw the Wrong metadata section; returns the number of files listed. */
  async function renderMeta(box) {
    let d;
    try { d = await fetch(`/api/corrupt/meta?limit=${metaLimit}&ignored=${metaIgnored ? 1 : 0}`).then(r => r.json()); }
    catch (e) { return 0; }
    if (!d || !d.success) return 0;
    if (!d.total && !metaIgnored) return 0;
    box.className = "mb-3";
    const more = d.total > d.items.length
      ? `<button type="button" data-cm-act="more" data-gate-keep class="text-[11px] text-gray-400 hover:text-gray-200 mt-1">${esc(T("damage.show_more", { n: d.total - d.items.length }))}</button>` : "";
    setHTML(box, `<div class="bg-gray-800 rounded border border-amber-800 p-2" data-write-gate="tab.review">
      <div class="flex flex-wrap items-center gap-2 mb-1">
        <span class="font-bold text-sm text-amber-300">${esc(T("meta.title"))}</span>
        <span class="text-[10px] text-gray-500">${d.total}</span>
        <span class="ml-auto flex items-center gap-2 text-[11px]">
          <label class="flex items-center gap-1 text-gray-400"><input type="checkbox" data-cm-ign data-gate-keep${metaIgnored ? " checked" : ""}> ${esc(T("damage.show_ignored"))}</label>
          ${metaIgnored || !d.available ? "" : `<button type="button" data-cm-act="fixall" class="bg-green-800 hover:bg-green-700 px-2 py-0.5 rounded">${esc(T("meta.fix_all"))}</button>`}
        </span>
      </div>
      <div class="text-[10px] text-gray-500 mb-1">${esc(T("meta.explain"))}${d.available ? "" : " " + esc(T("meta.no_pyexiv2"))}</div>
      <div class="max-h-96 overflow-y-auto pr-1" data-keep="cm">${d.items.map(metaRow).join("") ||
        `<div class="text-[11px] text-gray-500 py-1">${esc(T("meta.nothing"))}</div>`}</div>${more}
    </div>`);
    const ign = box.querySelector("[data-cm-ign]");
    if (ign) ign.addEventListener("change", () => { metaIgnored = ign.checked; metaLimit = PAGE; renderMeta(box); });
    box.onclick = async ev => {
      const b = ev.target.closest("[data-cm-act]");
      if (!b || !box.contains(b)) return;
      const act = b.getAttribute("data-cm-act");
      const r = b.closest("[data-cm-row]");
      const rel = r ? r.getAttribute("data-cm-row") : "";
      if (act === "open") { if (typeof selectFile === "function") selectFile(rel); return; }
      if (act === "more") { metaLimit += PAGE; renderMeta(box); return; }
      if (act === "fix" || act === "fixall") {
        b.disabled = true; b.textContent = "...";
        const res = await post("/api/corrupt/meta/fix", act === "fixall" ? { all: true } : { filenames: [rel] });
        if (!res.success) toast(T("meta.fix_failed", { error: res.error || "" }));
        else if (act === "fix") {
          const one = (res.results || {})[rel] || {};
          toast(one.error ? T("meta.not_fixed", { error: one.error }) : T("meta.fixed_one"));
        } else {
          toast(T(res.remaining ? "meta.fixed_some_left" : res.failed ? "meta.fixed_some_failed" : "meta.fixed_n",
                  { n: res.fixed, failed: res.failed || 0, left: res.remaining || 0 }));
        }
      } else if (act === "ignore") {
        await post("/api/corrupt/meta/ignore", { filename: rel, ignored: !metaIgnored });
      }
      if (typeof refreshReviewCount === "function") refreshReviewCount();
      renderMeta(box);
    };
    return metaIgnored ? Math.max(1, d.total) : d.total;
  }

  async function metaSection(box) { metaLimit = PAGE; return renderMeta(box); }
  async function metaCounter() {
    try {
      const d = await fetch("/api/corrupt/meta?limit=0").then(r => r.json());
      return d && d.success ? d.total || 0 : 0;
    } catch (e) { return 0; }
  }

  if (window.registerReviewSection) window.registerReviewSection(reviewSection);
  else (window._reviewSections = window._reviewSections || []).push(reviewSection);
  if (window.registerReviewCounter) window.registerReviewCounter(counter);
  else (window._reviewCounters = window._reviewCounters || []).push(counter);
  if (window.registerReviewSection) window.registerReviewSection(metaSection);
  else (window._reviewSections = window._reviewSections || []).push(metaSection);
  if (window.registerReviewCounter) window.registerReviewCounter(metaCounter);
  else (window._reviewCounters = window._reviewCounters || []).push(metaCounter);
  // -- Library issues: integrity's own findings, by category (admins; 403 otherwise) --------
  const openGroups = {};  // category -> unfolded, kept across redraws

  async function renderIssues(box) {
    const { issues, categories } = await fetchIssues();
    const by = {};
    for (const i of issues) (by[i.category || "other"] = by[i.category || "other"] || []).push(i);
    const groups = categories.filter(g => g.open);
    const total = groups.reduce((n, g) => n + g.open, 0);
    if (!total) { box.innerHTML = ""; return 0; }
    box.className = "mb-3";
    setHTML(box, `<div class="bg-gray-800 rounded border border-sky-800 p-2" data-ii-box data-write-gate="settings.integrity">
      <div class="flex items-center gap-2 mb-1">
        <span class="font-bold text-sm text-sky-300">${esc(T("issues.title"))}</span>
        <span class="text-[10px] text-gray-500">${total}</span>
        <button type="button" data-ii-scan class="ml-auto ${BTN} text-[11px]" title="${esc(T("check.all_title"))}">${esc(T("check.all"))}</button>
      </div>
      ${groups.map(g => {
        const rows = (by[g.key] || []).filter(i => !i.resolved);
        const unfold = openGroups[g.key] !== undefined ? openGroups[g.key] : g.open <= 20;
        const more = g.open > rows.length ? `<div class="text-[10px] text-gray-500 py-1">${esc(T("issues.showing", { shown: rows.length, n: g.open }))}</div>` : "";
        return `<details class="mt-1 border-t border-gray-700/60" data-ii-group="${esc(g.key)}"${unfold ? " open" : ""}>
          <summary class="cursor-pointer flex flex-wrap items-center gap-2 py-1 text-[11px]">
            <span class="font-bold ${esc(g.cls)}">${esc(C(g, "label"))}</span>
            <span class="text-gray-500">${g.open}</span>
            <span class="ml-auto flex gap-1">${g.actions.map(a => `<button type="button" data-ii-bulk="${a}" data-cat="${esc(g.key)}"
              data-label="${esc(C(g, "label"))}" class="${BULK_CLS[a]}">${esc(bulkLabel(g, a))}</button>`).join("")}</span>
          </summary>
          ${C(g, "about") ? `<div class="text-[10px] text-gray-500 mb-0.5">${esc(C(g, "about"))}</div>` : ""}
          <div class="max-h-64 overflow-y-auto pr-1" data-keep="ii-${esc(g.key)}">${rows.map(i => issueRow(i, g)).join("")}</div>${more}
        </details>`;
      }).join("")}
    </div>`);
    box.querySelectorAll("details[data-ii-group]").forEach(d =>
      d.addEventListener("toggle", () => { openGroups[d.getAttribute("data-ii-group")] = d.open; }));
    box.onclick = async ev => {
      if (ev.target.closest("[data-ii-scan]")) {
        const d = await post("/api/integrity/recheck", {});
        toast(d.success ? T("check.started") : _t("errors.failed_with", { error: d.error || "" }));
        return;
      }
      issueAction(ev, () => renderIssues(box));
    };
    return total;
  }
  async function issuesSection(box) { return renderIssues(box); }
  async function issuesCounter() {
    return (await fetchIssues()).categories.reduce((n, g) => n + (g.open || 0), 0);
  }
  if (window.registerReviewSection) window.registerReviewSection(issuesSection);
  else (window._reviewSections = window._reviewSections || []).push(issuesSection);
  if (window.registerReviewCounter) window.registerReviewCounter(issuesCounter);
  else (window._reviewCounters = window._reviewCounters || []).push(issuesCounter);

  window.CIMCorruption = window.CIMHealth = { reviewSection, counter, render, metaSection, metaCounter, renderMeta,
                                            issuesSection, issuesCounter, renderIssues };
})();