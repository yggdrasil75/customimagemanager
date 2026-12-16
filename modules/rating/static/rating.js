/* Rating module front-end: everything about star ratings on the web page.
 *
 * Core knows nothing about ratings. The listing rows and /api/metadata carry the
 * rating enricher's fields (rating, rating_user, rating_iqa, effective_rating),
 * absent while the module is off. This file provides:
 *   - the tile badge (a gallery tile hook) and the per-image star control;
 *   - window.ratingSet: write one user rating;
 *   - the star control injected in the AI tools area.
 * Rate selected / Rate library are declared buttons (module.py). */
(function () {
  /** @brief This module's UI text (modules/rating/locales, under "rating.ui."); H escapes it. */
  const T = (k, p) => _t("rating.ui." + k, p);
  const H = (k, p) => String(T(k, p)).replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  // Per-file state lives HERE, filled from the open file's metadata by the core
  // file-meta hook on every selectFile - never in core globals (a top-level `let`
  // in globals.js is not window.X, which is how the old shared `window.currentIqa`
  // ended up showing one rating on every image).
  let iqa = null, manual = false;
  if (window.registerFileMetaHook) registerFileMetaHook((meta) => {
    const eff = meta ? meta.effective_rating : null;
    iqa = (eff !== undefined && eff !== null) ? eff : null;
    manual = !!(meta && meta.rating_user);
    renderStars();
  });

  /** @brief Compact star badge for a gallery tile, from the listing row (or a bare
   *  number): your rating wins over the IQA estimate - the enricher's effective_rating -
   *  and is marked so the two are told apart at a glance. '' when unrated.
   */
  window.starBadge = function (item) {
    let score, manual = false;
    if (item !== null && typeof item === "object") {
      manual = !!item.rating_user;
      score = item.effective_rating;
    } else {
      score = item;
    }
    if (score === null || score === undefined) return "";
    const full = Math.floor(score), half = (score - full) >= 0.5;
    let s = "★".repeat(full) + (half ? "½" : "");
    if (!s) s = "|";
    const title = manual ? H("yours", { score }) : H("estimated", { score });
    return `<span class="iqa-stars${manual ? " iqa-stars-manual" : ""}" data-feature="rating" title="${title}">${s}</span>`;
  };

  /** @brief Put a row's badge on a freshly drawn tile. */
  function tileHook(tile, item) {
    const html = starBadge(item);
    if (!html) return;
    const tmp = document.createElement("div");
    tmp.innerHTML = html;
    const node = tmp.firstElementChild;
    if (node) tile.insertBefore(node, tile.querySelector(".label"));
  }
  if (window.registerGalleryTileHook) registerGalleryTileHook(tileHook);

  /** @brief Interactive 0..5 star control in the per-image controls pane. */
  window.renderStars = function () {
    const el = document.getElementById("meta_stars"); if (!el) return;
    const score = iqa;
    let html = "";
    for (let i = 1; i <= 5; i++) {
      const on = (score !== null && score !== undefined && score >= i - 0.001);
      const halfOn = (score !== null && score !== undefined && !on && score >= i - 0.5);
      html += `<span class="star ${on ? "on" : ""}" data-v="${i}" onclick="setStars(${i})" ` +
        `title="${H(i > 1 ? "stars" : "star", { n: i })}">${on ? "★" : (halfOn ? "⯨" : "☆")}</span>`;
    }
    el.innerHTML = html;
    const badge = document.getElementById("iqa_manual_badge");
    if (badge) badge.classList.toggle("hidden", !manual);
    const hint = document.getElementById("iqa_brisque_hint");
    if (hint) hint.textContent = (score === null || score === undefined) ? "unscored" : `${score}/5`;
  };

  /** @brief Whether the requester may change ratings (the stars are spans, which the
   *  data-write-gate of their control does not reach). */
  const canRate = () => !window.CIMFeatures || CIMFeatures.canWrite("rating");

  window.setStars = async function (v) {
    if (!window.currentFile || !canRate()) return;
    iqa = v; manual = true; renderStars();
    if (window.ratingSet) await window.ratingSet(window.currentFile, v);
    updateTileStar(window.currentFile, v);
  };
  window.clearStars = async function () {
    if (!window.currentFile || !canRate()) return;
    iqa = null; manual = false; renderStars();
    if (window.ratingSet) await window.ratingSet(window.currentFile, null);
    updateTileStar(window.currentFile, null);
  };
  /** @brief After a manual set/clear: the tile shows the new effective value now
   *  (manual until cleared; after a clear the IQA estimate returns on reload).
   */
  window.updateTileStar = function (fn, score, manual) {
    const tile = document.getElementById("t_" + fn.replace(/[^a-zA-Z0-9]/g, "_"));
    if (!tile) return;
    tile.querySelector(".iqa-stars")?.remove();
    if (score !== null && score !== undefined) {
      const tmp = document.createElement("div");
      tmp.innerHTML = starBadge({ effective_rating: score, rating_user: manual !== false });
      const node = tmp.firstElementChild; if (node) tile.insertBefore(node, tile.querySelector(".label"));
    }
  };

  /** @brief Score THIS image now (per-image button in the AI tools area). */
  window.rateThis = async function () {
    if (!window.currentFile) { alert(T("select_first")); return; }
    const btn = document.getElementById("btn_rate_this"); const og = btn ? btn.innerText : "";
    if (btn) { btn.innerText = "★ ..."; btn.disabled = true; }
    try {
      const d = await fetch("/api/iqa_scan", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filenames: [window.currentFile], force: true }),
      }).then((r) => r.json());
      if (d.success) { if (window.selectFile) selectFile(window.currentFile); }
      else alert(T("rate_failed", { error: d.error || "" }));
    } catch (e) { alert(T("rate_network")); }
    if (btn) { btn.innerText = og; btn.disabled = false; }
  };

  /** @brief Write a single user rating (setStars / clearStars). */
  window.ratingSet = async function (filename, stars) {
    try {
      await fetch("/api/rating/set", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename, stars }),
      }).then((r) => r.json());
    } catch (e) { /* non-fatal: the star UI already updated optimistically */ }
  };

  /** @brief Inject buttons into the general extension areas. */
  function buildButtons() {
    if (!window.registerControlButton) return;
    // Per-image quality control + score-this button, in the AI tools area.
    registerControlButton("ai_tools",
      '<div data-feature="rating" class="w-full">' +
      '<div class="flex justify-between items-center mb-1">' +
      '<label class="text-[10px] font-bold text-gray-400 uppercase tracking-wider">' + H("quality") + '</label>' +
      '<span id="iqa_manual_badge" class="hidden text-[9px] text-amber-400 uppercase font-bold">' + H("manual") + '</span>' +
      '</div>' +
      '<div class="flex items-center gap-2">' +
      '<div id="meta_stars" class="flex items-center gap-0.5 text-xl leading-none select-none"></div>' +
      cimButton({label: T("clear"), onclick: "clearStars()", title: T("clear_tip"), variant: "neutral", size: "xs",
                 attrs: {"data-write-gate": "rating"}}) +
      '<span data-feature="ai.iqa" data-write-gate="ai.iqa">' +
      cimButton({label: "★ " + T("rate"), onclick: "rateThis()", id: "btn_rate_this", title: T("rate_tip"),
                 variant: "ok", size: "xs"}) + '</span>' +
      '<span id="iqa_brisque_hint" class="text-[10px] text-gray-500"></span>' +
      '</div></div>');
    // Rate selected and Rate library are declared in module.py (host.add_button)
  }
  if (document.readyState === "loading")
    window.addEventListener("DOMContentLoaded", buildButtons);
  else buildButtons();
})();
