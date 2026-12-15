// The core image overlay (static/viewer.js): any module's draw items drawn on a canvas in
// the theme's tones, and the viewers asking /api/overlay with the state they hold.
const { page, test, assert } = require("cim");

const SERVICE = `window.CIM_MODULE_UI = { client_services: [{ name: "overlay", url: "/api/overlay", items: "items" }] };`;
const REGIONS = `[{class_name:"cat",cx:.5,cy:.5,w:.2,h:.2,confirmed:false},
                  {class_name:"dog",cx:.2,cy:.2,w:.1,h:.1}]`;
const HEART = "M.5 .28C.5 .1 .05 .05 .05 .38C.05 .62 .35 .78 .5 .95C.65 .78 .95 .62 .95 .38C.95 .05 .5 .1 .5 .28Z";

/** @brief A 2D context that records every call ([method, ...args] / ["set", key, value]). */
function recorder(b) {
  b.run(`(function(){
    const log = [], st = {};
    window.__log = log;
    window.__ctx = new Proxy(st, {
      get(t, k) {
        if (k === 'measureText') return () => ({ width: 10 });
        if (k in t) return t[k];
        return (...a) => { log.push([k, ...a]); };
      },
      set(t, k, v) { t[k] = v; log.push(['set', k, v]); return true; },
    });
    HTMLCanvasElement.prototype.getContext = () => __ctx;
  })()`);
}
/** @brief Fill styles in the order fills happened (fill / fillRect), with the alpha then. */
function fills(log) {
  let color = null, alpha = 1; const out = [];
  for (const e of log) {
    if (e[0] === "set" && e[1] === "fillStyle") color = e[2];
    if (e[0] === "set" && e[1] === "globalAlpha") alpha = e[2];
    if (e[0] === "fill" || e[0] === "fillRect") out.push([e[0], color, alpha, e[1]]);
  }
  return out;
}
/** @brief A fresh viewer on the recording canvas, 200 x 100. */
function viewer(b, prefix) {
  b.run(`(function(){
    // a fresh canvas: the page's own viewer keeps its listeners off this one
    const old = document.getElementById(${JSON.stringify(prefix)} + 'media_canvas');
    if (old) old.replaceWith(old.cloneNode(true));
    const v = makeViewer(${JSON.stringify(prefix)});
    const p = v.canvas.parentElement;
    Object.defineProperty(p, 'clientWidth', { value: 200, configurable: true });
    Object.defineProperty(p, 'clientHeight', { value: 100, configurable: true });
    v.imgObj.src = 'data:,'; v.imgObj.width = 200; v.imgObj.height = 100;
    const t = document.getElementById(${JSON.stringify(prefix)} + 'toggle_regions'); if (t) t.checked = true;
    window.__viewer = v;
  })()`);
}

test("draws every shape in the theme's tones, at screen sizes at any zoom", () => {
  const b = page();
  recorder(b);
  b.run(`__log.length = 0; drawOverlay(__ctx, [
    {shape:"rect", box:[.1,.2,.3,.4], tone:"warn", line:"thick", dash:"dashed", fill:0, label:"2?", label_at:"inside",
     ink:"ink", caption:"dog (?)", provider:"boxes", hit:1, region:1},
    {shape:"polyline", points:[[0,0],[1,1]], tone:"accent3", line:"normal", dash:"solid", fill:0, provider:"pose"},
    {shape:"point", at:[.5,.5], radius:3, tone:"accent2", line:"normal", fill:1, opacity:.5, provider:"pose"},
  ], 200, 100, 2, {})`);
  const log = b.val("__log");
  assert.deepEqual(log.find(e => e[0] === "rect").slice(1), [20, 20, 60, 40]);
  assert.ok(log.some(e => e[0] === "set" && e[1] === "strokeStyle" && e[2] === "#f59e0b"));
  assert.ok(log.some(e => e[0] === "set" && e[1] === "lineWidth" && e[2] === 1.5));        // thick 3 at zoom 2
  assert.ok(log.some(e => e[0] === "setLineDash" && e[1].join() === "2.5,2"));
  assert.deepEqual(log.filter(e => e[0] === "fillText").map(e => e[1]), ["2?", "dog (?)"]);
  // the polyline stays open; the point is a filled dot of 3 screen pixels at half opacity
  const closes = log.filter(e => e[0] === "closePath").length;
  assert.equal(closes, 0);
  assert.deepEqual(log.find(e => e[0] === "arc").slice(1, 4), [100, 50, 1.5]);
  assert.deepEqual(fills(log).find(f => f[0] === "fill"), ["fill", "#6366f1", 0.5, "nonzero"]);
});

