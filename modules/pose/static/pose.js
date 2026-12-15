/* Pose module front-end.
 *
 * Injected by the module loader (host.add_asset("pose.js")). The skeleton itself is
 * drawn by the core image overlay (the module's "pose" provider, a Skeleton layer
 * toggle in the viewers). Owns:
 *   - the Pose button (controls panel) + Remove skeleton button;
 *   - the bulk Pose button in the gallery selection bars.
 * All buttons are injected into named mount points in the core templates; if a
 * mount is absent (template changed), injection is a silent no-op.
 *
 * Owns its own state (currentPose, filled from meta.pose via the core
 * registerFileMetaHook: it shows the Remove button). Reads core viewer state
 * (currentFile, selectedFiles) and core helpers (drawCanvas, drawPopout, showToast, selectFile,
 * loadGallery) that remain in the core. */
(function () {
  /** @brief This module's UI text (modules/pose/locales, under "pose.ui."). */
  const T = (k, p) => _t("pose.ui." + k, p);
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let currentPose = null;
  if (window.registerFileMetaHook) registerFileMetaHook((meta) => {
    currentPose = (meta && meta.pose) || null;
    syncPoseButtons();
  });

  /** @brief Draw the open file again with its stored skeleton as the server now has it
   *  (the core overlay's "pose" provider draws it; its reply for the file is dropped). */
  function redraw() {
    if (window.cimOverlay && window.currentFile) cimOverlay.forget(window.currentFile);
    drawCanvas(); if (typeof popoutOpen !== "undefined" && popoutOpen) drawPopout();
  }

  // -- single-image handlers ---------------------------------------------------
  async function runPose() {
    if (!window.currentFile) { alert(T("select_first")); return; }
    const btn = document.getElementById("btn_pose"); const og = btn.innerText;
    btn.innerText = T("posing"); btn.disabled = true;
    try {
      const response = await fetch("/api/pose", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename: window.currentFile }),
      });
      const text = await response.text();
      let d;
      try { d = JSON.parse(text); }
      catch (e) { alert(T("bad_json", { text: text.slice(0, 200) })); btn.innerText = og; btn.disabled = false; return; }
      if (d.success) {
        currentPose = d.pose || null;
        if (window.cimOverlay) cimOverlay.toggle("pose", true);
        syncPoseButtons();
        redraw();
        const n = (d.pose && d.pose.people) ? d.pose.people.length : 0;
        showToast(n ? T("detected", { n }) : (d.note || T("none_detected")));
      } else alert(T("failed", { error: d.error || "" }));
    } catch (e) { alert(T("network_error", { error: e.message })); }
    btn.innerText = og; btn.disabled = false;
  }

  function syncPoseButtons() {
    const rm = document.getElementById("btn_pose_remove");
    const pose = currentPose;
    if (rm) rm.style.display =
      (pose && pose.people && pose.people.length) ? "block" : "none";
  }

  async function removePose() {
    if (!window.currentFile) { alert(T("select_first")); return; }
    if (!confirm(T("remove_confirm"))) return;
    const btn = document.getElementById("btn_pose_remove"); const og = btn.innerText;
    btn.innerText = "🗑 ..."; btn.disabled = true;
    try {
      const d = await fetch("/api/pose_remove", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename: window.currentFile }),
      }).then((r) => r.json());
      if (d.success) {
        currentPose = null;
        syncPoseButtons();
        redraw();
        showToast(T("removed"));
      } else alert(T("remove_failed", { error: d.error || "" }));
    } catch (e) { alert(T("remove_network")); }
    btn.innerText = og; btn.disabled = false;
  }

  // -- bulk handler ------------------------------------------------------------
  async function bulkPose() {
    const files = [...(selectedFiles || [])];
    if (!files.length) return;
    const btn = document.querySelector('.pose-bulk-btn');
    const orig = btn ? btn.innerHTML : ""; if (btn) { btn.disabled = true; btn.innerHTML = esc(T("posing")); }
    showToast(T("bulk_start", { n: files.length }));
    try {
      const d = await fetch("/api/bulk_pose", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filenames: files }),
      }).then((r) => r.json());
      if (!d.success) { alert(T("failed", { error: d.error || "" })); }
      else {
        showToast(T("bulk_done", { posed: d.posed, done: d.done, errors: d.errors.length ? T("bulk_errors", { n: d.errors.length }) : "" }));
        if (window.currentFile && files.includes(window.currentFile)) selectFile(window.currentFile);
        loadGallery(); refreshReviewCount();
      }
    } catch (e) { alert(T("bulk_network")); }
    finally { document.querySelectorAll(".pose-bulk-btn").forEach((b) => { b.disabled = false; b.innerHTML = orig; }); }
  }

  // expose the ones the core still calls by name (gallery.js guards on typeof)
  window.runPose = runPose;
  window.removePose = removePose;
  window.bulkPose = bulkPose;

  // -- button injection --------------------------------------------------------
  /** @brief Append buttons to the general AI-tools and gallery-bulk extension areas.
   *  No pose-specific mount points in the core template - any module can do this.
   */
  function buildButtons() {
    if (!window.registerControlButton) return;
    const write = {"data-write-gate": "ai.pose"};   // running and removing need write
    registerControlButton("ai_tools", {label: T("pose"), onclick: "runPose()", id: "btn_pose", feature: "ai.pose",
      variant: "tertiary", attrs: write});
    registerControlButton("ai_tools", {label: "🗑 " + T("remove"), onclick: "removePose()", id: "btn_pose_remove",
      hidden: true, feature: "ai.pose", variant: "danger", attrs: write,
      title: T("remove_tip")});
    registerControlButton("gallery_bulk", {label: T("pose"), onclick: "bulkPose()", feature: "ai.pose",
      variant: "tertiary", cls: "pose-bulk-btn", attrs: write,
      title: T("bulk_tip")});
  }

  if (document.readyState === "loading")
    window.addEventListener("DOMContentLoaded", buildButtons);
  else buildButtons();
})();
