"""! @file
@brief The `book_metadata` service: read and write a book file's own metadata, and the
book kind's writer for core update_file(set=...).

Item-agnostic: this module knows book FORMATS (EPUB OPF, PDF Info + XMP, FB2, DOCX,
HTML, ComicInfo through the comics module, the XMP sidecar for the rest), not a books
library. A module that keeps its own copy of the metadata (the books shelf) plugs in
through three hooks:

    field_source(fn)  fn(rel) -> {"fmt": str | None, "fields": dict | None} or None:
                      the current editable set an edit is merged onto (the whole set
                      is written, so values only the caller held reach the file)
    on_written(fn)    fn(rel, abs_path, fields, result) after the writer ran
    claim(fn)         fn(rel) -> bool: a file the extension alone does not place
                      (a .txt or .pdf shelved as a book)

Every write is read back. What the file does not give back (a field its format has no
place for, a file that can't be written) is kept in the sidecar's module data
(Xmp.cim.Data, key "book_metadata") as {field: [value, what the file says instead]} and
laid over the file's own metadata by read(), until the file says something else.
"""
import os
import re
from datetime import datetime

from . import book_meta_read as bmr
from . import book_meta_write as bmw
from .mobi_exth import MOBI_FMTS

## @property META_KEYS
# The fields the book writer owns in update_file(set=...). `keywords` is the format's
# own keyword list (ComicInfo Tags, FB2 keywords, DOCX cp:keywords); only the dc:subject
# native home (module.py) sets it.
META_KEYS = ("title", "series", "publisher", "published", "language", "isbn",
             "description", "source", "series_index", "rating", "subjects",
             "identifiers", "authors", "keywords")

## @property KEPT
# The key of this module's data in a book's sidecar (see the file doc).
KEPT = "book_metadata"

## @property FILE_KEYS
# The editable field set written into a book file as a whole (keywords are not part
# of it: they are written only when an edit names them).
FILE_KEYS = ("title", "authors", "series", "series_index", "publisher", "published",
             "language", "isbn", "identifiers", "description", "subjects",
             "source", "rating")


# -- the format's subject / keyword slot: the native home of XMP dc:subject ----------------
## @property LIST_FMTS
# Formats with ONE subject list: the writer puts `subjects` and `keywords` together into it.
LIST_FMTS = ("epub", "opf-folder", "pdf", "html")
## @property TAG_FMTS
# Formats with a keyword list of their own beside the subject / genre field: `keywords`.
TAG_FMTS = ("fb2", "docx") + bmw.COMIC_FMTS


def dedupe(items):
    """! @brief Strings stripped, empties dropped, de-duplicated case-insensitively, order kept."""
    seen, out = set(), []
    for s in items or []:
        s = str(s).strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out


def slot(fmt):
    """! @brief The read_metadata / writer key holding a format's keyword list: "subjects"
    for one-list formats, "keywords" for formats with a keyword list of their own, None
    for a format without one (its keywords live in the XMP sidecar only)."""
    if fmt in LIST_FMTS:
        return "subjects"
    if fmt in TAG_FMTS:
        return "keywords"
    return None


def slot_patch(fmt, keywords):
    """! @brief The update_file(set=...) fields that replace a format's keyword slot
    ({} for a format without one)."""
    key = slot(fmt)
    return {key: list(keywords)} if key else {}


def file_fields(meta):
    """! @brief The editable field set (FILE_KEYS) of a read_metadata dict."""
    m = meta or {}
    return {"title": m.get("title") or "", "authors": list(m.get("authors") or []),
            "series": m.get("series") or "", "series_index": m.get("series_index"),
            "publisher": m.get("publisher") or "", "published": m.get("published") or "",
            "language": m.get("language") or "", "isbn": m.get("isbn") or "",
            "identifiers": dict(m.get("identifiers") or {}),
            "description": m.get("description") or "", "subjects": list(m.get("subjects") or []),
            "source": m.get("source") or "",
            "rating": m.get("rating") or 0}


def _comparable(key, value):
    """! @brief A field's value in the form two of them are compared in."""
    if key in ("authors", "subjects"):
        return [re.sub(r"\s+", " ", str(v)).strip() for v in value or []]
    if key == "identifiers":
        return {k: str(v) for k, v in (value or {}).items() if v and k != "uid"}
    if key == "series_index":
        return None if value in (None, "") else float(value)
    if key == "rating":
        return int(value or 0)
    if key == "isbn":
        return re.sub(r"[^0-9Xx]", "", str(value or ""))
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(value or ""))).strip()


def same(key, a, b):
    """! @brief True when two values of a field say the same."""
    return _comparable(key, a) == _comparable(key, b)


