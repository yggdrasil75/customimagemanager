/** @file
 *  @brief The viewers (makeViewer: the main canvas, the review viewer) and the core image
 *  overlay: the draw items modules' overlay providers return (modules/overlay_kit.py has
 *  the format) asked from /api/overlay with the state a viewer holds, and drawn here on
 *  any 2D canvas. Colors are the theme's: the --cim-overlay-<tone> CSS variables.
 */

/** @property OVERLAY_TONES Each tone's color while the theme sets no --cim-overlay-<tone>. */
const OVERLAY_TONES = { accent: '#3b82f6', accent2: '#6366f1', accent3: '#0ea5e9', ok: '#22c55e',
  warn: '#f59e0b', danger: '#ef4444', muted: '#9ca3af', selected: '#10b981', ink: '#ffffff',
  ink_dark: '#000000' };
/** @property OVERLAY_LINES Stroke width of each weight class, in screen pixels. */
const OVERLAY_LINES = { none: 0, thin: 1, normal: 1.5, thick: 3, heavy: 4 };
const OVERLAY_DASHES = { solid: [], dashed: [5, 4], dotted: [2, 3] };
/** @property OVERLAY_HIGHLIGHT A highlighted item's tone, fill factor and line classes
 *  (overlay_kit.HIGHLIGHT). */
const OVERLAY_HIGHLIGHT = { tone: 'selected', fill: 1.6,
  line: { none: 'none', thin: 'normal', normal: 'thick', thick: 'heavy', heavy: 'heavy' } };
/** @property OVERLAY_DEBOUNCE_MS How long a viewer's state must hold before it is posted. */
const OVERLAY_DEBOUNCE_MS = 40;

/** @brief The overlay tones' colors under element `el` (the active theme's
 *  --cim-overlay-<tone> variables, OVERLAY_TONES where it sets none). */
function overlayColors(el) {
  let cs = null;
  try { cs = el && el.nodeType === 1 ? window.getComputedStyle(el) : null; } catch (e) { cs = null; }
  const out = {};
  for (const k in OVERLAY_TONES) {
    const v = cs ? String(cs.getPropertyValue('--cim-overlay-' + k.replace('_', '-')) || '').trim() : '';
    out[k] = v || OVERLAY_TONES[k];
  }
  return out;
}

const _pathCache = new Map();
/** @brief SVG path data as absolute commands: [['M', x, y] | ['L', x, y] |
 *  ['C', x1, y1, x2, y2, x, y] | ['Q', x1, y1, x, y] | ['Z']] (M L H V C Q Z, lower case
 *  relative; numbers after a command repeat it). Cached by `d`. */
function overlayPath(d) {
  const hit = _pathCache.get(d);
  if (hit) return hit;
  const toks = String(d || '').match(/[MmLlHhVvCcQqZz]|-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?/g) || [];
  const ops = [];
  let i = 0, cmd = '', x = 0, y = 0, sx = 0, sy = 0;
  const isNum = t => t !== undefined && !/^[A-Za-z]$/.test(t);
  const n = () => parseFloat(toks[i++]);
  while (i < toks.length) {
    if (!isNum(toks[i])) cmd = toks[i++];
    else if (!cmd) { i++; continue; }
    const rel = cmd === cmd.toLowerCase(), C = cmd.toUpperCase();
    const ox = rel ? x : 0, oy = rel ? y : 0;
    if (C === 'Z') { ops.push(['Z']); x = sx; y = sy; cmd = ''; continue; }
    const need = { M: 2, L: 2, H: 1, V: 1, C: 6, Q: 4 }[C];
    if (!need || !toks.slice(i, i + need).every(isNum) || i + need > toks.length) { i++; continue; }
    if (C === 'M') { x = ox + n(); y = oy + n(); sx = x; sy = y; ops.push(['M', x, y]); cmd = rel ? 'l' : 'L'; }
    else if (C === 'L') { x = ox + n(); y = oy + n(); ops.push(['L', x, y]); }
    else if (C === 'H') { x = ox + n(); ops.push(['L', x, y]); }
    else if (C === 'V') { y = oy + n(); ops.push(['L', x, y]); }
    else if (C === 'C') {
      const a = [ox + n(), oy + n(), ox + n(), oy + n(), ox + n(), oy + n()];
      x = a[4]; y = a[5]; ops.push(['C', ...a]);
    } else if (C === 'Q') {
      const a = [ox + n(), oy + n(), ox + n(), oy + n()];
      x = a[2]; y = a[3]; ops.push(['Q', ...a]);
    }
  }
  if (_pathCache.size > 300) _pathCache.clear();
  _pathCache.set(d, ops);
  return ops;
}

/** @brief An item's bounds [x, y, w, h] in 0..1 of the picture (where its badge goes and
 *  what a hit test covers); null when it has none. */
function overlayBounds(it) {
  if (it.box && it.shape !== 'path') return it.box;
  let pts = it.points;
  if (it.shape === 'point') { const a = it.at; return [a[0], a[1], 0, 0]; }
  if (it.shape === 'text') return [it.at[0], it.at[1], 0, 0];
  if (it.shape === 'path') {
    if (it.box) return it.box;
    pts = [];
    for (const op of overlayPath(it.d)) for (let k = 1; k < op.length; k += 2) pts.push([op[k], op[k + 1]]);
  }
  if (!pts || !pts.length) return null;
  const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
  const x0 = Math.min(...xs), y0 = Math.min(...ys);
  return [x0, y0, Math.max(...xs) - x0, Math.max(...ys) - y0];
}

/** @brief Trace an item's outline on context `c` as the current path (dw x dh pixels). */
function overlayTrace(c, it, dw, dh, z) {
  const P = (x, y) => [x * dw, y * dh];
  c.beginPath();
  if (it.shape === 'rect') { const [x, y, w, h] = it.box; c.rect(x * dw, y * dh, w * dw, h * dh); }
  else if (it.shape === 'ellipse') {
    const [x, y, w, h] = it.box;
    c.ellipse((x + w / 2) * dw, (y + h / 2) * dh, Math.abs(w * dw / 2), Math.abs(h * dh / 2), 0, 0, Math.PI * 2);
  } else if (it.shape === 'polygon' || it.shape === 'polyline') {
    it.points.forEach((p, i) => (i ? c.lineTo(...P(p[0], p[1])) : c.moveTo(...P(p[0], p[1]))));
    if (it.shape === 'polygon') c.closePath();
  } else if (it.shape === 'point') {
    c.arc(it.at[0] * dw, it.at[1] * dh, it.radius / z, 0, Math.PI * 2);
  } else if (it.shape === 'path') {
    const b = it.box || [0, 0, 1, 1];
    const M = (x, y) => [(b[0] + x * b[2]) * dw, (b[1] + y * b[3]) * dh];
    for (const op of overlayPath(it.d)) {
      if (op[0] === 'M') c.moveTo(...M(op[1], op[2]));
      else if (op[0] === 'L') c.lineTo(...M(op[1], op[2]));
      else if (op[0] === 'C') c.bezierCurveTo(...M(op[1], op[2]), ...M(op[3], op[4]), ...M(op[5], op[6]));
      else if (op[0] === 'Q') c.quadraticCurveTo(...M(op[1], op[2]), ...M(op[3], op[4]));
      else c.closePath();
    }
  }
}

