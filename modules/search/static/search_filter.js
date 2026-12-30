/* Search & Sort: the filter builder. A funnel icon next to the sort icon in the
 * gallery search box opens a form (text, dates, media and file type, people, tags,
 * rating, favorites, archived), with the less used filters (camera, place, near,
 * orientation, size) in a second panel beside it. The media types are the ones this
 * install supports (/api/search_sort/kinds). Applying it
 * writes search tokens into the box, which stays the single source of truth:
 * opening the form parses the box back into the fields, and every token the
 * form does not understand (sort:, tagpath:, person:, a range it can't show...) is
 * kept exactly as typed. Fields whose token no enabled module registers (read
 * from /api/info) stay hidden: the tags row writes the tagging module's tag: / -tag:
 * tokens, so it shows only while tagging registers them. */
(function () {
  const T = (k, p) => _t("search.ui.f." + k, p);
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const DATE_KEYS = ["date", "datetime", "dateoriginal", "capture_date", "capturedate", "datedigitized", "modified"];
  const DATE_FIELDS = ["date", "datetime", "dateoriginal", "capture_date", "datedigitized", "modified"]
    .map(k => [k, T("date_field." + k)]);
  const KIND_ALIASES = { photos: "photo", image: "photo", images: "photo", videos: "video", raws: "raw" };
  const ORIENTS = [["", T("any")], ...["portrait", "landscape", "square", "wide", "ultrawide", "tall"]
    .map(k => [k, T("orient." + k)])];
  const DAY = "\\d{4}-\\d{2}-\\d{2}";
  const DATE_RE = new RegExp(`^(${DATE_KEYS.join("|")}):(>=|<=)?(${DAY})(?:\\.\\.(${DAY}))?$`, "i");
  const DIM_RE = /^(width|height|min|max)(:(<=|>=|<|>|=)?\d+(\.\.\d+)?|(<=|>=|<|>|=)\d+)$/i;

  let prefixes = null;          // Set of search-token prefixes this install answers ("fav:")
  let infoPromise = null;
  let kinds = [];
  let kindsPromise = null;
  const suggested = {};         // datalist id -> true once filled

  // tokens split on spaces outside double quotes (tag:"location:usa|north carolina")
  const words = s => String(s || "").match(/(?:[^\s"]+|"[^"]*"?)+/g) || [];
  const list = s => String(s || "").split(",").map(x => x.trim()).filter(Boolean);
  // A token can't hold a space: '*' (a wildcard for name:) bridges one.
  const squash = s => s.trim().replace(/\s+/g, "*");
  /** @brief A tag: token's value: quoted when it holds a space or a quote. */
  const tagValue = t => /[\s"]/.test(t) ? `"${t.replace(/"/g, "")}"` : t;
  /** @brief A tag: token's value without its quotes. */
  const unquote = v => v.replace(/^"|"$/g, "").trim();
  /** @brief The extensions typed into the file type field: "epub, .PDF" -> ["epub", "pdf"]. */
  const fileTypes = s => String(s || "").toLowerCase().split(/[\s,|]+/).map(e => e.replace(/\W/g, "")).filter(Boolean);
  const $ = id => document.getElementById(id);

  /** @brief An empty builder state. */
  function blank() {
    return { text: [], dateField: "date", from: "", to: "", people: [], tagsIn: [], tagsOut: [],
             rating: "", kind: "", exts: [], camera: "", location: "", near: "", fav: false, orient: "", minSide: "" };
  }

  /** @brief Fold one token into `st`. @return true when the builder owns it. */
  function consume(st, tok) {
    const low = tok.toLowerCase();
    if (!tok.includes(":") && !DIM_RE.test(tok)) { st.text.push(tok); return true; }
    let m = low.match(/^min:?>=(\d+)$/);
    if (m && !st.minSide) { st.minSide = m[1]; return true; }
    m = tok.match(DATE_RE);
    if (m && !st.from && !st.to) {
      const [, field, op, a, b] = m;
      if (b && op) return false;
      st.dateField = field.toLowerCase() === "capturedate" ? "capture_date" : field.toLowerCase();
      if (b) { st.from = a; st.to = b; }
      else if (op === ">=") st.from = a;
      else if (op === "<=") st.to = a;
      else { st.from = a; st.to = a; }
      return true;
    }
    const i = tok.indexOf(":"), key = low.slice(0, i), val = tok.slice(i + 1);
    if (key === "name") {
      const terms = list(val);
      if (!terms.length || val.includes("|") || terms.some(t => t.startsWith("-"))) return false;
      st.people.push(...terms.map(t => t.replace(/^\+/, "")));
      return true;
    }
    if (key === "tag" || key === "-tag") {
      const t = unquote(val);
      if (!t || t.includes(",")) return false;
      (key === "tag" ? st.tagsIn : st.tagsOut).push(t);
      return true;
    }
    if (key === "rating" && /^>=\d+$/.test(val) && !st.rating) { st.rating = val.slice(2); return true; }
    if (key === "kind" && !st.kind && /^\w+$/.test(val)) {
      st.kind = KIND_ALIASES[val.toLowerCase()] || val.toLowerCase(); return true;
    }
    if (key === "ext" && !st.exts.length && /^[\w.|]+$/.test(val) && fileTypes(val).length) {
      st.exts = fileTypes(val); return true;
    }
    m = tok.match(/^exif:model:(.+)$/i);
    if (m && !st.camera) { st.camera = m[1].replace(/%/g, " "); return true; }
    if (key === "location" && val && !st.location) { st.location = val.replace(/\*/g, " "); return true; }
    if (key === "near" && val && !st.near) { st.near = val; return true; }
    if (key === "fav" && ["", "yes", "me"].includes(val.toLowerCase())) { st.fav = true; return true; }
    if (key === "ratio" && !st.orient && ORIENTS.some(o => o[0] && o[0] === val.toLowerCase())) {
      st.orient = val.toLowerCase(); return true;
    }
    return false;
  }

  /** @brief Split a query into builder state and the tokens it leaves alone.
   *  @return {st, keep, semantic}. */
  function parse(q) {
    const st = blank(), keep = [];
    q = String(q || "").trim();
    // A semantic query (sem: / ~) is one sentence, not tokens: keep it whole.
    if (/^(sem:|~)/i.test(q)) return { st, keep: [q], semantic: true };
    for (const tok of words(q)) if (!consume(st, tok)) keep.push(tok);
    return { st, keep, semantic: false };
  }

  /** @brief The builder's own tokens for a state. */
  function tokensFor(st) {
    const out = [];
    const f = st.dateField || "date";
    if (st.from && st.to) out.push(st.from === st.to ? `${f}:${st.from}` : `${f}:${st.from}..${st.to}`);
    else if (st.from) out.push(`${f}:>=${st.from}`);
    else if (st.to) out.push(`${f}:<=${st.to}`);
    if (st.people.length) out.push("name:" + st.people.map(squash).join(","));
    out.push(...st.tagsIn.map(t => "tag:" + tagValue(t)), ...st.tagsOut.map(t => "-tag:" + tagValue(t)));
    if (st.rating) out.push(`rating:>=${st.rating}`);
    if (st.kind) out.push(`kind:${st.kind}`);
    if (st.exts.length) out.push("ext:" + st.exts.join("|"));
    if (st.camera.trim()) out.push("exif:Model:" + st.camera.trim().replace(/\s+/g, "%"));
    if (st.location.trim()) out.push("location:" + squash(st.location));
    if (st.near.trim()) out.push("near:" + st.near.replace(/\s+/g, ""));
    if (st.fav) out.push("fav:yes");
    if (st.orient) out.push(`ratio:${st.orient}`);
    if (st.minSide) out.push(`min>=${parseInt(st.minSide, 10)}`);
    return out;
  }

  /** @brief The full query: free text, the kept tokens in their order, then the builder's. */
  function compose(st, keep) {
    return [...st.text, ...keep, ...tokensFor(st)].join(" ").trim();
  }

  /** @brief Read the form into a state. */
  function readForm() {
    const v = id => ($(id) ? $(id).value : "");
    const st = blank();
    st.text = words(v("sf_text"));
    st.dateField = v("sf_date_field") || "date";
    st.from = v("sf_from"); st.to = v("sf_to");
    st.people = list(v("sf_people"));
    st.tagsIn = list(v("sf_tags_in")); st.tagsOut = list(v("sf_tags_out"));
    st.rating = v("sf_rating"); st.kind = v("sf_kind"); st.exts = fileTypes(v("sf_ext")); st.camera = v("sf_camera");
    st.location = v("sf_location"); st.near = v("sf_near");
    st.fav = !!($("sf_fav") && $("sf_fav").checked);
    st.orient = v("sf_orient");
    st.minSide = /^\d+$/.test(v("sf_min").trim()) && +v("sf_min") > 0 ? v("sf_min").trim() : "";
    return st;
  }

  /** @brief Fill the form from a state. */
  function fillForm(st) {
    const set = (id, val) => { if ($(id)) $(id).value = val; };
    set("sf_text", st.text.join(" "));
    set("sf_date_field", st.dateField); set("sf_from", st.from); set("sf_to", st.to);
    set("sf_people", st.people.join(", "));
    set("sf_tags_in", st.tagsIn.join(", ")); set("sf_tags_out", st.tagsOut.join(", "));
    set("sf_rating", st.rating); fillKinds(st.kind); set("sf_ext", st.exts.join(", ")); set("sf_camera", st.camera);
    set("sf_location", st.location); set("sf_near", st.near);
    if ($("sf_fav")) $("sf_fav").checked = !!st.fav;
    if ($("sf_archived")) $("sf_archived").checked = typeof galleryView !== "undefined" && galleryView === "archive";
    set("sf_orient", st.orient); set("sf_min", st.minSide);
  }

  /** @brief The media menu: every supported type, plus `value` when the search names another. */
  function fillKinds(value) {
    const sel = $("sf_kind");
    if (!sel) return;
    const rows = [["", T("any")], ...kinds.map(k => [k.id, k.label])];
    if (value && !kinds.some(k => k.id === value)) rows.push([value, value]);
    sel.innerHTML = opts(rows);
    sel.value = value;
    fillTypes();
  }

  /** @brief File type suggestions: the chosen media type's, or everyone's. */
  function fillTypes() {
    const chosen = $("sf_kind").value;
    const exts = new Set(kinds.filter(k => !chosen || k.id === chosen).flatMap(k => k.exts));
    $("sf_ext_list").innerHTML = opts([...exts].sort().map(e => [e, ""]));
  }

  /** @brief The media types this install supports (loaded once). */
  function loadKinds() {
    if (!kindsPromise) {
      kindsPromise = fetch("/api/search_sort/kinds").then(r => r.json()).then(d => {
        kinds = (d && d.kinds) || [];
        fillKinds($("sf_kind").value);
      }).catch(() => { kindsPromise = null; });
    }
    return kindsPromise;
  }

  /** @brief Show or hide the advanced filters beside the form. */
  function toggleAdvanced(open) {
    $("sf_adv").classList.toggle("hidden", !open);
    $("sf_more").setAttribute("aria-expanded", String(open));
    place();
  }

  /** @brief Put the form under its button, inside the window, and the advanced filters on the
   *  side that has room: right, else left, else below. */
  function place() {
    const pop = $("sf_pop"), btn = $("sf_btn");
    if (!pop || !btn || pop.classList.contains("hidden")) return;
    const edge = 12, gap = 6, at = btn.getBoundingClientRect();
    const main = $("sf_main").offsetWidth, adv = $("sf_adv").offsetWidth;
    let left = Math.max(edge, Math.min(at.right - main, window.innerWidth - main - edge));
    let side = "row";
    if (adv && left + main + gap + adv > window.innerWidth - edge) {
      side = left - gap - adv >= edge ? "row-reverse" : "column";
      if (side === "row-reverse") left -= gap + adv;
    }
    pop.style.flexDirection = side;
    pop.style.left = left + "px";
    pop.style.maxHeight = window.innerHeight - 2 * edge + "px";
    pop.style.top = Math.max(edge, Math.min(at.bottom + 8, window.innerHeight - edge - pop.offsetHeight)) + "px";
  }

  /** @brief Token prefixes from /api/info's "search" section (loaded once). */
  function loadInfo() {
    if (!infoPromise) {
      infoPromise = fetch("/api/info").then(r => r.json()).then(d => {
        const set = new Set();
        for (const sec of (d && d.sections) || []) {
          if (sec.id !== "search") continue;
          for (const row of sec.rows || []) {
            for (const m of String(row.token || "").matchAll(/(?:^|[\s/])-?([a-z_]+):/gi)) set.add(m[1].toLowerCase() + ":");
          }
        }
        prefixes = set;
      }).catch(() => { prefixes = new Set(); });
    }
    return infoPromise;
  }

  /** @brief Show the rows whose tokens exist; fetch suggestions for the visible ones. */
  function applyVisibility() {
    const pop = $("sf_pop");
    if (!pop) return;
    pop.querySelectorAll("[data-sf-need]").forEach(row => {
      const needs = row.dataset.sfNeed.split(" ");
      let ok = needs.every(n => n === "view:archive" ? !!(window._galleryViews && window._galleryViews.archive)
        : !!(prefixes && prefixes.has(n)));
      row.classList.toggle("hidden", !ok);
    });
    if (prefixes && prefixes.has("person:")) suggest("sf_people_list", "/api/persons/directory",
      d => (d.people || []).map(p => p.name));
    if (prefixes && prefixes.has("exif:")) suggest("sf_camera_list", "/api/search_sort/values?ns=exif&tag=Model",
      d => (d.values || []).map(v => v.value));
  }

  /** @brief Fill a datalist from an endpoint once. */
  function suggest(listId, url, pick) {
    if (suggested[listId]) return;
    suggested[listId] = true;
    fetch(url).then(r => r.json()).then(d => {
      const dl = $(listId);
      if (!dl || !d || d.success === false) return;
      dl.innerHTML = pick(d).slice(0, 200).map(v => `<option value="${_esc(v)}"></option>`).join("");
    }).catch(() => { });
  }

  /** @brief Light the icon while the box carries builder tokens. */
  function sync() {
    const btn = $("sf_btn"), si = $("search_input");
    if (!btn || !si) return;
    const on = tokensFor(parse(si.value).st).length > 0;
    btn.classList.toggle("sf-on", on);
    btn.title = on ? T("filters_active") : T("filters");
  }

  /** @brief Show or hide the form; opening refills it from the box. */
  function toggle(force) {
    const si = $("search_input");
    if (!si) return;
    if (!$("sf_pop")) {
      if (force === false) return;
      document.body.insertAdjacentHTML("beforeend", form());
    }
    const pop = $("sf_pop");
    const open = force !== undefined ? !!force : pop.classList.contains("hidden");
    pop.classList.toggle("hidden", !open);
    if (!open) return;
    if (typeof hideQuickFilters === "function") hideQuickFilters();
    const p = parse(si.value);
    fillForm(p.st);
    if ($("sf_sem_note")) $("sf_sem_note").classList.toggle("hidden", !p.semantic);
    applyVisibility();
    toggleAdvanced(!!(p.st.camera || p.st.location || p.st.near || p.st.orient || p.st.minSide)
      || !$("sf_adv").classList.contains("hidden"));
    loadInfo().then(() => { applyVisibility(); place(); });
    loadKinds();
  }

  /** @brief Write the form into the search box (keeping foreign tokens) and search. */
  function apply() {
    const si = $("search_input");
    if (!si) return;
    const p = parse(si.value), st = readForm();
    // Filters don't apply to a semantic ranking: a filled form replaces it.
    if (!p.semantic || st.text.length || tokensFor(st).length) si.value = compose(st, p.semantic ? [] : p.keep);
    const arc = $("sf_archived");
    if (arc && !arc.closest(".hidden") && typeof setGalleryView === "function" && typeof galleryView !== "undefined") {
      const want = arc.checked ? "archive" : (galleryView === "archive" ? "grid" : galleryView);
      if (want !== galleryView) setGalleryView(want);
    }
    toggle(false);
    si.dispatchEvent(new Event("input", { bubbles: true }));
    sync();
  }

  /** @brief Drop every builder-owned token from the box (foreign ones stay) and search. */
  function clear() {
    const si = $("search_input");
    if (!si) return;
    fillForm(blank());
    si.value = compose(blank(), parse(si.value).keep);
    toggle(false);
    si.dispatchEvent(new Event("input", { bubbles: true }));
    sync();
  }

  const opts = arr => arr.map(([v, l]) => `<option value="${v}">${esc(l)}</option>`).join("");
  const inp = "w-full bg-gray-700 rounded border border-gray-600 px-1.5 py-0.5 text-xs text-gray-100";
  const row = (label, body, need) =>
    `<div class="sf-row"${need ? ` data-sf-need="${need}"` : ""}><label class="sf-label">${esc(label)}</label>${body}</div>`;
  const funnel = `<svg viewBox="0 0 16 16" width="12" height="12" fill="currentColor" aria-hidden="true">
      <path d="M1.5 2h13l-5 6v5l-3 1.5V8z"/></svg>`;

  const panel = "sf-panel bg-gray-800 border border-gray-600 rounded shadow-lg p-2 flex flex-col gap-1.5";
  /** @brief The form's markup, added to the page when it is first opened. */
  const form = () => `<div id="sf_pop" class="hidden text-xs text-gray-200">
       <div id="sf_main" class="${panel}">
         <div id="sf_sem_note" class="hidden text-amber-300">${esc(T("sem_note"))}</div>
         ${row(T("text"), `<input id="sf_text" type="text" class="${inp}" placeholder="${esc(T("text_ph"))}">`)}
         ${row(T("date"), `<div class="flex flex-col gap-1">
             <select id="sf_date_field" class="${inp}">${opts(DATE_FIELDS)}</select>
             <div class="flex gap-1 items-center"><input id="sf_from" type="date" class="${inp}" title="${esc(T("from"))}">
               <span class="text-gray-500">-</span><input id="sf_to" type="date" class="${inp}" title="${esc(T("to"))}"></div></div>`)}
         ${row(T("media"), `<select id="sf_kind" class="${inp}"></select>`, "kind:")}
         ${row(T("file_type"), `<input id="sf_ext" type="text" list="sf_ext_list" class="${inp}" placeholder="${esc(T("file_type_ph"))}">
             <datalist id="sf_ext_list"></datalist>`, "ext:")}
         ${row(T("people"), `<input id="sf_people" type="text" list="sf_people_list" class="${inp}" placeholder="${esc(T("people_ph"))}">
             <datalist id="sf_people_list"></datalist>`, "name:")}
         ${row(T("tags"), `<div class="flex flex-col gap-1">
             <input id="sf_tags_in" type="text" class="${inp}" placeholder="${esc(T("tags_in_ph"))}">
             <input id="sf_tags_out" type="text" class="${inp}" placeholder="${esc(T("tags_out_ph"))}"></div>`, "tag:")}
         ${row(T("rating"), `<select id="sf_rating" class="${inp}">${opts([["", T("any")], ["1", T("stars_min", { n: 1 })], ["2", T("stars_min", { n: 2 })],
             ["3", T("stars_min", { n: 3 })], ["4", T("stars_min", { n: 4 })], ["5", T("stars_5")]])}</select>`, "rating:")}
         <div class="flex gap-3 flex-wrap">
           <label class="flex items-center gap-1 hidden" data-sf-need="fav:"><input id="sf_fav" type="checkbox"> ${esc(T("favorites"))}</label>
           <label class="flex items-center gap-1 hidden" data-sf-need="view:archive" title="${esc(T("archived_tip"))}"><input id="sf_archived" type="checkbox"> ${esc(T("archived"))}</label>
         </div>
         <div class="flex items-center gap-1 pt-1 border-t border-gray-700">
           ${cimButton({ label: T("advanced"), id: "sf_more", variant: "neutral", size: "xs" })}
           <span class="flex-1"></span>
           ${cimButton({ label: T("clear"), id: "sf_clear", variant: "neutral", size: "xs" })}
           ${cimButton({ label: _t("common.apply"), id: "sf_apply", variant: "primary", size: "xs" })}
         </div>
       </div>
       <div id="sf_adv" class="hidden ${panel}">
         <div class="text-gray-400 font-medium">${esc(T("advanced"))}</div>
         ${row(T("camera"), `<input id="sf_camera" type="text" list="sf_camera_list" class="${inp}" placeholder="${esc(T("camera_ph"))}">
             <datalist id="sf_camera_list"></datalist>`, "exif:")}
         ${row(T("place"), `<input id="sf_location" type="text" class="${inp}" placeholder="${esc(T("place_ph"))}">`, "location:")}
         ${row(T("near"), `<input id="sf_near" type="text" class="${inp}" placeholder="${esc(T("near_ph"))}">`, "near:")}
         ${row(T("orientation"), `<select id="sf_orient" class="${inp}">${opts(ORIENTS)}</select>`, "ratio:")}
         ${row(T("short_side"), `<input id="sf_min" type="number" min="0" step="1" class="${inp}" placeholder="${esc(T("short_side_ph"))}">`)}
       </div>
     </div>`;

  registerControlButton("search_tools",
    `<span class="relative flex items-center" id="sf_wrap">
       <button type="button" id="sf_btn" title="${esc(T("filters"))}" aria-label="${esc(T("filters"))}"
         class="cim-btn cim-btn-neutral cim-btn-xs text-gray-300">${funnel}</button>
     </span>`);

  /** @brief Keep the box's text clear of the icons inside it. */
  function pad() {
    const si = $("search_input");
    const tools = si && si.parentElement && si.parentElement.querySelector('[data-ext-area="search_tools"]');
    if (tools && tools.offsetWidth > 0) si.style.paddingRight = (tools.offsetWidth + 8) + "px";
  }

  document.addEventListener("click", e => {
    const t = e.target;
    if (!(t instanceof Element)) return;
    if (t.closest("#sf_btn")) { toggle(); return; }
    if (t.closest("#sf_apply")) { apply(); return; }
    if (t.closest("#sf_more")) { toggleAdvanced($("sf_adv").classList.contains("hidden")); return; }
    if (t.closest("#sf_clear")) { clear(); return; }
    const pop = $("sf_pop");
    if (pop && !pop.classList.contains("hidden") && !t.closest("#sf_pop")) toggle(false);
  });
  document.addEventListener("keydown", e => {
    const pop = $("sf_pop");
    if (!pop || pop.classList.contains("hidden")) return;
    if (e.key === "Escape") toggle(false);
    else if (e.key === "Enter" && e.target instanceof Element && e.target.closest("#sf_pop") && !e.target.closest("button")) {
      e.preventDefault(); apply();
    }
  });
  document.addEventListener("input", e => { if (e.target.id === "search_input") sync(); });
  document.addEventListener("change", e => { if (e.target.id === "sf_kind") fillTypes(); });
  window.addEventListener("resize", () => { pad(); place(); });
  setTimeout(pad, 0);
  sync();
})();