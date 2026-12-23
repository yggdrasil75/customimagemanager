/* reader.js - the centre-pane reader.
 *
 * Two readers, one shell:
 *
 *   FLOW  (epub / txt / html / fb2 / mobi / docx / rtf / ...)
 *     Sections arrive as sanitized HTML and go into a CSS-columns box in a
 *     sandboxed iframe (no scripts, see FRAME_CSP in book_routes.py). Paging
 *     is a horizontal scroll of exactly one viewport width, which is what makes
 *     it feel like a page turn instead of a scroll. Font size, measure, leading,
 *     column count and theme are all client-side, so changing them is instant
 *     and never touches the server.
 *
 *   PAGED (pdf / cbz / cbr / cb7 / cbt)
 *     Pages are server-rendered images. Single page, or a two-up spread with an
 *     optional right-to-left order for manga. Neighbouring pages are prefetched
 *     so a page turn is instant on a spinning disk. A PDF page has its text laid
 *     over the picture, so it can be selected, copied and found, and the
 *     PDF's outline is its table of contents.
 *
 * POSITION MODEL
 * A `locator` is a string so both readers can share one progress table:
 *     flow   ->  "s<section>:<scrollFraction>"   e.g. "s12:0.42"
 *     paged  ->  "p<page>"                        e.g. "p137"
 * Progress is saved on a debounce, not on every scroll event - a 900-page PDF
 * would otherwise write to SQLite a few hundred times a minute.
 *
 * The position is shared by every device of the account. An open book asks for it
 * every SYNC_MS and when the page is looked at again, and goes to a newer one. A
 * save names the position this page last saw; the server refuses it when another
 * device has moved on since, and answers with that device's position.
 */

let readerBook = null;
let readerMode = 'flow';        // 'flow' | 'paged'
let readerSection = 0;
let readerSectionCount = 1;
let readerPage = 0;
let readerPageCount = 0;
let readerSaveTimer = null;
let readerToc = [];
/** @brief The position last saved or taken over; null while none is. */
let readerSaved = null;
/** @brief The saves of this page, one after another. */
let readerSaves = Promise.resolve();
/** @brief How often an open book asks for the position and the bookmarks. */
const SYNC_MS = 20000;

const _rd = id => document.getElementById(id);
/** @brief The columns box in the reader's frame, or null while the frame isn't loaded. */
const _rdBox = () => _rd('reader_frame')?.contentDocument?.getElementById('reader_content') || null;
/** @brief This module's reader text (modules/books/locales, under "books.ui.reader."). */
const _rdT = (k, p) => _t("books.ui.reader." + k, p);

/* ==========================================================================
 * OPEN / CLOSE
 * ========================================================================== */