test("a custom provider's heart around a face and a mask with holes", () => {
  const b = page();
  recorder(b);
  b.run(`__log.length = 0; drawOverlay(__ctx, [
    {shape:"path", d:${JSON.stringify(HEART)}, box:[.4,.2,.2,.4], tone:"danger", fill:.6, line:"normal",
     dash:"solid", fill_rule:"nonzero", glyph:"heart", provider:"hearts", hit:"face-1"},
    {shape:"path", d:"M.1 .1L.9 .1L.9 .9L.1 .9Z M.4 .4L.6 .4L.6 .6L.4 .6Z", tone:"accent", fill:.25,
     fill_rule:"evenodd", line:"thin", dash:"solid", group:"mask", provider:"seg"},
  ], 200, 100, 1, {})`);
  const log = b.val("__log");
  // the heart's first point (.5, .28) of its box, in pixels
  assert.deepEqual(log.find(e => e[0] === "moveTo").slice(1).map(v => +v.toFixed(3)), [100, 31.2]);
  assert.equal(log.filter(e => e[0] === "bezierCurveTo").length, 4);
  assert.deepEqual(fills(log), [["fill", "#ef4444", 0.6, "nonzero"], ["fill", "#3b82f6", 0.25, "evenodd"]]);
  assert.equal(log.filter(e => e[0] === "moveTo").length, 3);                  // the mask's two rings
  // the Masks toggle hides "mask" items, a hidden provider's items go too
  b.run(`__log.length = 0; cimOverlay.toggle("hearts", false); drawOverlay(__ctx, [
    {shape:"path", d:"M0 0L1 1", provider:"hearts", tone:"danger", line:"normal", dash:"solid", fill:0},
    {shape:"path", d:"M0 0L1 1Z", group:"mask", provider:"seg", tone:"accent", line:"normal", dash:"solid", fill:.2}],
    200, 100, 1, {masks: false}); cimOverlay.toggle("hearts", true);`);
  assert.equal(b.val("__log").filter(e => e[0] === "stroke" || e[0] === "fill").length, 0);
});

test("a skeleton-like provider: limbs as segments, keypoints as dots", () => {
  const b = page();
  recorder(b);
  b.run(`__log.length = 0; drawOverlay(__ctx, [
    {shape:"polyline", points:[[.4,.2],[.4,.5]], tone:"accent3", line:"normal", dash:"solid", fill:0, provider:"pose"},
    {shape:"polyline", points:[[.4,.5],[.5,.8]], tone:"accent3", line:"normal", dash:"solid", fill:0, provider:"pose"},
    {shape:"point", at:[.4,.2], radius:3, tone:"accent2", line:"none", dash:"solid", fill:1, opacity:.9, provider:"pose"},
    {shape:"point", at:[.4,.5], radius:3, tone:"accent2", line:"none", dash:"solid", fill:1, opacity:.3, provider:"pose"},
  ], 200, 100, 1, {})`);
  const log = b.val("__log");
  assert.equal(log.filter(e => e[0] === "stroke").length, 2);
  assert.deepEqual(fills(log).map(f => f[2]), [.9, .3]);
  assert.equal(log.filter(e => e[0] === "arc").length, 2);
});

test("colors come from the active theme's --cim-overlay-<tone> variables", () => {
  const b = page();
  const got = b.val(`(function(){
    const c = document.createElement('canvas'); document.body.appendChild(c);
    // a browser inherits the theme's variables from body; jsdom resolves them where set
    c.style.setProperty('--cim-overlay-warn', '#123456');
    return overlayColors(c);
  })()`);
  assert.equal(got.ok, "#22c55e");                     // no variable: the stock tone
  assert.equal(got.warn, "#123456");
});

