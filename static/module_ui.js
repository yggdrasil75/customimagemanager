/* Declared module UI: widgets a module describes in Python (host.add_button,
 * add_settings_section, add_left_tab, add_controls_tab, add_tile_badge; panels are
 * module_panels.js) and the core renders, so a module ships no JS of its own for them. The descriptors
 * arrive inlined in the page as window.CIM_MODULE_UI (/api/module_ui otherwise).
 */
(function () {
  "use strict";
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const TONE = { ok: "text-green-400", warn: "text-amber-300", danger: "text-red-400", muted: "text-gray-500" };
  const when = t => t ? new Date(t * 1000).toLocaleString() : "";

  /** @param chunk  send a long selection part by part (gallery.js postChunked): a route that
   *                works through its files before it answers. */
  async function post(url, body, chunk) {
    const r = await (chunk ? postChunked : fetch)(url, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}) });
    const ct = (r.headers.get("Content-Type") || "");
    if (r.ok && !ct.includes("json")) {       // a file: the browser saves it
      const name = (r.headers.get("Content-Disposition") || "").match(/filename\*?=(?:UTF-8'')?"?([^";]+)/);
      const url2 = URL.createObjectURL(await r.blob());
      const a = document.createElement("a"); a.href = url2;
      a.download = name ? decodeURIComponent(name[1]) : "download";
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url2), 10000);
      return { success: true };
    }
    let d = null;
    try { d = await r.json(); } catch (e) { d = null; }
    if (!d) d = { success: r.ok, error: r.ok ? "" : `HTTP ${r.status}` };
    if (window.awaitBulk) d = await awaitBulk(d);
    // a route of the module answers in its own shape: failure is an explicit no, or an error
    if (d.success === undefined) d.success = d.ok !== false && !d.error;
    return d;
  }

  /** @brief What a declared button sends (and a dialog it opens gets as its context):
   *  the open file, the selection or the listing scope its `needs` names (see
   *  registerGalleryScope); null (after telling the user) when
   *  there is none. */
  function needsBody(b) {
    const body = {};
    if (b.needs === "file") {
      if (!window.currentFile) { alert(_t("module_ui.select_image")); return null; }
      body.filename = window.currentFile;
    } else if (b.needs === "selection") {
      body.filenames = [...(window.selectedFiles || [])];
      if (!body.filenames.length) { alert(_t("module_ui.select_files")); return null; }
      // the open file, when it is one of them (a new stack's cover)
      if (window.currentFile && body.filenames.includes(window.currentFile)) body.filename = window.currentFile;
    } else if (b.needs === "folder") {
      // the folder the gallery shows (gallery.js currentFolder)
      body.folder = (typeof currentFolder !== "undefined" && currentFolder !== "/") ? (currentFolder || "") : "";
      if (!body.folder) { alert(_t("module_ui.open_folder_first")); return null; }
    } else if (b.needs) {
      const sc = (window._galleryScopes || {})[b.needs];
      body[b.needs] = (typeof galleryScopeArgs === "function" && galleryScopeArgs()[b.needs]) || "";
      if (!body[b.needs]) { if (sc && sc.missing) alert(sc.missing()); return null; }
    }
    if (b.body) Object.assign(body, b.body);   // fixed fields (add_button body=: an action's id)
    return body;
  }

  /** @brief A declared button with `opens`: its dialog panel, given what the button needs. */
  window.cimUiOpen = function (id) {
    const b = window._cimUiButtons[id];
    const body = b && needsBody(b);
    if (body && window.CIMPanels) CIMPanels.open(b.opens, body);
  };

  /** @brief Run a declared button's handler and apply its reply.
   *  @param extra  fields merged into the body last (the comic reader's pages as filenames). */
  async function runButton(b, el, extra) {
    const body = needsBody(b);
    if (!body) return;
    if (extra) Object.assign(body, extra);
    if (b.options && b.options.length && el) {
      const sel = el.parentElement && el.parentElement.querySelector("select[data-ui-option]");
      if (sel) body.option = sel.value;
    }
    if (b.confirm && !confirm(b.confirm)) return;
    if (b.ask) {                                // one value asked first (add_button ask=)
      const v = prompt(b.ask.label, "");
      if (v === null || !String(v).trim()) return;
      body[b.ask.field] = v;
    }
    const og = el ? el.textContent : "";
    if (el) { el.disabled = true; el.textContent = b.busy || (b.label + "..."); }
    try {
      if (window.flushAutosave) await flushAutosave();
      const d = await post(b.url, body, b.chunk);
      if (!d.success) { alert(_t("module_ui.action_failed", { action: b.label || _t("module_ui.action"), error: d.error || "" })); return; }
      if (b.on_done === "apply" && window.applyAiResult) applyAiResult(d, body.filename);
      if (d.errors && d.errors.length && (d.background || !d.message))
        showToast(_t("module_ui.some_failed", { action: b.label || _t("module_ui.action"), n: d.errors.length, error: d.errors[0] }));
      else if (d.message || d.note) showToast(d.message || d.note);
      if (d.tiles && window.refreshTiles) refreshTiles(d.tiles);   // changed rows: those tiles only
      // an overlay layer the reply drew on (a skeleton just estimated): shown, and the file's
      // drawing asked again
      if (d.show_layer && window.cimOverlay) {
        cimOverlay.toggle(d.show_layer, true);
        if (window.currentFile && cimOverlay.forget) cimOverlay.forget(window.currentFile);
        if (typeof drawCanvas === "function") drawCanvas();
      }
      /** @brief Read the open file again; a reader showing it as a page (a comic) stays open. */
      const reopen = () => selectFile(window.currentFile, { keepCentre: typeof showsViewerFile === "function"
        && !showsViewerFile(window._mediaModes[mediaMode]) });
      if (b.on_done === "refile" && window.currentFile && window.selectFile) reopen();
      if (b.on_done === "reload") {
        if (window.loadGallery) loadGallery();
        if (window.currentFile && window.selectFile && body.filenames && body.filenames.includes(window.currentFile)) reopen();
        if (window.refreshReviewCount) refreshReviewCount();
      }
      if (b.on_done === "show_files") showFiles(b, body, d);
      if (d.reconnect) awaitRestart(d, null);
    } catch (e) {
      alert(_t("module_ui.network_error", { action: b.label || "" }));
    } finally {
      if (el) { el.disabled = false; el.textContent = og; }
    }
  }
  /** @brief on_done "show_files": the reply's files replace the gallery listing. A module
   *  that shows some kinds its own way cancels the cim:show-files event (detail: the
   *  button, the request body and the reply). */
  function showFiles(b, body, d) {
    const ev = new CustomEvent("cim:show-files", { cancelable: true, detail: { button: b, body, reply: d } });
    if (!document.dispatchEvent(ev) || !window.renderGallery) return;
    const files = d.files || [];
    if (typeof totalFiles !== "undefined") totalFiles = files.length;
    renderGallery(files);
    if (window.updatePager) updatePager();
  }
  window._cimUiButtons = {};
  window.cimUiRun = function (id, el) { const b = window._cimUiButtons[id]; if (b) runButton(b, el); };
  /** @brief Run a button spec that is not among the declared ones (the actions module's
   *  actions: the same body, confirm, busy label, reply handling and job following). */
  window.cimRunButton = function (b, el, extra) { return runButton(b, el, extra); };

  function buttons(list) {
    if (!window.registerControlButton) return;
    for (const b of list) {
      if (b.web === false) continue;            // drawn by other front ends only (add_button web=False)
      const id = "ui_btn_" + b.module_id + "_" + b.id;
      window._cimUiButtons[id] = b;
      // web_call: the module's own web UI opens (a dialog of its JS); opens: a declared
      // dialog panel (module_panels.js); else the button posts
      const spec = { label: b.label, id, onclick: b.web_call || (b.tab ? `setPane(${JSON.stringify(b.tab)})`
                     : b.opens ? `cimUiOpen('${id}')` : `cimUiRun('${id}', this)`),
        feature: b.feature || undefined, variant: b.variant || "secondary", title: b.title || undefined,
        // when=: shown only while that field of the open file's metadata is set (syncWhen)
        // kinds=: shown only for an open file of those media kinds
        attrs: b.when || b.kinds ? { ...(b.when && { "data-ui-when": b.when }),
                                     ...(b.kinds && { "data-ui-kinds": b.kinds.join(" ") }) } : undefined,
        hidden: !!b.when };
      // views: only in those gallery views (gallery.js shows / hides [data-gviews])
      const gv = b.views && b.views.length ? ` data-gviews="${esc(b.views.join(" "))}"` : "";
      if (b.options && b.options.length) {
        // [select][button] as one control; the select is read when the button runs
        const sel = `<select data-ui-option${b.needs === "file" && b.options.some(o => o.kinds) ? ` data-ui-option-of="${esc(id)}"` : ""} class="text-xs bg-gray-700 border border-gray-600 rounded px-1 py-1 text-white">`
          + b.options.map(o => `<option value="${esc(o.value)}">${esc(o.label || o.value)}</option>`).join("") + `</select>`;
        const html = `<span class="contents"${gv}${b.feature ? ` data-feature="${esc(b.feature)}"` : ""}>${sel}${cimButton({ size: "sm", ...spec })}</span>`;
        registerControlButton(b.area, html);
      } else if (gv) {
        registerControlButton(b.area, `<span class="contents"${gv}>${cimButton({ size: "sm", ...spec })}</span>`);
      } else {
        registerControlButton(b.area, spec);
      }
    }
    if (window.applyGalleryViewButtons) applyGalleryViewButtons();
    if (window.registerFileMetaHook && !buttons._whenHooked) {
      buttons._whenHooked = true;
      registerFileMetaHook(meta => syncWhen(meta));
    }
  }
  /** @brief Show the buttons that fit the open file: when= ones whose field its metadata has
   *  set, kinds= ones made for its media kind; a select offers the options for that kind. */
  function syncWhen(meta) {
    const kind = meta && meta.media_kind;
    const fits = kinds => !kind || !kinds || kinds.includes(kind);
    document.querySelectorAll("[data-ui-when], [data-ui-kinds]").forEach(el => {
      const field = el.getAttribute("data-ui-when"), kinds = el.getAttribute("data-ui-kinds");
      const on = (!field || !!(meta && meta[field])) && fits(kinds && kinds.split(" "));
      el.style.display = on ? "" : "none";
    });
    document.querySelectorAll("select[data-ui-option-of]").forEach(sel => {
      const b = window._cimUiButtons[sel.dataset.uiOptionOf];
      if (!b) return;
      const was = sel.value, opts = b.options.filter(o => fits(o.kinds));
      sel.innerHTML = opts.map(o => `<option value="${esc(o.value)}">${esc(o.label || o.value)}</option>`).join("");
      if (opts.some(o => o.value === was)) sel.value = was;
    });
  }

  /** @brief host.add_gallery_view: a mode of the gallery's view switcher whose files a
   *  module's route lists; the gallery draws them as its own listing (gallery.js). */
  function galleryViews(list) {
    if (!window.registerGalleryView) return;
    for (const v of list) registerGalleryView({ id: v.id, label: v.label, title: v.title || undefined,
      feature: v.feature || undefined, source: v.url });
  }

  /** @brief An action replied reconnect: true (the server restarts): wait for a server
   *  with another boot_id (or one asking for a sign-in), then reload the page. The
   *  reply's boot_id is the old process's; without it, wait until the server has gone. */
  async function awaitRestart(d, msgEl) {
    const say = t => { if (msgEl) msgEl.textContent = t; else if (window.showToast) showToast(t); };
    say(_t("server_restart.waiting"));
    const old = d.boot_id || null;
    let gone = false;
    for (let i = 0; i < 600; i++) {
      await new Promise(r => setTimeout(r, 1000));
      let r = null;
      try { r = await fetch("/api/state", { cache: "no-store" }); } catch (e) { gone = true; continue; }
      if (r.status === 401 || r.status === 403) { if (gone || old) return location.reload(); continue; }
      if (!r.ok) { gone = true; continue; }
      let s = null;
      try { s = await r.json(); } catch (e) { continue; }
      if (old ? s.boot_id && s.boot_id !== old : gone) return location.reload();
    }
    say(_t("server_restart.gone"));
  }
  window.cimAwaitRestart = awaitRestart;

  // -- settings sections --------------------------------------------------------
  const timers = {};
  function renderStatus(el, d, sec) {
    if (!el) return;
    if (!d || d.success === false) { el.innerHTML = `<div class="text-red-400">${esc((d && d.error) || "status unavailable")}</div>`; return; }
    if (d.view) d = d.view;                     // a route that keeps its own fields beside the view
    let h = "";
    for (const l of d.lines || []) h += `<div>${esc(l)}</div>`;
    if (d.rows && d.rows.length) h += `<table class="text-[11px]"><tbody>${d.rows.map(r =>
      `<tr><td class="pr-3 text-gray-500">${esc(r.label)}</td><td class="${TONE[r.tone] || ""}">${esc(r.value)}</td></tr>`).join("")}</tbody></table>`;
    if (d.list && d.list.length) h += `<ul class="mt-1">${d.list.map(i => `<li class="${TONE[i.tone] || ""}">${esc(i.text)}</li>`).join("")}</ul>`;
    if (d.table) h += `<table class="w-full text-[11px] mt-1">${d.table.head ? `<thead><tr>${d.table.head.map(c => `<th class="text-left text-gray-500 font-normal">${esc(c)}</th>`).join("")}</tr></thead>` : ""}<tbody>${(d.table.rows || []).map(r =>
      `<tr class="${TONE[r.tone] || ""}">${(r.cells || r).map(c => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
    if (d.log && d.log.length) h += `<div class="mt-2 text-gray-500">${_t("module_ui.log")}</div><ul class="text-[11px] text-gray-400">${d.log.map(l =>
      `<li>${esc(when(l.at))}${l.at ? " - " : ""}${esc(l.text)}</li>`).join("")}</ul>`;
    if (d.note) h += `<div class="text-[10px] text-gray-500 mt-1">${esc(d.note)}</div>`;
    const box = el.closest("[data-ui-section]");
    // state beside the buttons, link at the end of them (inline when the section has none)
    const stateEl = box.querySelector("[data-ui-state]");
    if (stateEl) { stateEl.textContent = d.state || ""; stateEl.className = "text-xs " + (TONE[d.state_tone] || "text-gray-400"); }
    else if (d.state) h += `<div class="${TONE[d.state_tone] || ""}">${esc(d.state)}</div>`;
    const linkEl = box.querySelector("[data-ui-link]");
    if (linkEl) {
      linkEl.classList.toggle("hidden", !d.link);
      if (d.link) { linkEl.href = d.link.url; linkEl.textContent = (d.link.label || d.link.url) + " ↗"; }
    } else if (d.link) h += `<a href="${esc(d.link.url)}" target="_blank" class="text-sky-400 hover:text-sky-300 text-[11px]">${esc(d.link.label || d.link.url)} ↗</a>`;
    let ph = "";
    if (d.pre != null) ph = `<pre data-ui-pre class="bg-black/60 border border-gray-700 rounded p-2 mt-2 ${d.pre_height ? "" : "max-h-56 "}overflow-auto text-[10px] font-mono whitespace-pre-wrap"${d.pre_height ? ` style="height:${esc(d.pre_height)}"` : ""}>${esc(Array.isArray(d.pre) ? d.pre.join("\n") : d.pre)}</pre>`;
    // a top section keeps its log below the pane's fields (its tail box)
    const tail = document.getElementById(box.id + "_tail");
    const preBox = tail || el;
    const oldPre = preBox.querySelector("[data-ui-pre]");
    const atBottom = !oldPre || oldPre.scrollTop + oldPre.clientHeight >= oldPre.scrollHeight - 4;
    const oldTop = oldPre ? oldPre.scrollTop : 0;
    if (tail) { el.innerHTML = h; tail.innerHTML = ph; } else el.innerHTML = h + ph;
    const pre = preBox.querySelector("[data-ui-pre]");
    if (pre) pre.scrollTop = atBottom ? pre.scrollHeight : oldTop;
    box.querySelectorAll("button[data-ui-action]").forEach(b => { b.disabled = !!d.busy; });
    // a select an action reads its option from: filled from the view's list of {value, label}
    box.querySelectorAll("select[data-ui-options-from]").forEach(sel => {
      const opts = d[sel.dataset.uiOptionsFrom] || [];
      if (sel.options.length || !opts.length) return;
      for (const o of opts) { const op = document.createElement("option"); op.value = o.value; op.textContent = o.label || o.value; sel.appendChild(op); }
    });
    const key = sec.module_id + "/" + sec.id;
    // keep reading while busy (poll=) or while the view says it is live and the pane is on screen
    const again = (d.busy && sec.poll) || (d.live && sec.poll);
    if (again && !timers[key]) timers[key] = setInterval(() => {
      if (!el.isConnected || !el.offsetParent) { clearInterval(timers[key]); delete timers[key]; return; }
      refresh(sec);
    }, sec.poll * 1000);
    if (!again && timers[key]) { clearInterval(timers[key]); delete timers[key]; }
  }
  async function refresh(sec) {
    const el = document.getElementById(`ui_status_${sec.module_id}_${sec.id}`);
    if (!el || !sec.status_url) return;
    try { renderStatus(el, await fetch(sec.status_url).then(r => r.json()), sec); }
    catch (e) { renderStatus(el, null, sec); }
  }
  /** @brief The section's buttons as rows: an action with newline starts a row, its
   *  lead text in front; the state goes beside the first row, the link after the last. */
  function actionRows(sec, sid, btn) {
    const rows = [[]];
    for (const a of sec.actions) { if (a.newline && rows[rows.length - 1].length) rows.push([]); rows[rows.length - 1].push(a); }
    return rows.map((row, i) => `<div class="flex flex-wrap items-center gap-2 mb-2">${row.map(a =>
        (a.lead ? `<span class="text-xs text-gray-400">${esc(a.lead)}</span>` : "")
        + (a.options_from ? `<select data-ui-options-from="${esc(a.options_from)}" data-ui-for="${esc(a.id)}" class="text-xs bg-gray-700 border border-gray-600 rounded px-1 py-1 text-white"></select>` : "")
        + btn({ id: `${sid}_${a.id}`, label: a.label, variant: a.variant || "secondary", size: "sm", title: a.title || undefined,
              attrs: { "data-ui-action": a.id } })).join("")}`
      + (i === 0 ? `<span class="text-xs text-gray-400" data-ui-state></span><span class="text-xs text-gray-400" data-ui-msg></span>` : "")
      + (i === rows.length - 1 ? `<a data-ui-link target="_blank" class="hidden text-sky-400 hover:text-sky-300 text-xs"></a>` : "")
      + `</div>`).join("");
  }

  function section(sec) {
    let pane = sec.mount ? document.getElementById(sec.mount) : null;
    if (pane) pane.classList.remove("hidden");
    pane = pane || document.getElementById("settings_pane_module_" + sec.pane)
      || document.querySelector(`[data-settings-pane="${sec.pane}"]`);
    if (!pane) return;
    const sid = `ui_section_${sec.module_id}_${sec.id}`;
    let box = document.getElementById(sid);
    if (!box) {
      box = document.createElement("div");
      box.id = sid; box.dataset.uiSection = sec.id; box.style.order = sec.order;
      const top = !sec.mount && sec.placement === "top";
      box.className = sec.mount ? "mt-2 w-full" : top ? "mb-4 border-b border-gray-700 pb-3" : "mt-4 border-t border-gray-700 pt-3";
      if (sec.feature) box.setAttribute("data-feature", sec.feature);
      const btn = typeof cimButton === "function" ? cimButton
        : (o => `<button type="button" id="${o.id}" class="px-3 py-1.5 rounded bg-blue-600 text-white text-sm">${esc(o.label)}</button>`);
      box.innerHTML = (sec.title ? `<div class="text-xs font-bold text-gray-300 mb-1">${esc(sec.title)}</div>` : "")
        + (sec.text ? `<p class="text-[11px] text-gray-500 mb-2">${esc(sec.text)}</p>` : "")
        + (sec.actions.length ? actionRows(sec, sid, btn) : "")
        + `<div id="ui_status_${sec.module_id}_${sec.id}" class="text-xs text-gray-300"></div>`;
      if (top) {
        // above the fields, after any earlier top sections (in order)
        const after = [...pane.querySelectorAll(":scope > [data-ui-top]")].filter(x => +x.style.order <= sec.order).pop();
        box.dataset.uiTop = "1";
        pane.insertBefore(box, after ? after.nextSibling : pane.firstChild);
        const tail = document.createElement("div");
        tail.id = sid + "_tail";
        if (sec.feature) tail.setAttribute("data-feature", sec.feature);
        pane.appendChild(tail);
      } else pane.appendChild(box);
      const msg = box.querySelector("[data-ui-msg]");
      for (const a of sec.actions) {
        box.querySelector(`#${sid}_${a.id}`).addEventListener("click", async () => {
          if (a.confirm && !confirm(a.confirm)) return;
          msg.textContent = a.label + "...";
          const sel = box.querySelector(`select[data-ui-for="${a.id}"]`);
          try {
            const d = await post(a.url, sel ? { option: sel.value } : {});
            msg.textContent = d.success ? (d.message || d.note || _t("module_ui.done")) : _t("errors.failed_with", { error: d.error || "" });
            if (d.success && d.reconnect) return awaitRestart(d, msg);
          } catch (e) { msg.textContent = _t("errors.failed_with", { error: e }); }
          refresh(sec);
        });
      }
      if (window.applyFeatureVisibility) applyFeatureVisibility(box);
    }
    refresh(sec);
  }

  // -- tabs and badges ----------------------------------------------------------
  function tabs(ui) {
    for (const t of ui.left_tabs || []) if (window.registerLeftTab)
      registerLeftTab({ id: t.id, label: t.label, feature: t.feature || undefined, paneId: t.pane_id || undefined,
        controlsTab: t.controls_tab || undefined, group: t.group || undefined });
    for (const t of ui.controls_tabs || []) if (window.registerControlsTab)
      registerControlsTab({ id: t.id, label: t.label, feature: t.feature || undefined, modeTab: t.mode_tab, kinds: t.kinds,
        onShow: t.loader ? fn => { const ed = window[t.loader]; if (ed && typeof ed.load === "function") {
          try { ed.load(fn); } catch (e) { console.error(t.id + " load failed", e); } } } : undefined });
  }
  function badges(list) {
    if (!list.length || !window.registerGalleryTileHook) return;
    registerGalleryTileHook((tile, item) => {
      if (!item) return;
      for (const b of list) {
        const v = item[b.field];
        const on = b.when != null ? v === b.when : !!v;
        const cls = `ui-badge-${b.module_id}-${b.field}`;
        if (!on || tile.querySelector("." + cls)) continue;
        const s = document.createElement("span");
        s.className = `cim-tile-badge cim-tile-badge-${b.tone || "accent"} ${cls}`;
        s.textContent = String(b.text || "").replace("{value}", v);
        if (b.title) s.title = b.title;
        if (b.feature) s.setAttribute("data-feature", b.feature);
        tile.appendChild(s);
      }
    });
  }

  async function init() {
    let ui = window.CIM_MODULE_UI;
    if (!ui || typeof ui !== "object") {
      try { ui = await fetch("/api/module_ui").then(r => r.json()); } catch (e) { ui = null; }
    }
    if (!ui || !ui.buttons) return;
    buttons(ui.buttons || []);
    galleryViews(ui.gallery_views || []);
    tabs(ui);
    badges(ui.tile_badges || []);
    const byPane = {};
    for (const s of ui.sections || []) (byPane[s.pane] ||= []).push(s);
    // a module tab opening (module-settings-tab: <id>) or any tab (cim:settings-tab:
    // <pane> or module_<id>) renders the sections of that pane
    const show = pane => { for (const s of (byPane[pane] || []).sort((a, b) => a.order - b.order)) section(s); };
    document.addEventListener("module-settings-tab", ev => show(ev.detail));
    document.addEventListener("cim:settings-tab", ev => {
      const n = String(ev.detail || "");
      if (!n.startsWith("module_")) show(n);
    });
    window.CIMModuleUI = { refreshSection: (mod, id) => { const s = (ui.sections || []).find(x => x.module_id === mod && x.id === id); if (s) refresh(s); } };
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();