async function openReader(book, jumpSection) {
  readerBook = book;
  readerMode = book.reader === 'paged' ? 'paged' : 'flow';
  book.progress ||= { locator: '', percent: 0, updated: 0 };
  readerSaved = null;

  _rd('reader_title').textContent = book.title || book.rel_path;
  _rd('reader_sub').textContent =
    [(book.authors || []).join(', '), book.series, book.fmt].filter(Boolean).join(' | ');

  _rd('reader_empty').classList.add('hidden');
  _rd('reader_flow').classList.add('hidden');
  _rd('reader_paged').classList.add('hidden');
  // the previous book's chapters go, whatever this book turns out to be
  readerToc = [];
  readerSectionCount = 0;
  renderToc();
  _rd('reader_toc').classList.add('hidden');
  _rd('reader_toc_btn')?.classList.toggle('hidden', readerMode === 'paged');

  loadReaderPrefs();
  applyReaderStyle();

  if (readerMode === 'paged') {
    readerPageCount = book.page_count || 0;
    if (!readerPageCount) {
      showReaderEmpty(_rdT("no_pages"), null);
      return;
    }
    _rd('reader_paged').classList.remove('hidden');
    if (book.fmt === 'pdf') loadPdfToc(book);
    const start = _locatorPage(book.progress?.locator) ?? 0;
    if (jumpSection == null) readerSaved = `p${start}`;
    await showPage(jumpSection != null ? jumpSection : start);
    return;
  }

  // Flow: the table of contents doubles as the section count.
  const r = await fetch('/api/books/toc/' + encodeURI(book.rel_path));
  const d = await r.json();
  readerToc = (d.success && d.toc) ? d.toc : [];
  readerSectionCount = readerToc.length;

  if (!readerSectionCount) {
    // No sections yet - either not extracted, or extraction failed. Say which.
    if (book.text_status === 'needs_backend' || book.text_status === 'failed') {
      showReaderEmpty(book.text_error || _rdT("extract_failed"), null);
    } else {
      showReaderEmpty(_rdT("not_extracted"),
                      _rdT("extract_now"));
    }
    return;
  }

  renderToc();
  _rd('reader_flow').classList.remove('hidden');
  if (!await loadReaderFrame()) {
    _rd('reader_flow').classList.add('hidden');
    showReaderEmpty(_rdT("section_failed"), null);
    return;
  }
  if (readerBook !== book) return;
  applyReaderStyle();
  const start = jumpSection != null ? jumpSection
    : (_locatorSection(book.progress?.locator) ?? 0);
  await showSection(start, jumpSection != null ? 0 : (_locatorFraction(book.progress?.locator) ?? 0));
  if (jumpSection == null && readerBook === book) readerSaved = currentLocator();
}

/** @brief A PDF's outline as the table of contents; the button stays hidden without one. */
async function loadPdfToc(book) {
  const d = await fetch('/api/books/toc/' + encodeURI(book.rel_path)).then(r => r.json()).catch(() => null);
  if (readerBook !== book || !d?.success || !d.toc?.length) return;
  readerToc = d.toc;
  renderToc();
  _rd('reader_toc_btn')?.classList.remove('hidden');
  highlightToc();
}

function closeReader() {
  saveReaderPosition(true);
  _analysisCache.clear();
  readerBook = null;
  _rd('reader_flow').classList.add('hidden');
  _rd('reader_paged').classList.add('hidden');
  _rd('reader_toc').classList.add('hidden');
  _rd('reader_empty').classList.remove('hidden');
  _rd('reader_title').textContent = _rdT("no_book");
  _rd('reader_sub').textContent = '-';
}

function showReaderEmpty(msg, actionLabel) {
  const e = _rd('reader_empty');
  e.classList.remove('hidden');
  _rd('reader_empty_msg').textContent = msg;
  const btn = _rd('reader_empty_action');
  btn.classList.toggle('hidden', !actionLabel);
  if (actionLabel) btn.textContent = actionLabel;
}

function readerEmptyAction() {
  if (typeof booksExtractCurrent === 'function') booksExtractCurrent();
}

/* ==========================================================================
 * FLOW READER
 * ========================================================================== */

let _readerFrameLoad = null;

/** @brief Load the reader's sandboxed frame once.
 *  @return a promise of the columns box, null when the page could not be loaded. */
function loadReaderFrame() {
  _readerFrameLoad ||= new Promise(resolve => {
    const frame = _rd('reader_frame');
    frame.addEventListener('load', () => {
      const box = _rdBox();
      if (box) _wireReaderFrame(frame.contentDocument, box);
      else _readerFrameLoad = null;
      resolve(box);
    }, { once: true });
    frame.src = '/api/books/frame';
  });
  return _readerFrameLoad;
}

/** @brief Keys and clicks in the frame reach the page's own handlers (shortcuts, open
 *  menus), and scrolling by hand keeps the seek bar honest. */
function _wireReaderFrame(doc, box) {
  doc.documentElement.lang = document.documentElement.lang;
  doc.addEventListener('keydown', e => {
    if (!document.body.dispatchEvent(new KeyboardEvent('keydown', e))) e.preventDefault();
  });
  doc.addEventListener('click', () => _rd('reader_flow').click());
  let t = null;
  box.addEventListener('scroll', () => {
    clearTimeout(t);
    t = setTimeout(updateReaderPosition, 120);
  }, { passive: true });
}

