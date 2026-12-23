// Loads the REAL rendered app page (tests/js/_app.html, written by
// tests/test_frontend.py from Flask's `/`) into jsdom, evaluates the real
// static/*.js in the page's <script> order, and stubs the two things jsdom
// lacks: <canvas> 2D contexts and fetch(). fetch is routed to an in-memory
// API stub so every call is recorded and any response can be scripted.
// Boot-time GET responses default to what the real server returned
// (_api_snapshot.json), so the page boots against the backend's actual shapes.
// boot({modules: true | ["people", ...]}) also evaluates enabled modules' JS.
const fs = require("fs"), path = require("path"), vm = require("vm");
const { JSDOM } = require("jsdom");

const ROOT = path.resolve(__dirname, "..", "..");
const HTML = path.join(__dirname, "_app.html");
const SNAP = path.join(__dirname, "_api_snapshot.json");
const MODS = path.join(__dirname, "_module_assets.json");

function readJson(p, dflt) { try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return dflt; } }

/** @brief Enabled modules' JS assets: [{module_id, url, file}] in load order. */
function moduleAssets() {
  const m = readJson(MODS, { assets: [], dirs: {} });
  return (m.assets || []).filter(a => a.kind !== "css" && !a.url.startsWith("/static/vendor/"))
    .map(a => {
      if (a.url.startsWith("/static/"))            // a core static file a module pulls in
        return { module_id: a.module_id, url: a.url, file: path.join(ROOT, a.url.slice(1)) };
      const rel = a.url.replace(`/modules/${a.module_id}/static/`, "");
      const dir = m.dirs[a.module_id] || path.join(ROOT, "modules", a.module_id);
      return { module_id: a.module_id, url: a.url, file: path.join(dir, "static", rel) };
    });
}
/** @brief The enabled modules' declared UI (host.add_button & co), as /api/module_ui served it. */
function moduleUi() { return (readJson(SNAP, {})["/api/module_ui"]) || {}; }
function hasModule(id) {
  return moduleAssets().some(a => a.module_id === id)
    || Object.values(moduleUi()).some(list => (list || []).some(e => e.module_id === id));
}

function makeApi() {
  const calls = [];
  const routes = {};            // "METHOD /api/x" or "/api/x" -> object | fn(url, init)
  const defaults = {
    "/api/state": { classes: ["object"], available_models: [], brand_name: "T", search_quick_filters: [] },
    "/api/folders": { success: true, folders: [{ path: "/", count: 0 }] },
    "/api/list": { success: true, files: [], total: 0, page: 0, page_size: 200 },
    "/api/review_list": { success: true, total: 0, items: [], counts: {} },
    "/api/box_labels": { success: true, labels: [] },
    "/api/auth/me": { user: { username: "t", is_admin: true, features: {} }, csrf: "x" },
    "/api/auth/config": { enabled: false, mode: "local" },
    "/api/modules": { success: true, modules: [], settings_tabs: [] },
    "/api/module_assets": { success: true, assets: [], js: [], css: [] },
    "/api/features": { success: true },
    "/api/metadata": { success: true, metadata: { tags: [], description: "", regions: [] } },
    "/api/books/sync": { success: true, progress: { locator: "", percent: 0, updated: 0 }, bookmarks: [] },
  };
  Object.assign(defaults, readJson(SNAP, {}));   // real server shapes win
  const api = {
    calls,
    on(key, val) { routes[key] = val; return api; },
    reset() { calls.length = 0; for (const k in routes) delete routes[k]; },
    find(pathPrefix, method) {
      return calls.filter(c => c.path.startsWith(pathPrefix) && (!method || c.method === method));
    },
    last(pathPrefix, method) { const f = api.find(pathPrefix, method); return f[f.length - 1]; },
    fetch(url, init = {}) {
      // a closed page's late timers must not get answers: their code would run with
      // no document (an error the test runner pins on whichever test is current)
      if (api.closed) return new Promise(() => { });
      const u = new URL(String(url), "http://t/");
      const method = (init.method || "GET").toUpperCase();
      let body = init.body;
      if (typeof body === "string") { try { body = JSON.parse(body); } catch { } }
      const call = { url: String(url), path: u.pathname, query: Object.fromEntries(u.searchParams), method, body };
      calls.push(call);
      let r = routes[`${method} ${u.pathname}`] ?? routes[u.pathname] ?? defaults[u.pathname];
      if (typeof r === "function") r = r(call);
      if (r === undefined) r = { success: true };
      const status = r && r.__status || 200;
      const text = JSON.stringify(r);
      return Promise.resolve({
        ok: status < 400, status, headers: { get: () => "application/json" },
        json: () => Promise.resolve(JSON.parse(text)),
        text: () => Promise.resolve(text),
        blob: () => Promise.resolve(new Blob([text])),
      });
    },
  };
  return api;
}

