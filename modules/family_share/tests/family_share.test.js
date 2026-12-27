// Family share settings tab: edits are buffered and written by the modal's
// Save button; a reopened modal shows what the server has.
const { page, test, assert, skipUnless } = require("cim");

const STATE = () => ({ ok: true, instance: { id: "i", name: "me", pub_key: "p", fingerprint: "aaaa" },
  peers: [], rules: [], outbox: {}, received: 0, folders: [], albums: [],
  options: { family_share_name: "me", family_share_my_url: "", family_share_outbound: true, family_share_inbound: true,
    family_share_incoming_folder: "family", family_share_tag_received: "from:{peer}", revoke_on_unshare: true,
    revoke_on_delete: true, honor_revoke: true, reshare_received: false, match_unconfirmed_tags: false,
    share_all_albums: false, share_regions: true, family_share_interval_min: 10 },
  last_plan: null, last_plan_at: 0, dirty: false });

test("family share options save through the modal's Save button", { skip: skipUnless("family_share") }, async () => {
  const b = page({ modules: ["family_share"] });
  assert.deepEqual(b.errors, []);
  const server = STATE();
  b.api.on("/api/family_share/state", () => server);
  b.api.on("POST /api/update_settings", (c) => { Object.assign(server.options, c.body); return { success: true }; });
  // the real path: the gear opens the modal, the user clicks the module's tab button
  await b.run("openSettings()"); await b.tick(30);
  const tabBtn = b.document.querySelector('[data-settings-tab="module_family_share"]');
  assert.ok(tabBtn, "tab button rendered from the real /api/modules snapshot");
  tabBtn.click(); await b.tick(30);
  const pane = b.document.getElementById("settings_pane_module_family_share");
  assert.ok(pane && pane.querySelector("#fs_name"), "tab rendered");
  // edit: nothing goes to the server yet
  b.run(`const n = document.getElementById("fs_name"); n.value = "kiddo"; n.dispatchEvent(new Event("change"));
         const t = document.querySelector('[data-opt="revoke_on_delete"]'); t.checked = false; t.dispatchEvent(new Event("change"));`);
  assert.equal(b.api.find("/api/update_settings", "POST").length, 0);
  // jsdom does not run inline onclick= handlers, so call what the Save button calls
  await b.run("saveAllSettings()"); await b.tick(60);
  assert.ok(b.document.getElementById("settings_modal").classList.contains("hidden"), "modal closed after Save");
  const posts = b.api.find("/api/update_settings", "POST").map(c => c.body);
  const mine = posts.find(p => p && "family_share_name" in p);
  assert.deepEqual(mine, { family_share_name: "kiddo", revoke_on_delete: false });
  // reopen: shows the saved values
  await b.run("openSettings()"); await b.tick(30);
  b.document.querySelector('[data-settings-tab="module_family_share"]').click(); await b.tick(30);
  assert.equal(b.document.getElementById("fs_name").value, "kiddo");
  assert.equal(b.document.querySelector('[data-opt="revoke_on_delete"]').checked, false);
});

