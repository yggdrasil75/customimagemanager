"""! @file
@brief What a book or text file's bytes are: the books module's identify hook for the
media registry (register_media_type(identify=...)), which the integrity module asks when
it checks a file's name against its content. Comic archives are the comics module's
(comic_id.py).

identify(path, declared_ext) -> (fmt, ext, exts) for a positive match, else None; `exts`
lists every extension that rightly names the content. Unlike book_index.sniff (which
classify() uses to decide what to shelve), nothing here guesses: a ZIP is told apart by
its members (EPUB by its OCF container, OOXML, ODF, KFX; any other zip is no book), OLE2 by
the streams in its directory, a Palm database by a record list that fits the file, text
by decoding it. A damaged, truncated or unknown file gives None: no verdict.
"""
import os
import struct
import zipfile

HEAD = 8192

## @brief Extensions plain text may carry (a .htm without tags still reads as text; a
# Protein Data Bank .pdb is text).
_TEXT = {".txt", ".text", ".md", ".htm", ".html", ".xhtml", ".pdb", ".log", ".nfo", ".csv"}
_OLE = {".doc", ".dot", ".xls", ".xlt", ".ppt", ".pps", ".pot", ".msg", ".vsd", ".pub", ".wps"}

_PALM = {  # type + creator at offset 60
    b"BOOKMOBI": ("mobi", ".mobi", {".mobi", ".azw", ".azw3", ".azw4", ".kf8", ".prc", ".pdb"}),
    b"TEXtREAd": ("palmdoc", ".pdb", {".pdb", ".prc"}),
    b"PNRdPPrs": ("ereader", ".pdb", {".pdb", ".pml"}),
    b"DataPlkr": ("plucker", ".pdb", {".pdb"}),
    b"zTXTGPlm": ("ztxt", ".pdb", {".pdb"}),
    b"BVokBDIC": ("bdic", ".pdb", {".pdb"}),
}
_ODF = {
    b"application/vnd.oasis.opendocument.text": ("odt", ".odt", {".odt", ".ott"}),
    b"application/vnd.oasis.opendocument.spreadsheet": ("ods", ".ods", {".ods", ".ots"}),
    b"application/vnd.oasis.opendocument.presentation": ("odp", ".odp", {".odp", ".otp"}),
    b"application/x-ibooks+zip": ("ibooks", ".ibooks", {".ibooks"}),
}


def _read(path, offset=0, n=HEAD):
    try:
        with open(path, "rb") as f:
            if offset:
                f.seek(offset)
            return f.read(n)
    except OSError:
        return b""


def _pdf(path, b, size):
    """! @brief "%PDF-" at the start; or after junk (readers skip up to 1 KB) with the
    end-of-file marker too: a text that only mentions the header is no PDF."""
    if b[:5] == b"%PDF-":
        return True
    if b.find(b"%PDF-1.", 0, 1024) < 0 and b.find(b"%PDF-2.", 0, 1024) < 0:
        return False
    return b"%%EOF" in _read(path, max(0, size - 2048), 2048)


def _zip(path):
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            mime = b""
            if "mimetype" in names:
                try:
                    mime = z.read("mimetype")[:200].strip()
                except Exception:
                    mime = b""
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError):
        return None                          # damaged or truncated: no verdict on its type
    low = [n.lower() for n in names]
    # an EPUB names its package in META-INF/container.xml; a stray .opf alone is not one
    # (some tools put a metadata.opf into a comic archive)
    if mime == b"application/epub+zip" or "meta-inf/container.xml" in low:
        return ("epub", ".epub", {".epub", ".kepub"})
    if mime in _ODF:
        return _ODF[mime]
    if "word/document.xml" in names:
        return ("docx", ".docx", {".docx", ".docm", ".dotx", ".dotm"})
    if "xl/workbook.xml" in names:
        return ("xlsx", ".xlsx", {".xlsx", ".xlsm"})
    if "ppt/presentation.xml" in names:
        return ("pptx", ".pptx", {".pptx", ".pptm", ".ppsx"})
    if any(n.endswith(".kfx") for n in low) or "book.kdf" in low:
        return ("kfx", ".kfx", {".kfx", ".kfx-zip", ".azw", ".azw8"})
    return None                              # a comic or a plain archive: not a book's


