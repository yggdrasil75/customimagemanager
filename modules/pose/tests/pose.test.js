// The pose skeleton on the web page: drawn by the core overlay (the module's "pose"
// provider), never by a canvas hook of the module's own; Pose shows the layer again and
// asks the file's overlay anew.
const fs = require("fs"), path = require("path");
const { page, test, assert } = require("cim");

const POSE_JS = fs.readFileSync(path.join(__dirname, "..", "static", "pose.js"), "utf8");
const SERVICE = `window.CIM_MODULE_UI = { client_services: [{ name: "overlay", url: "/api/overlay", items: "items" }] };`;
const PROVIDERS = [{ name: "boxes", label: "Boxes", layer: 0 }, { name: "pose", label: "Skeleton", layer: 10 }];
const ITEMS = [
  { shape: "polyline", points: [[.4, .2], [.4, .5]], tone: "accent3", line: "normal", dash: "solid", fill: 0,
    opacity: .8, provider: "pose", layer: 10 },
  { shape: "point", at: [.4, .2], radius: 3, tone: "accent2", line: "normal", dash: "solid", fill: 1,
    opacity: .9, provider: "pose", layer: 10 },
  { shape: "point", at: [.4, .5], radius: 3, tone: "accent2", line: "normal", dash: "solid", fill: 1,
    opacity: .8, provider: "pose", layer: 10 },
];

/** @brief The page with pose.js, a recording canvas and a fresh 200 x 100 main viewer. */
function boot() {
  const b = page();
  b.run(SERVICE);
  b.run(POSE_JS, "pose.js");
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

test("pose.js registers no canvas overlay and no Skeleton checkbox of its own", () => {
  const b = page();
  const before = b.val("window.canvasOverlays.length");
  b.run(POSE_JS, "pose.js");
  assert.equal(b.val("window.canvasOverlays.length"), before);
  assert.doesNotMatch(POSE_JS, /registerCanvasOverlay|getContext|strokeStyle|#[0-9a-f]{6}/i);
  assert.equal(b.document.getElementById("toggle_skeleton"), null);
});

test("the viewer draws the skeleton from the overlay reply in the theme's tones", async () => {
  const b = boot();
  b.run(`window.currentFile = "x.jxl"; __viewer.drawCanvas();`);
  await b.tick(60);
  b.run(`__log.length = 0; __viewer.drawCanvas();`);
  const log = b.val("__log");
  assert.ok(log.some(e => e[0] === "set" && e[1] === "strokeStyle" && e[2] === "#0ea5e9"), "limb in accent3");
  assert.ok(log.some(e => e[0] === "set" && e[1] === "fillStyle" && e[2] === "#6366f1"), "keypoints in accent2");
  assert.deepEqual(log.filter(e => e[0] === "arc").map(e => e.slice(1, 3)), [[80, 20], [80, 50]]);
  assert.deepEqual(log.filter(e => e[0] === "moveTo" || e[0] === "lineTo").slice(0, 2).map(e => e.slice(0, 3)),
    [["moveTo", 80, 20], ["lineTo", 80, 50]]);
  // the Skeleton layer toggle hides it
  assert.ok(b.document.querySelector('[data-overlay-layer="pose"]'), "a Skeleton layer toggle");
  b.run(`cimOverlay.toggle("pose", false); __log.length = 0; __viewer.drawCanvas();`);
  assert.equal(b.val("__log").filter(e => e[0] === "arc").length, 0);
});

test("Pose shows the Skeleton layer and asks the file's overlay again", async () => {
  const b = boot();
  b.api.on("POST /api/pose", { success: true, pose: { people: [{ keypoints: [] }] } });
  b.run(`window.currentFile = "x.jxl"; __viewer.drawCanvas();`);
  await b.tick(60);
  b.run(`if (!document.getElementById('btn_pose')) { const x = document.createElement('button');
    x.id = 'btn_pose'; document.body.appendChild(x); }
    cimOverlay.toggle("pose", false);`);
  await b.run(`runPose()`);
  await b.tick(60);
  assert.equal(b.val(`cimOverlay.hidden.has("pose")`), false);
  assert.equal(b.api.find("/api/overlay/x.jxl", "GET").length, 2, "the stored skeleton is asked again");
});
