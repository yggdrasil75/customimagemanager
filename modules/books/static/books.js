/* books.js - the Books tab and the book metadata editor.
 *
 *   1. The left-pane browser (shelf / authors / series / comics + search).
 *   2. The book metadata editor that lives in the controls pane.
 *
 * The reader itself is in reader.js. The centre-pane swap is the core media-
 * mode registry (panes.js): this file registers the 'book' mode and calls
 * setMediaMode('book') / ('image').
 */

let booksCurrentView = 'shelf';
let booksPageNum = 0;
let booksTotal = 0;
let booksFilter = {};        // {author} | {series} | {kind}
let currentBook = null;      // the open book's detail object
let booksSaveTimer = null;
let booksSearchTimer = null;

const BOOKS_PER_PAGE = 120;

function _bq(id) { return document.getElementById(id); }
/** @brief This module's UI text (modules/books/locales, under "books.ui."). */
const _bkT = (k, p) => _t("books.ui." + k, p);

if (typeof window._esc !== 'function') {
  window._esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function _fmtBytes(n) {
  if (!n) return '';
  const u = ['B', 'KB', 'MB', 'GB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i ? 1 : 0)} ${u[i]}`;
}

// Centre-pane mode for books: the reader replaces the image viewer and the
// "Book" controls tab appears (core registry in panes.js).
// Controls tabs are the module's: Book (editable DB copy - all a plain-text
// book has) and the format tab (EPUB/MOBI/PDF/...: what the file itself carries,
// read-only), shown only when the open book has any.
let _bookFmtAvailable = false;
// the Book / Format controls tabs and the Books left tab are declared in module.py
registerMediaMode({ id: 'book', centreId: 'book_reader',
                    tabs: () => _bookFmtAvailable ? ['book_fmt'] : [] });

/* ==========================================================================
 * STATUS + WORKERS
 * ========================================================================== */

async function booksRefreshStatus() {
  try {
    const r = await fetch('/api/books/status');
    const d = await r.json();
    if (!d.success) return;

    const s = d.state || {};
    let txt = _bkT("status.counts", { books: d.books, comics: d.comics, authors: d.authors });
    if (s.indexing) txt = _bkT("status.scanning", { done: s.indexed, total: s.total });
    else if (s.extracting) txt = _bkT("status.extracting", { done: s.ext_done, total: s.ext_total });
    else if (s.embedding) txt = _bkT("status.embedding", { done: s.emb_done, total: s.emb_total });
    else if (s.comic) txt = _bkT("status.comic", { stage: s.comic_stage, done: s.comic_done, total: s.comic_total });
    const stat = _bq('books_stat');
    if (stat) stat.textContent = txt;

    // Warnings the user can act on, rather than silent degradation.
    const warns = [];
    if (d.blocked) warns.push(_bkT("warn.blocked", { n: d.blocked }));
    if (!d.calibre) warns.push(_bkT("warn.no_calibre"));
    if (!d.search_ready) warns.push(_bkT("warn.no_embed"));
    const w = _bq('books_warn');
    if (w) w.textContent = warns.length ? '⚠ ' + warns.join(' | ') : '';

    const tbtn = _bq('btn_book_triage');
    if (tbtn) {
      tbtn.classList.toggle('hidden', !d.triage);
      const badge = _bq('triage_badge');
      if (badge) badge.textContent = d.triage ? `(${d.triage})` : '';
    }

    // Keep polling while a worker is running.
    if (s.indexing || s.extracting || s.embedding || s.comic) {
      setTimeout(booksRefreshStatus, 1500);
    }
  } catch (e) { /* non-fatal */ }
}

async function booksReindex() {
  await fetch('/api/books/reindex', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ force: false })
  });
  booksRefreshStatus();
}

async function booksExtract() {
  await fetch('/api/books/extract', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({})
  });
  booksRefreshStatus();
}

async function booksEmbed() {
  const r = await fetch('/api/books/embed', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({})
  });
  const d = await r.json();
  if (!d.success) alert(d.error || _bkT("embed_failed"));
  booksRefreshStatus();
}

/* ==========================================================================
 * BROWSING
 * ========================================================================== */

function booksView(view) {
  booksCurrentView = view;
  booksPageNum = 0;
  if (view === 'comics') booksFilter = { kind: 'comic' };
  else if (view === 'shelf') booksFilter = {};
  ['shelf', 'authors', 'series', 'comics'].forEach(v => {
    const b = _bq('btab_' + v);
    if (b) b.className = 'px-3 py-1 ' +
      (v === view ? 'bg-blue-600' : 'bg-gray-700 hover:bg-gray-600');
  });
  booksReload();
}

function booksSearchDebounced() {
  clearTimeout(booksSearchTimer);
  booksSearchTimer = setTimeout(() => { booksPageNum = 0; booksReload(); }, 300);
}

function booksPage(delta) {
  const max = Math.max(0, Math.ceil(booksTotal / BOOKS_PER_PAGE) - 1);
  booksPageNum = Math.min(max, Math.max(0, booksPageNum + delta));
  booksReload();
}

async function booksReload() {
  const q = (_bq('books_search')?.value || '').trim();
  const semantic = _bq('books_semantic')?.checked;

  if (semantic && q) return booksSemanticSearch(q);
  if (booksCurrentView === 'authors' && !q) return booksLoadAuthors();
  if (booksCurrentView === 'series' && !q) return booksLoadSeries();
  return booksLoadShelf(q);
}

