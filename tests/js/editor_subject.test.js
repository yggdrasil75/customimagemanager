// The editor's top for something that is no file: the core draws the title and fields a
// module hands it, gives back what was typed, and a file opening takes the top back.
const { page, test, assert } = require("cim");

/** @brief A page with a photo open in the editor. */
async function open() {
  const b = page();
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

test("a subject takes the top, saves what is typed when left or replaced, and a file takes it back", async () => {
  const b = await open();
  b.run(`window.saved = []; showEditorSubject({owner: "m", pane: "gallery", kind: "Thing", title: "<b>T</b>", fields: [
    {key: "a", label: "A <i>", value: "d", rows: 3, save: async t => { saved.push(t); return t !== "no"; }}, {key: "b", label: "B", value: "v"}]})`);
  assert.ok(shown(b));
  assert.equal(title(b), "<b>T</b>", "escaped");
  assert.equal(field(b, "a").tagName + field(b, "b").tagName, "TEXTAREAINPUT");
  assert.ok(field(b, "b").readOnly, "nothing to save with: read-only");
  await type(b, "a", "no");
  await type(b, "a", "one");
  await type(b, "a", "one");
  field(b, "a").value = "two";             // not left yet
  b.run(`clearEditorSubject("other")`);
  assert.ok(shown(b), "another module's clear leaves it");
  b.run(`selectFile("photo.jxl")`);
  await b.tick(50);
  assert.deepEqual([...b.window.saved], ["no", "one", "two"]);
  assert.ok(!shown(b));
  photoUntouched(b);
  b.run(`showEditorSubject({owner: "m", pane: "elsewhere", title: "x"}); setPane("review")`);
  assert.ok(!shown(b), "it goes with its left tab");
});
