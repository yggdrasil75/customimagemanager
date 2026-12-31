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

test("tabs keep the open tab across refreshes; sections collapse; a form shows a result; a filter field re-reads", async () => {
  const b = page({});
  const spec = { id: "k", title: "K", place: "left:tools", where: { kind: "left", arg: "tools", host: null },
    feature: null, web: true, module_id: "t", order: 1, columns: 2, blocks: [
      { type: "status", id: "v", url: "/api/t/kview", poll: null },
      { type: "form", id: "f", title: null, fields_url: null, depends: [], fields: [
        F("who", "Who", "select", { options: [["", "all"], ["7", "seven"]], context: true })],
        actions: [{ id: "make", label: "Make", url: "/api/t/make" }] }] };
  b.api.on("/api/module_ui", { buttons: [], sections: [], left_tabs: [], controls_tabs: [], tile_badges: [], panels: [spec] });
  b.api.on("/api/t/kview", { success: true, tabs: [{ id: "a", label: "A", view: { lines: ["in a"] } },
                                                  { id: "b", label: "B", view: { lines: ["in b"] } }],
    sections: [{ title: "Zoo", open: false, view: { lines: ["zoo line"] } }] });
  b.api.on("POST /api/t/make", { success: true, form: { id: "f", result: { state: "Copy it now", pre: "cim_secret" } } });
  await b.tick(60);
  const el = b.document.getElementById("panel_pane_k");
  assert.ok(el.querySelector(".md\\:grid-cols-2"), "two columns");
  b.window.CIMPanels.get("k").refresh();
  await b.tick(30);
  el.querySelector('[data-vtab="b"]').click();
  b.window.CIMPanels.get("k").refresh();
  await b.tick(30);
  assert.ok(el.querySelector('[data-vtab-body="a"]').classList.contains("hidden"), "tab b stayed open");
  assert.ok(!el.querySelector('[data-vtab-body="b"]').classList.contains("hidden"));
  assert.equal(el.querySelector("details summary").textContent.trim(), "Zoo");
  el.querySelector('[data-act="make"]').click();
  await b.tick(30);
  assert.match(el.querySelector("[data-result]").textContent, /cim_secret/);
  const sel = el.querySelector('[data-k="who"]');
  sel.value = "7"; sel.dispatchEvent(new b.window.Event("change"));
  await b.tick(30);
  assert.equal(b.api.last("/api/t/kview").query.who, "7", "the filter reached the view");
});

test("a drawer sits beside the page, switches with another opener and closes with the same", async () => {
  const b = page({});
  const spec = { id: "dr", title: "Activity", place: "drawer", where: { kind: "drawer", arg: null, host: null },
    feature: null, web: true, module_id: "t", order: 1, blocks: [{ type: "status", id: "s", url: "/api/t/dr", poll: null }] };
  b.api.on("/api/module_ui", { buttons: [], sections: [], left_tabs: [], controls_tabs: [], tile_badges: [], panels: [spec] });
  b.api.on("/api/t/dr", { success: true, lines: ["hi"] });
  await b.tick(40);
  b.window.CIMPanels.open("dr", { scope: "album" });
  await b.tick(20);
  const aside = b.document.querySelector('[data-drawer="dr"]');
  assert.ok(aside && aside.tagName === "ASIDE" && !aside.classList.contains("inset-0"), "a side panel, no overlay");
  assert.equal(b.api.last("/api/t/dr").query.scope, "album");
  b.window.CIMPanels.open("dr", { scope: "file" });
  await b.tick(20);
  assert.equal(b.api.last("/api/t/dr").query.scope, "file");
  assert.equal(b.document.querySelectorAll("[data-drawer]").length, 1);
  b.window.CIMPanels.open("dr", { scope: "file" });
  assert.equal(b.document.querySelectorAll("[data-drawer]").length, 0, "the same opener closes it");
});