def _ole2_names(path, head):
    """! @brief The stream / storage names in an OLE2 compound file's directory, or None."""
    try:
        shift = struct.unpack("<H", head[30:32])[0]
        if shift not in (9, 12):
            return None
        ss = 1 << shift
        n_fat = struct.unpack("<I", head[44:48])[0]
        sect = struct.unpack("<I", head[48:52])[0]
        difat = list(struct.unpack("<109I", head[76:512]))[:n_fat]
        with open(path, "rb") as f:
            def sector(i):
                f.seek((i + 1) * ss)
                return f.read(ss)
            fat = []
            for s in difat[:64]:
                if s >= 0xFFFFFFFA:
                    break
                fat.extend(struct.unpack("<%dI" % (ss // 4), sector(s)))
            names, hops = [], 0
            while sect < 0xFFFFFFFA and hops < 256:
                d = sector(sect)
                for k in range(0, len(d) - 127, 128):
                    ln = struct.unpack("<H", d[k + 64:k + 66])[0]
                    if 2 <= ln <= 64 and d[k + 66] in (1, 2, 5):
                        names.append(d[k:k + ln - 2].decode("utf-16-le", "replace"))
                sect = fat[sect] if sect < len(fat) else 0xFFFFFFFE
                hops += 1
            return names
    except (OSError, struct.error, IndexError):
        return None


def _ole2(path, head):
    names = _ole2_names(path, head)
    if names is None:
        return None
    ns = set(names)
    if "WordDocument" in ns:
        return ("doc", ".doc", {".doc", ".dot", ".wps"})
    if "Workbook" in ns or "Book" in ns:
        return ("xls", ".xls", {".xls", ".xlt"})
    if "PowerPoint Document" in ns:
        return ("ppt", ".ppt", {".ppt", ".pps", ".pot"})
    if any(n.startswith("__substg1.0_") for n in names):
        return ("msg", ".msg", {".msg"})
    return ("ole2", None, _OLE)                       # a compound file of another kind


def _palm(b, size):
    """! @brief A Palm database (.pdb / .prc / .mobi): a NUL-terminated name, a printable
    type and creator, and record offsets that rise and stay inside the file."""
    if len(b) < 86 or b"\x00" not in b[:32] or not all(32 <= c < 127 for c in b[60:68]):
        return None
    n = struct.unpack(">H", b[76:78])[0]
    offs = [struct.unpack(">I", b[78 + 8 * k:82 + 8 * k])[0] for k in range(min(n, (len(b) - 78) // 8, 64))]
    if not offs or not (78 + 8 * n <= offs[0] < size) or offs != sorted(offs) or offs[-1] >= size:
        return None
    return _PALM.get(b[60:68]) or ("palm", ".pdb", {".pdb", ".prc", ".pqa"})


def _text(b):
    """! @brief The start of b decoded, when it is text (None for binary)."""
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return b[2:4096].decode("utf-16-le" if b[0] == 0xFF else "utf-16-be")
        except UnicodeDecodeError:
            return None
    chunk = b[:4096]
    if b"\x00" in chunk:
        # UTF-16 / UTF-32 without a byte order mark: the zero bytes fall in a pattern
        for enc, w in (("utf-32-le", 4), ("utf-32-be", 4), ("utf-16-le", 2), ("utf-16-be", 2)):
            try:
                t = chunk[:len(chunk) - len(chunk) % w].decode(enc)
            except UnicodeDecodeError:
                continue
            if t and all(ch.isprintable() or ch in "\t\r\n\f" for ch in t):
                return t
        return None
    for cut in range(4):                              # a character cut at the 4 KB edge
        try:
            return chunk[:len(chunk) - cut].decode("utf-8")
        except UnicodeDecodeError:
            continue
    # a legacy 8-bit encoding: text has no control bytes but tab, line ends and form feed
    if any(c < 32 and c not in (9, 10, 12, 13, 26) for c in chunk):
        return None
    return chunk.decode("latin-1")


def _text_kind(t):
    low = t.lstrip("﻿ \t\r\n")[:4096].lower()
    if "<fictionbook" in low:
        return ("fb2", ".fb2", {".fb2", ".xml", ".txt"})
    if low.startswith("{\\rtf"):
        return ("rtf", ".rtf", {".rtf"})
    if "<package" in low and "opf" in low:
        return ("opf", ".opf", {".opf", ".xml", ".txt"})
    if low.startswith("<!doctype html") or "<html" in low[:1024] or (
            low.startswith("<") and ("<body" in low or "<head" in low)):
        return ("html", ".html", {".html", ".htm", ".xhtml", ".txt", ".mht"})
    if low.startswith("<?xml"):
        return ("xml", ".xml", {".xml", ".xhtml", ".html", ".htm", ".opf", ".fb2", ".txt", ".ncx",
                                ".svg"})
    return ("text", ".txt", _TEXT)


def identify(path, declared_ext=""):
    """! @brief (fmt, ext, exts) of the document or text the file holds, or None."""
    b = _read(path)
    if len(b) < 4:
        return None
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    if _pdf(path, b, size):
        return ("pdf", ".pdf", {".pdf", ".ai"})
    if b[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        return _zip(path)
    if b[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return _ole2(path, b)
    if b[:4] == b"ITSF":
        return ("chm", ".chm", {".chm"})
    if b[:8] == b"ITOLITLS":
        return ("lit", ".lit", {".lit"})
    if b[:3] == b"TPZ" and b[3:4].isdigit():
        return ("topaz", ".azw1", {".azw1", ".tpz", ".azw"})
    if (b[:4] == b"CONT" and b[4:6] in (b"\x01\x00", b"\x02\x00")) or b[:8] == b"\xeaDRMION\xee":
        return ("kfx", ".kfx", {".kfx", ".azw", ".azw8"})
    if b[:6] == b"L\x00R\x00F\x00" or b[:4] == b"LRX\x00":
        return ("lrf", ".lrf", {".lrf", ".lrx"})
    found = _palm(b, size)
    if found:
        return found
    t = _text(b)
    if t is not None and t.strip():
        return _text_kind(t)
    return None