test("hit test maps a point back to the owner's id", () => {
  const b = page();
  const items = `[{shape:"rect", box:[0,0,1,1], hit:0, region:0, provider:"boxes"},
                  {shape:"rect", box:[.4,.4,.2,.2], hit:1, region:1, provider:"boxes"},
                  {shape:"path", d:"M.8 .8L.9 .9", box:null, hit:"x", provider:"hearts"}]`;
  assert.deepEqual(b.val(`overlayHitAt(${items}, .5, .5)`), { provider: "boxes", hit: 1, region: 1 });
  assert.deepEqual(b.val(`overlayHitAt(${items}, .85, .85)`), { provider: "hearts", hit: "x" });
  assert.deepEqual(b.val(`overlayHitAt(${items}, .1, .1)`).hit, 0);
  // the smallest item wins whatever the order: a box inside another stays reachable
  const outerLast = `[{shape:"rect", box:[.4,.4,.2,.2], hit:1, region:1, provider:"boxes"},
                      {shape:"rect", box:[0,0,1,1], hit:0, region:0, provider:"boxes"}]`;
  assert.equal(b.val(`overlayHitAt(${outerLast}, .5, .5)`).region, 1);
  assert.equal(b.val(`cimOverlay.hitAt(${outerLast}, .9, .9).region`), 0);
});

test("a highlighted item: the selected tone, a heavier line, a stronger fill, its hover caption", () => {
  const b = page();
  recorder(b);
  b.run(`__log.length = 0; drawOverlay(__ctx, [
    {shape:"rect", box:[.1,.1,.2,.2], tone:"accent", line:"normal", dash:"solid", fill:.25, fill_tone:"accent",
     label:"1", ink:"ink", caption:"", hover:"cat", provider:"boxes", hit:0, region:0},
    {shape:"rect", box:[.5,.5,.2,.2], tone:"warn", line:"normal", dash:"dashed", fill:0,
     label:"2", ink:"ink", caption:"", hover:"dog", provider:"boxes", hit:1, region:1},
  ], 200, 100, 1, {highlight: [{region: 0}]})`);
  const log = b.val("__log");
  const strokes = log.filter(e => e[0] === "set" && (e[1] === "strokeStyle" || e[1] === "lineWidth")).map(e => e[2]);
  assert.deepEqual(strokes, ["#10b981", 3, "#f59e0b", 1.5]);
  assert.equal(fills(log).find(f => f[0] === "fill")[2], .4);
  assert.deepEqual(log.filter(e => e[0] === "fillText").map(e => e[1]), ["1", "cat", "2"]);
  // a hit id of another provider
  b.run(`__log.length = 0; drawOverlay(__ctx, [{shape:"point", at:[.5,.5], radius:3, tone:"accent2", fill_tone:"accent2",
    line:"normal", fill:1, provider:"pose", hit:"k1"}], 200, 100, 1, {highlight: [{provider: "pose", hit: "k1"}]})`);
  assert.deepEqual(fills(b.val("__log"))[0].slice(1, 3), ["#6366f1", 1]);
});

test("without an overlay provider nothing is asked and nothing drawn", async () => {
  const b = page();
  recorder(b);
  viewer(b, "");
  b.run(`currentRegions = ${REGIONS}; __log.length = 0; __viewer.drawCanvas();`);
  await b.tick(80);
  assert.equal(b.api.find("/api/overlay").length, 0);
  assert.equal(b.val("__log").filter(e => e[0] === "stroke").length, 0);
});

/** @brief The boxes provider's reply, as a fn for api.on: a rect per region (the file's two
 *  saved ones for a GET), each with its class as `hover`. */
function boxesReply(providers) {
  return call => {
    const regions = call.method === "GET" ? eval(REGIONS) : call.body.context.regions;
    return { success: true, providers: providers || [{ name: "boxes", label: "Boxes", layer: 0 }],
      items: regions.map((r, i) => ({ shape: "rect", box: [r.cx - r.w / 2, r.cy - r.h / 2, r.w, r.h],
        tone: r.confirmed === false ? "warn" : "accent", line: "normal", dash: "solid", fill: 0,
        label: String(i + 1), label_at: "inside", ink: "ink", caption: "", hover: r.class_name,
        hit: i, region: i, provider: "boxes" })) };
  };
}
/** @brief Open x.jxl in the main viewer the way selectFile does: drawn before its metadata
 *  arrives, then with the regions read from the file. */
