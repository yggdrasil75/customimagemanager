// Declared panels (static/module_panels.js): a module's UI described in Python
// (host.add_panel, modules/ui_kit.py) - text, a status view, forms with actions - and
// drawn by the core in its place: a left tab, a controls tab, a Settings pane, a
// dialog or a host another script offers.
const { page, test, assert } = require("cim");

const F = (key, label, kind, extra) => Object.assign({ key, label, kind, default: null, help: null,
  placeholder: null, options: [], options_from: null, show: [], group: null }, extra || {});

const PANELS = [
  { id: "p", title: "Panel", place: "left:tools", where: { kind: "left", arg: "tools", host: null },
    feature: null, web: true, module_id: "t", order: 1, blocks: [
      { type: "text", id: "b0", text: "hello panel" },
      { type: "status", id: "st", url: "/api/t/view", poll: null },
      { type: "form", id: "f", title: null, fields_url: "/api/t/fields", depends: ["kind"], fields: [
        F("id", "", "hidden"),
        F("kind", "Kind", "select", { options: [["a", "A"], ["b", "B"]], default: "a" }),
        F("name", "Name", "text", { show: [["kind", ["b"]]] }),
        F("sizes", "Sizes", "checks", { options_from: "sizes" }),
      ], actions: [
        { id: "go", label: "Go", url: "/api/t/go", ask: { label: "Why?", field: "why" }, on_done: "clear" },
        { id: "stop", label: "Stop", url: "/api/t/stop" },
      ] },
    ] },
  { id: "d", title: "Dialog", place: "dialog", where: { kind: "dialog", arg: null, host: null }, feature: null,
    web: true, module_id: "t", order: 2, blocks: [{ type: "status", id: "s", url: "/api/t/dview", poll: null }] },
  { id: "h", title: "Hosted", place: "in:trainer|left:tools", where: { kind: "left", arg: "tools", host: "trainer" },
    feature: null, web: true, module_id: "t", order: 3, blocks: [{ type: "text", id: "x", text: "in a host" }] },
  { id: "desk", title: "Desktop only", place: "left", where: { kind: "left", arg: null, host: null }, feature: null,
    web: false, module_id: "t", order: 4, blocks: [{ type: "text", id: "y", text: "not here" }] },
];

function boot() {
  const b = page({ prompt: "because" });
  b.api.on("/api/module_ui", { buttons: [{ area: "header_tools", id: "dlg", label: "Dlg", url: null, needs: null,
    feature: null, variant: "ok", title: null, confirm: null, on_done: null, busy: null, options: [], web_call: null,
    opens: "d", module_id: "t" }], sections: [], left_tabs: [], controls_tabs: [], tile_badges: [], panels: PANELS });
  b.api.on("/api/t/view", { success: true, lines: ["line one"], options: { sizes: [["s", "Small"], ["m", "Medium"]] },
    items: [{ title: "item 1", badge: "ok", lines: ["sub"], progress: { done: 1, total: 4 },
      actions: [{ label: "Edit", fill: "f", values: { id: 7, kind: "b", name: "seven" } },
                { label: "Run", url: "/api/t/run", body: { id: 7 } }] }],
    disabled: ["stop"], forms: { f: { values: { sizes: ["m"] } } } });
  b.api.on("POST /api/t/fields", c => ({ success: true, fields: [F("extra", "Extra", "text")],
    values: { extra: "for " + c.body.values.kind } }));
  return b;
}
const panel = b => b.document.getElementById("panel_pane_p");

test("a left panel draws its blocks, its view, and fills its form from the view", async () => {
  const b = boot();
  await b.tick(60);
  const el = panel(b);
  assert.ok(el, "pane created");
  assert.ok(b.window._leftTabs.p, "left tab registered");
  assert.equal(b.window._leftTabs.p.group, "tools");
  b.window.CIMPanels.get("p").refresh();
  await b.tick(40);
  assert.match(el.textContent, /hello panel/);
  assert.match(el.textContent, /line one/);
  assert.match(el.textContent, /item 1/);
  // options_from + forms.values: the checks show the view's sizes, "m" ticked
  const checks = [...el.querySelectorAll('[data-k="sizes"]')];
  assert.deepEqual(checks.map(c => c.dataset.v), ["s", "m"]);
  assert.deepEqual(checks.filter(c => c.checked).map(c => c.dataset.v), ["m"]);
  // the view says Stop can't run now
  assert.equal(el.querySelector('[data-act="stop"]').disabled, true);
  // fields_url ran on the first render: the extra field and its value are there
  assert.equal(el.querySelector('[data-k="extra"]').value, "for a");
});