/** @brief How far into the open section the reader is, 0..1. */
function _flowFraction() {
  const box = _rdBox();
  if (!box) return 0;
  const cols = parseInt(_rd('rs_columns').value, 10) > 1;
  const room = cols ? box.scrollWidth - box.clientWidth : box.scrollHeight - box.clientHeight;
  return room > 0 ? (cols ? box.scrollLeft : box.scrollTop) / room : 0;
}

/** @brief Put the open section at a share of its length, the reverse of _flowFraction. */
function _scrollToFraction(box, fraction) {
  const cols = parseInt(_rd('rs_columns').value, 10) > 1;
  box.style.scrollBehavior = 'auto';
  if (cols) box.scrollLeft = (box.scrollWidth - box.clientWidth) * fraction;
  else box.scrollTop = (box.scrollHeight - box.clientHeight) * fraction;
  box.style.scrollBehavior = '';
}

/** @brief True when a rendered section has nothing to read: no picture and no text
 *  beyond a stub label like "COVER" (books extracted before such pages were dropped). */
function _isPlaceholderSection(box) {
  if (box.querySelector('img')) return false;
  const t = (box.textContent || '').trim().toLowerCase();
  return !t || ['cover', 'front cover', 'back cover', 'title page', 'titlepage',
                'image', 'illustration', 'untitled'].includes(t);
}

async function showSection(idx, fraction, dir) {
  if (!readerBook) return;
  idx = Math.max(0, Math.min(readerSectionCount - 1, idx));
  const r = await fetch(`/api/books/section/${encodeURI(readerBook.rel_path)}?idx=${idx}`);
  const d = await r.json();
  const box = _rdBox();
  if (!box) return;
  if (!d.success) {
    const p = box.ownerDocument.createElement('p');
    p.className = 'section-error';
    p.textContent = d.error || _rdT("section_failed");
    box.replaceChildren(p);
    return;
  }
  readerSection = idx;
  readerSectionCount = d.total || readerSectionCount;

  box.innerHTML = d.html;
  // An empty stub page (a lone "COVER") is skipped in the direction of travel.
  if (_isPlaceholderSection(box)) {
    const step = dir || (fraction > 0.5 ? -1 : 1);
    const next = idx + step;
    if (next >= 0 && next < readerSectionCount) return showSection(next, fraction, step);
  }
  // The section title is only added when the text has no heading of its own
  // (no "Chapter 1" twice) and there is text at all (a cover picture gets no
  // "Cover" caption over it).
  const hasText = (box.textContent || '').trim().length > 0;
  if (d.title && hasText && !box.querySelector('h1,h2,h3')) {
    const h = box.ownerDocument.createElement('h2');
    h.className = 'section-title';
    h.textContent = d.title;
    box.prepend(h);
  }

  box.scrollTop = 0;
  box.scrollLeft = 0;
  if (fraction) {
    await new Promise(done => requestAnimationFrame(done));
    _scrollToFraction(box, fraction);
  }
  highlightToc();
  updateReaderPosition();
}

/** @brief One "page turn" = exactly one viewport. With CSS columns that's a horizontal
 * scroll; with a single column it's a vertical one. Snapping to a whole
 * viewport is what stops a turn from orphaning half a line. */
function readerNudge(dir) {
  if (readerMode === 'paged') return showPage(readerPage + dir * _spreadStep());

  const box = _rdBox();
  if (!box) return;
  const cols = parseInt(_rd('rs_columns').value, 10) > 1;
  if (cols) {
    const step = box.clientWidth;
    const next = box.scrollLeft + dir * step;
    if (next < 0) return showSection(readerSection - 1, 0.999);
    if (next >= box.scrollWidth - 4) return showSection(readerSection + 1, 0);
    box.scrollLeft = next;
  } else {
    const step = box.clientHeight * 0.92;   // keep 2 lines of overlap
    const next = box.scrollTop + dir * step;
    if (next < 0) return showSection(readerSection - 1, 0.999);
    if (next >= box.scrollHeight - box.clientHeight - 4) {
      if (readerSection < readerSectionCount - 1) return showSection(readerSection + 1, 0);
    }
    box.scrollTop = next;
  }
  updateReaderPosition();
}

