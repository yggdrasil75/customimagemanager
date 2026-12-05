"""! @file
@brief What a comic archive's bytes are: the comics module's identify hook, added to the
book kind with the comic extensions (extend_media_type(identify=...)); the integrity
module asks it when it checks a file's name against its content.

identify(path, declared_ext) -> (fmt, ext, exts) or None. A ZIP that is a document (EPUB,
OOXML, ODF: the books module's) is not claimed; any other is a comic when its files are
pages, else a plain zip, which a .cbz may still be. Named as a comic, an archive in the
wrong container is given the comic extension of the real one (a RAR called .cbz -> .cbr).
"""
import zipfile

_COMIC_EXTS = {".cbz", ".cbr", ".cb7", ".cbt", ".cba"}
_COMIC_EXT = {"zip": ".cbz", "cbz": ".cbz", "rar": ".cbr", "7z": ".cb7", "tar": ".cbt", "ace": ".cba"}
_PAGE = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".jxl", ".avif", ".tif", ".tiff", ".heic")
## @brief Members that make a ZIP a document (the books module's to name), not an archive.
_DOCUMENT = ("mimetype", "meta-inf/container.xml", "word/document.xml", "xl/workbook.xml",
             "ppt/presentation.xml", "book.kdf")


def _zip(path):
    try:
        with zipfile.ZipFile(path) as z:
            names = [n.lower() for n in z.namelist()]
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError):
        return None                          # damaged or truncated: no verdict
    if any(n in _DOCUMENT or n.endswith(".kfx") for n in names):
        return None
    files = [n for n in names if not n.endswith("/")]
    pages = sum(1 for n in files if n.endswith(_PAGE))
    if files and pages and pages / len(files) >= 0.8:
        return ("cbz", ".cbz", {".cbz", ".zip"})
    return ("zip", ".zip", {".zip", ".cbz"})


def _identify(path):
    try:
        with open(path, "rb") as f:
            b = f.read(512)
    except OSError:
        return None
    if b[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        return _zip(path)
    if b[:7] == b"Rar!\x1a\x07\x00" or b[:8] == b"Rar!\x1a\x07\x01\x00":
        return ("rar", ".rar", {".rar", ".cbr"})
    if b[:6] == b"7z\xbc\xaf\x27\x1c":
        return ("7z", ".7z", {".7z", ".cb7"})
    if b[7:14] == b"**ACE**":
        return ("ace", ".ace", {".ace", ".cba"})
    if len(b) > 262 and b[257:262] == b"ustar":
        return ("tar", ".tar", {".tar", ".cbt"})
    return None


def identify(path, declared_ext=""):
    """! @brief (fmt, ext, exts) of the archive the file holds, or None."""
    found = _identify(path)
    if found and (declared_ext or "").lower() in _COMIC_EXTS:
        return (found[0], _COMIC_EXT[found[0]], found[2])
    return found