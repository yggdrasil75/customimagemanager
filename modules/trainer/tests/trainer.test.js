// The trainer's validation boxes on the web page: drawn by the core overlay (the module's
// "trainer" provider, from the server's last validation run), never by a canvas hook of
// the module's own; the Show checkbox is that overlay layer's toggle.
const fs = require("fs"), path = require("path");
const { page, test, assert } = require("cim");

const TRAINER_JS = fs.readFileSync(path.join(__dirname, "..", "static", "trainer.js"), "utf8");
const SERVICE = `window.CIM_MODULE_UI = { client_services: [{ name: "overlay", url: "/api/overlay", items: "items" }] };`;
const PROVIDERS = [{ name: "boxes", label: "Boxes", layer: 0 }, { name: "trainer", label: "Validation", layer: 20 }];
const rect = (box, tone, line, dash, label) => ({ shape: "rect", box, tone, line, dash, fill: 0, label,
  label_at: "above", ink: "ink_dark", caption: "", hover: "", provider: "trainer", layer: 20 });
const ITEMS = [rect([.1, .1, .2, .2], "danger", "heavy", "solid", "MISSED cat"),
               rect([.5, .5, .2, .2], "ok", "normal", "dashed", "cat 0.90 IoU 0.95")];

function boot() {
  const b = page();
  b.run(SERVICE);
  b.run(TRAINER_JS, "trainer.js");
  b.run(`(function(){
    const log = [];
    window.__log = log;
    window.__ctx = new Proxy({}, {
      get(t, k) { if (k === 'measureText') return () => ({ width: 10 }); if (k in t) return t[k];
        return (...a) => { log.push([k, ...a]); }; },
      set(t, k, v) { t[k] = v; log.push(['set', k, v]); return true; },
    });
    HTMLCanvasElement.prototype.getContext = () => __ctx;
    const old = document.getElementById('media_canvas'); if (old) old.replaceWith(old.cloneNode(true));
    const v = makeViewer('');
    const p = v.canvas.parentElement;
    Object.defineProperty(p, 'clientWidth', { value: 200, configurable: true });
    Object.defineProperty(p, 'clientHeight', { value: 100, configurable: true });
    v.imgObj.src = 'data:,'; v.imgObj.width = 200; v.imgObj.height = 100;
    const t = document.getElementById('toggle_regions'); if (t) t.checked = true;
    window.__viewer = v; window.drawCanvas = () => v.drawCanvas();
  })()`);
  b.api.on("GET /api/overlay/x.jxl", { success: true, providers: PROVIDERS, items: ITEMS });
  return b;
}

test("trainer.js registers no canvas overlay and draws nothing itself", () => {
  const b = page();
  const before = b.val("window.canvasOverlays.length");
  b.run(TRAINER_JS, "trainer.js");
  assert.equal(b.val("window.canvasOverlays.length"), before);
  assert.doesNotMatch(TRAINER_JS, /registerCanvasOverlay|strokeRect|setLineDash/);
});

test("the viewer draws the validation boxes in the theme's tones; Show toggles the layer", async () => {
  const b = boot();
  b.run(`window.currentFile = "x.jxl"; __viewer.drawCanvas();`);
  await b.tick(60);
  b.run(`__log.length = 0; __viewer.drawCanvas();`);
  let log = b.val("__log");
  assert.ok(log.some(e => e[0] === "set" && e[1] === "strokeStyle" && e[2] === "#ef4444"), "missed in danger");
  assert.ok(log.some(e => e[0] === "set" && e[1] === "strokeStyle" && e[2] === "#22c55e"), "matched in ok");
  assert.deepEqual(log.filter(e => e[0] === "fillText").map(e => e[1]), ["MISSED cat", "cat 0.90 IoU 0.95"]);
  b.run(`trShowToggle(false); __log.length = 0; __viewer.drawCanvas();`);
  assert.equal(b.val(`cimOverlay.hidden.has("trainer")`), true);
  assert.equal(b.val("__log").filter(e => e[0] === "fillText").length, 0);
  b.run(`trShowToggle(true)`);
  assert.equal(b.val(`cimOverlay.hidden.has("trainer")`), false);
});