test("a gallery view's strip (place view:<id>) shows above the grid only in that view", async () => {
  const b = page({});
  const spec = { id: "arc_strip", title: "A", place: "view:archive", where: { kind: "view", arg: "archive", host: null },
    feature: null, web: true, module_id: "t", order: 1, blocks: [{ type: "status", id: "s", url: "/api/t/strip", poll: null }] };
  b.api.on("/api/module_ui", { buttons: [], sections: [], left_tabs: [], controls_tabs: [], tile_badges: [], panels: [spec],
    gallery_views: [{ id: "archive", label: "Archive", url: "/api/ui/t/view/archive/list", module_id: "t" }] });
  b.api.on("/api/ui/t/view/archive/list", { success: true, total: 0, page: 0, page_size: 200, files: [] });
  b.api.on("/api/list", { success: true, files: [], total: 0, page: 0, page_size: 200 });
  b.api.on("/api/t/strip", { success: true, lines: ["3 archived"], actions: [{ label: "Pack now", url: "/api/t/pack" }] });
  b.api.on("POST /api/t/pack", { success: true, message: "packing" });
  await b.tick(60);
  const strip = b.document.querySelector('[data-view-strip="archive"]');
  assert.ok(strip, "the strip sits above the grid");
  assert.ok(strip.classList.contains("hidden"), "hidden in the plain gallery");
  b.run(`currentSearch = "cats"; setGalleryView("archive")`);
  await b.tick(40);
  assert.ok(!strip.classList.contains("hidden"));
  assert.equal(b.api.last("/api/t/strip").query.q, "cats", "the strip gets the listing's scope");
  assert.match(strip.textContent, /3 archived/);
  const before = b.api.find("/api/ui/t/view/archive/list").length;
  strip.querySelector("[data-row-act]").click();
  await b.tick(40);
  assert.ok(b.api.find("/api/ui/t/view/archive/list").length > before, "the grid listed again");
  b.run(`setGalleryView("grid")`);
  await b.tick(20);
  assert.ok(strip.classList.contains("hidden"));
});

test("a listing scope's banner (place scope:<arg>): a row action sets the scope, the banner shows over the grid", async () => {
  const b = page({});
  const strip = (id, place, url) => ({ id, title: "S", place, where: { kind: place.split(":")[0], arg: place.split(":")[1], host: null },
    feature: null, web: true, module_id: "t", order: 1, blocks: [{ type: "status", id: "s", url, poll: null }] });
  b.api.on("/api/module_ui", { buttons: [], sections: [], left_tabs: [], controls_tabs: [], tile_badges: [], panels: [
    strip("sc_bar", "scope:coll", "/api/t/bar"), strip("sc_pick", "area:editor_fields", "/api/t/pick")] });
  b.api.on("/api/t/pick", { success: true, actions: [{ label: "Go", scope: { coll: "C1" } }] });
  b.api.on("/api/t/bar", c => ({ success: true, lines: ["in " + c.query.coll],
    actions: [{ label: "Drop", url: "/api/t/drop", needs: "selection" }] }));
  b.api.on("POST /api/t/drop", { success: true, relist: true });
  await b.tick(60);
  const bar = b.document.querySelector('[data-scope-bar="coll"]');
  assert.ok(bar && bar.classList.contains("hidden"));
  assert.ok(bar.querySelector('[data-ext-area="coll_tools"]'), "the scope's button area");
  b.run(`window.currentFile = "x.jpg"; runFileMetaHooks({}, "x.jpg")`);
  await b.tick(30);
  [...b.document.querySelectorAll('[data-panel-strip="sc_pick"] [data-row-act]')].find(x => x.textContent === "Go").click();
  await b.tick(40);
  assert.equal(b.run(`CIMPanels.scope("coll")`), "C1");
  assert.ok(!bar.classList.contains("hidden"));
  assert.equal(b.api.last("/api/list").query.coll, "C1", "the listing carries the scope");
  assert.match(bar.textContent, /in C1/);
  const lists = b.api.find("/api/list").length;
  bar.querySelector("[data-row-act]").click();                   // nothing selected: refused
  await b.tick(10);
  assert.equal(b.api.find("/api/t/drop").length, 0);
  b.run(`selectedFiles.add("x.jpg")`);
  bar.querySelector("[data-row-act]").click();
  await b.tick(40);
  assert.deepEqual(b.api.last("/api/t/drop", "POST").body, { coll: "C1", filenames: ["x.jpg"] });
  assert.ok(b.api.find("/api/list").length > lists, "relist: the grid listed again");
  bar.querySelector("[data-scope-close]").click();
  await b.tick(20);
  assert.equal(b.run(`CIMPanels.scope("coll")`), "");
  assert.ok(bar.classList.contains("hidden"));
});

