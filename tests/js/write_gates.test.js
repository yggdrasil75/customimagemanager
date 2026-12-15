// Write controls that module scripts draw themselves follow the feature's WRITE level, not
// just read: a read-only user sees no button that would answer 403 and gets read-only
// fields (data-write-gate, static/features.js), while a writer gets them all.
const { page, test, assert, hasModule } = require("cim");

/** @brief A page with these modules' scripts whose user has `levels` (0 block, 1 read, 2 write). */
async function boot(modules, levels) {
  const b = page({ modules });
  await b.tick(30);
  b.run(`CIMAuth.user.features = Object.assign({}, CIMAuth.user.features, ${JSON.stringify(levels)});
         refreshControlButtons(); applyFeatureVisibility(document);`);
  return b;
}
const hidden = el => el.classList.contains("cim-feature-hidden");
const mods = (...ids) => (ids.every(hasModule) ? false : `needs ${ids.join(", ")}`);

test("pose: Pose, Remove and the bulk Pose button need write on ai.pose", { skip: mods("pose") }, async () => {
  for (const [level, shown] of [[1, false], [2, true]]) {
    const b = await boot(["pose"], { "ai.pose": level });
    const btns = ["#btn_pose", "#btn_pose_remove", ".pose-bulk-btn"].map(s => b.document.querySelector(s));
    assert.ok(btns.every(Boolean), "the three buttons are on the page");
    assert.deepEqual(btns.map(x => !hidden(x)), [shown, shown, shown], `ai.pose at ${level}`);
  }
});

test("rating: a reader sees the stars but cannot set them; bulk Rate needs write on ai.iqa",
     { skip: mods("rating") }, async () => {
  const b = await boot(["rating"], { rating: 1, "ai.iqa": 1 });
  b.run(`runFileMetaHooks({rating: 2, rating_user: true, effective_rating: 2}, "a.jpg"); window.currentFile = "a.jpg";`);
  assert.equal(b.document.querySelectorAll("#meta_stars .star.on").length, 2);
  await b.run(`setStars(5)`);
  await b.run(`clearStars()`);
  assert.equal(b.api.find("/api/rating/set", "POST").length, 0, "no write from a reader");
  assert.equal(b.document.querySelectorAll("#meta_stars .star.on").length, 2);
  assert.ok(hidden(b.document.querySelector(".rating-bulk-btn")));
  assert.ok(hidden(b.document.getElementById("btn_rate_this")));
  const w = await boot(["rating"], { rating: 2, "ai.iqa": 2 });
  assert.ok(!hidden(w.document.querySelector(".rating-bulk-btn")));
  w.api.on("POST /api/rating/set", { success: true });
  w.run(`window.currentFile = "a.jpg"`);
  await w.run(`setStars(4)`);
  assert.equal(w.api.find("/api/rating/set", "POST").length, 1);
});

test("stacks: Stack selected and Split need write; opening a stack only reads",
     { skip: mods("stacks") }, async () => {
  const b = await boot(["stacks"], { stacks: 1 });
  assert.ok(hidden(b.document.querySelector(".stacks-bulk-btn")));
  assert.ok(hidden(b.document.querySelector(".stacks-split-btn")));
  assert.ok(!hidden(b.document.querySelector(".stacks-open-btn")), "opening a stack only reads");
  const w = await boot(["stacks"], { stacks: 2 });
  assert.ok(!hidden(w.document.querySelector(".stacks-bulk-btn")));
});

test("books: the book editor is read-only for a reader and saves nothing", { skip: mods("books") }, async () => {
  const b = await boot(["books"], { "tab.books": 1 });
  const panel = b.document.getElementById("book_panel");
  assert.ok(panel, "the Book controls pane is on the page");
  assert.equal(b.document.getElementById("book_title").readOnly, true);
  const save = [...panel.querySelectorAll("button")].find(x => /booksExtractCurrent/.test(x.getAttribute("onclick") || ""));
  assert.ok(hidden(save), "a writing button is hidden");
  const keep = [...panel.querySelectorAll("button")].find(x => /booksMarkRead/.test(x.getAttribute("onclick") || ""));
  assert.ok(!hidden(keep), "per-user reading progress stays");
  b.run(`booksAutosave()`);
  await b.tick(800);
  assert.equal(b.api.find("/api/books/meta", "POST").length, 0);
  const w = await boot(["books"], { "tab.books": 2 });
  assert.equal(w.document.getElementById("book_title").readOnly, false);
});

test("metasrc: a reader can look candidates up but gets no Use button", { skip: mods("metasrc") }, async () => {
  const b = await boot(["metasrc"], { metasrc: 1 });
  b.api.on("POST /api/metasrc/search", { success: true, candidates: [{ title: "T", source_label: "S", fields: {} }] });
  b.run(`window.currentFile = "a.jpg"`);
  await b.run(`metasrcOpen('photo')`);
  await b.tick(20);
  await b.run(`metasrcSearch()`);
  await b.tick(20);
  const use = b.document.querySelector('#metasrc_list [data-write-gate="metasrc"]');
  assert.ok(use && hidden(use));
});