const _overlayImages = new Map();
/** @brief Draw a draw list (overlay items in z-order) on a 2D context whose image space is
 *  dw x dh pixels; at zoom z line widths, dashes, radii and text are divided by z so
 *  they keep their screen size.
 *  @param opts  {masks: false hides "mask" items (the Masks toggle), redraw: called when
 *               an image item's picture arrives, highlight: [{region} | {provider?, hit}]
 *               the hovered / selected items, drawn as OVERLAY_HIGHLIGHT says}. Providers
 *               in cimOverlay.hidden are skipped.
 */
function drawOverlay(c, items, dw, dh, z, opts) {
  z = z || 1; opts = opts || {};
  const col = overlayColors(c.canvas);
  for (const raw of items || []) {
    if (window.cimOverlay.hidden.has(raw.provider) || (raw.group === 'mask' && opts.masks === false)) continue;
    const it = overlayStyled(raw, opts.highlight);
    const alpha = it.opacity == null ? 1 : it.opacity;
    c.save();
    if (it.shape === 'text' || (it.shape === 'glyph')) {
      const size = it.shape === 'text' ? it.size / z : it.box[3] * dh;
      c.font = `${size}px sans-serif`; c.globalAlpha = alpha; c.fillStyle = col[it.tone];
      const s = it.shape === 'text' ? it.text : it.glyph;
      const x = it.shape === 'text' ? it.at[0] * dw : (it.box[0] + it.box[2] / 2) * dw - c.measureText(s).width / 2;
      const y = (it.shape === 'text' ? it.at[1] * dh : it.box[1] * dh) + size * 0.85;
      c.fillText(s, x, y);
    } else if (it.shape === 'image') {
      let img = _overlayImages.get(it.src);
      if (!img) { img = new Image(); img.onload = () => opts.redraw && opts.redraw(); img.src = it.src; _overlayImages.set(it.src, img); }
      if (img.complete && img.naturalWidth) {
        c.globalAlpha = alpha;
        const [x, y, w, h] = it.box; c.drawImage(img, x * dw, y * dh, w * dw, h * dh);
      }
    } else {
      overlayTrace(c, it, dw, dh, z);
      if (it.fill > 0) { c.globalAlpha = alpha * it.fill; c.fillStyle = col[it.fill_tone || it.tone]; c.fill(it.fill_rule || 'nonzero'); }
      const lw = OVERLAY_LINES[it.line] == null ? 1.5 : OVERLAY_LINES[it.line];
      if (lw > 0 && it.shape !== 'point') {
        c.globalAlpha = alpha; c.strokeStyle = col[it.tone]; c.lineWidth = lw / z;
        c.setLineDash((OVERLAY_DASHES[it.dash] || []).map(v => v / z)); c.stroke(); c.setLineDash([]);
      }
    }
    c.restore();
    if (it.label || it.caption) overlayBadge(c, it, col, dw, dh, z);
  }
}

/** @brief An item's number badge (label, inside its top-left corner or above it) and its
 *  caption (a tab above), in its tone with `ink` text. */
function overlayBadge(c, it, col, dw, dh, z) {
  const b = overlayBounds(it);
  if (!b) return;
  const x = b[0] * dw, y = b[1] * dh;
  c.save();
  c.font = `${12 / z}px sans-serif`;
  if (it.label) {
    const above = it.label_at === 'above';
    const w = c.measureText(it.label).width + 6 / z;
    c.fillStyle = col[it.tone]; c.fillRect(x, above ? Math.max(0, y - 15 / z) : y, w, 14 / z);
    c.fillStyle = col[it.ink || 'ink']; c.fillText(it.label, x + 3 / z, above ? Math.max(10 / z, y - 4 / z) : y + 11 / z);
  }
  if (it.caption) {
    const w = c.measureText(it.caption).width + 8 / z;
    c.fillStyle = col[it.tone]; c.fillRect(x, Math.max(0, y - 18 / z), w, 18 / z);
    c.fillStyle = col[it.ink || 'ink']; c.fillText(it.caption, x + 4 / z, Math.max(13 / z, y - 5 / z));
  }
  c.restore();
}

/** @brief Does highlight entry `h` name item `it`? {region} names every item standing for
 *  that region, {provider?, hit} the items with that hit id (of that provider). */
function overlayNames(h, it) {
  if (!h) return false;
  if (h.region != null) return it.region === h.region;
  return h.hit != null && it.hit === h.hit && (!h.provider || it.provider === h.provider);
}

/** @brief Item `it` as drawn while highlighted (OVERLAY_HIGHLIGHT), or `it` itself when no
 *  entry of `highlight` names it. */
function overlayStyled(it, highlight) {
  if (!highlight || !highlight.length || !highlight.some(h => overlayNames(h, it))) return it;
  const H = OVERLAY_HIGHLIGHT;
  return Object.assign({}, it, { tone: H.tone, line: H.line[it.line] || 'thick',
    fill: Math.min(1, (it.fill || 0) * H.fill), caption: it.caption || it.hover || '' });
}

/** @brief The item with a hit id under (x, y), 0..1 of the picture: the one with the
 *  smallest bounds (a box inside another stays reachable), the topmost of equals.
 *  @return {provider, hit, region}, or null. */
function overlayHitAt(items, x, y) {
  let best = null, area = Infinity;
  for (let i = (items || []).length - 1; i >= 0; i--) {
    const it = items[i];
    if (it.hit == null || window.cimOverlay.hidden.has(it.provider)) continue;
    const b = overlayBounds(it);
    if (!b || x < b[0] || x > b[0] + b[2] || y < b[1] || y > b[1] + b[3]) continue;
    if (b[2] * b[3] < area) { area = b[2] * b[3]; best = it; }
  }
  return best ? { provider: best.provider, hit: best.hit, region: best.region } : null;
}

// Requests by body, shared by every viewer that asks for the same state (the main viewer
// and the popout), and what each viewer (by key) shows.
const _overlayReqs = new Map();
const _overlayViews = {};
let _overlayPending = null;
let _overlayProviders = [];

/** @brief Send request `req` (GET for a file's saved state, else POST) and hand its reply
 *  to every viewer still showing that state. */
function _overlaySend(svc, req) {
  _overlayPending = _overlayPending === req ? null : _overlayPending;
  req.sent = true;
  const p = req.saved
    ? fetch(svc.url + '/' + encodeURIComponent(req.filename).replace(/%2F/g, '/'))
    : fetch(svc.url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: req.body });
  p.then(r => r.json()).then(d => {
    req.done = true;
    req.items = (d && d.success && d[svc.items || 'items']) || [];
    if (d && d.success && Array.isArray(d.providers)) overlaySetProviders(d.providers);
    for (const key in _overlayViews) {
      const v = _overlayViews[key];
      if (v.body !== req.body) continue;
      v.items = req.items; v.fresh = true;
      if (v.redraw) v.redraw(v.items);
    }
  }).catch(() => { _overlayReqs.delete(req.body); });
}

/** @brief The draw list for what viewer `key` shows: the reply for its file and context,
 *  asked once per distinct state and shared by every viewer asking the same (a file's
 *  saved state at once with GET, a live one posted after OVERLAY_DEBOUNCE_MS). Hover and
 *  selection are not part of the state: drawOverlay's `highlight` draws them. [] while no
 *  module offers the "overlay" client service; a new file drops the old list.
 *  @param context  {regions?, pinned?, decisions?, ...}: what the providers draw from;
 *                  empty (or null) asks for the file's saved state.
 *  @param redraw   called with the list when a new one arrives. */