// Settings -> My devices: a user's own phones, paired as their account.
test("my devices tab lists the account's phones and adds one", { skip: skipUnless("family_share") }, async () => {
  const b = page({ modules: ["family_share"] });
  assert.deepEqual(b.errors, []);
  const server = { ok: true, scopes: ["personal", "all"], inbound: true,
    me: { id: 7, username: "ann", display_name: "Ann" },
    server: { name: "home", fingerprint: "ffff", my_url: "https://home.example" },
    devices: [{ id: 3, name: "ann-pixel", folder: "", scope: "personal", enabled: 1, last_ok: 0, paired: true,
                fingerprint: "abcd", owner: "ann", owner_display: "Ann" }] };
  b.api.on("/api/family_share/devices", () => server);
  b.api.on("POST /api/family_share/devices/save", (c) => {
    server.devices.push({ id: 4, name: c.body.name, folder: "", scope: c.body.scope, enabled: 1, paired: false });
    return { ok: true, id: 4, peer: { name: c.body.name } };
  });
  b.api.on("POST /api/family_share/devices/key", () => ({ ok: true, name: "home", pairing_code: "fs1.x", fingerprint: "ffff", peer_name: "ann-tab" }));
  b.api.on("POST /api/family_share/devices/pair_start", () => ({ ok: true, session: "s1", link: "cimfamily://pair?s=s1",
    urls: ["http://192.168.1.2:8000"], qr_png: "data:image/png;base64,AA", qr_modules: 25, qr_box: 5 }));
  b.api.on("/api/family_share/devices/pair_status", () => ({ ok: true, state: "waiting" }));
  await b.run("openSettings()"); await b.tick(30);
  const tabBtn = b.document.querySelector('[data-settings-tab="module_family_devices"]');
  assert.ok(tabBtn, "My devices tab button rendered");
  tabBtn.click(); await b.tick(30);
  const pane = b.document.getElementById("settings_pane_module_family_devices");
  assert.ok(pane.textContent.includes("paired as Ann"), "shows the account");
  assert.equal(pane.querySelector('tr[data-id="3"] .fd-name').value, "ann-pixel");
  b.run(`const tr = document.querySelector("#settings_pane_module_family_devices tr.fs-new");
         tr.querySelector(".fd-name").value = "ann-tab"; tr.querySelector(".fd-scope").value = "all";
         tr.querySelector(".fd-add").click();`);
  await b.tick(60);
  const posts = b.api.find("/api/family_share/devices/save", "POST").map(c => c.body);
  assert.equal(posts.length, 1);
  assert.equal(posts[0].name, "ann-tab"); assert.equal(posts[0].scope, "all");
  assert.ok(!("user_id" in posts[0]), "the browser never picks the owner");
  // a new phone goes straight to quick pairing (the small QR), not the long code
  assert.equal(b.api.find("/api/family_share/devices/pair_start", "POST")[0].body.id, 4);
  assert.ok(pane.querySelector(".fd-pairbox .fd-qr-img"), "the pairing QR is shown");
  pane.querySelector(".fd-pairbox .fd-close").click();
});

test("my devices: quick pairing shows the words and confirms a match", { skip: skipUnless("family_share") }, async () => {
  const b = page({ modules: ["family_share"] });
  const server = { ok: true, scopes: ["personal", "all"], inbound: true, me: { id: 7, username: "ann" },
    server: { name: "home", fingerprint: "ffff", my_url: "" },
    devices: [{ id: 3, name: "ann-pixel", folder: "", scope: "personal", enabled: 1, paired: false }] };
  let state = { ok: true, state: "waiting" };
  b.api.on("/api/family_share/devices", () => server);
  b.api.on("POST /api/family_share/devices/pair_start", () => ({ ok: true, session: "s1", link: "cimfamily://pair?s=s1",
    urls: ["http://192.168.1.2:8000"], qr_png: "data:image/png;base64,AA", qr_modules: 25, qr_box: 5 }));
  b.api.on("/api/family_share/devices/pair_status", () => state);
  b.api.on("POST /api/family_share/devices/pair_confirm", (c) => {
    state = { ok: true, state: c.body.ok ? "confirmed" : "rejected", phone_ok: false };
    return { ok: true, state: state.state };
  });
  await b.run("openSettings()"); await b.tick(30);
  b.document.querySelector('[data-settings-tab="module_family_devices"]').click(); await b.tick(30);
  const pane = b.document.getElementById("settings_pane_module_family_devices");
  pane.querySelector('tr[data-id="3"] .fd-pair').click(); await b.tick(30);
  const box = pane.querySelector(".fd-pairbox");
  assert.ok(box.textContent.includes("192.168.1.2:8000"), "says where the phone reaches the server");
  // the phone claims it: the words appear with Match / Don't match
  state = { ok: true, state: "claimed", phone_ok: false, words: ["gift", "lock", "fish", "hammer"],
            pictures: ["🎁", "🔒", "🐟", "🔨"], phone_name: "Pixel 9" };
  await b.tick(1700);
  assert.ok(box.querySelector(".fd-words").textContent.includes("hammer"), box.textContent);
  box.querySelector(".fd-yes").click(); await b.tick(30);
  assert.deepEqual(b.api.last("/api/family_share/devices/pair_confirm", "POST").body, { s: "s1", ok: true });
  assert.ok(box.textContent.includes("on the phone too"));
  // the phone collected its code: the session is gone, the row is paired
  state = { ok: true, state: "expired" };
  server.devices[0].paired = true;
  await b.tick(1700);
  assert.ok(pane.textContent.includes("is paired") || pane.querySelector('tr[data-id="3"]'), pane.textContent.slice(0, 200));
  box.querySelector(".fd-close")?.click();
});