/* ==========================================================================
 * PAGED READER
 * ========================================================================== */

function _spreadStep() {
  const v = _rd('rs_spread')?.value || '1';
  return v.startsWith('2') ? 2 : 1;
}

/** @brief A page's picture; a PDF is drawn finer than a scan, whose picture is as it is. */
function _pageUrl(n) {
  return `/api/books/page/${encodeURI(readerBook.rel_path)}?n=${n}${readerBook.fmt === 'pdf' ? '&dpi=200' : ''}`;
}

/** @brief Lay a PDF page's text over its picture, unseen but selectable. The layer has the
 *  page's own size and is scaled with the picture. */
async function _drawPageText(n) {
  const book = readerBook;
  const wrap = document.querySelector(`#reader_pages [data-pagewrap="${n}"]`);
  if (!wrap) return;
  const d = await fetch(`/api/books/text/${encodeURI(book.rel_path)}?n=${n}`)
    .then(r => r.json()).catch(() => null);
  if (!d?.success || !d.spans?.length || !wrap.isConnected) return;
  const layer = document.createElement('div');
  layer.className = 'reader-text';
  layer.style.width = d.w + 'px';
  layer.style.height = d.h + 'px';
  const placed = d.spans.map(s => {
    const el = document.createElement('span');
    const turned = Math.abs(s.a) === 90;
    const size = turned ? s.w * d.w : s.h * d.h;
    el.textContent = s.t;
    el.style.fontSize = size + 'px';
    el.style.left = (s.a === 90 ? (s.x + s.w) * d.w : s.x * d.w) + 'px';
    el.style.top = (s.a === -90 ? (s.y + s.h) * d.h : s.y * d.h) + 'px';
    layer.append(el);
    if (s.end) layer.append(document.createElement('br'));
    return { el, turn: turned ? `rotate(${s.a}deg) ` : '', length: turned ? s.h * d.h : s.w * d.w };
  });
  wrap.querySelector('img').after(layer);
  const widths = placed.map(p => p.el.offsetWidth);
  placed.forEach((p, i) => {
    p.el.style.transform = p.turn + (widths[i] ? `scaleX(${p.length / widths[i]})` : '');
  });
  const fit = () => { layer.style.transform = `scale(${wrap.clientWidth / d.w})`; };
  fit();
  if (window.ResizeObserver) new ResizeObserver(fit).observe(wrap);
}

async function showPage(n) {
  if (!readerBook) return;
  n = Math.max(0, Math.min(readerPageCount - 1, n));
  readerPage = n;

  const wrap = _rd('reader_pages');
  const spread = _rd('rs_spread')?.value || '1';
  const rtl = spread === '2r';
  const nums = spread.startsWith('2')
    ? [n, n + 1].filter(i => i < readerPageCount)
    : [n];
  if (rtl) nums.reverse();

  // Each page is wrapped so the panel overlay has something to sit on. The
  // wrapper takes its size from the image, so the overlay tracks whatever the
  // fit setting does without anyone measuring pixels.
  wrap.innerHTML = nums.map(i => `
    <div class="relative" data-pagewrap="${i}">
      <img src="${_pageUrl(i)}"
           data-page="${i}" alt="${_escAttr(_rdT("page_alt", { n: i + 1 }))}" class="reader-page block">
      <div data-overlay="${i}" class="absolute inset-0 hidden"></div>
    </div>`).join('');
  _applyPageFit();
  if (readerBook.fmt === 'pdf') nums.forEach(_drawPageText);

  // Prefetch the next turn so a page flip on a spinning disk isn't a stall.
  const ahead = n + _spreadStep();
  if (ahead < readerPageCount) {
    new Image().src = _pageUrl(ahead);
  }
  if (readerToc.length) highlightToc();
  updateReaderPosition();
  reloadPageAnalysis();
}