def unheld(fmt, fields, said):
    """! @brief The fields a book file does not give back after a write.
    @param fields  what was written.
    @param said    what the file says now (file_fields).
    @return {field: [value, what the file says]}."""
    out = {}
    for k in FILE_KEYS:
        want, got = fields.get(k), said.get(k)
        if same(k, want, got) or (k == "title" and not want):
            continue
        if k == "subjects" and fmt in LIST_FMTS and \
                dedupe(list(want or []) + list(fields.get("keywords") or [])) == dedupe(got):
            continue
        if k == "identifiers" and want and _comparable(k, want).items() <= _comparable(k, got).items():
            continue
        out[k] = [want, got]
    return out


def merge_fields(fields, d):
    """! @brief `fields` with the FILE_KEYS of edit `d` applied (authors trimmed, the
    series index a float or None, the rating 0..5), plus `keywords` when the edit
    names them."""
    out = dict(fields)
    for k in FILE_KEYS:
        if k in d:
            out[k] = d[k]
    if "keywords" in d:
        out["keywords"] = [str(k).strip() for k in (d["keywords"] or []) if str(k).strip()]
    if "authors" in d:
        out["authors"] = [a.strip() for a in (d["authors"] or []) if a and a.strip()]
    if "series_index" in d:
        try:
            out["series_index"] = float(d["series_index"]) if d["series_index"] not in (None, "") else None
        except (TypeError, ValueError):
            out["series_index"] = None
    if "rating" in d:
        out["rating"] = max(0, min(5, int(d["rating"] or 0)))
    return out


