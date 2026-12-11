// Tagging front end: the editor's tag box (editor_fields), AI results, the bulk bar's
// controls, the Review group and the Tags gallery view (tag browser).
const { page, test, assert, skipUnless } = require("cim");
const skip = skipUnless("tagging");

const FILE = { success: true, filename: "a.jpg", namespaces: ["general", "character", "location"], can_write: true,
  tags: [{ tag: "general:cat", confirmed: true }, { tag: "character:reimu", confirmed: true },
         { tag: "general:maybe", confirmed: false }] };

const TREE = { success: true, files: 3, tree: [
  { name: "general", path: "general:", count: 1, children: [
    { name: "beach", path: "general:beach", count: 1, children: [] }] },
  { name: "location", path: "location:", count: 3, children: [
    { name: "usa", path: "location:usa", count: 2, children: [
      { name: "north carolina", path: "location:usa|north carolina", count: 1, children: [] }] }] }] };

/** @brief A page with the tagging module and an editor_fields area to draw the box in. */
async function withBox() {
  const b = page({ modules: ["tagging"] });
  assert.deepEqual(b.errors, []);
  b.run(`(() => { const d = document.createElement("div"); d.setAttribute("data-ext-area", "editor_fields");
                  document.body.appendChild(d); refreshControlButtons(); })()`);
  b.api.on("/api/tagging/file", FILE);
  b.run(`CIMTagging.load("a.jpg")`);
  await b.tick(20);
  return b;
}

test("the tag box shows chips with their namespace and the suggestions", { skip }, async () => {
  const b = await withBox();
  const box = b.document.querySelector(".tg-box");
  assert.ok(box && !box.classList.contains("tg-empty-box"));
  const chips = [...box.querySelectorAll(".tg-chips:not(.tg-sugs) .tg-chip")];
  assert.deepEqual(chips.map(c => c.querySelector(".tg-name").textContent), ["cat", "reimu"]);
  assert.equal(chips[1].querySelector(".tg-ns").textContent, "character");
  const sug = box.querySelectorAll(".tg-sugs .tg-chip.tg-sug");
  assert.equal(sug.length, 1);
  assert.equal(b.val(`CIMTagging.display("general:location:x")`), "general:location:x");
  assert.equal(b.val(`CIMTagging.display("general:meta:x")`), "meta:x");     // meta is not a namespace here
});

