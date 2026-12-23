/** @brief The flow reader draws a book only inside its sandboxed frame. */
const { page, test, assert, hasModule } = require("cim");
const skip = hasModule("books") ? false : "needs books";
const BOOK = { rel_path: "shelf/a.epub", title: "t", authors: [], reader: "flow", fmt: "epub" };

/** @brief A page whose reader frame answers with `body` (jsdom loads no frames itself). */
function open(body) {
  const b = page({ modules: ["books"] });
  b.api.on("/api/books/toc/shelf/a.epub", { success: true, toc: [{ idx: 0, title: "One" }] });
  b.api.on("/api/books/section/shelf/a.epub", { success: true, idx: 0, total: 1, title: "One",
    html: "<p id=\"inbook\">Words of the book</p>" });
  const frame = b.document.getElementById("reader_frame");
  const doc = b.document.implementation.createHTMLDocument("");
  doc.body.innerHTML = body;
  Object.defineProperty(frame, "contentDocument", { value: doc });
  return { b, frame, doc };
}

async function read({ b, frame }) {
  await b.tick(50);
  b.run(`setMediaMode("book"); openReader(${JSON.stringify(BOOK)})`);
  await b.tick(50);
  frame.dispatchEvent(new b.window.Event("load"));
  await b.tick(50);
}

test("a section goes into the sandboxed frame, not into the page", { skip }, async () => {
  const o = open('<div id="reader_content"></div>');
  await read(o);
  assert.ok(o.doc.getElementById("inbook"));
  assert.equal(o.b.document.getElementById("inbook"), null);
  assert.ok(!o.frame.getAttribute("sandbox").includes("allow-scripts"));
});

test("a key pressed in the frame reaches the page's shortcuts", { skip }, async () => {
  const o = open('<div id="reader_content"></div>');
  await read(o);
  const e = new o.b.window.KeyboardEvent("keydown", { key: "t", bubbles: true, cancelable: true });
  o.doc.body.dispatchEvent(e);
  assert.ok(!o.b.document.getElementById("reader_toc").classList.contains("hidden"));
});

test("without the frame's own page nothing of the book is drawn", { skip }, async () => {
  const o = open("signed out");
  await read(o);
  assert.equal(o.doc.body.textContent, "signed out");
  assert.ok(!o.b.document.getElementById("reader_empty").classList.contains("hidden"));
});