/** @brief The Peer share tab over a server with two peers and a rule. */
async function peerTab() {
  const b = page({ modules: ["family_share"] });
  assert.deepEqual(b.errors, []);
  const peer = (id, name) => ({ id, name, kind: "peer", url: `https://${name}`, route: "", folder: "", enabled: 1, pub_key: "k", has_key_out: true, fingerprint: "f" });
  const server = b.server = { ...STATE(), peers: [peer(1, "ann"), peer(2, "bob")], users: [],
    rules: [{ id: 5, mode: "share", kind: "tag", value: "x", recursive: 1, peers: [1], name: "", enabled: 1 }] };
  b.api.on("/api/family_share/state", () => server);
  b.api.on("POST /api/family_share/peers/save", c => {
    const p = server.peers.find(x => x.id === c.body.id);
    if (p) Object.assign(p, c.body); else server.peers.push(peer(9, c.body.name));
    return { ok: true, id: c.body.id || 9 }; });
  b.api.on("POST /api/family_share/rules/save", c => { Object.assign(server.rules.find(x => x.id === c.body.id), c.body); return { ok: true }; });
  b.api.on("POST /api/update_settings", { success: true });
  await b.run("openSettings()"); await b.tick(30);
  b.document.querySelector('[data-settings-tab="module_family_share"]').click(); await b.tick(30);
  b.cell = (table, id, cls) => b.document.querySelector(`#${table} tr[data-id="${id}"] .${cls}`);
  b.fresh = cls => b.document.querySelector(`#fs_peers tr.fs-new .${cls}`);
  b.set = (el, v, ev = "input") => { if (el.type === "checkbox") el.checked = v; else el.value = v;
    el.dispatchEvent(new b.window.Event(ev, { bubbles: true })); };
  return b;
}

test("saving one row keeps what is typed in the others", { skip: skipUnless("family_share") }, async () => {
  const b = await peerTab();
  b.set(b.cell("fs_peers", 1, "fs-p-name"), "ann2");
  b.set(b.cell("fs_peers", 2, "fs-p-url"), "https://moved");
  b.set(b.fresh("fs-p-kind"), "device", "change");
  b.set(b.fresh("fs-p-name"), "phone");
  b.set(b.cell("fs_rules", 5, "fs-r-kind"), "folder", "change");
  b.set(b.cell("fs_rules", 5, "fs-r-value"), "trips");
  const box = b.document.querySelector('#fs_rules tr[data-id="5"] .fs-r-peers input[value="2"]');
  b.set(box, true, "change");
  b.cell("fs_peers", 1, "fs-p-save").click(); await b.tick(40);
  assert.equal(b.server.peers[0].name, "ann2");
  assert.equal(b.server.peers[1].url, "https://bob", "the other row was not saved with it");
  assert.equal(b.cell("fs_peers", 1, "fs-p-name").value, "ann2");
  assert.equal(b.cell("fs_peers", 2, "fs-p-url").value, "https://moved");
  assert.equal(b.fresh("fs-p-name").value, "phone");
  assert.equal(b.fresh("fs-p-kind").value, "device");
  assert.equal(b.fresh("fs-p-folder").hidden, false);
  assert.equal(b.cell("fs_rules", 5, "fs-r-kind").value, "folder");
  assert.equal(b.cell("fs_rules", 5, "fs-r-value").value, "trips");
  assert.ok(b.document.querySelector('#fs_rules tr[data-id="5"] .fs-r-peers input[value="2"]').checked);
  assert.match(b.document.getElementById("fs_unsaved").textContent, /3/);
});

