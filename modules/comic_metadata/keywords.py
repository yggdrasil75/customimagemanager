"""! @file
@brief The keyword contract (SPEC_tagging.md section 1) for folder comics.

A folder comic's keywords live on its cover page: an ordinary picture, so the core
metadata module's keyword home does the reading and writing. What this adds is the
comic's own legacy copy: older comic.json files carry a "tags" list. While the cover
has no mwg-kw tree yet, those are read as extra flat keywords (verbatim, so a legacy
"?x" stays as it was); the first write of the cover's tree or keywords drops the key,
so the old copy can neither drift nor bring back a keyword removed later.

Comic archives (cbz / cbr / cb7 / cbt) are books: book_metadata is their keyword home
(ComicInfo Tags through this module's `comicinfo` service). Item-agnostic: nothing
here knows what a tag, a namespace or a suggestion is.
"""
import os
from types import SimpleNamespace

from . import comic_json

## @property LEGACY_KEY
# The comic.json key older versions kept a comic's keywords under.
LEGACY_KEY = "tags"


def _empty():
    """! @brief A read result for a file without any keyword data."""
    return {"tree": [], "has_tree": False, "keywords": [], "hierarchies": []}


def _legacy(data):
    """! @brief comic.json's legacy keywords as a list of non-empty strings."""
    v = (data or {}).get(LEGACY_KEY)
    if isinstance(v, str):
        v = v.split(",")
    if not isinstance(v, (list, tuple)):
        return []
    return [str(x).strip() for x in v if str(x).strip()]


def make(host):
    """! @brief The `keywords` object of the comic_metadata service.
    @param host  the module host.
    @return SimpleNamespace(applies, read, write)."""

    def _rel(target):
        """! @brief A library-relative path for a rel or absolute path."""
        t = str(target or "")
        return host.core.rel(t) if os.path.isabs(t) else t

    def _image_home():
        """! @brief The core metadata module's keyword object (looked up per call), or None."""
        svc = host.get_service("metadata")
        return getattr(svc, "keywords", None) if svc is not None else None

    def applies(target):
        """! @brief True when the file is a folder comic's cover page."""
        if not target:
            return False
        folder, _data = comic_json.comic_folder_of(_rel(target))
        return folder is not None

    def read(target):
        """! @brief The cover's keyword data, plus comic.json's legacy keywords while the
        cover has no tree. @return the contract dict."""
        rel = _rel(target)
        kw = _image_home()
        out = dict(kw.read(rel)) if kw is not None else _empty()
        if not out.get("has_tree"):
            _folder, data = comic_json.comic_folder_of(rel)
            extra = _legacy(data)
            if extra:
                seen = {k.casefold() for k in out.get("keywords") or []}
                out["keywords"] = list(out.get("keywords") or []) + [
                    k for k in extra if k.casefold() not in seen]
        return out

    def write(target, tree=None, keywords=None, hierarchies=None):
        """! @brief Write the cover's keyword stores through the core metadata module (None
        leaves a store untouched); once the tree or the keywords are written, comic.json's
        legacy copy is dropped. @return {"success", "changed", "error"?}."""
        rel = _rel(target)
        kw = _image_home()
        if kw is None:
            return {"success": False, "changed": [],
                    "error": host.core.t("comic_metadata.errors.no_keyword_home", None)}
        res = kw.write(rel, tree=tree, keywords=keywords, hierarchies=hierarchies)
        if res.get("success") and (tree is not None or keywords is not None):
            folder, data = comic_json.comic_folder_of(rel)
            if data is not None and LEGACY_KEY in data:
                data = {k: v for k, v in data.items() if k != LEGACY_KEY}
                if comic_json.write(folder, data):
                    res = {**res, "changed": list(res.get("changed") or []) + [f"comic.json:{LEGACY_KEY}"]}
                else:
                    host.logger.warning(f"comic_metadata: cannot drop legacy tags of {folder}")
        return res

    return SimpleNamespace(applies=applies, read=read, write=write)
