/* Actions (actions module): the user's favorite actions as one-click buttons and a picker
 * (group -> action -> Run, with a star to keep the picked one as a favorite), in three
 * places: the editor's Edit tab (the open file), the bulk bar (the selection) and the comic
 * reader (the page shown, or all of them). Every action arrives from /api/actions as a declared button's spec
 * (url /api/actions/run, its id in the body), so module_ui.js runs it: the same confirm,
 * busy label, reply handling (apply / refile / reload, toasts, background jobs) as any
 * declared button. Favorites are the per-user setting actions_favorites, saved through
 * /api/user/settings (null: back to the admin's list). */
(function () {
  "use strict";
  const T = (k, p) => _t("actions.ui." + k, p);
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let data = { groups: [], actions: [], starred: [], can_star: false };
  let lastMeta = null;
  // the picker's choice per place, kept across redraws: {file|selection|comic: {group, action}}
  const picked = {};

  const byId = id => data.actions.find(a => a.id === id);
  /** @brief The open comic (comics module): comicState, or null. */
  const openComic = () => (typeof comicState !== "undefined" && comicState.target ? comicState : null);
  /** @brief Action `a` as a button for a place. In the comic reader "page" is the page shown and
   *  "pages" all of them ("comic": either). A folder comic's pages are library files; an
   *  archive's are not, so only the actions the server runs on them are offered. */
  function specOf(a, scope) {
    if (!a) return null;
    if (scope === "comic") return specOf(a, "page") || specOf(a, "pages");
    if (scope !== "page" && scope !== "pages") return scope === "file" ? a.file : a.selection;
    const comic = openComic(), s = scope === "page" ? a.file : a.selection;
    if (!comic || !s || (comic.kind === "folder" ? scope === "pages" && s.web_call : !a.pages)) return null;
    return s;
  }

  async function load() {
    try {
      const d = await fetch("/api/actions").then(r => r.json());
      if (d && d.success !== false) data = d;
    } catch (e) { /* keep the last list */ }
    draw();
  }
  window.cimActionsReload = load;

  // -- drawing ------------------------------------------------------------------
  /** @brief The favorites with a button for this place, in the user's order. */
  function favorites(scope) {
    return (data.starred || []).map(byId).filter(a => specOf(a, scope));
  }

  function favButtons(scope, size) {
    return favorites(scope).map(a => {
      const s = specOf(a, scope);
      const when = s.when ? ` data-ui-when="${esc(s.when)}"` : "";
      const hide = s.when && !(lastMeta && lastMeta[s.when]) ? ' style="display:none"' : "";
      return `<span class="contents"${when}${hide}>` + cimButton({ label: a.label, size, variant: "tertiary",
        title: a.title || s.title || undefined,
        // cimButton escapes the attribute itself: plain JSON here
        onclick: `cimActionRun(${JSON.stringify(a.id)}, ${JSON.stringify(scope)}, this)` }) + "</span>";
    }).join("");
  }

  function groupsFor(scope) {
    return (data.groups || []).filter(gr => data.actions.some(a => a.group === gr.id && specOf(a, scope)));
  }

  function pickerHtml(scope) {
    const groups = groupsFor(scope);
    if (!groups.length) return "";
    const p = picked[scope] || (picked[scope] = {});
    if (!groups.some(gr => gr.id === p.group)) p.group = groups[0].id;
    const acts = data.actions.filter(a => a.group === p.group && specOf(a, scope));
    if (!acts.some(a => a.id === p.action)) p.action = acts[0] && acts[0].id;
    const cur = byId(p.action);
    const cls = "flex-1 min-w-0 p-1 bg-gray-700 rounded border border-gray-600 text-white text-xs";
    const star = data.can_star && scope !== "comic" && cur
      ? `<button type="button" class="px-1.5 text-base leading-none ${cur.starred ? "text-amber-300" : "text-gray-400"} hover:text-amber-200"
           title="${esc(T(cur.starred ? "unstar" : "star"))}" aria-pressed="${cur.starred}"
           onclick="cimActionStar(${_jsArg(cur.id)}, ${!cur.starred})">${cur.starred ? "★" : "☆"}</button>` : "";
    return `<div class="flex items-center gap-1" data-actions-picker="${scope}">
        <select class="${cls}" title="${esc(T("group"))}"
          onchange="cimActionPick(${_jsArg(scope)}, this.value, null)">
          ${groups.map(gr => `<option value="${esc(gr.id)}"${gr.id === p.group ? " selected" : ""}>${esc(gr.label)}</option>`).join("")}
        </select>
        <select class="${cls}${acts.length < 2 ? " hidden" : ""}" title="${esc(T("action"))}"
          onchange="cimActionPick(${_jsArg(scope)}, null, this.value)">
          ${acts.map(a => `<option value="${esc(a.id)}"${a.id === p.action ? " selected" : ""}>${esc(a.label)}</option>`).join("")}
        </select>${star}
      </div>` + (scope === "comic" ? ["page", "pages"].filter(s => specOf(cur, s)).map(s =>
      cimButton({ label: T("run_" + s), variant: "primary", size: "xs", title: (cur && cur.title) || "",
        onclick: `cimActionRun(${JSON.stringify(p.action)}, ${JSON.stringify(s)}, this)` })).join("") :
      cimButton({ label: acts.length === 1 && cur ? cur.label : T(scope === "file" ? "run_file" : "run_selection"),
        variant: "primary", size: scope === "file" ? "sm" : "xs", cls: scope === "file" ? "w-full" : "",
        title: cur ? (cur.title || "") : "",
        onclick: `cimActionRun(${JSON.stringify(p.action || "")}, ${JSON.stringify(scope)}, this)` }));
  }

  function draw() {
    // the Edit tab: favorites, then the picker
    const edit = document.getElementById("actions_panel");
    if (edit) {
      const favs = favButtons("file", "sm");
      const reset = data.own && data.can_star
        ? `<button type="button" class="self-end text-[10px] text-gray-400 hover:text-indigo-300 underline"
             data-actions-reset title="${esc(T("reset_title"))}" onclick="cimActionsResetFavorites()">${esc(T("reset"))}</button>` : "";
      edit.innerHTML = (favs ? `<div class="flex flex-wrap gap-1" data-actions-favs="file">${favs}</div>` : "") +
        `<div class="flex flex-col gap-1">${pickerHtml("file")}${reset}</div>`;
      edit.classList.toggle("hidden", !favs && !groupsFor("file").length);
    }
    // the bulk bar
    const bulk = document.getElementById("actions_bulk");
    if (bulk) {
      const favs = favButtons("selection", "xs");
      const picker = pickerHtml("selection");
      bulk.innerHTML = (favs || picker)
        ? `<div class="w-full flex flex-col gap-1 border-b border-gray-700 pb-2 mb-1">
             <span class="text-[10px] font-bold uppercase tracking-wider text-indigo-300">${esc(T("title"))}</span>
             ${favs ? `<div class="flex flex-wrap gap-1">${favs}</div>` : ""}
             <div class="flex items-center gap-1">${picker}</div></div>` : "";
    }
    // the comic reader: its pages
    const comic = document.getElementById("actions_comic");
    if (comic) {
      const picker = pickerHtml("comic");
      comic.innerHTML = picker ? `<span class="inline-flex items-center gap-1">${picker}</span>` : "";
    }
    if (window.CIMFeatures && CIMFeatures.apply) CIMFeatures.apply();
  }

  window.cimActionPick = function (scope, group, action) {
    const p = picked[scope] || (picked[scope] = {});
    if (group !== null) { p.group = group; p.action = null; }
    if (action !== null) p.action = action;
    draw();
  };

  /** @brief Run an action on the comic reader's page ("page") or on all its pages ("pages"),
   *  then show the page and what the comic says again. */
  async function runOnComic(spec, scope, el) {
    const comic = openComic(), one = scope === "page";
    if (comic.kind === "folder") {
      await cimRunButton({ ...spec, needs: null }, el,
        one ? { filename: comic.pageFiles[comic.idx] } : { filenames: comic.pageFiles.slice() });
      if (openComic() === comic) showComicPage(comic.idx);
      return;
    }
    await cimRunButton({ ...spec, needs: null, on_done: null }, el,
      { comic: comic.target, ...(one && { pages: [comic.idx] }) });
    window.dispatchEvent(new CustomEvent("cim:book-saved", { detail: { rel_path: comic.target, fields: [] } }));
  }

  /** @brief Run action `id` on the open file ("file"), the selection ("selection") or the
   *  comic reader's page or pages ("page", "pages"). */
  window.cimActionRun = async function (id, scope, el) {
    const a = byId(id);
    const spec = specOf(a, scope);
    if (!spec) { alert(T("none")); return; }
    if (spec.web_call) {                       // an action with a dialog of its own (Upscale)
      try { new Function(spec.web_call)(); } catch (e) { console.error(e); }
      return;
    }
    if (scope === "page" || scope === "pages") await runOnComic(spec, scope, el);
    else await cimRunButton(spec, el);
  };

  /** @brief Star (on) or unstar an action for the requester: their own favorites list. */
  window.cimActionStar = async function (id, on) {
    const list = (data.starred || []).filter(x => x !== id);
    if (on) list.push(id);
    try {
      const d = await fetch("/api/user/settings", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ actions_favorites: list }) }).then(r => r.json());
      if (d.success === false) { alert(T("star_failed", { error: d.error || "" })); return; }
    } catch (e) { alert(T("star_failed", { error: "" })); return; }
    await load();
  };

  /** @brief Back to the admin's favorites. */
  window.cimActionsResetFavorites = async function () {
    try {
      const d = await fetch("/api/user/settings", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ actions_favorites: null }) }).then(r => r.json());
      if (d.success === false) { alert(T("star_failed", { error: d.error || "" })); return; }
    } catch (e) { alert(T("star_failed", { error: "" })); return; }
    await load();
  };

  // -- wiring -----------------------------------------------------------------------
  function init() {
    if (window.registerControlButton) {
      registerControlButton("ai_tools", '<div id="actions_panel" class="flex flex-col gap-2"></div>');
      registerControlButton("gallery_bulk", '<div id="actions_bulk" class="w-full"></div>');
      registerControlButton("comic_tools", '<span id="actions_comic" class="contents"></span>');
    }
    if (window.registerFileMetaHook) registerFileMetaHook(meta => { lastMeta = meta; });
    // presets or favorites may have changed in Settings
    window.addEventListener("cim:settings-closed", load);
    window.addEventListener("cim:comic-open", draw);
    load();
  }
  if (document.readyState === "loading") window.addEventListener("DOMContentLoaded", init);
  else init();
})();