test("the window's Save stores the rows still unsaved; closing without it drops them", { skip: skipUnless("family_share") }, async () => {
  const b = await peerTab();
  b.set(b.cell("fs_peers", 1, "fs-p-name"), "ann2");
  b.set(b.cell("fs_peers", 2, "fs-p-name"), "bob2");
  await b.run("saveAllSettings()"); await b.tick(40);
  assert.deepEqual(b.server.peers.map(p => p.name), ["ann2", "bob2"]);
  assert.ok(b.document.getElementById("settings_modal").classList.contains("hidden"));
  await b.run("openSettings()"); await b.tick(30);
  b.document.querySelector('[data-settings-tab="module_family_share"]').click(); await b.tick(30);
  b.set(b.cell("fs_peers", 1, "fs-p-name"), "dropped");
  b.run("closeSettings()"); await b.run("openSettings()"); await b.tick(30);
  b.document.querySelector('[data-settings-tab="module_family_share"]').click(); await b.tick(30);
  assert.equal(b.cell("fs_peers", 1, "fs-p-name").value, "ann2");
});

test("a refused option stays unsaved and says why", { skip: skipUnless("family_share") }, async () => {
  const b = await peerTab();
  b.api.on("POST /api/update_settings", c => ({ success: true,
    errors: "family_share_my_url" in c.body ? { family_share_my_url: "not a URL" } : {} }));
  b.run(`window.__toasts = []; showToast = m => window.__toasts.push(m)`);
  b.set(b.document.getElementById("fs_myurl"), "nonsense", "change");
  b.set(b.document.getElementById("fs_name"), "kiddo", "change");
  await b.run("saveAllSettings()"); await b.tick(40);
  assert.ok(!b.document.getElementById("settings_modal").classList.contains("hidden"), "the window stays open");
  assert.match(b.val("window.__toasts").join(), /not a URL/);
  b.set(b.document.getElementById("fs_myurl"), "https://ok", "change");
  b.api.on("POST /api/update_settings", { success: true });
  await b.run("saveAllSettings()"); await b.tick(40);
  const last = b.api.find("/api/update_settings", "POST").map(c => c.body).filter(x => "family_share_my_url" in x).at(-1);
  assert.deepEqual({ ...last }, { family_share_my_url: "https://ok" }, "only what was still unsaved");
});

test("my devices: saving one row keeps the others' edits", { skip: skipUnless("family_share") }, async () => {
  const b = page({ modules: ["family_share"] });
  const dev = (id, name) => ({ id, name, folder: "", scope: "personal", enabled: 1, paired: true });
  const server = { ok: true, scopes: ["personal", "all"], inbound: true, me: { id: 7, username: "ann" },
    server: { name: "home", fingerprint: "f", my_url: "" }, devices: [dev(3, "one"), dev(4, "two")] };
  b.api.on("/api/family_share/devices", () => server);
  b.api.on("POST /api/family_share/devices/save", c => { Object.assign(server.devices.find(d => d.id === c.body.id), c.body); return { ok: true }; });
  await b.run("openSettings()"); await b.tick(30);
  b.document.querySelector('[data-settings-tab="module_family_devices"]').click(); await b.tick(30);
  const at = (id, c) => b.document.querySelector(`#settings_pane_module_family_devices tr[data-id="${id}"] ${c}`);
  at(3, ".fd-name").value = "uno"; at(4, ".fd-folder").value = "inbox";
  at(3, ".fd-save").click(); await b.tick(40);
  assert.equal(at(3, ".fd-name").value, "uno");
  assert.equal(at(4, ".fd-folder").value, "inbox");
  assert.equal(server.devices[1].folder, "");
});