/* ==========================================================================
 * PANEL OVERLAY
 *
 * Draws stored panel boxes over the page and binds each one's OCR text to it.
 * Boxes are normalised, so they're positioned in percentages and stay correct
 * under fit-width, fit-height, actual size and two-up spreads without the
 * overlay ever needing to know the rendered size of the image.
 * ========================================================================== */

const _analysisCache = new Map();     // "rel|page" -> analysis

function panelOverlayOn() {
  return !!document.getElementById('comic_show_panels')?.checked;
}

function togglePanelOverlay() { reloadPageAnalysis(); }

async function _pageAnalysis(page) {
  const key = `${readerBook.rel_path}|${page}`;
  if (_analysisCache.has(key)) return _analysisCache.get(key);
  try {
    const d = await fetch('/api/books/comic/page?rel_path='
      + encodeURIComponent(readerBook.rel_path) + '&n=' + page).then(r => r.json());
    _analysisCache.set(key, d);
    return d;
  } catch (e) { return null; }
}

/** @brief Re-draw overlays for whatever pages are on screen. Called after a page turn
 *  and after an analysis run finishes. */
async function reloadPageAnalysis(force) {
  if (!readerBook || readerMode !== 'paged') return;
  if (force) _analysisCache.clear();
  const on = panelOverlayOn();
  for (const box of document.querySelectorAll('[data-overlay]')) {
    const page = parseInt(box.dataset.overlay, 10);
    box.classList.toggle('hidden', !on);
    if (!on) { box.innerHTML = ''; continue; }
    const d = await _pageAnalysis(page);
    _drawPanels(box, d);
  }
}

function _drawPanels(box, d) {
  if (!d || !d.analysed || !d.panels?.length) {
    box.innerHTML = '<div class="absolute left-1 top-1 text-[10px] bg-black/70 '
                  + 'text-gray-400 px-1.5 py-0.5 rounded">' + _escAttr(_rdT("no_panel_data")) + '</div>';
    return;
  }
  const byPanel = {};
  (d.lines || []).forEach(l => {
    if (l.panel >= 0 && (l.text || '').trim())
      (byPanel[l.panel] ||= []).push(l.text.trim());
  });
  box.innerHTML = d.panels.map((p, i) => {
    const left = ((p.cx - p.w / 2) * 100).toFixed(3);
    const top = ((p.cy - p.h / 2) * 100).toFixed(3);
    const w = (p.w * 100).toFixed(3);
    const h = (p.h * 100).toFixed(3);
    const text = (byPanel[i] || []).join(' ');
    const title = text ? `${_rdT("panel", { n: p.order + 1 })}\n${text}` : _rdT("panel", { n: p.order + 1 });
    return `<div class="absolute border-2 border-sky-400/80 rounded-sm
                        hover:bg-sky-400/20 transition-colors group"
                 style="left:${left}%;top:${top}%;width:${w}%;height:${h}%"
                 title="${_escAttr(title)}">
              <span class="absolute -top-0.5 -left-0.5 bg-sky-400 text-black
                           text-[10px] font-bold px-1 rounded-sm leading-tight">
                ${p.order + 1}</span>
              ${text ? `<div class="absolute inset-x-0 bottom-0 bg-black/80 text-sky-100
                                     text-[10px] leading-tight p-1 opacity-0
                                     group-hover:opacity-100 transition-opacity
                                     max-h-full overflow-hidden pointer-events-none">
                          ${_escAttr(text)}</div>` : ''}
            </div>`;
  }).join('')
  + `<div class="absolute right-1 top-1 text-[10px] bg-black/70 text-sky-300
                 px-1.5 py-0.5 rounded pointer-events-none">
       ${_escAttr(_rdT("n_panels", { n: d.panels.length }))}${d.engine ? ' | ' + d.engine : ''}${d.rtl ? ' | RTL' : ''}
     </div>`;
}