async function booksLoadShelf(q) {
  const p = new URLSearchParams({
    page: booksPageNum, per: BOOKS_PER_PAGE,
    sort: _bq('books_sort')?.value || 'title'
  });
  if (q) p.set('q', q);
  Object.entries(booksFilter).forEach(([k, v]) => p.set(k, v));

  const list = _bq('books_list');
  list.innerHTML = `<div class="text-gray-500 text-sm p-4">${_esc(_t("common.loading"))}</div>`;
  const d = await latestJson('books_list', '/api/books/list?' + p);
  if (d === undefined) return;
  if (!d || !d.success) { list.innerHTML = `<div class="text-red-400 p-4">${_esc(_t("errors.failed"))}</div>`; return; }

  booksTotal = d.total;
  if (!d.books.length) {
    list.innerHTML = `<div class="text-gray-500 text-sm p-4 leading-relaxed">
      ${_esc(_bkT("empty.books"))}<br><span class="text-gray-600">${_bkT("empty.books_hint_html")}</span></div>`;
    _bq('books_pager')?.classList.add('hidden');
    return;
  }

  // Cover grid. Books without a cover get a generated spine so the shelf stays
  // scannable instead of turning into a wall of identical grey boxes.
  list.innerHTML = `<div class="grid gap-3"
      style="grid-template-columns:repeat(auto-fill,minmax(110px,1fr))">
    ${d.books.map(b => bookCard(b)).join('')}
  </div>`;

  const pager = _bq('books_pager');
  if (pager) {
    const pages = Math.ceil(booksTotal / BOOKS_PER_PAGE);
    pager.classList.toggle('hidden', pages <= 1);
    const lbl = _bq('books_page_label');
    if (lbl) lbl.textContent = _bkT("page_label", { page: booksPageNum + 1, pages, total: booksTotal });
  }
}

function bookCard(b) {
  const authors = (b.authors || []).join(', ');
  const cover = b.has_cover
    ? `<img src="/api/books/cover/${encodeURI(b.rel_path)}?v=${b.cover_rev || 0}" loading="lazy"
           class="w-full h-full object-cover" alt="">`
    : `<div class="w-full h-full flex items-center justify-center p-1 text-center
             text-[9px] leading-tight text-gray-300"
           style="background:${_spineColor(b.title)}">${_esc(b.title.slice(0, 60))}</div>`;
  const badge = b.kind === 'comic'
    ? '<span class="absolute top-1 right-1 text-[8px] bg-indigo-700 px-1 rounded">CBZ</span>'
    : `<span class="absolute top-1 right-1 text-[8px] bg-black/70 px-1 rounded uppercase">${_esc(b.fmt)}</span>`;
  const warn = b.text_status === 'needs_backend' || b.text_status === 'failed'
    ? '<span class="absolute bottom-1 left-1 text-[9px] bg-amber-700 px-1 rounded" title="' + _esc(_bkT("text_unavailable")) + '">⚠</span>'
    : '';
  return `
    <div onclick="openBook(${_jsArg(b.rel_path)})"
         class="cursor-pointer group" title="${_esc(b.title)}${authors ? ' - ' + _esc(authors) : ''}">
      <div class="relative aspect-[2/3] bg-gray-800 rounded overflow-hidden
                  border border-gray-700 group-hover:border-blue-500 transition">
        ${cover}${badge}${warn}
      </div>
      <div class="mt-1 text-[10px] text-gray-300 truncate">${_esc(b.title)}</div>
      <div class="text-[9px] text-gray-500 truncate">${_esc(authors)}</div>
    </div>`;
}

/** @brief Deterministic colour from the title, so the same book always gets the same
 * spine and the shelf is visually stable across reloads. */
function _spineColor(title) {
  let h = 0;
  for (const ch of String(title || '')) h = (h * 31 + ch.charCodeAt(0)) % 360;
  return `linear-gradient(160deg,hsl(${h},32%,28%),hsl(${(h + 40) % 360},32%,18%))`;
}

async function booksLoadAuthors() {
  const list = _bq('books_list');
  const d = await latestJson('books_list', '/api/books/authors');
  if (!d || !d.success) return;
  list.innerHTML = d.authors.map(a => `
    <div onclick="booksFilterBy('author', ${_jsArg(a.name)})"
         class="px-3 py-2 rounded hover:bg-gray-800 cursor-pointer flex justify-between
                items-center border-b border-gray-800">
      <span class="text-sm">${_esc(a.name)}</span>
      <span class="text-[10px] text-gray-500">${a.books}</span>
    </div>`).join('') ||
    `<div class="text-gray-500 p-4 text-sm">${_esc(_bkT("empty.authors"))}</div>`;
  _bq('books_pager')?.classList.add('hidden');
}

async function booksLoadSeries() {
  const list = _bq('books_list');
  const d = await latestJson('books_list', '/api/books/series');
  if (!d || !d.success) return;
  list.innerHTML = d.series.map(s => `
    <div onclick="booksFilterBy('series', ${_jsArg(s.name)})"
         class="px-3 py-2 rounded hover:bg-gray-800 cursor-pointer flex justify-between
                items-center border-b border-gray-800">
      <span class="text-sm">${_esc(s.name)}</span>
      <span class="text-[10px] text-gray-500">${_esc(_bkT("series_vols", { n: s.books }))}</span>
    </div>`).join('') ||
    `<div class="text-gray-500 p-4 text-sm">${_esc(_bkT("empty.series"))}</div>`;
  _bq('books_pager')?.classList.add('hidden');
}