function openFile(b) {
  b.run(`window.currentFile = "x.jxl"; cimOverlay.forget("x.jxl"); __viewer.drawCanvas();`);
  b.run(`currentRegions = ${REGIONS}; currentRegionsFile = "x.jxl";
         currentRegionsSaved = JSON.stringify(currentRegions); __viewer.drawCanvas();`);
}
/** @brief A mouse event of `type` at canvas pixel (x, y). */
function mouse(b, type, x, y, button) {
  b.run(`(function(){ const e = new MouseEvent(${JSON.stringify(type)}, {button: ${button || 0}, bubbles: true});
    Object.defineProperty(e, 'offsetX', {value: ${x}}); Object.defineProperty(e, 'offsetY', {value: ${y}});
    __viewer.canvas.dispatchEvent(e); })()`);
}

test("a file opens with its saved state at once; hover and selection ask nothing", async () => {
  const b = page();
  b.run(SERVICE);
  recorder(b);
  viewer(b, "");
  b.api.on("GET /api/overlay/x.jxl", boxesReply());
  b.api.on("POST /api/overlay", boxesReply());
  openFile(b);
  await b.tick(80);
  assert.equal(b.api.find("/api/overlay/x.jxl", "GET").length, 1, "the saved state, asked once");
  assert.equal(b.api.find("/api/overlay", "POST").length, 0, "unedited regions are not posted");
  // the popout holds the same state: it draws the same reply without asking
  b.run(`Object.defineProperty(popoutImg, 'naturalWidth', {value: 200}); Object.defineProperty(popoutImg, 'naturalHeight', {value: 100});
         document.getElementById('popout_toggle_regions').checked = true; drawPopout();`);
  assert.equal(b.val("overlayLast('popout').length"), 2);
  // hovering a region highlights it here: the "selected" tone, a heavier line, its class
  b.run(`__log.length = 0; activeRegionIdx = 1; __viewer.drawCanvas();`);
  const log = b.val("__log");
  assert.ok(log.some(e => e[0] === "set" && e[1] === "strokeStyle" && e[2] === "#10b981"));
  assert.ok(log.some(e => e[0] === "set" && e[1] === "lineWidth" && e[2] === 3));
  assert.ok(log.some(e => e[0] === "fillText" && e[1] === "dog"));
  b.run(`for (const i of [0, -1, 1, -1]) { activeRegionIdx = i; __viewer.drawCanvas(); drawPopout(); }`);
  await b.tick(80);
  assert.equal(b.api.find("/api/overlay").length, 1, "hover and selection send nothing");
});

test("an edit posts the regions once for the main viewer and the popout together", async () => {
  const b = page();
  b.run(SERVICE);
  recorder(b);
  viewer(b, "");
  b.api.on("GET /api/overlay/x.jxl", boxesReply());
  b.api.on("POST /api/overlay", boxesReply());
  openFile(b);
  await b.tick(80);
  b.run(`Object.defineProperty(popoutImg, 'naturalWidth', {value: 200}); Object.defineProperty(popoutImg, 'naturalHeight', {value: 100});
         document.getElementById('popout_toggle_regions').checked = true;
         highlightRegionBox = {cx:.5,cy:.5,w:.2,h:.2}; currentRegions[0].confirmed = true; activeRegionIdx = 1;
         __viewer.drawCanvas(); drawPopout(); __viewer.drawCanvas();`);
  await b.tick(80);
  const posts = b.api.find("/api/overlay", "POST");
  assert.equal(posts.length, 1, "one post for the state both viewers hold");
  assert.equal(posts[0].body.filename, "x.jxl");
  assert.equal(posts[0].body.context.regions.length, 2);
  assert.equal(posts[0].body.context.active, undefined, "the selection is not part of the state");
  assert.deepEqual(posts[0].body.context.pinned, { cx: .5, cy: .5, w: .2, h: .2 });
  // the region list's dots take the tone each region is drawn in
  b.run(`renderRegionsList()`);
  const dots = [...b.document.querySelectorAll("#regions_list .cim-ov-dot")].map(d => d.className.match(/cim-ov-(?!dot)\w+/)[0]);
  assert.deepEqual(dots, ["cim-ov-accent", "cim-ov-accent"]);
  // opening the file again asks for its saved state again (it may have changed)
  b.run(`highlightRegionBox = null;`);
  openFile(b);
  await b.tick(80);
  assert.equal(b.api.find("/api/overlay/x.jxl", "GET").length, 2);
  b.run(`highlightRegionBox = null; activeRegionIdx = -1;`);
});

