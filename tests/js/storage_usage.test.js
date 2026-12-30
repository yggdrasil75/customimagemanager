// Settings > Storage: every disk shows what it holds, its free space and its target.
const { page, test, assert } = require("cim");

const GB = 1e9;
const STATUS = { success: true, run: { phase: "idle" }, tiers: [], media: { path: "media", files: 3, bytes: 40 * GB, parts: [] },
  usage: { total: 40 * GB, drive: { total: 126 * GB, used: 124 * GB, free: 2 * GB }, outside: 84 * GB, at: 1 } };

const part = (id, label, bytes, shade) => ({ id, label, shade: shade || ["#000000", 0], bytes: bytes * GB, files: 1 });
const group = (id, label, color, ...parts) => ({ id, label, color, parts, files: parts.length,
  bytes: parts.reduce((a, p) => a + p.bytes, 0) });
const RED = { role: "danger", shade: 500, base: "#ef4444" };
const FULL = { ...STATUS, disks: [
  { name: "media/", path: "media", files: 3, bytes: 40 * GB, target: null, over: null, drive: STATUS.usage.drive,
    groups: [group("system", "System", { role: "gray", shade: 400, base: "#9ca3af" }, part("upload_spool", "Upload spool", 40))] },
  { name: "nvme", path: "/n", files: 9, bytes: 130 * GB, target: 100 * GB, over: 30 * GB,
    drive: { total: 500 * GB, used: 450 * GB, free: 50 * GB },
    groups: [group("library", "Library", RED, part("section/anime", "Anime", 60, ["#ff8fc7", 50]), part("section/tv", "TV", 40)),
             group("unknown", "Uncategorized", { base: "#a855f7" }, part("unlinked", "Not linked", 30))] }] };

test("every disk lists what it holds", async () => {
  const b = page();
  b.api.on("/api/modules", { modules: [], settings_fields: [], settings_tabs: [], missing_pip: [] });
  b.api.on("/api/user/settings", { success: true, fields: [] });
  b.api.on("/api/tiers", { config: { enabled: false, tiers: [] } });
  b.api.on("/api/tiers/status", FULL);
  await b.tick(20);
  b.run(`CIMAuth.user = {username: "u", is_admin: true, features: {}};`);
  await b.run(`openSettings('storage')`);
  await b.tick(40);
  const [media, nvme] = [...b.document.querySelectorAll("#tiers_status .disk-row")];
  const text = e => e.textContent.replace(/\s+/g, " ");
  assert.match(text(media), /2\.00 GB free of 126 GB.*System 40 GB.*Upload spool 40 GB/);
  assert.doesNotMatch(text(media), /target/);
  assert.match(text(nvme), /30 GB over target.*target 100 GB.*50 GB free of 500 GB.*130 GB/);
  assert.match(text(nvme), /Library 100 GB 2 files ?Anime 60 GB 1 file ?TV 40 GB.*Uncategorized 30 GB.*Not linked 30 GB/);
  const html = nvme.innerHTML;
  assert.match(html, /color-mix\(in srgb, var\(--cim-storage-library, var\(--cim-danger-500, #ef4444\)\), #ff8fc7 50%\)/);
  assert.match(html, /var\(--cim-storage-unknown, #a855f7\)/);
  assert.match(b.document.getElementById("tiers_status").textContent, /Total\s+170 GB/);
  b.run(`stopTiersPoll()`);
});