test("an editor strip opens a dialog for the open file: pickers, read-only fields, save, one tile redrawn", async () => {
  // what the metadata module's Date taken and EXIF tabs rest on, with a synthetic module
  const b = page({});
  const strip = { id: "dt_row", title: "When", place: "area:description_fields",
    where: { kind: "area", arg: "description_fields", host: null }, feature: null, web: true, module_id: "t", order: 1,
    blocks: [{ type: "status", id: "row", url: "/api/t/row", poll: null }] };
  const dlg = { id: "dt", title: "When", place: "dialog", where: { kind: "dialog", arg: null, host: null }, feature: null,
    web: true, module_id: "t", order: 2, blocks: [
      { type: "status", id: "now", url: "/api/t/now", poll: null },
      { type: "form", id: "edit", title: null, fields_url: null, depends: [], fields: [
        F("date", "Date", "date"), F("time", "Time", "time"), F("at", "At", "datetime"),
        F("make", "Make", "text", { editable: false }),
        F("mode", "Mode", "select", { options: [["a", "Keep"], ["b", "Move"]], editable: false })],
        actions: [{ id: "save", label: "Save", url: "/api/t/dsave", on_done: "close" }] }] };
  b.api.on("/api/module_ui", { buttons: [], sections: [], left_tabs: [], controls_tabs: [], panels: [strip, dlg],
    tile_badges: [{ field: "when_badge", text: "{value}", title: null, tone: "warn", feature: null, when: null, module_id: "t" }] });
  b.api.on("/api/list", { success: true, files: [], total: 0, page: 0, page_size: 200 });
  b.api.on("/api/t/row", c => ({ success: true, hidden: !c.query.filename, lines: ["When: 2019-07-04"],
    actions: [{ label: "Edit", open: "dt" }] }));
  b.api.on("/api/t/now", { success: true, lines: ["now"], forms: { edit: { values: {
    date: "2019-07-04", time: "15:30:00", at: "2019-07-04T15:30:00", make: "Canon", mode: "b" } } } });
  b.api.on("POST /api/t/dsave", { success: true, message: "saved", tiles: { "x.jpg": { when_badge: "2019" } } });
  await b.tick(60);
  b.run(`renderGallery([{filename:"x.jpg",kind:"image",width:10,height:10,when_badge:"2018"}])`);
  const row = b.document.querySelector('[data-ext-area="description_fields"] [data-panel-strip="dt_row"]');
  assert.ok(row, "the strip in its area");
  b.run(`window.currentFile = "x.jpg"; runFileMetaHooks({}, "x.jpg")`);
  await b.tick(40);
  assert.equal(b.api.last("/api/t/row").query.filename, "x.jpg", "a strip sends the open file");
  [...row.querySelectorAll("[data-row-act]")].find(x => x.textContent === "Edit").click();
  await b.tick(40);
  const date = b.document.querySelector('input[data-k="date"]');
  const box = date.closest(".fixed");
  assert.equal(date.type, "date", "the browser's date picker");
  assert.equal(box.querySelector('input[data-k="time"]').type, "time");
  assert.equal(box.querySelector('input[data-k="time"]').step, "1", "seconds too");
  assert.equal(box.querySelector('input[data-k="at"]').type, "datetime-local");
  assert.equal(date.value, "2019-07-04");
  assert.equal(box.querySelector('[data-ro="make"]').textContent, "Canon", "editable=false: shown, no input");
  assert.equal(box.querySelector('[data-ro="mode"]').textContent, "Move", "a read-only option shows its label");
  assert.equal(box.querySelector('[data-k="make"]'), null);
  date.value = "2020-01-02"; date.dispatchEvent(new b.window.Event("change"));
  [...box.querySelectorAll("[data-act]")].find(x => x.dataset.act === "save").click();
  await b.tick(40);
  const sent = b.api.last("/api/t/dsave", "POST").body;
  assert.equal(sent.date, "2020-01-02");
  assert.equal(sent.filename, "x.jpg", "the dialog an editor strip opened posts the open file");
  assert.ok(!("make" in sent) && !("mode" in sent), "read-only fields are not posted");
  const badge = b.document.getElementById("t_x_jpg").querySelector(".cim-tile-badge");
  assert.equal(badge.textContent, "2019", "reply tiles: that tile drawn again");
});

