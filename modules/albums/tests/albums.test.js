// The albums module on the web page: no script of its own. Its declared panels (the
// real /api/module_ui) are drawn by the core's kit renderer (static/module_panels.js):
// the Albums tab, the open album's banner (the gallery's listing scope), the editor's
// strip and the bulk bar's Album button with its dialog.
const { page, test, assert, skipUnless } = require("cim");
const skip = skipUnless("albums");
const V = (pid, bid) => `/api/ui/albums/panel/${pid}/${bid}/view`;

const LIST = { success: true, items: [
  { title: "Trip", badge: null, image: "/api/thumb/a.jpg", lines: ["by the sea", { text: "2 files", tone: "muted" }],
    actions: [{ label: "Open", scope: { album: "Trip" }, variant: "primary" },
              { label: "Delete", url: "/api/albums/delete", body: { name: "Trip" }, variant: "danger" }] }],
  forms: { new: { hidden: false } } };
const BAR = { success: true, lines: ["Album: Trip", "by the sea"], reorder: "/api/albums/order", actions: [
  { label: "Remove selected", url: "/api/albums/remove", body: { album: "Trip" }, needs: "selection", variant: "danger" }] };

function boot() {
  const b = page({});
  b.api.on(V("albums", "list"), LIST);
  b.api.on(V("album_bar", "bar"), BAR);
  b.api.on("/api/list", c => ({ success: true, total: 2, page: 0, page_size: 200,
    files: c.query.album ? [{ filename: "a.jpg" }, { filename: "b.jpg" }] : [] }));
  b.api.on("POST /api/albums/remove", { success: true, removed: 1, relist: true });
  b.api.on("POST /api/albums/order", { success: true, moved: 2, sort: "manual", relist: true });
  return b;
}
const bar = b => b.document.querySelector('[data-scope-bar="album"]');

test("the Albums tab is the declared panel; Open scopes the gallery and shows the banner", { skip }, async () => {
  const b = boot();
  await b.tick(60);
  assert.deepEqual(b.errors, []);
  assert.ok(b.window._leftTabs.albums, "the panel's left tab");
  await b.window.CIMPanels.get("albums").refresh();
  const pane = b.document.getElementById("panel_pane_albums");
  assert.match(pane.textContent, /Trip/);
  assert.match(pane.textContent, /by the sea/);
  assert.ok(pane.querySelector('[data-k="q"]') && pane.querySelector('[data-k="name"]'), "filter and create forms");
  assert.ok(bar(b).classList.contains("hidden"), "no banner before an album is open");
  [...pane.querySelectorAll("[data-row-act]")].find(x => x.textContent === "Open").click();
  await b.tick(40);
  assert.equal(b.run(`CIMPanels.scope("album")`), "Trip");
  assert.ok(!bar(b).classList.contains("hidden"));
  assert.equal(b.api.last("/api/list").query.album, "Trip");
  assert.equal(b.api.last(V("album_bar", "bar")).query.album, "Trip");
  assert.match(bar(b).textContent, /Album: Trip/);
  assert.ok(bar(b).querySelector('[data-ext-area="album_tools"]'), "other modules' album buttons have their area");
  bar(b).querySelector("[data-scope-close]").click();
  await b.tick(20);
  assert.equal(b.run(`CIMPanels.scope("album")`), "");
  assert.ok(bar(b).classList.contains("hidden"));
  assert.equal(b.api.last("/api/list").query.album, undefined);
});

test("the banner's buttons post the selection; its reorder view drags tiles", { skip }, async () => {
  const b = boot();
  await b.tick(60);
  b.run(`CIMPanels.setScope("album", "Trip")`);
  await b.tick(60);
  b.run(`selectedFiles.add("a.jpg")`);
  [...bar(b).querySelectorAll("[data-row-act]")].find(x => x.textContent === "Remove selected").click();
  await b.tick(20);
  assert.deepEqual(b.api.last("/api/albums/remove", "POST").body, { album: "Trip", filenames: ["a.jpg"] });
  await b.tick(120);
  const tiles = [...b.document.querySelectorAll(".gallery-item[data-filename]")];
  assert.deepEqual(tiles.map(t => t.dataset.filename), ["a.jpg", "b.jpg"]);
  assert.ok(tiles.every(t => t.draggable), "the album may be reordered");
  const ev = type => new b.window.Event(type, { bubbles: true, cancelable: true });
  tiles[0].dispatchEvent(ev("dragstart"));
  tiles[1].dispatchEvent(ev("dragover"));
  tiles[1].dispatchEvent(ev("drop"));
  await b.tick(20);
  const call = b.api.last("/api/albums/order", "POST");
  assert.deepEqual(call.body.rel_paths, ["b.jpg", "a.jpg"]);
  assert.equal(call.body.album, "Trip");
  assert.deepEqual(b.val(`CIMPanels._movedOrder(["a", "b", "c", "d"], "d", "b")`), ["a", "d", "b", "c"]);
});

test("the bulk bar's Album button opens the Add dialog for the selection", { skip }, async () => {
  const b = boot();
  b.api.on(V("album_add", "info"), { success: true, lines: ["Add 1 file to an album"],
    options: { albums: [["", "-"], ["Trip", "Trip"]] } });
  await b.tick(60);
  b.run(`selectedFiles.add("a.jpg")`);
  const btn = [...b.document.querySelectorAll('[data-ext-area="bulk_primary"] button')].find(x => x.textContent.includes("Album"));
  assert.ok(btn, "declared button in bulk_primary");
  b.run(`cimUiOpen(${JSON.stringify(btn.id)})`);         // its onclick (jsdom runs no inline handlers)
  await b.tick(40);
  const q = b.api.last(V("album_add", "info")).query;
  assert.deepEqual(JSON.parse(q.filenames), ["a.jpg"]);
  const dlg = [...b.document.querySelectorAll("h2")].find(h => h.textContent === "Add to album");
  assert.ok(dlg, "the dialog");
  const box = dlg.closest(".fixed");
  assert.deepEqual([...box.querySelectorAll('[data-k="album"] option')].map(o => o.value), ["", "Trip"]);
});

test("the editor's strip shows the open file's albums", { skip }, async () => {
  const b = boot();
  b.api.on(V("album_file", "chips"), c => ({ success: true, lines: ["Albums (1)"],
    actions: [{ label: "Trip", scope: { album: "Trip" } }], hidden: !c.query.filename }));
  await b.tick(60);
  const strip = b.document.querySelector('[data-ext-area="editor_fields"] [data-panel-strip="album_file"]');
  assert.ok(strip, "the strip in editor_fields");
  b.run(`window.currentFile = "a.jpg"; runFileMetaHooks({}, "a.jpg")`);
  await b.tick(40);
  assert.equal(b.api.last(V("album_file", "chips")).query.filename, "a.jpg");
  assert.match(strip.textContent, /Albums \(1\)/);
  [...strip.querySelectorAll("[data-row-act]")].find(x => x.textContent === "Trip").click();
  await b.tick(20);
  assert.equal(b.run(`CIMPanels.scope("album")`), "Trip");
});