function _escAttr(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/** @brief Size the shown pages to the pane. The page wrappers are sized against
 *  #reader_pages (the pane) and each image fills its wrapper, so "fit width"
 *  really is the pane's width (half of it each in a spread) and "fit height" its
 *  height - not the page image's own size. */
function _applyPageFit() {
  const box = _rd('reader_pages');
  if (!box) return;
  const fit = _rd('rs_fit')?.value || 'width';
  const n = box.querySelectorAll('[data-pagewrap]').length || 1;
  const gap = 4 * (n - 1);                       // gap-1 between pages
  box.style.height = fit === 'height' ? '100%' : '';
  box.querySelectorAll('[data-pagewrap]').forEach(w => {
    w.style.cssText = fit === 'width' ? `flex:0 0 calc((100% - ${gap}px) / ${n});min-width:0`
                    : fit === 'height' ? 'flex:0 1 auto;height:100%;min-width:0'
                    : 'flex:0 0 auto';
  });
  box.querySelectorAll('.reader-page').forEach(img => {
    img.style.cssText = fit === 'width' ? 'width:100%;height:auto'
                      : fit === 'height' ? 'height:100%;width:auto;max-width:none'
                      : 'max-width:none;width:auto;height:auto';
  });
}

/* ==========================================================================
 * POSITION / SEEK
 * ========================================================================== */

function updateReaderPosition() {
  const pct = _readerPercent();
  let label = '-';
  if (readerMode === 'paged') {
    label = _rdT("pos_page", { page: readerPage + 1, total: readerPageCount });
  } else {
    label = `${readerSection + 1} / ${readerSectionCount} | ${Math.round(pct)}%`;
  }
  const seek = _rd('reader_seek');
  if (seek && document.activeElement !== seek) seek.value = Math.round(pct * 10);
  const pos = _rd('reader_pos');
  if (pos) pos.textContent = label;
  if (typeof updateProgressUI === 'function') updateProgressUI(pct);
  saveReaderPosition();
}

function readerSeek(v) {
  const frac = Math.max(0, Math.min(1, v / 1000));
  if (readerMode === 'paged') {
    showPage(Math.round(frac * (readerPageCount - 1)));
  } else {
    const target = Math.min(readerSectionCount - 1,
                            Math.floor(frac * readerSectionCount));
    showSection(target, 0);
  }
}

function readerGoto(locator) {
  if (!locator) return;
  if (_locatorPage(locator) != null) return showPage(_locatorPage(locator));
  const s = _locatorSection(locator), f = _locatorFraction(locator);
  return showSection(s || 0, f || 0);
}

function currentLocator() {
  if (readerMode === 'paged') return `p${readerPage}`;
  return `s${readerSection}:${_flowFraction().toFixed(3)}`;
}

function _locatorSection(loc) {
  const m = /^s(\d+)/.exec(loc || '');
  return m ? parseInt(m[1], 10) : null;
}
function _locatorFraction(loc) {
  const m = /^s\d+:([\d.]+)/.exec(loc || '');
  return m ? parseFloat(m[1]) : null;
}
function _locatorPage(loc) {
  const m = /^p(\d+)/.exec(loc || '');
  return m ? parseInt(m[1], 10) : null;
}

/** @brief Save the position: after 1.5 s of quiet (a scroll fires dozens of times a
 *  second), or at once. A position that is saved already is not saved again.
 *  book.progress.updated is the stamp of the position this page last saw. */
function saveReaderPosition(immediate) {
  if (!readerBook) return;
  clearTimeout(readerSaveTimer);
  readerSaveTimer = null;
  if (!immediate) {
    readerSaveTimer = setTimeout(() => saveReaderPosition(true), 1500);
    return;
  }
  const book = readerBook, locator = currentLocator();
  if (locator === readerSaved) return;
  const percent = _readerPercent();
  readerSaved = locator;
  readerSaves = readerSaves.then(async () => {
    const mine = () => readerBook?.rel_path === book.rel_path;
    try {
      const d = await fetch('/api/books/progress', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, keepalive: true,
        body: JSON.stringify({ rel_path: book.rel_path, locator, percent, base: book.progress.updated || 0 })
      }).then(r => r.json());
      if (!d.progress) return;
      if (!d.stale) book.progress.updated = d.progress.updated;
      else if (mine()) takeOverPosition(d.progress);
    } catch (e) {
      if (mine() && readerSaved === locator) readerSaved = null;
    }
  });
}

