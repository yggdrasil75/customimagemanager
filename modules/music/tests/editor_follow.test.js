// Who an edit belongs to while music plays: the open item, never whatever starts playing.
const { page, test, assert, skipUnless } = require("cim");
const skip = skipUnless("music");
const song = n => ({ rel_path: `music/${n}.mp3`, title: n, artist: "a", album: "b", has_cover: false });

async function open() {
  const b = page({ modules: ["music"] });
  b.api.on("POST /api/metadata", c => c.body.action === "read"
    ? { success: true, metadata: { description: "desc of " + c.body.filename, regions: [], flag: null } } : { success: true });
  b.api.on("/api/is_animated/photo.jxl", { animated: false });
  await b.tick(50);
  return b;
}
const writes = b => b.api.find("/api/metadata", "POST").filter(c => c.body.action === "write")
  .map(c => [c.body.filename, c.body.description]);
const desc = b => b.document.getElementById("meta_desc");
const typeIn = (b, t) => { desc(b).focus(); desc(b).value = t;
  desc(b).dispatchEvent(new b.window.Event("input", { bubbles: true })); b.run("triggerAutosave()"); };
const play = (b, i) => b.run(`musicPlay(${JSON.stringify([song("1"), song("2"), song("3")])}, ${i}, "x")`);
const ended = b => b.document.getElementById("audio_el").dispatchEvent(new b.window.Event("ended"));

test("a photo opened while music plays gets the edits, also after the track changes", { skip }, async () => {
  const b = await open();
  play(b, 0); await b.tick(50);
  b.run(`selectFile("photo.jxl")`); await b.tick(50);
  typeIn(b, "mine"); ended(b); await b.tick(1000);
  assert.deepEqual(writes(b), [["photo.jxl", "mine"]]);
});

test("the next track starting does not take the editor from a field being typed in", { skip }, async () => {
  const b = await open();
  play(b, 0); await b.tick(50);
  typeIn(b, "half a sen"); ended(b); await b.tick(50);
  assert.equal(b.window.currentFile, "music/1.mp3");
  typeIn(b, "half a sentence"); await b.tick(1000);
  assert.deepEqual(writes(b), [["music/1.mp3", "half a sentence"]]);
  desc(b).blur(); ended(b); await b.tick(50);
  assert.equal(b.window.currentFile, "music/1.mp3", "it stays until a track is picked");
  play(b, 1); await b.tick(50);
  assert.equal(b.window.currentFile, "music/2.mp3");
});

test("another row's editor, or another tab's item, stays when the next track starts; an untouched one follows", { skip }, async () => {
  const b = await open();
  play(b, 0); await b.tick(50);
  ended(b); await b.tick(50);
  assert.equal(b.window.currentFile, "music/2.mp3", "nothing being edited: it follows the player");
  b.run(`fillMusicEditor(${JSON.stringify(song("9"))})`); await b.tick(50);
  ended(b); await b.tick(50);
  assert.equal(b.window.currentFile, "music/9.mp3");
  play(b, 0); await b.tick(50);
  assert.equal(b.window.currentFile, "music/1.mp3", "a track the user plays opens");
  b.run(`showEditorSubject({owner: "other", title: "Thing", fields: []})`);
  ended(b); await b.tick(50);
  assert.ok(b.document.getElementById("editor_panel").classList.contains("editor-subject"));
});

test("a radio round starting by itself leaves the open photo and the left tab alone", { skip }, async () => {
  const b = await open();
  play(b, 2); await b.tick(50);
  b.run(`setPane("gallery"); selectFile("photo.jxl"); musicRadio = true`); await b.tick(50);
  b.api.on("POST /api/music/radio/next", { success: true, songs: [song("7")], info: { round: 2, tracks: 1, hours: 1 } });
  ended(b); await b.tick(80);
  assert.equal(b.val("musicQueue[musicQueueIdx].rel_path"), "music/7.mp3", "it plays");
  assert.deepEqual([b.window.currentFile, b.val("mediaMode"), b.val("currentPane")], ["photo.jxl", "image", "gallery"]);
});