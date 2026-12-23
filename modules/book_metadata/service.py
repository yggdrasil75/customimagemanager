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
"""
import os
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
        """! @brief (rel, abs) for a rel or absolute path; abs None outside the library."""
        if os.path.isabs(str(target)):
            return self.host.core.rel(target), str(target)
        return target, self.host.safe_path(self.host.media_dir, target)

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
        return bmr.read_metadata(fp, fmt or self.fmt(target), covers=covers)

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

        The edit is merged onto the current field set (a field source's, else what the
        file says) and the whole set goes into the file's own metadata home
        (book_meta_write); a format with none, or a write that fails, goes to the XMP
        sidecar. A MOBI book gets both: its header has no record for some fields, and an
        empty field the edit does not name leaves the header's own value alone.
        dont_write=True writes nothing, only runs the on_written hooks.
        @return {"file_written", "target"[, "file_error"]}."""
        src = self._source(rel)
        fmt = src.get("fmt") or bmr.fmt_of(abs_path or rel)
        base = src.get("fields")
        if base is None:
            base = file_fields(bmr.read_metadata(abs_path, fmt, covers=False)) \
                if abs_path and os.path.exists(abs_path) else file_fields({})
        fields = merge_fields(file_fields(base), d)

        out = {"file_written": False, "target": ""}
        if not dont_write and abs_path and os.path.exists(abs_path):
            to_file = {k: v for k, v in fields.items() if v or k in d} if fmt in MOBI_FMTS else fields
            res = bmw.write(abs_path, fmt, to_file, comicinfo=bmr.comicinfo_service())
            if res["error"]:
                out["file_error"] = res["error"]
                self.host.logger.warning(f"book_metadata: {rel}: {res['error']} - using the XMP sidecar")
            if res["written"]:
                out.update(file_written=True, target="file")
            if not res["written"] or fmt in MOBI_FMTS:
                saved = self._write_sidecar(rel, abs_path, fields)
                if not res["written"]:
                    out.update(file_written=saved, target="sidecar")
        for fn in self._written:
            try:
                fn(rel, abs_path, fields, out)
            except Exception as e:
                self.host.logger.warning(f"book_metadata: on_written for {rel}: {e}")
        return out