/** @brief How much of the book lies behind the reader, 0..100. */
function _readerPercent() {
  if (readerMode === 'paged') return readerPageCount ? (readerPage / (readerPageCount - 1 || 1)) * 100 : 0;
  return ((readerSection + _flowFraction()) / Math.max(1, readerSectionCount)) * 100;
}

/** @brief Go to the position another device saved after this page's own. */
async function takeOverPosition(p) {
  const book = readerBook;
  book.progress.updated = p.updated;
  if (typeof updateProgressUI === 'function') updateProgressUI(p.percent || 0);
  if (_locatorPage(p.locator) == null && _locatorSection(p.locator) == null) return;
  if (p.locator === currentLocator()) return;
  clearTimeout(readerSaveTimer);
  readerSaved = p.locator;
  await readerGoto(p.locator);
  if (readerBook === book) readerSaved = currentLocator();
  if (typeof showToast === 'function') showToast(_rdT("synced"));
}

/** @brief Take over what other devices of this account changed in the open book: the
 *  position and the bookmarks. */
async function syncReader() {
  const book = typeof currentBook !== 'undefined' ? currentBook : null;
  if (!book || document.hidden) return;
  await readerSaves;
  const d = await fetch('/api/books/sync?rel_path=' + encodeURIComponent(book.rel_path))
    .then(r => r.json()).catch(() => null);
  if (!d?.success || currentBook !== book) return;
  if (typeof renderBookmarks === 'function') renderBookmarks(d.bookmarks);
  if (readerBook?.rel_path === book.rel_path && d.progress.updated > (book.progress?.updated || 0)) await takeOverPosition(d.progress);
}

setInterval(syncReader, SYNC_MS);
window.addEventListener('focus', syncReader);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) saveReaderPosition(true);
  else syncReader();
});

/* ==========================================================================
 * TOC / BOOKMARKS / SETTINGS
 * ========================================================================== */

function toggleToc() {
  _rd('reader_toc').classList.toggle('hidden');
}

function renderToc() {
  const el = _rd('reader_toc');
  el.innerHTML = readerToc.map(s => `
    <div data-toc="${s.idx}" onclick="${readerMode === 'paged' ? `showPage(${s.idx})` : `showSection(${s.idx}, 0)`}"
         class="px-2 py-1 rounded cursor-pointer hover:bg-gray-800 truncate text-gray-400">
      ${s.title ? escapeHtml(s.title) : escapeHtml(_rdT("section", { n: s.idx + 1 }))}
    </div>`).join('');
}

function highlightToc() {
  const at = readerMode === 'paged'
    ? readerToc.reduce((best, s) => s.idx <= readerPage ? s.idx : best, -1) : readerSection;
  document.querySelectorAll('#reader_toc [data-toc]').forEach(d => {
    const on = parseInt(d.dataset.toc, 10) === at;
    d.classList.toggle('bg-gray-800', on);
    d.classList.toggle('text-blue-400', on);
    d.classList.toggle('text-gray-400', !on);
  });
}

async function addBookmark() {
  if (!readerBook) return;
  const loc = currentLocator();
  const label = readerMode === 'paged'
    ? _rdT("bookmark_page", { n: readerPage + 1 })
    : (readerToc[readerSection]?.title || _rdT("section", { n: readerSection + 1 }));
  await fetch('/api/books/bookmarks', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rel_path: readerBook.rel_path, locator: loc, label })
  });
  if (typeof loadBookmarks === 'function') loadBookmarks();
}

function toggleReaderSettings() {
  _rd('reader_settings').classList.toggle('hidden');
}