function booksFilterBy(key, value) {
  booksFilter = { [key]: value };
  booksPageNum = 0;
  booksCurrentView = 'shelf';
  ['shelf', 'authors', 'series', 'comics'].forEach(v => {
    const b = _bq('btab_' + v);
    if (b) b.className = 'px-3 py-1 ' +
      (v === 'shelf' ? 'bg-blue-600' : 'bg-gray-700 hover:bg-gray-600');
  });
  booksLoadShelf('');
}

/** @brief Passage search: results are PASSAGES, so show the matched text and jump
 * straight to that section rather than dumping the reader at page 1. */
async function booksSemanticSearch(q) {
  const list = _bq('books_list');
  list.innerHTML = `<div class="text-gray-500 text-sm p-4">${_esc(_bkT("searching"))}</div>`;
  const d = await latestJson('books_list', '/api/books/search', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ q, limit: 40 })
  });
  if (d === undefined) return;
  if (!d || !d.success) {
    list.innerHTML = `<div class="text-amber-400 text-sm p-4">${_esc((d && d.error) || _t("errors.failed"))}</div>`;
    return;
  }
  const matches = d.matches || [], results = d.results || [];
  if (!matches.length && !results.length) {
    list.innerHTML = `<div class="text-gray-500 text-sm p-4">${_esc(_bkT("nothing_matched"))}${
      d.note ? `<div class="text-amber-400 text-xs mt-1">${_esc(d.note)}</div>` : ''}</div>`;
    _bq('books_pager')?.classList.add('hidden');
    return;
  }
  const open = rp => `openBook(${_jsArg(rp)})`;
  const head = matches.length ? `
    <div class="mb-3 border border-gray-800 rounded overflow-hidden">
      ${matches.map(b => `
        <div onclick="${open(b.rel_path)}"
             class="px-3 py-1.5 hover:bg-gray-800 cursor-pointer flex items-center gap-2 text-sm">
          <span class="truncate flex-1">${_esc(b.title || b.rel_path)}</span>
          <span class="text-[10px] text-gray-500 truncate max-w-[40%]">${_esc((b.authors || []).join(', '))}</span>
        </div>`).join('')}
    </div>` : '';
  const note = d.note ? `<div class="text-amber-400 text-xs px-1 pb-2">${_esc(d.note)}</div>` : '';
  list.innerHTML = head + note + results.map(b => `
    <div class="mb-3 border border-gray-800 rounded overflow-hidden">
      <div onclick="openBook(${_jsArg(b.rel_path)})"
           class="px-3 py-2 bg-gray-800 hover:bg-gray-750 cursor-pointer flex items-center gap-2">
        <span class="text-sm font-bold truncate flex-1">${_esc(b.title)}</span>
        <span class="text-[10px] text-indigo-300">${(b.score * 100).toFixed(0)}%</span>
      </div>
      ${(b.passages || []).map(p => `
        <div onclick="openBook(${_jsArg(b.rel_path)}, ${p.section})"
             class="px-3 py-2 text-[11px] text-gray-400 leading-relaxed border-t border-gray-800
                    hover:bg-gray-850 cursor-pointer">
          ...${_esc(p.text)}...
        </div>`).join('')}
    </div>`).join('');
  _bq('books_pager')?.classList.add('hidden');
}

/* ==========================================================================
 * OPENING A BOOK
 * ========================================================================== */

/** @brief Fill the Book tab (and, in book mode, the format tab) for a book. Shared
 *  with the comics module, which calls booksShowFor(archive) so a cbz opened in
 *  its reader gets the same Book tab. Returns false when relPath isn't a book.
 */
async function booksShowFor(relPath, withFormat) {
  await booksFlush();
  const r = await fetch('/api/books/detail?rel_path=' + encodeURIComponent(relPath));
  const d = await r.json();
  if (!d.success) return false;
  booksFlush();
  currentBook = d.book;
  fillBookControls(currentBook);
  loadBookmarks();
  _bookFmtAvailable = false;
  if (withFormat) loadBookFormat(relPath);
  return true;
}
window.booksShowFor = booksShowFor;

async function loadBookFormat(relPath) {
  const mount = _bq('book_fmt_groups'); if (!mount) return;
  mount.innerHTML = '';
  let d = null;
  try { d = await (await fetch('/api/books/embedded?rel_path=' + encodeURIComponent(relPath))).json(); } catch (e) {}
  if (!currentBook || currentBook.rel_path !== relPath) return;   // moved on meanwhile
  const groups = (d && d.success && d.groups) || [];
  _bookFmtAvailable = groups.length > 0;
  const btn = document.querySelector('.controls-tab[data-tab="book_fmt"]');
  if (btn) btn.textContent = (d && d.label) || _bkT("fmt.tab");
  const t = _bq('book_fmt_title'); if (t) t.textContent = _bkT("fmt.title", { label: (d && d.label) || _bkT("fmt.embedded") });
  mount.innerHTML = groups.map(g => `
    <div>
      <div class="text-[10px] font-bold text-gray-400 uppercase tracking-wider border-b border-gray-800 pb-0.5 mb-1">${_esc(g.label)}</div>
      ${g.fields.map(f => `
        <div class="flex gap-2 py-0.5">
          <span class="w-28 flex-shrink-0 text-gray-500 truncate" title="${_esc(f.key)}">${_esc(f.key)}</span>
          <span class="text-gray-200 break-words min-w-0 whitespace-pre-wrap">${_esc(f.value)}</span>
        </div>`).join('')}
    </div>`).join('');
  if (typeof applyMediaModeTabs === 'function') applyMediaModeTabs();
}

