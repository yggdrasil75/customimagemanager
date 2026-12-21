// The failed-attempts panel sits in Settings > Info, and a row's Block posts its address.
const { page, test, assert } = require("cim");

test("failed attempts show in Settings > Info and can be blocked", async () => {
  const b = page();
  const status = { type: "status", id: "status", url: "/api/remote_access/attempts", poll: null };
  b.api.on("/api/module_ui", { buttons: [], sections: [], left_tabs: [], controls_tabs: [], tile_badges: [], panels: [
    { id: "remote_access_attempts", title: "Attempts", place: "settings:info", feature: null, web: true, order: 100,
      where: { kind: "settings", arg: "info", host: null }, module_id: "remote_access", blocks: [status] }] });
  const block = { label: "Block", url: "/api/remote_access/block", body: { address: "198.51.100.9" }, variant: "danger" };
  b.api.on("/api/remote_access/attempts", { success: true, view: { table: { head: ["Address"],
    rows: [{ cells: ["198.51.100.9"], tone: "warn", actions: [block] }] } } });
  let sent = null;
  b.api.on("POST /api/remote_access/block", c => { sent = c.body; return { success: true, message: "ok" }; });
  await b.tick(60);
  b.document.dispatchEvent(new b.window.CustomEvent("cim:settings-tab", { detail: "info" }));
  await b.tick(80);
  const pane = b.document.querySelector('[data-settings-pane="info"]');
  assert.match(pane.textContent, /198\.51\.100\.9/);
  [...pane.querySelectorAll("button")].find(x => x.textContent.trim() === "Block").click();
  await b.tick(40);
  assert.equal(sent.address, "198.51.100.9");
});