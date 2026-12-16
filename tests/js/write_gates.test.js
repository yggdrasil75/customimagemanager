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

// Pose, rating (its stars too) and stacks declare their buttons in Python now: the server
// leaves a reader's write buttons out of /api/module_ui and out of the stars strip
// (tests/test_ui_security.py test_declared_write_buttons_reach_writers_only, rating's
// test_rating.py test_a_reader_gets_no_star_buttons).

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
