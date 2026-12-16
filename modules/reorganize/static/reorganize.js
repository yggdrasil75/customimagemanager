/* Reorganize module front-end: "Reorganize selected" in the gallery bulk bar (preview,
 * confirm with a sample, run, progress). The button and Settings -> Reorganize (the
 * templates, examples, scope, Preview / Run / Cancel / Undo) are declared in module.py. */
(function () {
  const T = (k, p) => _t("reorganize.ui." + k, p);

  /** @brief JSON POST with the core's CSRF handling (fetch is wrapped by the auth script). */
  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
                                 body: JSON.stringify(body || {}) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok && !j.error) j.error = `HTTP ${r.status}`;
    return j;
  }

  /** @brief Gallery bulk bar: preview + run for the selected files. */
  window.reorganizeSelected = async function () {
    const files = [...(window.selectedFiles || [])];
    if (!files.length) { if (window.showToast) showToast(_t("errors.nothing_selected")); return; }
    const j = await post("/api/reorganize/preview", { filenames: files });
    if (!j.success) { if (window.showToast) showToast(j.error || T("preview_failed")); return; }
    const moving = j.items.filter((i) => i.changed);
    if (!moving.length) { if (window.showToast) showToast(T("in_place")); return; }
    const sample = moving.slice(0, 5).map((i) => `${i.from} -> ${i.to}`).join("\n");
    if (!confirm(T("move_confirm", { n: moving.length, total: files.length }) + `\n\n${sample}${moving.length > 5 ? "\n..." : ""}`)) return;
    const r = await post("/api/reorganize/run", { filenames: files, dry_run: false });
    if (!r.success) { if (window.showToast) showToast(r.error || T("run_failed")); return; }
    if (window.showToast) showToast(T("reorganizing", { n: r.queued }));
    const wait = setInterval(async () => {
      const s = await fetch("/api/reorganize/status").then((x) => x.json()).catch(() => null);
      if (!s || s.running) return;
      clearInterval(wait);
      if (window.showToast) showToast(T("done", { moved: s.moved, skipped: s.skipped }) + (s.errors.length ? T("n_errors", { n: s.errors.length }) : ""));
      if (window.selectedFiles) selectedFiles.clear();
      if (window.loadGallery) loadGallery();
    }, 1000);
  };

  // the bulk button is declared in module.py (host.add_button, web_call reorganizeSelected())
})();