test("show conditions, depends, a fill row action and an action with ask", async () => {
  const b = boot();
  await b.tick(60);
  const p = b.window.CIMPanels.get("p");
  await p.refresh();
  await b.tick(20);
  const el = panel(b);
  assert.ok(el.querySelector('[data-row="name"]').classList.contains("hidden"), "name hidden while kind=a");
  // Edit: values go into the form (kind b shows name)
  [...el.querySelectorAll("[data-row-act]")].find(x => x.textContent === "Edit").click();
  await b.tick(20);
  assert.ok(!el.querySelector('[data-row="name"]').classList.contains("hidden"));
  assert.equal(el.querySelector('[data-k="name"]').value, "seven");
  // a changed depends key asks fields_url again
  const sel = el.querySelector('[data-k="kind"]');
  sel.value = "a"; sel.dispatchEvent(new b.window.Event("change"));
  await b.tick(20);
  assert.equal(b.api.last("/api/t/fields", "POST").body.changed, "kind");
  // Go asks "why" (window.prompt) and posts the form's shown values with it
  b.api.on("POST /api/t/go", { success: true, message: "went" });
  el.querySelector('[data-act="go"]').click();
  await b.tick(30);
  const body = b.api.last("/api/t/go", "POST").body;
  assert.equal(body.why, "because");
  assert.equal(body.id, 7);
  assert.equal(body.kind, "a");
  assert.ok(!("name" in body), "a hidden field is not posted");
  // a row action posts its body
  [...el.querySelectorAll("[data-row-act]")].find(x => x.textContent === "Run").click();
  await b.tick(20);
  assert.deepEqual(b.api.last("/api/t/run", "POST").body, { id: 7 });
});

test("a reply's prompt asks one more value and posts it where the prompt says", async () => {
  const b = boot();
  await b.tick(60);
  b.api.on("POST /api/t/go", { success: true, prompt: { label: "Code", field: "code", url: "/api/t/code", body: { id: 3 } } });
  b.api.on("POST /api/t/code", { success: true, message: "signed in" });
  panel(b).querySelector('[data-act="go"]').click();
  await b.tick(40);
  assert.deepEqual(b.api.last("/api/t/code", "POST").body, { id: 3, code: "because" });
});

test("a declared button opens a dialog panel; a hosted panel goes to its host; web=false is not drawn", async () => {
  const b = boot();
  let hosted = null;
  b.window.CIMPanels.registerHost("trainer", (spec, el) => { hosted = spec.id; return true; });
  await b.tick(60);
  const btn = b.document.getElementById("ui_btn_t_dlg");
  assert.ok(btn);
  // the button opens its dialog with what it needs (nothing here; the selection / file /
  // album otherwise, as the dialog's context)
  assert.match(btn.getAttribute("onclick"), /cimUiOpen\('ui_btn_t_dlg'\)/);
  b.api.on("/api/t/dview", { success: true, lines: ["in the dialog"] });
  b.window.cimUiOpen("ui_btn_t_dlg");
  await b.tick(30);
  assert.ok([...b.document.querySelectorAll("[data-panel]")].some(x => x.dataset.panel === "d" && /in the dialog/.test(x.textContent)));
  assert.equal(hosted, "h");
  assert.equal(b.document.getElementById("panel_pane_desk"), null);
  assert.equal(b.window._leftTabs.desk, undefined);
});

test("a view's image draws only a module route or a data: URL", async () => {
  const b = boot();
  b.api.on("/api/t/view", { success: true, image: { src: "data:image/png;base64,AAAA", alt: "QR" } });
  await b.tick(60);
  b.window.CIMPanels.get("p").refresh();
  await b.tick(40);
  const img = panel(b).querySelector("img");
  assert.ok(img, "image drawn");
  assert.equal(img.getAttribute("alt"), "QR");
  b.api.on("/api/t/view", { success: true, image: { src: "https://elsewhere/x.png" } });
  b.window.CIMPanels.get("p").refresh();
  await b.tick(40);
  assert.equal(panel(b).querySelector("img"), null, "a foreign URL is not loaded");
});

test("a form in columns: ungrouped fields and buttons in one row, groups flow in columns", async () => {
  const b = page({});
  const cols = { id: "c", title: "Cols", place: "left:tools", where: { kind: "left", arg: "tools", host: null },
    feature: null, web: true, module_id: "t", order: 1, blocks: [
      { type: "form", id: "k", title: null, fields_url: null, depends: [], columns: 2, fields: [
        F("name", "Name", "text"),
        F("p1", "Feature one", "select", { options: [["", "-"], ["read", "Read"]], group: "Library" }),
        F("p2", "Feature two", "select", { options: [["", "-"], ["read", "Read"]], group: "Library" }),
        F("p3", "Feature three", "select", { options: [["", "-"], ["read", "Read"]], group: "Admin" }),
      ], actions: [{ id: "make", label: "Create", url: "/api/t/make" }] }] };
  b.api.on("/api/module_ui", { buttons: [], sections: [], left_tabs: [], controls_tabs: [], tile_badges: [],
    panels: [cols] });
  await b.tick(60);
  const el = b.document.getElementById("panel_pane_c");
  const grid = el.querySelector("[style*='column-count:2']");
  assert.ok(grid, "the groups sit in a two-column flow");
  assert.deepEqual([...grid.querySelectorAll("[data-group]")].map(g => g.dataset.group), ["Library", "Admin"]);
  assert.equal(grid.querySelector("[data-group='Library']").querySelectorAll("select").length, 2);
  const head = el.querySelector("[data-act='make']").parentElement;
  assert.ok(head.querySelector("[data-k='name']"), "the name box and the Create button share the head row");
  assert.ok(!grid.contains(head));
});
