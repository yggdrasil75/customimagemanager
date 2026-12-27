"""! @file
@brief book_routes.py - HTTP surface for the books/comics side.
========================================================

manager.py is already 8.5k lines. Rather than append a twelfth feature block to
it, the book endpoints live here and get mounted with one call:

    import book_routes
    book_routes.register(app, {
        "db": _db, "media_dir": MEDIA_DIR, "safe_path": get_safe_path,
        "embed_text": _oai_embed_text, "embed_enabled": _oai_embed_enabled,
        "embed_tag": _oai_embed_tag, "logger": access_logger,
    })

Everything this module needs from manager.py arrives through that dict, so there
is no import cycle and no duplicated DB/config logic. The music block in
manager.py stays where it is; this is the pattern to move toward, not a
retroactive demand that music be moved.

ENDPOINTS
---------
  GET  /api/books/status                  counts + worker progress
  POST /api/books/reindex                 walk MEDIA_DIR, classify, upsert
  POST /api/books/extract                 extract text for books missing it
  POST /api/books/embed                   embed passages for search
  GET  /api/books/list                    browse/filter/paginate
  GET  /api/books/authors|series          browse facets
  GET  /api/books/detail                  one book, full metadata
  POST /api/books/meta                    edit metadata
  GET  /api/books/cover/<path>            cover JPEG (cached on disk)
  GET  /api/books/section/<path>          one section of a flow book (HTML)
  GET  /api/books/page/<path>             one page of a paged book (JPEG)
  GET  /api/books/toc/<path>              section titles
  GET/POST /api/books/progress            reading position
  GET/POST/DELETE /api/books/bookmarks    bookmarks + notes
  POST /api/books/bookmarks/delete        the same delete for clients that only POST
  GET  /api/books/sync                    position + bookmarks, polled by an open book
  GET  /api/books/text/<path>             a PDF page's text and where it stands
  POST /api/books/search                  passage-level semantic search
  GET  /api/books/triage                  the "is this a book?" queue
  POST /api/books/triage/decide           answer one triage item
"""
from __future__ import annotations

import os
import html
import json
import time
import threading

import numpy as np
from flask import request, jsonify, send_file, Response


from . import book_index as bi
from . import book_cover
import hashlib
import mimetypes
from urllib.parse import quote

import common

# Filled in by register().
CTX: dict = {}

book_state = {
    "indexing": False, "indexed": 0, "total": 0,
    "extracting": False, "ext_done": 0, "ext_total": 0,
    "embedding": False, "emb_done": 0, "emb_total": 0,
    "comic": False, "comic_done": 0, "comic_total": 0,
    "comic_book": "", "comic_stage": "",
    "status": "idle", "last_error": "",
}

# Set to ask the running comic job to stop. A 400-page volume with per-panel
# OCR is a long job, and starting one you can't stop is a trap.
_comic_cancel = threading.Event()

def _db():
    return CTX["db"]()


def _bm():
    """! @brief The book_metadata service (the book file's own metadata), or None."""
    return bi.book_metadata()


def _tg():
    """! @brief The tagging service (a book file's tags), or None while tagging is off."""
    fn = CTX.get("tagging")
    return fn() if fn else None


def _tag_clause(text, column="rel_path", partial=False):
    """! @brief (sql, params) matching rows whose file carries the tag `text` (the
    tagging service's files_with), or with `partial` a tag whose text contains it
    (files_matching); ("", []) without tagging or a tag."""
    tg = _tg()
    if tg is None or not str(text or "").strip():
        return "", []
    find = tg.files_matching if partial else tg.files_with
    sub, params = find(str(text).strip())
    return f"{column} IN ({sub})", list(params)


def _uf(*a, **kw):
    """! @brief A books-table row write through the core's update_file.
    These are the index rows (text, chunks, progress, triage, the cached
    copy of the metadata) and so are DB-only (dont_write=True). The book's own
    metadata reaches the file through the book_metadata module's writer for
    the book kind, whenever it is edited (mirror_written keeps the row in step)."""
    kw.setdefault("dont_write", True)
    return CTX["update_file"](*a, **kw)

def _media():
    return CTX["media_dir"]

def _abs(rel):
    return CTX["safe_path"](_media(), rel)

def _log():
    return CTX["logger"]

_READER_POSTS = ("/api/books/progress", "/api/books/bookmarks", "/api/books/bookmarks/delete",
                 "/api/books/search")

## @property BOOK_TABLES
# Every table keyed by a book's rel_path, the triage answers aside.
BOOK_TABLES = ("books", "book_authors", "book_sections", "book_chunks", "book_pages",
               "book_progress", "book_bookmarks", "book_cover_style")


def _visible(column="rel_path"):
    """! @brief (clauses, params) limiting rows to what the requester may see (the access
    policies: another account's users/<name>/ tree is hidden); none for admins / workers."""
    return CTX["files_clause"](column)

def _where(clauses, params, column="rel_path"):
    """! @brief " WHERE ..." of the given clauses plus the access policies', and its params."""
    vc, vp = _visible(column)
    allc = list(clauses) + vc
    return ((" WHERE " + " AND ".join(allc)) if allc else ""), list(params) + vp

def _cache_dir():
    d = os.path.join(_media(), ".bookcache")
    os.makedirs(d, exist_ok=True)
    return d

def _cp():
    """! @brief Comic page renderer/analyser from the comics module, or None."""
    f = CTX.get("comic_pages")
    return f() if f else None


def _ocr_fn():
    """! @brief The picked OCR model as fn(bgr) -> {"engine", "text", "lines"}, or None."""
    f = CTX.get("ocr_fn")
    return f() if f else None


def _converted(rel_path):
    """! @brief Where the EPUB that Calibre made of a book is kept."""
    return os.path.join(_cache_dir(), bi.converted_name(rel_path))


def _user():
    """! @brief Current username, or '' when auth is off. Progress is per-user so a
    shared library doesn't have two people fighting over one bookmark."""
    fn = CTX.get("current_user")
    try:
        return (fn() if callable(fn) else "") or ""
    except Exception:
        return ""

# ==============================================================================
# Indexing
# ==============================================================================

def make_cover(rel_path, abs_path, fmt, meta=None):
    """! @brief A generated cover for a book without one (book_cover), written into the
    file's cover slot when the format has one (EPUB, OPF folder, FB2, DOCX).
    Off with the books_generate_covers setting.
    @return (written into the file, jpeg bytes or None)."""
    if not CTX.get("generate_covers", lambda: True)():
        return False, None
    meta = meta or {}
    row = _db().execute("SELECT title, authors, series, series_index FROM books WHERE rel_path=?",
                        (rel_path,)).fetchone()
    title = (row["title"] if row and row["title"] else meta.get("title")) or \
        os.path.splitext(os.path.basename(rel_path))[0]
    try:
        authors = json.loads(row["authors"]) if row and row["authors"] not in (None, "", "[]") \
            else (meta.get("authors") or [])
    except ValueError:
        authors = meta.get("authors") or []
    series = (row["series"] if row and row["series"] else meta.get("series")) or ""
    sidx = (row["series_index"] if row and row["series_index"] else meta.get("series_index"))
    try:
        jpg = book_cover.generate(title, authors, series, sidx)
    except Exception as e:
        _log().warning(f"books: cover for {rel_path}: {e}")
        return False, None
    _note_cover_style(rel_path)
    written = False
    bm = _bm()
    if bm is not None and fmt in bm.cover_fmts and abs_path and os.path.exists(abs_path):
        res = bm.write_cover(abs_path, fmt, jpg)
        if res["error"]:
            _log().warning(f"books: writing a cover into {rel_path}: {res['error']}")
        written = bool(res["written"])
        if written:
            _log().info(f"books: {rel_path} had no cover; generated one into the file")
    return written, jpg


def _note_cover_style(rel_path, ours=True):
    _db().execute("INSERT OR REPLACE INTO book_cover_style (rel_path, style, ours) VALUES (?, ?, ?)",
                  (rel_path, book_cover.STYLE, 1 if ours else 0))
    _db().commit()


def _drawn_cover(rel_path):
    """! @brief True when the book's cover is one this app drew."""
    r = _db().execute("SELECT ours FROM book_cover_style WHERE rel_path=?", (rel_path,)).fetchone()
    return bool(r and r["ours"])


def _note_file_cover(rel_path, fmt):
    """! @brief The file has a cover of its own where a drawing is never put (a MOBI book):
    it replaces the drawing kept for it. @return True when there was one."""
    bm = _bm()
    if bm is None or fmt in bm.cover_fmts or not _drawn_cover(rel_path):
        return False
    _note_cover_style(rel_path, ours=False)
    return True


def _uncover(rel_path, abs_path, fmt):
    """! @brief Give a book its own cover back where a drawn one was put over it.
    @return the cover's bytes, or None when nothing had to be done."""
    bm = _bm()
    if bm is None or not _drawn_cover(rel_path):
        return None
    own, named = bm.own_cover(abs_path, fmt)
    if not own:
        return None
    if not named:
        jpg = bi.make_cover_jpeg(own, max_edge=1600)
        res = bm.set_cover(abs_path, fmt, jpg) if jpg else {"written": False, "error": "not a picture"}
        if not res["written"]:
            _log().warning(f"books: giving {rel_path} its cover back: {res['error']}")
            return None
    _note_cover_style(rel_path, ours=False)
    return own


def _picked_cover_cached(rel_path):
    """! @brief True for a book whose file has no place for a cover but that was given one."""
    r = _db().execute("SELECT b.cover, s.ours FROM books b JOIN book_cover_style s ON s.rel_path=b.rel_path "
                      "WHERE b.rel_path=?", (rel_path,)).fetchone()
    return bool(r and r["cover"] and not r["ours"] and os.path.exists(os.path.join(_cache_dir(), r["cover"])))


def cover_state(rel_path):
    """! @brief What a book's cover is: "none" (missing, or drawn by this app), "own", or
    "fixed" for one that can't be set (the first page of a PDF or comic)."""
    r = _db().execute("SELECT cover, reader FROM books WHERE rel_path=?", (rel_path,)).fetchone()
    if not r or r["reader"] == "paged":
        return "fixed"
    return "none" if not r["cover"] or _drawn_cover(rel_path) else "own"


def set_cover(rel_path, picture):
    """! @brief Make a picture the book's cover: in its file where the format has a place for
    one, and on the shelf.
    @param picture  the image's bytes.
    @return {"success", "file_written"[, "error"]}."""
    row = _db().execute("SELECT fmt FROM books WHERE rel_path=?", (rel_path,)).fetchone()
    ap = _abs(rel_path) if row else None
    check = CTX.get("check_path")
    if not ap or not os.path.exists(ap) or cover_state(rel_path) == "fixed" \
            or (check and not check(rel_path, write=True)):
        return {"success": False, "file_written": False, "error": "this book's cover can't be set"}
    jpg = bi.make_cover_jpeg(picture, max_edge=1600)
    if not jpg:
        return {"success": False, "file_written": False, "error": "not a picture"}
    bm = _bm()
    res = bm.set_cover(ap, row["fmt"], jpg) if bm is not None else {"written": False, "error": ""}
    if res["error"]:
        _log().warning(f"books: writing a cover into {rel_path}: {res['error']}")
    _note_cover_style(rel_path, ours=False)
    return {"success": _store_cover(rel_path, ap, jpg, file_changed=res["written"]),
            "file_written": res["written"]}


def _store_cover(rp, ap, jpg, file_changed):
    """! @brief A cover's shelf thumbnail into the cache and the book's row."""
    jpg = bi.make_cover_jpeg(jpg) if jpg else None
    if not jpg:
        return False
    name = bi.cover_cache_name(rp)
    try:
        with open(os.path.join(_cache_dir(), name), "wb") as f:
            f.write(jpg)
    except OSError as e:
        _log().warning(f"books: cover cache for {rp}: {e}")
        return False
    upd = {"cover": name, "indexed": time.time()}
    if file_changed:
        try:
            st = os.stat(ap)
            upd.update(mtime=st.st_mtime, size=st.st_size)
        except OSError:
            pass
    sets = ", ".join(f"{k}=?" for k in upd)
    _db().execute(f"UPDATE books SET {sets} WHERE rel_path=?", (*upd.values(), rp))
    _db().commit()
    return True


