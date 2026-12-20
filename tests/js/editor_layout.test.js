// The editor pane's three parts: the top (the open file's shared fields: actions, tags,
// albums, quality, description) above the controls tabs, so every tab shows it; the
// Edit tab (edit tools, boxes, AI tooling); the status footer pinned under the tabs.
// The viewer keeps only display controls; Sync lives in Settings > Storage.
const { page, test, assert } = require("cim");
const b = page();
const $ = id => b.document.getElementById(id);
const before = (a, c) => !!(a.compareDocumentPosition(c) & b.window.Node.DOCUMENT_POSITION_FOLLOWING);

test("the top holds the shared fields and sits outside the tabs, above them", () => {
  const top = $("editor_panel"), tabs = $("controls_tabs"), bodies = $("controls_tab_bodies");
  assert.ok(top && tabs && bodies);
  assert.ok(!bodies.contains(top), "the top is no tab's pane");
  assert.ok(before(top, tabs) && before(tabs, bodies));
  for (const sel of ['[data-ext-area="editor_actions"]', '[data-ext-area="editor_fields"]', "#meta_desc",
                     '[data-ext-area="description_fields"]', "#flag_banner"])
    assert.ok(top.querySelector(sel), sel + " in the top");
});

test("the Edit tab holds the edit tools, the boxes and the actions", () => {
  const main = $("controls_pane_main");
  for (const sel of ['[data-ext-area="edit_tools"]', "#regions_list", "#region_editor", "#actions_section",
                     '[data-ext-area="ai_tools"]'])
    assert.ok(main.querySelector(sel), sel + " in the Edit tab");
  assert.ok(!$("editor_panel").querySelector("#regions_list"), "the boxes are not in the top");
  assert.equal(b.document.querySelector('[data-ext-area="ai_tooling_links"]'), null, "no trainer link area");
});

test("the status sits in a footer under the tabs, outside every pane", () => {
  const foot = $("editor_footer");
  assert.ok(foot && foot.contains($("status_text")));
  assert.ok(before($("controls_tab_bodies"), foot));
  assert.ok(!$("controls_tab_bodies").contains(foot));
});

test("switching to another controls tab keeps the top in view", () => {
  b.run(`registerControlsTab({id: "zz", label: "ZZ"})`);
  const pane = b.document.createElement("div");
  pane.id = "controls_pane_zz"; pane.className = "controls-tab-pane hidden";
  $("controls_tab_bodies").appendChild(pane);
  b.run(`setControlsTab("zz")`);
  assert.ok($("controls_pane_main").classList.contains("hidden"));
  assert.ok(!$("editor_panel").classList.contains("hidden"));
  b.run(`setControlsTab("main")`);
});

test("Confirm all is wired: its handler is on the page and confirms the open file's boxes", async () => {
  const btn = [...$("controls_pane_main").querySelectorAll("button")].find(x => /Confirm all/.test(x.textContent));
  assert.ok(btn && /confirmAllRegions\(\)/.test(btn.getAttribute("onclick")));
  assert.equal(b.val("typeof confirmAllRegions"), "function");
  b.run(`window.currentFile = "c.jxl"; currentRegions = [{cx: .5, cy: .5, w: .1, h: .1, confirmed: false}];
         confirmAllRegions()`);
  assert.equal(b.val("currentRegions[0].confirmed"), true);
});

test("opening and closing a file enables and greys out the top and the edit tools together", () => {
  b.run(`setEditorEnabled(true)`);
  for (const id of ["editor_panel", "editor_tools"]) assert.ok(!$(id).classList.contains("pointer-events-none"), id);
  b.run(`setEditorEnabled(false)`);
  for (const id of ["editor_panel", "editor_tools"]) assert.ok($(id).classList.contains("pointer-events-none"), id);
});

test("the viewer offers display controls only; its master toggle reads Overlays", () => {
  const label = $("toggle_regions").closest("label");
  assert.match(label.textContent, /Overlays/);
  assert.ok(!/Drag: add box/.test($("image_pane").textContent), "the box hint moved to the Edit tab");
  assert.match($("controls_pane_main").textContent, /Drag: add box/);
});

