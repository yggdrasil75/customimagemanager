/** @file
 *  @brief Edits stay with the file they were made on, however quickly another one opens. */
const { page, test, assert } = require("cim");

/** @brief A page whose metadata reads take `delay` ms (a number, or fn(filename)). */
function open(delay = 40) {
  const b = page();
  const stored = b.stored = {};
  b.api.on("POST /api/metadata", c => {
    if (c.body.action === "write") { stored[c.body.filename] = c.body.description; return { success: true }; }
    if (/gone/.test(c.body.filename)) return { success: false };
    return { success: true, metadata: { description: stored[c.body.filename] ?? "desc of " + c.body.filename,
      regions: [{ class_name: "box of " + c.body.filename, cx: .5, cy: .5, w: .1, h: .1, confirmed: true }], flag: null } };
  });
  b.api.on("/api/is_animated/a.jxl", { animated: false });
  b.api.on("/api/is_animated/b.jxl", { animated: false });
  const real = b.window.fetch;
  b.window.fetch = async (url, init) => {
    const body = init && init.body ? JSON.parse(init.body) : {};
    if (url === "/api/metadata" && body.action === "read")
      await b.tick(typeof delay === "function" ? delay(body.filename) : delay);
    return real(url, init);
  };
  return b;
}
const type = (b, text) => b.run(`document.getElementById("meta_desc").value = ${JSON.stringify(text)}; triggerAutosave()`);
const desc = b => b.document.getElementById("meta_desc").value;
const writes = b => b.api.find("/api/metadata", "POST").filter(c => c.body.action === "write")
  .map(c => [c.body.filename, c.body.description, c.body.regions.map(r => r.class_name).join()]);

test("a waiting edit goes to its own file, and nothing goes to the one opening", async () => {
  const b = open();
  b.run(`selectFile("a.jxl")`); await b.tick(80);
  type(b, "typed on a");
  b.run(`selectFile("b.jxl")`);
  assert.ok(b.document.getElementById("meta_desc").disabled, "locked while b loads");
  type(b, "typed while b loads");
  await b.tick(1100);
  assert.deepEqual(writes(b), [["a.jxl", "typed on a", "box of a.jxl"]]);
  assert.equal(desc(b), "desc of b.jxl");
  assert.ok(!b.document.getElementById("meta_desc").disabled);
  type(b, "typed on b"); await b.tick(1000);
  assert.deepEqual(writes(b).at(-1), ["b.jxl", "typed on b", "box of b.jxl"]);
});

test("the last file picked is the one that opens, whatever answers first", async () => {
  const b = open(fn => (fn === "b.jxl" ? 90 : 20));
  b.run(`selectFile("a.jxl")`); await b.tick(50);
  type(b, "typed on a");
  b.run(`selectFile("b.jxl"); selectFile("c.jxl")`);
  await b.tick(160);
  assert.equal(b.run("window.currentFile"), "c.jxl");
  assert.equal(desc(b), "desc of c.jxl");
  assert.equal(b.run("currentRegions[0].class_name"), "box of c.jxl");
});

test("a file whose metadata can't be read gets no other file's", async () => {
  const b = open(5);
  b.run(`selectFile("a.jxl")`); await b.tick(40);
  b.run(`selectFile("gone.jxl")`); await b.tick(40);
  assert.equal(desc(b), "");
  type(b, "x"); await b.tick(1000);
  assert.deepEqual(writes(b), []);
});

test("a picture's late answer does not fill the top of what another mode opened since", async () => {
  const b = open(fn => (fn === "a.jxl" ? 80 : 10));
  b.run(`registerMediaMode({ id: "fake", centreId: "none", controlsTab: "main" });
         selectFile("a.jxl"); window.currentFile = "book.epub"; setMediaMode("fake"); refreshSelectionUI()`);
  await b.tick(150);
  assert.equal(desc(b), "desc of book.epub");
  assert.equal(b.run("currentRegionsFile"), "book.epub");
});

test("reopening a file waits for its save, so the edit is shown and not undone", async () => {
  const b = open(5);
  b.run(`selectFile("a.jxl")`); await b.tick(40);
  type(b, "typed on a");
  b.run(`selectFile("a.jxl")`); await b.tick(60);
  assert.equal(desc(b), "typed on a");
});

test("a failed save says so", async () => {
  const b = open(5);
  b.run(`selectFile("a.jxl")`); await b.tick(40);
  b.api.on("POST /api/metadata", { success: false });
  b.run(`window.__toasts = []; showToast = m => window.__toasts.push(m)`);
  type(b, "typed"); await b.tick(1000);
  assert.match(b.val("window.__toasts").join(), /a\.jxl/);
  assert.doesNotMatch(b.document.getElementById("save_indicator").innerText, /Saved/);
});

test("an action's late result is stored to the file it ran on", async () => {
  const b = open(5);
  b.run(`selectFile("a.jxl")`); await b.tick(40);
  b.run(`selectFile("b.jxl")`); await b.tick(40);
  b.run(`applyAiResult({ description: "found", regions: [{ class_name: "cat" }] }, "a.jxl")`);
  await b.tick(60);
  assert.deepEqual(writes(b), [["a.jxl", "desc of a.jxl\n\nfound", "box of a.jxl,cat"]]);
  assert.equal(desc(b), "desc of b.jxl");
});

test("a video's waiting track edit goes to that video; the next one keeps its tracks", async () => {
  const b = open(5);
  const track = n => ({ id: n, label: n, class_name: n, confirmed: false, keyframes: [{ t: 0, cx: .5, cy: .5, w: .1, h: .1 }] });
  b.api.on("GET /api/video_tracks/a.mp4", { success: true, tracks: [track("ann")] });
  b.api.on("GET /api/video_tracks/b.mp4", { success: true, tracks: [track("bob")] });
  b.run(`selectFile("a.mp4")`); await b.tick(40);
  b.run(`vtOverlay.confirm("ann"); selectFile("b.mp4")`); await b.tick(600);
  const sent = b.api.find("/api/video_tracks/", "POST");
  assert.deepEqual(sent.map(c => [c.path, c.body.tracks.map(t => [t.id, t.confirmed]).join()]),
    [["/api/video_tracks/a.mp4", "ann,true"]]);
});

test("an open file whose details can't be read is named, not called no file", async () => {
  const b = open(0);
  const note = () => b.document.querySelector("#editor_panel > .editor-idle-note").textContent;
  b.run(`selectFile("gone.jxl")`); await b.tick(40);
  assert.ok(b.document.getElementById("editor_panel").classList.contains("editor-idle"));
  assert.match(note(), /gone\.jxl/);
  b.run(`setEditorEnabled(false)`);
  assert.equal(note(), "No file selected");
});