test("a form that follows the open file posts nothing until that file's values are in", async () => {
  const b = page();
  const spec = { id: "ed", title: "Ed", place: "controls", where: { kind: "controls", arg: null, host: null }, feature: null,
    web: true, module_id: "t", order: 1, blocks: [
      { type: "status", id: "read", url: "/api/t/read", poll: null },
      { type: "form", id: "edit", title: null, fields: [F("artist", "Artist", "text")],
        actions: [{ id: "save", label: "Save", url: "/api/t/save" }] }] };
  b.api.on("/api/module_ui", { buttons: [], sections: [], left_tabs: [], controls_tabs: [], tile_badges: [], panels: [spec] });
  b.api.on("POST /api/t/save", { success: true });
  const real = b.window.fetch, delay = { "a.jpg": 5, "b.jpg": 60 };
  b.window.fetch = async (url, init) => {
    const fn = (String(url).match(/^\/api\/t\/read\?.*filename=([^&]+)/) || [])[1];
    if (!fn) return real(url, init);
    await b.tick(delay[fn]);
    return { ok: true, status: 200, headers: { get: () => "application/json" },
      json: async () => ({ success: true, forms: { edit: { values: { artist: "artist of " + fn } } } }) };
  };
  await b.tick(60);
  const p = b.window.CIMPanels.get("ed");
  const save = () => p.runAction(spec.blocks[1].actions[0], p.forms.edit, null);
  const sent = () => b.api.find("/api/t/save", "POST").map(c => [c.body.filename, c.body.artist]);
  p.filename = "a.jpg"; p.refresh(); await b.tick(30);
  p.filename = "b.jpg"; p.refresh();
  await save();
  assert.deepEqual(sent(), []);
  await b.tick(90);
  await save(); await b.tick(20);
  assert.deepEqual(sent(), [["b.jpg", "artist of b.jpg"]]);

  delay["a.jpg"] = 80; delay["b.jpg"] = 5;
  p.filename = "a.jpg"; p.refresh();
  p.filename = "b.jpg"; p.refresh();
  await b.tick(120);
  await save(); await b.tick(20);
  assert.deepEqual(sent().at(-1), ["b.jpg", "artist of b.jpg"], "a late view of the last file is not shown");
});

test("a tab with kinds shows for the files, and in the media modes, of those kinds", async () => {
  const b = page();
  const tab = (id, kinds) => ({ id, title: id, place: "controls", where: { kind: "controls", arg: null, host: null },
    feature: null, web: true, module_id: "t", order: 1, kinds, blocks: [{ type: "text", id: "x", text: id }] });
  b.api.on("/api/module_ui", { buttons: [], sections: [], left_tabs: [], controls_tabs: [], tile_badges: [],
    panels: [tab("lens", ["image"]), tab("both", ["image", "video"]), tab("notes", [])] });
  await b.tick(60);
  const shown = () => ["lens", "both", "notes"].filter(id =>
    !b.document.querySelector(`.controls-tab[data-tab="${id}"]`).classList.contains("hidden")).join();
  const open = kind => b.run(`window.currentFile = "f"; runFileMetaHooks({ media_kind: "${kind}" }, "f")`);
  assert.equal(shown(), "lens,both,notes");
  b.run(`setControlsTab("lens")`);
  open("video");
  assert.equal(shown(), "both,notes");
  assert.equal(b.run("activeControlsTab()"), "main", "the tab left behind is not the active one");
  open("image");
  assert.equal(shown(), "lens,both,notes");
  b.run(`registerMediaMode({ id: "m1", centreId: "nope" }); registerMediaMode({ id: "m2", centreId: "nope", kinds: () => ["image"] })`);
  b.run(`setMediaMode("m1")`);
  assert.equal(shown(), "notes");
  b.run(`setMediaMode("m2")`);
  assert.equal(shown(), "lens,both,notes");
  b.run(`setMediaMode("m1"); setMediaMode("image")`);
  assert.equal(shown(), "lens,both,notes");
});

