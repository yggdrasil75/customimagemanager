/* Front-end runtime for the pluggable module system.
 *
 * Two jobs:
 *   1. On load, fetch the list of enabled-module front-end assets and inject
 *      them, so a module's own JS/CSS gets pulled in without editing app.html.
 *   2. Render the settings-modal tabs that modules declared, and dispatch a
 *      'module-settings-tab' event when one is opened so the module's JS can
 *      fill its pane.
 *
 * The core template ships an empty <div id="module_settings_tabs"> in the
 * settings modal tab bar and <div id="module_settings_panes"> for the panes;
 * this file populates both from /api/modules. */
(function () {
  // -- 1. inject module assets -----------------------------------------------
  async function injectAssets() {
    let assets = Array.isArray(window.CIM_MODULE_ASSETS) ? window.CIM_MODULE_ASSETS : null;
    if (!assets) {
      try {
        const data = await fetch("/api/module_assets").then((r) => r.json());
        assets = (data && data.assets) || [];
      } catch (e) {
        return; // no modules / not logged in yet; harmless
      }
    }
    for (const a of assets) {
      if (a.kind === "css") {
        const l = document.createElement("link");
        l.rel = "stylesheet";
        l.href = a.url;
        document.head.appendChild(l);
      } else {
        const s = document.createElement("script");
        s.src = a.url;
        s.async = false; // preserve order
        document.body.appendChild(s);
      }
    }
  }

  // -- 2. render module settings tabs ----------------------------------------
  // Render module-contributed settings fields into their target pane. For now
  // pane="general" is supported (the default pane); a field's value is saved
  // through the same /api/update_settings path core settings use.
  // Fields with pane="module" belong to a per-module Settings popover in the
  // Modules tab (tiers.js renders the button); they are not global settings.
  window._moduleFields = {};
  /** @brief Mount for a field: #module_settings_fields_<pane>_<section> when the pane
   *  has that section, else the pane's main list.
   */
  function fieldMount(f) {
    const pane = f.pane || "general";
    let mount = (f.section && document.getElementById(`module_settings_fields_${pane}_${f.section}`))
        || document.getElementById("module_settings_fields_" + pane);
    if (!mount) {
      // A core pane with no mount in its template gets the standard one at
      // its end, the same mount a module tab's pane is built with.
      const paneEl = document.querySelector(`[data-settings-pane="${pane}"]`);
      if (!paneEl) return null;
      mount = document.createElement("div");
      mount.id = "module_settings_fields_" + pane;
      mount.className = "space-y-3 mb-3";
      paneEl.appendChild(mount);
    }
    return mount;
  }
  let _lastFields = [];
  function buildSettingsFields(fields) {
    _lastFields = fields;
    window._moduleFields = {};
    // Drop only the widgets a previous build made: a mount also holds whatever a
    // module rendered into it itself (the pipeline graph editor, the agent panel),
    // and that must survive Settings being opened again.
    document.querySelectorAll('[id^="module_settings_fields_"] > [data-settings-field]').forEach(el => el.remove());
    for (const f of fields) {
      if ((f.pane || "general") === "module") {
        (window._moduleFields[f.module_id] ||= []).push(f);
        continue;
      }
      const mount = fieldMount(f);
      if (mount) {
        const el = fieldEl(f, saveSetting, mount.hasAttribute("data-compact"));
        el.setAttribute("data-settings-field", f.key);
        mount.appendChild(el);
      }
    }
    unhideSections();
    if (window.renderModuleSettingsButtons) renderModuleSettingsButtons();
    if (window.applyFeatureVisibility) applyFeatureVisibility();
  }

  /** @brief A section a template keeps hidden until a module puts a field in it. */
  function unhideSections() {
    document.querySelectorAll("[data-unhide-with-fields]").forEach(sec =>
      sec.classList.toggle("hidden", !sec.querySelector("[data-settings-field]")));
  }

  /** @brief Put `pane`'s module fields into section mounts drawn after Settings opened (the
   *  Media pane draws one per media kind when it is first shown). A field already in its
   *  mount stays as it is; one that moves is drawn again in its new mount's style, with
   *  any change not saved yet. */
  window.remountSettingsFields = function (pane) {
    for (const f of _lastFields) {
      if ((f.pane || "general") !== pane) continue;
      const mount = fieldMount(f);
      if (!mount) continue;
      const old = [...document.querySelectorAll("[data-settings-field]")]
        .find(el => el.getAttribute("data-settings-field") === f.key);
      if (old && old.parentElement === mount) continue;
      const cur = Object.assign({}, f, f.key in _pendingFields ? { value: _pendingFields[f.key] } : {});
      const el = fieldEl(cur, saveSetting, mount.hasAttribute("data-compact"));
      el.setAttribute("data-settings-field", f.key);
      if (old) old.remove();
      mount.appendChild(el);
    }
    unhideSections();
    if (window.applyFeatureVisibility) applyFeatureVisibility();
  };

  /** @brief One settings widget. save(key, value) receives every change (module
   *  settings and User settings both buffer it for the modal's Save).
   *  compact = inline label + small input on one line, help as a tooltip.
   *  Kinds: text | password | number | toggle | select | combo | textarea | json | date | time | datetime | rows.
   */
  /** @brief A settings field's widget; a field the server marks not editable for the
   *  requester (a reader of the tab: /api/modules `editable`) is drawn disabled. */
  function fieldEl(f, save, compact) {
    const el = buildField(f, save, compact);
    if (f.editable === false)
      el.querySelectorAll("input, select, textarea, button").forEach(x => { x.disabled = true; });
    return el;
  }
  function buildField(f, save, compact) {
    save = save || saveSetting;
    const wrap = document.createElement(compact ? "label" : (f.kind === "rows" ? "div" : "label"));
    wrap.className = compact ? "settings-compact-field" : "block text-xs text-gray-300";
    // Admin-only fields stay hidden for everyone else.
    if (f.admin_only && !(window.CIMAuth && CIMAuth.user && CIMAuth.user.is_admin)) wrap.classList.add("hidden");
    if (compact && f.help) wrap.title = f.help;
    const title = document.createElement(compact ? "span" : "div");
    title.className = compact ? "" : "font-bold mb-1";
    title.textContent = f.label;
    wrap.appendChild(title);
    if (f.kind === "rows") {
      wrap.appendChild(rowsEditor(f, save));
      if (f.help) {
        const h = document.createElement("div");
        h.className = "text-[10px] text-gray-500 mt-1"; h.textContent = f.help;
        wrap.appendChild(h);
      }
      return wrap;
    }
    let input;
    if (f.kind === "select") {
      input = document.createElement("select");
      input.className = "w-full bg-gray-900 border border-gray-700 rounded px-2 py-1";
      for (const o of f.options || []) {
        const opt = document.createElement("option");
        opt.value = o.value; opt.textContent = o.label;
        if (o.value === f.value) opt.selected = true;
        input.appendChild(opt);
      }
    } else if (f.kind === "combo") {
      // free text + a datalist of suggestions (e.g. models the endpoint
      // reports); typing anything else still saves, so it degrades to manual.
      input = document.createElement("input");
      input.type = "text";
      input.className = "w-full bg-gray-900 border border-gray-700 rounded px-2 py-1";
      input.value = f.value == null ? "" : f.value;
      const dl = document.createElement("datalist");
      dl.id = "dl_" + f.key;
      for (const o of f.options || []) {
        const opt = document.createElement("option");
        opt.value = o.value; opt.label = o.label || o.value;
        dl.appendChild(opt);
      }
      input.setAttribute("list", dl.id);
      wrap.appendChild(dl);
    } else if (f.kind === "checks") {
      // a set of checkboxes; the value is the list of checked option values (or an
      // {value: bool} map, where a missing value falls back to the option's default)
      const on = (o) => Array.isArray(f.value) ? f.value.includes(o.value)
        : (f.value && Object.prototype.hasOwnProperty.call(f.value, o.value)) ? !!f.value[o.value] : !!o.default;
      const box = document.createElement("div");
      box.className = "flex flex-wrap gap-x-4 gap-y-1";
      box.dataset.checks = f.key;
      for (const o of f.options || []) {
        const l = document.createElement("label");
        l.className = "inline-flex items-center gap-1";
        const cb = document.createElement("input");
        cb.type = "checkbox"; cb.value = o.value; cb.checked = on(o);
        cb.addEventListener("change", () => save(f.key,
          [...box.querySelectorAll("input[type=checkbox]")].filter((x) => x.checked).map((x) => x.value)));
        l.appendChild(cb); l.appendChild(document.createTextNode(o.label));
        box.appendChild(l);
      }
      wrap.appendChild(box);
      if (f.help && !compact) {
        const h = document.createElement("div");
        h.className = "text-[10px] text-gray-500 mt-1"; h.textContent = f.help;
        wrap.appendChild(h);
      }
      return wrap;
    } else if (f.kind === "toggle") {
      input = document.createElement("input");
      input.type = "checkbox"; input.checked = !!f.value;
    } else if (f.kind === "json") {
      // a structured value as JSON text: saved once it parses, an error line until then
      input = document.createElement("textarea");
      input.rows = 10;
      input.className = "w-full bg-gray-900 border border-gray-700 rounded px-2 py-1 text-xs font-mono";
      input.value = JSON.stringify(f.value == null ? {} : f.value, null, 2);
      const err = document.createElement("div");
      err.className = "text-[10px] text-red-400 mt-1 hidden";
      const parse = () => {
        try { const v = JSON.parse(input.value.trim() || "{}"); err.classList.add("hidden"); save(f.key, v); }
        catch (e) { err.textContent = _t("settings.invalid_json", { error: e.message }); err.classList.remove("hidden"); }
      };
      let timer = null;
      input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(parse, 600); });
      input.addEventListener("change", parse);
      wrap.appendChild(input);
      wrap.appendChild(err);
      if (f.help && !compact) {
        const h = document.createElement("div");
        h.className = "text-[10px] text-gray-500 mt-1"; h.textContent = f.help;
        wrap.appendChild(h);
      }
      return wrap;
    } else if (f.kind === "textarea") {
      input = document.createElement("textarea");
      input.rows = 4;
      input.className = "w-full bg-gray-900 border border-gray-700 rounded px-2 py-1 text-xs font-mono";
      input.value = f.value == null ? "" : f.value;
      if (f.default != null) {
        const reset = document.createElement("button");
        reset.type = "button"; reset.textContent = _t("user_settings.reset");
        reset.className = "text-[10px] text-sky-400 hover:text-sky-300 ml-2";
        reset.addEventListener("click", () => { input.value = f.default; save(f.key, f.default); });
        wrap.querySelector("div")?.appendChild(reset);
      }
    } else if (f.kind === "password") {
      // a saved secret never comes back from the server: empty box, "saved" as its hint, and
      // Remove to clear it. Only what is typed is sent.
      input = document.createElement("input");
      input.type = "password"; input.autocomplete = "new-password";
      input.className = "w-full bg-gray-900 border border-gray-700 rounded px-2 py-1";
      input.value = f.value == null ? "" : f.value;
      if (f.is_set) {
        input.placeholder = _t("settings.secret_saved");
        const clear = document.createElement("button");
        clear.type = "button"; clear.textContent = _t("common.remove");
        clear.className = "text-[10px] text-sky-400 hover:text-sky-300 ml-2";
        clear.addEventListener("click", e => {
          e.preventDefault(); input.value = ""; input.placeholder = _t("settings.secret_removed"); save(f.key, "");
        });
        title.appendChild(clear);
      }
    } else {
      input = document.createElement("input");
      // date / time / datetime: the browser's pickers, values "YYYY-MM-DD" / "HH:MM:SS"
      input.type = { number: "number", date: "date", time: "time", datetime: "datetime-local" }[f.kind] || "text";
      if (f.kind === "time" || f.kind === "datetime") input.step = "1";
      input.className = "w-full bg-gray-900 border border-gray-700 rounded px-2 py-1";
      input.value = f.value == null ? "" : f.value;
    }
    input.addEventListener("change", () => {
      const v = f.kind === "toggle" ? input.checked
        : f.kind === "number" ? parseFloat(input.value) : input.value;
      save(f.key, v);
    });
    if (compact) input.classList.add("settings-compact-input");
    wrap.appendChild(input);
    if (f.help && !compact) {
      const h = document.createElement("div");
      h.className = "text-[10px] text-gray-500 mt-1"; h.textContent = f.help;
      wrap.appendChild(h);
    }
    return wrap;
  }

  /** @brief An editable list of small records ({col: value}): one input per column,
   *  a x per row and "+ Add". Every edit hands the whole list to save().
   */
  function rowsEditor(f, save) {
    // Columns (host.add_settings_field documents them): options (a dropdown), number, multiline,
    // width (a share of the line or a CSS size), type "star", detail (in the row's panel,
    // opened by the arrow), by + variants (the shape follows another column of the row).
    // A row with locked: true shows text and only its stars change.
    const cols = f.columns || [{ key: "value", label: _t("settings.rows.value") }];
    const box = document.createElement("div");
    box.className = "settings-rows";
    const onLine = cols.filter(c => !c.multiline && !c.detail);
    const under = cols.filter(c => c.multiline && !c.detail);
    const inPanel = cols.filter(c => c.detail);
    const size = c => typeof c.width === "string" ? c.width : `minmax(0, ${Number(c.width) || 1}fr)`;
    const grid = `grid-template-columns: ${onLine.map(size).join(" ")}${inPanel.length ? " 22px" : ""} 28px`;
    const rows = (Array.isArray(f.value) ? f.value : []).map(r => Object.assign({}, r));
    rows.forEach(r => { if (r.id == null) r.id = String(Math.random()).slice(2, 10); });
    const open = new Set();
    // a column as it is for this row: its variant's shape, null when the row has none
    const shape = (c, r) => {
      if (!c.by) return c;
      const v = (c.variants || {})[r[c.by]];
      return v ? Object.assign({}, c, v) : null;
    };
    // a row is kept once every column it has that isn't optional is filled in
    const emit = () => save(f.key, rows.filter(r => r.locked || cols.every(c => {
      const s = shape(c, r);
      return !s || s.optional || s.type === "star" || String(r[c.key] ?? "").trim();
    })));
    const optLabel = (s, v) => ((s.options || []).find(o => String(o[0]) === String(v)) || [])[1];

    function control(c, r) {
      const s = shape(c, r);
      if (!s) return null;
      if (s.type === "star") {
        const b = document.createElement("button");
        b.type = "button"; b.dataset.col = c.key;
        b.className = "text-base leading-none justify-self-center " + (r[c.key] ? "text-amber-300" : "text-gray-500 hover:text-amber-200");
        b.textContent = r[c.key] ? "★" : "☆";
        b.title = s.title || s.label || ""; b.setAttribute("aria-pressed", r[c.key] ? "true" : "false");
        // a reader of the tab sees the stars (the write gate would hide a button)
        if (f.editable === false) { b.disabled = true; b.dataset.gateKeep = ""; }
        b.addEventListener("click", () => {
          r[c.key] = !r[c.key]; emit();
          b.textContent = r[c.key] ? "★" : "☆"; b.setAttribute("aria-pressed", r[c.key] ? "true" : "false");
          b.className = "text-base leading-none justify-self-center " + (r[c.key] ? "text-amber-300" : "text-gray-500 hover:text-amber-200");
        });
        return b;
      }
      if (r.locked) {
        const t = document.createElement("span");
        t.className = "text-xs text-gray-300 truncate px-1"; t.dataset.col = c.key;
        t.textContent = r[c.key + "_text"] ?? optLabel(s, r[c.key]) ?? r[c.key] ?? "";
        t.title = t.textContent;
        return t;
      }
      const inp = document.createElement(s.options ? "select" : (s.multiline ? "textarea" : "input"));
      inp.className = "bg-gray-900 text-white text-xs p-1 rounded border border-gray-600";
      if (s.options) {
        for (const [v, l] of s.options) {
          const o = document.createElement("option"); o.value = v; o.textContent = l; inp.appendChild(o);
        }
        const known = s.options.some(o => String(o[0]) === String(r[c.key]));
        if (!known) r[c.key] = s.default ?? (s.options.length ? s.options[0][0] : "");
      } else {
        inp.placeholder = s.placeholder || "";
        if (s.number) {
          inp.type = "number";
          for (const k of ["min", "max", "step"]) if (s.number[k] != null) inp[k] = s.number[k];
        }
        if (s.multiline) { inp.rows = c.detail ? 5 : 3; inp.className += " w-full resize-y"; }
        if ((r[c.key] == null || r[c.key] === "") && s.default != null && s.default !== "") r[c.key] = s.default;
      }
      inp.value = r[c.key] ?? "";
      inp.dataset.col = c.key;
      inp.setAttribute("aria-label", s.label || c.key);
      inp.addEventListener(s.options ? "change" : "input", () => {
        r[c.key] = inp.value;
        // a column others take their shape from: their values start over, the panel shows them
        const deps = cols.filter(d => d.by === c.key);
        if (deps.length) {
          deps.forEach(d => { r[d.key] = ""; });
          if (deps.some(d => d.detail && shape(d, r))) open.add(r.id);
          emit(); render(); return;
        }
        emit();
      });
      return inp;
    }

    function render() {
      box.innerHTML = "";
      const head = document.createElement("div");
      head.className = "grid gap-2 text-[10px] text-gray-500 mb-1 px-1"; head.style.cssText = grid;
      head.innerHTML = onLine.map(c => `<span${c.type === "star" ? ' class="text-center"' : ""}>${escHtml(c.label || c.key)}</span>`).join("") +
        (inPanel.length ? "<span></span>" : "") + "<span></span>";
      box.appendChild(head);
      rows.forEach((r, i) => {
        const row = document.createElement("div");
        row.className = "grid gap-2 items-center mb-1.5 settings-row"; row.style.cssText = grid;
        row.dataset.rowId = r.id;
        if (r.locked) row.dataset.locked = "1";
        for (const c of onLine) row.appendChild(control(c, r) || document.createElement("span"));
        const panelCols = r.locked ? [] : inPanel.filter(c => shape(c, r));
        if (inPanel.length) {
          if (panelCols.length) {
            const arrow = document.createElement("button");
            arrow.type = "button"; arrow.dataset.rowDetails = ""; arrow.dataset.gateKeep = "";
            const isOpen = open.has(r.id);
            arrow.textContent = isOpen ? "▾" : "▸";
            arrow.title = _t(isOpen ? "settings.rows.less" : "settings.rows.more");
            arrow.setAttribute("aria-expanded", isOpen ? "true" : "false");
            arrow.className = "text-gray-400 hover:text-white text-xs";
            arrow.addEventListener("click", () => { open.has(r.id) ? open.delete(r.id) : open.add(r.id); render(); });
            row.appendChild(arrow);
          } else row.appendChild(document.createElement("span"));
        }
        if (r.locked) row.appendChild(document.createElement("span"));
        else {
          const del = document.createElement("button");
          del.type = "button"; del.textContent = "✕"; del.title = _t("common.remove");
          del.className = "text-red-500 hover:text-red-400 text-xs";
          del.addEventListener("click", () => { rows.splice(i, 1); open.delete(r.id); emit(); render(); });
          row.appendChild(del);
        }
        // multiline columns not in the panel: full width under the line
        for (const c of under) {
          const t = control(c, r);
          if (!t) continue;
          t.style.gridColumn = "1 / -1";
          if (!t.placeholder) t.placeholder = c.label || c.key;
          row.appendChild(t);
        }
        if (panelCols.length && open.has(r.id)) {
          const panel = document.createElement("div");
          panel.dataset.rowPanel = "";
          panel.className = "flex flex-col gap-2 bg-gray-800/70 border border-gray-700 rounded p-2 mb-1";
          panel.style.gridColumn = "1 / -1";
          for (const c of panelCols) {
            const s = shape(c, r);
            const lab = document.createElement("label");
            lab.className = "flex flex-col gap-1 text-[11px] text-gray-400";
            lab.appendChild(document.createTextNode(s.label || c.key));
            lab.appendChild(control(c, r));
            panel.appendChild(lab);
          }
          row.appendChild(panel);
        }
        if (under.length) row.classList.add("pb-1.5", "border-b", "border-gray-700/60");
        box.appendChild(row);
      });
      const add = document.createElement("button");
      add.type = "button"; add.textContent = "+ " + _t("common.add");
      add.className = "text-xs bg-indigo-600 hover:bg-indigo-500 px-2 py-0.5 rounded font-bold mt-1";
      add.addEventListener("click", () => {
        const r = { id: String(Date.now()) }; cols.forEach(c => { r[c.key] = c.type === "star" ? false : ""; });
        // a new row goes first when locked rows follow (the editable ones stay together)
        const at = rows.findIndex(x => x.locked);
        if (at < 0) rows.push(r); else rows.splice(at, 0, r);
        if (inPanel.length) open.add(r.id);
        render();
        const el = box.querySelector(`.settings-row[data-row-id="${r.id}"]`);
        const first = el && el.querySelector("input, textarea, select"); if (first) first.focus();
      });
      box.appendChild(add);
      // Re-gate: a read-only pane must not get live inputs from a re-render.
      const gated = box.closest("[data-write-gate]");
      if (gated && window.applyFeatureVisibility) applyFeatureVisibility(gated);
    }
    render();
    return box;
  }
  const escHtml = s => String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // Edits are buffered and written by the settings modal's Save button
  // (saveAllSettings picks up window.persist* functions); closing the modal
  // without saving discards them, same as the core panes.
  // Module panes with their own UI buffer edits here too: queueSetting(key, value).
  let _pendingFields = {};
  function saveSetting(key, value) { _pendingFields[key] = value; }
  window.queueSetting = saveSetting;
  window.persistModuleFields = async function () {
    if (!Object.keys(_pendingFields).length) return { ok: true };
    const res = await window.postSettings(_pendingFields);
    if (!res.ok) return { ok: false, error: res.error || _t("errors.save_failed") };
    // The server stores what passes validation and lists the rest under `errors`
    // (success stays true). Those keys were NOT saved: keep them pending and say why,
    // so the modal stays open instead of reporting "Saved" for a value it dropped.
    // ("applied, handler error: ..." means it was stored; only its follow-up failed.)
    const errs = Object.entries((res.data && res.data.errors) || {})
      .filter(([, msg]) => !String(msg).startsWith("applied"));
    const failed = Object.fromEntries(errs.map(([k]) => [k, _pendingFields[k]]));
    _pendingFields = failed;
    if (errs.length) {
      const label = (k) => (_lastFields.find(f => f.key === k) || {}).label || k;
      return { ok: false, error: errs.map(([k, msg]) => `${label(k)}: ${msg}`).join("; ") };
    }
    return { ok: true };
  };
  if (window.registerSettingsPersist) window.registerSettingsPersist(window.persistModuleFields);
  else (window._settingsPersistSteps = window._settingsPersistSteps || []).push(window.persistModuleFields);

  // -- model selection tab ---------------------------------------------------
  // One row per broker capability: family (provider) / size / type selects,
  // then the selected provider's own widgets. A select with < 2 choices is
  // disabled (greyed). Core only renders what /api/models reports - it has no
  // idea what the providers are.
