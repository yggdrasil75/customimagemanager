"""! @file
@brief comic.json - a folder comic's own metadata file (format only).

A folder comic is a folder of page files plus <folder>/comic.json, the portable
source of truth: title, author, description, characters, cover, the page order and
whatever else the comics module keeps there. This file knows the format and the page
rules (declared order, missing pages dropped, new ones appended, the cover being the
declared one or else the first page); it knows nothing about the comics library, its
table, its editor or tags.

Bound once with bind(host); every function takes a library-relative folder ("" is
the media root).
"""
import json
import os

## @property NAME
# The file name of a folder comic's metadata.
NAME = "comic.json"

_HOST = None


def bind(host):
    """! @brief Remember the host (media root, safe paths, media kinds, logger)."""
    global _HOST
    _HOST = host


def path(folder: str):
    """! @brief A folder's comic.json path (safe-joined under the media root), or None."""
    rel = f"{folder}/{NAME}" if folder else NAME
    return _HOST.safe_path(_HOST.media_dir, rel)


def load(folder: str):
    """! @brief A folder's comic.json as a dict, or None when absent / unreadable."""
    p = path(folder)
    if not p or not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception as e:
        _HOST.logger.warning(f"comic.json {folder}: {e}")
        return None


def write(folder: str, data: dict) -> bool:
    """! @brief Write a folder's comic.json (the folder is created when missing).
    @return True on success."""
    p = path(folder)
    if not p:
        return False
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return True


def auto_pages(folder: str) -> list:
    """! @brief The library files directly inside a folder, sorted by name ([] when the
    folder is missing)."""
    base = _HOST.safe_path(_HOST.media_dir, folder) if folder else os.path.abspath(_HOST.media_dir)
    if not base or not os.path.isdir(base):
        return []
    return sorted(f for f in os.listdir(base)
                  if _HOST.media.is_library_file(f) and os.path.isfile(os.path.join(base, f)))


def ordered_pages(folder: str, data=None) -> list:
    """! @brief The pages in their declared order, dropping missing files and appending
    any new ones."""
    data = data or load(folder) or {}
    declared = data.get("pages") or []
    auto = auto_pages(folder)
    return [p for p in declared if p in auto] + [p for p in auto if p not in declared]


def cover(folder: str, data=None) -> str:
    """! @brief The cover page's library-relative path: the declared cover, else the first
    page; "" when the folder has no pages."""
    data = data if data is not None else (load(folder) or {})
    name = data.get("cover") or next(iter(ordered_pages(folder, data)), "")
    if not name:
        return ""
    return f"{folder}/{name}" if folder else name


def comic_folder_of(rel: str):
    """! @brief The folder comic a file is the cover of, as (folder, data), or (None, None).
    @param rel  a library-relative path."""
    rel = str(rel or "").replace("\\", "/")
    folder = rel.rsplit("/", 1)[0] if "/" in rel else ""
    data = load(folder)
    if data is None or cover(folder, data) != rel:
        return None, None
    return folder, data


# -- the legacy "tags" list: older comic.json files kept the comic's keywords here ------------
## @property LEGACY_KEY
# The comic.json key older versions kept a comic's keywords under. It is the native home
# of the cover page's XMP dc:subject (metadata register_native): adopted into the cover's
# sidecar when it is indexed, and dropped the first time dc:subject is written, so the
# old copy can neither drift nor bring back a keyword removed later.
LEGACY_KEY = "tags"


def legacy_tags(data):
    """! @brief comic.json's legacy keywords as a list of non-empty strings."""
    v = (data or {}).get(LEGACY_KEY)
    if isinstance(v, str):
        v = v.split(",")
    if not isinstance(v, (list, tuple)):
        return []
    return [str(x).strip() for x in v if str(x).strip()]


def retire_legacy_tags(rel):
    """! @brief Drop comic.json's legacy "tags" of the comic `rel` is the cover of.
    @return {"success", "changed"}."""
    folder, data = comic_folder_of(rel)
    if data is None or LEGACY_KEY not in data:
        return {"success": True, "changed": []}
    ok = write(folder, {k: v for k, v in data.items() if k != LEGACY_KEY})
    return {"success": bool(ok), "changed": [f"comic.json:{LEGACY_KEY}"] if ok else []}
