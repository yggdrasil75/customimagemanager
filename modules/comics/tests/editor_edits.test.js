/** @file
 *  @brief The Comic tab's edits: kept while the tab is redrawn, asked about when the comic
 *  goes, and never undone by (nor undoing) what the Book tab saved. */
const { page, test, assert, hasModule } = require("cim");
const NEED = ["books", "comics"];
const skip = NEED.every(hasModule) ? false : `needs ${NEED}`;
const FIELDS = ["Title", "Series", "Publisher"];

/** @brief A page over a server that keeps one ComicInfo per archive. */
function open() {
  const b = page({ modules: NEED });
  const info = b.info = {};
  const of = t => (info[t] ||= { Title: "T", Series: "Old", Publisher: "P" });
  b.api.on("/api/comics/open", c => ({ success: true, kind: "archive", fmt: "CBZ", title: of(c.query.target).Title,
    pages: ["/p1"], thumbs: ["/t1"], values: { ...of(c.query.target) }, writable: true }));
  b.api.on("/api/comics/schema", { success: true, schema: { groups: [{ title: "Main",
    fields: FIELDS.map(name => ({ name, dtype: "text", writable: true })) }] } });
  b.api.on("POST /api/comics/write", c => { Object.assign(of(c.body.target), c.body.patch);
    return { success: true, written: Object.keys(c.body.patch) }; });
  b.api.on("/api/books/detail", c => { const i = of(c.query.rel_path); return { success: true, book: {
    rel_path: c.query.rel_path, kind: "comic", reader: "paged", title: i.Title, series: i.Series, publisher: i.Publisher,
    authors: [], subjects: [], tags: [] } }; });
  b.api.on("POST /api/books/meta", c => { const i = of(c.body.rel_path);
    for (const [k, f] of [["title", "Title"], ["series", "Series"], ["publisher", "Publisher"]]) if (k in c.body) i[f] = c.body[k];
    return { success: true }; });
  b.api.on("/api/books/bookmarks", { success: true, bookmarks: [] });
  b.api.on("/api/books/list", { success: true, books: [], total: 0 });
  b.window.Element.prototype.scrollIntoView = () => {};
  b.asked = [];
  b.window.confirm = m => { b.asked.push(m); return b.answer !== false; };
  return b;
}
const field = (b, n) => b.document.querySelector(`#comic_meta_groups [data-cmeta="${n}"]`);
function type(b, el, text) { el.value = text; el.dispatchEvent(new b.window.Event("input", { bubbles: true })); }
const show = async (b, t) => { await b.run(`openComic(${JSON.stringify(t)})`); await b.tick(30); };
const written = b => b.api.find("/api/comics/write", "POST").map(c => [c.body.target, { ...c.body.patch }]);

test("an unsaved edit survives a redraw of the tab, and Save sends just that field", { skip }, async () => {
  const b = open(); await b.tick(30);
  await show(b, "a.cbz");
  type(b, field(b, "Series"), "New");
  await b.run("comicRenderEditor()");
  assert.equal(field(b, "Series").value, "New");
  await b.run("comicSaveMeta()"); await b.tick(30);
  assert.deepEqual(written(b), [["a.cbz", { Series: "New" }]]);
  assert.equal(b.asked.length, 0);
});

for (const [how, leave] of [["another comic", `openComic("b.cbz")`], ["the gallery", "closeComic()"],
                            ["a picture", `selectFile("x.jxl")`]])
  test(`unsaved edits are asked about on the way to ${how}`, { skip }, async () => {
    const b = open(); await b.tick(30);
    await show(b, "a.cbz");
    type(b, field(b, "Series"), "New");
    b.run(leave); await b.tick(60);
    assert.equal(b.asked.length, 1);
    assert.deepEqual(written(b), [["a.cbz", { Series: "New" }]]);
    const c = open(); await c.tick(30); c.answer = false;
    await show(c, "a.cbz");
    type(c, field(c, "Series"), "New");
    c.run(leave); await c.tick(60);
    assert.equal(c.asked.length, 1);
    assert.deepEqual(written(c), []);
  });

test("a failed save keeps the edits", { skip }, async () => {
  const b = open(); await b.tick(30);
  await show(b, "a.cbz");
  b.api.on("POST /api/comics/write", { success: false, error: "no" });
  type(b, field(b, "Series"), "New");
  await b.run("comicSaveMeta()");
  assert.deepEqual(b.val("comicState.draft"), { Series: "New" });
});

test("a Book tab edit keeps what the Comic tab saved, and the other way round", { skip }, async () => {
  const b = open(); await b.tick(30);
  await show(b, "a.cbz");
  type(b, field(b, "Series"), "New");
  await b.run("comicSaveMeta()"); await b.tick(30);
  assert.equal(b.document.getElementById("book_series").value, "New", "the Book tab follows");
  type(b, field(b, "Title"), "unsaved");
  type(b, b.document.getElementById("book_publisher"), "Q"); b.run("booksAutosave()");
  await b.tick(800);
  const sent = b.api.last("/api/books/meta", "POST").body;
  assert.deepEqual({ ...sent }, { rel_path: "a.cbz", publisher: "Q" });
  assert.equal(field(b, "Publisher").value, "Q", "the Comic tab follows");
  assert.equal(field(b, "Title").value, "unsaved");
  assert.deepEqual(b.info["a.cbz"], { Title: "T", Series: "New", Publisher: "Q" });
});

test("a Book tab edit still waiting is saved to its own book when another opens", { skip }, async () => {
  const b = open(); await b.tick(30);
  await show(b, "a.cbz");
  type(b, b.document.getElementById("book_publisher"), "Q"); b.run("booksAutosave()");
  await show(b, "b.cbz"); await b.tick(800);
  assert.deepEqual(b.api.find("/api/books/meta", "POST").map(c => ({ ...c.body })), [{ rel_path: "a.cbz", publisher: "Q" }]);
  assert.equal(b.document.getElementById("book_publisher").value, "P");
});
