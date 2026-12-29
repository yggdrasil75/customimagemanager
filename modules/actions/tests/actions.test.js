// The actions on the web page (actions.js): the starred actions as one-click buttons and
// the picker (group -> action -> Run, a star) in the Edit tab, the bulk bar and the comic
// reader; every run goes through module_ui's runner with the action's id in the body.
const { page, test, assert, skipUnless } = require("cim");
const skip = skipUnless("actions");

const spec = (id, scope, extra) => ({ id: `act_${id}_${scope}`, label: id, url: "/api/actions/run",
  needs: scope, body: { action: id }, on_done: scope === "file" ? "apply" : "reload", ...extra });
const LIST = {
  success: true, can_star: true,
  groups: [{ id: "boxes", label: "Boxes" }, { id: "image", label: "Image tools" }],
  actions: [
    { id: "core.detect", label: "Detect", group: "boxes", starred: true,
      file: spec("core.detect", "file"), selection: spec("core.detect", "selection") },
    { id: "preset.sepia", label: "Sepia", group: "image", starred: false,
      file: spec("preset.sepia", "file", { on_done: "refile" }), selection: spec("preset.sepia", "selection") },
    { id: "preset.bw", label: "Black & white", group: "image", starred: false,
      file: spec("preset.bw", "file"), selection: spec("preset.bw", "selection") },
    { id: "esrgan.upscale", label: "Upscale", group: "image", starred: true,
      file: { id: "up", label: "Upscale", needs: "file", web_call: "window._upscaleOpened = 'file'" },
      selection: { id: "upb", label: "Upscale", needs: "selection", web_call: "window._upscaleOpened = 'sel'" } },
    { id: "pose.pose", label: "Pose", group: "pose", starred: false, file: null, selection: null },
  ],
  starred: ["core.detect", "esrgan.upscale"],
};

function boot() {
  const b = page({ modules: ["actions"] });
  b.api.on("/api/actions", LIST);
  return b;
}
const $ = (b, id) => b.document.getElementById(id);
// the harness runs no inline handlers (runScripts "outside-only"): run the button's own
// onclick text, `this` being the button, as a click would
function click(b, el) {
  b.window._clicked = el;
  b.run(`(function () { ${el.getAttribute("onclick")} }).call(window._clicked)`);
}
const byText = (el, text) => [...el.querySelectorAll("button")].find(x => x.textContent.trim() === text);
const buttons = el => [...el.querySelectorAll("button")].map(x => x.textContent.trim());

test("the Edit tab shows the starred actions, then the picker of what may run", { skip }, async () => {
  const b = boot();
  b.run(`cimActionsReload()`);
  await b.tick(20);
  const panel = $(b, "actions_panel");
  assert.ok(panel && $(b, "ext_ai_tools").contains(panel));
  const favs = panel.querySelector('[data-actions-favs="file"]');
  assert.deepEqual(buttons(favs), ["Detect", "Upscale"]);
  const selects = panel.querySelectorAll('[data-actions-picker="file"] select');
  // only groups with an action the user may run: no Pose (no buttons)
  assert.deepEqual([...selects[0].options].map(o => o.value), ["boxes", "image"]);
  assert.deepEqual(b.errors, []);
});

test("a starred button runs its action on the open file through /api/actions/run", { skip }, async () => {
  const b = boot();
  b.api.on("POST /api/actions/run", { success: true, description: "found it" });
  b.run(`cimActionsReload()`);
  await b.tick(20);
  b.run(`window.currentFile = currentRegionsFile = "a.jxl"; document.getElementById("meta_desc").value = ""`);
  click(b, byText($(b, "actions_panel"), "Detect"));
  await b.tick(30);
  const call = b.api.last("/api/actions/run", "POST");
  assert.deepEqual(call.body, { filename: "a.jxl", action: "core.detect" });
  assert.equal($(b, "meta_desc").value, "found it", "on_done apply: into the editor");
});

test("the picker runs the picked action; a dialog action opens its dialog", { skip }, async () => {
  const b = boot();
  b.api.on("POST /api/actions/run", { success: true, message: "done" });
  b.run(`cimActionsReload()`);
  await b.tick(20);
  b.run(`window.currentFile = "a.jxl"; cimActionPick("file", "image", null); cimActionPick("file", null, "preset.bw")`);
  const run = [...$(b, "actions_panel").querySelectorAll("button")].find(x => /Run on this file/.test(x.textContent));
  assert.ok(run, buttons($(b, "actions_panel")).join("|"));
  click(b, run);
  await b.tick(30);
  assert.equal(b.api.last("/api/actions/run", "POST").body.action, "preset.bw");
  click(b, byText($(b, "actions_panel"), "Upscale"));
  assert.equal(b.val("window._upscaleOpened"), "file");
});