test("confirm, remove and add save at once through the module's routes", { skip }, async () => {
  const b = await withBox();
  let fired = null;
  b.window.addEventListener("cim:tags-changed", e => { fired = e.detail; });
  b.api.on("POST /api/tagging/confirm", { success: true, filename: "a.jpg", changed: true,
    tags: FILE.tags.map(t => ({ ...t, confirmed: true })) });
  b.document.querySelector('[data-tg-confirm="general:maybe"]').click();
  await b.tick(20);
  const c = b.api.last("/api/tagging/confirm", "POST");
  assert.deepEqual(c.body, { filename: "a.jpg", tags: ["general:maybe"] });
  assert.ok(fired && fired.filename === "a.jpg" && fired.tags.length === 3);
  assert.equal(b.document.querySelectorAll(".tg-box .tg-sug").length, 0);
  b.api.on("POST /api/tagging/remove", { success: true, filename: "a.jpg", tags: [] });
  b.document.querySelector('[data-tg-remove="general:cat"]').click();
  await b.tick(20);
  assert.deepEqual(b.api.last("/api/tagging/remove", "POST").body.tags, ["general:cat"]);
  b.api.on("POST /api/tagging/add", { success: true, filename: "a.jpg", tags: [{ tag: "general:dog", confirmed: true }] });
  const input = b.document.querySelector(".tg-box .tg-input");
  input.value = " dog, location:usa|nc ";
  input.dispatchEvent(new b.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  await b.tick(20);
  const add = b.api.last("/api/tagging/add", "POST").body;
  assert.deepEqual(add.tags, ["dog", "location:usa|nc"]);
  assert.equal(add.confirmed, true);
});

test("an AI result's tags become suggestions of the open file", { skip }, async () => {
  const b = await withBox();
  b.api.on("POST /api/tagging/add", { success: true, filename: "a.jpg", tags: FILE.tags });
  const applied = b.run(`(() => { const d = {result: {tags: ["robot"]}, applied: false};
                                   window.dispatchEvent(new CustomEvent("cim:ai-result", {detail: d}));
                                   return d.applied; })()`);
  assert.equal(applied, true);
  await b.tick(20);
  const add = b.api.last("/api/tagging/add", "POST").body;
  assert.deepEqual(add.tags, ["robot"]);
  assert.equal(add.confirmed, false);
});

test("bulk tag and untag sit in the bulk bar; the Review group is the module's", { skip }, async () => {
  const b = page({ modules: ["tagging"] });
  await b.tick(10);
  assert.match(b.val(`(window._extButtons.bulk_primary || []).join("")`), /tg-bulk-add/);
  assert.match(b.val(`(window._extButtons.bulk_more_top || []).join("")`), /tg-bulk-remove/);
  b.run(`(() => { const d = document.createElement("div"); d.setAttribute("data-ext-area", "bulk_primary");
                  document.body.appendChild(d); refreshControlButtons();
                  selectedFiles.clear(); selectedFiles.add("a.jpg"); selectedFiles.add("b.jpg"); })()`);
  b.api.on("POST /api/tagging/bulk", { success: true, background: false, done: 2, updated: 2, errors: [] });
  const wrap = b.document.querySelector(".tg-bulk-add");
  wrap.querySelector("input").value = "cat, dog";
  wrap.querySelector("button").click();
  await b.tick(20);
  const sent = b.api.last("/api/tagging/bulk", "POST").body;
  assert.deepEqual(sent.filenames.sort(), ["a.jpg", "b.jpg"]);
  assert.deepEqual(sent.add, ["cat", "dog"]);
  const g = b.val(`REVIEW_GROUPS.filter(g => g.key === "tag").map(g => [g.title, g.badge({unconfirmed_tags: ["x", "y"]})])`);
  assert.equal(g.length, 1);
  assert.equal(g[0][1], 2);
});

test("the Tags view lists namespaces and a click searches tagpath:", { skip }, async () => {
  const b = page({ modules: ["tagging"] });
  b.api.on("/api/tags/tree", TREE);
  await b.tick(10);
  b.run(`setGalleryView("tags")`);
  await b.tick(20);
  const host = b.document.getElementById("gallery_view_host");
  assert.ok(b.api.last("/api/tags/tree"));
  const names = [...host.querySelectorAll(".tb-root > .tb-node > .tb-row .tb-name")].map(e => e.textContent);
  assert.deepEqual(names, ["general:", "location:"]);
  host.querySelector('[data-tb-toggle="location:"]').click();
  await b.tick(5);
  host.querySelector('[data-tb-open="location:usa"]').click();
  await b.tick(20);
  assert.equal(b.document.getElementById("search_input").value, "tagpath:location:usa");
  assert.equal(b.run("currentSearch"), "tagpath:location:usa");
});

test("a node with a space searches quoted", { skip }, async () => {
  const b = page({ modules: ["tagging"] });
  b.api.on("/api/tags/tree", TREE);
  await b.tick(10);
  b.run(`setGalleryView("tags")`);
  await b.tick(20);
  const host = b.document.getElementById("gallery_view_host");
  host.querySelector('[data-tb-toggle="location:"]').click();
  await b.tick(5);
  host.querySelector('[data-tb-toggle="location:usa"]').click();
  await b.tick(5);
  host.querySelector('[data-tb-open="location:usa|north carolina"]').click();
  await b.tick(20);
  assert.equal(b.document.getElementById("search_input").value, 'tagpath:"location:usa|north carolina"');
});