class BookMetadata:
    """! @brief Book-format metadata for any book-kind file (rel or absolute paths).
    @param host  the module host (update_file, media registry, paths, logger)."""

    def __init__(self, host):
        """! @brief Bind to the host; no hooks yet."""
        self.host = host
        self._sources = []
        self._written = []
        self._claims = []

    # -- hooks ------------------------------------------------------------------------
    def field_source(self, fn):
        """! @brief Register fn(rel) -> {"fmt", "fields"} or None (see the file doc)."""
        self._sources.append(fn)

    def on_written(self, fn):
        """! @brief Register fn(rel, abs_path, fields, result), run after every write."""
        self._written.append(fn)

    def claim(self, fn):
        """! @brief Register fn(rel) -> bool for book files the extension doesn't place."""
        self._claims.append(fn)

    def claims(self, rel):
        """! @brief True when a registered claim takes the file as a book."""
        for fn in self._claims:
            try:
                if fn(rel):
                    return True
            except Exception as e:
                self.host.logger.debug(f"book_metadata: claim on {rel}: {e}")
        return False

    # -- paths ------------------------------------------------------------------------
    def paths(self, target):
        """! @brief (rel, abs) for a library-relative name, or for a path to the file (absolute,
        or relative to the working directory: "media/books/a.epub"); abs None outside the
        library."""
        path = str(target)
        if os.path.isabs(path):
            return self.host.core.rel(path), path
        fp = self.host.safe_path(self.host.media_dir, path)
        if fp and os.path.exists(fp):
            return target, fp
        full = os.path.abspath(path)
        if full.startswith(os.path.abspath(self.host.media_dir) + os.sep) and os.path.exists(full):
            return self.host.core.rel(full), full
        return target, fp

    def applies(self, target):
        """! @brief This module is the metadata home of the file: a book-kind file (by
        extension) or one a registered claim takes (a .txt shelved as a book)."""
        rel, fp = self.paths(target)
        if not fp:
            return False
        try:
            if self.host.media.kind(rel) == "book":
                return True
        except Exception:
            pass
        return self.claims(rel)

    def _source(self, rel):
        """! @brief The first registered source's {"fmt", "fields"} for a file, or {}."""
        for fn in self._sources:
            try:
                got = fn(rel)
            except Exception as e:
                self.host.logger.warning(f"book_metadata: field source for {rel}: {e}")
                continue
            if got:
                return got
        return {}

    def fmt(self, target):
        """! @brief The format id of a book file: what a field source says, else its
        extension (and bytes, for comic archives)."""
        rel, fp = self.paths(target)
        return self._source(rel).get("fmt") or (bmr.fmt_of(fp) if fp else "unknown")

    # -- reading ----------------------------------------------------------------------
    def read(self, target, fmt=None, covers=True):
        """! @brief The book's own metadata as one flat dict (book_meta_read.EMPTY_META's
        keys, plus "keywords" where the format has a keyword list). Never raises.
        @param fmt     the format id; found from the file when None.
        @param covers  False skips the cover image."""
        rel, fp = self.paths(target)
        if not fp:
            return bmr.empty_meta()
        meta = bmr.read_metadata(fp, fmt or self.fmt(target), covers=covers)
        said = file_fields(meta)
        for k, kept in self._kept(rel).items():
            if k in FILE_KEYS and same(k, said[k], kept[1]):
                meta[k] = kept[0]
        return meta

    def _kept(self, rel):
        """! @brief The fields kept in the sidecar because the book file does not hold them."""
        kept = self.host.core.file_data(rel, KEPT)
        return {k: v for k, v in kept.items() if isinstance(v, list) and len(v) == 2} \
            if isinstance(kept, dict) else {}

    def _keep(self, rel, abs_path, fmt, fields):
        """! @brief Read the book back and keep what it does not hold in the sidecar.
        @return True when every field is stored somewhere."""
        left = unheld(fmt, fields, file_fields(bmr.read_metadata(abs_path, fmt, covers=False)))
        if left == self._kept(rel):
            return True
        res = self.host.core.set_file_data(rel, KEPT, left or None)
        if not res.get("success"):
            self.host.logger.warning(f"book_metadata: {rel}: {sorted(left)} not saved: {res.get('error')}")
        return bool(res.get("success"))

    def embedded(self, target, fmt=None):
        """! @brief The metadata the file carries, raw: [{group, key, value}]."""
        rel, fp = self.paths(target)
        if not fp:
            return []
        return bmr.embedded_metadata(fp, fmt or self.fmt(target))

    # -- writing ----------------------------------------------------------------------
    def write(self, target, fields):
        """! @brief Write editable fields (META_KEYS) into the book through core
        update_file (which reaches writer() below).
        @return update_file's result."""
        rel, _fp = self.paths(target)
        return self.host.update_file(rel, set={k: v for k, v in (fields or {}).items() if k in META_KEYS})

    def _write_sidecar(self, rel, abs_path, fields):
        """! @brief The fields into the book's XMP sidecar, stamped reconciled so that a
        property it lacks reads as empty. @return True when it was written."""
        if not os.path.exists(os.path.splitext(abs_path)[0] + ".xmp"):
            self.host.update_file(rel, force=True)
        patch = {**bmw.sidecar_patch(fields), "Xmp.xmp.MetadataDate":
                 datetime.now().astimezone().isoformat(timespec="seconds")}
        return bool(self.host.update_file(rel, xmp=patch).get("success"))

    def writer(self, rel, abs_path, d, dont_write=False):
        """! @brief The book kind's writer for core update_file(set=...).

        The edit is merged onto the current field set (a field source's, its gaps filled
        from the file) and goes into the file's own metadata home (book_meta_write); a
        format with none, or a write that fails, goes to the XMP sidecar. A MOBI book gets
        both. A comic archive gets only the fields that changed, so ComicInfo values this
        set can't express (a Number such as "Annual 2") stay as they are.
        dont_write=True writes nothing, only runs the on_written hooks.
        @return {"file_written", "target", "stored"[, "file_error"]}: `stored` is True when
        every field reached the file or its sidecar."""
        src = self._source(rel)
        fmt = src.get("fmt") or bmr.fmt_of(abs_path or rel)
        there = bool(abs_path and os.path.exists(abs_path))
        base = file_fields(self.read(rel, fmt=fmt, covers=False) if there else {})
        base.update({k: v for k, v in file_fields(src.get("fields")).items()
                     if v not in (None, "", [], {}) and (v or k != "rating")})
        fields = merge_fields(base, d)

        out = {"file_written": False, "target": "", "stored": False}
        if not dont_write and there:
            to_file = fields
            if fmt in MOBI_FMTS:
                to_file = {k: v for k, v in fields.items() if v or k in d}
            elif fmt in bmw.COMIC_FMTS:
                said = file_fields(bmr.read_metadata(abs_path, fmt, covers=False))
                to_file = {k: v for k, v in fields.items() if k == "keywords" or not same(k, v, said[k])}
            res = bmw.write(abs_path, fmt, to_file, comicinfo=bmr.comicinfo_service()) \
                if to_file else {"written": True, "error": ""}
            if res["error"]:
                out["file_error"] = res["error"]
                self.host.logger.warning(f"book_metadata: {rel}: {res['error']} - using the XMP sidecar")
            if res["written"]:
                out.update(file_written=True, target="file")
            if not res["written"] or fmt in MOBI_FMTS:
                saved = self._write_sidecar(rel, abs_path, fields)
                if not res["written"]:
                    out.update(file_written=saved, target="sidecar")
            out["stored"] = self._keep(rel, abs_path, fmt, fields)
        for fn in self._written:
            try:
                fn(rel, abs_path, fields, out)
            except Exception as e:
                self.host.logger.warning(f"book_metadata: on_written for {rel}: {e}")
        return out