function overlayList(key, filename, context, redraw) {
  const svc = clientService('overlay');
  if (!svc || !svc.url) return [];
  filename = filename || null;
  const ctx = context || {};
  const body = JSON.stringify({ filename, context: ctx });
  const v = _overlayViews[key] || (_overlayViews[key] = { body: null, file: undefined, items: [], fresh: false });
  v.redraw = redraw;
  if (v.file !== filename) {
    if (v.file) overlayForget(v.file);
    v.file = filename; v.items = []; v.fresh = false;
  }
  if (v.body === body) return v.items;
  v.body = body; v.fresh = false;
  let req = _overlayReqs.get(body);
  if (!req) {
    req = { body, filename, saved: !!filename && !Object.keys(ctx).length, items: [], done: false, sent: false };
    _overlayReqs.set(body, req);
    while (_overlayReqs.size > 12) _overlayReqs.delete(_overlayReqs.keys().next().value);
    if (req.saved) _overlaySend(svc, req);
    else {
      // a newer live state replaces one not sent yet (edits in quick succession)
      if (_overlayPending && !_overlayPending.sent) {
        clearTimeout(_overlayPending.timer); _overlayReqs.delete(_overlayPending.body);
      }
      _overlayPending = req;
      req.timer = setTimeout(() => _overlaySend(svc, req), OVERLAY_DEBOUNCE_MS);
    }
  } else if (req.done) {
    v.items = req.items; v.fresh = true;
  }
  return v.items;
}

/** @brief Drop every remembered reply about `filename` (its saved state may have changed:
 *  the file is opened again), so the next ask goes to the server. */
function overlayForget(filename) {
  for (const [body, req] of _overlayReqs) if (req.filename === filename && req.sent) _overlayReqs.delete(body);
  for (const key in _overlayViews) if (_overlayViews[key].file === filename) _overlayViews[key].body = null;
}

/** @brief The last draw list a viewer (`key`) received, without asking again. */
function overlayLast(key) { return (_overlayViews[key] || {}).items || []; }

/** @brief The region index of the item under (x, y), 0..1 of the picture, in viewer
 *  `key`'s draw list; -1 when there is none or the list is not yet the one for what the
 *  viewer holds (an edit is on its way), so a click never acts on a stale index. */
function overlayRegionAt(key, x, y) {
  const v = _overlayViews[key];
  if (!v || !v.fresh) return -1;
  const h = overlayHitAt(v.items, x, y);
  return h && h.region != null ? h.region : -1;
}

/** @brief The tone of the item standing for region `index` in a draw list (the editor's
 *  region list dots), "accent" when none does. */
function overlayRegionTone(items, index) {
  const it = (items || []).find(x => x.region === index && x.group !== 'mask');
  return it ? it.tone : 'accent';
}

/** @brief Remember the overlay providers a reply listed ({name, label, layer}) and draw
 *  the layer toggles: a checkbox per provider in every [data-overlay-layers] element
 *  while more than one provider draws. */
function overlaySetProviders(list) {
  const sig = p => p.map(x => x.name + '\u0000' + x.label).join('\u0001');
  if (sig(list) === sig(_overlayProviders)) return;
  _overlayProviders = list.slice();
  overlayRenderLayers();
}

function overlayRenderLayers() {
  const many = _overlayProviders.length > 1;
  document.querySelectorAll('[data-overlay-layers]').forEach(el => {
    el.classList.toggle('hidden', !many);
    el.title = _t('viewer.layers_title');
    el.innerHTML = !many ? '' : _overlayProviders.map(p => `<label class="text-xs text-gray-300 flex items-center gap-1 cursor-pointer">
      <input type="checkbox" class="accent-blue-500" data-overlay-layer="${_esc(p.name)}" ${window.cimOverlay.hidden.has(p.name) ? '' : 'checked'}>
      ${_esc(p.label)}</label>`).join('');
    el.querySelectorAll('[data-overlay-layer]').forEach(cb =>
      cb.addEventListener('change', () => window.cimOverlay.toggle(cb.dataset.overlayLayer, cb.checked)));
  });
}

window.cimOverlay = window.cimOverlay || { hidden: new Set() };
Object.assign(window.cimOverlay, {
  draw: drawOverlay, list: overlayList, hitAt: overlayHitAt, regionAt: overlayRegionAt, colors: overlayColors,
  regionTone: overlayRegionTone, forget: overlayForget,
  /** @brief The overlay providers the last reply listed: [{name, label, layer}]. */
  providers() { return _overlayProviders.slice(); },
  /** @brief Show or hide one provider's items in every viewer (a layer toggle); the
   *  viewers redraw and every toggle follows. */
  toggle(name, on) {
    if (on) this.hidden.delete(name); else this.hidden.add(name);
    document.querySelectorAll('[data-overlay-layer]').forEach(cb => {
      if (cb.dataset.overlayLayer === name) cb.checked = !!on; });
    for (const key in _overlayViews) if (_overlayViews[key].redraw) _overlayViews[key].redraw(_overlayViews[key].items);
  },
});

/** @brief What the main viewer and the popout ask the overlay for (the same, so they share
 *  one request): the regions once they differ from the file's saved ones (until then the
 *  file's saved state, asked at once when a file opens) and the pinned box. */
function mainOverlayContext() {
  const ctx = {};
  if (currentRegionsFile === window.currentFile && JSON.stringify(currentRegions) !== currentRegionsSaved)
    ctx.regions = currentRegions;
  if (highlightRegionBox) ctx.pinned = highlightRegionBox;
  return ctx;
}

/** @brief The main viewer's and the popout's highlight: the active region and a hovered
 *  item of another provider (one standing for no region). */
function mainOverlayHighlight() {
  const out = activeRegionIdx >= 0 ? [{ region: activeRegionIdx }] : [];
  if (window.cimOverlay.hover) out.push(window.cimOverlay.hover);
  return out;
}

