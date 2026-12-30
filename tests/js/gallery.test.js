const { page, test, assert } = require("cim");
const b = page();
const $ = id => b.document.getElementById(id);

test("renderGallery builds one tile per file, books/comics excluded from selection set", () => {
  b.run(`renderGallery([
    {filename:"a.jxl",kind:"image",width:10,height:10,tags:[],description:""},
    {filename:"b.jxl",kind:"image",width:10,height:10,tags:["general:x"],description:""},
    {kind:"comic",folder:"c",title:"C",page_count:3,cover:"",width:1,height:2},
    {kind:"book",rel_path:"b.epub",has_cover:false,book_kind:"book",title:"B",tags:[],fmt:"epub"}])`);
  const tiles = $("gallery_grid").querySelectorAll(".gallery-item");
  assert.equal(tiles.length, 4);
  assert.equal(b.val("galleryFiles").length, 2);
  assert.equal(tiles[2].dataset.kind, "comic");
  assert.equal(tiles[3].dataset.kind, "book");
});

test("changePage re-queries with the new page", async () => {
  b.api.on("/api/list", { success: true, files: [], total: 1000, page: 0, page_size: 200 });
  b.run(`currentPage=0; totalFiles=1000; changePage(1);`);
  await b.tick(10);
  assert.equal(b.api.last("/api/list").query.page, "1");
  assert.equal(b.run("currentPage"), 1);
});

test("search failure shows a toast and clears the grid", async () => {
  b.api.on("/api/list", { success: false, error: "no embeddings", files: [], total: 0 });
  b.run(`currentSearch="sem:cat"; loadGallery();`);
  await b.tick(10);
  assert.equal($("gallery_grid").children.length, 0);
  assert.equal(b.run("totalFiles"), 0);
  b.api.on("/api/list", { success: true, files: [], total: 0, page: 0, page_size: 200 });
});

test("_stripDateTokens drops date:* tokens only", () => {
  assert.deepEqual([...b.val(`_stripDateTokens("cat date:2024 is:tagged modified:>2023")`)], ["cat", "is:tagged"]);
});

test("selectFile reads metadata and populates regions/description (no core tags)", async () => {
  b.api.on("POST /api/metadata", c => c.body.action === "read"
    ? { success: true, metadata: { description: "hello", regions: [{ class_name: "person", region_type: "person", region_name: "", cx: .5, cy: .5, w: .4, h: .8, confirmed: false, region_tags: [] }], albums: [] } }
    : { success: true });
  b.run(`selectFile("pic.jxl")`);
  await b.tick(30);
  assert.equal(b.run("window.currentFile"), "pic.jxl");
  assert.equal(b.run(`typeof currentTags`), "undefined");
  assert.equal(b.run(`typeof setTags`), "undefined");
  assert.equal(b.val("currentRegions").length, 1);
  assert.equal($("meta_desc").value, "hello");
  assert.equal(b.api.last("/api/metadata", "POST").body.filename, "pic.jxl");
});

test("selectAllMatching pulls the whole result set into the selection", async () => {
  b.api.on("/api/list_all", { success: true, filenames: ["x1.jxl", "x2.jxl", "x3.jxl"] });
  b.run(`selectedFiles.clear(); currentSearch="tag:cat"; currentFolder=""; totalFiles=3; selectAllMatching();`);
  await b.tick(10);
  assert.equal(b.api.last("/api/list_all").query.q, "tag:cat");
  assert.equal(b.run("selectedFiles.size"), 3);
  assert.equal($("btn_select_all").classList.contains("hidden"), true);
  b.run(`selectedFiles.clear(); refreshSelectionUI();`);
  assert.equal($("btn_select_all").classList.contains("hidden"), false);
});