async function openBook(relPath, section) {
  await booksFlush();
  const r = await fetch('/api/books/detail?rel_path=' + encodeURIComponent(relPath));
  const d = await r.json();
  if (!d.success) { alert(_bkT("open_failed")); return; }
  // Comic archives are the comics module's: same reader + metadata editor as
  // folder comics. Falls back to the paged text reader when it's off.
  if (d.book.kind === 'comic' && window.openComicArchive) { openComicArchive(relPath); return; }
  booksFlush();
  currentBook = d.book;

  // The book is what the centre shows now: it takes the gallery ring and the
  // image it replaced gets it back on close.
  if (typeof mediaMode === 'undefined' || mediaMode === 'image') _bookPrevFile = window.currentFile;
  window.currentFile = relPath;
  if (typeof refreshSelectionUI === 'function') refreshSelectionUI();
  setMediaMode('book');
  fillBookControls(currentBook);
  loadBookmarks();
  _bookFmtAvailable = false;
  loadBookFormat(relPath);
  if (typeof openReader === 'function') openReader(currentBook, section);
}
let _bookPrevFile = null;

function closeBook() {
  booksFlush();
  currentBook = null;
  if (typeof closeReader === 'function') closeReader();
  setMediaMode('image');
  const prev = _bookPrevFile; _bookPrevFile = null;
  if (prev && typeof selectFile === 'function') selectFile(prev);
  else { window.currentFile = null; if (typeof refreshSelectionUI === 'function') refreshSelectionUI(); }
}

/** @brief Delete the open book (the Delete key in book mode routes here). Removes the
 * file by default - same as deleting an image - so confirm first, then close
 * the reader and refresh the shelf so the gone book drops out of the list. */
async function deleteCurrentBook() {
  if (!currentBook) return;
  // UX guard only - the server enforces write on tab.books regardless. This just
  // avoids firing a request that would 403 and gives a clear reason instead.
  if (!_booksWritable()) {
    if (typeof showToast === 'function') showToast(_bkT("delete.no_permission"));
    return;
  }
  const title = currentBook.title || currentBook.rel_path || _bkT("delete.this_book");
  if (!confirm(_bkT("delete.confirm", { title }))) return;
  const rp = currentBook.rel_path;
  clearTimeout(booksSaveTimer); booksSaveTimer = null;
  const d = await fetch('/api/books/delete', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rel_path: rp })
  }).then(r => r.json()).catch(() => ({ success: false }));
  if (!d.success) { alert(_bkT("delete.failed")); return; }
  if (typeof showToast === 'function') showToast(_bkT("delete.done", { title }));
  closeBook();
  if (typeof booksReload === 'function') booksReload();
}

/* ==========================================================================
 * METADATA EDITOR (controls pane, book mode)
 * ========================================================================== */

function fillBookControls(b) {
  _bq('book_title').value = b.title || '';
  _bq('book_authors').value = (b.authors || []).join('\n');
  _bq('book_series').value = b.series || '';
  _bq('book_series_index').value = b.series_index ?? '';
  _bq('book_published').value = b.published || '';
  _bq('book_language').value = b.language || '';
  _bq('book_publisher').value = b.publisher || '';
  _bq('book_isbn').value = b.isbn || '';
  _bq('book_description').value = b.description || '';

  _bq('book_fmt_badge').textContent = b.fmt || '-';
  _bq('book_kind_badge').textContent = b.kind || '-';
  _bq('book_size_badge').textContent =
    [_fmtBytes(b.size), b.page_count ? _bkT("pages_short", { n: b.page_count }) : '',
     b.word_count ? _bkT("kwords", { n: (b.word_count / 1000).toFixed(0) }) : '']
      .filter(Boolean).join(' | ');

  const dl = _bq('book_download');
  if (dl) dl.href = '/api/books/download/' + encodeURI(b.rel_path);

  // Text status - the one thing worth shouting about, because a book you can't
  // read is the failure mode that matters.
  const badge = _bq('book_text_badge');
  const warn = _bq('book_text_warn');
  const ok = b.text_status === 'ok' || b.reader === 'paged';
  badge.textContent = ok ? '' : b.text_status;
  badge.className = ok ? '' : 'text-amber-400 font-bold';
  warn.classList.toggle('hidden', ok);
  if (!ok) _bq('book_text_warn_msg').textContent =
    b.text_error || _bkT("text_not_extracted");

  const paged = b.reader === 'paged';
  _bq('book_comic_tools').classList.toggle('hidden', !paged || (b.fmt === 'pdf' && b.text_status === 'ok'));
  if (paged) {
    _comicStatus(_bkT("comic.ready"));
    _comicToggleRunning(false);
    _comicSummary().then(renderComicSummary);
  }

  renderBookStars(b.rating || 0);
  _bookSaved = _bookForm();
  // the book's tags: the tagging module's box (absent while tagging is off)
  if (window.CIMTagging) window.CIMTagging.load(b.rel_path);
  renderSubjects(b.subjects || []);
  if (typeof applyFeatureVisibility === 'function') applyFeatureVisibility(_bq('book_panel'));
  updateProgressUI(b.progress?.percent || 0);
  loadSeriesOptions();
}

function updateProgressUI(pct) {
  const p = Math.max(0, Math.min(100, Math.round(pct)));
  const bar = _bq('book_progress_bar');
  if (bar) bar.style.width = p + '%';
  const lbl = _bq('book_progress_label');
  if (lbl) lbl.textContent = p ? `${p}%` : _bkT("unread");
}

