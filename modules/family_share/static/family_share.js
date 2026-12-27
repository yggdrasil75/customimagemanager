/* Peer share - front-end.
 *
 * Renders the Settings -> Family share tab (identity, peers, rules, options,
 * preview, outbox, received) into the pane the core created for this
 * module, and a small "who sees this?" badge in the viewer toggles. All
 * state lives on the server; this file only reads /api/family_share/* and
 * posts edits back. */
(function () {
  const ID = "family_share";
  const API = "/api/family_share";
  let state = null;

  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const toast = (m) => (window.showToast ? showToast(m) : console.log(m));
  const when = (t) => (t ? new Date(t * 1000).toLocaleString() : "-");
  const T = (k, p) => _t("family_share.ui." + k, p);

  async function get(path) {
    const r = await fetch(API + path);
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d.ok === false) throw new Error(d.error || ("HTTP " + r.status));
    return d;
  }
  async function post(path, body) {
    const r = await fetch(API + path, { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d.ok === false) throw new Error(d.error || ("HTTP " + r.status));
    return d;
  }
  /** @property pending  Option edits until the window's Save writes them; closing without it
   *  drops them. Peers and rules have a Save of their own; rows still unsaved go with the
   *  window's. */
  let pending = {};
  /** @property fresh  The next load starts from what the server has. */
  let fresh = true;
  const TABLES = ["fs_peers", "fs_rules"];
  /** @property saveRow  Table id -> fn(row), which stores one of its rows. */
  const saveRow = {};
  const tables = () => TABLES.map((id) => document.getElementById(id)).filter(Boolean);
  const dirtyRows = () => (fresh ? [] : tables().flatMap((t) => CIMRowDrafts.dirty(t)));
  function setOption(key, value) {
    pending[key] = value;
    if (state) state.options[key] = value;
    markUnsaved();
  }
  function markUnsaved() {
    const b = document.getElementById("fs_unsaved"); if (!b) return;
    const n = Object.keys(pending).length + dirtyRows().length;
    b.hidden = !n;
    b.textContent = n ? _tn("family_share.ui.unsaved", n) : "";
  }
  window.persistFamilyShare = async function () {
    const sent = { ...pending }, keys = Object.keys(sent);
    if (keys.length) {
      const res = await window.postSettings(sent);
      if (!res.ok && !res.refused) return { ok: false, error: `${T("save_failed")}: ${res.error}` };
      for (const k of keys) if (!(k in res.refused) && pending[k] === sent[k]) delete pending[k];
      markUnsaved();
      if (!res.ok) {
        const why = Object.entries(res.refused).map(([k, e]) => `${(OPTS.find((o) => o[0] === k) || [])[2] || k}: ${e}`);
        return { ok: false, error: `${T("save_failed")}: ${why.join("; ")}` };
      }
      if (window.showToast) showToast(_tn("family_share.ui.settings_saved", keys.length));
    }
    for (let n = dirtyRows().length; n > 0; n--) {
      const tr = dirtyRows()[0];
      if (!tr) break;
      const table = TABLES.find((id) => tr.closest("#" + id));
      try { await saveRow[table](tr); }
      catch (e) { return { ok: false, error: `${T("save_failed")}: ${e.message}` }; }
      await load(tr);
    }
    return { ok: true };
  };
  if (window.registerSettingsPersist) window.registerSettingsPersist(window.persistFamilyShare);
  else (window._settingsPersistSteps = window._settingsPersistSteps || []).push(window.persistFamilyShare);

  const pane = () => document.getElementById("settings_pane_module_" + ID);

  // -- layout ------------------------------------------------------------
  function shell() {
    const p = pane(); if (!p) return null;
    if (!p.querySelector(".fs-root")) {
      p.innerHTML = `
      <div class="fs-root">
        <p class="fs-err" id="fs_unsaved" hidden></p>
        <p class="fs-help">${T("help.intro")}</p>
        <div class="fs-grid">
          <section class="fs-card" id="fs_identity"></section>
          <section class="fs-card" id="fs_options"></section>
        </div>
        <section class="fs-card" id="fs_peers"></section>
        <section class="fs-card" id="fs_rules"></section>
        <section class="fs-card" id="fs_preview"></section>
        <section class="fs-card" id="fs_outbox"></section>
        <section class="fs-card" id="fs_received"></section>
      </div>`;
      p.addEventListener("input", markUnsaved);
      p.addEventListener("change", markUnsaved);
    }
    return p;
  }

  /** @brief Draw the tab from the server's state; what is typed in other rows stays.
   *  @param saved  the row that was just stored. */
  async function load(saved) {
    const p = shell(); if (!p) return;
    try { state = await get("/state"); Object.assign(state.options, pending); }
    catch (e) {
      if (!fresh) { toast(e.message); return; }
      p.querySelector(".fs-root").innerHTML = `<p class="fs-err">${esc(e.message)}</p>`;
      return;
    }
    const drafts = fresh ? {} : Object.fromEntries(tables().map((t) => [t.id, CIMRowDrafts.take(t, saved)]));
    fresh = false;
    renderIdentity(); renderOptions(); renderPeers(); renderRules(); renderPreview();
    for (const t of tables()) CIMRowDrafts.put(t, drafts[t.id] || {});
    renderOutbox(); renderReceived(); markUnsaved();
  }

  // -- identity ----------------------------------------------------------
  function renderIdentity() {
    const el = document.getElementById("fs_identity");
    el.innerHTML = `<h3>${esc(T("identity.title"))}</h3>
      <label class="fs-row"><span>${esc(T("identity.name"))}</span>
        <input id="fs_name" value="${esc(state.options.family_share_name || "")}"
               placeholder="${esc(state.instance.name)}"></label>
      <label class="fs-row"><span>${esc(T("identity.my_url"))}</span>
        <input id="fs_myurl" value="${esc(state.options.family_share_my_url || "")}"
               placeholder="https://my-box.example:8000"></label>
      <div class="fs-row"><span>${esc(T("identity.instance_id"))}</span><code>${esc(state.instance.id)}</code></div>
      <div class="fs-row" title="${esc(T("identity.fp_title"))}"><span>${esc(T("identity.fingerprint"))}</span>
        <code>${esc(state.instance.fingerprint)}</code></div>
      <p class="fs-help">🔒 ${esc(T("identity.e2e"))}</p>
      <div class="fs-row"><span>${esc(T("outbox.label"))}</span><span>${
        ["pending", "sent", "revoke", "error"].map((k) => `${esc(T("outbox.st_" + k))}: ${state.outbox[k] || 0}`).join(" | ")
      }</span></div>
      <div class="fs-row"><span>${esc(T("identity.last_plan"))}</span><span>${when(state.last_plan_at)}${
        state.last_plan ? esc(T("identity.plan_counts", state.last_plan)) : ""}${
        state.dirty ? esc(T("identity.replan_pending")) : ""}</span></div>
      <div class="fs-actions"><button id="fs_sync" class="fs-btn">${esc(T("identity.sync_now"))}</button>
        <button id="fs_reload" class="fs-btn fs-btn-ghost">${esc(_t("common.refresh"))}</button></div>`;
    el.querySelector("#fs_myurl").addEventListener("change", (ev) => setOption("family_share_my_url", ev.target.value.trim()));
    el.querySelector("#fs_name").addEventListener("change", (ev) => setOption("family_share_name", ev.target.value.trim()));
    el.querySelector("#fs_sync").addEventListener("click", async () => {
      try { await post("/sync"); toast(T("planning")); setTimeout(load, 1500); } catch (e) { toast(e.message); }
    });
    el.querySelector("#fs_reload").addEventListener("click", () => load());
  }

  // -- options -----------------------------------------------------------
  const OPTS = [
    ["family_share_outbound", "toggle"],
    ["family_share_inbound", "toggle"],
    ["family_share_incoming_folder", "text"],
    ["family_share_tag_received", "text"],
    ["revoke_on_unshare", "toggle"],
    ["revoke_on_delete", "toggle"],
    ["honor_revoke", "toggle"],
    ["reshare_received", "toggle"],
    ["match_unconfirmed_tags", "toggle"],
    ["share_all_albums", "toggle"],
    ["share_regions", "toggle", false],
    ["family_share_interval_min", "number"],
    ["family_share_relay", "toggle"],
    ["family_share_poll_sec", "number"],
    ["family_share_mailbox_gb", "number"],
    ["family_share_mailbox_days", "number"],
  ].map(([k, kind, hasHelp]) => [k, kind, T("opt." + k + ".label"), hasHelp === false ? "" : T("opt." + k + ".help")]);
  function renderOptions() {
    const el = document.getElementById("fs_options");
    el.innerHTML = `<h3>${esc(T("options.title"))} <small>${esc(T("options.sub"))}</small></h3>` + OPTS.map(([k, kind, label, help]) => {
      const v = state.options[k];
      const ctl = kind === "toggle"
        ? `<input type="checkbox" data-opt="${k}" ${v ? "checked" : ""}>`
        : `<input type="${kind}" data-opt="${k}" value="${esc(v == null ? "" : v)}" ${kind === "number" ? 'min="1"' : ""}>`;
      return `<label class="fs-row" title="${esc(help)}"><span>${esc(label)}</span>${ctl}</label>`;
    }).join("");
    el.querySelectorAll("[data-opt]").forEach((inp) => inp.addEventListener("change", () => {
      const k = inp.dataset.opt;
      setOption(k, inp.type === "checkbox" ? inp.checked : (inp.type === "number" ? Number(inp.value) : inp.value));
    }));
  }

  // -- peers -------------------------------------------------------------
  /** @brief How a family peer is reached. "auto" = their URL if they have one, else a direct link
      (Remote access), else they poll me. */
  function routeSel(p) {
    const cur = p.route === "via" ? `via:${p.via_peer}` : (p.route || "");
    const hubs = state.peers.filter((h) => h.id !== p.id && h.kind !== "device" && h.url && h.route !== "via");
    const opt = (v, label) => `<option value="${v}" ${cur === v ? "selected" : ""}>${esc(label)}</option>`;
    return `<select class="fs-p-route" title="${esc(T("route.title"))}" ${p.kind === "device" ? "hidden" : ""}>
      ${opt("", T("route.auto"))}${opt("direct", T("route.direct"))}
      ${opt("link", T("route.link"))}
      ${opt("mailbox", T("route.mailbox"))}
      ${hubs.map((h) => opt(`via:${h.id}`, T("route.via", { name: h.name }))).join("")}</select>`;
  }
  function routeOf(sel) {
    const v = sel ? sel.value : "";
    return v.startsWith("via:") ? { route: "via", via_peer: Number(v.slice(4)) } : { route: v };
  }

  /** @brief Owner account + scope of a phone row: it acts as that account, seeing its
   *  personal folder only or everything the account can see. */
  function ownerBox(p) {
    const users = state.users || [];
    const uid = Number(p.user_id || 0);
    const opts = users.map((u) => `<option value="${u.id}" ${u.id === uid ? "selected" : ""}>${esc(u.display_name || u.username)}${
      u.display_name && u.display_name !== u.username ? " (" + esc(u.username) + ")" : ""}${u.disabled ? esc(T("owner.disabled_suffix")) : ""}</option>`).join("");
    const none = !uid || !users.some((u) => u.id === uid);
    const sc = p.scope || "personal";
    const warn = [];
    if (p.owner_auto) warn.push(T("owner.auto", { name: esc(p.owner_display || p.owner) }));
    if (p.owner_disabled) warn.push(esc(T("owner.owner_disabled")));
    if (p.owner_missing) warn.push(esc(T("owner.owner_missing")));
    return `<div class="fs-p-ownerbox" ${p.kind === "device" ? "" : "hidden"}>
      <select class="fs-p-owner" title="${esc(T("owner.title"))}">${none ? `<option value="" selected>${esc(users.length ? T("owner.me") : T("owner.signin_off"))}</option>` : ""}${opts}</select>
      <select class="fs-p-scope" title="${esc(T("owner.scope_title"))}">
        <option value="personal" ${sc === "personal" ? "selected" : ""}>${esc(T("owner.scope_personal"))}</option>
        <option value="all" ${sc === "all" ? "selected" : ""}>${esc(T("owner.scope_all"))}</option></select>
      ${warn.map((w) => `<div class="fs-err">${w}</div>`).join("")}</div>`;
  }
  /** @brief The save body of one peer row (owner and scope only for phones). */
  function rowBody(q, id) {
    const body = { id, name: q(".fs-p-name").value, url: q(".fs-p-url").value, enabled: q(".fs-p-en").checked,
                   kind: q(".fs-p-kind").value, folder: q(".fs-p-folder").value, ...routeOf(q(".fs-p-route")) };
    if (body.kind === "device") {
      const o = q(".fs-p-owner"); if (o && o.value) body.user_id = Number(o.value);
      const sc = q(".fs-p-scope"); if (sc) body.scope = sc.value;
    }
    return body;
  }

  function renderPeers() {
    const el = document.getElementById("fs_peers");
    const kindSel = (k) => `<select class="fs-p-kind"><option value="peer" ${k !== "device" ? "selected" : ""}>${esc(T("kind.instance"))}</option>
        <option value="device" ${k === "device" ? "selected" : ""}>${esc(T("kind.device"))}</option></select>`;
    const rows = state.peers.map((p) => `
      <tr data-id="${p.id}">
        <td>${kindSel(p.kind)}</td>
        <td><input class="fs-p-name" value="${esc(p.name)}">
            <input class="fs-p-folder" value="${esc(p.folder || "")}" placeholder="${esc(T("peer.folder_ph", { name: p.name }))}" ${p.kind === "device" ? "" : "hidden"}>
            ${ownerBox(p)}</td>
        <td><input class="fs-p-url" value="${esc(p.url)}" placeholder="${esc(p.kind === "device" ? T("peer.url_ph_device") : T("peer.url_ph"))}" ${p.kind === "device" ? "disabled" : ""}>
            ${routeSel(p)}
            ${p.mailbox_items ? `<div class="fs-why">${esc(T("peer.mailbox", { n: p.mailbox_items, mb: (p.mailbox_bytes / 1048576).toFixed(1) }))}</div>` : ""}</td>
        <td><input class="fs-p-key" placeholder="${esc(p.has_key_out && p.pub_key ? T("peer.paired") : T("peer.paste_code"))}">
            ${p.pub_key ? `<div class="fs-fp" title="${esc(T("peer.fp_title"))}">🔒 ${esc(p.fingerprint)}</div>`
                        : `<div class="fs-err">${esc(T("peer.no_key"))}</div>`}</td>
        <td><input class="fs-p-en" type="checkbox" ${p.enabled ? "checked" : ""}></td>
        <td class="fs-status">${p.last_error ? `<span class="fs-err" title="${esc(p.last_error)}">${esc(T("peer.error"))}</span>`
          : (p.last_ok ? `<span class="fs-ok" title="${when(p.last_ok)}">${esc(T("peer.ok"))}</span>` : "-")}</td>
        <td class="fs-actions">
          <button class="fs-btn fs-btn-sm fs-p-save">${esc(_t("common.save"))}</button>
          <button class="fs-btn fs-btn-sm fs-btn-ghost fs-p-test">${esc(p.kind === "device" ? T("peer.last_seen") : T("peer.test"))}</button>
          <button class="fs-btn fs-btn-sm fs-btn-ghost fs-p-showkey" title="${esc(T("peer.showkey_title"))}">${esc(T("peer.showkey"))}</button>
          <button class="fs-btn fs-btn-sm fs-btn-ghost fs-p-rotate" title="${esc(T("peer.rotate_title"))}">${esc(T("rotate"))}</button>
          <button class="fs-btn fs-btn-sm fs-btn-danger fs-p-del">${esc(_t("common.remove"))}</button>
        </td></tr>`).join("");
    el.innerHTML = `<h3>${esc(T("peers.title"))} <small>${esc(T("peers.sub"))}</small></h3>
      <table class="fs-table"><thead><tr><th>${esc(T("col.kind"))}</th><th>${esc(T("col.name"))}</th><th>${esc(T("col.url"))}</th><th>${esc(T("col.key"))}</th><th>${esc(T("col.on"))}</th><th>${esc(T("col.status"))}</th><th></th></tr></thead>
      <tbody>${rows}
        <tr class="fs-new"><td>${kindSel("peer")}</td>
          <td><input class="fs-p-name" placeholder="site-b-pi / office-nas / my-phone"><input class="fs-p-folder" placeholder="${esc(T("peer.folder_ph_new"))}" hidden>
            ${ownerBox({ kind: "peer", user_id: 0, scope: "personal" })}</td>
          <td><input class="fs-p-url" placeholder="${esc(T("peer.url_ph"))}">${routeSel({ kind: "peer", route: "", id: 0 })}</td>
          <td><input class="fs-p-key" placeholder="${esc(T("peer.paste_code_new"))}"></td>
          <td><input class="fs-p-en" type="checkbox" checked></td><td></td>
          <td class="fs-actions"><button class="fs-btn fs-btn-sm fs-p-save">${esc(_t("common.add"))}</button></td></tr>
      </tbody></table>
      <p class="fs-help">${T("help.peers_kinds")}</p>
      <p class="fs-help">${T("help.no_domain")}</p>
      <p class="fs-help">${T("help.setup")}</p>`;

    saveRow.fs_peers = async (tr) => {
      const q = (c) => tr.querySelector(c), raw = q(".fs-p-key").value.trim();
      const body = rowBody(q, Number(tr.dataset.id || 0));
      if (raw.startsWith("fs1.")) body.pairing_code = raw; else if (raw) body.key_out = raw;
      await post("/peers/save", body);
    };
    el.querySelectorAll("tr").forEach((tr) => {
      const id = Number(tr.dataset.id || 0);
      const q = (c) => tr.querySelector(c);
      const kind = q(".fs-p-kind"); if (kind) kind.addEventListener("change", () => {
        q(".fs-p-folder").hidden = kind.value !== "device"; q(".fs-p-url").disabled = kind.value === "device";
        q(".fs-p-route").hidden = kind.value === "device"; q(".fs-p-ownerbox").hidden = kind.value !== "device"; });
      const save = q(".fs-p-save"); if (save) save.addEventListener("click", async () => {
        try {
          await saveRow.fs_peers(tr);
          toast(id ? T("peer.saved") : T("peer.added")); await load(tr);
        } catch (e) { toast(e.message); }
      });
      const test = q(".fs-p-test"); if (test) test.addEventListener("click", async () => {
        try { const d = await post("/peers/test", { id });
          toast(d.device ? d.message
            : T("peer.reached", { name: d.peer.name, fp: d.peer.fingerprint }) + (d.pinned ? T("peer.matches_pinned") : T("peer.not_pinned")));
          await load(); }
        catch (e) { toast(T("peer.test_failed", { error: e.message })); await load(); }
      });
      const show = q(".fs-p-showkey"); if (show) show.addEventListener("click", async () => {
        try {
          const d = await post("/peers/key", { id });
          const box = document.createElement("div"); box.className = "fs-keybox";
          box.innerHTML = `<div>${T("peer.keybox", { peer: esc(q(".fs-p-name").value), name: esc(d.name), peer_name: esc(d.peer_name), fp: esc(d.fingerprint) })}</div>
            <input readonly value="${esc(d.pairing_code)}"><button class="fs-btn fs-btn-sm">${esc(T("copy"))}</button>
            <button class="fs-btn fs-btn-sm fs-btn-ghost">${esc(_t("common.close"))}</button>`;
          d.key_in = d.pairing_code;
          box.querySelector("input").addEventListener("focus", (e) => e.target.select());
          box.querySelectorAll("button")[0].addEventListener("click", async () => {
            try { await navigator.clipboard.writeText(d.key_in); toast(T("copied")); } catch (_) { box.querySelector("input").select(); }
          });
          box.querySelectorAll("button")[1].addEventListener("click", () => box.remove());
          tr.parentNode.parentNode.after(box);
        } catch (e) { toast(e.message); }
      });
      const rot = q(".fs-p-rotate"); if (rot) rot.addEventListener("click", async () => {
        if (!confirm(T("peer.rotate_confirm"))) return;
        try { await post("/peers/save", { ...rowBody(q, id), rotate_key_in: true }); toast(T("rotated")); await load(tr); }
        catch (e) { toast(e.message); }
      });
      const del = q(".fs-p-del"); if (del) del.addEventListener("click", async () => {
        if (!confirm(T("peer.remove_confirm", { name: q(".fs-p-name").value }))) return;
        try { await post("/peers/delete", { id }); await load(); } catch (e) { toast(e.message); }
      });
    });
  }

  // -- rules -------------------------------------------------------------
  function peerChecks(sel) {
    return state.peers.map((p) => `<label class="fs-chk"><input type="checkbox" value="${p.id}"
      ${sel.includes(p.id) ? "checked" : ""}> ${esc(p.name)}</label>`).join("") || `<i>${esc(T("rule.add_peer_first"))}</i>`;
  }
  function valueInput(kind, value) {
    const list = kind === "folder" ? "fs_dl_folders" : (kind === "album" ? "fs_dl_albums" : "");
    return `<input class="fs-r-value" value="${esc(value)}" ${list ? `list="${list}"` : ""}
      placeholder="${esc(kind === "folder" ? T("rule.ph_folder") : kind === "album" ? T("rule.ph_album") : T("rule.ph_tag"))}">`;
  }
  function ruleRow(r) {
    const isNew = !r.id;
    return `<tr data-id="${r.id || 0}" class="${isNew ? "fs-new" : ""} fs-mode-${r.mode}">
      <td><select class="fs-r-mode"><option value="share" ${r.mode === "share" ? "selected" : ""}>${esc(T("rule.share"))}</option>
          <option value="block" ${r.mode === "block" ? "selected" : ""}>${esc(T("rule.block"))}</option></select></td>
      <td><select class="fs-r-kind">${["folder", "album", "tag"].map((k) =>
        `<option value="${k}" ${r.kind === k ? "selected" : ""}>${esc(T("rule.kind_" + k))}</option>`).join("")}</select></td>
      <td class="fs-r-valcell">${valueInput(r.kind, r.value)}
        <label class="fs-chk fs-r-reccell" ${r.kind === "folder" ? "" : "hidden"}>
          <input class="fs-r-rec" type="checkbox" ${r.recursive ? "checked" : ""}> ${esc(T("rule.subfolders"))}</label></td>
      <td class="fs-r-peers">${peerChecks(r.peers)}
        <div class="fs-help fs-r-blockhint" ${r.mode === "block" ? "" : "hidden"}>${esc(T("rule.block_hint"))}</div></td>
      <td><input class="fs-r-name" value="${esc(r.name)}" placeholder="${esc(T("rule.note_ph"))}"></td>
      <td><input class="fs-r-en" type="checkbox" ${r.enabled ? "checked" : ""}></td>
      <td class="fs-actions"><button class="fs-btn fs-btn-sm fs-r-save">${esc(isNew ? _t("common.add") : _t("common.save"))}</button>
        ${isNew ? "" : `<button class="fs-btn fs-btn-sm fs-btn-danger fs-r-del">${esc(_t("common.delete"))}</button>`}</td></tr>`;
  }
  function renderRules() {
    const el = document.getElementById("fs_rules");
    const rules = state.rules.slice().sort((a, b) => (a.mode === b.mode ? a.id - b.id : (a.mode === "block" ? -1 : 1)));
    el.innerHTML = `<h3>${esc(T("rules.title"))} <small>${esc(T("rules.sub"))}</small></h3>
      <datalist id="fs_dl_folders">${state.folders.map((f) => `<option value="${esc(f)}">`).join("")}</datalist>
      <datalist id="fs_dl_albums">${state.albums.map((a) => `<option value="${esc(a)}">`).join("")}</datalist>
      <table class="fs-table"><thead><tr><th>${esc(T("col.mode"))}</th><th>${esc(T("col.kind"))}</th><th>${esc(T("col.value"))}</th><th>${esc(T("col.peers"))}</th><th>${esc(T("col.note"))}</th><th>${esc(T("col.on"))}</th><th></th></tr></thead>
      <tbody>${rules.map(ruleRow).join("")}${ruleRow({ mode: "share", kind: "album", value: "", recursive: 1, peers: [], name: "", enabled: 1 })}</tbody></table>
      <p class="fs-help">${T("help.rule_examples")}</p>`;
    saveRow.fs_rules = async (tr) => {
      const q = (c) => tr.querySelector(c);
      const peers = [...tr.querySelectorAll(".fs-r-peers input:checked")].map((i) => Number(i.value));
      await post("/rules/save", { id: Number(tr.dataset.id || 0), mode: q(".fs-r-mode").value, kind: q(".fs-r-kind").value,
        value: q(".fs-r-value").value, recursive: q(".fs-r-rec").checked, peers,
        name: q(".fs-r-name").value, enabled: q(".fs-r-en").checked });
    };
    el.querySelectorAll("tbody tr").forEach((tr) => {
      const id = Number(tr.dataset.id || 0);
      const q = (c) => tr.querySelector(c);
      q(".fs-r-kind").addEventListener("change", () => {
        const kind = q(".fs-r-kind").value;
        const old = q(".fs-r-value");
        old.insertAdjacentHTML("afterend", valueInput(kind, "")); old.remove();
        q(".fs-r-reccell").hidden = kind !== "folder";
      });
      q(".fs-r-mode").addEventListener("change", () => {
        tr.className = tr.className.replace(/fs-mode-\w+/, "fs-mode-" + q(".fs-r-mode").value);
        q(".fs-r-blockhint").hidden = q(".fs-r-mode").value !== "block";
      });
      q(".fs-r-save").addEventListener("click", async () => {
        try {
          await saveRow.fs_rules(tr);
          toast(id ? T("rule.saved") : T("rule.added")); await load(tr);
        } catch (e) { toast(e.message); }
      });
      const del = q(".fs-r-del"); if (del) del.addEventListener("click", async () => {
        if (!confirm(T("rule.delete_confirm"))) return;
        try { await post("/rules/delete", { id }); await load(); } catch (e) { toast(e.message); }
      });
    });
  }

  // -- preview -----------------------------------------------------------
  function renderPreview() {
    const el = document.getElementById("fs_preview");
    el.innerHTML = `<h3>${esc(T("preview.title"))} <small>${esc(T("preview.sub"))}</small></h3>
      <div class="fs-actions"><select id="fs_pv_peer">${state.peers.map((p) =>
        `<option value="${p.id}">${esc(p.name)}</option>`).join("")}</select>
        <button id="fs_pv_go" class="fs-btn">${esc(T("show"))}</button><span id="fs_pv_n"></span></div>
      <div id="fs_pv_list" class="fs-list"></div>`;
    el.querySelector("#fs_pv_go").addEventListener("click", async () => {
      const pid = el.querySelector("#fs_pv_peer").value; if (!pid) return;
      const list = el.querySelector("#fs_pv_list"); list.textContent = "...";
      try {
        const d = await get(`/preview?peer_id=${pid}&limit=1000`);
        el.querySelector("#fs_pv_n").textContent = _tn("family_share.ui.preview.files", d.total);
        list.innerHTML = d.files.length ? d.files.map((f) =>
          `<div class="fs-item"><a href="#" data-open="${esc(f.rel_path)}">${esc(f.rel_path)}</a>
            <span class="fs-why">${esc(f.reasons.join("; "))}${f.albums.length ? esc(T("preview.albums", { albums: f.albums.join(", ") })) : ""}</span></div>`).join("")
          : `<i>${esc(T("preview.nothing"))}</i>`;
        list.querySelectorAll("[data-open]").forEach((a) => a.addEventListener("click", (ev) => {
          ev.preventDefault(); if (window.selectFile) selectFile(a.dataset.open);
        }));
      } catch (e) { list.innerHTML = `<span class="fs-err">${esc(e.message)}</span>`; }
    });
  }

  // -- outbox / received -------------------------------------------------
  async function renderOutbox() {
    const el = document.getElementById("fs_outbox");
    el.innerHTML = `<h3>${esc(T("outbox.label"))} <small>${esc(T("outbox.sub"))}</small></h3>
      <div class="fs-actions"><select id="fs_ob_status"><option value="">${esc(T("outbox.all"))}</option>
        ${["pending", "error", "revoke", "sent"].map((s) => `<option value="${s}">${esc(T("outbox.st_" + s))}</option>`).join("")}</select>
        <button id="fs_ob_go" class="fs-btn fs-btn-ghost">${esc(T("show"))}</button>
        <button id="fs_ob_retry" class="fs-btn fs-btn-ghost">${esc(T("outbox.retry"))}</button></div>
      <div id="fs_ob_list" class="fs-list"></div>`;
    const show = async () => {
      const st = el.querySelector("#fs_ob_status").value;
      const list = el.querySelector("#fs_ob_list"); list.textContent = "...";
      try {
        const d = await get(`/outbox?status=${st}&limit=300`);
        list.innerHTML = d.rows.length ? d.rows.map((r) =>
          `<div class="fs-item"><span class="fs-tag fs-st-${r.status}">${r.status}</span> ${esc(r.rel_path)}
           → <b>${esc(r.peer)}</b> <span class="fs-why">${when(r.updated)}${r.attempts ? esc(T("outbox.attempts", { n: r.attempts })) : ""}${r.error ? " | " + esc(r.error) : ""}</span></div>`).join("")
          : `<i>${esc(T("outbox.empty"))}</i>`;
      } catch (e) { list.innerHTML = `<span class="fs-err">${esc(e.message)}</span>`; }
    };
    el.querySelector("#fs_ob_go").addEventListener("click", show);
    el.querySelector("#fs_ob_retry").addEventListener("click", async () => {
      try { await post("/outbox/retry"); toast(T("outbox.retrying")); show(); } catch (e) { toast(e.message); }
    });
    if ((state.outbox.pending || 0) + (state.outbox.error || 0) + (state.outbox.revoke || 0)) show();
  }
  async function renderReceived() {
    const el = document.getElementById("fs_received");
    el.innerHTML = `<h3>${esc(_t("family_share.ui.received_title"))} <small>${esc(_tn("family_share.ui.received_files", state.received))}</small></h3>
      <div class="fs-actions"><button id="fs_rc_go" class="fs-btn fs-btn-ghost">${esc(_t("family_share.ui.show_recent"))}</button></div>
      <div id="fs_rc_list" class="fs-list"></div>`;
    el.querySelector("#fs_rc_go").addEventListener("click", async () => {
      const list = el.querySelector("#fs_rc_list"); list.textContent = "...";
      try {
        const d = await get("/received?limit=300");
        list.innerHTML = d.rows.length ? d.rows.map((r) =>
          `<div class="fs-item"><b>${esc(r.peer)}</b> → ${r.rel_path ? esc(r.rel_path) : (r.queue_id ? `<i>${esc(T("received.ingesting"))}</i>` : `<i>${esc(T("received.deleted"))}</i>`)}
           <span class="fs-why">${when(r.received)}${r.duplicate ? esc(T("received.duplicate")) : ""}</span></div>`).join("")
          : `<i>${esc(T("received.nothing"))}</i>`;
      } catch (e) { list.innerHTML = `<span class="fs-err">${esc(e.message)}</span>`; }
    });
  }

  document.addEventListener("module-settings-tab", (ev) => { if (ev.detail === ID) load(); });
  // A fresh open of the settings modal starts from what the server has.
  const _origOpen = window.refreshModuleSettings;
  if (typeof _origOpen === "function") window.refreshModuleSettings = async function () { pending = {}; fresh = true; return _origOpen.apply(this, arguments); };

  // -- viewer badge: who sees the current photo --------------------------
  if (window.registerControlButton) {
    registerControlButton("viewer_toggles",
      `<button id="fs_badge" class="fs-badge" title="${esc(T("badge.title"))}" hidden>🔗</button>`);
  }
  let badgeFile = null;
  if (window.registerFileMetaHook) registerFileMetaHook(async (meta, filename) => {
    badgeFile = filename;
    const b = document.getElementById("fs_badge"); if (!b) return;
    b.hidden = true;
    try {
      const d = await get(`/file?rel_path=${encodeURIComponent(filename)}`);
      if (badgeFile !== filename) return;
      const shared = d.peers.filter((p) => p.shared).map((p) => p.peer + (p.status && p.status !== "sent" ? ` (${p.status})` : ""));
      const parts = [];
      if (d.received_from) parts.push(T("badge.from", { name: d.received_from }));
      if (shared.length) parts.push("→ " + shared.join(", "));
      b.textContent = "👪 " + (parts.join(" | ") || T("badge.not_shared"));
      b.title = d.peers.map((p) => `${p.peer}: ${p.shared ? T("badge.shared") : T("badge.not_shared")}${p.reasons.length ? " - " + p.reasons.join("; ") : ""}`).join("\n") || T("badge.no_peers");
      b.classList.toggle("fs-badge-on", shared.length > 0);
      b.hidden = !(d.peers.length || d.received_from);
    } catch (_) { /* module off or no permission: stay hidden */ }
  });
})();