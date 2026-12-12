/* Search & Sort: a sort picker inside the gallery search box. One small icon
 * button at the right edge of the box opens a popover with the sort keys and
 * the direction. It rewrites the `sort:` token in the search box, so the sort
 * is part of the query (URL, quick filters and typed tokens all keep working);
 * the icon lights up while a sort is set. */
(function () {
  const T = (k, p) => _t("search.ui." + k, p);
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const KEYS = ["", "path", "filename", "date", "mtime", "width", "height", "pixels", "ratio",
    "minside", "maxside", "tagcount", "name", "people", "rating"].map(k => [k, T("sort_key." + (k || "default"))]);
  // keys another module registers (tagcount: the tagging module, rating: the rating
  // module): a row shows only while /api/info's sort: help lists the key
  const OPTIONAL = new Set(["tagcount", "rating"]);
  let known = null;             // Set of registered sort keys, once /api/info answered
  let infoPromise = null;
  const SORT_RE = /(^|\s)sort:\S*/gi;

  /** @brief The sort the search box currently carries: {key, desc}. */
  function current() {
    const si = document.getElementById("search_input");
    const m = (si && si.value.match(/(?:^|\s)sort:(-?)([^\s:]+)/i)) || null;
    return m ? { key: m[2].toLowerCase(), desc: m[1] === "-" } : { key: "", desc: false };
  }

  /** @brief Rewrite the sort: token for `key` / `desc` and re-run the search. */
  function apply(key, desc) {
    const si = document.getElementById("search_input");
    let q = si.value.replace(SORT_RE, " ").replace(/\s+/g, " ").trim();
    if (key || desc) q = (q + " sort:" + (desc ? "-" : "") + (key || "path")).trim();
    si.value = q;
    si.dispatchEvent(new Event("input", { bubbles: true }));
  }

  /** @brief Redraw the popover rows and the icon's active state from the box. */
  function sync() {
    const c = current();
    const btn = document.getElementById("ss_sort_btn");
    if (btn) {
      btn.classList.toggle("ss-sort-on", !!(c.key || c.desc));
      const label = (KEYS.find(k => k[0] === c.key) || KEYS[0])[1];
      btn.title = c.key ? T(c.desc ? "sorted_by_desc" : "sorted_by", { label }) : T("sort");
    }
    const pop = document.getElementById("ss_sort_pop");
    if (!pop) return;
    pop.querySelectorAll("[data-ss-key]").forEach(r => {
      const on = (r.dataset.ssKey || "") === c.key;
      r.classList.toggle("ss-sort-row-on", on);
    });
    const dir = pop.querySelector("#ss_sort_dir");
    if (dir) dir.textContent = c.desc ? T("descending") : T("ascending");
  }

  /** @brief The registered sort keys from /api/info's "sort:" row (loaded once). */
  function loadKeys() {
    if (!infoPromise) {
      infoPromise = fetch("/api/info").then(r => r.json()).then(d => {
        const set = new Set();
        for (const sec of (d && d.sections) || []) {
          if (sec.id !== "search") continue;
          for (const row of sec.rows || []) {
            if (!String(row.token || "").startsWith("sort:")) continue;
            const m = String(row.help || "").match(/keys:\s*([a-z0-9_,\s]+)/i);
            if (m) m[1].split(",").map(k => k.trim().toLowerCase()).filter(Boolean).forEach(k => set.add(k));
          }
        }
        known = set;
      }).catch(() => { known = new Set(); });
    }
    return infoPromise;
  }

  /** @brief Hide the rows of optional keys nobody registered. */
  function applyKeys() {
    const pop = document.getElementById("ss_sort_pop");
    if (!pop) return;
    pop.querySelectorAll("[data-ss-key]").forEach(r => {
      if (OPTIONAL.has(r.dataset.ssKey)) r.classList.toggle("hidden", !(known && known.has(r.dataset.ssKey)));
    });
  }

  /** @brief Show or hide the popover. */
  function toggle(force) {
    const pop = document.getElementById("ss_sort_pop");
    if (!pop) return;
    const open = force !== undefined ? !!force : pop.classList.contains("hidden");
    pop.classList.toggle("hidden", !open);
    if (open) {
      sync(); applyKeys(); loadKeys().then(applyKeys);
      if (typeof hideQuickFilters === "function") hideQuickFilters();
    }
  }

  const rows = KEYS.map(([v, l]) =>
    `<button type="button" data-ss-key="${v}" class="ss-sort-row${OPTIONAL.has(v) ? " hidden" : ""}">${esc(l)}</button>`).join("");
  registerControlButton("search_tools",
    `<span class="relative flex items-center" id="ss_sort_wrap">
       <button type="button" id="ss_sort_btn" title="${esc(T("sort"))}"
         class="cim-btn cim-btn-neutral cim-btn-xs text-gray-300">&#8645;</button>
       <div id="ss_sort_pop"
         class="hidden absolute right-0 top-full mt-2 z-30 bg-gray-800 border border-gray-600 rounded shadow-lg p-1 w-44 flex flex-col text-xs">
         <button type="button" id="ss_sort_dir" class="ss-sort-row ss-sort-dir">${esc(T("ascending"))}</button>
         <div class="border-t border-gray-700 my-1"></div>
         ${rows}
       </div>
     </span>`);

  document.addEventListener("click", e => {
    const t = e.target;
    if (!(t instanceof Element)) return;
    if (t.closest("#ss_sort_btn")) { toggle(); return; }
    const row = t.closest("[data-ss-key]");
    if (row) { apply(row.dataset.ssKey, current().desc); toggle(false); return; }
    if (t.closest("#ss_sort_dir")) { const c = current(); apply(c.key, !c.desc); return; }
    if (!t.closest("#ss_sort_pop")) toggle(false);
  });
  document.addEventListener("input", e => { if (e.target.id === "search_input") sync(); });
  sync();
})();