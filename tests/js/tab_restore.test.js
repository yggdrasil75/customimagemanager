// ?tab= survives a refresh for module tabs too (static/init.js _restorePendingPane):
// a module tab is not registered yet when init.js reads the URL, so it used to fall
// back to Gallery and strip the param. It now waits for the tab to register.
const { page, test, assert } = require("cim");

function pane(b, id) {
  const d = b.document.createElement("div"); d.id = id; d.className = "hidden"; b.document.body.appendChild(d);
}

test("a module tab named in ?tab= is restored once it registers, and keeps the param", async () => {
  const b = page({ url: "http://t/?tab=faces" });
  pane(b, "faces_pane");
  await b.tick(5);
  assert.match(b.window.location.search, /tab=faces/, "the startup Gallery pass leaves ?tab= alone");
  b.run(`window.__shown = 0; registerLeftTab({ id: "faces", label: "People", onShow: () => { window.__shown++; } });`);
  await b.tick(5);
  assert.equal(b.run("currentPane"), "faces");
  assert.equal(b.run("window.__shown"), 1, "onShow runs once");
  assert.ok(!b.document.getElementById("faces_pane").classList.contains("hidden"));
  assert.ok(b.document.getElementById("gallery_pane").classList.contains("hidden"));
  assert.match(b.window.location.search, /tab=faces/);
});

test("a tab declared first and given onShow later still runs onShow", async () => {
  const b = page({ url: "http://t/?tab=faces" });
  pane(b, "faces_pane");
  b.run(`registerLeftTab({ id: "faces", label: "People" });`);   // Python declaration
  await b.tick(5);
  assert.equal(b.run("currentPane"), "faces");
  b.run(`window.__shown = 0; registerLeftTab({ id: "faces", onShow: () => { window.__shown++; } });`);   // module JS
  assert.equal(b.run("window.__shown"), 1);
});

test("clicking another tab first cancels the pending one", async () => {
  const b = page({ url: "http://t/?tab=faces" });
  pane(b, "faces_pane");
  await b.tick(2);
  b.run(`setPane("albums")`);
  b.run(`registerLeftTab({ id: "faces", label: "People" });`);
  await b.tick(5);
  assert.equal(b.run("currentPane"), "albums");
  assert.match(b.window.location.search, /tab=albums/);
});

test("a tab that never registers is dropped from the URL", async () => {
  const b = page({ url: "http://t/?tab=nope&page=2" });
  // given up after sign-in has answered and the page has loaded: wait for that, not a fixed time
  for (let i = 0; i < 100 && /tab=/.test(b.window.location.search); i++) await b.tick(10);
  assert.equal(b.run("currentPane"), "gallery");
  assert.doesNotMatch(b.window.location.search, /tab=/);
  assert.match(b.window.location.search, /page=2/, "the rest of the URL is kept");
});