function renderBookStars(rating) {
  const el = _bq('book_stars');
  if (!el) return;
  el.innerHTML = '';
  for (let i = 1; i <= 5; i++) {
    const s = document.createElement('span');
    s.textContent = i <= rating ? '★' : '☆';
    s.className = 'cursor-pointer ' + (i <= rating ? 'text-amber-400' : 'text-gray-600');
    s.onclick = () => { if (_booksWritable()) { renderBookStars(i); booksAutosave(); } };
    el.appendChild(s);
  }
  el.dataset.rating = rating;
}

function booksClearRating() { renderBookStars(0); booksAutosave(); }

/** @brief Publisher-supplied subjects are shown separately and read-only - they're
 * useful signal but they aren't the user's taxonomy, and merging the two makes
 * both useless. With the tagging module on, clicking one adds it as a tag of the
 * book (genre namespace); without it they are plain labels. */
function renderSubjects(subjects) {
  const el = _bq('book_subjects');
  if (!el) return;
  const cls = 'text-[9px] bg-gray-800 border border-gray-700 px-1.5 py-0.5 rounded text-gray-400';
  el.innerHTML = window.CIMTagging
    ? subjects.map(s => `
      <button onclick="booksPromoteSubject(${_jsArg(s)})" data-feature="tagging" data-write-gate="tagging"
        title="${_esc(_bkT("add_to_tags"))}" class="${cls} hover:bg-gray-700">${_esc(s)}</button>`).join('')
    : subjects.map(s => `<span class="${cls}">${_esc(s)}</span>`).join('');
}

/** @brief Add a publisher subject to the open book's tags (the tagging module saves it). */
function booksPromoteSubject(s) {
  if (!currentBook || !window.CIMTagging) return;
  if (window.CIMTagging.state.filename !== currentBook.rel_path) window.CIMTagging.load(currentBook.rel_path);
  window.CIMTagging.add([s], { ns: 'genre' });
}

async function loadSeriesOptions() {
  try {
    const r = await fetch('/api/books/series');
    const d = await r.json();
    const dl = _bq('book_series_options');
    if (d.success && dl) {
      dl.innerHTML = d.series.map(s => `<option value="${_esc(s.name)}"></option>`).join('');
    }
  } catch (e) { /* non-fatal */ }
}

/** @brief Whether the requester may change books (the editor's fields are read-only and
 *  its buttons hidden otherwise: #book_panel's data-write-gate; this covers what the gate
 *  does not reach, the stars and the autosave). */
function _booksWritable() {
  return !window.CIMFeatures || window.CIMFeatures.canWrite('tab.books');
}

function booksAutosave() {
  if (!_booksWritable()) return;
  clearTimeout(booksSaveTimer);
  booksSaveTimer = setTimeout(booksSave, 700);
}

/** @brief The editor's fields as they were loaded or last saved. */
let _bookSaved = {};
/** @brief The promise of the save that is running. */
let _bookSaving = Promise.resolve();

/** @brief What the editor's fields hold, as the server takes it. */
function _bookForm() {
  return {
    title: _bq('book_title').value,
    authors: _bq('book_authors').value.split('\n').map(s => s.trim()).filter(Boolean),
    series: _bq('book_series').value,
    series_index: _bq('book_series_index').value || null,
    published: _bq('book_published').value,
    language: _bq('book_language').value,
    publisher: _bq('book_publisher').value,
    isbn: _bq('book_isbn').value,
    description: _bq('book_description').value,
    rating: parseInt(_bq('book_stars').dataset.rating || '0', 10),
  };
}

/** @brief Save a waiting edit at once, to the open book.
 *  @return the promise of the last save. */
function booksFlush() {
  if (booksSaveTimer) booksSave();
  return _bookSaving;
}
window.booksFlush = booksFlush;

/** @brief Save the fields that changed since they were loaded, and only those: the others may
 *  have been changed elsewhere meanwhile (the Comic tab, the description above the tabs).
 *  @return the save's promise. */
function booksSave() {
  clearTimeout(booksSaveTimer); booksSaveTimer = null;
  if (!currentBook) return _bookSaving;
  const book = currentBook, form = _bookForm(), changed = {}, before = {};
  for (const k in form) {
    if (JSON.stringify(form[k]) === JSON.stringify(_bookSaved[k])) continue;
    changed[k] = form[k]; before[k] = _bookSaved[k];
  }
  if (!Object.keys(changed).length) return _bookSaving;
  Object.assign(_bookSaved, changed);
  const st = _bq('book_status_text');
  if (st) st.textContent = _t("common.saving");
  _bookSaving = _bookSaving.then(async () => {
    const d = await fetch('/api/books/meta', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rel_path: book.rel_path, ...changed })
    }).then(r => r.json()).catch(() => ({ success: false }));
    const open = currentBook === book;
    if (d.success) {
      Object.assign(book, changed);
      if (open && st) st.textContent = _t("common.saved");
      window.dispatchEvent(new CustomEvent('cim:book-saved', { detail: { rel_path: book.rel_path, fields: Object.keys(changed) } }));
      return;
    }
    const why = d.error || _t("errors.save_failed");
    if (open) {
      Object.assign(_bookSaved, before);
      if (st) st.textContent = why;
    }
    if (typeof showToast === 'function') showToast(`${book.title || book.rel_path}: ${why}`);
  });
  return _bookSaving;
}

