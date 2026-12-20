// The editor's top (description, tags, albums, quality) shows every kind of file, however
// it is opened: from the gallery (the mode takes the centre for it) or from a mode's own tab.
const { page, test, assert, hasModule } = require("cim");

const song = rel => ({ rel_path: rel, title: rel, artist: "a", album: "b", has_cover: false });

/** @brief A page with the readers' and the player's API; every file's description names it. */
function open(modules) {
  const b = page({ modules });
  b.api.on("POST /api/metadata", c => c.body.action === "read"
    ? { success: true, metadata: { description: "desc of " + c.body.filename, regions: [], flag: null } }
    : { success: true });
  b.api.on("/api/is_animated/photo.jxl", { animated: false });
  b.api.on("/api/books/detail", c => ({ success: true, book: { rel_path: c.query.rel_path, title: "t",
    kind: /\.cb/.test(c.query.rel_path) ? "comic" : "text", authors: [], genres: [], tags: [] } }));
  b.api.on("/api/comics/open", c => ({ success: true, kind: "archive", fmt: "CBZ", title: "c", pages: ["/p1"],
    thumbs: ["/t1"], values: {}, writable: false }));
  b.api.on("/api/books/bookmarks", { success: true, bookmarks: [] });
  b.window.Element.prototype.scrollIntoView = () => {};      // jsdom has none
  b.api.on("/api/comics/schema", { success: true, schema: { groups: [] }, groups: [] });
  b.api.on("/api/music/track", c => ({ success: true, song: song(c.query.rel_path) }));
  return b;
}
/** @brief What the top shows: the description, or null while it says no file is open. */
const top = b => (b.document.getElementById("editor_panel").classList.contains("editor-idle")
  ? null : b.document.getElementById("meta_desc").value);

const KINDS = [["books", "shelf/a.epub"], ["books", "shelf/b.pdf"], ["comics", "shelf/c.cbz"], ["music", "music/a/b/01.mp3"]];
for (const [mod, file] of KINDS) {
  const need = mod === "comics" ? ["books", "comics"] : [mod];
  const skip = need.every(hasModule) ? false : `needs ${need}`;
  for (const before of [null, "photo.jxl"])
    test(`${file} opened from the gallery ${before ? "over a photo" : "first"}`, { skip }, async () => {
      const b = open(need);
      await b.tick(50);
      if (before) { b.run(`selectFile(${JSON.stringify(before)})`); await b.tick(50); }
      b.run(`selectFile(${JSON.stringify(file)})`);
      await b.tick(120);
      assert.notEqual(b.val("mediaMode"), "image");
      assert.equal(top(b), "desc of " + file);
    });
}

test("a track played from the Music tab shows, and the top follows the queue and the Track tab",
  { skip: hasModule("music") ? false : "needs music" }, async () => {
    const b = open(["music"]);
    await b.tick(50);
    b.run(`selectFile("photo.jxl")`);
    await b.tick(50);
    b.run(`musicShowPlayer()`);
    await b.tick(30);
    assert.equal(top(b), null, "nothing played yet: the photo is not what the centre shows");
    b.run(`musicPlay(${JSON.stringify([song("music/1.mp3"), song("music/2.flac")])}, 0, "x")`);
    await b.tick(50);
    assert.equal(top(b), "desc of music/1.mp3");
    b.run(`playFromQueue(1)`);
    await b.tick(50);
    assert.equal(top(b), "desc of music/2.flac");
    b.run(`closeMusicPlayer()`);
    await b.tick(80);
    assert.equal(top(b), "desc of photo.jxl", "back to the photo");
    b.run(`playFromQueue(0)`);                       // the music goes on behind the viewer
    await b.tick(50);
    assert.equal(b.window.currentFile, "photo.jxl");
    assert.equal(top(b), "desc of photo.jxl");
    b.run(`musicShowPlayer()`);
    await b.tick(50);
    assert.equal(top(b), "desc of music/1.mp3", "the player back in the centre");
  });

test("360 mode shows the viewer's own file: the top keeps it",
  { skip: hasModule("panorama") ? false : "needs panorama" }, async () => {
    const b = open(["panorama"]);
    await b.tick(50);
    b.run(`selectFile("photo.jxl")`);
    await b.tick(50);
    b.run(`setMediaMode("pano")`);
    await b.tick(30);
    assert.equal(top(b), "desc of photo.jxl");
  });

test("an edit still waiting for its autosave is saved to its own file when a book opens",
  { skip: hasModule("books") ? false : "needs books" }, async () => {
    const b = open(["books"]);
    await b.tick(50);
    b.run(`selectFile("photo.jxl")`);
    await b.tick(50);
    b.run(`document.getElementById("meta_desc").value = "typed"; triggerAutosave(); selectFile("shelf/a.epub")`);
    await b.tick(1100);
    const w = b.api.find("/api/metadata", "POST").filter(c => c.body.action === "write");
    assert.deepEqual(w.map(c => [c.body.filename, c.body.description]), [["photo.jxl", "typed"]]);
    assert.equal(top(b), "desc of shelf/a.epub");
  });