test("edit_tools registrations land in the Edit tab at the bar size", () => {
  b.run(`registerControlButton("edit_tools", {label: "Rot", id: "t_rot"})`);
  const btn = $("t_rot");
  assert.ok(btn && $("controls_pane_main").contains(btn));
  assert.ok(btn.classList.contains("cim-btn-sm"));
});

test("Sync is in Settings > Storage, not in the editor; its progress shows beside it", async () => {
  const btn = $("btn_reconcile");
  assert.ok(btn.closest('[data-settings-pane="storage"]'), "in the Storage pane");
  assert.ok(!$("controls_pane").contains(btn));
  assert.ok(btn.hasAttribute("data-gate-keep"), "an action: a read-only settings pane keeps it");
  b.api.on("POST /api/sync", { success: true });
  b.api.on("/api/sync/status", { running: false, mode: "quick", result: { purged: 1, pushed: 0, indexed: 2 } });
  b.run(`reconcileLibrary({shiftKey: false})`);
  await b.tick(600);
  assert.equal(b.api.last("/api/sync", "POST").body.mode, "quick");
  assert.match($("sync_status").innerText, /purged 1/);
});

test("with no file open the top shows a no-file line instead of stale fields", () => {
  b.run(`setEditorEnabled(false)`);
  assert.ok($("editor_panel").classList.contains("editor-idle"));
  assert.ok($("editor_panel").querySelector(".editor-idle-note"));
  b.run(`setEditorEnabled(true)`);
  assert.ok(!$("editor_panel").classList.contains("editor-idle"));
});

test("a media mode's own item (set without selectFile) loads into the top; a mode showing nothing leaves it empty", async () => {
  b.api.on("POST /api/metadata", c => c.body.action === "read"
    ? { success: true, metadata: { description: "desc of " + c.body.filename, regions: [], flag: null } }
    : { success: true });
  b.api.on("/api/is_animated/photo.jxl", { animated: false });
  b.run(`selectFile("photo.jxl")`);
  await b.tick(80);
  assert.equal($("meta_desc").value, "desc of photo.jxl");
  b.run(`syncEditorTop()`);                       // in the image viewer, selectFile's: nothing reloads
  await b.tick(30);
  assert.equal(b.api.find("/api/metadata", "POST").filter(c => c.body.action === "read").length, 1);
  // a mode takes the centre with nothing of its own open: the gallery file is not shown
  b.run(`registerMediaMode({id: "zmode", centreId: "nope"}); setMediaMode("zmode")`);
  await b.tick(20);
  assert.ok($("editor_panel").classList.contains("editor-idle"), "idle while the mode shows nothing");
  // the mode opens a track the way music.js does
  b.run(`window.currentFile = "music/a/b/01.mp3"; refreshSelectionUI()`);
  await b.tick(50);
  assert.ok(!$("editor_panel").classList.contains("editor-idle"));
  assert.equal($("meta_desc").value, "desc of music/a/b/01.mp3");
  assert.deepEqual(b.val("currentRegions"), [], "the track's own boxes, not the photo's");
  b.run(`setMediaMode("image")`);
});

test("a mode may set its file before it takes the centre; one that keeps the viewer's file keeps the top", async () => {
  const idle = () => $("editor_panel").classList.contains("editor-idle");
  b.run(`selectFile("photo.jxl")`);
  await b.tick(80);
  b.run(`registerMediaMode({id: "kmode", centreId: "nope", keepsFile: true}); setMediaMode("kmode")`);
  await b.tick(30);
  assert.ok(!idle() && $("meta_desc").value === "desc of photo.jxl");
  b.run(`setMediaMode("image"); $d = document.getElementById("meta_desc"); $d.value = "typed"; triggerAutosave();
         window.currentFile = "x/own.bin"; refreshSelectionUI(); setMediaMode("zmode")`);
  await b.tick(60);
  assert.ok(!idle());
  assert.equal($("meta_desc").value, "desc of x/own.bin");
  const w = b.api.find("/api/metadata", "POST").filter(c => c.body.action === "write");
  assert.deepEqual([w.at(-1).body.filename, w.at(-1).body.description], ["photo.jxl", "typed"], "the waiting edit went to its own file");
  b.run(`setMediaMode("image")`);
});