test("a new validation run asks the open file's overlay again", async () => {
  const b = boot();
  b.run(`window.currentFile = "x.jxl"; __viewer.drawCanvas();`);
  await b.tick(60);
  b.run(`trRedraw()`);
  await b.tick(60);
  assert.equal(b.api.find("/api/overlay/x.jxl", "GET").length, 2);
});

test("with the boxes module off the server says no Snap: the Snap buttons are hidden", async () => {
  const b = page();
  b.run(TRAINER_JS, "trainer.js");
  b.run(`(function(){
    const need = { tr_set_select: 'select', tr_val_source: 'select', tr_val_summary: 'div', tr_val_list: 'div',
                   tr_val_snapall: 'button', tr_set_count: 'span' };
    for (const id in need) if (!document.getElementById(id)) {
      const el = document.createElement(need[id]); el.id = id; document.body.appendChild(el); }
    document.getElementById('tr_set_select').innerHTML = '<option value="S">S</option>';
    document.getElementById('tr_val_source').innerHTML = '<option value="set">set</option>';
  })()`);
  b.api.on("/api/trainer/set", { success: true, items: [], files: [] });
  b.api.on("/api/trainer/runs", { success: true, runs: [] });
  const reply = snap => ({ success: true, run: "r", added_new: [], snap,
    summary: { f1: 1, precision: 1, recall: 1, mean_iou: 1, counts: {} },
    images: [{ rel_path: "a.jxl", thumb: "", is_new: false, mean_iou: 1, counts: {}, boxes: [] }] });
  const snapButtons = () => [...b.document.querySelectorAll("#tr_val_list button")]
    .filter(x => /trSnap\(/.test(x.getAttribute("onclick") || "")).length;
  try { b.run(`trOnSetChange()`); } catch (e) { /* the grid may lack its pane here */ }
  b.api.on("POST /api/trainer/validate", reply(false));
  await b.run(`trValidate()`);
  await b.tick(20);
  assert.equal(snapButtons(), 0);
  assert.ok(b.document.getElementById("tr_val_snapall").classList.contains("hidden"));
  b.api.on("POST /api/trainer/validate", reply(true));
  await b.run(`trValidate()`);
  await b.tick(20);
  assert.equal(snapButtons(), 1);
  assert.ok(!b.document.getElementById("tr_val_snapall").classList.contains("hidden"));
});

test("the summary chips use the overlay tones the server names, never a color of their own", async () => {
  const b = page();
  b.run(TRAINER_JS, "trainer.js");
  b.run(`(function(){
    for (const [id, tag] of [['tr_set_select', 'select'], ['tr_val_source', 'select'], ['tr_val_summary', 'div'],
                             ['tr_val_list', 'div'], ['tr_set_count', 'span']])
      if (!document.getElementById(id)) { const el = document.createElement(tag); el.id = id; document.body.appendChild(el); }
    document.getElementById('tr_set_select').innerHTML = '<option value="S">S</option>';
    document.getElementById('tr_val_source').innerHTML = '<option value="set">set</option>';
  })()`);
  b.api.on("/api/trainer/set", { success: true, items: [], files: [] });
  b.api.on("/api/trainer/runs", { success: true, runs: [] });
  try { b.run(`trOnSetChange()`); } catch (e) { /* the grid may lack its pane here */ }
  b.api.on("POST /api/trainer/validate", { success: true, run: "r", added_new: [], snap: true,
    tones: { correct: "ok", dropped: "danger", dup_gt: "accent3" },
    summary: { f1: .5, precision: .5, recall: .5, mean_iou: .5, added_wrong_class: 1,
               counts: { correct: 2, dropped: 1, dup_gt: 1 } },
    images: [{ rel_path: "a.jxl", thumb: "", is_new: false, mean_iou: 1, counts: {}, boxes: [] }] });
  await b.run(`trValidate()`);
  await b.tick(20);
  const chips = [...b.document.querySelectorAll("#tr_val_summary .tr-chip, #tr_val_list .tr-chip")];
  assert.deepEqual(chips.map(c => c.className.replace("tr-chip ", "")),
    ["tr-tone-ok", "tr-tone-danger", "tr-tone-accent3", "tr-tone-danger", "tr-tone-ok"]);
  assert.ok(chips.every(c => !c.getAttribute("style")), "no inline colors");
  assert.doesNotMatch(TRAINER_JS, /#[0-9a-f]{6}\b/i);
});
