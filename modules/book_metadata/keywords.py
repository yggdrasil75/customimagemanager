"""! @file
@brief The keyword contract for book files (`book_metadata` service `.keywords`).

    applies(rel) -> bool
    read(rel) -> {"tree", "has_tree", "keywords", "hierarchies"}
    write(rel, tree=None, keywords=None, hierarchies=None) -> {"success", "changed", "error"?}

The mwg-kw tree and the other hierarchies live in the book's XMP sidecar, read and
written through the core metadata service (`metadata.keywords.read_sidecar` /
`write_sidecar`). The flat keyword list is the format's own subject slot (OPF
dc:subject, PDF Keywords, FB2 keywords, DOCX cp:keywords, HTML meta keywords,
ComicInfo Tags) merged with the sidecar's dc:subject; a write replaces both.

Item-agnostic: a keyword is a string, nothing more.
"""

from . import book_meta_write as bmw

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


def _empty():
    """! @brief read() of a file with no keywords at all."""
    return {"tree": [], "has_tree": False, "keywords": [], "hierarchies": []}


class BookKeywords:
    """! @brief The keyword contract for book-kind files.
    @param host  the module host (services, update_file, logger).
    @param books the BookMetadata service object (paths, applies, fmt, read)."""

    def __init__(self, host, books):
        """! @brief Bind to the host and the format service."""
        self.host = host
        self.books = books

    def _sidecar_kw(self):
        """! @brief The core metadata service's keyword object (None when missing)."""
        md = self.host.get_service("metadata")
        return getattr(md, "keywords", None) if md is not None else None

    def applies(self, target):
        """! @brief A book-kind file, or one a claim takes (a .txt shelved as a book)."""
        return self.books.applies(target)

    def _native(self, target, fmt):
        """! @brief The keywords in the format's own slot ([] without one)."""
        key = slot(fmt)
        if key is None:
            return []
        meta = self.books.read(target, fmt=fmt, covers=False)
        return list(meta.get(key) or [])

    def read(self, target):
        """! @brief The sidecar's tree / hierarchies; flat keywords = the format's slot plus
        the sidecar's dc:subject."""
        rel, fp = self.books.paths(target)
        if not fp:
            return _empty()
        side = self._sidecar_kw()
        out = _empty()
        if side is not None:
            try:
                got = side.read_sidecar(rel) or {}
                out.update(tree=list(got.get("tree") or []), has_tree=bool(got.get("has_tree")),
                           keywords=list(got.get("keywords") or []),
                           hierarchies=list(got.get("hierarchies") or []))
            except Exception as e:
                self.host.logger.warning(f"book_metadata: sidecar keywords of {rel}: {e}")
        native = self._native(rel, self.books.fmt(rel))
        out["keywords"] = dedupe(native + out["keywords"])
        return out

    def write(self, target, tree=None, keywords=None, hierarchies=None):
        """! @brief Replace the tree / hierarchies (sidecar) and the flat keywords (the
        format's slot through the book writer, and the sidecar's dc:subject). None
        leaves a part untouched.
        @return {"success", "changed", "error"?} merged over every home written."""
        rel, fp = self.books.paths(target)
        if not fp:
            return {"success": False, "changed": [], "error": "file not found"}
        results = []
        if keywords is not None:
            names = dedupe(keywords)
            fmt = self.books.fmt(rel)
            if slot(fmt) is not None and self._native(rel, fmt) != names:
                res = self.host.update_file(rel, set=slot_patch(fmt, names))
                results.append(res if isinstance(res, dict) else {"success": bool(res), "changed": []})
        if tree is not None or keywords is not None or hierarchies is not None:
            side = self._sidecar_kw()
            if side is None:
                results.append({"success": False, "changed": [], "error": "metadata service missing"})
            else:
                results.append(side.write_sidecar(
                    rel, tree=tree, hierarchies=hierarchies,
                    keywords=dedupe(keywords) if keywords is not None else None))
        return merge_results(results)


def merge_results(results):
    """! @brief One {"success", "changed", "error"?} from several update results."""
    out = {"success": True, "changed": []}
    errors = []
    for r in results:
        r = r or {}
        if not r.get("success", False):
            out["success"] = False
            if r.get("error"):
                errors.append(str(r["error"]))
        for c in r.get("changed") or []:
            if c not in out["changed"]:
                out["changed"].append(c)
    if errors:
        out["error"] = "; ".join(errors)
    elif not out["success"]:
        out["error"] = "write failed"
    return out
