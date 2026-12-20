// The open file stays in the editor's top in 360 mode.
const { page, test, assert, hasModule } = require("cim");
const NEED = ["panorama"];
const skip = NEED.every(hasModule) ? false : `needs ${NEED}`;

/** @brief A page with the module's API; every file's description names it. */
function open() {
  const b = page({ modules: NEED });
  b.api.on("POST /api/metadata", c => c.body.action === "read"
    ? { success: true, metadata: { description: "desc of " + c.body.filename, regions: [], flag: null } }
    : { success: true });
  b.api.on("/api/is_animated/photo.jxl", { animated: false });
  return b;
}
/** @brief What the top shows: the description, or null while it says no file is open. */
const top = b => (b.document.getElementById("editor_panel").classList.contains("editor-idle")
  ? null : b.document.getElementById("meta_desc").value);

test("360 mode shows the viewer's own file: the top keeps it",
  { skip }, async () => {
    const b = open();
    await b.tick(50);
    b.run(`selectFile("photo.jxl")`);
    await b.tick(50);
    b.run(`setMediaMode("pano")`);
    await b.tick(30);
    assert.equal(top(b), "desc of photo.jxl");
  });