async function booksExtractCurrent() {
  if (!currentBook) return;
  const st = _bq('book_status_text');
  if (st) st.textContent = _bkT("extract.running");
  const r = await fetch('/api/books/extract', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rel_path: currentBook.rel_path })
  });
  const d = await r.json();
  if (st) st.textContent = d.status === 'ok' ? _bkT("extract.done") : (d.status || _t("errors.failed"));
  if (d.status === 'ok') openBook(currentBook.rel_path);
}

function booksMarkUnread() { setBookProgress('', 0); }
function booksMarkRead() { setBookProgress('end', 100); }

async function setBookProgress(locator, percent) {
  if (!currentBook) return;
  const d = await fetch('/api/books/progress', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rel_path: currentBook.rel_path, locator, percent })
  }).then(r => r.json()).catch(() => null);
  if (d?.progress && currentBook) currentBook.progress = d.progress;
  updateProgressUI(percent);
}

async function booksFindSimilar() {
  if (!currentBook) return;
  const seed = [currentBook.title, (currentBook.authors || []).join(' '),
                currentBook.description].filter(Boolean).join('. ').slice(0, 800);
  // a one-off passage search: the Passages toggle stays as the user left it
  _bq('books_search').value = seed.slice(0, 80);
  booksSemanticSearch(seed);
}

/* ==========================================================================
 * BOOK TOOLS - other modules' buttons in the book editor
 *
 * The books module runs no tools itself. It offers slots in its editor and a
 * registration hook; a module that has something to offer (the vlm module's AI
 * tags and blurb) sees the hook and adds its buttons:
 *
 *   registerBookTool('tags', {id, label, url, title, variant, feature, busy})
 *   slots: 'tags' (beside Tags), 'description' (beside Description)
 *
 * The button POSTs {rel_path} of the open book to `url`, so it needs write on its
 * `feature` (data-write-gate: a read-only user does not see it). The reply's `tags` go to
 * the tagging module as suggestions (a reply with `applied: true` wrote them itself:
 * the tag box is reloaded), its `description` is added to the book's and the usual
 * autosave writes it; `message` is shown, `error` reported. A module
 * whose script runs before this one listens for `cim:book-tools` on window.
 * ========================================================================== */

const _bookTools = {};

function registerBookTool(slot, spec) {
  const box = document.querySelector(`[data-book-tools="${slot}"]`);
  if (!box || !spec || !spec.id || !spec.url) return false;
  _bookTools[spec.id] = spec;
  box.querySelector(`[data-book-tool="${spec.id}"]`)?.remove();
  const tmp = document.createElement('span');
  tmp.innerHTML = cimButton({ size: 'xs', variant: spec.variant || 'secondary', label: spec.label,
                              title: spec.title, feature: spec.feature,
                              attrs: spec.feature ? { 'data-book-tool': spec.id, 'data-write-gate': spec.feature }
                                                  : { 'data-book-tool': spec.id },
                              onclick: `booksRunTool('${String(spec.id).replace(/[^\w-]/g, '')}', this)` });
  const btn = tmp.firstElementChild;
  box.appendChild(btn);
  if (typeof applyFeatureVisibility === 'function') applyFeatureVisibility(box);
  return true;
}
window.registerBookTool = registerBookTool;

async function booksRunTool(id, el) {
  const spec = _bookTools[id];
  if (!spec) return;
  if (!currentBook) { showToast(_bkT("open_first")); return; }
  const rp = currentBook.rel_path;
  const og = el ? el.textContent : '';
  if (el) { el.disabled = true; el.textContent = spec.busy || '...'; }
  try {
    const d = await fetch(spec.url, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rel_path: rp })
    }).then(r => r.json()).catch(() => ({ success: false, error: _t("errors.network_error") }));
    if (!currentBook || currentBook.rel_path !== rp) return;    // another book opened meanwhile
    if (d.success === false || d.error) { alert(_bkT("tool_failed", { tool: spec.label || _bkT("tool"), error: d.error || '' })); return; }
    booksApplyResult(d);
    if (d.message) showToast(d.message);
  } finally {
    if (el) { el.disabled = false; el.textContent = og; }
  }
}

/** @brief A tool's reply into the editor: tags to the tagging module (reloaded when the
 * tool saved them, else handed over as an AI result: suggestions), a description added
 * below the one there (autosave writes it). */
function booksApplyResult(d) {
  let changed = false;
  if (d.tags && d.tags.length && window.CIMTagging) {
    if (window.CIMTagging.state.filename !== currentBook.rel_path || d.applied) {
      window.CIMTagging.load(currentBook.rel_path);
    }
    if (!d.applied) {
      window.dispatchEvent(new CustomEvent('cim:ai-result', { detail: { result: { tags: d.tags } } }));
    }
  }
  if (d.description) {
    const ta = _bq('book_description');
    ta.value = (ta.value.trim() ? ta.value.trim() + '\n\n' : '') + d.description;
    changed = true;
  }
  if (changed) booksAutosave();
}

// The hook exists now: tell modules whose script ran first.
window.dispatchEvent(new Event('cim:book-tools'));

/* ==========================================================================
 * COMIC TOOLS - panel detection & OCR over a paged book
 *
 * The work happens server-side, one page at a time, and results are stored per
 * page. Everything here is either "start a job", "poll it", or "show what came
 * back". The reader draws the overlay itself (reader.js) from the same stored
 * data, so a page analysed once needs no further round-trip to display.
 * ========================================================================== */

