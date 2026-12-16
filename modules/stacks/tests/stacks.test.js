// Stacks: the stack tile in the grid, the stack window, the bulk-bar and viewer actions.
const { page, test, assert, skipUnless } = require("cim");
const skip = skipUnless("stacks");

const STACK = { id: "s1", kind: "raw", cover: "a.jxl", auto: true, count: 2, members: [
  { filename: "a.jxl", width: 10, height: 10, cover: true, raw: null },
  { filename: "a_1.jxl", width: 10, height: 10, cover: false, raw: { uid: "u1", orig_name: "A.CR2" } }] };

async function boot() {
  const b = page({ modules: ["stacks"] });
  b.api.on("/api/stacks/s1", { success: true, stack: STACK });
  await b.tick(10);
  return b;
}
const $ = (b, s) => b.document.querySelector(s);

test("a stack cover renders as a layered tile with its count", { skip }, async () => {
  const b = await boot();
  assert.deepEqual(b.errors, []);
  b.run(`renderGallery([
    {filename:"a.jxl",kind:"image",width:10,height:10,tags:[],description:"",stack:{id:"s1",kind:"raw",count:2}},
    {filename:"b.jxl",kind:"image",width:10,height:10,tags:[],description:""}])`);
  const tiles = b.document.querySelectorAll("#gallery_grid .gallery-item");
  assert.equal(tiles.length, 2);
  assert.ok(tiles[0].classList.contains("cim-stack"));
  assert.ok(!tiles[1].classList.contains("cim-stack"));
  assert.equal(tiles[0].querySelector(".cim-stack-badge").textContent.trim(), "2");
});

test("the badge opens the stack window with its members and raw link", { skip }, async () => {
  const b = await boot();
  b.run(`renderGallery([{filename:"a.jxl",kind:"image",width:10,height:10,tags:[],description:"",stack:{id:"s1",kind:"raw",count:2}}])`);
  $(b, "#gallery_grid .cim-stack-badge").click();
  await b.tick(20);
  const modal = b.document.getElementById("stacks_modal");
  assert.ok(modal && !modal.classList.contains("hidden"));
  const members = modal.querySelectorAll(".cim-stack-member");
  assert.equal(members.length, 2);
  assert.equal(members[0].dataset.filename, "a.jxl");
  assert.ok(members[0].classList.contains("cim-stack-cover"));
  assert.equal(modal.querySelector("a.cim-stack-raw").getAttribute("href"), "/api/raw/open/u1");
});

test("unstack posts and reloads the grid", { skip }, async () => {
  const b = await boot();
  b.api.on("POST /api/stacks/s1/unstack", { success: true });
  b.api.on("/api/list", { success: true, files: [], total: 0, page: 0, page_size: 200 });
  b.run(`CIMStacks.openStack("s1")`);
  await b.tick(20);
  b.document.getElementById("stacks_btn_unstack").click();
  await b.tick(20);
  assert.ok(b.api.last("/api/stacks/s1/unstack", "POST"));
  assert.ok(b.document.getElementById("stacks_modal").classList.contains("hidden"));
  assert.ok(b.api.last("/api/list"));
});

// Stack selected, Rescan, Stack and Split are declared buttons (module.py).
test("stack selected sends the selection, cover = the open file", { skip }, async () => {
  const b = await boot();
  b.api.on("POST /api/stacks/create", { success: true, stack: STACK });
  b.api.on("/api/list", { success: true, files: [], total: 0, page: 0, page_size: 200 });
  await b.tick(20);
  b.run(`selectedFiles.clear(); selectedFiles.add("x.jxl"); selectedFiles.add("y.jxl"); window.currentFile="y.jxl";
         cimUiRun("ui_btn_stacks_stack_selected")`);
  await b.tick(20);
  const body = b.api.last("/api/stacks/create", "POST").body;
  assert.deepEqual(JSON.parse(JSON.stringify(body.filenames)), ["x.jxl", "y.jxl"]);
  assert.equal(body.filename, "y.jxl", "the open file: the cover");
});

test("the viewer's Stack and Split follow the open file's stack and animation", { skip }, async () => {
  const b = await boot();
  await b.tick(20);
  const open = $(b, "#ui_btn_stacks_stack_open"), split = $(b, "#ui_btn_stacks_stack_split");
  assert.ok(open && split, "declared");
  b.run(`runFileMetaHooks({stack: {id: "s1", kind: "raw", count: 2}}, "a.jxl")`);
  assert.equal(open.style.display, "");
  assert.equal(split.style.display, "none");
  b.run(`runFileMetaHooks({animated: true}, "anim.jxl")`);
  assert.equal(open.style.display, "none");
  assert.equal(split.style.display, "");
});