const SPEED_BADGE = { fast: "fast", balanced: "balanced", accurate: "accurate" };
  const SEL = "w-full p-1.5 bg-gray-700 rounded border border-gray-600 text-sm text-white " +
              "disabled:opacity-40 disabled:cursor-not-allowed";
  function _select(opts, value, onChange, title) {
    const sel = document.createElement("select");
    sel.className = SEL;
    if (title) sel.title = title;
    for (const o of opts) {
      const el = document.createElement("option");
      el.value = o.value; el.textContent = o.label;
      if (o.title) el.title = o.title;
      if (o.value === value) el.selected = true;
      sel.appendChild(el);
    }
    if (opts.length < 2) sel.disabled = true;
    else sel.addEventListener("change", () => onChange(sel.value));
    return sel;
  }
  function _cell(label, node) {
    const d = document.createElement("div");
    const t = document.createElement("span");
    t.className = "text-[10px] text-gray-500 block mb-0.5"; t.textContent = label;
    d.appendChild(t); d.appendChild(node); return d;
  }
  async function _post(url, body) {
    try {
      const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body) }).then((x) => x.json());
      if (r && r.error && window.showToast) showToast(r.error);
    } catch (e) { /* non-fatal */ }
  }
  let _checkingRetries = 0;      // re-fetches while a server-side probe is still running
  async function buildModelPicker() {
    const mount = document.getElementById("model_capabilities");
    if (!mount) return;
    let caps = [];
    try {
      const d = await fetch("/api/models").then((r) => r.json());
      caps = (d && d.capabilities) || [];
    } catch (e) { return; }
    mount.innerHTML = "";
    // capabilities with a group ("people") go into a collapsible subsection after the
    // main list, closed until opened (the choice is remembered in this browser)
    const GROUP_LABELS = { people: _t("models.group.people") };
    const groups = {};
    const target = (c) => {
      if (!c.group) return mount;
      if (!groups[c.group]) {
        const det = document.createElement("details");
        det.className = "border border-gray-700 rounded";
        det.setAttribute("data-model-group", c.group);
        let open = false;
        try { open = localStorage.getItem("cim.models.group." + c.group) === "1"; } catch (e) { /* storage off */ }
        det.open = open;
        det.addEventListener("toggle", () => {
          try { localStorage.setItem("cim.models.group." + c.group, det.open ? "1" : "0"); } catch (e) { /* storage off */ }
        });
        const sum = document.createElement("summary");
        sum.className = "cursor-pointer select-none px-2 py-1.5 text-xs font-bold text-sky-300";
        sum.textContent = GROUP_LABELS[c.group] || (c.group.charAt(0).toUpperCase() + c.group.slice(1) + " models");
        const body = document.createElement("div");
        body.className = "space-y-3 p-2 pt-0";
        // a pipeline of the group (the People scan) heads it; its models follow
        const head = document.createElement("div");
        head.className = "space-y-3";
        const models = document.createElement("div");
        models.className = "space-y-3";
        body.appendChild(head);
        body.appendChild(models);
        det.appendChild(sum);
        det.appendChild(body);
        groups[c.group] = { det, body, head, models, n: 0, steps: [] };
      }
      const g = groups[c.group];
      if (c.kind === "pipeline") return g.head;
      g.n += 1;
      g.steps.push(c.label || c.id);
      return g.models;
    };
    for (const c of caps) {
      const provs = c.providers || [];
      if (!provs.length) continue;
      const p = provs.find((x) => x.id === c.selected) || provs[0];
      const v = c.variant || {};
      const row = document.createElement("div");
      const isPipe = c.kind === "pipeline";
      row.className = isPipe ? "border-2 border-indigo-500/70 bg-indigo-950/30 rounded p-2"
                             : "border border-gray-700 rounded p-2";
      if (isPipe) row.setAttribute("data-model-pipeline", c.id);
      const head = document.createElement("div");
      head.className = "text-xs text-sky-300 font-bold mb-1";
      head.textContent = c.label || c.id; if (c.summary) head.title = c.summary;
      if (isPipe) {
        head.className = "flex items-center gap-2 text-xs font-bold mb-1 text-indigo-200";
        head.textContent = "";
        const badge = document.createElement("span");
        badge.className = "px-1.5 py-0.5 rounded bg-indigo-600 text-white text-[10px] uppercase tracking-wide";
        badge.textContent = _t("models.pipeline.badge");
        const name = document.createElement("span");
        name.textContent = c.label || c.id;
        const edit = document.createElement("button");
        edit.type = "button";
        edit.className = "ml-auto text-[11px] font-normal bg-indigo-700 hover:bg-indigo-600 text-white px-2 py-0.5 rounded";
        edit.textContent = _t("models.pipeline.edit");
        edit.title = _t("models.pipeline.edit_title");
        edit.addEventListener("click", () => {
          const tab = document.querySelector('[data-settings-tab="module_pipeline"]');
          if (tab) tab.click();
        });
        head.append(badge, name, edit);
      }
      row.appendChild(head);
      const grid = document.createElement("div");
      grid.className = "grid grid-cols-3 gap-x-4 gap-y-2";
      const pick = (patch) => _post("/api/models/select",
        { capability: c.id, provider: p.id, size: v.size, type: v.type,
          background: v.background, classes: v.classes || [], bg: c.bg || null,
          conf: v.conf, ...patch })
        .then(buildModelPicker);
      // a pipeline with a single implementation and no sizes: nothing to pick, no empty boxes
      const bare = isPipe && provs.length < 2 && !(p.sizes || []).length && !(p.types || []).length;
      if (bare) grid.classList.add("hidden");
      grid.appendChild(_cell(_t("models.family"), _select(
        provs.map((x) => ({ value: x.id, title: x.available ? "" : x.reason,
          label: (SPEED_BADGE[x.speed] ? SPEED_BADGE[x.speed] + " " : "") + x.label
                 + (x.family && x.family !== x.label ? ` (${x.family})` : "")
                 + (x.prompted ? " | " + _t("models.prompted") : "")
                 + (x.checking ? " | " + _t("models.checking") : x.available ? "" : " | " + _t("models.unavailable")) })),
        p.id, (id) => pick({ provider: id, size: null, type: null }))));
      grid.appendChild(_cell(_t("models.size"), _select(
        (p.sizes || []).map((s) => ({ value: s, label: s })), v.size, (s) => pick({ size: s }))));
      grid.appendChild(_cell(_t("models.type"), _select(
        (p.types || []), v.type, (t) => pick({ type: t }))));
      if (p.supports_conf) {
        const n = document.createElement("input");
        n.type = "number"; n.min = "0"; n.max = "1"; n.step = "0.05";
        n.value = (v.conf != null ? v.conf : 0.25);
        n.className = "w-full p-1.5 bg-gray-700 rounded border border-gray-600 text-sm text-white";
        n.addEventListener("change", () => pick({ conf: parseFloat(n.value) }));
        grid.appendChild(_cell(_t("models.min_confidence"), n));
      }
      for (const f of p.settings || []) grid.appendChild(fieldEl(f));
      row.appendChild(grid);
      if (p.note) {
        const nt = document.createElement("p");
        nt.className = "text-[10px] text-gray-500 mt-1"; nt.textContent = p.note;
        row.appendChild(nt);
      }
      if (c.background) row.appendChild(backgroundBlock(c, p, v, pick));
      if (!p.available && p.reason) {
        const n = document.createElement("p");
        n.className = "text-[10px] text-amber-400 mt-1"; n.textContent = p.reason;
        row.appendChild(n);
      }
      target(c).appendChild(row);
    }
    for (const g of Object.values(groups)) {
      g.det.querySelector("summary").textContent += ` - ${g.n}`;
      // a pipeline head says what it runs, and its models get a heading of their own
      for (const pipe of g.head.querySelectorAll("[data-model-pipeline]")) {
        const steps = document.createElement("p");
        steps.className = "text-[11px] text-indigo-200/80 mb-1";
        steps.textContent = _t("models.pipeline.runs", { steps: g.steps.join(" \u2192 ") });
        pipe.firstChild.after(steps);
      }
      if (g.head.children.length && g.models.children.length) {
        const h = document.createElement("div");
        h.className = "text-[10px] uppercase tracking-wide text-gray-500 pt-1";
        h.textContent = _t("models.pipeline.models_heading");
        g.models.prepend(h);
      }
      mount.appendChild(g.det);
    }
    if (window.applyFeatureVisibility) applyFeatureVisibility(mount);
    _bgProgressStart();
    // A slow availability check (a model / network probe) is still running on the
    // server: look again shortly, unless the user is working in the picker.
    const pending = caps.some((c) => (c.providers || []).some((x) => x.checking));
    if (pending && _checkingRetries < 6) {
      _checkingRetries += 1;
      setTimeout(() => {
        if (window._settingsOpen && !mount.contains(document.activeElement)) buildModelPicker();
      }, 3000);
    } else if (!pending) {
      _checkingRetries = 0;
    }
  }
  /** @brief "Run on every image / song / ..." toggle + class whitelist for region-producing
   *  capabilities. Classes come from the selected provider (may load weights).
   */
  function backgroundBlock(c, p, v, pick) {
    const wrap = document.createElement("div");
    wrap.className = "mt-2 border-t border-gray-700 pt-2";
    const head = document.createElement("div");
    head.className = "flex items-center justify-between";
    const lbl = document.createElement("label");
    lbl.className = "flex items-center gap-2 text-xs text-gray-300 cursor-pointer";
    const cb = document.createElement("input");
    cb.type = "checkbox"; cb.className = "accent-sky-500"; cb.checked = !!v.background;
    cb.addEventListener("change", () => pick({ background: cb.checked }));
    lbl.appendChild(cb);
    // the switch names what the capability runs on: songs for audio embeddings
    const media = ["audio", "video", "text"].includes(c.media) ? c.media : "image";
    lbl.appendChild(document.createTextNode(" " + _t("models.run_background_" + media)));
    head.appendChild(lbl);
    const box = document.createElement("div");
    box.className = "hidden mt-1 max-h-32 overflow-y-auto grid grid-cols-4 gap-x-2 gap-y-0.5 " +
                    "bg-gray-900/50 rounded p-2 border border-gray-700";
    const note = document.createElement("p");
    note.className = "text-[10px] text-gray-600 mt-1";
    if (p.has_classes) {
      const tog = document.createElement("button");
      tog.type = "button"; tog.className = "text-[10px] text-sky-400 hover:text-sky-300";
      const sel = new Set(v.classes || []);
      tog.textContent = sel.size ? `classes (${sel.size} ticked)` : "classes (all)";
      tog.title = _t("models.classes_title");
      let loaded = false;
      tog.addEventListener("click", async () => {
        const hidden = box.classList.toggle("hidden");
        if (hidden || loaded) return;
        box.innerHTML = `<span class="text-[10px] text-gray-500 col-span-4">${_t("models.classes_loading")}</span>`;
        let classes = [];
        try {
          const d = await fetch("/api/models/classes?capability=" + encodeURIComponent(c.id)).then((r) => r.json());
          classes = d.classes || [];
        } catch (e) { /* fallthrough */ }
        box.innerHTML = "";
        if (!classes.length) { note.textContent = _t("models.no_classes"); return; }
        note.textContent = _t("models.none_ticked");
        loaded = true;
        for (const name of classes) {
          const l = document.createElement("label");
          l.className = "flex items-center gap-1 text-[11px] text-gray-300";
          const i = document.createElement("input");
          i.type = "checkbox"; i.className = "accent-sky-500"; i.checked = sel.has(name);
          i.addEventListener("change", () => {
            if (i.checked) sel.add(name); else sel.delete(name);
            tog.textContent = sel.size ? `classes (${sel.size} ticked)` : "classes (all)";
            _post("/api/models/select", { capability: c.id, provider: p.id, size: v.size,
              type: v.type, background: v.background, classes: [...sel], bg: c.bg || null,
              conf: v.conf });
          });
          l.appendChild(i); l.appendChild(document.createTextNode(" " + name));
          box.appendChild(l);
        }
      });
      head.appendChild(tog);
    }
    wrap.appendChild(head); wrap.appendChild(box); wrap.appendChild(note);
    // Background may run a different (usually cheaper) model than the button.
    if (v.background) {
      // background is non-interactive: only unprompted models qualify
      const provs = (c.providers || []).filter((x) => !x.prompted);
      const bp = c.bg ? provs.find((x) => x.id === c.bg.provider) : null;
      const grid = document.createElement("div");
      grid.className = "grid grid-cols-3 gap-x-4 gap-y-2 mt-2";
      const pickBg = (patch) => {
        const cur = c.bg || {};
        const next = { ...cur, ...patch };
        return pick({ bg: next.provider ? next : null });
      };
      grid.appendChild(_cell(_t("models.bg_family"), _select(
        [{ value: "", label: _t("models.same_as_fg") }].concat(
          provs.map((x) => ({ value: x.id, label: x.label + (x.available ? "" : " | unavailable") }))),
        bp ? bp.id : "", (id) => pickBg({ provider: id, size: null, type: null }))));
      grid.appendChild(_cell(_t("models.bg_size"), _select(
        bp ? (bp.sizes || []).map((s) => ({ value: s, label: s })) : [],
        c.bg && c.bg.size, (s) => pickBg({ size: s }))));
      grid.appendChild(_cell(_t("models.bg_type"), _select(
        bp ? (bp.types || []) : [], c.bg && c.bg.type, (t) => pickBg({ type: t }))));
      wrap.appendChild(grid);
    }
    // this capability's background sweep progress (filled by _bgProgressTick)
    const prog = document.createElement("div");
    prog.className = "hidden mt-2"; prog.dataset.bgProgress = c.id;
    wrap.appendChild(prog);
    return wrap;
  }
  window.buildModelPicker = buildModelPicker;

  // -- background sweep progress bars (one per capability card) ------------------
  // Polled only while a card is on screen; the server caches the counts.
  let _bgTimer = null;
  function _bgBar(r) {
    const fmt = (n) => Number(n || 0).toLocaleString();
    const has = r.total != null && r.done != null;
    const left = has ? Math.max(0, r.total - r.done) : null;
    const pct = has ? (r.total ? Math.min(100, Math.floor((100 * r.done) / r.total)) : 100) : 0;
    const state = has && !left ? `<span class="text-green-400">${_t("models.bg.complete")}</span>`
      : !r.enabled ? `<span class="text-gray-500">${_t("models.bg.off")}</span>`
      : r.idle ? `<span class="text-gray-500">${_t("models.bg.waiting")}</span>`
      : `<span class="text-sky-400">${_t("models.bg.running")}</span>`;
    const counts = has ? `${fmt(r.done)} / ${fmt(r.total)} (${pct}%)` : _t("models.bg.session_done", { n: fmt(r.session_done) });
    const extra = [];
    if (has && left) extra.push(_t("models.bg.left", { n: fmt(left) }));
    if (r.failed) extra.push(`<span class="text-red-400" title="${_t("models.bg.failed_title")}">${_t("models.bg.failed", { n: fmt(r.failed) })}</span>`);
    return `<div class="flex items-center justify-between gap-2 text-[11px]">
        <span class="text-gray-400">${_t("models.bg.progress")} <span class="text-gray-200">${counts}</span></span>
        <span class="whitespace-nowrap">${state}</span></div>
      ${has ? `<div class="h-1.5 bg-gray-700 rounded overflow-hidden mt-0.5"><div class="h-full ${left ? "bg-sky-500" : "bg-green-500"}" style="width:${pct}%"></div></div>` : ""}
      ${extra.length ? `<div class="text-[10px] text-gray-500 mt-0.5">${extra.join(" | ")}</div>` : ""}`;
  }
  async function _bgProgressTick() {
    const els = [...document.querySelectorAll("[data-bg-progress]")].filter((el) => el.isConnected);
    if (!els.length) { clearInterval(_bgTimer); _bgTimer = null; return; }
    if (document.hidden || !els.some((el) => el.closest("#model_capabilities")?.offsetParent)) return;
    let d;
    try { d = await fetch("/api/background/progress").then((r) => (r.ok ? r.json() : null)); } catch (e) { return; }
    if (!d || !d.success) return;
    const by = {};
    (d.sweeps || []).forEach((r) => { by[r.cap] = r; });
    for (const el of els) {
      const r = by[el.dataset.bgProgress];
      // a capability without a sweep (detect runs at upload) has no bar; one with
      // background off shows it only while there is something to report
      const show = r && (r.enabled || (r.total != null && r.done > 0 && r.done < r.total));
      el.classList.toggle("hidden", !show);
      el.innerHTML = show ? _bgBar(r) : "";
    }
  }
  function _bgProgressStart() {
    _bgProgressTick();
    if (!_bgTimer) _bgTimer = setInterval(_bgProgressTick, 10000);
  }
  // the Modules tab redraws a module's settings whenever a module is selected or switched
  // on / off; an edit not saved yet (they wait for the modal's Save) must show in the
  // redrawn widget, or it reads as lost (and a Save then keeps it anyway, unseen)
  // (only for those: a caller with its own `save`, User settings, keeps its own buffer)
  window.moduleFieldEl = (f, save, compact) =>
    fieldEl(!save && f.key in _pendingFields ? Object.assign({}, f, { value: _pendingFields[f.key] }) : f, save, compact);

  async function buildSettingsTabs() {
    const tabBar = document.getElementById("module_settings_tabs");
    const paneWrap = document.getElementById("module_settings_panes");
    if (!tabBar || !paneWrap) return;
    let tabs = [];
    let fields = [];
    try {
      const data = await fetch("/api/modules").then((r) => r.json());
      tabs = (data && data.settings_tabs) || [];
      fields = (data && data.settings_fields) || [];
    } catch (e) {
      return;
    }
    tabBar.innerHTML = "";
    // Keep panes that already exist (module JS may have rendered into them);
    // only add missing ones. Each tab carries its permission (settings.<id>)
    // and rail group; tiers.js groups and gates them.
    for (const t of tabs) {
      const tabKey = "module_" + t.id;
      // Drop a button from a previous build (it may sit inside a rail group).
      document.querySelectorAll(`.settings-tab[data-settings-tab="${tabKey}"]`).forEach(b => b.remove());
      const btn = document.createElement("button");
      btn.dataset.settingsTab = tabKey;
      btn.dataset.settingsGroup = t.group || "modules";
      if (t.feature) btn.setAttribute("data-feature", t.feature);
      btn.className = "settings-tab px-3 py-1.5 rounded text-sm font-bold text-left truncate";
      btn.textContent = (t.icon ? t.icon + " " : "") + t.label;
      btn.addEventListener("click", () => {
        if (window.settingsTab) window.settingsTab(tabKey);
        document.dispatchEvent(new CustomEvent("module-settings-tab", { detail: t.id }));
      });
      tabBar.appendChild(btn);

      let pane = document.getElementById("settings_pane_" + tabKey);
      if (!pane) {
        pane = document.createElement("div");
        pane.id = "settings_pane_" + tabKey;
        pane.dataset.settingsPane = tabKey;
        pane.className = "hidden overflow-y-auto flex-1 pr-1";
        // Fields with pane=<tab id> render here (same mount id scheme as core panes).
        const mount = document.createElement("div");
        mount.id = "module_settings_fields_" + t.id;
        mount.className = t.columns === 2 ? "grid gap-x-4 gap-y-3 md:grid-cols-2 mb-3" : "space-y-3 mb-3";
        pane.appendChild(mount);
        paneWrap.appendChild(pane);
      }
      if (t.feature) { pane.setAttribute("data-feature", t.feature); pane.setAttribute("data-write-gate", t.feature); }
    }
    // Panes exist now, so every field has a mount to land in.
    buildSettingsFields(fields);
    if (window.organizeSettingsRail) organizeSettingsRail();
  }

  /** @brief Settings open -> refetch, so module fields show what the server has now
   *  rather than the values captured at page load (tiers.js openSettings).
   */
  window.refreshModuleSettings = async function () {
    _pendingFields = {};               // a fresh open starts from what the server has
    await buildSettingsTabs();
    await buildModelPicker();
  };

  function init() {
    injectAssets();
    buildSettingsTabs();
    buildModelPicker();
  }

  if (document.readyState === "loading") {
    window.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();