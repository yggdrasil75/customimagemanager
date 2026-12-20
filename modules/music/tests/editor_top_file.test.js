// A track in the editor's top (description, tags, albums, quality), however it is opened.
const { page, test, assert, hasModule } = require("cim");
const NEED = ["music"];
const skip = NEED.every(hasModule) ? false : `needs ${NEED}`;

const song = rel => ({ rel_path: rel, title: rel, artist: "a", album: "b", has_cover: false });

/** @brief A page with the module's API; every file's description names it. */
function open() {
  const b = page({ modules: NEED });
  b.api.on("POST /api/metadata", c => c.body.action === "read"
    ? { success: true, metadata: { description: "desc of " + c.body.filename, regions: [], flag: null } }
    : { success: true });
  b.api.on("/api/is_animated/photo.jxl", { animated: false });
  b.api.on("/api/music/track", c => ({ success: true, song: song(c.query.rel_path) }));
  return b;
}
/** @brief What the top shows: the description, or null while it says no file is open. */
const top = b => (b.document.getElementById("editor_panel").classList.contains("editor-idle")
  ? null : b.document.getElementById("meta_desc").value);

for (const file of ["music/a/b/01.mp3"])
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

test("a track played from the Music tab shows, and the top follows the queue and the Track tab",
  { skip }, async () => {
    const b = open();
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
