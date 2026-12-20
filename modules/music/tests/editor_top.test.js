// The picked album or artist in the editor's top, with its description; a track takes the top back.
const { page, test, assert, skipUnless } = require("cim");
const MOD = "music";

/** @brief A page with a photo open in the editor. */
async function open() {
  const b = page({ modules: [MOD] });
  b.api.on("POST /api/metadata", c => c.body.action === "read"
    ? { success: true, metadata: { description: "desc of " + c.body.filename, regions: [], flag: null } } : { success: true });
  b.api.on("/api/is_animated/photo.jxl", { animated: false });
  await b.tick(50);
  b.run(`selectFile("photo.jxl")`);
  await b.tick(50);
  return b;
}
const title = b => b.document.querySelector('#editor_subject [data-subject="title"]').textContent;
const field = (b, k) => b.document.querySelector(`#editor_subject [data-subject-field="${k}"]`);
const shown = b => b.document.getElementById("editor_panel").classList.contains("editor-subject");
/** @brief Type in a field and leave it. */
async function type(b, k, v) {
  field(b, k).value = v;
  field(b, k).dispatchEvent(new b.window.Event("change", { bubbles: true }));
  await b.tick(40);
}
const photoUntouched = b => assert.equal(
  b.api.find("/api/metadata", "POST").filter(c => c.body.action === "write").length, 0, "the photo is not written");

test("a music album and an artist: their description; a track takes the top back", { skip: skipUnless(MOD) }, async () => {
  const b = await open();
  const view = (d, f) => ({ success: true, fields: f, description: d, folder: "music/A", images: [], tracks: [] });
  b.api.on("/api/music/editor/album", view("Notes", { album: "Al", albumartist: "Ar" }));
  b.api.on("/api/music/editor/artist", view("Bio", { name: "Ar" }));
  b.api.on("POST /api/music/editor/album/save", { success: true });
  b.api.on("POST /api/music/editor/artist/save", { success: true });
  b.api.on("/api/music/radio/seasons", { success: true, seasons: [] });
  b.api.on("/api/music/albums", { success: true, albums: [], total: 0 });
  b.run(`setPane("music"); musicEditorPick("album", "Al", "Ar")`);
  await b.tick(60);
  assert.equal(title(b), "Al - Ar");
  assert.equal(field(b, "description").value, "Notes");
  await type(b, "description", "Liner");
  assert.deepEqual(b.api.last("/api/music/editor/album/save", "POST").body,
    { album: "Al", artist: "Ar", description: "Liner" }, "no fields: the tracks stay as they are");
  b.run(`musicEditorPick("artist", "Ar")`);
  await b.tick(60);
  assert.equal(title(b), "Ar");
  await type(b, "description", "Life");
  assert.deepEqual(b.api.last("/api/music/editor/artist/save", "POST").body, { name: "Ar", description: "Life" });
  b.run(`musicPlay([{rel_path: "music/1.mp3", title: "One", artist: "a", album: "b", has_cover: false}], 0, "x")`);
  await b.tick(60);
  assert.ok(!shown(b));
  assert.equal(b.document.getElementById("meta_desc").value, "desc of music/1.mp3");
  b.run(`musicEditorShow("artist")`);
  assert.ok(shown(b) && title(b) === "Ar", "the Artist tab shows the artist again");
  b.run(`closeMusicPlayer()`);
  await b.tick(60);
  assert.ok(!shown(b));
  photoUntouched(b);
});
