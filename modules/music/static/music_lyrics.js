/* music_lyrics.js - lyrics for the song in the player (music_import.py serves them).
 *
 * Player: the "Lyrics" button lays the lyrics over the cover. Synced lyrics (.lrc with
 * timestamps) follow the song like Apple Music's: the current line large and bright,
 * the rest dimmed, kept in the middle as the song plays; a click on a line jumps there.
 * Plain lyrics just scroll.
 * Track tab: the lyrics of the song it shows, and "Find lyrics" (LRCLIB) to look them up
 * now or again.
 */
(function () {
  "use strict";
  const T = (k, p) => _t("music.ui.lyrics." + k, p);
  const esc = (s) => (window.escapeHtml ? escapeHtml(s) : String(s == null ? "" : s));
  const $ = (id) => document.getElementById(id);
  const cache = {};                 // rel_path -> lyrics reply
  let shownRel = "", lines = [], synced = false, cur = -1, on = false;
  try { on = localStorage.getItem("cim.music.lyrics") === "1"; } catch (e) { }

  async function lyricsOf(rel, fresh) {
    if (!rel) return null;
    if (!fresh && cache[rel]) return cache[rel];
    try {
      const d = await fetch("/api/music/lyrics?rel_path=" + encodeURIComponent(rel)).then((r) => r.json());
      if (d && d.success) cache[rel] = d;
      return d && d.success ? d : null;
    } catch (e) { return null; }
  }

  function playingRel() {
    try { return (musicQueue[musicQueueIdx] || {}).rel_path || ""; } catch (e) { return ""; }
  }

  // -- the player overlay -------------------------------------------------------------
  function overlay() {
    let el = $("mp_lyrics");
    if (el) return el;
    const stage = $("mp_stage");
    if (!stage) return null;
    el = document.createElement("div");
    el.id = "mp_lyrics";
    el.className = "hidden absolute inset-0 z-10 overflow-y-auto px-8 py-[40%] bg-black/55 backdrop-blur-md";
    el.addEventListener("click", (ev) => {
      const ln = ev.target.closest("[data-t]");
      const a = $("audio_el");
      if (ln && a && ln.dataset.t !== "") { a.currentTime = +ln.dataset.t + 0.01; a.play && a.play().catch(() => { }); }
    });
    stage.appendChild(el);
    return el;
  }

  async function render() {
    const el = overlay();
    if (!el) return;
    el.classList.toggle("hidden", !on);
    $("mp_lyrics_btn")?.classList.toggle("ring-2", on);
    if (!on) return;
    const rel = playingRel();
    if (!rel) { el.innerHTML = `<div class="text-gray-400 text-center">${esc(T("nothing"))}</div>`; return; }
    if (rel !== shownRel) {
      shownRel = rel; cur = -1;
      el.innerHTML = `<div class="text-gray-400 text-center">${esc(T("loading"))}</div>`;
      const d = await lyricsOf(rel);
      if (rel !== shownRel) return;          // the song changed while loading
      lines = (d && d.lines) || []; synced = !!(d && d.synced);
      if (!lines.length) {
        el.innerHTML = `<div class="text-gray-300 text-center space-y-3"><div>${esc(T("none"))}</div>` +
          `<button type="button" data-find data-write-gate="tab.music" class="text-xs bg-gray-700 hover:bg-gray-600 px-3 py-1.5 rounded">${esc(T("find"))}</button></div>`;
        el.querySelector("[data-find]").onclick = async (ev) => {
          ev.stopPropagation();
          await find(rel, false);
          shownRel = ""; render();
        };
        if (window.applyFeatureVisibility) applyFeatureVisibility(el);   // Find writes the .lrc
        return;
      }
      el.innerHTML = lines.map((ln, i) =>
        `<p data-i="${i}" data-t="${ln.t == null ? "" : ln.t}" class="cim-lyric my-3 text-2xl font-bold leading-snug transition-all duration-300 ` +
        `${synced ? "text-white/35 cursor-pointer hover:text-white/70" : "text-white/90"}">${esc(ln.text) || "&#9834;"}</p>`).join("");
    }
    tick(true);
  }

  /** @brief Light the line being sung and keep it in the middle. */
  function tick(force) {
    if (!on || !synced || !lines.length) return;
    const a = $("audio_el");
    const t = a ? a.currentTime : 0;
    let i = -1;
    for (let k = 0; k < lines.length; k++) { if (lines[k].t <= t + 0.15) i = k; else break; }
    if (i === cur && !force) return;
    cur = i;
    const el = $("mp_lyrics");
    if (!el) return;
    el.querySelectorAll(".cim-lyric").forEach((p) => {
      const n = +p.dataset.i;
      p.classList.toggle("text-white", n === i);
      p.classList.toggle("scale-105", n === i);
      p.classList.toggle("text-white/35", n !== i);
    });
    const p = el.querySelector(`[data-i="${Math.max(0, i)}"]`);
    if (!p) return;
    const top = p.offsetTop - el.clientHeight / 2 + p.clientHeight / 2;
    if (typeof el.scrollTo === "function") el.scrollTo({ top, behavior: force ? "auto" : "smooth" });
    else el.scrollTop = top;
  }

  window.musicLyricsToggle = function () {
    on = !on;
    try { localStorage.setItem("cim.music.lyrics", on ? "1" : "0"); } catch (e) { }
    render();
  };

  function hookAudio() {
    const a = $("audio_el");
    if (!a) { setTimeout(hookAudio, 300); return; }
    if (a.__lyricsHooked) return;
    a.__lyricsHooked = true;
    a.addEventListener("timeupdate", () => tick(false));
    a.addEventListener("seeked", () => tick(true));
    a.addEventListener("loadstart", () => { if (on) render(); });
    a.addEventListener("play", () => { if (on && playingRel() !== shownRel) render(); });
  }

  // -- Track tab ----------------------------------------------------------------------
  async function find(rel, force) {
    const st = $("mt_lyrics_state");
    if (st) st.textContent = T("finding");
    let d = null;
    try {
      d = await fetch("/api/music/lyrics/fetch", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rel_path: rel, force: !!force })
      }).then((r) => r.json());
    } catch (e) { d = null; }
    if (d && d.success) cache[rel] = d;
    if (st) st.textContent = !d || !d.success ? ((d && d.error) || _t("errors.failed"))
      : T("result." + String(d.result || "").replace(/[^a-z_]/gi, "_"));
    if (rel === shownRel) { shownRel = ""; render(); }
    trackTab(rel);
    return d;
  }

  async function trackTab(rel) {
    const box = $("mt_lyrics");
    if (!box) return;
    box.textContent = rel ? T("loading") : "";
    const d = await lyricsOf(rel);
    if (rel !== (window.musicEditRel ? musicEditRel() : rel)) return;
    const src = $("mt_lyrics_src");
    if (src) src.textContent = d && d.source ? T("source." + d.source) + (d.synced ? " | " + T("synced") : "") : "";
    box.textContent = d && d.text ? d.text : T("none");
  }

  window.musicLyricsFind = function (force) {
    const rel = window.musicEditRel ? musicEditRel() : "";
    if (rel) find(rel, force);
  };

  function hookEditor() {
    if (typeof window.fillMusicEditor !== "function") { setTimeout(hookEditor, 300); return; }
    if (window.fillMusicEditor.__lyrics) return;
    const orig = window.fillMusicEditor;
    window.fillMusicEditor = function (s) {
      const r = orig.apply(this, arguments);
      const st = $("mt_lyrics_state"); if (st) st.textContent = "";
      trackTab(s ? s.rel_path : "");
      return r;
    };
    window.fillMusicEditor.__lyrics = true;
  }

  if (window.registerControlButton)
    registerControlButton("music_player_tools", { label: T("btn"), onclick: "musicLyricsToggle()", id: "mp_lyrics_btn",
                                                  variant: "secondary", title: T("btn_title") });
  hookAudio();
  hookEditor();
  if (on) setTimeout(render, 500);
  window.CIMLyrics = { render, tick, lyricsOf };
})();
