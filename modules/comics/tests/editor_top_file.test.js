// A comic archive in the editor's top (description, tags, albums, quality), however it is opened.
const { page, test, assert, hasModule } = require("cim");
const NEED = ["books", "comics"];
const skip = NEED.every(hasModule) ? false : `needs ${NEED}`;

/** @brief A page with the module's API; every file's description names it. */
function open() {
  const b = page({ modules: NEED });
  b.api.on("POST /api/metadata", c => c.body.action === "read"
    ? { success: true, metadata: { description: "desc of " + c.body.filename, regions: [], flag: null } }
    : { success: true });
  b.api.on("/api/is_animated/photo.jxl", { animated: false });
  b.api.on("/api/books/detail", c => ({ success: true, book: { rel_path: c.query.rel_path, title: "t", kind: "comic",
    authors: [], genres: [], tags: [] } }));
  b.api.on("/api/books/bookmarks", { success: true, bookmarks: [] });
  b.api.on("/api/comics/open", { success: true, kind: "archive", fmt: "CBZ", title: "c", pages: ["/p1"],
    thumbs: ["/t1"], values: {}, writable: false });
  b.api.on("/api/comics/schema", { success: true, schema: { groups: [] } });
  b.window.Element.prototype.scrollIntoView = () => {};      // jsdom has none
  return b;
}
/** @brief What the top shows: the description, or null while it says no file is open. */
const top = b => (b.document.getElementById("editor_panel").classList.contains("editor-idle")
  ? null : b.document.getElementById("meta_desc").value);

for (const file of ["shelf/c.cbz"])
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