test("the canvas hovers, confirms and deletes through the overlay's hit test", async () => {
  const b = page();
  b.run(SERVICE);
  recorder(b);
  viewer(b, "");
  b.api.on("GET /api/overlay/x.jxl", boxesReply());
  b.api.on("POST /api/overlay", boxesReply());
  openFile(b);
  await b.tick(80);
  // (100, 50) is inside region 0 only; the dog box is region 1 at (40, 20)
  mouse(b, "mousemove", 100, 50);
  assert.equal(b.val("activeRegionIdx"), 0);
  mouse(b, "mousemove", 5, 95);
  assert.equal(b.val("activeRegionIdx"), -1);
  mouse(b, "mousedown", 100, 50, 1);                     // middle click confirms region 0
  assert.equal(b.val("currentRegions[0].confirmed"), true);
  // right after an edit the list is not the current one yet: a click acts on nothing
  mouse(b, "contextmenu", 40, 20);
  assert.equal(b.val("currentRegions.length"), 2);
  await b.tick(80);
  mouse(b, "contextmenu", 40, 20);
  assert.deepEqual(b.val("currentRegions.map(r => r.class_name)"), ["cat"]);
  assert.equal(b.api.find("/api/overlay", "POST").length, 1, "hovering asked nothing");
});

test("layer toggles list the providers while more than one draws", async () => {
  const b = page();
  b.run(SERVICE);
  recorder(b);
  viewer(b, "");
  const two = [{ name: "boxes", label: "Boxes", layer: 0 }, { name: "pose", label: "Pose", layer: 1 }];
  b.api.on("GET /api/overlay/x.jxl", boxesReply(two));
  openFile(b);
  await b.tick(80);
  const boxes = () => [...b.document.querySelectorAll("[data-overlay-layers]")];
  assert.ok(boxes().length >= 2, "the main viewer's and the popout's");
  for (const el of boxes()) {
    assert.ok(!el.classList.contains("hidden"));
    assert.deepEqual([...el.querySelectorAll("label")].map(l => l.textContent.trim()), ["Boxes", "Pose"]);
  }
  b.run(`(function(){ const cb = document.querySelector('[data-overlay-layer="boxes"]'); cb.checked = false;
    cb.dispatchEvent(new Event('change')); })()`);
  assert.equal(b.val(`cimOverlay.hidden.has("boxes")`), true);
  assert.ok(boxes().every(el => !el.querySelector('[data-overlay-layer="boxes"]').checked), "every toggle follows");
  b.run(`__log.length = 0; __viewer.drawCanvas();`);
  assert.equal(b.val("__log").filter(e => e[0] === "stroke").length, 0, "the hidden layer is not drawn");
  b.run(`cimOverlay.toggle("boxes", true)`);
  assert.equal(b.val("cimOverlay.providers().length"), 2);
});

test("one provider: no layer toggles", async () => {
  const b = page();
  b.run(SERVICE);
  recorder(b);
  viewer(b, "");
  b.api.on("GET /api/overlay/x.jxl", boxesReply());
  openFile(b);
  await b.tick(80);
  for (const el of b.document.querySelectorAll("[data-overlay-layers]")) {
    assert.ok(el.classList.contains("hidden"));
    assert.equal(el.children.length, 0);
  }
});

test("the review viewer posts its decisions", async () => {
  const b = page();
  b.run(SERVICE);
  recorder(b);
  viewer(b, "rv_");
  b.api.on("POST /api/overlay", { success: true, items: [] });
  b.run(`__viewer.regions = ${REGIONS}; __viewer.decisions = {0: "deny"}; __viewer.drawCanvas
         ? __viewer.drawCanvas() : __viewer.setRegions(__viewer.regions, __viewer.decisions);`);
  await b.tick(80);
  const call = b.api.last("/api/overlay", "POST");
  assert.deepEqual(call.body.context.decisions, { 0: "deny" });
  assert.equal(call.body.filename, null);
});