test("a button that asks for it sends a long selection in parts; any other sends it whole", async () => {
  b.api.on("POST /api/actions/run", c => ({ success: true, done: c.body.filenames.length, errors: [] }));
  b.run(`selectedFiles.clear(); for(let i=0;i<450;i++) selectedFiles.add("f"+i+".jxl");
         cimRunButton({label: "Detect", url: "/api/actions/run", needs: "selection", body: {action: "core.detect"}, chunk: true})`);
  await b.tick(30);
  const calls = b.api.find("/api/actions/run", "POST");
  assert.equal(calls.length, 3);
  assert.deepEqual(calls.map(c => c.body.filenames.length), [200, 200, 50]);
  assert.ok(calls.every(c => c.body.action === "core.detect"), "every chunk keeps the action");
  b.api.on("POST /api/stacks/create", { success: true });
  b.run(`cimRunButton({label: "Stack", url: "/api/stacks/create", needs: "selection"})`);
  await b.tick(30);
  assert.deepEqual(b.api.find("/api/stacks/create", "POST").map(c => c.body.filenames.length), [450]);
  b.run(`selectedFiles.clear()`);
});

test("autosave POSTs the write packet once, debounced, without tags", async () => {
  b.api.reset();
  b.run(`window.currentFile=currentRegionsFile="x.jxl"; currentRegions=[]; document.getElementById("meta_desc").value="d";
         triggerAutosave(); triggerAutosave();`);
  assert.equal($("save_indicator").innerText, "Saving...");
  await b.tick(1000);
  const w = b.api.find("/api/metadata", "POST");
  assert.equal(w.length, 1);
  assert.equal(w[0].body.action, "write");
  assert.equal(w[0].body.filename, "x.jxl");
  assert.equal(w[0].body.description, "d");
  assert.ok(!("tags" in w[0].body));
  assert.equal($("save_indicator").innerText, "✓ Saved");
});

test("the core page draws no tag box, bulk tag input or tag badge", () => {
  for (const id of ["tag_list", "tag_add_input", "meta_tags", "bulk_tag_input", "bulk_untag_input"])
    assert.equal($(id), null, id);
  b.run(`renderGallery([{filename:"t.jxl",kind:"image",width:10,height:10,tags:["general:a","general:b"],description:""}])`);
  assert.equal($("gallery_grid").querySelector(".tag-badge"), null);
  // nor a star badge: ratings are the rating module's
  b.run(`renderGallery([{filename:"r.jxl",kind:"image",width:10,height:10,rating:4,rating_user:true,effective_rating:4}])`);
  assert.equal($("gallery_grid").querySelector(".iqa-stars"), null);
  assert.equal($("meta_stars"), null);
});
test("the bulk bar follows the selection even when a caller skips refreshSelectionUI", async () => {
  b.run(`selectedFiles.clear(); selectedFiles.add("a.jxl"); selectedFiles.add("b.jxl");`);
  await b.tick(5);
  assert.ok(!$("bulk_bar").classList.contains("hidden"));
  assert.match($("bulk_count").innerText || $("bulk_count").textContent, /2 selected/);
  b.run(`toggleBulkMore(true)`);
  assert.ok(!$("bulk_more").classList.contains("hidden"));
  b.run(`selectedFiles.clear()`);            // as a plain tile click / archive / trash do
  await b.tick(5);
  assert.ok($("bulk_bar").classList.contains("hidden"));
  assert.ok($("bulk_more").classList.contains("hidden"));
});
test("a module's entry: its own thumbnail route; a kind declared opens 'select' only selects", () => {
  b.run(`window.CIM_MODULE_UI = Object.assign({}, window.CIM_MODULE_UI || {},
    { entry_kinds: [{ kind: "archived", label: "packed", opens: "select", aspect: null, badge: "packed" }] });
    selectedFiles.clear();
    renderGallery([{filename:"p/x.jpg",kind:"archived",thumb_url:"/api/archive/thumb/p/x.jpg",width:4,height:4,tags:[]},
                   {filename:"y.jpg",kind:"image",thumb_url:"https://elsewhere/y.jpg",width:4,height:4,tags:[]}])`);
  const tiles = $("gallery_grid").querySelectorAll(".gallery-item");
  assert.equal(tiles[0].dataset.src, "/api/archive/thumb/p/x.jpg");
  assert.match(tiles[1].dataset.src, /^\/api\/thumb\/y\.jpg/);
  tiles[0].dispatchEvent(new b.window.MouseEvent("click", { bubbles: true }));
  assert.ok(b.run(`selectedFiles.has("p/x.jpg")`), "a click selects it");
  b.run(`selectedFiles.clear(); window.CIM_MODULE_UI.entry_kinds = [];`);
});