test("a text field's offered values follow another field", async () => {
  const b = page();
  b.api.on("/api/module_ui", { buttons: [], sections: [], left_tabs: [], controls_tabs: [], tile_badges: [], panels: [
    { id: "sg", title: "S", place: "left", where: { kind: "left", arg: null, host: null }, feature: null, web: true,
      module_id: "t", order: 1, blocks: [{ type: "form", id: "f", title: null, fields_url: null, depends: [], actions: [], fields: [
        F("media", "Media", "select", { options: [["", "Any"], ["book", "Books"]], default: "book" }),
        F("ext", "Type", "text", { suggest: { by: "media", lists: { "": ["mp4", "epub"], book: ["epub"] } } }),
        F("who", "Who", "text", { suggest: { url: "/api/t/people", list: "people", value: "name" } })] }] }] });
  b.api.on("/api/t/people", { success: true, people: [{ name: "Ann" }] });
  await b.tick(60);
  b.window.setPane("sg");
  await b.tick(40);
  const offered = async key => {
    const inp = b.document.querySelector(`[data-k="${key}"]`);
    inp.dispatchEvent(new b.window.Event("focus"));
    await b.tick(5);
    return [...b.document.getElementById(inp.getAttribute("list")).options].map(o => o.value);
  };
  assert.deepEqual(await offered("ext"), ["epub"]);
  assert.deepEqual(await offered("who"), ["Ann"]);
});

test("a form's side group is folded until its button opens it", async () => {
  const b = page();
  b.api.on("/api/module_ui", { buttons: [], sections: [], left_tabs: [], controls_tabs: [], tile_badges: [], panels: [
    { id: "sd", title: "S", place: "left", where: { kind: "left", arg: null, host: null }, feature: null, web: true,
      module_id: "t", order: 1, blocks: [{ type: "form", id: "f", title: null, fields_url: null, depends: [], actions: [],
        side: "More", fields: [F("a", "A", "text"), F("b", "B", "text", { group: "More" })] }] }] });
  await b.tick(60);
  b.window.setPane("sd");
  await b.tick(40);
  const hidden = key => b.document.querySelector(`[data-row="${key}"]`).classList.contains("hidden");
  assert.ok(!hidden("a") && hidden("b"));
  b.document.querySelector("[data-side]").click();
  assert.ok(!hidden("b"));
});

test("a refreshed view leaves each tab's list and each log where it was scrolled to", async () => {
  const b = page({});
  const spec = { id: "sc", title: "S", place: "left:tools", where: { kind: "left", arg: "tools", host: null },
    feature: null, web: true, module_id: "t", order: 1, columns: 1, blocks: [{ type: "status", id: "v", url: "/api/t/sview", poll: null }] };
  b.api.on("/api/module_ui", { buttons: [], sections: [], left_tabs: [], controls_tabs: [], tile_badges: [], panels: [spec] });
  b.api.on("/api/t/sview", { success: true, pre: "log", sections: [{ title: "Zoo", open: true, view: { lines: ["z"] } }],
    tabs: [{ id: "a", label: "A", view: { lines: ["in a"] } }, { id: "b", label: "B", view: { lines: ["in b"] } }] });
  await b.tick(60);
  const el = b.document.getElementById("panel_pane_sc"), refresh = async () => { b.window.CIMPanels.get("sc").refresh(); await b.tick(30); };
  await refresh();
  const box = () => el.querySelector("[data-vtab-box]"), first = box();
  box().scrollTop = 300;
  el.querySelector("pre").scrollTop = 40;
  el.querySelector('[data-keep="s:Zoo"]').scrollTop = 20;
  await refresh();
  assert.notEqual(box(), first, "the view was drawn again");
  assert.deepEqual([box().scrollTop, el.querySelector("pre").scrollTop, el.querySelector('[data-keep="s:Zoo"]').scrollTop], [300, 40, 20]);
  el.querySelector('[data-vtab="b"]').click();
  assert.equal(box().scrollTop, 0, "another tab starts at its own top");
  await refresh();
  el.querySelector('[data-vtab="a"]').click();
  assert.equal(box().scrollTop, 300);
});