function makeViewer(prefix, opts) {
  opts = opts || {};
  const P = id => document.getElementById(prefix + id);
  const NS = 'http://www.w3.org/2000/svg';
  const PALETTE = ['#f87171','#60a5fa','#34d399','#fbbf24','#c084fc','#22d3ee','#fb923c','#a3e635'];
  const EPS = 0.04;
  const VIDEO_RE = /\.(mp4|webm|mkv|mov|avi|m4v|mpg|mpeg|wmv|flv|ts|ogv)$/i;

  const isMain = (prefix === '');
  // In review mode the instance keeps its OWN regions + per-box decisions and
  // renders them; in main mode it reads the shared currentRegions global.
  const self = {
    prefix,
    isMain,
    canvas: P('media_canvas'),
    mediaVideo: P('media_video'),
    mediaAnim: P('media_anim'),
    imgObj: new Image(),
    // review-only state
    regions: [],
    decisions: {},
    onRegionsChanged: null,   // review supplies this to keep its panel in sync
  };
  self.ctx = self.canvas ? self.canvas.getContext('2d') : null;
  const canvas = self.canvas, mediaVideo = self.mediaVideo, imgObj = self.imgObj, ctx = self.ctx;
  const mediaAnim = self.mediaAnim;

  /** @brief -- which regions/toggles this instance draws -- */
  function regionsFor() { return isMain ? currentRegions : self.regions; }
  function regionsVisible() {
    const t = P('toggle_regions');
    return t ? t.checked : true;    // review viewer has no toggle -> always on
  }

  /** @brief -- image canvas draw -- */
  function drawCanvas() {
    if (!imgObj.src || !imgObj.width) return;
    const p = canvas.parentElement, pw = p.clientWidth, ph = p.clientHeight;
    const asp = imgObj.width / imgObj.height;
    let dw = pw, dh = dw / asp;
    if (dh > ph) { dh = ph; dw = dh * asp; }
    canvas.width = dw; canvas.height = dh;
    canvas.style.left = `${(pw - dw) / 2}px`; canvas.style.top = `${(ph - dh) / 2}px`;
    ctx.clearRect(0, 0, dw, dh); ctx.drawImage(imgObj, 0, 0, dw, dh);
    if (regionsVisible()) {
      const masksOn = (function(){ const t = P('toggle_masks'); return !t || t.checked; })();
      const context = isMain ? mainOverlayContext() : { regions: regionsFor(), decisions: self.decisions };
      const items = overlayList(prefix || 'main', isMain ? window.currentFile : null, context, () => {
        drawCanvas();
        if (isMain && typeof paintRegionDots === 'function') paintRegionDots();
      });
      drawOverlay(ctx, items, dw, dh, 1,
        { masks: masksOn, redraw: drawCanvas, highlight: isMain ? mainOverlayHighlight() : [] });
    }
    if (isMain) {
      runCanvasOverlays(ctx, dw, dh, 1);
      if (drawing) { ctx.strokeStyle = '#FCD34D'; ctx.lineWidth = 1.5;
        ctx.strokeRect(startX, startY, curX - startX, curY - startY); }
    }
  }

  /** @brief Choose side-by-side vs stacked layout based on image orientation, then
   *  draw. Only the main editor pane has an #editor_region to toggle; the
   *  review viewer just needs the redraw.
   *  Toggle the #editor_region between side-by-side (vertical) and stacked
   *  (horizontal) based on the media's orientation. Shared by images, videos,
   *  and animated assets so every media type places the right/bottom pane the
   *  same way. w/h of 0 (unknown) falls back to side-by-side.
   */
  function applyMediaLayout(w, h) {
    const reg = isMain ? document.getElementById('editor_region') : null;
    if (!reg) return;
    const vertical = !(w && h) || h >= w; // portrait/square/unknown -> side-by-side
    reg.classList.toggle('vertical', vertical);
    reg.classList.toggle('horizontal', !vertical);
  }

  function applyEditorLayout() {
    applyMediaLayout(imgObj.naturalWidth, imgObj.naturalHeight);
    requestAnimationFrame(() => { if (imgObj.width) drawCanvas(); });
  }

  imgObj.onload = () => { applyEditorLayout(); };

  // -- canvas box-editing events (MAIN pane only - review is read-only draw) --
  if (isMain && canvas) {
    const boxesEditable = () =>
      !window.CIMFeatures || window.CIMFeatures.canWrite('annot.boxes');
    const regionAt = e => overlayRegionAt('main', e.offsetX / canvas.width, e.offsetY / canvas.height);
    canvas.addEventListener('mousedown', e => {
      if (!editorReady()) return;
      if (!boxesEditable()) return;   // read-only: no create/confirm/edit via canvas
      if (e.button === 0) { startX = e.offsetX; startY = e.offsetY; drawing = true; }
      else if (e.button === 1) {
        e.preventDefault();
        if (!regionsVisible()) return;
        const i = regionAt(e), b = currentRegions[i];
        if (!b) return;
        if (b.confirmed === false) { b.confirmed = true; drawCanvas(); triggerAutosave(); }
        else {
          _suppressPaste = true; setTimeout(() => _suppressPaste = false, 400);
          editingBoxIdx = i;
          document.getElementById('modal_region_name').value = b.class_name;
          document.getElementById('region_modal').classList.remove('hidden');
          setTimeout(() => document.getElementById('modal_region_name').focus(), 80);
        }
      }
    });
    canvas.addEventListener('mousemove', e => {
      if (drawing) { curX = e.offsetX; curY = e.offsetY; drawCanvas(); return; }
      if (!regionsVisible()) return;
      // hover only redraws here: the draw list stays, the highlight follows the pointer
      const h = overlayHitAt(overlayLast('main'), e.offsetX / canvas.width, e.offsetY / canvas.height);
      const i = h && h.region != null ? h.region : -1;
      const other = h && h.region == null ? h : null, was = window.cimOverlay.hover;
      window.cimOverlay.hover = other;
      if (i !== activeRegionIdx) setActiveRegion(i);
      else if (JSON.stringify(other) !== JSON.stringify(was || null)) drawCanvas();
    });
    canvas.addEventListener('auxclick', e => { if (e.button === 1) e.preventDefault(); });
    canvas.addEventListener('mouseup', e => {
      if (!drawing || e.button !== 0) return; drawing = false; curX = e.offsetX; curY = e.offsetY;
      const x1 = Math.min(startX, curX), x2 = Math.max(startX, curX),
            y1 = Math.min(startY, curY), y2 = Math.max(startY, curY);
      if (x2 - x1 < 10 || y2 - y1 < 10) { drawCanvas(); return; }
      if (!document.getElementById('toggle_regions').checked)
        document.getElementById('toggle_regions').checked = true;
      pendingBox = { cx: ((x1 + x2) / 2) / canvas.width, cy: ((y1 + y2) / 2) / canvas.height,
                     w: (x2 - x1) / canvas.width, h: (y2 - y1) / canvas.height };
      document.getElementById('modal_region_name').value = '';
      document.getElementById('region_modal').classList.remove('hidden');
      setTimeout(() => document.getElementById('modal_region_name').focus(), 80);
    });
    canvas.addEventListener('contextmenu', e => {
      e.preventDefault(); if (!editorReady() || !regionsVisible()) return;
      if (!boxesEditable()) return;   // read-only: no delete-box via right-click
      const i = regionAt(e);
      if (i >= 0 && currentRegions[i]) { currentRegions.splice(i, 1); drawCanvas(); triggerAutosave(); }
    });
  }

  /** @brief -- video overlay (time-indexed boxes + custom scrub bar) -- */
  const vt = (() => {
    const svg = P('vt_overlay'), bar = P('vt_bar'), playB = P('vt_play'),
          seek = P('vt_seek'), timeEl = P('vt_time'), autoB = P('vt_auto'),
          dlist = document.getElementById('vt_labels'), cont = P('canvas_container');
    let file = null, doc = { tracks: [] }, W = 1, H = 1, saveTimer = null,
        drag = null, pending = null, selId = null, loaded = false, unsaved = null, saving = null;

    // On pages that don't mount this viewer's markup (e.g. a standalone page
    // that only uses the rv_ instance), the video-overlay nodes are absent.
    // Return a no-op stub so construction can't null-deref mediaVideo/cont.
    if (!svg || !mediaVideo || !cont) {
      return { enable() {}, disable() {}, commitTag() {}, cancelTag() {},
        renderList() {}, rename() {}, confirm() {}, remove() {}, setActive() {},
        toggleKey() {}, _draw() {} };
    }

    const colorOf = id => PALETTE[Math.max(0, doc.tracks.findIndex(t => t.id === id)) % PALETTE.length];
    const onKey = (tr, t) => tr.keyframes.some(k => Math.abs(k.t - t) < EPS);
    const fmt = s => (isFinite(s) ? `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}` : '0:00');

    function boxAt(tr, t) {
      const k = tr.keyframes; if (!k.length || t < k[0].t || t > k[k.length - 1].t) return null;
      let prev = null, nxt = null;
      for (const kf of k) { if (kf.t <= t) prev = kf; else { nxt = kf; break; } }
      if (!prev || prev.outside) return null;
      if (!nxt || prev.t === t) return { cx: prev.cx, cy: prev.cy, w: prev.w, h: prev.h };
      const f = (t - prev.t) / (nxt.t - prev.t);
      return { cx: prev.cx + (nxt.cx - prev.cx) * f, cy: prev.cy + (nxt.cy - prev.cy) * f,
               w: prev.w + (nxt.w - prev.w) * f, h: prev.h + (nxt.h - prev.h) * f };
    }
    function layout() {
      if (svg.classList.contains('hidden')) return;
      const c = cont.getBoundingClientRect(), v = mediaVideo.getBoundingClientRect();
      W = Math.max(1, v.width); H = Math.max(1, v.height);
      svg.style.left = (v.left - c.left) + 'px'; svg.style.top = (v.top - c.top) + 'px';
      svg.style.width = W + 'px'; svg.style.height = H + 'px';
      svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    }
    function rect(x, y, w, h, stroke, dash, sw) {
      const r = document.createElementNS(NS, 'rect');
      r.setAttribute('x', x); r.setAttribute('y', y); r.setAttribute('width', w); r.setAttribute('height', h);
      r.setAttribute('fill', 'none'); r.setAttribute('stroke', stroke); r.setAttribute('stroke-width', sw || 2);
      if (dash) r.setAttribute('stroke-dasharray', dash); return r;
    }
    function draw() {
      if (svg.classList.contains('hidden')) return;
      layout();
      while (svg.firstChild) svg.removeChild(svg.firstChild);
      const t = mediaVideo.currentTime || 0;
      for (const tr of doc.tracks) {
        const b = boxAt(tr, t); if (!b) continue;
        const col = colorOf(tr.id), sel = tr.id === selId, conf = (tr.confirmed !== false);
        const x = (b.cx - b.w / 2) * W, y = (b.cy - b.h / 2) * H, w = b.w * W, h = b.h * H;
        svg.appendChild(rect(x, y, w, h, col, conf ? null : '6 4', sel ? 3.5 : 2));
        if (tr.label) {
          const fs = 13, pad = 3, tw = tr.label.length * fs * 0.6 + pad * 2;
          svg.appendChild(rect(x, Math.max(0, y - fs - pad * 2), tw, fs + pad * 2, col, null, 0)).setAttribute('fill', col);
          const tx = document.createElementNS(NS, 'text');
          tx.setAttribute('x', x + pad); tx.setAttribute('y', Math.max(fs, y - pad));
          tx.setAttribute('font-size', fs); tx.setAttribute('font-family', 'sans-serif');
          tx.setAttribute('fill', '#111'); tx.textContent = tr.label; svg.appendChild(tx);
        }
      }
      if (drag && drag.x1 != null) {
        const x = Math.min(drag.x0, drag.x1) * W, y = Math.min(drag.y0, drag.y1) * H;
        svg.appendChild(rect(x, y, Math.abs(drag.x1 - drag.x0) * W, Math.abs(drag.y1 - drag.y0) * H, '#fff', '3 3', 2));
      }
    }
    function renderList(el) {
      if (dlist) {
        dlist.innerHTML = '';
        [...new Set(doc.tracks.map(t => t.label).filter(Boolean))].forEach(l => {
          const o = document.createElement('option'); o.value = l; dlist.appendChild(o); });
      }
      if (!doc.tracks.length) { el.innerHTML = ''; el.classList.add('hidden'); return; }
      el.classList.remove('hidden');
      const t = mediaVideo.currentTime || 0;
      el.innerHTML = doc.tracks.map(tr => {
        const conf = (tr.confirmed !== false), here = onKey(tr, t), vis = boxAt(tr, t) != null;
        return `<div class="rrow flex items-center gap-1 text-xs px-1 py-0.5 rounded ${tr.id === selId ? 'bg-gray-700' : ''}" data-tid="${tr.id}"
          onmouseenter="setActiveRegion('${tr.id}')" onmouseleave="setActiveRegion(-1)">
          <span class="inline-block w-2 h-2 rounded-full flex-shrink-0" style="background:${conf ? '#3B82F6' : '#F59E0B'}"></span>
          <input class="flex-1 min-w-0 bg-transparent ${vis ? 'text-white' : 'text-gray-500'} border-b border-transparent focus:border-gray-500 focus:outline-none"
            value="${_esc(tr.label || '')}" onchange="renameRegion('${tr.id}', this.value)">
          <span class="text-[9px] text-gray-500 flex-shrink-0" title="${_t('viewer.keyframes')}">${tr.keyframes.length}k</span>
          <button class="px-1 flex-shrink-0 ${here ? 'text-blue-400' : 'text-gray-500'}" title="${here ? _t('viewer.keyframe_remove') : _t('viewer.keyframe_add')}"
            onclick="vtOverlay.toggleKey('${tr.id}')">${here ? '◆' : '◇'}</button>
          ${conf ? `<span class="text-[9px] text-blue-400 flex-shrink-0">${_t('viewer.ok')}</span>`
                 : `<button class="text-amber-400 px-1 flex-shrink-0" title="${_t('viewer.confirm_subject')}" onclick="confirmRegion('${tr.id}')">✓</button>`}
          <button class="text-red-400 px-1 flex-shrink-0" title="${_t('viewer.delete_subject')}" onclick="deleteRegion('${tr.id}')">✕</button>
        </div>`;
      }).join('');
    }
    function refresh() { if (isMain) renderRegionsList(); draw(); }

    function pointerNorm(e) {
      const r = svg.getBoundingClientRect();
      return [Math.min(1, Math.max(0, (e.clientX - r.left) / W)),
              Math.min(1, Math.max(0, (e.clientY - r.top) / H))];
    }
    // Video box editing is a main-pane affair (uses the shared tag modal).
    if (isMain) {
      svg.addEventListener('mousedown', e => {
        if (e.button !== 0) return;
        if (window.CIMFeatures && !window.CIMFeatures.canWrite('annot.boxes')) return;
        const [x, y] = pointerNorm(e); drag = { x0: x, y0: y }; e.preventDefault();
      });
      window.addEventListener('mousemove', e => {
        if (!drag) return; const [x, y] = pointerNorm(e); drag.x1 = x; drag.y1 = y; draw();
      });
      window.addEventListener('mouseup', e => {
        if (!drag) return; const d = drag; drag = null;
        if (d.x1 == null) { draw(); return; }
        const w = Math.abs(d.x1 - d.x0), h = Math.abs(d.y1 - d.y0);
        if (w < 0.01 || h < 0.01) { draw(); return; }
        const t = mediaVideo.currentTime || 0; let preset = '';
        for (const tr of doc.tracks) { const b = boxAt(tr, t);
          if (b && Math.abs(b.cx - (d.x0 + d.x1) / 2) < b.w / 2 && Math.abs(b.cy - (d.y0 + d.y1) / 2) < b.h / 2) { preset = tr.label; break; } }
        pending = { cx: (d.x0 + d.x1) / 2, cy: (d.y0 + d.y1) / 2, w, h, t };
        openTagModal(preset);
      });
      svg.addEventListener('contextmenu', e => {
        e.preventDefault(); const [x, y] = pointerNorm(e); const t = mediaVideo.currentTime || 0;
        for (const tr of doc.tracks) { const b = boxAt(tr, t);
          if (b && Math.abs(b.cx - x) < b.w / 2 && Math.abs(b.cy - y) < b.h / 2) {
            tr.keyframes = tr.keyframes.filter(k => Math.abs(k.t - t) >= EPS);
            doc.tracks = doc.tracks.filter(x => x.keyframes.length); refresh(); save(); break; } }
      });
    }
    function openTagModal(preset) {
      const inp = document.getElementById('modal_region_name');
      inp.value = preset || ''; vtTagging = true;
      document.getElementById('region_modal').classList.remove('hidden');
      setTimeout(() => { inp.focus(); inp.select(); }, 80);
    }
    function commitTag(label) {
      vtTagging = false;
      if (!pending) return;
      const lbl = (label || '').trim() || 'object';
      let tr = doc.tracks.find(t => (t.label || '').toLowerCase() === lbl.toLowerCase());
      if (!tr) { tr = { id: 't_' + Math.random().toString(36).slice(2, 10), label: lbl, class_name: lbl, confirmed: true, keyframes: [] }; doc.tracks.push(tr); }
      const t = Math.round(pending.t * 1000) / 1000;
      let kf = tr.keyframes.find(k => Math.abs(k.t - t) < EPS);
      if (!kf) { kf = { t }; tr.keyframes.push(kf); }
      kf.cx = pending.cx; kf.cy = pending.cy; kf.w = pending.w; kf.h = pending.h; delete kf.outside;
      tr.keyframes.sort((a, b) => a.t - b.t); selId = tr.id; pending = null; refresh(); save();
    }
    function cancelTag() { vtTagging = false; pending = null; draw(); }

    playB.onclick = () => { mediaVideo.paused ? mediaVideo.play() : mediaVideo.pause(); };
    seek.addEventListener('input', () => {
      if (mediaVideo.duration) mediaVideo.currentTime = (seek.value / 1000) * mediaVideo.duration; });
    function syncBar() {
      playB.textContent = mediaVideo.paused ? '▶' : '❚❚';
      if (mediaVideo.duration) { seek.value = Math.round((mediaVideo.currentTime / mediaVideo.duration) * 1000); }
      timeEl.textContent = `${fmt(mediaVideo.currentTime)} / ${fmt(mediaVideo.duration)}`;
    }
    autoB.onclick = async () => {
      if (!file || !loaded) return;
      const mine = file, was = doc;
      autoB.disabled = true; const old = autoB.textContent; autoB.textContent = _t('viewer.detecting');
      try {
        const r = await fetch(`/api/video_detect/${encodeURIComponent(mine)}`, { method: 'POST' }).then(r => r.json());
        if (r.success && r.tracks?.length) {
          const to = file === mine ? doc : was;
          to.tracks = to.tracks.concat(r.tracks);
          if (to === doc) { refresh(); save(); } else post(mine, to.tracks);
        }
        else alert(r.error || _t('viewer.no_objects'));
      } catch (_) { alert(_t('viewer.autodetect_failed')); }
      autoB.textContent = old; autoB.disabled = false;
    };
    ['timeupdate', 'loadedmetadata', 'play'].forEach(ev => {
      mediaVideo.addEventListener(ev, () => { syncBar(); draw(); }); });
    ['seeked', 'pause'].forEach(ev => {
      mediaVideo.addEventListener(ev, () => { syncBar(); if (isMain && !svg.classList.contains('hidden')) renderRegionsList(); }); });
    window.addEventListener('resize', layout);
    new ResizeObserver(() => { if (!svg.classList.contains('hidden')) draw(); }).observe(cont);

    function trackAt(id) { return doc.tracks.find(t => t.id === id); }
    /** @brief Store a video's tracks, after the save before it. */
    function post(name, tracks) {
      const body = JSON.stringify({ tracks });
      saving = Promise.resolve(saving).then(() => fetch(`/api/video_tracks/${encodeURIComponent(name)}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body }).then(r => r.json()))
        .then(r => { if (!r.success) throw new Error(r.error || ''); })
        .catch(() => { if (typeof showToast === 'function') showToast(_t('editor.save_failed', { file: name })); });
      return saving;
    }
    /** @brief Save the open video's tracks a moment from now. */
    function save() {
      if (!file || !loaded) return;
      clearTimeout(saveTimer);
      unsaved = { file, doc };
      saveTimer = setTimeout(flush, 400);
    }
    /** @brief Save waiting track edits at once, to the video they were made on. */
    function flush() {
      clearTimeout(saveTimer);
      const u = unsaved; unsaved = null;
      if (u) post(u.file, u.doc.tracks);
    }
    return {
      async enable(fn) {
        flush();
        file = fn; loaded = false; selId = null; pending = null; drag = null;
        const mine = doc = { tracks: [] };
        svg.classList.remove('hidden'); bar.classList.remove('hidden');
        svg.style.pointerEvents = isMain ? 'auto' : 'none'; svg.style.cursor = 'crosshair';
        try {
          await saving;
          const r = await fetch(`/api/video_tracks/${encodeURIComponent(fn)}`).then(r => r.json());
          if (doc !== mine) return;
          if (r.success) { doc = { tracks: r.tracks || [] }; loaded = true; }
        } catch (_) { if (doc !== mine) return; }
        syncBar(); refresh();
      },
      disable() {
        flush();
        file = null; loaded = false; doc = { tracks: [] }; pending = null; drag = null;
        if (isMain) vtTagging = false;
        svg.classList.add('hidden'); bar.classList.add('hidden');
        while (svg.firstChild) svg.removeChild(svg.firstChild);
      },
      commitTag, cancelTag, renderList,
      rename(id, name) { const tr = trackAt(id); if (tr) { tr.label = (name || '').trim(); tr.class_name = tr.label || 'object'; refresh(); save(); } },
      confirm(id) { const tr = trackAt(id); if (tr) { tr.confirmed = true; refresh(); save(); } },
      remove(id) { doc.tracks = doc.tracks.filter(t => t.id !== id); if (selId === id) selId = null; refresh(); save(); },
      setActive(id) { selId = (id === -1 || id == null) ? null : id; draw();
        const el = P('regions_list') || document.getElementById('regions_list');
        if (el)[...el.querySelectorAll('.rrow')].forEach(r => r.classList.toggle('bg-gray-700', r.dataset.tid === selId)); },
      toggleKey(id) {
        const tr = trackAt(id); if (!tr) return;
        const t = Math.round((mediaVideo.currentTime || 0) * 1000) / 1000;
        const i = tr.keyframes.findIndex(k => Math.abs(k.t - t) < EPS);
        if (i >= 0) { tr.keyframes.splice(i, 1); }
        else { const b = boxAt(tr, t) || { cx: 0.5, cy: 0.5, w: 0.2, h: 0.3 };
          tr.keyframes.push({ t, cx: b.cx, cy: b.cy, w: b.w, h: b.h }); tr.keyframes.sort((a, b) => a.t - b.t); }
        doc.tracks = doc.tracks.filter(x => x.keyframes.length); refresh(); save();
      },
      _draw: draw,
    };
  })();

  self.drawCanvas = drawCanvas;
  self.vtOverlay = vt;

  // -- animated-JXL filmstrip (approach B: box on sampled frames) --------------
  // Owns the ~30 keyframe frames of an animated JXL. Clicking a thumbnail paints
  // that frame onto the canvas via showImage(), so ALL existing box editing (the
  // canvas mouse handlers, region rows, tag modal) applies unchanged. Each drawn
  // box is a keyframe at its frame's time; boxes for the same object across
  // frames form a track. "Track boxes" asks the backend to fill every drawn box
  // across all frames with YOLO. Main pane only - review never boxes.
  const strip = (function () {
    const bar    = P('strip_bar');
    const thumbs = P('strip_thumbs');
    const posEl  = P('strip_pos');
    const playB  = P('strip_play');
    const trackB = P('strip_track');
    // Guard: markup may be absent (older templates) - degrade to no strip.
    if (!bar || !thumbs) {
      return { enable() {}, disable() { }, active: () => false, frameT: () => null };
    }
    let file = null;
    let frames = [];      // [{index, t, jpeg(dataURL)}]
    let cur = -1;         // current frame idx into `frames`
    let playing = false;

    function active() { return file != null; }
    /** @brief The time to stamp on a box drawn right now (the current frame's t). */
    function frameT() { return (cur >= 0 && frames[cur]) ? frames[cur].t : null; }

    function renderThumbs() {
      thumbs.innerHTML = '';
      frames.forEach((f, i) => {
        const im = document.createElement('img');
        im.src = f.jpeg;
        im.className = 'h-[44px] w-auto rounded cursor-pointer flex-shrink-0 border-2 ' +
          (i === cur ? 'border-blue-500' : 'border-transparent');
        im.title = _t('viewer.frame', { n: f.index + 1 });
        im.onclick = () => selectFrame(i);
        thumbs.appendChild(im);
      });
    }

    function selectFrame(i) {
      if (i < 0 || i >= frames.length) return;
      stopPlay();
      cur = i;
      posEl.textContent = _t('viewer.frame_of', { n: frames[i].index + 1, total: frames.length });
      // Paint this frame onto the canvas as a still; the box editor takes over.
      // Regions stay in currentRegions; drawCanvas re-renders them over the frame.
      canvas.classList.remove('hidden');
      if (mediaAnim) mediaAnim.classList.add('hidden');
      self.showImage(frames[i].jpeg);
      [...thumbs.children].forEach((c, k) =>
        c.classList.toggle('border-blue-500', k === i) ||
        c.classList.toggle('border-transparent', k !== i));
    }

    function startPlay() {
      // Swap to the live animated <img> so the browser plays real frames.
      if (!mediaAnim) return;
      playing = true; playB.textContent = '❚❚ ' + _t('viewer.pause');
      canvas.classList.add('hidden');
      mediaAnim.classList.remove('hidden');
      mediaAnim.src = `/api/file/${encodeURIComponent(file)}?ts=${Date.now()}`;
    }
    function stopPlay() {
      if (!playing) return;
      playing = false; playB.textContent = '▶ ' + _t('viewer.play');
      if (mediaAnim) { mediaAnim.classList.add('hidden'); mediaAnim.removeAttribute('src'); }
      canvas.classList.remove('hidden');
    }
    playB.onclick = () => { playing ? stopPlay() : startPlay(); };

    trackB.onclick = async () => {
      if (!file || !currentRegions.length) { alert(_t('viewer.draw_box_first')); return; }
      // Build tracks from currentRegions. A region carries its frame time in
      // ._t (stamped at draw time); regions sharing a class_name are one track.
      const byClass = {};
      currentRegions.forEach(b => {
        const cls = b.class_name || 'object';
        (byClass[cls] = byClass[cls] || []).push(b);
      });
      const tracks = Object.entries(byClass).map(([cls, boxes]) => ({
        id: 't_' + Math.random().toString(36).slice(2, 10),
        label: cls, class_name: cls,
        keyframes: boxes.map(b => ({
          t: (b._t != null ? b._t : (frameT() || 0)),
          cx: b.cx, cy: b.cy, w: b.w, h: b.h,
        })),
      }));
      const mine = file, old = trackB.textContent;
      trackB.disabled = true; trackB.textContent = _t('viewer.tracking');
      try {
        const r = await fetch(`/api/jxl_track/${encodeURIComponent(mine)}`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ tracks }),
        }).then(r => r.json());
        if (currentRegionsFile !== mine) {
          if (typeof showToast === 'function') showToast(_t('editor.result_not_applied', { file: mine }));
        } else if (r.success && r.tracks) {
          // Replace currentRegions with the tracked keyframes, tagging each with
          // its frame time so re-tracking/saving keeps them frame-anchored.
          const flat = [];
          r.tracks.forEach(tr => tr.keyframes.forEach(k => flat.push({
            class_name: tr.class_name, confirmed: tr.confirmed !== false,
            cx: k.cx, cy: k.cy, w: k.w, h: k.h, _t: k.t,
          })));
          currentRegions.length = 0; currentRegions.push(...flat);
          if (typeof renderRegionsList === 'function') renderRegionsList();
          drawCanvas();
          if (typeof triggerAutosave === 'function') triggerAutosave();
        } else {
          alert(r.error || _t('viewer.tracking_failed'));
        }
      } catch (_) { alert(_t('viewer.tracking_failed')); }
      trackB.textContent = old; trackB.disabled = false;
    };

    return {
      active, frameT,
      async enable(fn) {
        file = fn; frames = []; cur = -1; stopPlay();
        bar.classList.remove('hidden');
        thumbs.innerHTML = `<span class="text-[10px] text-gray-500 px-2">${_t('viewer.loading_frames')}</span>`;
        try {
          const r = await fetch(`/api/jxl_frames/${encodeURIComponent(fn)}`).then(r => r.json());
          if (!r.success || !r.frames?.length) {
            thumbs.innerHTML = `<span class="text-[10px] text-red-400 px-2">${_t('viewer.frames_failed')}</span>`;
            return;
          }
          // jpeg payloads arrive base64; wrap as data URLs once.
          frames = r.frames.map(f => ({ index: f.index, t: f.t, jpeg: 'data:image/jpeg;base64,' + f.jpeg }));
          renderThumbs();
          selectFrame(0);
        } catch (_) {
          thumbs.innerHTML = `<span class="text-[10px] text-red-400 px-2">${_t('viewer.frames_failed')}</span>`;
        }
      },
      disable() {
        stopPlay();
        file = null; frames = []; cur = -1;
        bar.classList.add('hidden');
        thumbs.innerHTML = '';
      },
    };
  })();
  self.strip = strip;

  // Layout observers (main pane only - review sizes to its flex container).
  const _cc = P('canvas_container');
  if (_cc) {
    if (isMain) {
      new ResizeObserver(() => { if (window.currentFile && imgObj.width) requestAnimationFrame(drawCanvas); })
        .observe(_cc);
    } else {
      new ResizeObserver(() => { if (imgObj.width && !mediaVideo.classList.contains('hidden') === false) drawCanvas(); })
        .observe(_cc);
    }
  }

  /** @brief -- high-level show helpers --
   *  Load a still image (optionally with regions/decisions for review mode).
   */
  self.showImage = function (url, regions, decisions) {
    vt.disable();
    mediaVideo.pause(); mediaVideo.removeAttribute('src'); mediaVideo.classList.add('hidden');
    if (mediaAnim) { mediaAnim.removeAttribute('src'); mediaAnim.classList.add('hidden'); }
    canvas.classList.remove('hidden');
    if (!isMain) { self.regions = regions || []; self.decisions = decisions || {}; }
    // Always draw via onload (wired above). Clear src first so re-selecting the
    // same url still re-fires load, and use decode() as a cache-hit fallback
    // for browsers that don't re-fire onload on an already-decoded image.
    imgObj.onload = () => { applyEditorLayout(); };
    if (imgObj.src === url) imgObj.removeAttribute('src');
    imgObj.src = url;
    if (imgObj.complete && imgObj.naturalWidth) {
      (imgObj.decode ? imgObj.decode().catch(() => {}) : Promise.resolve())
        .then(() => applyEditorLayout());
    }
  };
  /** @brief Load an ANIMATED image (animated JXL/GIF/APNG/WebP). A canvas snapshot can
   *  only ever show one frame, so animated assets are shown through a real DOM
   *  <img> the browser animates natively. Region/skeleton overlays are not drawn
   *  over animated content (they are frame-specific and would fight the motion);
   *  switch back to a still to edit boxes.
   */
  self.showAnimated = function (url) {
    vt.disable();
    if (self.strip) self.strip.disable();
    mediaVideo.pause(); mediaVideo.removeAttribute('src'); mediaVideo.classList.add('hidden');
    imgObj.removeAttribute('src');
    canvas.classList.add('hidden');
    if (!mediaAnim) { self.showImage(url); return; }  // fallback if markup absent
    mediaAnim.classList.remove('hidden');
    mediaAnim.onload = () =>
      applyMediaLayout(mediaAnim.naturalWidth, mediaAnim.naturalHeight);
    mediaAnim.src = url;
  };
  /** @brief Load an animated JXL in BOXABLE mode: the filmstrip loads sampled frames and
   *  paints frame 0 onto the canvas so the normal box editor applies. Used for
   *  animated JXLs at or under the duration cutoff; longer ones go to showVideo.
   */
  self.showAnimatedStrip = function (fn) {
    vt.disable();
    mediaVideo.pause(); mediaVideo.removeAttribute('src'); mediaVideo.classList.add('hidden');
    if (!self.strip) { self.showAnimated(`/api/file/${encodeURIComponent(fn)}`); return; }
    self.strip.enable(fn);   // paints frame 0 to the canvas via showImage
  };
  /** @brief Load a video (time-indexed boxes via the overlay). */
  self.showVideo = function (url, fn) {
    canvas.classList.add('hidden');
    if (self.strip) self.strip.disable();
    if (mediaAnim) {
      // Clearing src stops an animated <img> (GIF/APNG/animated JXL/WebP) from
      // continuing to decode/animate while hidden behind the video.
      mediaAnim.removeAttribute('src');
      mediaAnim.classList.add('hidden');
      mediaAnim.onload = null;
    }
    mediaVideo.classList.remove('hidden');
    mediaVideo.src = url;
    imgObj.removeAttribute('src');
    vt.enable(fn);
    // Videos should drive the right/bottom pane placement just like images do,
    // using the media's own orientation. Wait for metadata so we know its
    // dimensions, then apply the same layout toggle.
    applyMediaLayout(mediaVideo.videoWidth, mediaVideo.videoHeight);
    mediaVideo.onloadedmetadata = () =>
      applyMediaLayout(mediaVideo.videoWidth, mediaVideo.videoHeight);
  };
  self.setRegions = function (regions, decisions) {
    self.regions = regions || self.regions;
    if (decisions) self.decisions = decisions;
    drawCanvas();
  };
  self.setDecisions = function (decisions) { self.decisions = decisions; drawCanvas(); };
  self.isVideoFile = fn => VIDEO_RE.test(fn || '');

  return self;
}

// -- instantiate the two viewers ----------------------------------------------
const mainViewer   = makeViewer('');
const reviewViewer = makeViewer('rv_');

// Re-export the main viewer's members as the original globals so every existing
// call site (selectFile, editor.js, ai_tools.js, pipeline_editor.js, ...) keeps
// working unchanged.
const canvas     = mainViewer.canvas;
const ctx        = mainViewer.ctx;
const imgObj     = mainViewer.imgObj;
const mediaVideo = mainViewer.mediaVideo;
const mediaAnim  = mainViewer.mediaAnim;
const vtOverlay  = mainViewer.vtOverlay;
function drawCanvas() { return mainViewer.drawCanvas(); }

const VIDEO_RE = /\.(mp4|webm|mkv|mov|avi|m4v|mpg|mpeg|wmv|flv|ts|ogv)$/i;
function isVideoFile(fn) { return VIDEO_RE.test(fn || ''); }
/** @brief A sound file: the viewer plays it like a video (the music module has its own player). */
function isSoundFile(fn) { return /\.(mp3|flac|aac|ogg|oga|opus|wav|wma|aiff?|m4[ap])$/i.test(fn || ''); }

/** @brief Touch swipe on the viewers: left / right = next / previous file
 *  (window.CIMNav; gallery.js calls this once it is defined).
 *  - the main canvas is always drawn at fit, so only CIMNav's blockers (a box
 *    drag, a module's box / crop tool, a pinch-zoomed page) stop it;
 *  - the popout swipes only while it is the Simple layout's viewer and sits at
 *    fit zoom (editor.js wheel zoom / pan: a swipe there is a pan).
 */
function attachViewerSwipe() {
  if (!window.CIMNav) return;
  const isImageMode = () => typeof mediaMode === 'undefined' || mediaMode === 'image';
  window.CIMNav.attachSwipe(document.getElementById('canvas_container'), {
    canSwipe: () => !!window.currentFile && isImageMode() && !window.CIMNav.modalOpen(),
  });
  window.CIMNav.attachSwipe(document.getElementById('popout_canvas_wrap'), {
    canSwipe: () => {
      if (!window.currentFile || !(window.CIMSimpleViewer && window.CIMSimpleViewer.active)) return false;
      if (typeof pZoom === 'undefined' || typeof popoutImg === 'undefined') return true;
      const wrap = document.getElementById('popout_canvas_wrap');
      const iw = popoutImg.naturalWidth || popoutImg.width, ih = popoutImg.naturalHeight || popoutImg.height;
      if (!wrap || !iw || !ih || !wrap.clientWidth) return true;
      const fit = Math.min(wrap.clientWidth / iw, wrap.clientHeight / ih);
      return pZoom <= fit * 1.01;
    },
  });
}

// Books. Deliberately only the UNAMBIGUOUS extensions - the same split the
// server draws in media_types.UNAMBIGUOUS_BOOK_EXTS. A `.txt` or `.html` in the
// library might be a book, but it might equally be this app's tag sidecar or a
// saved webpage, and only the server (which can see the file's bytes and its
// neighbours) is in a position to know. The gallery gets the answer from the
// server's `kind` field on each entry instead of guessing from the name here.
const BOOK_RE = /\.(epub|mobi|azw3?|kf8|kfx|lit|fb2|lrf|lrx|chm|ceb|docx|rtf|pdf|cbz|cbr|cb7|cbt|cba)$/i;
function isBookFile(fn) { return BOOK_RE.test(fn || ''); }