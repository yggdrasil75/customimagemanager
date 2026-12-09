// Frontend tests for modules/api_docs:
//  * its Settings > Info block (declared in module.py, drawn by the core's module_ui.js)
//    shows where the document and the page are, with a link to /docs;
//  * static/api_docs_page.js, the /docs page's script: it starts Swagger UI on the
//    page's document, and its request interceptor sends the session's CSRF token on
//    changing requests only, without overwriting one the request already has and
//    without breaking when there is no session.
const fs = require("fs"), path = require("path");
const { page, test, assert, skipUnless } = require("cim");
const { moduleUi } = require("harness");
const skip = skipUnless("api_docs");
const PAGE_JS = path.join(__dirname, "..", "static", "api_docs_page.js");

/** @brief A booted app page with the /docs markup and a stand-in SwaggerUIBundle,
 *  then the page script run in it. Returns the page and the options Swagger UI got. */
async function docsPage({ me } = {}) {
  const b = page();
  if (me !== undefined) b.api.on("/api/auth/me", me);
  const el = b.document.createElement("div");
  el.id = "swagger";
  el.dataset.docUrl = "/api/openapi.json";
  b.document.body.appendChild(el);
  const got = [];
  b.window.SwaggerUIBundle = (opts) => { got.push(opts); return { opts }; };
  await b.tick(10);
  b.api.calls.length = 0;                 // the app page's own boot calls (auth.js asks /api/auth/me too)
  b.run(fs.readFileSync(PAGE_JS, "utf8"), "/modules/api_docs/static/api_docs_page.js");
  await b.tick(10);
  return { b, got };
}

test("Settings > Info links the API documentation", { skip }, async () => {
  const sec = (moduleUi().sections || []).find(s => s.module_id === "api_docs" && s.id === "api_docs");
  assert.ok(sec, "the module declares its Info section");
  assert.equal(sec.pane, "info");
  const b = page({ modules: ["api_docs"] });
  assert.deepEqual(b.errors, []);
  let pane = b.document.querySelector('[data-settings-pane="info"]');
  if (!pane) {                            // the Info pane as the settings modal holds it
    pane = b.document.createElement("div");
    pane.dataset.settingsPane = "info";
    b.document.body.appendChild(pane);
  }
  b.api.on(sec.status_url, { success: true, rows: [{ label: "Swagger UI", value: "/docs" },
    { label: "OpenAPI document", value: "/api/openapi.json" }],
    link: { url: "/docs", label: "Open the API documentation" } });
  await b.tick(10);
  b.document.dispatchEvent(new b.window.CustomEvent("cim:settings-tab", { detail: "info" }));
  await b.tick(20);
  assert.ok(b.api.last(sec.status_url, "GET"), "the status view is read");
  const box = pane.querySelector('[data-ui-section="api_docs"]');
  assert.ok(box, "the section is drawn in the Info pane");
  assert.match(box.textContent, /\/api\/openapi\.json/);
  const link = box.querySelector("a[href='/docs']");
  assert.ok(link, "a link to /docs");
  assert.match(link.textContent, /Open the API documentation/);
});

test("the page starts Swagger UI on the server's document", { skip }, async () => {
  const { b, got } = await docsPage();
  assert.equal(got.length, 1, "SwaggerUIBundle called once");
  const o = got[0];
  assert.equal(o.url, "/api/openapi.json");
  assert.equal(o.dom_id, "#swagger");
  assert.equal(o.tryItOutEnabled, false);
  assert.equal(typeof o.requestInterceptor, "function");
  assert.ok(b.window.ui, "the instance is kept on window.ui");
  assert.ok(b.api.last("/api/auth/me", "GET"), "the CSRF token is asked for once");
  assert.equal(b.api.find("/api/auth/me").length, 1);
});

test("changing requests carry the session's CSRF token, reads do not", { skip }, async () => {
  const { got } = await docsPage({ me: { user: { username: "t" }, csrf: "tok-123" } });
  const intercept = got[0].requestInterceptor;
  for (const method of ["POST", "PUT", "PATCH", "DELETE", "post"]) {
    const req = await intercept({ url: "/api/x", method, headers: {} });
    assert.equal(req.headers["X-CSRF-Token"], "tok-123", `${method} gets the token`);
    assert.equal(req.credentials, "same-origin");
  }
  for (const method of ["GET", "HEAD", "OPTIONS", undefined]) {
    const req = await intercept({ url: "/api/x", method, headers: {} });
    assert.equal(req.headers["X-CSRF-Token"], undefined, `${method} has no token`);
    assert.equal(req.credentials, "same-origin");
  }
  const own = await intercept({ url: "/api/x", method: "POST", headers: { "X-CSRF-Token": "mine" } });
  assert.equal(own.headers["X-CSRF-Token"], "mine", "a token the request sets is kept");
  const bare = await intercept({ url: "/api/x", method: "POST" });
  assert.equal(bare.headers["X-CSRF-Token"], "tok-123", "a request without headers gets them");
});

test("no session: requests go out without a token", { skip }, async () => {
  const { got } = await docsPage({ me: { __status: 401, user: null } });
  const req = await got[0].requestInterceptor({ url: "/api/x", method: "POST", headers: {} });
  assert.equal(req.headers["X-CSRF-Token"], undefined);
  assert.equal(req.credentials, "same-origin");
});

test("without Swagger UI or its element the script does nothing", { skip }, async () => {
  const b = page();
  await b.tick(10);
  b.api.calls.length = 0;
  b.run(fs.readFileSync(PAGE_JS, "utf8"), "/modules/api_docs/static/api_docs_page.js");
  await b.tick(5);
  assert.equal(b.window.ui, undefined, "nothing started");
  assert.equal(b.api.find("/api/auth/me").length, 0, "no token asked for a page that is not /docs");
  assert.equal(typeof b.window.CIMApiDocs.csrfInterceptor, "function");
  const el = b.document.createElement("div");
  el.id = "swagger";
  b.document.body.appendChild(el);
  assert.equal(b.window.CIMApiDocs.start(), null, "no SwaggerUIBundle: still nothing");
});