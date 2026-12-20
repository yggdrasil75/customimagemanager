// The picked show in the editor's top: its title and plot, saved alone.
const { page, test, assert, skipUnless } = require("cim");
const MOD = "tv";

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

test("a TV show: its plot, saved alone", { skip: skipUnless(MOD) }, async () => {
  const b = await open();
  const SHOW = { rel_path: "tv/S (2001)", title: "S", year: 2001, seasons: 1, episodes: 1 };
  b.api.on("/api/tv/status", { success: true, shows: 1, episodes: 1, state: {} });
  b.api.on("/api/tv/shows", { success: true, shows: [SHOW] });
  b.api.on("/api/tv/seasons", { success: true, show: SHOW, seasons: [] });
  b.api.on("/api/tv/edit/show", { success: true, show: SHOW.rel_path, fields: { title: "S", year: 2001, plot: "About." } });
  b.api.on("POST /api/tv/edit/show/save", { success: true, show: SHOW.rel_path });
  b.run(`setPane("tv")`);
  await b.tick(30);
  b.document.querySelector("#tv_list .tv-show").click();
  await b.tick(50);
  assert.ok(shown(b));
  assert.equal(title(b), "S (2001)");
  assert.equal(field(b, "plot").value, "About.");
  await type(b, "plot", "New plot");
  assert.deepEqual(b.api.last("/api/tv/edit/show/save", "POST").body,
    { show: SHOW.rel_path, patch: true, fields: { plot: "New plot" } });
  assert.equal(b.document.querySelector('#tv_edit_form [data-tvk="plot"]').value, "New plot", "the TV tab follows");
  b.run(`setPane("gallery")`);
  assert.ok(!shown(b), "back in the gallery the photo is what shows");
  b.run(`setPane("tv")`);
  assert.ok(shown(b));
  photoUntouched(b);
});
