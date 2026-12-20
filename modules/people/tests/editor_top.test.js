// The open person in the editor's top: their tags and notes, in step with the Person tab.
const { page, test, assert, skipUnless } = require("cim");
const MOD = "people";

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

test("a person: their notes and tags, in step with the Person tab", { skip: skipUnless(MOD) }, async () => {
  const b = await open();
  b.api.on("/api/persons/7", { success: true, person: { name: "Ann", bio: { notes: "n" }, lists: { tags: ["a"] },
    relationships: {}, appearances: [] }, bio_fields: ["notes"], list_fields: ["tags"], body_fields: [] });
  b.api.on("/api/persons/directory", { people: [] });
  b.api.on("/api/persons/7/tag_suggestions", { success: true, suggestions: [], image_total: 0 });
  b.api.on("POST /api/persons/7/field", { success: true });
  b.run(`window.personView = {open: () => setMediaMode("person")}; openPerson(7)`);
  await b.tick(60);
  assert.equal(title(b), "Ann");
  assert.equal(field(b, "notes").value, "n");
  await type(b, "notes", "notes");
  assert.deepEqual(b.api.last("/api/persons/7/field", "POST").body, { section: "bio", key: "notes", value: "notes" });
  assert.equal(b.document.querySelector('[data-bio="notes"]').value, "notes");
  await type(b, "tags", "a, b");
  assert.deepEqual(b.api.last("/api/persons/7/field", "POST").body, { section: "list", key: "tags", value: ["a", "b"] });
  b.run(`addPersonListItems(7, "tags", "c")`);
  await b.tick(40);
  assert.equal(field(b, "tags").value, "a, b, c", "a chip added in the Person tab");
  assert.equal(field(b, "notes").value, "notes");
  b.run(`setMediaMode("image")`);
  assert.ok(!shown(b));
  photoUntouched(b);
});