let comicPollTimer = null;

function _comicOpts() {
  return {
    rtl: !!_bq('comic_rtl')?.checked,
    per_panel: !!_bq('comic_per_panel')?.checked,
    force: !!_bq('comic_force')?.checked,
  };
}

function booksComicPanels() { return _comicRun('panels'); }
function booksComicOCR()    { return _comicRun('ocr'); }
function booksComicBoth()   { return _comicRun('both'); }

async function _comicRun(mode) {
  if (!currentBook) return;
  if (currentBook.reader !== 'paged') {
    _comicStatus(_bkT("comic.only_paged"));
    return;
  }
  const body = { rel_path: currentBook.rel_path, mode, ..._comicOpts() };
  // OCR without a panel pass reuses stored panels; warn if there aren't any,
  // because the lines would all land unplaced and the transcript would be one
  // undifferentiated blob.
  if (mode === 'ocr') {
    const s = await _comicSummary();
    if (s && !s.with_panels) {
      if (!confirm(_bkT("comic.detect_first"))) {
        // fall through and OCR anyway
      } else {
        return _comicRun('both');
      }
    }
  }
  const d = await fetch('/api/books/comic/analyze', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body)
  }).then(r => r.json()).catch(() => ({ success: false, error: _t("errors.request_failed") }));
  if (!d.success) { _comicStatus(d.error || _bkT("comic.not_started")); return; }
  _comicStatus(_bkT("comic.started"));
  booksRefreshStatus();
  _comicPoll();
}

async function booksComicCancel() {
  await fetch('/api/books/comic/cancel', { method: 'POST' });
  _comicStatus(_bkT("comic.cancelling"));
}

function _comicStatus(msg) {
  const st = _bq('comic_status');
  if (st) st.textContent = msg;
  const bst = _bq('book_status_text');
  if (bst) bst.textContent = msg;
}

async function _comicSummary() {
  if (!currentBook) return null;
  try {
    const d = await fetch('/api/books/comic/summary?rel_path='
                          + encodeURIComponent(currentBook.rel_path))
      .then(r => r.json());
    return d.success ? d : null;
  } catch (e) { return null; }
}

function _comicPoll() {
  clearTimeout(comicPollTimer);
  comicPollTimer = setTimeout(async () => {
    const [st, sum] = await Promise.all([
      fetch('/api/books/status').then(r => r.json()).catch(() => null),
      _comicSummary()
    ]);
    const s = st?.state || {};
    if (s.comic) {
      _comicStatus(_bkT("comic.progress", { stage: s.comic_stage, done: s.comic_done, total: s.comic_total }));
      _comicPoll();
    } else {
      renderComicSummary(sum);
      if (s.last_error) _comicStatus(s.last_error);
      // Refresh the overlay for the page currently on screen.
      // force: the run just wrote new rows, so the cached analysis is stale.
      if (typeof reloadPageAnalysis === 'function') reloadPageAnalysis(true);
    }
    _comicToggleRunning(!!s.comic);
  }, 1200);
}

function _comicToggleRunning(running) {
  _bq('comic_cancel')?.classList.toggle('hidden', !running);
  ['btn_comic_panels', 'btn_comic_ocr', 'btn_comic_both'].forEach(id => {
    const b = _bq(id);
    if (b) { b.disabled = running; b.classList.toggle('opacity-50', running); }
  });
}

function renderComicSummary(s) {
  const el = _bq('comic_summary');
  if (!el) return;
  if (!s || !s.page_count) { el.textContent = ''; return; }
  // Reading direction is a property of the book, not of this visit. Restoring
  // it stops an OCR-only re-run from quietly flipping a manga back to LTR.
  const rtlBox = _bq('comic_rtl');
  if (rtlBox && s.with_panels) rtlBox.checked = !!s.rtl;
  const pct = n => Math.round((n / s.page_count) * 100);
  el.innerHTML =
    `<span class="${s.with_panels ? 'text-sky-400' : 'text-gray-600'}">`
    + `▦ ${_esc(_bkT("comic.summary_panels", { n: s.with_panels, total: s.page_count, pct: pct(s.with_panels) }))}</span> | `
    + `<span class="${s.with_ocr ? 'text-sky-400' : 'text-gray-600'}">`
    + `${_esc(_bkT("comic.summary_ocr", { n: s.with_ocr, total: s.page_count, pct: pct(s.with_ocr) }))}</span>`;
  if (!s.ocr_available) {
    el.innerHTML += `<div class="text-amber-400 mt-0.5">${_esc(_bkT("comic.no_ocr"))}</div>`;
  }
  const tbtn = _bq('comic_transcript_btn');
  if (tbtn) tbtn.classList.toggle('hidden', !s.with_text);
}

async function booksComicTranscript() {
  if (!currentBook) return;
  const url = '/api/books/comic/text?format=txt&rel_path='
            + encodeURIComponent(currentBook.rel_path);
  const txt = await fetch(url).then(r => r.text());
  if (!txt.trim()) { _comicStatus(_bkT("comic.no_text")); return; }
  const w = window.open('', '_blank');
  if (w) {
    w.document.title = _bkT("comic.transcript_title", { title: currentBook.title || _bkT("comic.transcript") });
    const pre = w.document.createElement('pre');
    pre.style.cssText = 'white-space:pre-wrap;font:13px/1.5 ui-monospace,monospace;'
                      + 'padding:24px;background:#111;color:#ddd;margin:0;min-height:100vh';
    pre.textContent = txt;
    w.document.body.style.margin = '0';
    w.document.body.appendChild(pre);
  } else {
    navigator.clipboard?.writeText(txt);
    _comicStatus(_bkT("comic.popup_blocked"));
  }
}

