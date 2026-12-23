/** @brief An open book follows the account's other devices, and a PDF page carries its text. */
const { page, test, assert, hasModule } = require("cim");
const skip = hasModule("books") ? false : "needs books";
const REL = "shelf/a.pdf";

/** @brief A page with a three page PDF open at page 2 of the account's stored position. */
async function open() {
  const b = page({ modules: ["books"] });
  b.api.on("/api/books/toc/shelf/a.pdf", { success: true, toc: [{ idx: 0, title: "One" }, { idx: 2, title: "Two" }] });
  b.api.on("/api/books/text/shelf/a.pdf", { success: true, w: 400, h: 600,
    spans: [{ x: .1, y: .1, w: .5, h: .02, a: 0, t: "Words <b>", end: true }] });
  b.api.on("/api/books/progress", { success: true, progress: { locator: "p2", percent: 100, updated: 11 } });
  await b.tick(50);
  b.run(`currentBook = { rel_path: "${REL}", title: "t", authors: [], reader: "paged", fmt: "pdf", page_count: 3,
                         progress: { locator: "p1", percent: 50, updated: 10 } };
         setMediaMode("book"); openReader(currentBook)`);
  await b.tick(80);
  return b;
}
const saves = b => b.api.find("/api/books/progress", "POST").map(c => c.body);

test("a PDF page has selectable text and the outline as contents", { skip }, async () => {
  const b = await open();
  const layer = b.document.querySelector('#reader_pages [data-pagewrap="1"] .reader-text');
  assert.equal(layer.querySelector("span").textContent, "Words <b>");
  assert.ok(!b.document.getElementById("reader_toc_btn").classList.contains("hidden"));
  assert.equal(b.document.querySelectorAll("#reader_toc [data-toc]").length, 2);
});

test("opening a book saves nothing; a page turn is saved once, over the position it saw", { skip }, async () => {
  const b = await open();
  b.run("saveReaderPosition(true)");
  await b.tick(20);
  assert.equal(saves(b).length, 0);
  b.run("showPage(2); saveReaderPosition(true); saveReaderPosition(true)");
  await b.tick(20);
  assert.equal(saves(b).length, 1);
  const sent = typeof saves(b)[0] === "string" ? JSON.parse(saves(b)[0]) : saves(b)[0];
  assert.deepEqual([sent.locator, sent.base], ["p2", 10]);
  assert.equal(b.run("readerBook.progress.updated"), 11);
});

test("a newer position and new bookmarks from another device show up", { skip }, async () => {
  const b = await open();
  b.api.on("/api/books/sync", { success: true, progress: { locator: "p0", percent: 0, updated: 20 },
    bookmarks: [{ id: 1, locator: "p2", label: "from the phone" }] });
  await b.run("syncReader()");
  await b.tick(20);
  assert.equal(b.run("readerPage"), 0);
  assert.match(b.document.getElementById("book_bookmarks").textContent, /from the phone/);
  b.run("saveReaderPosition(true)");
  await b.tick(20);
  assert.equal(saves(b).length, 0, "a position taken over is not sent back");
});

test("a refused save goes to where the other device is", { skip }, async () => {
  const b = await open();
  b.api.on("/api/books/progress", { success: true, stale: true, progress: { locator: "p0", percent: 0, updated: 30 } });
  b.run("showPage(2); saveReaderPosition(true)");
  await b.tick(40);
  assert.equal(b.run("readerPage"), 0);
  assert.equal(b.run("readerBook.progress.updated"), 30);
});
