// Declared module UI (static/module_ui.js): buttons, settings sections and tile
// badges a module describes in Python are drawn by the core and call the routes
// the host made for them.
const { page, test, assert } = require("cim");

const UI = {
  buttons: [
    { area: "ai_tools", id: "go", label: "Go", url: "/api/ui/t/button/go/run", needs: "file", feature: null,
      variant: "primary", title: "t", confirm: null, on_done: "apply", busy: "Going...", options: [], module_id: "t" },
    { area: "gallery_bulk", id: "exp", label: "Export", url: "/api/ui/t/button/exp/run", needs: "selection", feature: null,
      variant: "ok", title: null, confirm: null, on_done: null, busy: null,
      options: [{ value: "a", label: "A" }, { value: "b", label: "B" }], module_id: "t" },
  ],
  sections: [{ pane: "t", id: "s", title: "T", text: "hello", poll: null, order: 1, feature: null, mount: null,
    status_url: "/api/ui/t/section/s/status",
    actions: [{ id: "do", label: "Do", url: "/api/ui/t/section/s/action_do", variant: null, title: null, confirm: null }],
    module_id: "t" }],
  left_tabs: [], controls_tabs: [],
  tile_badges: [{ field: "fav", text: "FAV {value}", title: null, tone: "ok", feature: null, when: null, module_id: "t" }],
};

function boot() {
  const b = page({});
  b.api.on("/api/module_ui", UI);
  return b;
}

test("a declared file button posts the open file and applies the reply", async () => {
  const b = boot();
  await b.tick(30);
  const btn = b.document.getElementById("ui_btn_t_go");
  assert.ok(btn, "button injected into ai_tools");
  b.window.currentFile = "x.jxl";
  b.window.currentRegions = [];
  let applied = null;
  b.window.applyAiResult = d => { applied = d; };
  b.api.on("POST /api/ui/t/button/go/run", { success: true, regions: [{ cx: 0.5 }], message: "done" });
  b.window.cimUiRun("ui_btn_t_go", btn);          // what the button's onclick runs (jsdom runs no inline handlers)
  await b.tick(20);
  const call = b.api.last("/api/ui/t/button/go/run", "POST");
  assert.deepEqual(call.body, { filename: "x.jxl" });
  assert.deepEqual(applied.regions, [{ cx: 0.5 }]);
  assert.equal(btn.textContent, "Go");            // label restored after the run (jsdom has no innerText)
});

test("a selection button with options sends the pick and the selection", async () => {
  const b = boot();
  await b.tick(30);
  const btn = b.document.getElementById("ui_btn_t_exp");
  assert.ok(btn, "button injected into gallery_bulk");
  const sel = btn.parentElement.querySelector("select[data-ui-option]");
  assert.ok(sel && sel.options.length === 2);
  sel.value = "b";
  b.window.selectedFiles = new Set(["p.jxl", "q.jxl"]);
  b.api.on("POST /api/ui/t/button/exp/run", { success: true });
  b.window.cimUiRun("ui_btn_t_exp", btn);
  await b.tick(20);
  assert.deepEqual(b.api.last("/api/ui/t/button/exp/run", "POST").body, { filenames: ["p.jxl", "q.jxl"], option: "b" });
});

test("a declared section renders its status and runs its action", async () => {
  const b = boot();
  await b.tick(30);
  const pane = b.document.createElement("div");
  pane.id = "settings_pane_module_t";
  b.document.body.appendChild(pane);
  b.api.on("/api/ui/t/section/s/status", { success: true, rows: [{ label: "K", value: "V" }],
    list: [{ text: "warned", tone: "warn" }], table: { head: ["a"], rows: [["c1"]] }, log: [{ at: 1, text: "logged" }] });
  b.api.on("POST /api/ui/t/section/s/action_do", { success: true, message: "did it" });
  b.document.dispatchEvent(new b.window.CustomEvent("module-settings-tab", { detail: "t" }));
  await b.tick(20);
  for (const s of ["hello", "K", "V", "warned", "c1", "logged"]) assert.ok(pane.textContent.includes(s), s);
  pane.querySelector('[data-ui-action="do"]').click();
  await b.tick(20);
  assert.ok(b.api.last("/api/ui/t/section/s/action_do", "POST"));
  assert.match(pane.querySelector("[data-ui-msg]").textContent, /did it/);
});

test("a declared tile badge marks tiles whose row has the field", async () => {
  const b = boot();
  await b.tick(30);
  const tile = b.document.createElement("div");
  tile.className = "gallery-item";
  b.window.runGalleryTileHooks(tile, { filename: "x", fav: 3 });
  const badge = tile.querySelector(".cim-tile-badge");
  assert.ok(badge && badge.textContent === "FAV 3" && badge.classList.contains("cim-tile-badge-ok"));
  const plain = b.document.createElement("div");
  b.window.runGalleryTileHooks(plain, { filename: "y", fav: 0 });
  assert.equal(plain.querySelector(".cim-tile-badge"), null);
});