/* ==========================================================================
 * BOOKMARKS
 * ========================================================================== */

async function loadBookmarks() {
  if (!currentBook) return;
  const r = await fetch('/api/books/bookmarks?rel_path=' +
                        encodeURIComponent(currentBook.rel_path));
  const d = await r.json();
  if (d.success) renderBookmarks(d.bookmarks);
}

/** @brief The open book's bookmarks in its editor. */
function renderBookmarks(bookmarks) {
  const el = _bq('book_bookmarks');
  if (!el) return;
  el.innerHTML = bookmarks.map(b => `
    <div class="flex items-center gap-1 text-[11px] px-1.5 py-1 rounded hover:bg-gray-800">
      <span onclick="readerGoto(${_jsArg(b.locator)})"
            class="flex-1 truncate cursor-pointer text-gray-300">${_esc(b.label || b.locator)}</span>
      <button onclick="deleteBookmark(${b.id})" data-gate-keep class="text-gray-500 hover:text-red-400 px-1">✕</button>
    </div>`).join('') ||
    `<div class="text-[10px] text-gray-600 px-1">${_esc(_bkT("empty.bookmarks"))}</div>`;
}

async function deleteBookmark(id) {
  await fetch('/api/books/bookmarks', {
    method: 'DELETE', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id })
  });
  loadBookmarks();
}

/* ==========================================================================
 * TRIAGE
 * ========================================================================== */

async function openTriageModal() {
  _bq('book_triage_modal').classList.remove('hidden');
  const r = await fetch('/api/books/triage');
  const d = await r.json();
  const list = _bq('triage_list');
  if (!d.success) { list.innerHTML = `<div class="text-red-400">${_esc(_t("errors.failed"))}</div>`; return; }
  _bq('triage_count').textContent = _bkT("triage.pending", { n: d.items.length });
  if (!d.items.length) {
    list.innerHTML = `<div class="text-gray-500 p-4 text-sm">${_esc(_bkT("triage.nothing"))} </div>`;
    return;
  }
  list.innerHTML = d.items.map(it => `
    <div class="border border-gray-700 rounded p-2 bg-gray-850">
      <div class="flex items-center gap-2 mb-1">
        <span class="font-mono text-[10px] bg-gray-700 px-1 rounded">${_esc(it.ext)}</span>
        <span class="text-xs truncate flex-1 text-gray-300">${_esc(it.rel_path)}</span>
        <span class="text-[10px] text-gray-500">${_fmtBytes(it.size)}</span>
      </div>
      <div class="text-[10px] text-amber-400 mb-1">${_esc(it.reason)}</div>
      <div class="text-[10px] text-gray-500 bg-gray-900 rounded p-1.5 mb-2 font-mono
                  max-h-16 overflow-hidden">${_esc(it.preview || _bkT("triage.no_preview"))}</div>
      <div class="flex gap-1 flex-wrap">
        <button onclick="triageDecide(${_jsArg(it.rel_path)},'book')"
          class="text-[10px] bg-green-700 hover:bg-green-600 px-2 py-1 rounded font-bold">
          ${_esc(_bkT("triage.is_book"))}</button>
        <button onclick="triageDecide(${_jsArg(it.rel_path)},'not_book')"
          class="text-[10px] bg-gray-700 hover:bg-gray-600 px-2 py-1 rounded">${_esc(_bkT("triage.not_book"))}</button>
        <span class="flex-1"></span>
        <button onclick="triageDecideAll(${_jsArg(it.ext)},${_jsArg(it.reason)},'book')"
          class="text-[10px] bg-green-900 hover:bg-green-800 px-2 py-1 rounded"
          title="${_esc(_bkT("triage.all_book_tip"))}">
          ${_esc(_bkT("triage.all_book"))}</button>
        <button onclick="triageDecideAll(${_jsArg(it.ext)},${_jsArg(it.reason)},'not_book')"
          class="text-[10px] bg-gray-800 hover:bg-gray-700 px-2 py-1 rounded"
          title="${_esc(_bkT("triage.all_skip_tip"))}">
          ${_esc(_bkT("triage.all_skip"))}</button>
      </div>
    </div>`).join('');
}

function closeTriageModal() {
  _bq('book_triage_modal').classList.add('hidden');
  booksRefreshStatus();
  booksReload();
}

async function triageDecide(relPath, decision) {
  await fetch('/api/books/triage/decide', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rel_path: relPath, decision })
  });
  openTriageModal();
}

async function triageDecideAll(ext, reason, decision) {
  const r = await fetch('/api/books/triage/decide_all', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ext, reason, decision })
  });
  const d = await r.json();
  if (d.success) openTriageModal();
}
/* Register the Books left tab via the generic left-tab extension point, so the
 * button + pane are module-owned rather than hard-coded in core panes.js. */
(function () {
  function reg() {
    if (!window.registerLeftTab) { setTimeout(reg, 100); return; }
    registerLeftTab({
      id: "books",
      onShow: () => {
        if (typeof booksRefreshStatus === "function") booksRefreshStatus();
        const l = document.getElementById("books_shelf");
        if ((!l || !l.children.length) && typeof booksReload === "function") booksReload();
      },
    });
  }
  if (document.readyState === "loading")
    window.addEventListener("DOMContentLoaded", reg);
  else reg();
})();