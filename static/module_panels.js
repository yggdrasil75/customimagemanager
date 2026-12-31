/* Declared panels (host.add_panel, modules/ui_kit.py): a module describes its UI as
 * blocks - text, a status view its route answers, forms with actions - and a place,
 * and this file draws it on the web page. The desktop app draws the same declarations
 * (desktop/panels.py), so a module ships no JS for them.
 *
 * Places: a left tab, a controls tab, a Settings tab or pane, a dialog (opened by a
 * declared button with `opens`), or a host another part of the page offers:
 * CIMPanels.registerHost(id, fn(panel, el, inst) -> true when it took the panel).
 * The descriptors arrive inlined in the page as window.CIM_MODULE_UI.panels.
 */
(function () {
  "use strict";
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const TONE = { ok: "text-green-400", warn: "text-amber-300", danger: "text-red-400", muted: "text-gray-500" };
  const COLORS = ["#60a5fa", "#f472b6", "#34d399", "#fbbf24", "#a78bfa", "#f87171"];
  const T = (k, p) => (window._t ? _t(k, p) : k);
  const toast = m => (window.showToast ? showToast(m) : console.log(m));
  const when = t => (t ? new Date(t * 1000).toLocaleString() : "");
  /** @brief A value inside a double-quoted attribute selector (field keys hold dots, colons). */
  const q = s => String(s).replace(/["\\]/g, "\\$&");
  const INPUT = "text-xs bg-gray-700 border border-gray-600 rounded px-2 py-1 text-white";
  const btnHtml = o => (typeof cimButton === "function" ? cimButton({ size: "sm", ...o })
    : `<button type="button" class="px-2 py-1 rounded bg-gray-700 text-xs"${o.attrs ? Object.entries(o.attrs).map(([k, v]) => ` ${k}="${esc(v)}"`).join("") : ""}>${esc(o.label)}</button>`);

  /** @brief Fetch a module route and return its JSON (errors as {success: false, error}). */
  async function call(url, body, method) {
    const opt = method === "GET" || body === undefined ? {} :
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) };
    let d = null;
    try {
      const r = await fetch(url, opt);
      try { d = await r.json(); } catch (e) { d = null; }
      if (!d) d = { success: r.ok, error: r.ok ? "" : `HTTP ${r.status}` };
    } catch (e) { d = { success: false, error: String(e) }; }
    if (window.awaitBulk) d = await awaitBulk(d);
    if (d.success === undefined) d.success = d.ok !== false && !d.error;
    return d;
  }

  /** @brief True when every [key, allowed] condition holds ("!key": none of them). */
  function condOk(conds, vals) {
    for (const [key, allowed] of conds || []) {
      const neg = key.startsWith("!");
      const v = vals[neg ? key.slice(1) : key];
      const hit = (allowed || []).some(a => String(a) === String(v));
      if (hit === neg) return false;
    }
    return true;
  }

  // -- a form --------------------------------------------------------------------
  class Form {
    constructor(inst, spec, el) {
      this.inst = inst; this.spec = spec; this.el = el;
      this.dyn = [];            // fields from fields_url
      this.vals = {};
      this.touched = new Set();
      this.options = {};        // options_from lists (the view's "options")
      for (const f of spec.fields) this.vals[f.key] = f.default ?? (f.kind === "checks" ? [] : f.kind === "toggle" ? false : "");
      this.render();
      if (spec.fields_url) this.askFields(null);
    }
    fields() { return this.spec.fields.concat(this.dyn); }
    values() {
      const out = {};
      for (const f of this.fields())
        if (f.editable !== false && (condOk(f.show, this.vals) || f.kind === "hidden")) out[f.key] = this.vals[f.key];
      return out;
    }
    set(key, v, user, ask = true) {
      this.vals[key] = v;
      if (user) this.touched.add(key);
      this.refreshShown();
      // a filter field (field context=True): the panel's views follow its value
      const fd = this.fields().find(f => f.key === key);
      if (user && fd && fd.context && ask) { this.inst.extra[key] = v; this.inst.refresh(); }
      const deps = this.spec.depends || [];
      if (ask && user && this.spec.fields_url && (!deps.length || deps.includes(key))) this.askFields(key);
    }
    /** @brief Put values in (only fields the user has not edited, unless `force`);
     *  redrawn only when something changed, so a poll doesn't steal the focus. */
    fill(values, force) {
      let changed = false;
      for (const [k, v] of Object.entries(values || {})) {
        if (!force && this.touched.has(k)) continue;
        if (JSON.stringify(this.vals[k]) !== JSON.stringify(v)) { this.vals[k] = v; changed = true; }
      }
      if (force) this.touched = new Set();
      if (changed || force) this.render();
    }
    setOptions(opts) {
      const next = Object.assign({}, this.options, opts || {});
      if (JSON.stringify(next) === JSON.stringify(this.options)) return;
      this.options = next;
      this.render();
    }
    clear() {
      this.touched = new Set();
      for (const f of this.fields()) this.vals[f.key] = f.default ?? (f.kind === "checks" ? [] : f.kind === "toggle" ? false : "");
      this.render();
      if (this.spec.fields_url) this.askFields(null);
    }
    async askFields(changed) {
      const d = await call(this.spec.fields_url, { values: this.values(), changed });
      if (!d || d.success === false) return;
      this.applyForm(d);
    }
    applyForm(d) {
      if (Array.isArray(d.fields)) {
        this.dyn = d.fields;
        for (const f of this.dyn) if (!(f.key in this.vals) || !this.touched.has(f.key))
          this.vals[f.key] = (d.values && f.key in d.values) ? d.values[f.key] : (this.vals[f.key] ?? f.default ?? "");
      }
      if (d.values) for (const [k, v] of Object.entries(d.values)) { this.vals[k] = v; this.touched.delete(k); }
      if (d.note !== undefined) this.note = d.note;
      if (d.result !== undefined) this.result = d.result;
      if (d.options) this.options = Object.assign({}, this.options, d.options);
      this.render();
    }
    opts(f) { return (f.options && f.options.length ? f.options : this.options[f.options_from] || []); }
    control(f) {
      const v = this.vals[f.key];
      const k = esc(f.key);
      if (f.editable === false && f.kind !== "hidden") {   // shown, never posted (an option shows its label)
        const shown = (f.kind === "select" && (this.opts(f).find(([o]) => String(o) === String(v)) || [])[1]) || v;
        return `<span data-ro="${k}" class="text-xs text-gray-300 break-all flex-1">${esc(shown === "" || shown == null ? "-" : shown)}</span>`;
      }
      const ph = f.placeholder ? ` placeholder="${esc(f.placeholder)}"` : "";
      switch (f.kind) {
        case "textarea":
          return `<textarea data-k="${k}" rows="${f.rows || 3}" class="${INPUT} w-full font-mono"${ph}>${esc(v)}</textarea>`;
        case "toggle":
          return `<input type="checkbox" data-k="${k}" class="accent-green-600"${v ? " checked" : ""}>`;
        case "select":
          return `<select data-k="${k}" class="${INPUT}">${this.opts(f).map(([o, l]) =>
            `<option value="${esc(o)}"${String(o) === String(v) ? " selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
        case "checks": {
          const on = new Set((Array.isArray(v) ? v : String(v || "").split(",")).map(String));
          return `<span class="flex flex-wrap gap-2">${this.opts(f).map(([o, l]) =>
            `<label class="text-xs flex items-center gap-1"><input type="checkbox" data-k="${k}" data-v="${esc(o)}"${on.has(String(o)) ? " checked" : ""}> ${esc(l)}</label>`).join("")}</span>`;
        }
        case "hidden":
          return "";
        default: {
          // date / time / datetime: the browser's own pickers ("YYYY-MM-DD", "HH:MM:SS")
          const type = { password: "password", number: "number", date: "date", time: "time",
                         datetime: "datetime-local" }[f.kind] || "text";
          let extra = ["min", "max", "step"].filter(a => f[a] != null).map(a => ` ${a}="${esc(f[a])}"`).join("");
          if ((f.kind === "time" || f.kind === "datetime") && f.step == null) extra += ` step="1"`;   // seconds too
          return `<input type="${type}" data-k="${k}" value="${f.kind === "password" ? "" : esc(v)}" class="${INPUT} flex-1"${ph}${extra}${f.suggest ? ` list="sg_${this.spec.id}_${k}" autocomplete="off"` : ""}>`
            + (f.suggest ? `<datalist id="sg_${this.spec.id}_${k}"></datalist>` : "");
        }
      }
    }
    /** @brief A form in columns (ui.form columns=): its ungrouped fields and buttons in
     *  one wrapping row, then each group a block the columns never split. */
    renderColumns(fs) {
      const cols = +this.spec.columns, head = fs.filter(f => !f.group && f.kind !== "hidden");
      const groups = [];
      for (const f of fs) {
        if (!f.group || f.kind === "hidden") continue;
        let g = groups.find(x => x.name === f.group);
        if (!g) groups.push(g = { name: f.group, fields: [] });
        g.fields.push(f);
      }
      const row = f => `<label data-row="${esc(f.key)}" data-grp="${esc(f.group || "")}" class="flex items-center justify-between gap-2 text-xs text-gray-300 py-0.5"${f.help ? ` title="${esc(f.help)}"` : ""}>`
        + `<span class="truncate text-gray-400">${esc(f.label || f.key)}</span>${this.control(f).replace(" flex-1", "")}</label>`;
      let h = this.spec.title ? `<div class="text-xs font-bold text-gray-300 mb-1">${esc(this.spec.title)}</div>` : "";
      h += `<div class="flex flex-wrap items-center gap-2 mb-2 text-xs">`
        + head.map(f => `<label data-row="${esc(f.key)}" data-grp="" class="flex items-center gap-1 text-gray-400"${f.help ? ` title="${esc(f.help)}"` : ""}>`
          + `${f.kind === "toggle" ? "" : esc(f.label || f.key)} ${this.control(f).replace(" flex-1", "")}${f.kind === "toggle" ? " " + esc(f.label || f.key) : ""}</label>`).join("")
        + this.spec.actions.map(a => btnHtml({ label: a.label, variant: a.variant || "secondary",
            title: a.title || undefined, attrs: { "data-act": a.id } })).join("") + `</div>`;
      if (this.note) h += `<div class="text-[10px] text-gray-500 my-1" data-note>${esc(this.note)}</div>`;
      h += this.resultHtml();
      h += `<div class="gap-8" style="column-width:18rem;column-count:${cols}">${groups.map(g =>
        `<div data-group="${esc(g.name)}" class="mb-3" style="break-inside:avoid">`
        + `<div class="text-[11px] font-bold text-gray-300">${esc(g.name)}</div>${g.fields.map(row).join("")}</div>`).join("")}</div>`;
      return h;
    }
    /** @brief An action's result shown in the form (reply form.result: a new key, shown once). */
    resultHtml() {
      const r = this.result;
      if (!r) return "";
      return `<div data-result class="text-xs my-2">${r.state ? `<div class="${TONE[r.state_tone] || "text-gray-300"} font-bold mb-1">${esc(r.state)}</div>` : ""}`
        + viewHtml(r, []).replace("<pre class=\"", "<pre class=\"select-all ") + `</div>`;
    }
    render() {
      const fs = this.fields();
      if (+this.spec.columns > 1) return this.wire(fs, this.renderColumns(fs));
      let group = null, h = this.spec.title ? `<div class="text-xs font-bold text-gray-300 mb-1">${esc(this.spec.title)}</div>` : "";
      for (const f of fs) {
        if (f.kind === "hidden") continue;
        if ((f.group || "") !== group) {
          group = f.group || "";
          if (group) h += `<div class="text-[10px] uppercase tracking-wide text-gray-500 pt-2" data-group="${esc(group)}">${group === this.spec.side
            ? `<button type="button" data-side class="uppercase tracking-wide">${esc(group)} <span>&#9662;</span></button>` : esc(group)}</div>`;
        }
        const wide = f.kind === "textarea" || f.kind === "checks";
        h += `<div data-row="${esc(f.key)}" data-grp="${esc(f.group || "")}" class="${wide ? "" : "flex items-center gap-2 "}text-xs text-gray-300 my-1"${f.help ? ` title="${esc(f.help)}"` : ""}>`
          + `<span class="${wide ? "block mb-1" : "w-44 shrink-0"} text-gray-400">${esc(f.label || f.key)}</span>${this.control(f)}</div>`
          + (f.help && wide ? `<div class="text-[10px] text-gray-500 -mt-1 mb-1">${esc(f.help)}</div>` : "");
      }
      if (this.note) h += `<div class="text-[10px] text-gray-500 my-1" data-note>${esc(this.note)}</div>`;
      h += this.resultHtml();
      if (this.spec.actions.length) h += `<div class="flex flex-wrap gap-2 mt-2">${this.spec.actions.map(a =>
        btnHtml({ label: a.label, variant: a.variant || "secondary", title: a.title || undefined,
                  attrs: { "data-act": a.id } })).join("")}</div>`;
      this.wire(fs, h);
    }
    wire(fs, h) {
      this.el.innerHTML = h;
      this.el.querySelectorAll("[data-k]").forEach(inp => {
        const key = inp.dataset.k, f = fs.find(x => x.key === key);
        const read = () => {
          if (f.kind === "checks") return [...this.el.querySelectorAll(`[data-k="${q(key)}"]:checked`)].map(x => x.dataset.v);
          if (inp.type === "checkbox") return inp.checked;
          if (f.kind === "number") return inp.value === "" ? "" : Number(inp.value);
          return inp.value;
        };
        if (f.suggest) inp.addEventListener("focus", () => this.offer(f, inp));
        if (inp.tagName === "SELECT" || inp.type === "checkbox") {
          inp.addEventListener("change", () => this.set(key, read(), true));
        } else {
          // typing keeps the value; leaving the box asks fields_url (not per key stroke)
          inp.addEventListener("input", () => this.set(key, read(), true, false));
          inp.addEventListener("change", () => this.set(key, read(), true));
        }
      });
      const side = this.el.querySelector("[data-side]");
      if (side) side.addEventListener("click", () => { this.sideOpen = !this.sideShown(); this.refreshShown(); });
      this.el.querySelectorAll("[data-act]").forEach(b => b.addEventListener("click", () =>
        this.inst.runAction(this.spec.actions.find(a => a.id === b.dataset.act), this, b)));
      this.refreshShown();
    }
    /** @brief Fill a text field's datalist (ui_kit field suggest=): its url's list, or the one
     *  for another field's value. */
    async offer(f, inp) {
      const s = f.suggest;
      let found = (s.lists || {})[this.vals[s.by] || ""] || [];
      if (s.url) {
        const d = await call(s.url, undefined, "GET");
        found = ((d && d[s.list]) || []).map(r => r && typeof r === "object" ? r[s.value] : r);
      }
      const list = inp.parentElement && inp.parentElement.querySelector("datalist");
      if (list) list.innerHTML = found.filter(v => v != null && v !== "").map(v => `<option value="${esc(v)}">`).join("");
    }
    /** @brief Is the folded group (ui_kit form side=) open: by its button, or a field of it is set. */
    sideShown() {
      return this.sideOpen ?? this.fields().some(f => f.group === this.spec.side
        && ![null, undefined, "", false, f.default].includes(this.vals[f.key]));
    }
    refreshShown() {
      const shown = new Set();
      for (const f of this.fields()) {
        const row = this.el.querySelector(`[data-row="${q(f.key)}"]`);
        const on = condOk(f.show, this.vals);
        const folded = !!f.group && f.group === this.spec.side && !this.sideShown();
        if (row) row.classList.toggle("hidden", !on || folded);
        if (on) shown.add(f.group || "");
      }
      this.el.querySelectorAll("[data-group]").forEach(g => g.classList.toggle("hidden", !shown.has(g.dataset.group)));
    }
  }

  // -- a view ------------------------------------------------------------------------
  /** @brief A chart block as an inline SVG. */
  function chartSvg(c) {
    const pts = (c.series || []).flatMap(s => s.points || []);
    if (pts.length < 2) return "";
    const W = 600, H = 160, L = 44, B = 18, Tp = 6, R = 6;
    const xs = pts.map(p => +p[0]), ys = pts.map(p => +p[1]);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
    const sx = x => L + (x - x0) / Math.max(1e-9, x1 - x0) * (W - L - R);
    const sy = y => Tp + (1 - (y - y0) / Math.max(1e-9, y1 - y0)) * (H - Tp - B);
    const out = [`<line x1="${L}" y1="${Tp}" x2="${L}" y2="${H - B}" stroke="#4b5563"/><line x1="${L}" y1="${H - B}" x2="${W - R}" y2="${H - B}" stroke="#4b5563"/>`,
      `<text x="${L - 4}" y="${Tp + 8}" fill="#9ca3af" font-size="9" text-anchor="end">${esc(y1.toPrecision(3))}</text>`,
      `<text x="${L - 4}" y="${H - B}" fill="#9ca3af" font-size="9" text-anchor="end">${esc(y0.toPrecision(3))}</text>`,
      `<text x="${W - R}" y="${H - 4}" fill="#9ca3af" font-size="9" text-anchor="end">${esc(c.x_label || "")} ${esc(x1)}</text>`];
    (c.series || []).forEach((s, i) => {
      const col = COLORS[i % COLORS.length], p = s.points || [];
      if (!p.length) return;
      out.push(`<polyline fill="none" stroke="${col}" stroke-width="1.5" points="${p.map(([x, y]) => sx(+x).toFixed(1) + "," + sy(+y).toFixed(1)).join(" ")}"/>`);
      out.push(`<text x="${L + 6}" y="${Tp + 10 + 11 * i}" fill="${col}" font-size="9">${esc(s.name)} ${esc(p[p.length - 1][1])}</text>`);
    });
    return `<svg viewBox="0 0 ${W} ${H}" class="mt-2 w-full bg-gray-950 border border-gray-700 rounded">${out.join("")}</svg>`;
  }
  const bar = p => p && p.total ? `<div class="h-1.5 bg-gray-700 rounded mt-1"><div class="h-1.5 bg-green-500 rounded" style="width:${Math.min(100, Math.round(100 * p.done / p.total))}%"></div></div>` : "";
  /** @brief A row's action buttons; `reg` records each so its click can find it. */
  /** @brief A view's `stars` (ui_kit.stars): plain glyphs lit to the value (a half star
   *  half lit), the ones up to the pointer lit on hover; a click is a row action that
   *  posts {field: n}. Without a url they only show (a reader). */
  function starsHtml(s, reg) {
    if (!s) return "";
    const v = s.value == null ? null : +s.value, max = s.max || 5;
    let h = `<span class="cim-stars${s.url ? " cim-stars-set" : ""}${s.estimate ? " cim-stars-est" : ""}">`;
    for (let i = 1; i <= max; i++) {
      const on = v != null && v >= i - 0.001, half = !on && v != null && v >= i - 0.5;
      const cls = "cim-star" + (on ? " on" : half ? " half" : "");
      const t = esc((s.titles || [])[i - 1] || "");
      if (s.url) {
        const k = reg.push({ url: s.url, body: { [s.field || "stars"]: i } }) - 1;
        h += `<span role="button" tabindex="0" class="${cls}" data-row-act="${k}"${s.keys ? ` data-key="${i}"` : ""} title="${t}">\u2605</span>`;
      } else h += `<span class="${cls}" title="${t}">\u2605</span>`;
    }
    return h + `</span>` + (s.label ? `<span class="text-[11px] text-gray-400 ml-1 mr-1">${esc(s.label)}</span>` : "");
  }

  /** @brief Row actions' clicks; a span acting as a button (a star) takes Enter / Space too. */
  function bindRowActs(el, reg, run) {
    el.querySelectorAll("[data-row-act]").forEach(b => {
      b.addEventListener("click", () => run(reg[+b.dataset.rowAct], b));
      if (b.tagName !== "BUTTON") b.addEventListener("keydown", e => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); run(reg[+b.dataset.rowAct], b); }
      });
    });
  }

  function rowButtons(acts, reg, size) {
    return (acts || []).map(a => { const i = reg.push(a) - 1;
      const attrs = { "data-row-act": i };
      if (a.key) attrs["data-key"] = a.key;
      return btnHtml({ label: a.label, variant: a.variant || "secondary", attrs, size,
                       title: a.title ? a.title + (a.key ? ` (${a.key})` : "") : undefined }); }).join(" ");
  }

  // a strip button's `key`: pressed while its strip shows and nobody types, it clicks it
  document.addEventListener("keydown", e => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.key.length !== 1) return;
    const t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
    const b = [...document.querySelectorAll(`[data-panel-strip] [data-key="${q(e.key.toLowerCase())}"]`)]
      .find(x => !x.disabled && x.offsetParent !== null);
    if (b) { e.preventDefault(); b.click(); }
  });

  /** @brief A view (a status route's reply) as HTML; row actions are collected in `reg`. */
  function viewHtml(d, reg) {
    let h = "";
    for (const l of d.lines || []) h += `<div>${esc(l)}</div>`;
    if (d.stars) h += `<div class="my-1">${starsHtml(d.stars, reg)}</div>`;
    if (d.progress) h += `<div class="text-[11px] text-gray-400">${esc(d.progress.label || `${d.progress.done} / ${d.progress.total}`)}</div>${bar(d.progress)}`;
    if (d.rows && d.rows.length) h += `<table class="text-[11px]"><tbody>${d.rows.map(r =>
      `<tr><td class="pr-3 text-gray-500">${esc(r.label)}</td><td class="${TONE[r.tone] || ""}">${esc(r.value)}</td></tr>`).join("")}</tbody></table>`;
    if (d.list && d.list.length) h += `<ul class="mt-1">${d.list.map(i => `<li class="${TONE[i.tone] || ""}">${esc(i.text)}</li>`).join("")}</ul>`;
    if (d.items) h += d.items.length ? `<div class="space-y-1 mt-1">${d.items.map(it =>
      `<div class="bg-gray-900/40 rounded px-2 py-1"><div class="flex items-center gap-2">${okSrc(it.image) ? `<img src="${esc(it.image)}" alt="" loading="lazy" onerror="this.remove()" class="w-12 h-12 object-cover rounded flex-shrink-0">` : ""}<span class="flex-1 min-w-0 truncate ${TONE[it.tone] || "text-gray-300"}" title="${esc(it.title)}">${esc(it.title)}</span>`
      + (it.badge ? `<span class="text-[10px] ${TONE[it.badge_tone || it.tone] || "text-gray-400"}">${esc(it.badge)}</span>` : "")
      + `</div>${(it.lines || []).map(l => typeof l === "string" ? `<div class="text-[10px] text-gray-500 truncate">${esc(l)}</div>`
        : `<div class="text-[10px] truncate ${TONE[l.tone] || "text-gray-500"}">${esc(l.text)}</div>`).join("")}${bar(it.progress)}`
      + (it.actions && it.actions.length ? `<div class="flex flex-wrap gap-1 mt-1">${rowButtons(it.actions, reg)}</div>` : "") + `</div>`).join("")}</div>`
      : (d.empty ? `<div class="text-[11px] text-gray-500">${esc(d.empty)}</div>` : "");
    if (d.table) {
      const anyAct = (d.table.rows || []).some(r => r && r.actions && r.actions.length);
      h += `<div class="overflow-x-auto"><table class="w-full text-[11px] mt-1">${d.table.head ? `<thead><tr>${d.table.head.map(c => `<th class="text-left text-gray-500 font-normal">${esc(c)}</th>`).join("")}${anyAct ? "<th></th>" : ""}</tr></thead>` : ""}<tbody>${(d.table.rows || []).map(r =>
        `<tr class="${TONE[r.tone] || ""}">${(r.cells || r).map(c => `<td>${esc(c)}</td>`).join("")}${anyAct ? `<td class="text-right">${rowButtons(r.actions, reg)}</td>` : ""}</tr>`).join("")}</tbody></table></div>`;
    }
    if (d.chart) h += chartSvg(d.chart);
    if (d.sections && d.sections.length) h += `<div class="space-y-2 mt-1">${d.sections.map(s =>
      `<details${s.open ? " open" : ""} class="bg-gray-900/40 rounded p-2"><summary class="cursor-pointer font-bold text-gray-300">${esc(s.title)}`
      + (s.note ? ` <span class="text-gray-500 font-normal">${esc(s.note)}</span>` : "") + `</summary>`
      + `<div data-keep="s:${esc(s.title)}" class="mt-1 max-h-64 overflow-y-auto">${viewHtml(s.view || {}, reg)}</div></details>`).join("")}</div>`;
    if (d.tabs && d.tabs.length) h += `<div data-vtabs class="mt-2"><div class="flex gap-1 border-b border-gray-700">${d.tabs.map(t =>
      `<button type="button" data-vtab="${esc(t.id)}" class="px-2 py-1 rounded-t text-[11px] text-gray-400">${esc(t.label)}</button>`).join("")}</div>`
      + `<div data-vtab-box class="h-64 overflow-y-auto border border-t-0 border-gray-700 rounded-b p-1">${d.tabs.map(t =>
        `<div data-vtab-body="${esc(t.id)}">${viewHtml(t.view || {}, reg)}</div>`).join("")}</div></div>`;
    if (d.log && d.log.length) h += `<div class="mt-2 text-gray-500">${esc(T("module_ui.log"))}</div><ul class="text-[11px] text-gray-400">${d.log.map(l =>
      `<li>${esc(when(l.at))}${l.at ? " - " : ""}${esc(l.text)}</li>`).join("")}</ul>`;
    if (d.image && okSrc(d.image.src))
      h += `<img src="${esc(d.image.src)}" alt="${esc(d.image.alt || "")}" class="mt-2 rounded bg-white p-1" style="width:${+d.image.size || 160}px;height:auto">`;
    if (d.pre != null) h += `<pre data-keep="pre" class="bg-black/60 border border-gray-700 rounded p-2 mt-2 max-h-56 overflow-auto text-[10px] font-mono whitespace-pre-wrap">${esc(Array.isArray(d.pre) ? d.pre.join("\n") : d.pre)}</pre>`;
    if (d.note) h += `<div class="text-[10px] text-gray-500 mt-1">${esc(d.note)}</div>`;
    if (d.link) h += `<a href="${esc(d.link.url)}" target="_blank" class="text-sky-400 hover:text-sky-300 text-[11px]">${esc(d.link.label || d.link.url)}</a>`;
    return h;
  }

  /** @brief A view picture comes from the server itself (a route) or is inline (data:). */
  function okSrc(s) { return typeof s === "string" && /^(\/|data:image\/)/.test(s) && !s.startsWith("//"); }

  // -- a mounted panel ------------------------------------------------------------------
  class Panel {
    constructor(spec, el) {
      this.spec = spec; this.el = el; this.forms = {}; this.status = []; this.filename = null;
      this.timer = null;
      this.extra = {};          // context an opener gave (a row action's open / context)
      this.withFile = false;    // controls / area panels (and dialogs they open) send the open file
      this.compact = false;     // an area strip
      el.innerHTML = "";
      el.dataset.panel = spec.id;
      if (spec.feature) el.setAttribute("data-feature", spec.feature);
      this.vtab = {}; this.vtop = {};           // a view's open tab, per status block
      this.waiting = new Set();
      // columns: the blocks side by side on a wide screen, split evenly in order
      const ncol = el.tagName === "SPAN" ? 1 : Math.max(1, +spec.columns || 1), blocks = spec.blocks || [];
      let cols = [el];
      if (ncol > 1) {
        const grid = document.createElement("div");
        grid.className = "grid gap-4 " + (ncol === 3 ? "md:grid-cols-3" : "md:grid-cols-2");   // whole names: the CSS build scans them
        el.appendChild(grid);
        cols = Array.from({ length: ncol }, () => grid.appendChild(document.createElement("div")));
      }
      const per = Math.ceil(blocks.length / ncol);
      blocks.forEach((b, i) => {
        const box = document.createElement(el.tagName === "SPAN" ? "span" : "div");
        // an area strip's pieces wrap inside the pane (five stars and Clear in a narrow column)
        box.className = el.tagName === "SPAN" ? "inline-flex flex-wrap items-center gap-1 max-w-full" : "mb-3";
        box.dataset.block = b.id;
        cols[Math.min(cols.length - 1, Math.floor(i / per))].appendChild(box);
        if (b.type === "text") box.innerHTML = `<p class="text-[11px] ${TONE[b.tone] || "text-gray-400"}">${esc(b.text)}</p>`;
        else if (b.type === "form") this.forms[b.id] = new Form(this, b, box);
        else if (b.type === "status") {
          box.innerHTML = el.tagName === "SPAN" ? `<span data-view class="inline-flex flex-wrap items-center gap-1 max-w-full"></span>`
            : `<div class="text-xs text-gray-300" data-view><span class="text-gray-500">${esc(T("common.loading"))}</span></div>`;
          this.status.push({ spec: b, el: box.querySelector("[data-view]") });
        }
      });
      if (window.applyFeatureVisibility) applyFeatureVisibility(el);
    }
    visible() { return this.el.isConnected && this.el.offsetParent !== null; }
    /** @brief What the front end has open, sent with every request (modules/ui_kit.py: Context). */
    ctx() {
      const c = Object.assign({}, this.extra);
      if (this.withFile && !("filename" in c)) { const f = this.filename || window.currentFile; if (f) c.filename = f; }
      // the listing scope a module set goes with it too
      if (typeof galleryScopeArgs === "function")
        for (const [k, v] of Object.entries(galleryScopeArgs())) if (!(k in c)) c[k] = v;
      return c;
    }
    async refresh() {
      clearTimeout(this.timer);
      const run = this.run = (this.run || 0) + 1;
      let again = null;
      // a panel that follows the open file: edits not saved belong to the file they were
      // made on, so another file's view fills every field again
      const file = this.withFile ? (this.ctx().filename || "") : null;
      if (file !== this.lastFile) {
        if (this.lastFile !== undefined) for (const f of Object.values(this.forms || {})) f.touched = new Set();
        this.lastFile = file;
        if (this.withFile) this.waiting = new Set(this.status.map(s => s.spec.id));
      }
      for (const s of this.status) {
        const qs = Object.entries(this.ctx()).filter(([, v]) => v !== undefined && v !== null && v !== "")
          // a list in the context (the selection a dialog was opened for) goes as JSON (ui_kit.arg_list)
          .map(([k, v]) => encodeURIComponent(k) + "=" + encodeURIComponent(typeof v === "object" ? JSON.stringify(v) : v)).join("&");
        const url = s.spec.url + (qs ? (s.spec.url.includes("?") ? "&" : "?") + qs : "");
        const d = await call(url, undefined, "GET");
        if (run !== this.run) return;
        if (this.withFile && file !== this.lastFile) return;
        this.showView(s.el, d);
        if (d && d.success !== false) this.waiting.delete(s.spec.id);
        if (s.spec.poll && (d.busy || d.live)) again = again == null ? s.spec.poll : Math.min(again, s.spec.poll);
      }
      if (again != null) this.timer = setTimeout(() => { if (this.visible()) this.refresh(); }, again * 1000);
    }
    /** @brief Draw a status block; its scrolling boxes stay where they were. */
    showView(el, d) {
      if (!d || d.success === false) { el.innerHTML = `<div class="text-red-400">${esc((d && d.error) || "status unavailable")}</div>`; return; }
      if (d.view) d = Object.assign({}, d, d.view);
      const reg = [];
      if (this.compact) {
        // an area strip: short lines and the view's buttons, inline; hidden when it says so
        this.el.classList.toggle("hidden", !!d.hidden);
        if (this.scopeArg && !!this.reorder !== !!d.reorder)
          document.querySelectorAll(".gallery-item[data-filename]").forEach(t => { t.draggable = !!d.reorder; });
        if (this.scopeArg) this.reorder = d.reorder || null;
        el.innerHTML = (d.lines || []).map(l => `<span class="text-[11px] text-gray-400 mr-1">${esc(l)}</span>`).join("")
          + starsHtml(d.stars, reg)
          + (this.viewStrip ? `<span class="flex-1"></span>` : "") + rowButtons(d.actions, reg, "xs");   // a strip: small buttons
        bindRowActs(el, reg, (a, b) => this.rowAction(a, b));
        return;
      }
      const block = this.el.closest("[data-panel-block]");    // a block strip: title and all
      if (block) block.classList.toggle("hidden", !!d.hidden);
      const kept = {};
      el.querySelectorAll("[data-keep]").forEach(x => { kept[x.dataset.keep] = x.scrollTop; });
      const boxWas = el.querySelector("[data-vtab-box]"), boxTop = boxWas ? boxWas.scrollTop : 0;
      el.innerHTML = (d.state ? `<div class="${TONE[d.state_tone] || "text-gray-400"} mb-1">${esc(d.state)}</div>` : "")
        + (d.actions && d.actions.length ? `<div class="flex flex-wrap gap-1 mb-1">${rowButtons(d.actions, reg)}</div>` : "")
        + viewHtml(d, reg);
      // tabs: show the one open before this refresh (else the first); a click switches
      const tabs = el.querySelector("[data-vtabs]");
      if (tabs) {
        const key = el.closest("[data-block]")?.dataset.block || "";
        const box = tabs.querySelector("[data-vtab-box]"), tops = this.vtop[key] = this.vtop[key] || {};
        if (boxWas) tops[this.vtab[key]] = boxTop;
        const pick = id => {
          this.vtab[key] = id;
          tabs.querySelectorAll("[data-vtab]").forEach(b => {
            const on = b.dataset.vtab === id;
            b.classList.toggle("bg-gray-700", on); b.classList.toggle("text-white", on); b.classList.toggle("text-gray-400", !on);
          });
          tabs.querySelectorAll("[data-vtab-body]").forEach(x => x.classList.toggle("hidden", x.dataset.vtabBody !== id));
          box.scrollTop = tops[id] || 0;
        };
        const ids = [...tabs.querySelectorAll("[data-vtab]")].map(b => b.dataset.vtab);
        pick(ids.includes(this.vtab[key]) ? this.vtab[key] : ids[0]);
        tabs.querySelectorAll("[data-vtab]").forEach(b => b.addEventListener("click", () => { tops[this.vtab[key]] = box.scrollTop; pick(b.dataset.vtab); }));
      }
      el.querySelectorAll("[data-keep]").forEach(x => { x.scrollTop = kept[x.dataset.keep] || 0; });
      bindRowActs(el, reg, (a, b) => this.rowAction(a, b));
      // the view feeds the forms: option lists, values (untouched fields only), fields
      for (const f of Object.values(this.forms)) {
        if (d.options) f.setOptions(d.options);
        const fd = (d.forms || {})[f.spec.id];
        f.el.classList.toggle("hidden", !!(fd && fd.hidden));
        if (fd) { if (fd.fields) f.applyForm({ fields: fd.fields }); f.fill(fd.values || {}, false); }
        // the view says which actions can't run now (a build is running: Build is off)
        const off = new Set(d.disabled || []);
        f.el.querySelectorAll("[data-act]").forEach(b => { b.disabled = off.has(b.dataset.act); });
      }
    }
    async ask(spec) {
      const v = window.prompt(spec.label || "", spec.default || "");
      return v === null ? null : v;
    }
    async rowAction(a, el) {
      if (!a) return;
      if (a.open) { open(a.open, Object.assign({}, this.ctx(), a.context || {})); return; }
      if (a.context && !a.url) { Object.assign(this.extra, a.context); this.refresh(); return; }
      if (a.file) { if (window.selectFile) selectFile(a.file); return; }
      if (a.scope) { for (const [arg, v] of Object.entries(a.scope)) setScope(arg, v); return; }
      if (a.tab) { goTab(a.tab); return; }
      if (a.fill) {
        const f = this.forms[a.fill];
        if (f) { f.fill(a.values || {}, true); if (f.el.scrollIntoView) f.el.scrollIntoView({ block: "nearest" }); }
        return;
      }
      if (a.confirm && !confirm(a.confirm)) return;
      const body = Object.assign({}, this.ctx(), a.body || {});
      if (a.needs === "selection") {
        body.filenames = [...(window.selectedFiles || [])];
        if (!body.filenames.length) { alert(T("module_ui.select_files")); return; }
      }
      if (a.ask) { const v = await this.ask(a.ask); if (v === null) return; body[a.ask.field] = v; }
      if (el) el.disabled = true;
      if (window.flushAutosave) await flushAutosave();
      const d = await call(a.url, body);
      if (el) el.disabled = false;
      await this.reply(d, null, a);
      // a gallery view's strip (Empty trash, Pack now): the grid it sits over lists again
      if (this.viewStrip && d.success && window.loadGallery) loadGallery();
    }
    /** @brief Post a form's values to the file they are of; refused while the form still holds
     *  another file's (`waiting`: the views not read yet for this one). */
    async runAction(a, form, el) {
      if (!a) return;
      if (form && this.waiting.size) { toast(T("module_ui.form_loading")); return; }
      if (a.confirm && !confirm(a.confirm)) return;
      const body = Object.assign({}, this.ctx(), form ? form.values() : {});
      if (a.ask) { const v = await this.ask(a.ask); if (v === null) return; body[a.ask.field] = v; }
      const og = el ? el.textContent : "";
      if (el) { el.disabled = true; el.textContent = a.busy || (a.label + "..."); }
      if (window.flushAutosave) await flushAutosave();
      const d = await call(a.url, body);
      if (el) { el.disabled = false; el.textContent = og; }
      await this.reply(d, form, a);
    }
    /** @brief An action's reply (modules/ui_kit.py lists the keys). */
    async reply(d, form, a) {
      if (!d.success) { toast(T("module_ui.action_failed", { action: (a && a.label) || "", error: d.error || "" })); this.refresh(); return; }
      if (d.message || d.note) toast(d.message || d.note);
      if (d.relist && window.loadGallery) loadGallery();
      else if (d.tiles && window.refreshTiles) refreshTiles(d.tiles);   // changed rows: those tiles only
      // what the action wrote to the open file (a skeleton removed): read it again
      if (d.refile && window.currentFile && typeof selectFile === "function") selectFile(window.currentFile);
      if (d.play) window.open(d.play, "_blank");      // a clip to play
      // what the action changed may show in the strips too (a file added in a dialog)
      if (!this.compact) setTimeout(refreshStrips, 0);
      if (d.prompt) {
        const p = d.prompt;
        if (p.message) toast(p.message);
        const v = await this.ask(p);
        if (v !== null) return this.reply(await call(p.url, Object.assign({}, p.body || {}, { [p.field]: v })), form, a);
      }
      if (d.form) { const f = this.forms[d.form.id] || form; if (f) f.applyForm(d.form); }
      if (d.view) showViewDialog((a && a.label) || this.spec.title, d.view);
      if (d.reconnect && window.cimAwaitRestart) return cimAwaitRestart(d, null);
      if (d.reload) { location.reload(); return; }
      const on = a && a.on_done;
      if (on === "clear" && form) form.clear();
      if (on === "reload" && window.loadGallery) loadGallery();
      if (on === "close" && this.close) { this.close(); return; }
      this.refresh();
    }
  }

  /** @brief Show a view in a modal dialog. */
  function showViewDialog(title, view) {
    const dlg = modal(title);
    const reg = [];
    dlg.body.innerHTML = `<div class="text-xs text-gray-300">${viewHtml(view, reg)}</div>`;
  }

  /** @brief A centred dialog box: {root, body, close}. */
  function modal(title) {
    const root = document.createElement("div");
    root.className = "fixed inset-0 bg-black/70 flex items-center justify-center z-50";
    root.innerHTML = `<div class="bg-gray-800 p-4 rounded-lg border border-gray-600 w-[720px] max-w-[95vw] max-h-[90vh] flex flex-col">
      <div class="flex justify-between items-center mb-3"><h2 class="font-bold text-green-400">${esc(title)}</h2>
      <button data-close class="text-gray-400 hover:text-white text-lg leading-none">&times;</button></div>
      <div data-body class="overflow-y-auto flex-1 pr-1"></div></div>`;
    document.body.appendChild(root);
    const close = () => root.remove();
    root.querySelector("[data-close]").addEventListener("click", close);
    root.addEventListener("click", e => { if (e.target === root) close(); });
    return { root, body: root.querySelector("[data-body]"), close };
  }

  // -- placements ------------------------------------------------------------------------
  const PANELS = {}, HOSTS = {}, WAITING = {};
  const SCOPES = {};        // listing scope arg -> {value, panels: its banner's strips}
  const inst = {};

  /** @brief The left pane tab of a panel placed on the left. */
  function leftPane(spec) {
    const id = "panel_pane_" + spec.id;
    let el = document.getElementById(id);
    if (!el) {
      const anchor = document.getElementById("gallery_pane");
      el = document.createElement("div");
      el.id = id;
      el.className = "hidden flex-1 overflow-y-auto p-3 text-sm";
      if (anchor && anchor.parentElement) anchor.parentElement.appendChild(el); else document.body.appendChild(el);
    }
    return el;
  }

  /** @brief Put a panel into a left pane tab (its own or a shared group). */
  function placeLeft(spec, group) {
    const el = leftPane(spec);
    const p = inst[spec.id] = new Panel(spec, el);
    if (window.registerLeftTab) registerLeftTab({ id: spec.id, label: spec.title, feature: spec.feature || undefined,
      paneId: el.id, group: group || undefined, onShow: () => p.refresh() });
  }

  /** @brief Put a panel into the controls pane. */
  function placeControls(spec) {
    const bodies = document.getElementById("controls_tab_bodies");
    let el = document.getElementById("controls_pane_" + spec.id);
    if (!el) {
      el = document.createElement("div");
      el.id = "controls_pane_" + spec.id;
      el.className = "controls-tab-pane hidden h-full overflow-y-auto p-3";
      (bodies || document.body).appendChild(el);
    }
    const p = inst[spec.id] = new Panel(spec, el);
    p.withFile = true;
    if (window.registerControlsTab) registerControlsTab({ id: spec.id, label: spec.title, feature: spec.feature || undefined, kinds: spec.kinds,
      onShow: fn => { p.filename = fn || null; p.refresh(); } });
  }

  /** @brief Put a panel into a Settings tab, or into a mount box of one. */
  function placeSettings(spec, pane) {
    const show = () => {
      const el = document.getElementById("settings_pane_module_" + pane) || document.querySelector(`[data-settings-pane="${pane}"]`);
      if (!el) return;
      let box = el.querySelector(`[data-panel="${q(spec.id)}"]`);
      if (!box) {
        box = document.createElement("div");
        box.dataset.panel = spec.id;
        // order < 0: at the top of the pane, as one line of it (quotas' usage bar)
        if (spec.order < 0) { box.className = "mb-3"; el.insertBefore(box, el.firstChild); }
        else {
          if (pane !== spec.id) box.className = "mt-4 border-t border-gray-700 pt-3";
          el.appendChild(box);
        }
        inst[spec.id] = new Panel(spec, box);
      }
      inst[spec.id].refresh();
    };
    document.addEventListener("module-settings-tab", ev => { if (ev.detail === pane) show(); });
    document.addEventListener("cim:settings-tab", ev => { if (String(ev.detail || "") === pane) show(); });
  }

  /** @brief Put a panel where its `place` says. */
  function place(spec, w) {
    if (w.kind === "left") placeLeft(spec, w.arg);
    else if (w.kind === "controls") placeControls(spec);
    else if (w.kind === "settings") placeSettings(spec, w.arg || spec.id);
    else if (w.kind === "area") placeArea(spec, w.arg);
    else if (w.kind === "view") placeViewStrip(spec, w.arg);
    else if (w.kind === "scope") placeScope(spec, w.arg);
    // dialogs mount when opened
  }

  /** @brief A panel placed in a host: given to the host when it is (or becomes) there,
   *  else, after the page settles, to its fallback place. */
  function placeInHost(spec, w) {
    const h = HOSTS[w.host];
    if (h) {
      const el = document.createElement("div");
      el.id = "panel_pane_" + spec.id;
      el.className = "hidden flex-1 overflow-y-auto p-3 text-sm";
      document.body.appendChild(el);
      const p = inst[spec.id] = new Panel(spec, el);
      if (h(spec, el, p)) return;
      el.remove();
      delete inst[spec.id];
    }
    (WAITING[w.host] ||= []).push(spec);
    setTimeout(() => {
      const list = WAITING[w.host] || [];
      const i = list.indexOf(spec);
      if (i < 0) return;
      list.splice(i, 1);
      place(spec, w);
    }, 2000);
  }

  /** @brief Open a dialog panel; `context` (an opener's) goes with its requests. */
  /** @brief A drawer panel (place "drawer"): a side panel beside the page, not over it,
   *  re-read when the open file or the listing scope changes; opening it again closes it. */
  const DRAWERS = {};
  function drawer(spec, context) {
    const had = DRAWERS[spec.id], want = Object.assign({}, context || {});
    delete want.filename;
    if (had) {
      // the same opener closes it; another (another file's or scope's) switches it
      if (JSON.stringify(had.p.extra) === JSON.stringify(want)) { had.root.remove(); delete DRAWERS[spec.id]; return null; }
      had.p.extra = want; had.p.refresh(); return had.p;
    }
    const root = document.createElement("aside");
    root.dataset.drawer = spec.id;
    root.className = "fixed top-0 right-0 bottom-0 w-[22rem] max-w-[90vw] z-40 flex flex-col bg-gray-900 border-l border-gray-700 shadow-2xl text-sm";
    root.innerHTML = `<div class="flex items-center gap-2 px-3 py-2 bg-gray-800 border-b border-gray-700">
      <h2 class="flex-1 font-bold text-green-400 truncate">${esc(spec.title)}</h2>
      <button data-close class="text-gray-400 hover:text-white text-lg leading-none">&times;</button></div>
      <div data-body class="flex-1 overflow-y-auto p-3"></div>`;
    document.body.appendChild(root);
    const p = new Panel(spec, root.querySelector("[data-body]"));
    p.extra = Object.assign({}, context || {});
    delete p.extra.filename;
    p.withFile = true;
    const close = () => { root.remove(); delete DRAWERS[spec.id]; };
    p.close = close;
    root.querySelector("[data-close]").addEventListener("click", close);
    DRAWERS[spec.id] = { root, p };
    p.refresh();
    return p;
  }
  /** @brief Re-read every open drawer. */
  function refreshDrawers() { for (const d of Object.values(DRAWERS)) d.p.refresh(); }

  /** @brief Open a panel as a dialog or drawer with a context (the selection, the open file). */
  function open(pid, context) {
    const spec = PANELS[pid];
    if (!spec) return;
    if (window.CIMFeatures && spec.feature && !CIMFeatures.allowed(spec.feature)) return;
    if ((spec.where || {}).kind === "drawer") return drawer(spec, context);
    const dlg = modal(spec.title);
    const p = new Panel(spec, dlg.body);
    p.close = dlg.close;
    p.extra = Object.assign({}, context || {});
    p.withFile = "filename" in p.extra;
    p.refresh();
    return p;
  }

  // -- area strips: one Panel per copy of the area in the page (an area can be drawn in
  // several places), re-read when the file or the listing scope changes
  const STRIPS = [];
  /** @brief A strip with a form (the date row under the description), or one declared
   *  block=True, is a block of its column under its title, drawn whole; the others are one
   *  inline row. */
  const fullStrip = spec => !!spec.block || (spec.blocks || []).some(b => b.type === "form");
  /** @brief Draw a panel into every copy of an area strip. */
  function placeArea(spec, area) {
    STRIPS.push(spec);
    if (window.registerControlButton)
      registerControlButton(area, fullStrip(spec)
        ? `<div class="w-full" data-panel-block="${esc(spec.id)}">`
          + `<label class="block text-[10px] font-bold text-gray-400 uppercase tracking-wider mb-1">${esc(spec.title || "")}</label>`
          + `<div data-panel-strip="${esc(spec.id)}"></div></div>`
        : `<span data-panel-strip="${esc(spec.id)}" class="inline-flex flex-wrap items-center gap-1 max-w-full"></span>`);
    refreshStrips();
  }
  function refreshStrips() {
    for (const sc of Object.values(SCOPES)) for (const p of sc.panels) if (sc.value) p.refresh();
    for (const spec of STRIPS) {
      document.querySelectorAll(`[data-panel-strip="${q(spec.id)}"]`).forEach(el => {
        if (!el._panel) {
          const p = new Panel(spec, el);
          p.withFile = true; p.compact = !fullStrip(spec);
          el._panel = p;
          if (!inst[spec.id]) inst[spec.id] = p;
        }
        el._panel.refresh();
      });
    }
  }
  const VIEW_STRIPS = [];
  /** @brief A strip above the grid while gallery view `vid` shows (place "view:<id>"):
   *  the view's totals and buttons, re-read on entering it and after each listing. */
  function placeViewStrip(spec, vid) {
    const scroll = document.getElementById("gallery_scroll");
    if (!scroll) return;
    let box = document.getElementById("gallery_view_strips");
    if (!box) {
      box = document.createElement("div");
      box.id = "gallery_view_strips";
      box.className = "flex-shrink-0 px-4";
      scroll.parentNode.insertBefore(box, scroll);
    }
    const el = document.createElement("div");
    el.dataset.viewStrip = vid;
    el.className = "hidden flex flex-wrap items-center gap-2 py-1 text-xs text-gray-300";
    box.appendChild(el);
    const p = new Panel(spec, el);
    p.compact = true; p.viewStrip = vid;
    if (!inst[spec.id]) inst[spec.id] = p;
    VIEW_STRIPS.push({ vid, el, p });
    refreshViewStrips();
  }
  /** @brief Re-read the strips of the gallery view now showing, in the grid's scope. */
  function refreshViewStrips() {
    const cur = typeof galleryView !== "undefined" ? galleryView : "grid";
    // the strip speaks of what the grid lists: it gets the listing's q / folder / scope
    let scope = {};
    try { if (typeof galleryQuery === "function") scope = galleryQuery(); } catch (e) { /* no gallery */ }
    for (const s of VIEW_STRIPS) {
      s.el.classList.toggle("hidden", s.vid !== cur);
      if (s.vid !== cur) continue;
      s.p.extra = {};
      for (const [k, v] of Object.entries(scope)) if (v) s.p.extra[k] = v === true ? 1 : v;
      s.p.refresh();
    }
  }
  /** @brief The banner of listing scope `arg`: its strips, the area <arg>_tools, a close button. */
  function placeScope(spec, arg) {
    let sc = SCOPES[arg];
    if (!sc) {
      sc = SCOPES[arg] = { value: "", panels: [] };
      if (window.registerGalleryScope)
        registerGalleryScope({ arg, value: () => sc.value, missing: () => T("module_ui.open_scope_first", { scope: spec.title }) });
      if (window.registerControlButton) {
        registerControlButton("gallery_banners", `<div data-scope-bar="${esc(arg)}" class="hidden flex-wrap items-center gap-2 px-4 py-2 bg-gray-800 border-b border-gray-700 flex-shrink-0 text-xs">`
          + `<span data-scope-strips class="contents"></span><span class="contents" data-ext-area="${esc(arg)}_tools"></span>`
          + `<button type="button" data-scope-close class="ml-auto text-gray-400 hover:text-white px-1" title="${esc(T("module_ui.leave_scope"))}">&#10005;</button></div>`);
        if (window.refreshControlButtons) refreshControlButtons();
      }
    }
    const bar = document.querySelector(`[data-scope-bar="${q(arg)}"]`);
    if (!bar) return;
    const close = bar.querySelector("[data-scope-close]");
    if (close && !close._wired) { close._wired = true; close.addEventListener("click", () => setScope(arg, "")); }
    const el = document.createElement("span");
    el.className = "inline-flex flex-wrap items-center gap-1";
    el.dataset.panelStrip = spec.id;
    bar.querySelector("[data-scope-strips]").appendChild(el);
    const p = new Panel(spec, el);
    p.compact = true; p.scopeArg = arg;
    el._panel = p;
    if (!inst[spec.id]) inst[spec.id] = p;
    sc.panels.push(p);
    refreshStrips();
  }
  /** @brief A row action's `tab`: a left tab ("review"), or "settings:<pane>" a Settings
   *  pane (a module's tab id or a core pane), opening Settings on it when it is closed. */
  async function goTab(tab) {
    if (!tab.startsWith("settings:")) {
      if (window.closeSettings) closeSettings();
      if (window.setPane) setPane(tab);
      return;
    }
    const pane = tab.slice(9);
    const modal = document.getElementById("settings_modal");
    if (modal && modal.classList.contains("hidden") && window.openSettings) await openSettings();
    const key = document.querySelector(`[data-settings-pane="module_${q(pane)}"]`) ? "module_" + pane : pane;
    if (window.settingsTab) settingsTab(key);
    // what a click on the tab sends: module panes and declared panels draw on it
    document.dispatchEvent(new CustomEvent("module-settings-tab", { detail: pane }));
  }
  /** @brief Set listing scope `arg` or leave it (""): the gallery lists it from
   *  its first page, with no folder or search of its own; strips and drawers follow. */
  function setScope(arg, value) {
    const sc = SCOPES[arg] || (SCOPES[arg] = { value: "", panels: [] });
    const was = sc.value;
    sc.value = value || "";
    if (sc.value) {
      if (typeof currentFolder !== "undefined") currentFolder = "";
      if (typeof currentSearch !== "undefined") currentSearch = "";
      const si = document.getElementById("search_input"); if (si) si.value = "";
      const fs = document.getElementById("folder_select"); if (fs) fs.value = "";
      if (window.setPane) setPane("gallery");
    }
    const bar = document.querySelector(`[data-scope-bar="${q(arg)}"]`);
    if (bar) { bar.classList.toggle("hidden", !sc.value); bar.classList.toggle("flex", !!sc.value); }
    const fp = document.getElementById("folder_picker");
    if (fp) fp.classList.toggle("hidden", Object.values(SCOPES).some(s => s.value));
    if (was === sc.value) return;
    if (window.safeClearSelection) safeClearSelection();
    if (typeof currentPage !== "undefined") currentPage = 0;
    if (window.loadGallery) loadGallery();
    if (window.galleryScopeChanged) galleryScopeChanged(arg);
  }
  /** @brief The value of listing scope `arg` now ("" while it is not set). */
  const scopeValue = arg => (SCOPES[arg] ? SCOPES[arg].value : "");

  // a scope banner whose view says `reorder`: tiles drag onto one another to reorder the
  // listing; the new order of the loaded page goes to that url
  let dragSrc = "";
  const DROP = ["ring-2", "ring-blue-400"];
  /** @brief The scope banner panel that makes the grid reorderable now, or null. */
  const reorderer = () => Object.values(SCOPES).flatMap(s => (s.value ? s.panels : [])).find(p => p.reorder) || null;
  /** @brief `order` after moving `src` onto `dst` (before it moving up, after it moving down). */
  function movedOrder(order, src, dst) {
    const from = order.indexOf(src), to = order.indexOf(dst), out = order.slice();
    if (from < 0 || to < 0 || from === to) return out;
    out.splice(from, 1);
    out.splice(to, 0, src);
    return out;
  }
  if (window.registerGalleryTileHook) registerGalleryTileHook((tile, item) => {
    if (!Object.keys(SCOPES).length) return;
    const f = item.filename;
    tile.draggable = !!reorderer();
    tile.addEventListener("dragstart", e => {
      if (!reorderer()) return;
      dragSrc = f;
      try { e.dataTransfer.setData("text/plain", f); e.dataTransfer.effectAllowed = "move"; } catch (x) { /* old browsers */ }
    });
    tile.addEventListener("dragend", () => { dragSrc = ""; tile.classList.remove(...DROP); });
    tile.addEventListener("dragover", e => { if (dragSrc && dragSrc !== f) { e.preventDefault(); tile.classList.add(...DROP); } });
    tile.addEventListener("dragleave", () => tile.classList.remove(...DROP));
    tile.addEventListener("drop", async e => {
      tile.classList.remove(...DROP);
      const src = dragSrc, p = reorderer();
      dragSrc = "";
      if (!src || src === f || !p) return;
      e.preventDefault(); e.stopPropagation();
      const shown = typeof galleryFiles !== "undefined" && Array.isArray(galleryFiles) ? galleryFiles : [];
      const order = movedOrder(shown.map(x => x.filename), src, f);
      const d = await call(p.reorder, Object.assign(p.ctx(), { rel_paths: order }));
      if (!d.success) toast(T("module_ui.action_failed", { action: "", error: d.error || "" }));
      if (window.loadGallery) loadGallery();
      refreshStrips();
    });
  });

  document.addEventListener("cim:gallery-view", refreshViewStrips);
  document.addEventListener("cim:gallery-listed", refreshViewStrips);
  if (window.registerFileMetaHook) registerFileMetaHook(() => { refreshStrips(); refreshDrawers(); });
  document.addEventListener("cim:scope-changed", () => { refreshStrips(); refreshDrawers(); });

  /** @brief Register a mount point a panel can be drawn into. */
  function registerHost(id, fn) {
    HOSTS[id] = fn;
    for (const spec of (WAITING[id] || []).splice(0)) placeInHost(spec, spec.where);
  }

  /** @brief Load /api/module_ui and place every declared panel. */
  function init() {
    const ui = window.CIM_MODULE_UI;
    const go = u => {
      for (const spec of (u && u.panels) || []) {
        if (spec.web === false) continue;
        PANELS[spec.id] = spec;
        const w = spec.where || {};
        if (w.host) placeInHost(spec, w); else place(spec, w);
      }
    };
    if (ui && typeof ui === "object" && ui.panels) go(ui);
    else fetch("/api/module_ui").then(r => r.json()).then(go).catch(() => {});
  }

  window.CIMPanels = { open, registerHost, refreshStrips, setScope, scope: scopeValue, get: id => inst[id],
    _viewHtml: viewHtml, _condOk: condOk, _movedOrder: movedOrder };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();