function stubCanvas(window) {
  const noop = () => { };
  const ctx = new Proxy({}, {
    get: (t, k) => {
      if (k === "measureText") return () => ({ width: 10 });
      if (k === "getImageData") return () => ({ data: new Uint8ClampedArray(4) });
      if (k === "canvas") return {};
      return typeof t[k] === "undefined" ? noop : t[k];
    }, set: () => true,
  });
  window.HTMLCanvasElement.prototype.getContext = () => ctx;
  window.HTMLCanvasElement.prototype.toDataURL = () => "data:,";
}

/** @brief boot({url}) -> {window, document, api, run(js)}. */
function boot(opts = {}) {
  if (!fs.existsSync(HTML)) throw new Error("tests/js/_app.html missing - run via pytest (tests/test_frontend.py) or ./run_tests.sh");
  const html = fs.readFileSync(HTML, "utf8");
  const scripts = [...html.matchAll(/<script src="([^"]+)"><\/script>/g)].map(m => m[1])
    .filter(s => s.startsWith("/static/") && !s.includes("/vendor/"));
  const api = makeApi();
  const dom = new JSDOM(html.replace(/<script[^>]*src=[^>]*><\/script>/g, ""), {
    url: opts.url || "http://t/",
    runScripts: "outside-only", pretendToBeVisual: true,
  });
  const { window } = dom;
  window.fetch = api.fetch;
  window.THREE = {};                       // vendor three.js not loaded
  window.alert = () => { }; window.confirm = () => true; window.prompt = () => opts.prompt ?? null;
  window.scrollTo = () => { }; window.requestAnimationFrame = fn => window.setTimeout(fn, 0);   // cleared with the window
  window.ResizeObserver = class { observe() { } disconnect() { } unobserve() { } };
  window.IntersectionObserver = opts.IntersectionObserver || class { observe() { } disconnect() { } unobserve() { } };
  window.URL.createObjectURL = () => "blob:x"; window.URL.revokeObjectURL = () => { };
  window.HTMLMediaElement.prototype.play = () => Promise.resolve();
  window.HTMLMediaElement.prototype.pause = () => { };
  stubCanvas(window);
  const ctx = dom.getInternalVMContext();
  const run = (code, name = "inline") => vm.runInContext(code, ctx, { filename: name });
  const errors = [];
  // the page's strings (inline scripts don't run here): what globals.js _t() reads
  const i18n = html.match(/window\.CIM_I18N=(\{.*?\});window\.CIM_MODULE_ASSETS=/s);
  window.CIM_I18N = i18n ? JSON.parse(i18n[1]) : {};
  for (const s of scripts) {
    const p = path.join(ROOT, s);
    try { run(fs.readFileSync(p, "utf8"), s); }
    catch (e) { errors.push(`${s}: ${e && e.stack || e}`); }
  }
  if (opts.modules) {
    const want = opts.modules === true ? null : new Set(opts.modules);
    for (const a of moduleAssets()) {
      if (want && !want.has(a.module_id)) continue;
      if (!a.file || !fs.existsSync(a.file)) { errors.push(`${a.url}: asset file not found`); continue; }
      try { run(fs.readFileSync(a.file, "utf8"), a.url); }
      catch (e) { errors.push(`${a.url}: ${e && e.stack || e}`); }
    }
  }
  const tick = (ms = 0) => new Promise(r => setTimeout(r, ms));
  /** @brief val(): like run() but returns a plain-realm copy, so node's strict
   *  deepEqual doesn't trip over jsdom-realm Array/Object prototypes.
   */
  const val = (code, name) => JSON.parse(JSON.stringify(run(code, name)));
  return { window, document: window.document, api, run, val, errors, tick, dom };
}

module.exports = { boot, makeApi, moduleAssets, moduleUi, hasModule };