test("the star saves the user's own list through the user settings", { skip }, async () => {
  const b = boot();
  b.api.on("POST /api/user/settings", { success: true });
  b.run(`cimActionsReload()`);
  await b.tick(20);
  b.run(`cimActionPick("file", "image", null); cimActionPick("file", null, "preset.sepia")`);
  const star = $(b, "actions_panel").querySelector('[data-actions-picker="file"] button');
  assert.equal(star.textContent, "☆");
  click(b, star);
  await b.tick(20);
  assert.deepEqual(b.api.last("/api/user/settings", "POST").body,
                   { actions_favorites: ["core.detect", "esrgan.upscale", "preset.sepia"] });
  b.run(`cimActionStar("core.detect", false)`);
  await b.tick(20);
  assert.deepEqual(b.api.last("/api/user/settings", "POST").body.actions_favorites, ["esrgan.upscale"]);
  // the admin's list applies: no reset; an own list: the reset forgets it
  assert.equal($(b, "actions_panel").querySelector("[data-actions-reset]"), null);
  b.api.on("/api/actions", { ...LIST, own: true });
  b.run(`cimActionsReload()`);
  await b.tick(20);
  click(b, $(b, "actions_panel").querySelector("[data-actions-reset]"));
  await b.tick(20);
  assert.deepEqual(b.api.last("/api/user/settings", "POST").body, { actions_favorites: null });
});

test("the bulk bar runs on the selection; the comic reader on its page or all of them", { skip }, async () => {
  const b = boot();
  b.api.on("POST /api/actions/run", { success: true, done: 2, errors: [] });
  b.run(`cimActionsReload()`);
  await b.tick(20);
  const bulk = $(b, "actions_bulk");
  assert.ok(bulk && /Detect/.test(bulk.textContent));
  b.run(`selectedFiles.clear(); selectedFiles.add("x.jxl"); selectedFiles.add("y.jxl")`);
  click(b, byText(bulk, "Detect"));
  await b.tick(30);
  assert.deepEqual(b.api.last("/api/actions/run", "POST").body.filenames.sort(), ["x.jxl", "y.jxl"]);
  b.run(`window.showComicPage = () => {}; selectedFiles.clear();
         window.comicState = {target: "c", kind: "folder", idx: 1, pages: ["/api/file/c/1.jxl", "/api/file/c/2.jxl"],
                              pageFiles: ["c/1.jxl", "c/2.jxl"]};
         cimActionPick("comic", "image", null)`);
  const sent = async scope => { b.run(`cimActionRun("preset.sepia", "${scope}", null)`); await b.tick(30);
    const { action, ...rest } = b.api.last("/api/actions/run", "POST").body; return [action, rest]; };
  assert.deepEqual(await sent("pages"), ["preset.sepia", { filenames: ["c/1.jxl", "c/2.jxl"] }]);
  assert.deepEqual(await sent("page"), ["preset.sepia", { filename: "c/2.jxl" }]);
  assert.equal($(b, "actions_comic").querySelectorAll("button").length, 2);
});

test("an archive's pages are named by number, for the actions that can run on them", { skip }, async () => {
  const b = boot();
  const read = { id: "ocr.read", label: "Read text", group: "ocr", pages: true, starred: false,
    file: { label: "Read text", url: "/api/actions/run", body: { action: "ocr.read" }, needs: "file", on_done: "apply" },
    selection: { label: "Read text", url: "/api/actions/run", body: { action: "ocr.read" }, needs: "selection" } };
  b.api.on("/api/actions", { ...LIST, groups: [...LIST.groups, { id: "ocr", label: "Text" }], actions: [...LIST.actions, read] });
  b.api.on("POST /api/actions/run", { success: true, done: 1, errors: [] });
  b.run(`cimActionsReload()`);
  await b.tick(20);
  b.run(`window.comicState = {target: "a.cbz", kind: "archive", idx: 3, pages: ["p0", "p1", "p2", "p3"], pageFiles: []};
         window.dispatchEvent(new CustomEvent("cim:comic-open"))`);
  assert.deepEqual([...$(b, "actions_comic").querySelectorAll("select")[0].options].map(o => o.value), ["ocr"]);
  b.run(`cimActionRun("ocr.read", "page", null)`); await b.tick(30);
  assert.deepEqual(b.api.last("/api/actions/run", "POST").body, { action: "ocr.read", comic: "a.cbz", pages: [3] });
  b.run(`cimActionRun("ocr.read", "pages", null)`); await b.tick(30);
  assert.deepEqual(b.api.last("/api/actions/run", "POST").body, { action: "ocr.read", comic: "a.cbz" });
});