def redraw_generated_covers(limit=50) -> int:
    """! @brief Covers drawn by an older book_cover.STYLE, drawn again: the ones recorded
    in book_cover_style, and older EPUB / OPF / FB2 covers recognised by their
    cim-cover name (made before covers were recorded). A book's own cover is never
    replaced. @return how many books were looked at (0 = done)."""
    if not CTX.get("generate_covers", lambda: True)():
        return 0
    db = _db()
    rows = db.execute(
        "SELECT b.rel_path, b.fmt, s.ours FROM books b "
        "LEFT JOIN book_cover_style s ON s.rel_path = b.rel_path "
        "WHERE b.kind='book' AND b.reader!='paged' AND COALESCE(b.cover, '')<>'' "
        "AND ((s.rel_path IS NULL AND b.fmt IN ('epub', 'opf-folder', 'fb2')) "
        "     OR (s.ours = 1 AND s.style < ?)) "
        "ORDER BY b.rel_path LIMIT ?", (book_cover.STYLE, limit)).fetchall()
    for r in rows:
        rp, fmt = r["rel_path"], r["fmt"]
        ap = _abs(rp)
        if not ap or not os.path.exists(ap):
            _note_cover_style(rp, ours=bool(r["ours"]))
            continue
        _redraw_one(rp, ap, fmt, known=bool(r["ours"]))
    return len(rows)


def _redraw_one(rp, ap, fmt, known):
    """! @brief Redraw one book's generated cover (in its file when it holds one)."""
    row = _db().execute("SELECT title, authors, series, series_index FROM books WHERE rel_path=?",
                        (rp,)).fetchone()
    title = (row["title"] if row and row["title"] else "") or os.path.splitext(os.path.basename(rp))[0]
    try:
        authors = json.loads(row["authors"] or "[]") if row else []
    except ValueError:
        authors = []
    jpg = book_cover.generate(title, authors, (row["series"] if row else "") or "",
                              row["series_index"] if row else None)
    replaced = False
    if fmt in ("epub", "opf-folder", "fb2"):
        try:
            bm = _bm()
            replaced = bool(bm and bm.replace_generated_cover(ap, fmt, jpg))
        except Exception as e:
            _log().warning(f"books: redrawing the cover of {rp}: {e}")
    if replaced or known:
        _store_cover(rp, ap, jpg, file_changed=replaced)
    _note_cover_style(rp, ours=replaced or known)


def backfill_covers(limit=50) -> int:
    """! @brief Books indexed before covers were generated (or while it was off): give the
    first `limit` of them a cover. @return how many got one."""
    return _backfill_page("", limit)[0]


def _backfill_page(after, limit):
    """! @brief One page of coverless books after `after` (by rel_path) given a cover.
    @return (how many got one, the last rel_path looked at, how many were looked at)."""
    if not CTX.get("generate_covers", lambda: True)():
        return 0, after, 0
    db = _db()
    rows = db.execute("SELECT rel_path, fmt FROM books WHERE COALESCE(cover, '')='' AND kind='book' "
                      "AND reader!='paged' AND rel_path > ? ORDER BY rel_path LIMIT ?",
                      (after, limit)).fetchall()
    n = 0
    for r in rows:
        rp, fmt = r["rel_path"], r["fmt"]
        after = rp
        ap = _abs(rp)
        if not ap or not os.path.exists(ap):
            continue
        written, jpg = make_cover(rp, ap, fmt)
        if not _store_cover(rp, ap, jpg, file_changed=written):
            continue
        n += 1
    return n, after, len(rows)


_backfill_lock = threading.Lock()


def backfill_all() -> int:
    """! @brief Every coverless book given a cover, and covers in an older style redrawn:
    after a scan, and when "Make covers for books without one" is turned on. Pages
    through by name, so books that can't get a cover never stop the rest.
    @return how many got a new cover (0 too when another backfill is running)."""
    if not _backfill_lock.acquire(blocking=False):
        return 0
    try:
        total, after = 0, ""
        while True:
            n, after, seen = _backfill_page(after, 50)
            total += n
            if not seen:
                break
        while redraw_generated_covers(50):
            pass
        return total
    finally:
        _backfill_lock.release()


def _upsert_book(rel_path, abs_path, verdict, force=False) -> bool:
    """! @brief Index one book if new or changed. Returns True if (re)indexed."""
    try:
        st = os.stat(abs_path)
    except OSError:
        return False
    mtime, size = st.st_mtime, st.st_size

    db = _db()
    prev = db.execute("SELECT * FROM books WHERE rel_path=?", (rel_path,)).fetchone()
    unchanged = prev is not None and abs((prev["mtime"] or 0) - mtime) < 1e-6
    # unchanged, and still read the same way (an image-only epub shelved as text
    # before comics were recognised is shelved again, as a comic)
    if not force and unchanged and prev["reader"] == bi.reader_for(verdict.fmt or "", verdict.kind):
        if (prev["meta_rev"] or 0) < bi.META_REV:
            _settle(rel_path, abs_path, prev)
        return False

    fmt = verdict.fmt or "unknown"
    kind = verdict.kind or "book"
    meta = bi.read_metadata(abs_path, fmt)
    fields, unwritten = _merge_row(prev, meta, unchanged, bi.guessed_fields(abs_path))
    if prev is not None and (prev["meta_rev"] or 0) < bi.META_REV:
        own = _uncover(rel_path, abs_path, fmt)
        if own:
            meta["cover_bytes"] = own
            st = os.stat(abs_path)
            mtime, size = st.st_mtime, st.st_size
    if meta.get("cover_bytes"):
        _note_file_cover(rel_path, fmt)

    reader = bi.reader_for(fmt, kind)
    if reader == "paged" and fmt == "epub":
        # a comic packed as an epub: its pages are its pictures
        pages = bi.comic_page_names(abs_path, fmt)
        meta["page_count"] = len(pages) or None
        if pages and not meta.get("cover_bytes"):
            meta["cover_bytes"] = bi.comic_page_bytes(abs_path, fmt, pages[0])

    if not meta.get("cover_bytes") and kind == "book" and reader != "paged" \
            and not _picked_cover_cached(rel_path):
        # no cover in the file: make one from the title / author, and put it in the
        # file's own cover slot where the format has one (the file stays the source)
        written, jpg = make_cover(rel_path, abs_path, fmt, meta)
        if jpg:
            meta["cover_bytes"] = jpg
        if written:
            try:
                st = os.stat(abs_path)
                mtime, size = st.st_mtime, st.st_size  # we changed it: no re-index for that
            except OSError:
                pass

    cover_name = ""
    if meta.get("cover_bytes"):
        jpg = bi.make_cover_jpeg(meta["cover_bytes"])
        if jpg:
            cover_name = bi.cover_cache_name(rel_path)
            try:
                with open(os.path.join(_cache_dir(), cover_name), "wb") as f:
                    f.write(jpg)
            except Exception:
                cover_name = ""

    page_count = meta.get("page_count")
    if page_count is None:
        try:
            page_count = bi.page_count_for(abs_path, fmt)
        except Exception:
            page_count = None

    title = fields["title"] or os.path.splitext(os.path.basename(rel_path))[0]

    db.execute("""
        INSERT INTO books(rel_path, mtime, size, fmt, kind, reader,
                          title, sort_title, authors, series, series_index,
                          publisher, published, language, isbn, identifiers,
                          description, subjects, rating, page_count, cover,
                          source, added, indexed, meta_rev)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(rel_path) DO UPDATE SET
            mtime=excluded.mtime, size=excluded.size, fmt=excluded.fmt,
            kind=excluded.kind, reader=excluded.reader,
            title=excluded.title, sort_title=excluded.sort_title,
            authors=excluded.authors, series=excluded.series,
            series_index=excluded.series_index,
            publisher=excluded.publisher, published=excluded.published,
            language=excluded.language, isbn=excluded.isbn,
            identifiers=excluded.identifiers,
            description=excluded.description, subjects=excluded.subjects,
            rating=excluded.rating, page_count=excluded.page_count,
            cover=CASE WHEN excluded.cover!='' THEN excluded.cover ELSE books.cover END,
            source=excluded.source, indexed=excluded.indexed,
            meta_rev=excluded.meta_rev, text_status='pending', text_rev=0
    """, (rel_path, mtime, size, fmt, kind, reader,
          title, bi.sort_title(title), json.dumps(fields["authors"]),
          fields["series"], fields["series_index"], fields["publisher"],
          fields["published"], fields["language"], fields["isbn"],
          json.dumps(fields["identifiers"]), fields["description"],
          json.dumps(fields["subjects"]), int(fields["rating"] or 0),
          page_count, cover_name,
          fields["source"], time.time(), time.time(), 0 if unwritten else bi.META_REV))
    _set_authors(rel_path, fields["authors"])
    db.commit()
    _write_unwritten(rel_path, unwritten)
    adopt = CTX.get("adopt") and CTX["adopt"]()
    if adopt is not None:              # the metadata module pulls its fields into the sidecar
        try:
            adopt(rel_path, abs_path)
        except Exception as e:
            CTX["logger"].warning(f"books: adopting the metadata of {rel_path}: {e}")
    return True


## @property _SHELF_FIRST
# Fields where an older version's row wins over an unchanged file: it kept edits there.
_SHELF_FIRST = ("title", "authors", "series", "series_index", "description")


def _blank(key, value):
    """! @brief True for a field value that says nothing (0 is a series number, not a rating)."""
    return value in (None, "", [], {}) or (key == "rating" and not value)


def _merge_row(prev, meta, unchanged, guess=None):
    """! @brief A book's shelf fields from its former row and what its file says now.

    The file wins once everything on the shelf has reached it (books.meta_rev). A value only
    the row holds is kept, unless the file was changed since and no longer has it.
    @param prev       the books row, or None.
    @param unchanged  True when the file is the one the row was made from.
    @param guess      what the file name suggests (book_index.guessed_fields): a row value
                      that is only this guess gives way to what the file says.
    @return (fields, those the file does not hold)."""
    file = {k: meta.get(k) for k in _META_KEYS}
    if prev is None:
        return file, {}
    row, settled = _row_fields(prev), (prev["meta_rev"] or 0) >= bi.META_REV
    out, unwritten = {}, {}
    for k, said in file.items():
        own, guessed = row[k], k in meta.get("guessed", ())
        if _blank(k, own) or (k == "source" and own in bi.GUESSED_SOURCES) or \
                (not guessed and own == (guess or {}).get(k)):
            out[k] = said
        elif k == "identifiers":
            extra = {} if settled and not unchanged else {s: v for s, v in own.items()
                                                          if s != "uid" and s not in said}
            out[k] = {**said, **extra}
            if extra:
                unwritten[k] = out[k]
        elif guessed and k != "source":
            out[k] = own
        elif _blank(k, said) or guessed:
            out[k] = said if settled and not unchanged else own
            if out[k] is own:
                unwritten[k] = own
        else:
            out[k] = own if unchanged and (settled or k in _SHELF_FIRST) else said
    return out, unwritten


def _write_unwritten(rel_path, fields):
    """! @brief Write shelf values into the book file (or its sidecar) that it does not hold."""
    if not fields:
        return
    res = CTX["update_file"](rel_path, set=fields)
    if res.get("stored"):
        _log().info(f"books: wrote {', '.join(sorted(fields))} into {rel_path}")
    else:
        _log().warning(f"books: {rel_path}: {', '.join(sorted(fields))} only on the shelf: "
                       f"{res.get('file_error') or res.get('error') or 'write failed'}")


def _settle(rel_path, abs_path, prev):
    """! @brief Compare a row of an older version with its unchanged file once: fill the row's
    gaps, and write what only the row holds. The text is not read again."""
    fmt = prev["fmt"] or ""
    meta = bi.read_metadata(abs_path, fmt)
    fields, unwritten = _merge_row(prev, meta, True, bi.guessed_fields(abs_path))
    row = {k: json.dumps(v) if isinstance(v, (list, dict)) else v for k, v in fields.items()}
    row.update(rating=int(fields["rating"] or 0), sort_title=bi.sort_title(fields["title"]),
               meta_rev=0 if unwritten else bi.META_REV)
    _uf(rel_path, table="books", set=row, commit=False)
    _set_authors(rel_path, fields["authors"])
    _db().commit()
    own = _uncover(rel_path, abs_path, fmt)
    if own:
        _store_cover(rel_path, abs_path, own, file_changed=True)
    elif meta.get("cover_bytes") and (_note_file_cover(rel_path, fmt) or not prev["cover"]):
        _store_cover(rel_path, abs_path, meta["cover_bytes"], file_changed=False)
    _write_unwritten(rel_path, unwritten)


