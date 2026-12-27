/* Peer share - Settings -> My devices.
 *
 * Any signed-in user pairs their own phones (the CIM Family app) here. A phone
 * acts as the account that paired it: it sees that account's personal folder
 * (scope "personal") or everything the account can see (scope "all"), and its
 * uploads land in the account's personal folder and count against its quota.
 * The core owns the tab button and the pane (settings_pane_module_family_devices);
 * this fills it on the 'module-settings-tab' event. All state is on the server
 * (/api/family_share/devices*). */
(function () {
  const TAB = "family_devices";
  const API = "/api/family_share/devices";
  let data = null;
  /** @property fresh  The next load starts from what the server has. */
  let fresh = true;

  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const toast = (m) => (window.showToast ? showToast(m) : console.log(m));
  const T = (k, p) => _t("family_share.ui.devices." + k, p);
  const when = (t) => (t ? new Date(t * 1000).toLocaleString() : T("never"));
  const SCOPE_LABEL = { personal: T("scope_personal"), all: T("scope_all") };

  /** @brief POST JSON to the devices API; throws with the server's message. */
  async function post(path, body) {
    const r = await fetch(API + path, { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d.ok === false) {
      const e = new Error(d.error || ("HTTP " + r.status));
      e.data = d;                       // the rest of the answer (confirm: untrusted_proxy)
      throw e;
    }
    return d;
  }

  /** @brief "They match": let the key in. Refused because the request came through a reverse
   *  proxy the server doesn't trust yet (so HTTPS looks like plain HTTP): an admin may trust
   *  that proxy - the one this very request came through - and the confirm is retried. */
  async function confirmDevice(id) {
    const go = async () => { await post("/confirm", { id }); toast(T("confirmed")); await load(); };
    try { await go(); return; } catch (e) {
      const d = e.data || {};
      if (!(d.untrusted_proxy && d.can_trust && confirm(T("trust_proxy", { proxy: d.untrusted_proxy })))) {
        toast(e.message);
        return;
      }
    }
    try {
      const r = await fetch("/api/transport/trust_proxy", { method: "POST",
        headers: { "Content-Type": "application/json" }, body: "{}" });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j.ok) throw new Error(j.error || ("HTTP " + r.status));
      await go();
    } catch (e) { toast(e.message); }
  }

  const pane = () => document.getElementById("settings_pane_module_" + TAB);

  /** @brief Scope picker for a device row. */
  function scopeSel(cur) {
    return `<select class="fd-scope" title="${esc(T("scope_title"))}">${["personal", "all"].map((s) =>
      `<option value="${s}" ${cur === s ? "selected" : ""}>${esc(SCOPE_LABEL[s])}</option>`).join("")}</select>`;
  }

  /** @brief A key waiting for its check words: the four words with pictures, and the button
   *  that lets it in (the server takes it only over HTTPS, on itself or from a local network). */
  function waiting(dv) {
    if (dv.confirmed !== false || !dv.words) return "";
    return `<div class="fd-check"><div class="fs-err">${esc(T("check_words"))}</div>
      <div class="fd-words" style="display:flex;gap:12px;flex-wrap:wrap;margin:6px 0;font-size:15px">
        ${dv.words.map((w, i) => `<span style="text-align:center"><span style="font-size:26px;display:block">${esc((dv.pictures || [])[i] || "")}</span>${esc(w)}</span>`).join("")}</div>
      <button class="fs-btn fs-btn-sm fd-confirm" title="${esc(T("confirm_title"))}">${esc(T("confirm"))}</button></div>`;
  }

  /** @brief One device row: settings, pairing state and actions. */
  function row(dv) {
    const status = dv.paired
      ? (dv.last_ok ? `<span class="fs-ok">${esc(T("last_seen", { when: when(dv.last_ok) }))}</span>` : esc(T("not_seen")))
      : `<span class="fs-err">${esc(T("not_paired"))}</span>`;
    return `<tr data-id="${dv.id}">
      <td><input class="fd-name" value="${esc(dv.name)}"></td>
      <td><input class="fd-folder" value="${esc(dv.folder || "")}" placeholder="${esc(T("folder_ph", { name: dv.name }))}"></td>
      <td>${scopeSel(dv.scope)}</td>
      <td><input class="fd-full" type="checkbox" title="${esc(T("full_title"))}" ${dv.link_access === "full" ? "checked" : ""}></td>
      <td><input class="fd-en" type="checkbox" ${dv.enabled ? "checked" : ""}
        ${dv.confirmed === false ? `disabled title="${esc(T("held_off"))}"` : ""}></td>
      <td><input class="fd-code" placeholder="${esc(dv.paired ? T("code_ph_paired") : T("code_ph"))}">
          <div class="fs-why">${status}${dv.fingerprint ? esc(T("key", { fp: dv.fingerprint })) : ""}</div>${waiting(dv)}</td>
      <td class="fs-actions">
        <button class="fs-btn fs-btn-sm fd-save">${esc(_t("common.save"))}</button>
        <button class="fs-btn fs-btn-sm fd-pair" title="${esc(T("pair_title"))}">${esc(T("pair_btn"))}</button>
        <button class="fs-btn fs-btn-sm fs-btn-ghost fd-key" title="${esc(T("code_title"))}">${esc(T("manual_code"))}</button>
        <button class="fs-btn fs-btn-sm fs-btn-ghost fd-rotate" title="${esc(T("rotate_title"))}">${esc(_t("family_share.ui.rotate"))}</button>
        <button class="fs-btn fs-btn-sm fs-btn-danger fd-del">${esc(_t("common.remove"))}</button></td></tr>`;
  }

  /** @brief The QR alone on a white screen, as large as fits at a whole number of
   *  screen pixels per module: easy for a phone a step away. Any click / key closes it. */
  function qrFullScreen(src, modules) {
    const ov = document.createElement("div");
    ov.style.cssText = "position:fixed;inset:0;z-index:1000;background:#fff;display:flex;align-items:center;justify-content:center;cursor:zoom-out";
    const dpr = window.devicePixelRatio || 1;
    const fit = Math.min(window.innerWidth, window.innerHeight) * 0.92 * dpr;
    const per = modules ? Math.max(1, Math.floor(fit / modules)) : 0;
    const px = per ? (per * modules) / dpr : Math.min(window.innerWidth, window.innerHeight) * 0.92;
    ov.innerHTML = `<img src="${src}" alt="" style="width:${px}px;height:${px}px;image-rendering:pixelated">`;
    const close = () => { ov.remove(); document.removeEventListener("keydown", close); };
    ov.addEventListener("click", close);
    document.addEventListener("keydown", close);
    document.body.appendChild(ov);
  }

  /** @brief Show the server's pairing code for a device under the table. The code
   *  says how the app reaches this server: remote access (default: the public URL when
   *  set, else / and when it doesn't answer the gateways / DHT) or the local address only. */
  async function showCode(id, name, after) {
    const box = document.createElement("div"); box.className = "fs-keybox";
    after.after(box);
    async function fill(mode) {
      const d = await post("/key", { id, mode });
      // drawn at a whole number of screen pixels per module (never scaled down to an
      // uneven size: that is what made the phone need to touch the screen)
      const side = (d.qr_modules || 0) * (d.qr_box || 5);
      const css = side ? `width:${side / (window.devicePixelRatio || 1) * Math.max(1, Math.round(window.devicePixelRatio || 1))}px;` : "";
      const qr = d.qr_png
        ? `<div class="fd-qr"><img class="fd-qr-img" src="${d.qr_png}" alt="${esc(T("qr_alt"))}"
             style="${css}max-width:100%;image-rendering:pixelated;background:#fff;padding:8px;border-radius:4px;cursor:zoom-in"
             title="${esc(T("qr_bigger"))}">
             <div class="fs-why">${esc(T("qr_scan"))}</div>
             <button class="fs-btn fs-btn-sm fs-btn-ghost fd-qr-big">${esc(T("qr_bigger"))}</button></div>`
        : `<div class="fs-why">${esc(T("qr_unavailable"))}</div>`;
      box.innerHTML = `${qr}<div>${T("code_box", { device: esc(name), name: esc(d.name), fp: esc(d.fingerprint) })}</div>
        <div><label>${esc(T("reach_by"))}
          <select class="fd-mode">
            <option value="remote" ${mode !== "lan" ? "selected" : ""}>${esc(T("mode_remote"))}${d.url ? " + " + esc(d.url) : ""}</option>
            <option value="lan" ${mode === "lan" ? "selected" : ""}>${esc(T("mode_lan"))}</option>
          </select></label>
          ${d.url ? ` <span class="fs-why">${esc(T("url_in_code", { url: d.url }))}</span>` : ` <span class="fs-why">${esc(T("no_url_in_code"))}</span>`}
          ${d.note ? `<div class="fs-err">${esc(d.note)}</div>` : ""}</div>
        <input readonly value="${esc(d.pairing_code)}"><button class="fs-btn fs-btn-sm fd-copy">${esc(_t("family_share.ui.copy"))}</button>
        <button class="fs-btn fs-btn-sm fs-btn-ghost fd-close">${esc(_t("common.close"))}</button>`;
      const input = box.querySelector("input");
      input.addEventListener("focus", (e) => e.target.select());
      box.querySelector(".fd-copy").addEventListener("click", async () => {
        try { await navigator.clipboard.writeText(d.pairing_code); toast(_t("family_share.ui.copied")); } catch (_) { input.select(); }
      });
      box.querySelector(".fd-close").addEventListener("click", () => box.remove());
      const big = () => qrFullScreen(d.qr_png, d.qr_modules || 0);
      box.querySelector(".fd-qr-big")?.addEventListener("click", big);
      box.querySelector(".fd-qr-img")?.addEventListener("click", big);
      box.querySelector(".fd-mode").addEventListener("change", (e) => fill(e.target.value).catch((er) => toast(er.message)));
    }
    try { await fill("remote"); } catch (e) { box.remove(); throw e; }
  }

  /** @brief Quick pairing (modules/family_share/pairing.py): a small QR the phone's camera
   *  reads, then the same four words on both screens; a match pins the phone's key. */
  async function showQuickPair(id, name, after) {
    const box = document.createElement("div"); box.className = "fs-keybox fd-pairbox";
    after.after(box);
    let timer = 0, confirmed = false, sid = "";
    const stop = () => { clearTimeout(timer); timer = 0; };
    const close = () => { stop(); box.remove(); };
    const footer = `<button class="fs-btn fs-btn-sm fs-btn-ghost fd-close">${esc(_t("common.close"))}</button>`;
    const wire = () => box.querySelector(".fd-close")?.addEventListener("click", close);
    async function start() {
      stop();
      const d = await post("/pair_start", { id });
      sid = d.session; confirmed = false;
      const side = (d.qr_modules || 0) * (d.qr_box || 5);
      const css = side ? `width:${side / (window.devicePixelRatio || 1) * Math.max(1, Math.round(window.devicePixelRatio || 1))}px;` : "";
      box.innerHTML = `<div class="fd-qr">${d.qr_png ? `<img class="fd-qr-img" src="${d.qr_png}" alt="${esc(T("qr_alt"))}"
          style="${css}max-width:100%;image-rendering:pixelated;background:#fff;padding:8px;border-radius:4px;cursor:zoom-in"
          title="${esc(T("qr_bigger"))}">` : `<div class="fs-why">${esc(T("qr_unavailable"))}</div>`}</div>
        <div><b>${esc(T("pair_heading", { device: name }))}</b></div>
        <div class="fs-why">${esc(T("pair_scan"))}</div>
        <div class="fs-why">${esc(T("pair_addresses", { urls: d.urls.join(", ") }))}</div>
        <div class="fd-pair-state fs-why">${esc(T("pair_waiting"))}</div>${footer}`;
      box.querySelector(".fd-qr-img")?.addEventListener("click", () => qrFullScreen(d.qr_png, d.qr_modules || 0));
      wire();
      poll();
    }
    function state(html) { const el = box.querySelector(".fd-pair-state"); if (el) el.innerHTML = html; }
    async function poll() {
      if (!box.isConnected) return stop();
      let s;
      try { s = await (await fetch(API + "/pair_status?s=" + encodeURIComponent(sid))).json(); }
      catch (e) { s = null; }
      if (s && s.state === "claimed") {
        if (!box.querySelector(".fd-words")) {
          state(`<div>${esc(T("pair_match_q", { phone: s.phone_name || name }))}</div>
            <div class="fd-words" style="display:flex;gap:14px;flex-wrap:wrap;margin:8px 0;font-size:18px">
              ${s.words.map((w, i) => `<span style="text-align:center"><span style="font-size:34px;display:block">${esc(s.pictures[i])}</span>${esc(w)}</span>`).join("")}</div>
            <button class="fs-btn fd-yes">${esc(T("pair_match"))}</button>
            <button class="fs-btn fs-btn-danger fd-no">${esc(T("pair_no_match"))}</button>`);
          const answer = async (ok) => {
            try {
              const r = await post("/pair_confirm", { s: sid, ok });
              if (ok && r.state === "confirmed") { confirmed = true; state(esc(T("pair_confirm_phone"))); }
              else state(`<span class="fs-err">${esc(T("pair_rejected"))}</span> <button class="fs-btn fs-btn-sm fd-again">${esc(T("pair_again"))}</button>`);
              box.querySelector(".fd-again")?.addEventListener("click", () => start().catch((er) => toast(er.message)));
            } catch (e) { toast(e.message); }
          };
          box.querySelector(".fd-yes").addEventListener("click", () => answer(true));
          box.querySelector(".fd-no").addEventListener("click", () => answer(false));
        }
      } else if (s && s.state === "rejected") {
        state(`<span class="fs-err">${esc(T("pair_rejected"))}</span> <button class="fs-btn fs-btn-sm fd-again">${esc(T("pair_again"))}</button>`);
        box.querySelector(".fd-again")?.addEventListener("click", () => start().catch((er) => toast(er.message)));
        return stop();
      } else if (s && s.state === "expired") {
        // the phone collected its code (the session ends then), or the 10 minutes ran out
        if (confirmed) { box.innerHTML = `<div class="fs-ok">${esc(T("pair_done", { device: name }))}</div>${footer}`; wire(); load(); }
        else { state(`${esc(T("pair_expired"))} <button class="fs-btn fs-btn-sm fd-again">${esc(T("pair_again"))}</button>`);
               box.querySelector(".fd-again")?.addEventListener("click", () => start().catch((er) => toast(er.message))); }
        return stop();
      }
      timer = setTimeout(poll, 1500);
    }
    try { await start(); } catch (e) { box.remove(); throw e; }
  }

  /** @brief The save body of a device row. A new row has no full access box, and with a
   *  pasted code and the box off the code decides (the desktop app's turns it on). */
  function rowBody(tr) {
    const q = (c) => tr.querySelector(c);
    const b = { id: Number(tr.dataset.id || 0), name: q(".fd-name").value.trim() || q(".fd-name").placeholder,
                folder: q(".fd-folder").value, scope: q(".fd-scope").value, enabled: q(".fd-en").checked };
    const code = q(".fd-code") ? q(".fd-code").value.trim() : "";
    if (code) b.pairing_code = code;
    const full = q(".fd-full");
    if (full && (full.checked || !code)) b.link_access = full.checked ? "full" : "";
    return b;
  }

  /** @brief Store the rows still unsaved when the settings window is saved. */
  async function persistDevices() {
    const left = () => (fresh || !pane() ? [] : CIMRowDrafts.dirty(pane()));
    for (let n = left().length; n > 0; n--) {
      const tr = left()[0];
      if (!tr) break;
      try { await post("/save", rowBody(tr)); } catch (e) { return { ok: false, error: e.message }; }
      await load(tr);
    }
    return { ok: true };
  }

  /** @brief Draw the tab; what is typed in other rows stays.
   *  @param saved  the row that was just stored. */
  function render(saved) {
    const p = pane(); if (!p) return;
    const drafts = fresh ? {} : CIMRowDrafts.take(p, saved);
    fresh = false;
    const me = data.me.display_name || data.me.username || T("this_account");
    const devs = data.devices;
    p.innerHTML = `<div class="fs-root">
      <section class="fs-card">
        <h3>${esc(T("title"))} <small>${T("sub", { name: esc(me) })}</small></h3>
        ${data.inbound ? "" : `<p class="fs-err">${esc(T("inbound_off"))}</p>`}
        <table class="fs-table"><thead><tr><th>${esc(_t("family_share.ui.col.name"))}</th><th>${esc(T("col_folder"))}</th><th>${esc(T("col_sees"))}</th><th title="${esc(T("full_title"))}">${esc(T("col_full"))}</th><th>${esc(_t("family_share.ui.col.on"))}</th>
          <th>${esc(T("col_pairing"))}</th><th></th></tr></thead>
          <tbody>${devs.map(row).join("")}
          <tr class="fs-new"><td><input class="fd-name" placeholder="${esc((data.me.username || "my") + "-device")}"></td>
            <td><input class="fd-folder" placeholder="${esc(T("folder_ph_new"))}"></td><td>${scopeSel("personal")}</td>
            <td></td><td><input class="fd-en" type="checkbox" checked></td><td></td>
            <td class="fs-actions"><button class="fs-btn fs-btn-sm fd-add">${esc(_t("common.add"))}</button></td></tr></tbody></table>
        <p class="fs-help">${T("help_account")}</p>
        <p class="fs-help">${T("help_pairing")}</p>
        <p class="fs-help">${T("this_server", { name: esc(data.server.name), fp: esc(data.server.fingerprint) })}${
          data.server.my_url ? "" : T("no_public_url")}</p>
      </section></div>`;
    p.querySelectorAll("tbody tr").forEach((tr) => {
      const id = Number(tr.dataset.id || 0);
      const q = (c) => tr.querySelector(c);
      const body = () => rowBody(tr);
      const add = q(".fd-add"); if (add) add.addEventListener("click", async () => {
        try {
          const d = await post("/save", body());
          toast(T("added")); await load(tr);
          const tr2 = pane().querySelector(`tr[data-id="${d.id}"]`);
          if (tr2) await showQuickPair(d.id, d.peer.name, tr2.closest("table"));
        } catch (e) { toast(e.message); }
      });
      const save = q(".fd-save"); if (save) save.addEventListener("click", async () => {
        try { await post("/save", body()); toast(T("saved")); await load(tr); } catch (e) { toast(e.message); }
      });
      const pairB = q(".fd-pair"); if (pairB) pairB.addEventListener("click", async () => {
        try { await showQuickPair(id, q(".fd-name").value, tr.closest("table")); } catch (e) { toast(e.message); }
      });
      const key = q(".fd-key"); if (key) key.addEventListener("click", async () => {
        try { await showCode(id, q(".fd-name").value, tr.closest("table")); } catch (e) { toast(e.message); }
      });
      const rot = q(".fd-rotate"); if (rot) rot.addEventListener("click", async () => {
        if (!confirm(T("rotate_confirm"))) return;
        try { await post("/save", { ...body(), rotate_key_in: true }); toast(_t("family_share.ui.rotated")); await load(tr); } catch (e) { toast(e.message); }
      });
      const ok = q(".fd-confirm"); if (ok) ok.addEventListener("click", async () => {
        await confirmDevice(id);
      });
      const del = q(".fd-del"); if (del) del.addEventListener("click", async () => {
        if (!confirm(T("remove_confirm", { name: q(".fd-name").value }))) return;
        try { await post("/delete", { id }); await load(); } catch (e) { toast(e.message); }
      });
    });
    CIMRowDrafts.put(p, drafts);
    if (window.CIMFeatures && window.CIMFeatures.apply) window.CIMFeatures.apply(p);
  }

  /** @brief Fetch the account's devices and draw the tab.
   *  @param saved  the row that was just stored. */
  async function load(saved) {
    const p = pane(); if (!p) return;
    try {
      const r = await fetch(API);
      const d = await r.json().catch(() => ({}));
      if (!r.ok || d.ok === false) throw new Error(d.error || ("HTTP " + r.status));
      data = d;
    } catch (e) {
      if (fresh) p.innerHTML = `<p class="fs-err">${esc(e.message)}</p>`; else toast(e.message);
      return;
    }
    render(saved);
  }

  document.addEventListener("module-settings-tab", (ev) => { if (ev.detail === TAB) load(); });
  if (window.registerSettingsPersist) window.registerSettingsPersist(persistDevices);
  else (window._settingsPersistSteps = window._settingsPersistSteps || []).push(persistDevices);
  const reopen = window.refreshModuleSettings;
  if (typeof reopen === "function") window.refreshModuleSettings = function () { fresh = true; return reopen.apply(this, arguments); };
})();