const READER_THEMES = {
  dark:  { bg: '#111827', fg: '#d1d5db' },
  sepia: { bg: '#f4ecd8', fg: '#4a3f35' },
  light: { bg: '#ffffff', fg: '#1f2937' },
  black: { bg: '#000000', fg: '#c9c9c9' },
};

function applyReaderStyle() {
  const box = _rdBox();
  const theme = READER_THEMES[_rd('rs_theme')?.value] || READER_THEMES.dark;

  // Reader-mode-specific settings hide themselves rather than sitting there
  // greyed out - a font-size slider on a scanned CBZ is noise.
  document.querySelectorAll('#reader_settings [data-reader]').forEach(el =>
    el.classList.toggle('hidden', el.dataset.reader !== readerMode));

  if (box) {
    const cols = parseInt(_rd('rs_columns')?.value || '1', 10);
    // Width = a share of the centre pane, so the text follows the pane as it is
    // resized instead of sitting in a fixed-width strip in the middle.
    const measure = Math.max(30, Math.min(100, parseInt(_rd('rs_width')?.value || '100', 10)));
    box.style.fontSize = (_rd('rs_font')?.value || 18) + 'px';
    box.style.lineHeight = ((_rd('rs_leading')?.value || 165) / 100).toFixed(2);
    box.style.fontFamily = _rd('rs_family')?.value || 'Georgia, serif';
    box.style.background = theme.bg;
    box.style.color = theme.fg;
    box.style.maxWidth = measure + '%';
    if (cols > 1) {
      box.style.columnCount = cols;
      box.style.columnGap = '3rem';
      box.style.overflowX = 'auto';
      box.style.overflowY = 'hidden';
      box.style.height = '100%';
    } else {
      box.style.columnCount = '';
      box.style.overflowX = 'hidden';
      box.style.overflowY = 'auto';
    }
  }
  const paged = _rd('reader_paged');
  if (paged) paged.style.background = theme.bg === '#ffffff' ? '#e5e7eb' : '#000';
  _applyPageFit();

  saveReaderPrefs();
}

/* Prefs are per-browser, not per-library - they describe the reader's eyes, not
 * the book. Kept in memory + a cookie-free localStorage-less shim so this file
 * stays usable in the artifact sandbox too. */
let _readerPrefs = {};

function saveReaderPrefs() {
  ['rs_font', 'rs_leading', 'rs_family', 'rs_columns', 'rs_width',
   'rs_theme', 'rs_fit', 'rs_spread'].forEach(id => {
    const el = _rd(id);
    if (el) _readerPrefs[id] = el.value;
  });
  try { window.localStorage?.setItem('readerPrefs', JSON.stringify(_readerPrefs)); }
  catch (e) { /* storage unavailable - prefs stay in-memory for this session */ }
}

function loadReaderPrefs() {
  try {
    const raw = window.localStorage?.getItem('readerPrefs');
    if (raw) _readerPrefs = JSON.parse(raw);
  } catch (e) { /* keep whatever's in memory */ }
  Object.entries(_readerPrefs).forEach(([id, v]) => {
    const el = _rd(id);
    if (el) el.value = v;
  });
}

/* ==========================================================================
 * KEYBOARD
 * ========================================================================== */

document.addEventListener('keydown', e => {
  if (typeof mediaMode !== 'undefined' && mediaMode !== 'book') return;
  if (!readerBook) return;
  const t = e.target;
  if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;

  switch (e.key) {
    case 'ArrowRight': case 'PageDown': case ' ':
      e.preventDefault(); readerNudge(1); break;
    case 'ArrowLeft': case 'PageUp':
      e.preventDefault(); readerNudge(-1); break;
    case 'Home':
      e.preventDefault();
      readerMode === 'paged' ? showPage(0) : showSection(0, 0); break;
    case 'End':
      e.preventDefault();
      readerMode === 'paged' ? showPage(readerPageCount - 1)
                             : showSection(readerSectionCount - 1, 0); break;
    case 'b': addBookmark(); break;
    case 't': toggleToc(); break;
    case 'Escape': if (typeof closeBook === 'function') closeBook(); break;
  }
});