def _set_authors(rel_path, authors):
    _uf(rel_path, table="book_authors", remove=True, commit=False)
    for a in dict.fromkeys(a.strip() for a in authors if a and a.strip()):
        _uf(rel_path, table="book_authors", key={"author": a}, set={"author": a}, commit=False)

def _record_triage(rel_path, abs_path, verdict):
    """! @brief Park an undecidable file in the triage queue with enough context for a
    human to answer in one glance."""
    db = _db()
    row = db.execute("SELECT decision FROM book_triage WHERE rel_path=?",
                     (rel_path,)).fetchone()
    if row and row["decision"]:
        return          # already answered; don't nag
    preview = ""
    try:
        head = bi._read_head(abs_path, 2048)
        preview = bi._strip_tags(head.decode("utf-8", "replace"))[:400]
    except Exception:
        pass
    try:
        size = os.path.getsize(abs_path)
    except OSError:
        size = 0
    db.execute("""
        INSERT INTO book_triage(rel_path, ext, sniffed, reason, size, preview, created)
        VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(rel_path) DO UPDATE SET
            sniffed=excluded.sniffed, reason=excluded.reason,
            size=excluded.size, preview=excluded.preview
    """, (rel_path, os.path.splitext(rel_path)[1].lower(), verdict.fmt or "",
          verdict.reason, size, preview, time.time()))
    db.commit()

def _index_background(force=False):
    if book_state["indexing"]:
        return
    book_state["indexing"] = True
    book_state["status"] = "scanning"
    try:
        media = _media()
        found, triage = [], []
        for rel, ap, v in bi.walk_candidates(media):
            if v.status == "book":
                found.append((rel, ap, v))
            elif v.status == "triage":
                triage.append((rel, ap, v))
            # 'sidecar' / 'part' / 'skip' are silent by design - the whole point
            # is that a library full of .txt sidecars produces zero noise.

        # A file the user already said "yes, it's a book" about is promoted out
        # of triage on every rescan, so one decision sticks forever.
        db = _db()
        decided = {r["rel_path"]: r["decision"] for r in db.execute(
            "SELECT rel_path, decision FROM book_triage WHERE decision IS NOT NULL")}
        for rel, ap, v in list(triage):
            d = decided.get(rel)
            if d == "book":
                v.status = "book"
                v.fmt = v.fmt or bi.sniff(ap) or "text"
                found.append((rel, ap, v))
                triage.remove((rel, ap, v))
            elif d == "not_book":
                triage.remove((rel, ap, v))

        book_state["total"] = len(found)
        book_state["indexed"] = 0

        have = {rel for rel, _, _ in found}
        for (rp,) in db.execute("SELECT rel_path FROM books").fetchall():
            if rp not in have:
                _purge_book(rp)

        for rel, ap, v in found:
            try:
                _upsert_book(rel, ap, v, force=force)
            except Exception as e:
                _log().error(f"book index {rel}: {e}")
            book_state["indexed"] += 1

        for rel, ap, v in triage:
            try:
                _record_triage(rel, ap, v)
            except Exception as e:
                _log().error(f"book triage {rel}: {e}")
        # an unanswered question about a file that is gone or no longer in doubt (renamed
        # to its real extension, replaced) is dropped; answers are kept
        asked = {rel for rel, _, _ in triage}
        for (rp,) in db.execute("SELECT rel_path FROM book_triage WHERE decision IS NULL").fetchall():
            if rp not in asked:
                _uf(rp, table="book_triage", remove=True, commit=False)
        db.commit()

        # books shelved before covers were generated (or while it was off), and
        # covers drawn in an older style
        try:
            backfill_all()
        except Exception as e:
            _log().warning(f"books: cover backfill: {e}")

        reread_stale()
        book_state["status"] = "idle"
    except Exception as e:
        book_state["status"] = "error"
        book_state["last_error"] = str(e)
        _log().error(f"book index: {e}")
    finally:
        book_state["indexing"] = False

def reconcile():
    """! @brief Drop book rows whose file has vanished, then run an incremental scan.

    Called from manager's startup index pass so books stay in step with disk
    without the user pressing anything. Cheap on a warm library: the walk skips
    unchanged mtimes, so the real cost is one os.walk.
    """
    db = _db()
    gone = []
    for (rp,) in db.execute("SELECT rel_path FROM books").fetchall():
        ap = _abs(rp)
        if not ap or not os.path.exists(ap):
            gone.append(rp)
    for rp in gone:
        _purge_book(rp)
    db.execute("DELETE FROM book_pages WHERE rel_path NOT IN (SELECT rel_path FROM books)")
    db.commit()
    if gone:
        _log().info(f"book reconcile purged {len(gone)} deleted books")
    _index_background(force=False)
    return len(gone)

def index_one(rel_path: str) -> dict:
    """! @brief Index exactly ONE book. Called by manager.api_upload.

    The uploader must not trigger a whole-tree walk per file -- a 3000-book bulk
    upload would start 3000 scans. This classifies the single file (with real
    directory context, so an uploaded .html next to a mimetype is still
    correctly seen as a chapter) and upserts it synchronously, so the upload
    response means "it's in the library and openable".

    Returns the Verdict as a dict so the caller can report a rejection instead
    of claiming success on a file that was actually a sidecar.
    """
    ap = _abs(rel_path)
    if not ap or not os.path.exists(ap):
        return {"status": "skip", "reason": "file not found"}
    v = bi.classify(ap)
    if v.status == "book":
        _upsert_book(rel_path, ap, v, force=True)
        # Extract text now too. It is the difference between "uploaded" and
        # "readable", and doing it lazily means the first person to open the
        # book pays a multi-second stall with no explanation.
        try:
            if v.fmt == "pdf" or bi.reader_for(v.fmt or "", v.kind) == "flow":
                _extract_one(rel_path)
        except Exception as e:
            _log().warning(f"book extract after upload {rel_path}: {e}")
    elif v.status == "triage":
        _record_triage(rel_path, ap, v)
    return v.as_dict()

def reindex_folder(rel_path: str) -> int:
    """! @brief A calibre metadata.opf arrived (uploaded after its book, say): index the
    books in its folder again so its metadata fills their gaps.
    @return how many books were indexed."""
    ap = _abs(rel_path)
    if not ap:
        return 0
    d, n = os.path.dirname(ap), 0
    rel_dir = os.path.dirname(rel_path)
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if f.lower().endswith(".opf") or not bi.ext_candidate(f):
            continue
        if index_one(f"{rel_dir}/{f}" if rel_dir else f).get("status") == "book":
            n += 1
    return n

def rename_book(old_rel: str, new_rel: str) -> bool:
    """! @brief Repoint every book table, the cover and the kept conversion from old_rel to
    new_rel, so the text, the embeddings, the page analysis, the bookmarks and the reading
    position stay with the book. Rows a former book left at new_rel are dropped.
    @return False for a file that is not on the shelf."""
    db = _db()
    row = db.execute("SELECT cover FROM books WHERE rel_path=?", (old_rel,)).fetchone()
    if not row:
        return False
    if old_rel == new_rel:
        return True

    new_cover = ""
    if row["cover"]:
        new_cover = bi.cover_cache_name(new_rel)
        try:
            os.replace(os.path.join(_cache_dir(), row["cover"]),
                       os.path.join(_cache_dir(), new_cover))
        except OSError:
            new_cover = ""
    try:
        os.replace(_converted(old_rel), _converted(new_rel))
    except OSError:
        pass

    for t in BOOK_TABLES + ("book_triage",):
        _uf(new_rel, table=t, remove=True, commit=False)
        _uf(table=t, where=("rel_path=?", (old_rel,)), set={"rel_path": new_rel}, commit=False)
    _uf(new_rel, table="books", set={"cover": new_cover}, commit=False)
    db.commit()
    return True

def remove_book(rel_path: str) -> None:
    """! @brief Forget a file that was deleted: its book rows, cached files and triage answer."""
    _purge_book(rel_path)
    _uf(rel_path, table="book_triage", remove=True)


def sha_exists(sha: str) -> str | None:
    """! @brief rel_path of a book whose content hash matches, or None.

    Books aren't in the `files` table, so manager's image dedup query can never
    see them. Re-uploading the same epub from a second device is the single most
    common way a book library grows duplicates, so it is worth catching.

    Hashes are computed lazily and cached on the row: hashing 3000 books at
    index time would add minutes to a scan for a check most people never
    trigger, and hashing on demand amortises it across uploads.
    """
    db = _db()
    r = db.execute("SELECT rel_path FROM books WHERE sha256=?", (sha,)).fetchone()
    if r:
        return r["rel_path"]
    # Fill in any missing hashes, newest first, then re-check once.
    rows = db.execute("SELECT rel_path FROM books WHERE sha256 IS NULL OR sha256=''"
                      ).fetchall()
    if not rows:
        return None
    for rr in rows:
        ap = _abs(rr["rel_path"])
        if not ap or not os.path.exists(ap):
            continue
        h = _sha256_file(ap)
        _uf(rr["rel_path"], table="books", set={"sha256": h}, commit=False)
        if h == sha:
            db.commit()
            return rr["rel_path"]
    db.commit()
    return None

def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def delete_book(rel_path: str, remove_file: bool = True) -> bool:
    """! @brief Delete a book: its rows, its cover cache, and optionally the file, through
    the core's delete (so the trash bin gets it).
    @return False when the file could not be deleted; the book stays on the shelf then."""
    ap = _abs(rel_path)
    if remove_file and ap and os.path.exists(ap):
        try:
            CTX["delete_file"](rel_path)
        except OSError as e:
            _log().error(f"book delete {rel_path}: {e}")
        if os.path.exists(ap):
            return False
    _purge_book(rel_path)
    return True

def _purge_book(rel_path):
    """! @brief Drop a book's rows from every BOOK_TABLES table and its cached cover and
    conversion. A triage answer stays."""
    db = _db()
    row = db.execute("SELECT cover FROM books WHERE rel_path=?", (rel_path,)).fetchone()
    cached = [_converted(rel_path)]
    if row and row["cover"]:
        cached.append(os.path.join(_cache_dir(), row["cover"]))
    for p in cached:
        try:
            os.remove(p)
        except OSError:
            pass
    for t in BOOK_TABLES:
        _uf(rel_path, table=t, remove=True, commit=False)
    db.commit()

# ==============================================================================
# Text extraction
# ==============================================================================