test("a section renders pre / link, fills an action's select from the view and keeps polling while live", async () => {
  const b = page({});
  b.api.on("/api/module_ui", { buttons: [], left_tabs: [], controls_tabs: [], tile_badges: [], panels: [],
    sections: [{ pane: "k", id: "s", title: null, text: null, poll: 1, order: 1, feature: null, mount: null,
      status_url: "/api/k/status",
      actions: [{ id: "dl", label: "Download", url: "/api/k/download", variant: null, title: null, confirm: null, options_from: "builds" }],
      module_id: "k" }] });
  await b.tick(30);
  const pane = b.document.createElement("div");
  pane.id = "settings_pane_module_k";
  b.document.body.appendChild(pane);
  b.api.on("/api/k/status", { success: true, view: { rows: [{ label: "S", value: "ok" }], pre: ["l1", "l2"],
    link: { url: "http://x/", label: "rel" }, live: true, builds: [{ value: "a", label: "A" }, { value: "b", label: "B" }] } });
  b.api.on("POST /api/k/download", { success: true, message: "started" });
  b.document.dispatchEvent(new b.window.CustomEvent("module-settings-tab", { detail: "k" }));
  await b.tick(20);
  assert.match(pane.querySelector("[data-ui-pre]").textContent, /l1\nl2/);
  assert.equal(pane.querySelector("a").getAttribute("href"), "http://x/");
  const sel = pane.querySelector('select[data-ui-for="dl"]');
  assert.equal(sel.options.length, 2);
  sel.value = "b";
  pane.querySelector('[data-ui-action="dl"]').click();
  await b.tick(20);
  assert.deepEqual(b.api.last("/api/k/download", "POST").body, { option: "b" });
});
const UI2 = {
  buttons: [
    { area: "header_tools", id: "open", label: "Open", url: null, needs: null, feature: null, variant: "ok",
      title: null, confirm: null, on_done: null, busy: null, options: [], web_call: "openThing()", module_id: "t" },
    { area: "editor_actions", id: "sim", label: "Similar", url: "/api/t/similar", needs: "file", feature: null,
      variant: "secondary", title: null, confirm: null, on_done: "show_files", busy: null, options: [],
      web_call: null, module_id: "t" },
  ],
  sections: [], left_tabs: [], controls_tabs: [], tile_badges: [],
};

function boot2() {
  const b = page({});
  b.api.on("/api/module_ui", UI2);
  return b;
}

test("a web_call button runs the module's own call and posts nothing", async () => {
  const b = boot2();
  await b.tick(30);
  const btn = b.document.getElementById("ui_btn_t_open");
  assert.ok(btn, "button injected into header_tools");
  assert.ok(btn.closest('[data-ext-area="header_tools"]'), "in the page header");
  assert.equal(btn.getAttribute("onclick"), "openThing()");
});

test("an on_done show_files button fills the gallery unless a module takes the reply", async () => {
  const b = boot2();
  await b.tick(30);
  const btn = b.document.getElementById("ui_btn_t_sim");
  b.window.currentFile = "x.jxl";
  let shown = null;
  b.window.renderGallery = files => { shown = files; };
  b.api.on("POST /api/t/similar", { success: true, kind: "image", files: [{ filename: "y.jxl" }], message: "1 similar" });
  b.window.cimUiRun("ui_btn_t_sim", btn);
  await b.tick(20);
  assert.deepEqual(b.api.last("/api/t/similar", "POST").body, { filename: "x.jxl" });
  assert.deepEqual(shown, [{ filename: "y.jxl" }]);
  // a module that shows this kind its own way cancels the event: the gallery is left alone
  shown = null;
  let taken = null;
  b.document.addEventListener("cim:show-files", ev => { taken = ev.detail.reply.files; ev.preventDefault(); });
  b.window.cimUiRun("ui_btn_t_sim", btn);
  await b.tick(20);
  assert.equal(shown, null);
  assert.deepEqual(taken, [{ filename: "y.jxl" }]);
});

test("kinds= buttons and options follow the open file's media kind", async () => {
  const b = page({});
  const btn = { url: "/x", needs: "file", feature: null, variant: null, title: null, confirm: null, on_done: null,
                busy: null, module_id: "t" };
  b.api.on("/api/module_ui", { ...UI, buttons: [
    { ...btn, area: "edit_tools", id: "crop", label: "Crop", options: [], kinds: ["image"] },
    { ...btn, area: "edit_tools", id: "track", label: "Track", options: [], kinds: ["video"], when: "is_split" },
    { ...btn, area: "editor_actions", id: "exp", label: "Export", options: [
      { value: "jpg", label: "jpg", kinds: ["image"] }, { value: "original", label: "original" },
      { value: "mp4", label: "mp4", kinds: ["video"] }] }] });
  await b.tick(30);
  const open = meta => b.window.runFileMetaHooks(meta, "x");
  const shown = id => b.document.getElementById("ui_btn_t_" + id).style.display !== "none";
  const sel = b.document.querySelector('select[data-ui-option-of="ui_btn_t_exp"]');
  const opts = () => [...sel.options].map(o => o.value);
  open({ media_kind: "image" });
  assert.deepEqual([shown("crop"), shown("track"), opts(), sel.value], [true, false, ["jpg", "original"], "jpg"]);
  open({ media_kind: "video", is_split: true });
  assert.deepEqual([shown("crop"), shown("track"), opts(), sel.value], [false, true, ["original", "mp4"], "original"]);
  sel.value = "mp4";
  open({ media_kind: "video" });
  assert.deepEqual([shown("track"), sel.value], [false, "mp4"]);        // a pick stays for the next video
  open({ media_kind: "book" });
  assert.deepEqual([shown("crop"), opts()], [false, ["original"]]);
});
