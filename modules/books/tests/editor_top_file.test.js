// A book in the editor's top (description, tags, albums, quality), however it is opened.
const { page, test, assert, hasModule } = require("cim");
const NEED = ["books"];
const skip = NEED.every(hasModule) ? false : `needs ${NEED}`;

/** @brief A page with the module's API; every file's description names it. */
function open() {
  const b = page({ modules: NEED });
  b.api.on("POST /api/metadata", c => c.body.action === "read"
    ? { success: true, metadata: { description: "desc of " + c.body.filename, regions: [], flag: null } }
    : { success: true });
  b.api.on("/api/is_animated/photo.jxl", { animated: false });
  b.api.on("/api/books/detail", c => ({ success: true, book: { rel_path: c.query.rel_path, title: "t", kind: "text",
    authors: [], genres: [], tags: [] } }));
  b.api.on("/api/books/bookmarks", { success: true, bookmarks: [] });
  return b;
}
/** @brief What the top shows: the description, or null while it says no file is open. */
const top = b => (b.document.getElementById("editor_panel").classList.contains("editor-idle")
  ? null : b.document.getElementById("meta_desc").value);

for (const file of ["shelf/a.epub", "shelf/b.pdf"])
  for (const before of [null, "photo.jxl"])
    test(`${file} opened from the gallery ${before ? "over a photo" : "first"}`, { skip }, async () => {
      const b = open();
      await b.tick(50);
      if (before) { b.run(`selectFile(${JSON.stringify(before)})`); await b.tick(50); }
      b.run(`selectFile(${JSON.stringify(file)})`);
      await b.tick(120);
      assert.notEqual(b.val("mediaMode"), "image");
      assert.equal(top(b), "desc of " + file);
    });

test("an edit still waiting for its autosave is saved to its own file when a book opens",
  { skip }, async () => {
    const b = open();
    await b.tick(50);
    b.run(`selectFile("photo.jxl")`);
    await b.tick(50);
    b.run(`document.getElementById("meta_desc").value = "typed"; triggerAutosave(); selectFile("shelf/a.epub")`);
    await b.tick(1100);
    const w = b.api.find("/api/metadata", "POST").filter(c => c.body.action === "write");
    assert.deepEqual(w.map(c => [c.body.filename, c.body.description]), [["photo.jxl", "typed"]]);
    assert.equal(top(b), "desc of shelf/a.epub");
  });