test("a Ctrl+click after a plain click selects both files", () => {
  b.run(`selectedFiles.clear(); renderGallery(["1.jpg","2.jpg","3.jpg"].map(f=>({filename:f,kind:"image",width:4,height:4,tags:[]})))`);
  const tiles = $("gallery_grid").querySelectorAll(".gallery-item");
  const click = (i, ctrlKey) => tiles[i].dispatchEvent(new b.window.MouseEvent("click", { bubbles: true, ctrlKey }));
  const picked = () => b.run(`[...selectedFiles].sort().join()`);
  click(0, false);
  assert.equal(picked(), "");
  click(1, true);
  assert.equal(picked(), "1.jpg,2.jpg");
  click(0, true);
  click(1, true);
  click(2, true);
  assert.equal(picked(), "3.jpg", "a file taken out stays out");
  click(0, false);
  click(0, true);
  assert.equal(picked(), "1.jpg");
  b.run(`window.currentFile="2.jpg"; selectedFiles.clear();`);
  click(2, true);
  assert.equal(picked(), "3.jpg", "a file nobody clicked is not taken along");
  b.run(`selectedFiles.clear()`);
});

test("a module's gallery view (add_gallery_view) lists its route in the grid itself", async () => {
  b.run(`currentSearch=""; currentFolder=""; currentPage=2; selectedFiles.clear();`);
  b.api.on("/api/ui/trash/view/trash/list", { success: true, total: 1, page: 0, page_size: 200,
    files: [{ filename: "trash/1a-ff/x.jpg", kind: "trashed", thumb_url: "/api/trash/thumb/1a-ff", width: 4, height: 4, tags: [] }] });
  b.api.on("/api/list", { success: true, files: [{ filename: "a.jxl", kind: "image", width: 4, height: 4, tags: [] }],
    total: 1, page: 0, page_size: 200 });
  const bar = b.document.createElement("span");
  bar.innerHTML = '<span data-gviews="trash" id="gv_only_trash"></span><span data-gviews="grid" id="gv_only_grid"></span>';
  b.document.body.appendChild(bar);
  b.run(`registerGalleryView({id: "trash", label: "Trash", source: "/api/ui/trash/view/trash/list"})`);
  b.run(`setGalleryView("trash")`);
  await b.tick(20);
  const q = b.api.last("/api/ui/trash/view/trash/list").query;
  assert.equal(q.page, "0", "a new view starts on its first page");
  assert.ok(!$("gallery_scroll").classList.contains("view-hidden"), "the grid stays: no view of its own");
  assert.equal($("gallery_grid").querySelector(".gallery-item").dataset.src, "/api/trash/thumb/1a-ff");
  assert.ok(!$("gv_only_trash").classList.contains("hidden") && $("gv_only_grid").classList.contains("hidden"));
  b.api.on("/api/ui/trash/view/trash/list", { success: true, filenames: ["trash/1a-ff/x.jpg"] });
  await b.run(`selectAllMatching()`);
  await b.tick(10);
  assert.equal(b.api.last("/api/ui/trash/view/trash/list").query.all, "1");
  assert.ok(b.run(`selectedFiles.has("trash/1a-ff/x.jpg")`));
  b.run(`setGalleryView("grid")`);
  await b.tick(20);
  assert.ok($("gv_only_trash").classList.contains("hidden") && !$("gv_only_grid").classList.contains("hidden"));
  assert.equal($("gallery_grid").querySelector(".gallery-item").dataset.filename, "a.jxl");
  bar.remove();
  b.run(`delete window._galleryViews.trash; selectedFiles.clear();`);
});