def _extract_one(rel_path) -> str:
    """! @brief Read a book's text into book_sections: chapters, or pages of a PDF. New text
    makes its passages due for embedding again.
    @return the text status, or "missing"."""
    db = _db()
    row = db.execute("SELECT fmt, reader, page_count FROM books WHERE rel_path=?",
                     (rel_path,)).fetchone()
    ap = _abs(rel_path) if row else None
    if not ap or not os.path.exists(ap):
        return "missing"
    if row["reader"] == "paged" and row["fmt"] != "pdf":
        res = bi.ExtractResult("unsupported", error="paged format - pages render on demand")
    else:
        res = bi.extract_sections(ap, row["fmt"], keep=_converted(rel_path))
    old = [(r["idx"], r["html"]) for r in db.execute(
        "SELECT idx, html FROM book_sections WHERE rel_path=? ORDER BY idx", (rel_path,))]
    _uf(rel_path, table="book_sections", remove=True, commit=False)
    new = []
    upd = {"text_status": res.status, "text_error": res.error[:500], "text_rev": bi.TEXT_REV}
    if res.status == "ok":
        for i, sec in enumerate(res.sections):
            idx = sec.get("idx", i)
            new.append((idx, sec["html"]))
            _uf(rel_path, table="book_sections", key={"idx": idx}, commit=False,
                set={"title": sec.get("title", ""), "html": sec["html"], "chars": len(sec["html"])})
        upd["word_count"] = res.word_count
        if row["page_count"] is None:
            upd["page_count"] = max(1, res.word_count // 300)
    if new != old:
        upd["emb_status"] = "pending"
    _uf(rel_path, table="books", set=upd, commit=False)
    db.commit()
    return res.status


def _extract_rows(rels):
    """! @brief Read the text of these books one by one, counted in book_state."""
    if book_state["extracting"]:
        return
    book_state.update(extracting=True, status="extracting", ext_total=len(rels), ext_done=0)
    try:
        for rel in rels:
            try:
                _extract_one(rel)
            except Exception as e:
                _log().error(f"book extract {rel}: {e}")
            book_state["ext_done"] += 1
        book_state["status"] = "idle"
    finally:
        book_state["extracting"] = False


def _extract_background(force=False):
    """! @brief Read the text of every book that lacks it, or of all of them."""
    due = "" if force else " AND text_status IN ('pending','failed','needs_backend')"
    _extract_rows([r["rel_path"] for r in _db().execute(
        f"SELECT rel_path FROM books WHERE (reader='flow' OR fmt='pdf'){due}")])


def _fill_from_file(rel_path):
    """! @brief Fill the empty fields of a shelf row from what the book file says."""
    ap = _abs(rel_path)
    row = _db().execute("SELECT * FROM books WHERE rel_path=?", (rel_path,)).fetchone()
    if not row or not ap or not os.path.exists(ap):
        return
    meta = bi.read_metadata(ap, row["fmt"])
    have = _row_fields(row)
    upd = {k: meta[k] for k in ("publisher", "published", "language", "isbn", "description")
           if meta.get(k) and not have[k]}
    if meta.get("subjects") and not have["subjects"]:
        upd["subjects"] = json.dumps(meta["subjects"])
    if upd:
        _uf(rel_path, table="books", set=upd)


def reread_stale():
    """! @brief Read again what an older version stored incompletely (books.text_rev):
    Word documents, unpacked books, PDFs, conversions whose pictures were not kept, and the
    details of MOBI books."""
    db = _db()
    for r in db.execute("SELECT rel_path FROM books WHERE text_rev < ? AND fmt IN ('mobi', 'azw3')",
                        (bi.TEXT_REV,)).fetchall():
        try:
            _fill_from_file(r["rel_path"])
        except Exception as e:
            _log().warning(f"books: details of {r['rel_path']}: {e}")
    lost = ("(text_status='ok' AND fmt NOT IN ('epub', 'docx', 'opf-folder', 'pdf') AND EXISTS (SELECT 1 "
            "FROM book_sections s WHERE s.rel_path=books.rel_path AND instr(s.html, ?) > 0))")
    db.execute(f"UPDATE books SET text_rev=? WHERE text_rev < ? AND fmt IN ('mobi', 'azw3') AND NOT {lost}",
               (bi.TEXT_REV, bi.TEXT_REV, bi.EPUB_ASSET))
    db.commit()
    due, params = "fmt='pdf' OR (fmt IN ('docx', 'opf-folder') AND text_status='ok')", [bi.TEXT_REV]
    if bi.have_calibre():
        due += " OR " + lost
        params.append(bi.EPUB_ASSET)
    rels = [r["rel_path"] for r in db.execute(
        f"SELECT rel_path FROM books WHERE text_rev < ? AND ({due})", params)]
    if rels:
        _extract_rows(rels)

# ==============================================================================
# Comic pages - panel detection + OCR
# ==============================================================================

def _page_row(rel_path, n):
    return _db().execute("SELECT * FROM book_pages WHERE rel_path=? AND page=?",
                         (rel_path, n)).fetchone()

def _save_page(rel_path, n, res):
    _db().execute("""
        INSERT INTO book_pages(rel_path,page,w,h,panels,lines,text,
                               panel_src,engine,rtl,updated)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(rel_path,page) DO UPDATE SET
            w=excluded.w, h=excluded.h, panels=excluded.panels,
            lines=excluded.lines, text=excluded.text,
            panel_src=excluded.panel_src, engine=excluded.engine,
            rtl=excluded.rtl, updated=excluded.updated
    """, (rel_path, n, res.get("w", 0), res.get("h", 0),
          json.dumps(res.get("panels", [])), json.dumps(res.get("lines", [])),
          res.get("text", ""), res.get("panel_src", ""), res.get("engine", ""),
          1 if res.get("rtl") else 0, time.time()))
    _db().commit()

def _comic_background(rel_path, do_panels, do_ocr, force, rtl, per_panel):
    """! @brief Analyse every page of one comic.

    Runs page by page and commits each result as it lands. That matters more
    than it looks: these jobs take minutes to hours, and a crash or a restart at
    page 280 should cost one page, not the whole run. It also means the reader
    can show overlays for the pages already done while the rest is still going.
    """
    if book_state["comic"]:
        return
    _comic_cancel.clear()
    book_state.update(comic=True, last_error="", comic_done=0, comic_total=0,
                      comic_book=rel_path, status="comic",
                      comic_stage="panels+ocr" if (do_panels and do_ocr)
                      else ("panels" if do_panels else "ocr"))
    try:
        row = _db().execute("SELECT fmt, reader, page_count FROM books "
                            "WHERE rel_path=?", (rel_path,)).fetchone()
        if not row or row["reader"] != "paged":
            book_state["last_error"] = "Not a paged book."
            return
        ap = _abs(rel_path)
        if not ap or not os.path.exists(ap):
            book_state["last_error"] = "File missing."
            return

        fmt = row["fmt"]
        # List the archive once. Reopening it per page turns an O(n) job into
        # O(n^2) on formats where listing means scanning the container.
        names = None if fmt == "pdf" else bi.comic_page_names(ap, fmt)
        total = (row["page_count"] or 0) if fmt == "pdf" else len(names or [])
        if not total:
            book_state["last_error"] = (
                f"No pages readable from this {fmt} - rarfile / py7zr may be missing.")
            return
        book_state["comic_total"] = total

        panel_fn = CTX.get("panel_fn") if do_panels else None
        ocr_fn = _ocr_fn() if do_ocr else None
        if do_ocr and ocr_fn is None:
            book_state["last_error"] = "No OCR engine wired up."
            return

        for n in range(total):
            if _comic_cancel.is_set():
                book_state["last_error"] = f"Cancelled at page {n} of {total}."
                break
            try:
                prev = _page_row(rel_path, n)
                if prev and not force:
                    # Already have what's being asked for? Skip the page.
                    have_p = bool(json.loads(prev["panels"] or "[]"))
                    have_o = bool(prev["engine"])
                    if (not do_panels or have_p) and (not do_ocr or have_o):
                        book_state["comic_done"] = n + 1
                        continue
                cp = _cp()
                if cp is None:
                    book_state["comic_done"] = n + 1
                    continue
                bgr = cp["page_bgr"](ap, fmt, n, page_names=names)
                if bgr is None:
                    book_state["comic_done"] = n + 1
                    continue
                # An OCR-only re-run reuses panels found earlier rather than
                # paying for detection twice.
                known = None
                page_rtl = rtl
                if not do_panels and prev:
                    known = json.loads(prev["panels"] or "[]")
                    # Reading direction belongs to the panels, not to this run.
                    # Without this an OCR pass over a manga silently reorders it
                    # left-to-right, and the transcript comes out scrambled with
                    # nothing on screen to explain why.
                    page_rtl = bool(prev["rtl"])
                res = cp["analyze_page"](
                    bgr, panel_fn=panel_fn, ocr_fn=ocr_fn,
                    do_panels=do_panels, do_ocr=do_ocr,
                    rtl=page_rtl, per_panel=per_panel, known_panels=known)
                if not do_panels and prev:
                    # Preserve the stored panels; analyze_page echoed them back
                    # but didn't re-derive them.
                    res["panel_src"] = prev["panel_src"] or "cached"
                if not do_ocr and prev:
                    res["lines"] = json.loads(prev["lines"] or "[]")
                    res["text"] = prev["text"] or ""
                    res["engine"] = prev["engine"] or ""
                _save_page(rel_path, n, res)
                if do_ocr and not res["engine"]:
                    book_state["last_error"] = res.get("note") or "The OCR model gave no answer."
                    break
            except Exception as e:
                _log().error(f"comic page {rel_path}#{n}: {e}")
            book_state["comic_done"] = n + 1
        if do_ocr:
            _uf(rel_path, table="books", set={"emb_status": "pending"})
        book_state["status"] = "idle"
    except Exception as e:
        book_state["last_error"] = str(e)
        _log().error(f"comic job {rel_path}: {e}")
    finally:
        book_state.update(comic=False, comic_book="", comic_stage="")
        CTX.get("db_close", lambda: None)()

# ==============================================================================
# Embeddings
# ==============================================================================

def _due_for_embedding():
    """! @brief (sql, params) matching books without a valid embedding: not marked embedded,
    or marked without a vector of the picked model for every stored passage. The model
    counts only once its vector space is known (it has been loaded before)."""
    tag = (CTX.get("embed_space") or (lambda: ""))()
    of = "SELECT 1 FROM book_chunks c WHERE c.rel_path=books.rel_path AND c.emb IS "
    have = of + "NOT NULL" + (" AND c.emb_sig=?" if tag else "")
    return (f"(COALESCE(emb_status, '')!='ok' OR NOT EXISTS ({have}) OR EXISTS ({of}NULL))",
            [bi.emb_sig(tag)] if tag else [])


def _embed_background(force=False):
    """! @brief Embed every book that has no valid embedding, or all of them."""
    if book_state["embedding"]:
        return
    if not CTX["embed_enabled"]():
        book_state["last_error"] = ("No text embedding model picked - set one "
                                    "in Settings to enable passage search.")
        return
    book_state["embedding"] = True
    book_state["status"] = "embedding"
    try:
        sig = bi.emb_sig(CTX["embed_tag"]())
        due, params = ("1", []) if force else _due_for_embedding()
        rows = _db().execute(f"SELECT rel_path FROM books WHERE {due}", params).fetchall()
        book_state["emb_total"] = len(rows)
        book_state["emb_done"] = 0
        for r in rows:
            rp = r["rel_path"]
            try:
                _embed_one(rp, sig)
            except Exception as e:
                book_state["last_error"] = f"{rp}: {e}"
                _log().error(f"book embed {rp}: {e}")
            book_state["emb_done"] += 1
        book_state["status"] = "idle"
    finally:
        book_state["embedding"] = False

# -- the background sweep (Settings -> Models -> Text embedding -> "Run in background") --
def sweep_pending(db, n, after=""):
    """! @brief Up to n shelved books without a valid embedding, after `after`."""
    due, params = _due_for_embedding()
    return [r["rel_path"] for r in _db().execute(
        f"SELECT rel_path FROM books WHERE {due} AND rel_path > ? ORDER BY rel_path LIMIT ?",
        (*params, after or "", n)).fetchall()]


def sweep_run(rel_path, abs_path, handle):
    """! @brief Embed one book's passages (the picked text model, as the Embed button does)."""
    if not CTX["embed_enabled"]():
        raise RuntimeError("no text embedding model picked")
    _embed_one(rel_path, bi.emb_sig(CTX["embed_tag"]()))


def sweep_progress(db):
    """! @brief Books with a valid embedding, of all books."""
    due, params = _due_for_embedding()
    r = _db().execute(f"SELECT COUNT(*) AS total, SUM(CASE WHEN {due} THEN 1 ELSE 0 END) AS due "
                      "FROM books", params).fetchone()
    return {"done": (r["total"] or 0) - (r["due"] or 0), "total": r["total"] or 0}


def _passages(rel_path):
    """! @brief What of a book is embedded: passages of its text, else of the text read from
    its pages (OCR), else one passage with its details. Never empty.
    @return [{"section", "offset", "text"}]; for a paged book the section is the page."""
    db = _db()
    row = db.execute("SELECT * FROM books WHERE rel_path=?", (rel_path,)).fetchone()
    if not row:
        raise RuntimeError("not on the shelf")
    texts = [dict(r) for r in db.execute(
        "SELECT idx, html FROM book_sections WHERE rel_path=? ORDER BY idx", (rel_path,))]
    if not any(bi._strip_tags(t["html"]) for t in texts):
        texts = [{"idx": r["page"], "html": html.escape(r["text"])} for r in db.execute(
            "SELECT page, text FROM book_pages WHERE rel_path=? AND text!='' ORDER BY page", (rel_path,))]
    chunks = bi.chunk_sections(texts)
    if chunks:
        return chunks
    f = _row_fields(row)
    about = [f["title"] or os.path.splitext(os.path.basename(rel_path))[0], ", ".join(f["authors"]),
             f["series"], ", ".join(f["subjects"]), bi._strip_tags(f["description"])]
    short = " ".join(bi._strip_tags(t["html"]) for t in texts)
    text = ". ".join(x for x in about + [short] if x)
    return [{"section": texts[0]["idx"] if texts else 0, "offset": 0, "text": text[:bi.CHUNK_CHARS]}]


def _embed_one(rel_path, sig):
    """! @brief Embed one book's passages. It counts as embedded only with at least one
    usable vector stored; the old vectors stay until then.
    @throws RuntimeError when the model gives none."""
    row = _db().execute("SELECT text_status FROM books WHERE rel_path=?", (rel_path,)).fetchone()
    if row and row["text_status"] == "pending":
        _extract_one(rel_path)
    embed, rows, skipped = CTX["embed_text"], [], 0
    try:
        for c in _passages(rel_path):
            vec = embed(c["text"])
            vec = None if vec is None else np.asarray(vec, np.float32).ravel()
            if vec is None or not vec.size or not np.isfinite(vec).all() or not vec.any():
                skipped += 1
                continue
            rows.append({"section": c["section"], "offset": c["offset"], "text": c["text"],
                         "emb": bi.pack_emb(vec), "emb_sig": sig})
        if not rows:
            raise RuntimeError("the text embedding model gave no vector")
    except Exception:
        _uf(rel_path, table="books", set={"emb_status": "failed"})
        raise
    if skipped:
        _log().warning(f"book embed {rel_path}: {skipped} passage(s) got no vector")
    _uf(rel_path, table="book_chunks", remove=True, commit=False)
    for i, r in enumerate(rows):
        _uf(rel_path, table="book_chunks", key={"idx": i}, set=r, commit=False)
    _uf(rel_path, table="books", set={"emb_status": "ok"}, commit=False)
    _db().commit()

# ==============================================================================
# Row shaping
# ==============================================================================

def _row_dict(r):
    return {
        "rel_path": r["rel_path"], "fmt": r["fmt"], "kind": r["kind"],
        "reader": r["reader"], "title": r["title"],
        "authors": json.loads(r["authors"] or "[]"),
        "series": r["series"], "series_index": r["series_index"],
        "publisher": r["publisher"], "published": r["published"],
        "language": r["language"], "isbn": r["isbn"],
        "identifiers": json.loads(r["identifiers"] or "{}"),
        "description": r["description"],
        "subjects": json.loads(r["subjects"] or "[]"),
        "rating": r["rating"], "page_count": r["page_count"],
        "word_count": r["word_count"], "size": r["size"],
        "has_cover": bool(r["cover"]), "cover_rev": int(r["indexed"] or 0),
        "text_status": r["text_status"], "text_error": r["text_error"],
        "source": r["source"],
    }

# ==============================================================================
# register()
# ==============================================================================

# -- gallery search providers (core search loop calls these per query) ---------
def db():
    return CTX["db"]()

def folder_scope_clause(column, folder):
    return CTX["folder_scope_clause"](column, folder)

def table_exists(conn, name):
    return CTX["table_exists"](conn, name)

def _norm_date_literal(text, end=False):
    return CTX["norm_date_literal"](text, end)


def structured_book_date(structured: list | None):
    """! @brief Translate structured search tokens for the books/comics tables.

    Returns (clause, params):
      ("", [])          no structured tokens, or none that apply - no filter.
      (sql, params)     a `published`-column date filter to AND in.
      (None, [])        an image-only token is present (person:/width:/is:...);
                        the caller should exclude books/comics entirely.

    date:/datetime:/dateoriginal:/... all collapse to the single `published`
    column here (books have no separate actual/original/digitized buckets), so
    any date token narrows by publication date. Multiple date tokens AND together.
    """
    if not structured:
        return "", []
    ors, params = [], []
    for tok in structured:
        kind = tok[0]
        if kind == "date":
            _, _token, op, literal = tok
            clause, cp = _published_clause(op, literal)
            if clause:
                ors.append(clause)
                params += cp
            else:
                # An unparseable date literal shouldn't silently pass every book.
                return None, []
        else:
            # dim/person/is - nothing a book row can satisfy.
            return None, []
    if not ors:
        return "", []
    return "(" + " AND ".join(ors) + ")", params

def _published_clause(op: str | None, literal: str):
    """! @brief A WHERE fragment matching the books.published text column against a date
    literal/range, reusing the image date normaliser. STRICT: empty/NULL
    published never matches. Mirrors _date_clause but for one text column."""
    col = "published"
    guard = f"{col} IS NOT NULL AND {col}!=''"
    if '..' in literal:
        lo_raw, hi_raw = literal.split('..', 1)
        lo = _norm_date_literal(lo_raw, end=False)
        hi = _norm_date_literal(hi_raw, end=True)
        if not lo or not hi:
            return "", []
        return f"({guard} AND substr({col},1,10) BETWEEN ? AND ?)", [lo, hi]
    if op in ("<", "<="):
        bound = _norm_date_literal(literal, end=(op == "<="))
        cmp = "<" if op == "<" else "<="
    elif op in (">", ">="):
        bound = _norm_date_literal(literal, end=(op == ">"))
        cmp = ">" if op == ">" else ">="
    else:
        lo = _norm_date_literal(literal, end=False)
        hi = _norm_date_literal(literal, end=True)
        if not lo or not hi:
            return "", []
        return f"({guard} AND substr({col},1,10) BETWEEN ? AND ?)", [lo, hi]
    if not bound:
        return "", []
    return f"({guard} AND substr({col},1,10) {cmp} ?)", [bound]

def _gallery_sort(path: str, **values) -> dict:
    """! @brief An entry's values for the gallery's sort keys (path and filename from its
    path); keys left out sort like a file without the value."""
    out = {"path": path, "filename": path.rsplit("/", 1)[-1].lower()}
    out.update({k: v for k, v in values.items() if v is not None})
    return out


def query_comics(text: str, folder: str, structured: list | None = None) -> list:
    """!
    @brief Comic cover entries matching the folder scope and free-text search.
    @return List of comic dicts (kind='comic') with cover dimensions resolved.
    """
    if structured:
        return []
    clauses, p = folder_scope_clause("folder", folder)
    if text:
        like = f"%{text}%"
        clauses.append("(folder LIKE ? OR title LIKE ? OR characters LIKE ?)")
        p += [like, like, like]
    where_sql, p = _where(clauses, p, "folder")
    rows = db().execute(
        f"SELECT folder,cover,title,page_order FROM comics{where_sql} ORDER BY folder", p
    ).fetchall()
    out = []
    for r in rows:
        cover = r["cover"] or ""
        cover_rel = (r["folder"] + "/" + cover) if cover else ""
        cw = ch = 0
        if cover_rel:
            fr = db().execute("SELECT width,height FROM files WHERE rel_path=?",
                               (cover_rel,)).fetchone()
            if fr:
                cw, ch = fr["width"] or 0, fr["height"] or 0
        out.append({
            "kind": "comic",
            "folder": r["folder"],
            "cover": cover_rel,
            "title": r["title"] or r["folder"].split('/')[-1],
            "page_count": len(json.loads(r["page_order"] or "[]")),
            "sort": _gallery_sort(r["folder"]),
            "width": cw, "height": ch,
        })
    return out

def query_books(text: str, folder: str, structured: list | None = None) -> list:
    """!
    @brief Book entries matching the folder scope and free-text search.
    @return List of book dicts (kind='book'); [] if the books table is absent.
    @note Books live in their own table (not `files`); the gallery interleaves
          them with the files by path, or by the `sort` values given here for the
          gallery's sort keys.
    """
    if not table_exists(db(), "books"):
        return []
    # A structured token that books can't evaluate means the user is filtering on
    # an image-only property; a book cannot match it, so drop books entirely
    # rather than leave them all on screen (the original bug).
    dclause, dparams = structured_book_date(structured)
    if dclause is None:
        return []
    clauses, p = folder_scope_clause("rel_path", folder)
    if dclause:
        clauses.append(dclause)
        p += dparams
    if text:
        like = f"%{text}%"
        # a book's tags are the tagging module's: the text as a tag, when it is on
        tsql, tp = _tag_clause(text, partial=True)
        clauses.append("(title LIKE ? OR authors LIKE ? OR series LIKE ? OR subjects LIKE ?"
                       + (" OR " + tsql if tsql else "") + ")")
        p += [like] * 4 + tp
    where_sql, p = _where(clauses, p)
    rows = db().execute(
        f"SELECT rel_path,title,authors,kind,fmt,page_count,cover,rating,mtime,published,indexed "
        f"FROM books{where_sql} ORDER BY sort_title COLLATE NOCASE", p).fetchall()
    out = []
    for r in rows:
        out.append({
            "kind": "book",
            "filename": r["rel_path"],
            "rel_path": r["rel_path"],
            "title": r["title"] or r["rel_path"].split('/')[-1],
            "authors": json.loads(r["authors"] or "[]"),
            "book_kind": r["kind"],
            "fmt": r["fmt"],
            "page_count": r["page_count"] or 0,
            "has_cover": bool(r["cover"]),
            # the gallery's tile image (the grid knows nothing of this module's routes)
            "cover_url": f"/api/books/cover/{quote(r['rel_path'])}?v={int(r['indexed'] or 0)}" if r["cover"] else "",
            "sort": _gallery_sort(r["rel_path"], mtime=r["mtime"], date=r["published"] or None),
            # Book covers are 2:3-ish; comics vary. The grid needs *an* aspect
            # ratio up front or every tile reflows once its image loads.
            "width": 2, "height": 3,
        })
    return out



## @property _META_KEYS
# The book fields an edit may set (tags are the tagging module's, keywords its contract's).
_META_KEYS = ("title", "series", "publisher", "published", "language", "isbn",
              "description", "source", "series_index", "rating", "subjects",
              "identifiers", "authors")


def _row_fields(r):
    """! @brief The books row as writer fields (JSON columns decoded)."""
    def j(v, default):
        try:
            return json.loads(v) if v else default
        except (TypeError, ValueError):
            return default
    return {"title": r["title"] or "", "authors": j(r["authors"], []), "series": r["series"] or "",
            "series_index": r["series_index"], "publisher": r["publisher"] or "",
            "published": r["published"] or "", "language": r["language"] or "",
            "isbn": r["isbn"] or "", "identifiers": j(r["identifiers"], {}),
            "description": r["description"] or "", "subjects": j(r["subjects"], []),
            "source": r["source"] or "", "rating": r["rating"] or 0}


def book_fields(rp):
    """! @brief The book_metadata field source: a shelved book's format and editable
    field set (the books row), so an edit writes the whole set into the file and values
    that only ever lived in the DB reach it. None for a file not on the shelf."""
    r = _db().execute("SELECT * FROM books WHERE rel_path=?", (rp,)).fetchone()
    if not r:
        return None
    return {"fmt": r["fmt"], "fields": _row_fields(r)}


def mirror_written(rp, abs_path, fields, out):
    """! @brief book_metadata's on_written hook: the fields just written into the book
    file (or the sidecar) go into its books row too. A file not on the shelf is left
    alone (the next index puts it there)."""
    db = _db()
    if not db.execute("SELECT 1 FROM books WHERE rel_path=?", (rp,)).fetchone():
        return
    row = {k: (fields[k] or "") for k in ("title", "series", "publisher", "published", "language",
                                         "isbn", "description", "source")}
    row.update(sort_title=bi.sort_title(fields["title"] or ""), series_index=fields["series_index"],
               rating=int(fields["rating"] or 0), authors=json.dumps(fields["authors"]),
               subjects=json.dumps(fields["subjects"]),
               identifiers=json.dumps(fields["identifiers"]))
    if (out or {}).get("target"):
        row["meta_rev"] = bi.META_REV if out.get("stored") else 0
    if (out or {}).get("target") == "file":
        # The file changed under us: record its new stamp so the next scan
        # doesn't re-index (and re-extract text for) a book we just wrote.
        try:
            st = os.stat(abs_path)
            row.update(mtime=st.st_mtime, size=st.st_size)
        except OSError:
            pass
    _uf(rp, table="books", set=row, commit=False)
    _set_authors(rp, fields["authors"])
    db.commit()


def update_meta(rp: str, d: dict) -> bool:
    """! @brief Service entry (books.update_meta): the same core write path."""
    return CTX["update_file"](rp, set={k: v for k, v in d.items() if k in _META_KEYS}).get("success", False)


# ==============================================================================
# Book content for other modules (the `books` service)
# ==============================================================================
# The books module reads books; it does not know what reads them. A module that
# offers tools for the open book (the vlm module's AI tag / describe buttons in
# the book_tag_tools / book_description_tools areas) asks for a book's content
# here and answers the button with tags (written through the tagging module) / a
# description for the book editor.

def book_content(rp: str, max_chars: int = 14000) -> dict | None:
    """! @brief What a tool is shown of a book, or None when it is unknown or hidden.
    @return {"rel_path", "title", "authors", "series", "fmt", "reader",
             "subjects", "description", "text", "image"} - text: the opening plus a
             spread of passages (at most max_chars); image: the first page as a BGR
             array for a paged book (comic, scan; None otherwise); text of a paged
             book is its stored OCR transcript, if any.
    """
    check = CTX.get("check_path")
    if check and not check(rp, write=False):
        return None
    db = _db()
    r = db.execute("SELECT * FROM books WHERE rel_path=?", (rp,)).fetchone()
    if not r:
        return None
    f = _row_fields(r)
    out = {"rel_path": rp, "title": f["title"], "authors": f["authors"], "series": f["series"],
           "fmt": r["fmt"], "reader": r["reader"], "subjects": f["subjects"],
           "description": f["description"], "text": "", "image": None}
    secs = db.execute("SELECT html FROM book_sections WHERE rel_path=? ORDER BY idx",
                      (rp,)).fetchall()
    if secs:
        texts = [bi._strip_tags(x["html"]) for x in secs]
        head = max(1, max_chars * 3 // 7)
        text = texts[0][:head]
        step = max(1, len(texts) // 4)
        for t in texts[step::step][:3]:
            text += "\n\n[...]\n\n" + t[:max(1, (max_chars - head) // 3)]
        out["text"] = text[:max_chars]
    if r["reader"] == "paged":
        if not out["text"].strip():
            lines = [x["text"] for x in db.execute(
                "SELECT text FROM book_pages WHERE rel_path=? AND text<>'' ORDER BY page LIMIT 40",
                (rp,)).fetchall()]
            out["text"] = "\n".join(lines)[:max_chars]
        out["image"] = _first_page_bgr(rp, r["fmt"])
    return out


def _first_page_bgr(rp: str, fmt: str):
    """! @brief The first page of a paged book as a BGR image, or None."""
    ap = _abs(rp)
    if not ap or not os.path.exists(ap):
        return None
    if fmt == "pdf":
        data = bi.render_pdf_page(ap, 0, dpi=110)
    else:
        names = bi.cached_page_names(ap, fmt)
        data = bi.cached_comic_page(ap, fmt, names[0]) if names else None
    return bi.decode_image(data)


def tag_vocabulary(limit: int = 80) -> list[str]:
    """! @brief The (confirmed) tags already in use on the shelf, most used first, as the
    tagging module's canonical texts; [] while tagging is off."""
    tg = _tg()
    if tg is None:
        return []
    w, wp = _where([], [])     # the access policies: only shelves the requester sees
    rels = [r[0] for r in _db().execute(f"SELECT rel_path FROM books{w}", wp).fetchall()]
    used = [c for c in tg.counts(rels) if c["files"] > c["suggested"]]
    used.sort(key=lambda c: -(c["files"] - c["suggested"]))
    return [c["tag"] for c in used[:int(limit)]]


## @brief Columns a shelf search looks in (the file name too: a comic's title is often
# its ComicInfo issue title, not the series on the file).
_TEXT_COLS = ("title", "authors", "series", "description", "subjects", "rel_path")


def _text_match(q: str):
    """! @brief (clauses, params): every word of q appears in one of _TEXT_COLS or is one
    of the book's tags (tagging module)."""
    clauses, params = [], []
    for word in (q or "").split()[:8]:
        like = "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        tsql, tp = _tag_clause(word, partial=True)
        clauses.append("(" + " OR ".join([f"{c} LIKE ? ESCAPE '\\'" for c in _TEXT_COLS]
                                         + ([tsql] if tsql else [])) + ")")
        params += [like] * len(_TEXT_COLS) + tp
    return clauses, params


def _title_matches(q: str, limit: int = 24) -> list:
    """! @brief Shelf rows matching q by title / author / series / tag / file name."""
    tc, tp = _text_match(q)
    if not tc:
        return []
    w, wp = _where(tc, tp)
    rows = _db().execute(f"SELECT * FROM books{w} ORDER BY sort_title COLLATE NOCASE LIMIT ?",
                         (*wp, limit)).fetchall()
    return [_row_dict(r) for r in rows]


## @brief The page and policy of the reader's frame: no scripts, pictures from the book only.
FRAME_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Book</title>
<link rel="stylesheet" href="/modules/books/static/reader_frame.css"></head>
<body><div id="reader_content"></div></body></html>"""
FRAME_CSP = ("default-src 'none'; img-src 'self' data:; style-src 'self'; base-uri 'none'; "
             "form-action 'none'; frame-ancestors 'self'; "
             "sandbox allow-same-origin allow-popups allow-popups-to-escape-sandbox")


def register(host, ctx: dict):
    # Every books endpoint sits behind tab.books: read = browse/read/annotate
    # your own progress, write = anything that changes the shelf or runs a job.
    CTX.clear()
    CTX.update(ctx)

    def tr(key, **params):
        """! @brief This module's text `key` ("books.<key>" in locales/) in the request's
        language."""
        return host.core.t("books." + key, None, **params)

    try:
        bi.ensure_tables(ctx["db"]())
    except Exception as e:
        ctx["logger"].error(f"book ensure_tables: {e}")

    @host.app.before_request
    def _books_access():
        """! @brief A book the access policies hide (another account's users/<name>/ tree)
        is "not found" on every per-book route: its rel_path in the URL, the query or the
        JSON body; changing the book needs write access."""
        if not request.path.startswith("/api/books/"):
            return None
        rel = (request.view_args or {}).get("rel_path") or request.args.get("rel_path")
        if not rel and request.is_json:
            rel = (request.get_json(silent=True) or {}).get("rel_path")
        # your own reading progress, bookmarks and a search change nothing in the book
        write = request.method not in ("GET", "HEAD") and request.path not in _READER_POSTS
        if rel and not CTX["check_path"](rel, write=write):
            return jsonify({"success": False, "error": "not found"}), 404
        return None

    # -- status / workers -----------------------------------------------------
    @host.route("/api/books/status", feature="tab.books")
    def books_status():
        db = _db()
        w, wp = _where([], [])
        c = db.execute(
            "SELECT COUNT(*) tot, "
            "SUM(CASE WHEN kind='comic' THEN 1 ELSE 0 END) comics, "
            "SUM(CASE WHEN text_status='ok' THEN 1 ELSE 0 END) extracted, "
            "SUM(CASE WHEN text_status='needs_backend' THEN 1 ELSE 0 END) blocked "
            f"FROM books{w}", wp).fetchone()
        due, dp = _due_for_embedding()
        w, wp = _where([f"NOT {due}"], dp)
        embedded = db.execute(f"SELECT COUNT(*) n FROM books{w}", wp).fetchone()["n"]
        w, wp = _where([], [])
        authors = db.execute(
            f"SELECT COUNT(DISTINCT author) n FROM book_authors{w}", wp).fetchone()["n"]
        w, wp = _where(["series!=''"], [])
        series = db.execute(
            f"SELECT COUNT(DISTINCT series) n FROM books{w}", wp).fetchone()["n"]
        w, wp = _where(["decision IS NULL"], [])
        pending_triage = db.execute(
            f"SELECT COUNT(*) n FROM book_triage{w}", wp).fetchone()["n"]
        return jsonify({
            "success": True, "state": book_state,
            "books": c["tot"] or 0, "comics": c["comics"] or 0,
            "extracted": c["extracted"] or 0, "blocked": c["blocked"] or 0,
            "embedded": embedded,
            "authors": authors, "series": series, "triage": pending_triage,
            "calibre": bi.have_calibre(),
            "search_ready": bool((ctx.get("embed_available") or ctx["embed_enabled"])()),
        })

    @host.route("/api/books/reindex", methods=["POST"], feature="tab.books", level="write")
    def books_reindex():
        force = bool((request.json or {}).get("force"))
        threading.Thread(target=_index_background, args=(force,), daemon=True).start()
        return jsonify({"success": True})

    @host.route("/api/books/extract", methods=["POST"], feature="tab.books", level="write")
    def books_extract():
        d = request.json or {}
        if d.get("rel_path"):
            return jsonify({"success": True, "status": _extract_one(d["rel_path"])})
        threading.Thread(target=_extract_background, args=(bool(d.get("force")),),
                         daemon=True).start()
        return jsonify({"success": True})

    @host.route("/api/books/embed", methods=["POST"], feature="tab.books", level="write")
    def books_embed():
        force = bool((request.json or {}).get("force"))
        if not ctx["embed_enabled"]():
            return jsonify({"success": False,
                            "error": tr("msg.pick_embed_model")})
        threading.Thread(target=_embed_background, args=(force,), daemon=True).start()
        return jsonify({"success": True})

    # -- browsing -------------------------------------------------------------
    @host.route("/api/books/list", feature="tab.books")
    def books_list():
        a = request.args
        clauses, params = [], []
        if a.get("author"):
            clauses.append("rel_path IN (SELECT rel_path FROM book_authors WHERE author=?)")
            params.append(a["author"])
        if a.get("series"):
            clauses.append("series=?")
            params.append(a["series"])
        if a.get("kind"):
            clauses.append("kind=?")
            params.append(a["kind"])
        if a.get("fmt"):
            clauses.append("fmt=?")
            params.append(a["fmt"])
        if a.get("folder"):
            clauses.append("rel_path LIKE ?")
            params.append(a["folder"].rstrip("/") + "/%")
        tc, tp = _text_match(a.get("q") or "")
        clauses += tc
        params += tp
        where, params = _where(clauses, params)

        sort = {"title": "sort_title COLLATE NOCASE",
                "added": "added DESC",
                "series": "series COLLATE NOCASE, series_index, sort_title",
                "author": "sort_title COLLATE NOCASE",
                "size": "size DESC"}.get(a.get("sort", "title"),
                                         "sort_title COLLATE NOCASE")
        page = max(0, int(a.get("page", 0)))
        per = min(500, int(a.get("per", 120)))
        db = _db()
        total = db.execute(f"SELECT COUNT(*) FROM books{where}", params).fetchone()[0]
        rows = db.execute(
            f"SELECT * FROM books{where} ORDER BY {sort} LIMIT ? OFFSET ?",
            (*params, per, page * per)).fetchall()
        return jsonify({"success": True, "total": total, "page": page,
                        "page_size": per, "books": [_row_dict(r) for r in rows]})

    @host.route("/api/books/authors", feature="tab.books")
    def books_authors():
        w, wp = _where([], [], "ba.rel_path")
        rows = _db().execute(f"""
            SELECT ba.author AS name, COUNT(*) AS books
            FROM book_authors ba{w} GROUP BY ba.author
            ORDER BY ba.author COLLATE NOCASE""", wp).fetchall()
        return jsonify({"success": True, "authors": [dict(r) for r in rows]})

    @host.route("/api/books/series", feature="tab.books")
    def books_series():
        w, wp = _where(["series!=''"], [])
        rows = _db().execute(f"""
            SELECT series AS name, COUNT(*) AS books, MIN(published) AS started
            FROM books{w} GROUP BY series
            ORDER BY series COLLATE NOCASE""", wp).fetchall()
        return jsonify({"success": True, "series": [dict(r) for r in rows]})

    @host.route("/api/books/detail", feature="tab.books")
    def books_detail():
        rp = request.args.get("rel_path", "")
        r = _db().execute("SELECT * FROM books WHERE rel_path=?", (rp,)).fetchone()
        if not r:
            return jsonify({"success": False, "error": "not found"}), 404
        d = _row_dict(r)
        prog = _db().execute(
            "SELECT locator, percent, updated FROM book_progress WHERE rel_path=? AND user=?",
            (rp, _user())).fetchone()
        d["progress"] = dict(prog) if prog else {"locator": "", "percent": 0, "updated": 0}
        d["sections"] = _db().execute(
            "SELECT COUNT(*) n FROM book_sections WHERE rel_path=?", (rp,)
        ).fetchone()["n"]
        return jsonify({"success": True, "book": d})

    @host.route("/api/books/embedded", feature="tab.books")
    def books_embedded():
        """! @brief Raw metadata carried by the file itself, grouped, for the format tab.
        [] for plain text/HTML (DB only)."""
        rp = request.args.get("rel_path", "")
        r = _db().execute("SELECT fmt FROM books WHERE rel_path=?", (rp,)).fetchone()
        if not r:
            return jsonify({"success": False, "error": "not found"}), 404
        fields = bi.embedded_metadata(_abs(rp), r["fmt"])
        groups, order = {}, []
        for f in fields:
            if f["group"] not in groups:
                groups[f["group"]] = []; order.append(f["group"])
            groups[f["group"]].append({"key": f["key"], "value": f["value"]})
        return jsonify({"success": True, "fmt": r["fmt"],
                        "label": {"opf-folder": "OPF", "palmdoc": "MOBI", "cbz": "ComicInfo"}.get(
                            r["fmt"], r["fmt"].upper()),
                        "groups": [{"label": g, "fields": groups[g]} for g in order]})

    @host.route("/api/books/meta", methods=["POST"], feature="tab.books", level="write")
    def books_meta():
        d = request.json or {}
        fields = {k: v for k, v in d.items() if k in _META_KEYS}
        if not CTX["update_file"](d.get("rel_path", ""), set=fields).get("success"):
            return jsonify({"success": False, "error": "not found"}), 404
        return jsonify({"success": True})

    # -- assets ---------------------------------------------------------------
    @host.route("/api/books/cover/<path:rel_path>", feature="tab.books")
    def books_cover(rel_path):
        r = _db().execute("SELECT cover FROM books WHERE rel_path=?",
                          (rel_path,)).fetchone()
        if not r or not r["cover"]:
            return jsonify({"success": False, "error": "no cover"}), 404
        p = os.path.abspath(os.path.join(_cache_dir(), r["cover"]))
        if not os.path.exists(p):
            return jsonify({"success": False, "error": "no cover"}), 404
        return send_file(p, mimetype="image/jpeg", conditional=True)

    @host.route("/api/books/toc/<path:rel_path>", feature="tab.books")
    def books_toc(rel_path):
        """! @brief The chapters of a flow book; for a PDF, the pages its outline names."""
        rows = _db().execute(
            "SELECT s.idx, s.title, s.chars FROM book_sections s LEFT JOIN books b ON b.rel_path=s.rel_path "
            "WHERE s.rel_path=? AND (COALESCE(b.fmt, '')!='pdf' OR s.title!='') ORDER BY s.idx",
            (rel_path,)).fetchall()
        return jsonify({"success": True, "toc": [dict(r) for r in rows]})

    @host.route("/api/books/section/<path:rel_path>", feature="tab.books")
    def books_section(rel_path):
        """! @brief One section of a flow book. Its HTML is sanitized again on the way out:
        a stored section may predate the current rules."""
        idx = int(request.args.get("idx", 0))
        r = _db().execute(
            "SELECT idx, title, html FROM book_sections WHERE rel_path=? AND idx=?",
            (rel_path, idx)).fetchone()
        if not r:
            # Lazy first-read extraction: opening a book the batch job hasn't
            # reached yet should just work, not show an empty reader.
            status = _extract_one(rel_path)
            if status != "ok":
                row = _db().execute("SELECT text_status, text_error FROM books "
                                    "WHERE rel_path=?", (rel_path,)).fetchone()
                return jsonify({"success": False, "status": status,
                                "error": (row["text_error"] if row else "")}), 404
            r = _db().execute(
                "SELECT idx, title, html FROM book_sections WHERE rel_path=? AND idx=?",
                (rel_path, idx)).fetchone()
            if not r:
                return jsonify({"success": False, "error": "no such section"}), 404
        total = _db().execute("SELECT COUNT(*) n FROM book_sections WHERE rel_path=?",
                              (rel_path,)).fetchone()["n"]
        markup = bi.sanitize_html(r["html"] or "").replace(
            bi.EPUB_ASSET, f"/api/books/asset/{quote(rel_path, safe='/')}?name=")
        return jsonify({"success": True, "idx": r["idx"], "title": r["title"],
                        "html": markup, "total": total})

    @host.route("/api/books/frame", feature="tab.books")
    def books_frame():
        """! @brief The empty page the reader's sandboxed iframe loads; reader.js fills it."""
        resp = Response(FRAME_HTML, mimetype="text/html")
        resp.headers["Content-Security-Policy"] = FRAME_CSP
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @host.route("/api/books/asset/<path:rel_path>", feature="tab.books")
    def books_asset(rel_path):
        """! @brief A picture of a book's text pages: from the EPUB or Word file, the folder of
        an unpacked book, or the EPUB that Calibre made of another format."""
        name = request.args.get("name", "")
        row = _db().execute("SELECT fmt FROM books WHERE rel_path=?", (rel_path,)).fetchone()
        ap = _abs(rel_path)
        if not row or not ap or not os.path.exists(ap):
            return jsonify({"success": False, "error": "not found"}), 404
        if not bi._is_page_image(name):
            return jsonify({"success": False, "error": "not an image"}), 400
        if row["fmt"] == "opf-folder":
            fp = bi.folder_asset(ap, name)
            fp = _abs(os.path.relpath(fp, os.path.abspath(_media()))) if fp else None
            data = None
            if fp and os.path.isfile(fp):
                with open(fp, "rb") as f:
                    data = f.read()
        else:
            src = ap if row["fmt"] in ("epub", "docx") else _converted(rel_path)
            data = bi.comic_page_bytes(src, "epub", name)
        if data is None:
            return jsonify({"success": False, "error": "not found"}), 404
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        resp = Response(data, mimetype=mime)
        resp.headers["Cache-Control"] = "private, max-age=86400"
        return common.guard_inline(resp)

    @host.route("/api/books/text/<path:rel_path>", feature="tab.books")
    def books_page_text(rel_path):
        """! @brief The text of one PDF page and where it stands on the page.
        @param n  the page, from 0."""
        row = _db().execute("SELECT fmt FROM books WHERE rel_path=?", (rel_path,)).fetchone()
        ap = _abs(rel_path)
        if not row or row["fmt"] != "pdf" or not ap or not os.path.exists(ap):
            return jsonify({"success": False, "error": "not found"}), 404
        page = bi.pdf_page_text(ap, request.args.get("n", 0, type=int))
        if page is None:
            return jsonify({"success": False, "error": "page out of range"}), 404
        resp = jsonify({"success": True, **page})
        resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp

    @host.route("/api/books/page/<path:rel_path>", feature="tab.books")
    def books_page(rel_path):
        """! @brief One page of a paged book (PDF / cb*) as an image."""
        n = int(request.args.get("n", 0))
        row = _db().execute("SELECT fmt, reader FROM books WHERE rel_path=?",
                            (rel_path,)).fetchone()
        if not row or row["reader"] != "paged":
            return jsonify({"success": False, "error": "not a paged book"}), 400
        ap = _abs(rel_path)
        if not ap or not os.path.exists(ap):
            return jsonify({"success": False, "error": "file missing"}), 404
        fmt = row["fmt"]
        try:
            dpi = max(36, min(300, int(request.args.get("dpi", 150))))
        except (TypeError, ValueError):
            dpi = 150
        thumb = dpi < 100       # the thumbnail strip asks for dpi=72

        def _image(data, mime):
            # Pages never change under the same file stamp (the cache key), so the
            # browser may keep them: a page turned back to is not fetched again.
            resp = Response(data, mimetype=mime)
            resp.headers["Cache-Control"] = "private, max-age=3600"
            return resp

        if fmt == "pdf":
            data = bi.render_pdf_page(ap, n, dpi=dpi)
            if data is None:
                return jsonify({"success": False,
                                "error": "PDF rendering needs PyMuPDF "
                                         "(pip install pymupdf)"}), 501
            return _image(data, "image/jpeg")
        names = bi.cached_page_names(ap, fmt)
        if not names:
            return jsonify({"success": False,
                            "error": f"cannot read {fmt} archive - "
                                     f"install rarfile/py7zr (or unrar/7z)"}), 501
        if n < 0 or n >= len(names):
            return jsonify({"success": False, "error": "page out of range"}), 404
        data = bi.cached_comic_page(ap, fmt, names[n], thumb=thumb)
        if data is None:
            return jsonify({"success": False, "error": "page read failed"}), 500
        if thumb and data[:3] == b"\xff\xd8\xff":
            return _image(data, "image/jpeg")
        ext = os.path.splitext(names[n])[1].lower()
        mime = {".png": "image/png", ".webp": "image/webp", ".gif": "image/gif",
                ".jxl": "image/jxl", ".avif": "image/avif"}.get(ext, "image/jpeg")
        return _image(data, mime)

    # -- comic pages: panels + OCR --------------------------------------------
    @host.route("/api/books/comic/analyze", methods=["POST"], feature="tab.books", level="write")
    def books_comic_analyze():
        """! @brief Kick off panel detection and/or OCR over a comic's pages.

        `mode` is 'panels', 'ocr' or 'both'. OCR without panels is legal and
        reuses whatever panels are already stored, so the usual flow - detect
        panels, eyeball a page, then OCR - doesn't redetect.
        """
        d = request.json or {}
        rp = d.get("rel_path", "")
        mode = d.get("mode", "both")
        if book_state["comic"]:
            busy = book_state["comic_book"] or tr("msg.another_book")
            return jsonify({"success": False,
                            "error": tr("msg.already_analysing", book=busy)})
        row = _db().execute("SELECT reader, kind FROM books WHERE rel_path=?",
                            (rp,)).fetchone()
        if not row:
            return jsonify({"success": False, "error": "not found"}), 404
        if row["reader"] != "paged":
            return jsonify({"success": False,
                            "error": tr("msg.only_paged")})
        do_panels = mode in ("panels", "both")
        do_ocr = mode in ("ocr", "both")
        if do_ocr and _ocr_fn() is None:
            return jsonify({"success": False,
                            "error": tr("msg.no_ocr")})
        threading.Thread(
            target=_comic_background,
            args=(rp, do_panels, do_ocr, bool(d.get("force")),
                  bool(d.get("rtl")), bool(d.get("per_panel"))),
            daemon=True).start()
        return jsonify({"success": True})

    @host.route("/api/books/comic/cancel", methods=["POST"], feature="tab.books", level="write")
    def books_comic_cancel():
        _comic_cancel.set()
        return jsonify({"success": True})

    @host.route("/api/books/comic/page", feature="tab.books")
    def books_comic_page():
        """! @brief Stored analysis for one page - what the reader overlay draws."""
        rp = request.args.get("rel_path", "")
        n = int(request.args.get("n", 0))
        r = _page_row(rp, n)
        if not r:
            return jsonify({"success": True, "analysed": False,
                            "panels": [], "lines": [], "text": ""})
        return jsonify({"success": True, "analysed": True,
                        "page": n, "w": r["w"], "h": r["h"],
                        "panels": json.loads(r["panels"] or "[]"),
                        "lines": json.loads(r["lines"] or "[]"),
                        "text": r["text"] or "",
                        "panel_src": r["panel_src"], "engine": r["engine"],
                        "rtl": bool(r["rtl"])})

    @host.route("/api/books/comic/summary", feature="tab.books")
    def books_comic_summary():
        """! @brief How much of this comic has been analysed, for the controls pane."""
        rp = request.args.get("rel_path", "")
        c = _db().execute(
            "SELECT COUNT(*) pages, "
            "SUM(CASE WHEN panels!='[]' THEN 1 ELSE 0 END) with_panels, "
            "SUM(CASE WHEN engine!='' THEN 1 ELSE 0 END) with_ocr, "
            "SUM(CASE WHEN text!='' THEN 1 ELSE 0 END) with_text, "
            "MAX(rtl) rtl "
            "FROM book_pages WHERE rel_path=?", (rp,)).fetchone()
        tot = _db().execute("SELECT page_count FROM books WHERE rel_path=?",
                            (rp,)).fetchone()
        return jsonify({"success": True,
                        "pages": c["pages"] or 0,
                        "with_panels": c["with_panels"] or 0,
                        "with_ocr": c["with_ocr"] or 0,
                        "with_text": c["with_text"] or 0,
                        "page_count": (tot["page_count"] if tot else 0) or 0,
                        "rtl": bool(c["rtl"]),
                        "running": bool(book_state["comic"]),
                        "ocr_available": _ocr_fn() is not None})

    @host.route("/api/books/comic/text", feature="tab.books")
    def books_comic_text():
        """! @brief The whole transcript, in reading order. Also the thing worth feeding
        to an LLM or a search index."""
        rp = request.args.get("rel_path", "")
        rows = _db().execute(
            "SELECT page, text FROM book_pages WHERE rel_path=? AND text!='' "
            "ORDER BY page", (rp,)).fetchall()
        if request.args.get("format") == "txt":
            body = "\n\n".join(f"-- page {r['page'] + 1} --\n{r['text']}"
                               for r in rows)
            return Response(body, mimetype="text/plain; charset=utf-8")
        return jsonify({"success": True,
                        "pages": [{"page": r["page"], "text": r["text"]}
                                  for r in rows]})

    @host.route("/api/books/comic/panels", methods=["POST"], feature="tab.books", level="write")
    def books_comic_set_panels():
        """! @brief Replace one page's panels by hand.

        Detection is good, not perfect, and a wrong panel box quietly misfiles
        every OCR line inside it. Letting someone correct a page is cheaper than
        chasing the last few percent of detector accuracy.
        """
        d = request.json or {}
        rp = d.get("rel_path", "")
        n = int(d.get("page", 0))
        rtl = bool(d.get("rtl"))
        cp = _cp() or {}
        panels = (cp.get("order_panels") or (lambda p, rtl=False: p))([
            {"cx": float(p["cx"]), "cy": float(p["cy"]),
             "w": float(p["w"]), "h": float(p["h"])}
            for p in (d.get("panels") or [])], rtl)
        prev = _page_row(rp, n)
        lines = json.loads(prev["lines"] or "[]") if prev else []
        # Rebind existing OCR lines to the corrected panels - that's the whole
        # point of fixing a box, so it shouldn't need a re-run of OCR.
        for ln in lines:
            ln["panel"] = (cp.get("assign_panel") or (lambda l, p: None))(ln, panels)
        _save_page(rp, n, {
            "w": prev["w"] if prev else 0, "h": prev["h"] if prev else 0,
            "panels": panels, "lines": lines,
            "text": (cp.get("build_text") or (lambda p, l, r: " ".join(x["text"] for x in l)))(panels, lines, rtl),
            "panel_src": "manual",
            "engine": prev["engine"] if prev else "", "rtl": rtl})
        return jsonify({"success": True, "panels": panels})

    @host.route("/api/books/download/<path:rel_path>", feature="tab.books")
    def books_download(rel_path):
        ap = _abs(rel_path)
        if not ap or not os.path.exists(ap):
            return jsonify({"success": False, "error": "not found"}), 404
        return send_file(os.path.abspath(ap), as_attachment=True, conditional=True)

    # -- reading position -----------------------------------------------------
    def _position(rp):
        """! @brief The requester's reading position in a book."""
        r = _db().execute("SELECT locator, percent, updated FROM book_progress "
                          "WHERE rel_path=? AND user=?", (rp, _user())).fetchone()
        return dict(r) if r else {"locator": "", "percent": 0, "updated": 0}

    def _stamp_after(last):
        """! @brief The current time, but always later than `last`: the clock may tick so
        slowly (15 ms on Windows) that two saves would get the same stamp."""
        return max(time.time(), (last or 0) + 0.001)

    def _marks(rp):
        """! @brief The requester's bookmarks in a book, oldest first."""
        return [dict(r) for r in _db().execute(
            "SELECT * FROM book_bookmarks WHERE rel_path=? AND user=? ORDER BY created, id", (rp, _user()))]

    def _locator_at(rp, percent):
        """! @brief The position that stands at a percentage of a book, '' for an unread text."""
        share = max(0.0, min(1.0, percent / 100.0))
        row = _db().execute("SELECT reader, page_count FROM books WHERE rel_path=?", (rp,)).fetchone()
        if row and row["reader"] == "paged":
            return f"p{round(share * max(0, (row['page_count'] or 1) - 1))}"
        n = _db().execute("SELECT COUNT(*) n FROM book_sections WHERE rel_path=?", (rp,)).fetchone()["n"]
        if not n:
            return ""
        at = min(n - 1, int(share * n))
        return f"s{at}:{min(1.0, share * n - at):.3f}"

    @host.route("/api/books/sync", feature="tab.books", poll=True)
    def books_sync():
        """! @brief The requester's position and bookmarks in a book, as every device sees them."""
        rp = request.args.get("rel_path", "")
        return jsonify({"success": True, "progress": _position(rp), "bookmarks": _marks(rp)})

    @host.route("/api/books/progress", methods=["GET", "POST"], feature="tab.books")
    def books_progress():
        """! @brief Read or save the requester's position in a book.
        @param rel_path  the book.
        @param locator   where: "p<page>" or "s<section>:<share>"; worked out from `percent`
                         when left out.
        @param percent   how much is read, 0..100.
        @param base      the `updated` stamp of the position this device last saw. A newer one
                         stored since is kept and returned with `stale`: true."""
        if request.method == "GET":
            return jsonify({"success": True, "progress": _position(request.args.get("rel_path", ""))})
        d = request.json or {}
        rp = d.get("rel_path", "")
        now = _position(rp)
        if d.get("base") is not None and now["updated"] > float(d["base"] or 0):
            return jsonify({"success": True, "stale": True, "progress": now})
        percent = float(d.get("percent", 0) or 0)
        locator = str(d["locator"]) if d.get("locator") is not None else _locator_at(rp, percent)
        stamp = _stamp_after(now["updated"])
        _db().execute("""
            INSERT INTO book_progress(rel_path,user,locator,percent,updated)
            VALUES(?,?,?,?,?)
            ON CONFLICT(rel_path,user) DO UPDATE SET
                locator=excluded.locator, percent=excluded.percent,
                updated=excluded.updated
        """, (rp, _user(), locator, percent, stamp))
        _db().commit()
        return jsonify({"success": True, "progress": {"locator": locator, "percent": percent, "updated": stamp}})

    @host.route("/api/books/bookmarks/delete", methods=["POST"], feature="tab.books")
    def books_bookmark_delete():
        """! @brief Delete one of the requester's bookmarks.
        @param id  the bookmark."""
        db = _db()
        db.execute("DELETE FROM book_bookmarks WHERE id=? AND user=?",
                   (int((request.json or {}).get("id", 0)), _user()))
        db.commit()
        return jsonify({"success": True})

    @host.route("/api/books/bookmarks", methods=["GET", "POST", "DELETE"], feature="tab.books")
    def books_bookmarks():
        """! @brief List, add or delete the requester's bookmarks in a book.
        @param locator  where the new bookmark stands; from `percent` when left out."""
        if request.method == "GET":
            return jsonify({"success": True, "bookmarks": _marks(request.args.get("rel_path", ""))})
        if request.method == "DELETE":
            return books_bookmark_delete()
        db, d = _db(), request.json or {}
        rp = d.get("rel_path", "")
        locator = str(d["locator"]) if d.get("locator") is not None \
            else _locator_at(rp, float(d.get("percent", 0) or 0))
        cur = db.execute(
            "INSERT INTO book_bookmarks(rel_path,user,locator,label,note,created) "
            "VALUES(?,?,?,?,?,?)",
            (rp, _user(), locator, d.get("label", ""), d.get("note", ""), time.time()))
        db.commit()
        return jsonify({"success": True, "id": cur.lastrowid, "locator": locator})

    # -- search ---------------------------------------------------------------
    @host.route("/api/books/search", methods=["POST"], feature="tab.books")
    def books_search():
        """! @brief Passage-level semantic search. Returns matching PASSAGES grouped by
        book, so you land on the page rather than on the cover."""
        d = request.json or {}
        q = (d.get("q") or "").strip()
        limit = min(100, int(d.get("limit", 30)))
        if not q:
            return jsonify({"success": False, "error": tr("msg.empty_query")})
        # books whose title / author / file name match come back too, so a passage
        # search never hides "Hulk" from someone who has comics called that
        matches = _title_matches(q)

        def _no_passages(why):
            return jsonify({"success": True, "matches": matches, "results": [], "note": why})
        if not ctx["embed_enabled"]():
            return _no_passages(tr("msg.passages_need_model"))
        sig = bi.emb_sig(ctx["embed_tag"]())
        db = _db()
        n = db.execute("SELECT COUNT(*) n FROM book_chunks WHERE emb_sig=? "
                       "AND emb IS NOT NULL", (sig,)).fetchone()["n"]
        if n == 0:
            other = db.execute("SELECT DISTINCT emb_sig FROM book_chunks "
                               "LIMIT 1").fetchone()
            if other:
                return _no_passages(tr("msg.passages_other_model", sig=other['emb_sig']))
            return _no_passages(tr("msg.no_passages"))
        qv = (ctx.get("embed_query") or ctx["embed_text"])(q)
        if qv is None:
            return _no_passages(tr("msg.embed_query_failed"))

        w, wp = _where(["emb_sig=?", "emb IS NOT NULL"], [sig])
        rows = db.execute(
            f"SELECT rel_path, idx, section, offset, text, emb FROM book_chunks{w}", wp).fetchall()
        ranked = bi.rank_by_vector(qv, rows)

        # Group by book, keep each book's best passages, book score = best chunk.
        by_book: dict = {}
        for score, rp, idx, section, offset, text in ranked:
            b = by_book.setdefault(rp, {"score": score, "passages": []})
            if len(b["passages"]) < 3:
                b["passages"].append({"score": round(score, 4), "section": section,
                                      "offset": offset, "text": text[:400]})
        order = sorted(by_book.items(), key=lambda kv: -kv[1]["score"])[:limit]

        out = []
        for rp, info in order:
            r = db.execute("SELECT * FROM books WHERE rel_path=?", (rp,)).fetchone()
            if not r:
                continue
            e = _row_dict(r)
            e["score"] = round(info["score"], 4)
            e["passages"] = info["passages"]
            out.append(e)
        return jsonify({"success": True, "matches": matches, "results": out})

    @host.route("/api/books/delete", methods=["POST"], feature="tab.books", level="write",
                action="book_delete", fields=("rel_path", "keep_file"))
    def books_delete():
        """! @brief Delete a book. `keep_file` removes it from the library but leaves the
        bytes on disk - useful when the shelf is wrong but the file isn't."""
        d = request.json or {}
        rp = d.get("rel_path", "")
        if not _db().execute("SELECT 1 FROM books WHERE rel_path=?", (rp,)).fetchone():
            return jsonify({"success": False, "error": "not found"}), 404
        ok = delete_book(rp, remove_file=not d.get("keep_file"))
        return jsonify({"success": ok})

    # -- triage ---------------------------------------------------------------
    @host.route("/api/books/triage", feature="tab.books")
    def books_triage():
        w, wp = _where(["decision IS NULL"], [])
        rows = _db().execute(
            f"SELECT * FROM book_triage{w} ORDER BY size DESC LIMIT 500", wp).fetchall()
        return jsonify({"success": True, "items": [dict(r) for r in rows]})

    @host.route("/api/books/triage/decide", methods=["POST"], feature="tab.books", level="write")
    def books_triage_decide():
        d = request.json or {}
        rp = d.get("rel_path", "")
        decision = d.get("decision", "")
        if decision not in ("book", "not_book"):
            return jsonify({"success": False, "error": "bad decision"}), 400
        db = _db()
        _uf(table="book_triage", where=("rel_path=?", (rp,)),
            set={"decision": decision, "decided": time.time()})
        if decision == "book":
            ap = _abs(rp)
            if ap and os.path.exists(ap):
                fmt = d.get("fmt") or bi.sniff(ap) or "text"
                v = bi.Verdict("book", fmt, d.get("kind", "book"), "user decision")
                _upsert_book(rp, ap, v, force=True)
        else:
            _purge_book(rp)
        return jsonify({"success": True})

    @host.route("/api/books/triage/decide_all", methods=["POST"], feature="tab.books", level="write")
    def books_triage_decide_all():
        """! @brief Bulk-answer every pending item sharing an extension + reason. With
        thousands of ao3 dumps the queue is repetitive by nature; one click
        should clear a whole class."""
        d = request.json or {}
        ext = d.get("ext", "")
        reason = d.get("reason", "")
        decision = d.get("decision", "")
        if decision not in ("book", "not_book"):
            return jsonify({"success": False, "error": "bad decision"}), 400
        rows = [r for r in _db().execute(
            "SELECT rel_path, sniffed FROM book_triage WHERE decision IS NULL "
            "AND ext=? AND reason=?", (ext, reason)).fetchall()
            if CTX["check_path"](r["rel_path"], write=True)]   # only what this account may change
        for r in rows:
            _uf(table="book_triage", where=("rel_path=?", (r["rel_path"],)),
                set={"decision": decision, "decided": time.time()}, commit=False)
            if decision == "book":
                ap = _abs(r["rel_path"])
                if ap and os.path.exists(ap):
                    v = bi.Verdict("book", r["sniffed"] or "text", "book",
                                   "bulk user decision")
                    try:
                        _upsert_book(r["rel_path"], ap, v, force=True)
                    except Exception as e:
                        _log().error(f"bulk triage {r['rel_path']}: {e}")
        _db().commit()
        return jsonify({"success": True, "count": len(rows)})

    return host

def start_background(force=False):
    """! @brief Called from manager.py's __main__ block, mirroring the music indexer."""
    threading.Thread(target=_index_background, args=(force,), daemon=True).start()