test("a module entry's caption and own buttons on its tile; a select-only tile selects alone", async () => {
  b.run(`window.CIM_MODULE_UI = Object.assign({}, window.CIM_MODULE_UI || {},
    { entry_kinds: [{ kind: "trashed", label: "Trash", opens: "select", aspect: null, badge: null }] });
    selectedFiles.clear();
    renderGallery([
      {filename:"trash/1a/x.jpg",kind:"trashed",title:"x.jpg",hint:"p/x.jpg",width:4,height:4,tags:[],
       caption:["x.jpg","2026-12-01 10:00 - 4 KB"],
       actions:[{label:"Restore",url:"/api/trash/restore",body:{ids:["1a"]},variant:"ok"}]},
      {filename:"trash/2b/y.jpg",kind:"trashed",width:4,height:4,tags:[]}])`);
  const tiles = $("gallery_grid").querySelectorAll(".gallery-item");
  assert.match(tiles[0].textContent, /2026-12-01 10:00 - 4 KB/);
  assert.equal(tiles[0].title, "p/x.jpg");
  tiles[0].dispatchEvent(new b.window.MouseEvent("click", { bubbles: true }));
  tiles[1].dispatchEvent(new b.window.MouseEvent("click", { bubbles: true }));
  assert.equal(b.run(`JSON.stringify([...selectedFiles])`), '["trash/2b/y.jpg"]', "a plain click: that one alone");
  tiles[0].dispatchEvent(new b.window.MouseEvent("click", { bubbles: true, ctrlKey: true }));
  assert.equal(b.run(`selectedFiles.size`), 2);
  b.run(`selectedFiles.clear()`);
  b.api.on("POST /api/trash/restore", { success: true, message: "restored" });
  b.api.on("/api/list", { success: true, files: [], total: 0, page: 0, page_size: 200 });
  tiles[0].querySelector("[data-tile-act]").click();
  await b.tick(20);
  assert.equal(JSON.stringify(b.api.last("/api/trash/restore", "POST").body), '{"ids":["1a"]}');
  assert.equal(b.run(`selectedFiles.size`), 0, "a tile's button does not select it");
  b.run(`selectedFiles.clear(); window.CIM_MODULE_UI.entry_kinds = [];`);
});

/** @brief A /api/list whose answers are let go by hand: {query: release()}. */
function slowList() {
  const wait = {}, real = b.window.fetch;
  b.window.fetch = (url, init) => !String(url).startsWith("/api/list?") ? real(url, init) : new Promise((ok, no) => {
    const q = new URL(url, "http://x").searchParams.get("q");
    wait[q] = () => ok({ json: async () => ({ success: true, total: 1, files: [{ filename: q + ".jxl", kind: "image", width: 1, height: 1 }] }) });
    init.signal.addEventListener("abort", () => { wait[q].aborted = true; });
  });
  return { wait, restore: () => { b.window.fetch = real; } };
}
const shown = () => [...$("gallery_grid").querySelectorAll(".gallery-item")].map(e => e.dataset.filename);

test("a slow search never replaces a newer one's results", async () => {
  const s = slowList();
  b.run(`currentSearch="old"; loadGallery(); currentSearch="new"; loadGallery();`);
  assert.equal($("gallery_grid").getAttribute("aria-busy"), "true");
  assert.ok(s.wait.old.aborted, "the older request is cancelled");
  s.wait.new(); await b.tick(10);
  assert.deepEqual(shown(), ["new.jxl"]);
  assert.equal($("gallery_grid").getAttribute("aria-busy"), null);
  s.wait.old(); await b.tick(10);
  assert.deepEqual(shown(), ["new.jxl"]);
  s.restore();
});

test("a fixed result set is not replaced by a listing still on its way", async () => {
  const s = slowList();
  b.run(`currentSearch="late"; loadGallery(); renderGallery([{filename:"similar.jxl",kind:"image",width:1,height:1}]);`);
  s.wait.late(); await b.tick(10);
  assert.deepEqual(shown(), ["similar.jxl"]);
  s.restore();
});

test("Enter searches at once", async () => {
  const s = slowList();
  $("search_input").value = "quick";
  $("search_input").dispatchEvent(new b.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  assert.ok(s.wait.quick);
  s.wait.quick(); await b.tick(10);
  assert.deepEqual(shown(), ["quick.jxl"]);
  s.restore();
});