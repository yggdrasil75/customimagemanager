"""! @file
@brief book_index.py - books & comics side of the media manager.
=========================================================

Self-contained module in the same shape as music_index.py, so it bolts onto
manager.py without touching the image pipeline. manager.py owns the DB handle,
MEDIA_DIR and the OAI embedding client; this module owns everything that knows
what a *book* is.

WHY BOOKS ARE HARDER THAN AUDIO
-------------------------------
For music, ".mp3 means music" is true. For books it is emphatically not:

    .txt   is a book  OR  the tag sidecar this app writes next to every asset
    .htm(l) is a book OR  a saved webpage OR one chapter inside an unpacked epub
    .pdb   is a book  OR  a generic Palm database (contacts, memos, anything)
    .opf   is a book's *manifest*, not a book - the folder around it is the book
    .doc   is a book  OR  any other OLE2 compound document
    .pkg   is a book  OR  a macOS installer
    .cbz   is a comic OR  (very often) a RAR that someone renamed
    .pdf   is a book  OR  a comic OR a scanned receipt

So classification here is THREE layers, in this order:

  1. `ext_candidate()`  - is this extension even in the running? (cheap)
  2. `sniff()`          - what do the first bytes actually say? (cheap, decisive
                          for ~everything with a magic number)
  3. `classify()`       - context: what else is in this directory? Is there a
                          sibling asset with the same basename (-> sidecar)? A
                          sibling `mimetype`/`.opf`/`toc.ncx` (-> we're INSIDE an
                          unpacked book, so the folder is the unit, not us)? A
                          `foo_files/` dir (-> saved webpage)?

Anything the three layers cannot settle is NOT guessed. It lands in the
`book_triage` table with the reason, and the UI asks the human once. With
thousands of ao3 dumps and Kindle exports, a silent 2% misfile rate is worse
than a triage queue you can clear with two clicks.

READER MODEL
------------
Two render modes, because there are genuinely two kinds of book:

  - 'paged' - PDF and every cb* comic archive. The page IS an image. The reader
    asks for `/api/books/page/<n>` and gets a JPEG. This reuses the existing
    comic viewer's mental model. A PDF page also has its text (pdf_page_text): the
    reader lays it over the picture, and one section per page is stored for search.

  - 'flow'  - epub, txt, html, fb2, mobi/azw, docx, rtf, lit, chm, pdb... The page
    is a reader-side concept. We extract to sanitized HTML once, cache it as
    chapters, and the reader does its own pagination/columns/font sizing.

EXTRACTION BACKENDS
-------------------
Native Python first (pymupdf / rarfile / py7zr / docx_html.py / striprtf /
stdlib zipfile+tarfile), then Calibre's `ebook-convert` CLI as the
universal fallback for the long tail (.lit, .chm, .ceb, .kfx, .pdb, .azw*).
Nothing here is a hard dependency: every backend is imported lazily and a
missing one degrades to `status='needs_backend'` with a message naming what to
install, rather than an exception.

EMBEDDING SEARCH
----------------
A book is far too long for one vector. We chunk the extracted text (~1200 chars,
200 overlap), embed each chunk with the same OAI embedding model the images use,
and store them in `book_chunks`. Search then returns *passages*, and the book
score is the max over its chunks - so "the bit where they argue on the bridge"
finds the book AND the page.
"""
from __future__ import annotations

import os
import re
import struct
import zipfile
import tarfile
import hashlib
import subprocess
import threading
from collections import OrderedDict
import html as _html
import math
import xml.etree.ElementTree as ET
from html.parser import HTMLParser


import numpy as np
import shutil as _sh
import tempfile
from urllib.parse import quote as _quote, unquote as _unquote

from optional_deps import optional_import

from . import docx_html
# Format backends are optional; each extractor checks its flag and reports
# 'needs_backend' rather than failing the module.
fitz, _HAVE_FITZ = optional_import("pymupdf", quiet=True)   # PyMuPDF (new name)
if not _HAVE_FITZ:
    fitz, _HAVE_FITZ = optional_import("fitz")               # PyMuPDF < 1.24
rarfile, _HAVE_RARFILE = optional_import("rarfile")
py7zr, _HAVE_PY7ZR = optional_import("py7zr")
_rtf_to_text, _HAVE_STRIPRTF = optional_import("striprtf.striprtf", attr="rtf_to_text")
cv2, _HAVE_CV2 = optional_import("cv2")

COMIC_ARCHIVE_EXTS = {'.cbz', '.cbr', '.cb7', '.cbt', '.cba'}

UNAMBIGUOUS_BOOK_EXTS = {
    '.epub', '.mobi', '.azw', '.azw3', '.kf8', '.kfx', '.lit', '.fb2',
    '.lrf', '.lrx', '.chm', '.ceb', '.docx', '.rtf',
} | COMIC_ARCHIVE_EXTS

# Formats that are books *sometimes*. Each has a dedicated rule in classify().
#
# Two distinct flavours of ambiguity live here, and they must not be conflated:
#
#  - KIND-ambiguous: the file is definitely a document, we just don't yet know
#    whether it's a book, a comic, or scanned junk. It carries a reliable magic
#    signature, so it can be identified from its bytes alone; classify() only
#    refines the *kind* later. These are safe to accept from an uploader.
#
#  - SIGNATURE-ambiguous: the extension collides with something that isn't a
#    book at all (a tag sidecar, a webpage, a generic OLE2/Palm blob) AND has no
#    signature that distinguishes the book case. These can only be resolved with
#    directory context, so they must NOT be accepted blind on upload - only the
#    MEDIA_DIR walk, which can see that context, may classify them.
KIND_AMBIGUOUS_BOOK_EXTS = {
    '.pdf',      # book | comic | scanned junk    -> sniffable ('%PDF-'), kind TBD
    '.doc',      # book | any OLE2 compound file
}
SIGNATURE_AMBIGUOUS_BOOK_EXTS = {
    '.txt',      # book | this app's tag sidecar
    '.htm', '.html',  # book | webpage | epub innards
    '.pdb',      # book | any Palm database
    '.pkg',      # book | macOS installer
    '.opf',      # a book's manifest - the FOLDER is the book
}
AMBIGUOUS_BOOK_EXTS = KIND_AMBIGUOUS_BOOK_EXTS | SIGNATURE_AMBIGUOUS_BOOK_EXTS

BOOK_EXTS = UNAMBIGUOUS_BOOK_EXTS | AMBIGUOUS_BOOK_EXTS

# Book extensions accepted from an uploader: the unambiguous ones plus the
# kind-ambiguous ones (which are identifiable by content). Signature-ambiguous
# extensions are deliberately excluded - see above.
UPLOADABLE_BOOK_EXTS = UNAMBIGUOUS_BOOK_EXTS | KIND_AMBIGUOUS_BOOK_EXTS

# The core's shared media-type registry (host.media), bound in register(). It
# answers "is this a library asset" (a .txt sharing its basename is a tag
# sidecar, never a book) and "is this a page image", so stored formats chosen
# in Settings -> Media are recognised here without a second extension list.
_media = None

_encoding = None     # fn() -> the core "encoding" service (reads .7z on any py7zr)


def bind_encoding(getter):
    """! @brief How to reach the encoding service (a getter, bound in register())."""
    global _encoding
    _encoding = getter


def _read_7z(path: str, names) -> dict:
    """! @brief {name: bytes} of a .7z's members, via the encoding service ({} without it)."""
    svc = _encoding() if _encoding else None
    return svc.read_7z(path, names) if svc else {}


def bind_media(media):
    global _media
    _media = media

def _is_sidecar_owner(name: str) -> bool:
    return _media.is_library_file(name) and _media.kind(name) != 'book'

def _is_page_image(name: str) -> bool:
    return _media.is_image(name)

# Filenames that mark the directory we're standing in as the *insides* of an
# unpacked book. Any candidate found alongside these is a component, not a book.
_UNPACKED_BOOK_MARKERS = {
    'mimetype', 'container.xml', 'toc.ncx', 'content.opf', 'package.opf',
}

# Which reader a format uses.
PAGED_FORMATS = {'pdf', 'cbz', 'cbr', 'cb7', 'cbt', 'cba'}

# Chunking for embedding search.
CHUNK_CHARS = 1200
CHUNK_OVERLAP = 200
EMB_SIG_PREFIX = "bookchunk-v1"

## @property TEXT_REV
# Raised when books read by an older version have to be read again (book_routes.reread_stale).
TEXT_REV = 1
## @property META_REV
# Raised when the shelf rows of older versions have to be compared with their files again
# (book_routes._settle).
META_REV = 2
## @property NATIVE_FORMATS
# Formats whose text is read here, without Calibre.
NATIVE_FORMATS = {'epub', 'opf-folder', 'text', 'html', 'fb2', 'docx', 'rtf', 'pdf'}

_lock = threading.Lock()

def _ext(path: str) -> str:
    return os.path.splitext(path)[1].lower()

def ext_candidate(path: str) -> bool:
    """! @brief Layer 1: is this extension even in the running for being a book?"""
    return _ext(path) in BOOK_EXTS

# ==============================================================================
# 2. CONTENT SNIFFING
# ==============================================================================

# Palm PDB type+creator codes at offset 60..68. This is the ONLY thing that
# separates "a book" from "someone's 2003 address book" for .pdb/.prc/.pkg.
_PALM_BOOK_TYPES = {
    b'BOOKMOBI': 'mobi',      # Mobipocket / Kindle .mobi .azw .prc
    b'TEXtREAd': 'palmdoc',   # PalmDOC / AportisDoc
    b'PNRdPPrs': 'ereader',   # eReader (Peanut Press)
    b'DataPlkr': 'plucker',   # Plucker
    b'BVokBDIC': 'bdic',
    b'zTXTGPlm': 'ztxt',      # Weasel zTXT
}

def _read_head(path: str, n: int = 4096) -> bytes:
    try:
        with open(path, 'rb') as f:
            return f.read(n)
    except Exception:
        return b''

def _zip_names(path: str, limit: int = 400) -> list[str]:
    try:
        with zipfile.ZipFile(path) as z:
            return z.namelist()[:limit]
    except Exception:
        return []

def sniff(path: str) -> str | None:
    """! @brief Layer 2: what format do the BYTES say this is?

    Returns a canonical format id ('epub', 'pdf', 'mobi', 'cbz', 'zip', 'rar',
    'ole2', 'text', 'html', ...) or None if nothing matched. This never trusts the
    filename, which is the whole point - a .cbz holding a RAR reports 'rar', and
    a .pdb holding contacts reports 'palm-other' so classify() can reject it.
    """
    head = _read_head(path, 8192)
    if len(head) < 8:
        return None

    # -- magic numbers, most specific first ------------------------------------
    if head[:5] == b'%PDF-':
        return 'pdf'
    if head[:4] == b'ITSF':
        return 'chm'
    if head[:8] == b'ITOLITLS':
        return 'lit'
    if head[:4] in (b'Rar!', b'\x52\x61\x72\x21'):
        return 'rar'
    if head[:6] == b'7z\xbc\xaf\x27\x1c':
        return '7z'
    if head[:7] == b'**ACE**' or head[7:14] == b'**ACE**':
        return 'ace'
    if head[:4] == b'{\\rt':
        return 'rtf'
    if head[:8] == b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1':
        return 'ole2'                      # .doc, and a hundred other things
    if head[:4] == b'CONT' or head[:8] == b'\xeaDRMION\xee':
        return 'kfx'
    if head[:4] == b'LRX\x00' or head[:8].startswith(b'L\x00R\x00F'):
        return 'lrf'
    if head[:8] == b'\x4c\x00\x00\x00\x42\x4f\x4f\x4b':   # BBeB "LRF"
        return 'lrf'
    if head[:4] == b'CEBX' or head[:4] == b'\x43\x45\x42\x58':
        return 'ceb'

    # tar (comic .cbt) - magic lives at offset 257
    if len(head) > 262 and head[257:262] == b'ustar':
        return 'tar'

    # -- Palm database family (.pdb .prc .mobi .azw .pkg) ----------------------
    # 32-byte name, then attrs/version/dates..., type at 60, creator at 64.
    if len(head) >= 68:
        tc = head[60:68]
        if tc in _PALM_BOOK_TYPES:
            return _PALM_BOOK_TYPES[tc]
        # Looks structurally like a PDB (printable type/creator) but isn't a
        # book type -> say so explicitly so classify() can reject with a reason.
        # (not a zip: a stored zip whose first member is text - a .cbz with
        # ComicInfo.xml first - has printable bytes there too)
        if all(32 <= b < 127 for b in tc) and head[0] not in (0, 32) and head[:4] != b'PK\x03\x04':
            return 'palm-other'

    # -- ZIP-based: epub vs cbz vs docx vs plain zip ---------------------------
    if head[:2] == b'PK':
        try:
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
                nameset = set(names)
                if 'mimetype' in nameset:
                    try:
                        mt = z.read('mimetype').strip()
                        if mt == b'application/epub+zip':
                            return 'epub'
                    except Exception:
                        pass
                if 'word/document.xml' in nameset:
                    return 'docx'
                if any(n.lower().endswith('.opf') for n in names):
                    return 'epub'            # epub missing its mimetype entry
                imgs = sum(1 for n in names
                           if _is_page_image(n) and not n.endswith('/'))
                real = sum(1 for n in names if not n.endswith('/'))
                if real and imgs / real >= 0.8 and imgs >= 3:
                    return 'cbz'
                return 'zip'
        except Exception:
            return 'zip'

    # -- XML-ish: fb2 vs xhtml vs opf ------------------------------------------
    probe = head[:4096].lstrip(b'\xef\xbb\xbf').lstrip()
    low = probe[:2048].lower()
    if low.startswith(b'<?xml') or low.startswith(b'<'):
        if b'<fictionbook' in low:
            return 'fb2'
        if b'<package' in low and b'opf' in low:
            return 'opf'
        if b'<html' in low or b'<!doctype html' in low or b'<head' in low:
            return 'html'
        return 'xml'

    # -- plain text (heuristic: mostly printable, decodes as utf-8/latin-1) ----
    if _looks_like_text(head):
        return 'text'
    return None

def _looks_like_text(buf: bytes) -> bool:
    if not buf:
        return False
    if b'\x00' in buf[:1024]:
        return False
    try:
        buf.decode('utf-8')
        return True
    except UnicodeDecodeError:
        pass
    printable = sum(1 for b in buf if 9 <= b <= 13 or 32 <= b < 127 or b >= 160)
    return printable / len(buf) > 0.90

# ==============================================================================
# 3. CONTEXTUAL CLASSIFICATION
# ==============================================================================

class Verdict:
    """! @brief Result of classify(). `status` is one of:

      'book'     - index it. `fmt` is the canonical format, `kind` book|comic.
      'sidecar'  - this app's own metadata file. Skip silently.
      'part'     - a component of a book that lives elsewhere (a chapter inside
                   an unpacked epub, a page inside a comic folder). Skip.
      'skip'     - confidently not a book (Palm address book, installer, ...).
      'triage'   - could be a book; we won't guess. Ask the human.
    """
    __slots__ = ('status', 'fmt', 'kind', 'reason', 'confidence')

    def __init__(self, status, fmt=None, kind=None, reason='', confidence=1.0):
        self.status = status
        self.fmt = fmt
        self.kind = kind
        self.reason = reason
        self.confidence = confidence

    def __repr__(self):
        return f"<Verdict {self.status} fmt={self.fmt} kind={self.kind} {self.reason!r}>"

    def as_dict(self):
        return {'status': self.status, 'fmt': self.fmt, 'kind': self.kind,
                'reason': self.reason, 'confidence': self.confidence}

def _dir_context(abs_path: str) -> dict:
    """! @brief Everything classify() needs to know about the file's neighbourhood.

    Computed once per directory by the caller when scanning in bulk (see
    `walk_candidates`), because os.listdir per file on a 50k-file library is the
    difference between a 20-second scan and a 10-minute one.
    """
    d = os.path.dirname(abs_path)
    try:
        entries = os.listdir(d)
    except OSError:
        entries = []
    files, dirs = set(), set()
    for e in entries:
        (dirs if os.path.isdir(os.path.join(d, e)) else files).add(e)
    return _context_from_listing(files, dirs)

def _context_from_listing(files: set, dirs: set) -> dict:
    lower_files = {f.lower() for f in files}
    return {
        'files': files,
        'lower_files': lower_files,
        'dirs': dirs,
        'lower_dirs': {d.lower() for d in dirs},
        # basenames of real library assets, for the .txt sidecar test
        'asset_stems': {os.path.splitext(f)[0]
                        for f in files if _is_sidecar_owner(f)},
        'unpacked_marker': bool(lower_files & _UNPACKED_BOOK_MARKERS),
        'page_images': sum(1 for f in files if _is_page_image(f)),
    }

def classify(abs_path: str, ctx: dict | None = None) -> Verdict:
    """! @brief Layer 3. The single entry point the indexer calls per candidate file."""
    ext = _ext(abs_path)
    name = os.path.basename(abs_path)
    stem = os.path.splitext(name)[0]

    if ext not in BOOK_EXTS:
        return Verdict('skip', reason='extension not a book candidate')

    if ctx is None:
        ctx = _dir_context(abs_path)

    # -- Rule 0: are we standing inside an unpacked book? ----------------------
    # An extracted epub is a directory of .html + .opf + .ncx. Every one of those
    # .html files is a *chapter*, not a book. The .opf is what represents it.
    if ctx['unpacked_marker'] and ext in ('.htm', '.html', '.txt', '.xml'):
        return Verdict('part', reason='component of an unpacked book '
                                      '(sibling mimetype/opf/toc.ncx)')

    fmt = sniff(abs_path)

    # -- Rule 1: .txt - book or this app's tag sidecar? ------------------------
    if ext == '.txt':
        return _classify_txt(abs_path, stem, ctx)

    # -- Rule 2: .htm(l) - book, saved webpage, or epub innards? ---------------
    if ext in ('.htm', '.html'):
        return _classify_html(abs_path, stem, ctx, fmt)

    # -- Rule 3: .opf - the manifest represents its folder ---------------------
    if ext == '.opf':
        # Only treat it as the book if the folder actually holds content.
        if ctx['unpacked_marker'] or any(_ext(f) in ('.htm', '.html', '.xhtml')
                                         for f in ctx['files']):
            return Verdict('book', 'opf-folder', 'book',
                           'manifest of an unpacked book; folder is the unit')
        if any(_ext(f) in UNAMBIGUOUS_BOOK_EXTS or _ext(f) == '.pdf' for f in ctx['files']):
            # calibre's metadata.opf: the metadata of the book file(s) beside it
            return Verdict('part', 'opf', 'book', 'metadata of the book beside it (calibre)')
        return Verdict('triage', 'opf', 'book',
                       'stray .opf with no content beside it')

    # -- Rule 4: Palm-family containers (.pdb, .pkg) ---------------------------
    if ext in ('.pdb', '.pkg'):
        if fmt in ('mobi', 'palmdoc', 'ereader', 'plucker', 'ztxt'):
            return Verdict('book', fmt, 'book', f'Palm type code says {fmt}')
        if fmt == 'palm-other':
            return Verdict('skip', reason='Palm database, but not a book type')
        if fmt == 'bdic':
            return Verdict('skip', reason='Palm dictionary, not a book')
        return Verdict('triage', fmt, 'book',
                       f'{ext} with unrecognised content ({fmt or "unknown"})')

    # -- Rule 5: .doc - OLE2 could be anything ---------------------------------
    if ext == '.doc':
        if fmt == 'ole2':
            if _ole2_has_word_stream(abs_path):
                return Verdict('book', 'doc', 'book', 'OLE2 with WordDocument stream')
            return Verdict('triage', 'ole2', 'book',
                           'OLE2 compound file with no WordDocument stream')
        if fmt == 'rtf':
            return Verdict('book', 'rtf', 'book', '.doc that is really RTF')
        if fmt in ('text', 'html', 'docx'):
            return Verdict('book', fmt, 'book', f'.doc that is really {fmt}')
        return Verdict('triage', fmt, 'book', 'unrecognised .doc content')

    # -- Rule 6: comic archives - trust the CONTENT for the container ----------
    if ext in COMIC_ARCHIVE_EXTS:
        real = {'zip': 'cbz', 'cbz': 'cbz', 'rar': 'cbr', '7z': 'cb7',
                'tar': 'cbt', 'ace': 'cba'}.get(fmt or '')
        if real:
            declared = ext.lstrip('.')
            note = '' if real == declared else f' (declared .{declared}, really {fmt})'
            return Verdict('book', real, 'comic', f'comic archive{note}')
        if fmt == 'epub':
            return Verdict('book', 'epub', 'comic', 'epub-packaged comic')
        return Verdict('triage', fmt, 'comic',
                       f'comic extension but content sniffs as {fmt or "unknown"}')

    # -- Rule 7: PDF - book or comic? ------------------------------------------
    if ext == '.pdf':
        if fmt != 'pdf':
            return Verdict('triage', fmt, 'book', 'named .pdf but not a PDF')
        return Verdict('book', 'pdf', 'book', 'PDF')   # kind refined at index time

    # -- Rule 8: everything left is an unambiguous extension -------------------
    canonical = {
        '.epub': 'epub', '.mobi': 'mobi', '.azw': 'mobi', '.azw3': 'azw3',
        '.kf8': 'azw3', '.kfx': 'kfx', '.lit': 'lit', '.fb2': 'fb2',
        '.lrf': 'lrf', '.lrx': 'lrf', '.chm': 'chm', '.ceb': 'ceb',
        '.docx': 'docx', '.rtf': 'rtf',
    }.get(ext)
    if canonical:
        # Sniff disagreeing is worth a note but not a rejection - several of
        # these (.lrx, .ceb, .kfx) have poorly documented magic.
        if fmt and fmt not in (canonical, 'zip', 'xml', None):
            if fmt in ('rar', '7z', 'ole2') and canonical in ('epub', 'docx'):
                return Verdict('triage', fmt, 'book',
                               f'.{ext.lstrip(".")} but content is {fmt}')
        if canonical not in NATIVE_FORMATS and fmt in NATIVE_FORMATS - {'opf-folder', 'text'}:
            return Verdict('book', fmt, 'book', f'{ext} that is really {fmt}')
        if canonical == 'epub' and epub_is_comic(abs_path):
            # a comic packed as an epub (calibre's comic output, a fixed-layout manga):
            # every page is a picture, so it reads page by page like a .cbz
            return Verdict('book', 'epub', 'comic', 'image-only epub (a comic)')
        return Verdict('book', canonical, 'book', f'{canonical} by extension')

    return Verdict('triage', fmt, 'book', 'unclassified')

def _classify_txt(abs_path: str, stem: str, ctx: dict) -> Verdict:
    """! @brief .txt is the nastiest case: this app writes tag sidecars as .txt.

    Tests, in order of decisiveness:
      1. A sibling library asset with the same stem  -> sidecar. Definitive.
      2. Tiny file                                   -> sidecar-shaped.
      3. Content shape: one line of comma-separated short tokens with no
         sentence punctuation is a tag list, not prose.
      4. Otherwise: prose. It's a book.
    """
    if stem in ctx['asset_stems']:
        return Verdict('sidecar', reason='tag sidecar for a library asset '
                                         'with the same basename')
    try:
        size = os.path.getsize(abs_path)
    except OSError:
        return Verdict('skip', reason='unreadable')

    if size < 512:
        return Verdict('sidecar', reason=f'{size} B - too small to be a book')

    head = _read_head(abs_path, 8192)
    if not _looks_like_text(head):
        return Verdict('skip', reason='.txt that is not text')

    try:
        text = head.decode('utf-8', 'replace')
    except Exception:
        text = ''

    stripped = text.strip()
    first_block = stripped.split('\n\n', 1)[0]
    # A tag sidecar: few/no newlines, comma-heavy, no sentence enders.
    if size < 4096:
        commas = first_block.count(',')
        newlines = stripped.count('\n')
        sentence_enders = len(re.findall(r'[.!?]["\')\]]?\s', stripped))
        if commas >= 3 and newlines <= 2 and sentence_enders == 0:
            return Verdict('sidecar',
                           reason='single comma-separated line with no prose')
        return Verdict('triage', 'text', 'book',
                       f'{size} B .txt - short enough to be either')

    # Real prose: sentences, paragraphs, plausible word length.
    words = re.findall(r"[A-Za-z']+", text)
    if len(words) < 50:
        return Verdict('triage', 'text', 'book', 'too few words to be sure')
    return Verdict('book', 'text', 'book', f'{size} B of prose')

def _classify_html(abs_path: str, stem: str, ctx: dict, fmt: str | None) -> Verdict:
    """! @brief .htm(l): standalone story (very common for ao3/ffn downloads), a saved
    webpage, or a chapter inside an unpacked epub."""
    # Saved-webpage marker: Chrome/IE write `Foo.html` + `Foo_files/`.
    for suffix in ('_files', '.files', '_arquivos', '-Dateien'):
        if (stem + suffix).lower() in ctx['lower_dirs']:
            return Verdict('skip', reason=f'saved webpage (sibling {stem}{suffix}/)')

    if stem in ctx['asset_stems']:
        return Verdict('part', reason='html beside a same-named library asset')

    try:
        size = os.path.getsize(abs_path)
    except OSError:
        return Verdict('skip', reason='unreadable')

    head = _read_head(abs_path, 65536)
    low = head.lower()

    # Positive markers for the ebook-ish HTML people actually archive.
    if b'archiveofourown.org' in low or b'fanfiction.net' in low:
        return Verdict('book', 'html', 'book', 'fanfiction archive export')
    if b'<meta name="generator" content="calibre' in low:
        return Verdict('book', 'html', 'book', 'calibre-generated HTML')
    if b'epub:type' in low or b'application/xhtml+xml' in low and ctx['unpacked_marker']:
        return Verdict('part', reason='xhtml chapter of an unpacked epub')

    # Navigation-heavy HTML with little text is a webpage, not a book.
    text_len = len(_strip_tags(head.decode('utf-8', 'replace')))
    link_count = low.count(b'<a ')
    if size < 8192 and text_len < 1500:
        return Verdict('skip', reason='small HTML with little text - a webpage')
    if link_count > 60 and text_len < 4000:
        return Verdict('skip', reason='link-dense HTML - an index page')
    if text_len > 6000:
        return Verdict('book', 'html', 'book', f'{text_len} chars of body text')
    return Verdict('triage', 'html', 'book',
                   f'{text_len} chars of text, {link_count} links - ambiguous')

def _ole2_has_word_stream(path: str) -> bool:
    """! @brief Cheap check for a WordDocument stream in an OLE2 compound file.

    A full CFB directory walk needs a parser; the stream NAME is stored as
    UTF-16LE in the directory sector, so scanning the first 64 KB for the
    encoded literal is both correct in practice and effectively free.
    """
    head = _read_head(path, 65536)
    return b'W\x00o\x00r\x00d\x00D\x00o\x00c\x00u\x00m\x00e\x00n\x00t\x00' in head

# ==============================================================================
# 4. SCHEMA
# ==============================================================================

def ensure_tables(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS books (
            rel_path     TEXT PRIMARY KEY,
            mtime        REAL,
            size         INTEGER,
            fmt          TEXT,            -- epub | pdf | cbz | mobi | text | ...
            kind         TEXT,            -- 'book' | 'comic'
            reader       TEXT,            -- 'flow' | 'paged'
            -- editable metadata --
            title        TEXT DEFAULT '',
            sort_title   TEXT DEFAULT '',
            authors      TEXT DEFAULT '[]',   -- JSON list
            series       TEXT DEFAULT '',
            series_index REAL,
            publisher    TEXT DEFAULT '',
            published    TEXT DEFAULT '',
            language     TEXT DEFAULT '',
            isbn         TEXT DEFAULT '',
            identifiers  TEXT DEFAULT '{}',   -- JSON dict (asin, ao3, goodreads...)
            description  TEXT DEFAULT '',
            subjects     TEXT DEFAULT '[]',   -- JSON list (publisher's own)
            tags         TEXT DEFAULT '[]',   -- unused: tags are the tagging module's (old DBs keep it)
            rating       INTEGER DEFAULT 0,
            -- derived --
            page_count   INTEGER,
            word_count   INTEGER,
            cover        TEXT DEFAULT '',     -- rel path under .bookcache/
            text_status  TEXT DEFAULT 'pending',
                         -- pending | ok | needs_backend | failed | unsupported
            text_error   TEXT DEFAULT '',
            emb_status   TEXT DEFAULT 'pending',
            sha256       TEXT,                -- content hash, filled lazily
                         -- Not computed at index time: hashing 3000 books would
                         -- add minutes to a scan for a check most people never
                         -- trigger. Filled on demand by book_routes.sha_exists.
            source       TEXT DEFAULT '',     -- ao3 | kindle | gutenberg | ...
            added        REAL,
            indexed      REAL,
            text_rev     INTEGER DEFAULT 0,
            meta_rev     INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_books_sha ON books(sha256);
        CREATE INDEX IF NOT EXISTS idx_books_series ON books(series);
        CREATE INDEX IF NOT EXISTS idx_books_kind   ON books(kind);
        CREATE INDEX IF NOT EXISTS idx_books_title  ON books(sort_title);

        -- One row per author per book, so "browse by author" is an index scan
        -- rather than a JSON LIKE over the whole table.
        CREATE TABLE IF NOT EXISTS book_authors (
            rel_path TEXT,
            author   TEXT,
            PRIMARY KEY (rel_path, author)
        );
        CREATE INDEX IF NOT EXISTS idx_bauthor ON book_authors(author);

        -- Extracted, sanitized reading text. One row per chapter/section for
        -- 'flow' books; 'paged' books render on demand and store nothing here.
        CREATE TABLE IF NOT EXISTS book_sections (
            rel_path TEXT,
            idx      INTEGER,
            title    TEXT DEFAULT '',
            html     TEXT,
            chars    INTEGER,
            PRIMARY KEY (rel_path, idx)
        );

        -- Passage-level embeddings. Search returns passages; a book's score is
        -- the max over its chunks.
        CREATE TABLE IF NOT EXISTS book_chunks (
            rel_path TEXT,
            idx      INTEGER,
            section  INTEGER,
            offset   INTEGER,
            text     TEXT,
            emb      BLOB,
            emb_sig  TEXT,
            PRIMARY KEY (rel_path, idx)
        );
        CREATE INDEX IF NOT EXISTS idx_bchunk_sig ON book_chunks(emb_sig);

        -- Per-user reading position. `locator` is section+char for flow books,
        -- page number for paged ones.
        CREATE TABLE IF NOT EXISTS book_progress (
            rel_path TEXT,
            user     TEXT DEFAULT '',
            locator  TEXT DEFAULT '',
            percent  REAL DEFAULT 0,
            updated  REAL,
            PRIMARY KEY (rel_path, user)
        );

        CREATE TABLE IF NOT EXISTS book_bookmarks (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            rel_path TEXT,
            user     TEXT DEFAULT '',
            locator  TEXT DEFAULT '',
            label    TEXT DEFAULT '',
            note     TEXT DEFAULT '',
            created  REAL
        );
        CREATE INDEX IF NOT EXISTS idx_bmark ON book_bookmarks(rel_path);

        -- Per-page comic analysis: panel boxes and OCR text. Only paged books
        -- get rows here, and only once someone asks for the analysis - a
        -- library of 300 volumes is ~60k pages and detecting them all up front
        -- would be hours of work nobody requested.
        --
        -- `panels` and `lines` are JSON. Boxes are normalised (cx,cy,w,h), the
        -- same convention MWG regions use on the image side, so a panel can be
        -- drawn by the same overlay code without conversion. `text` is the
        -- flattened reading-order transcript, kept denormalised because that is
        -- what search and the LLM want and rebuilding it from `lines` on every
        -- read would mean re-running the ordering logic in two places.
        CREATE TABLE IF NOT EXISTS book_pages (
            rel_path  TEXT,
            page      INTEGER,
            w         INTEGER,          -- source page size, for overlay scaling
            h         INTEGER,
            panels    TEXT DEFAULT '[]',
            lines     TEXT DEFAULT '[]',
            text      TEXT DEFAULT '',
            panel_src TEXT DEFAULT '',  -- model | contour | contour+split | xycut | page
            engine    TEXT DEFAULT '',  -- which OCR engine produced `lines`
            rtl       INTEGER DEFAULT 0,
            updated   REAL,
            PRIMARY KEY (rel_path, page)
        );
        CREATE INDEX IF NOT EXISTS idx_bpage_path ON book_pages(rel_path);

        -- Covers this app drew (book_cover.STYLE): redrawn when the style changes.
        CREATE TABLE IF NOT EXISTS book_cover_style (
            rel_path TEXT PRIMARY KEY,
            style    INTEGER,
            ours     INTEGER DEFAULT 1      -- 0: checked, the book has its own cover
        );

        -- The triage queue: files we refused to guess about. `decision` is
        -- NULL until a human answers; then 'book' or 'not_book'.
        CREATE TABLE IF NOT EXISTS book_triage (
            rel_path TEXT PRIMARY KEY,
            ext      TEXT,
            sniffed  TEXT,
            reason   TEXT,
            size     INTEGER,
            preview  TEXT,          -- first ~400 chars, for the human to judge
            decision TEXT,
            decided  REAL,
            created  REAL
        );
    """)
    if "text_rev" not in {r[1] for r in db.execute("PRAGMA table_info(books)")}:
        db.execute("ALTER TABLE books ADD COLUMN text_rev INTEGER DEFAULT 0")
    if "meta_rev" not in {r[1] for r in db.execute("PRAGMA table_info(books)")}:
        db.execute("ALTER TABLE books ADD COLUMN meta_rev INTEGER DEFAULT 0")
    # A PDF is a book: PDFs shelved as comics by an older text-amount guess open in
    # the book reader again (its paged mode has fit width / height and spreads).
    db.execute("UPDATE books SET kind='book' WHERE fmt='pdf' AND kind='comic'")
    db.commit()

# ==============================================================================
# 5. WALKING
# ==============================================================================

def walk_candidates(media_dir: str):
    """! @brief Yield (rel_path, abs_path, Verdict) for every book candidate under
    `media_dir`, as absolute paths whatever `media_dir` is given as. Directory context is
    computed once per directory."""
    media_dir = os.path.abspath(media_dir)
    for root, dirs, files in os.walk(media_dir):
        base = os.path.basename(root)
        if base.startswith('.'):
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if not d.startswith('.')]

        fileset = set(files)
        ctx = _context_from_listing(fileset, set(dirs))

        # A directory that IS an unpacked book yields one entry (its .opf), not
        # one per chapter - classify() enforces that via the 'part' verdict.
        for f in files:
            if not ext_candidate(f):
                continue
            ap = os.path.join(root, f)
            rp = os.path.relpath(ap, media_dir).replace('\\', '/')
            try:
                v = classify(ap, ctx)
            except Exception as e:
                v = Verdict('triage', None, 'book', f'classify error: {e}')
            yield rp, ap, v

# ==============================================================================
# 6. METADATA EXTRACTION
# ==============================================================================

# A book file's own metadata (OPF, PDF Info + XMP, FB2, DOCX, HTML, ComicInfo, the
# XMP sidecar) is read and written by the book_metadata module; this section adds
# what the library itself works out (page counts and covers of comic archives, a
# title / author from the file name, where the book came from).

_book_metadata = None    # fn() -> the book_metadata service (bound in register())


def bind_book_metadata(getter):
    """! @brief How to reach the book_metadata service (a getter, bound in register())."""
    global _book_metadata
    _book_metadata = getter


def book_metadata():
    """! @brief The book_metadata service, or None."""
    try:
        return _book_metadata() if _book_metadata else None
    except Exception:
        return None


_EMPTY_META = {
    'title': '', 'authors': [], 'series': '', 'series_index': None,
    'publisher': '', 'published': '', 'language': '', 'isbn': '',
    'identifiers': {}, 'description': '', 'subjects': [],
    'page_count': None, 'cover_bytes': None, 'source': '', 'rating': None,
}


def read_metadata(abs_path: str, fmt: str) -> dict:
    """! @brief The book's metadata as the shelf indexes it: what the file says (the
    book_metadata service), the pages and cover of a comic archive, and a title /
    author / source guessed from the path where the file says nothing ("guessed" names
    those fields). Never raises."""
    svc = book_metadata()
    meta = None
    if svc is not None:
        try:
            meta = svc.read(abs_path, fmt=fmt)
        except Exception:
            meta = None
    if meta is None:
        meta = dict(_EMPTY_META, identifiers={}, authors=[], subjects=[])
    if fmt in COMIC_FORMATS:
        try:
            pages = comic_page_names(abs_path, fmt)
            meta['page_count'] = len(pages)
            if pages and not meta.get('cover_bytes'):
                meta['cover_bytes'] = comic_page_bytes(abs_path, fmt, pages[0])
        except Exception:
            pass

    guess = guessed_fields(abs_path)
    meta['guessed'] = [k for k in ('title', 'authors', 'source') if not meta[k]]
    for k, v in guess.items():
        if not meta[k]:
            meta[k] = v
    if not meta['source']:
        meta['source'] = _guess_source(abs_path, meta)
    return meta


def guessed_fields(path: str) -> dict:
    """! @brief The title and authors a book's file name suggests."""
    author = _author_from_filename(path)
    return {'title': _title_from_filename(path), 'authors': [author] if author else []}


def embedded_metadata(abs_path: str, fmt: str) -> list[dict]:
    """! @brief The metadata the FILE carries, listed raw ([{group, key, value}]), from
    the book_metadata service; [] without it."""
    svc = book_metadata()
    try:
        return svc.embedded(abs_path, fmt=fmt) if svc is not None else []
    except Exception:
        return []


def _title_from_filename(path: str) -> str:
    stem = os.path.splitext(os.path.basename(path))[0]
    # "Author - Title (Series 03)" and "Title - Author" are both everywhere.
    stem = re.sub(r'\s*[\[(]\s*(z-?lib|libgen|epub|retail|v\d+)[^)\]]*[\])]', '',
                  stem, flags=re.I)
    if ' - ' in stem:
        left, right = stem.split(' - ', 1)
        # Heuristic: the side with fewer words and a comma is the author.
        if ',' in left and len(left.split()) <= 4:
            return right.strip()
    return stem.replace('_', ' ').strip()

def _author_from_filename(path: str) -> str:
    stem = os.path.splitext(os.path.basename(path))[0]
    if ' - ' in stem:
        left, right = stem.split(' - ', 1)
        if ',' in left and len(left.split()) <= 4:
            return left.strip()
    return ''

## @property GUESSED_SOURCES
# What _guess_source answers.
GUESSED_SOURCES = ('ao3', 'kindle', 'gutenberg', 'google-play', 'ffn')


def _guess_source(path: str, meta: dict) -> str:
    p = path.lower()
    ids = meta.get('identifiers') or {}
    if 'ao3' in ids or 'archiveofourown' in p or '/ao3/' in p:
        return 'ao3'
    if 'asin' in ids or 'kindle' in p or 'azw' in p:
        return 'kindle'
    if 'gutenberg' in p or 'pg' in ids:
        return 'gutenberg'
    if 'google' in p and 'play' in p:
        return 'google-play'
    if 'fanfiction' in p or 'ffn' in p:
        return 'ffn'
    return ''


## @brief Format ids of comic archives (their pages are read here).
COMIC_FORMATS = ('cbz', 'cbr', 'cb7', 'cbt', 'cba')

_OPF = '{http://www.idpf.org/2007/opf}'


def _epub_opf_name(z: zipfile.ZipFile) -> str | None:
    """! @brief The OPF package document's path inside an EPUB zip."""
    try:
        container = ET.fromstring(z.read("META-INF/container.xml"))
        for rf in container.iter():
            if rf.tag.endswith("rootfile") and rf.get("full-path"):
                return rf.get("full-path")
    except Exception:
        pass
    return next((n for n in z.namelist() if n.lower().endswith(".opf")), None)


def _zip_join(base, href, z) -> str | None:
    """! @brief A manifest href resolved against the OPF's folder, as a zip member name."""
    if not href:
        return None
    cand = os.path.normpath(os.path.join(base, href)).replace('\\', '/')
    names = set(z.namelist())
    if cand in names:
        return cand
    if href in names:
        return href
    return None


def _open_pdf(path):
    """! @brief The PDF opened with PyMuPDF, or None."""
    if not _HAVE_FITZ:
        return None
    try:
        return fitz.open(path)
    except Exception:
        return None


# -- comic archives ------------------------------------------------------------
def comic_page_names(abs_path: str, fmt: str) -> list[str]:
    """! @brief Sorted list of page entry names inside a comic archive. Natural sort, so
    page2 < page10 - the single most common complaint about comic readers."""
    names = []
    try:
        if fmt == 'cbz':
            with zipfile.ZipFile(abs_path) as z:
                names = [n for n in z.namelist() if not n.endswith('/')]
        elif fmt == 'cbt':
            with tarfile.open(abs_path) as t:
                names = [m.name for m in t.getmembers() if m.isfile()]
        elif fmt == 'cbr':
            with rarfile.RarFile(abs_path) as r:
                names = [i.filename for i in r.infolist() if not i.isdir()]
        elif fmt == 'cb7':
            with py7zr.SevenZipFile(abs_path) as s:
                names = [n for n in s.getnames()]
        elif fmt == 'cba':
            return []          # ACE has no maintained Python reader; needs unace
        elif fmt == 'epub':
            return epub_page_images(abs_path)   # reading order, not name order
    except Exception:
        return []
    names = [n for n in names
             if _is_page_image(n) and not os.path.basename(n).startswith('.')]
    return sorted(names, key=_natural_key)

def _natural_key(s: str):
    return [int(t) if t.isdigit() else t.lower()
            for t in re.split(r'(\d+)', s)]

def comic_page_bytes(abs_path: str, fmt: str, name: str) -> bytes | None:
    try:
        if fmt in ('cbz', 'epub'):
            with zipfile.ZipFile(abs_path) as z:
                return z.read(name)
        if fmt == 'cbt':
            with tarfile.open(abs_path) as t:
                f = t.extractfile(name)
                return f.read() if f else None
        if fmt == 'cbr':
            with rarfile.RarFile(abs_path) as r:
                return r.read(name)
        if fmt == 'cb7':
            return _read_7z(abs_path, [name]).get(name)
    except Exception:
        return None
    return None

# ==============================================================================
# 7. TEXT EXTRACTION -> SECTIONS
# ==============================================================================

# -- epubs made of pictures ----------------------------------------------------
# <img src>, and the <svg><image xlink:href> wrapper calibre's comic output uses
_IMG_REF = re.compile(r'<(?:img|image)\b[^>]*?\s(?:src|xlink:href|href)\s*=\s*(["\'])(.*?)\1',
                      re.I | re.S)
_SVG_BLOCK = re.compile(r'<svg\b.*?</svg>', re.I | re.S)


def _epub_spine(z: zipfile.ZipFile) -> list[str]:
    """! @brief The epub's content documents (zip names) in reading order: the OPF spine,
    else every (x)html file in natural order."""
    order = []
    opf = _epub_opf_name(z)
    if opf:
        try:
            root = ET.fromstring(z.read(opf))
            base = os.path.dirname(opf)
            manifest = {el.get('id'): el.get('href')
                        for el in root.iter() if el.tag == _OPF + 'item'}
            for el in root.iter():
                if el.tag == _OPF + 'itemref':
                    h = manifest.get(el.get('idref')) or ''
                    j = _zip_join(base, _unquote(h), z) or _zip_join(base, h, z)
                    if j and j not in order:
                        order.append(j)
        except Exception:
            order = []
    if not order:
        order = sorted((n for n in z.namelist() if _ext(n) in ('.html', '.xhtml', '.htm')),
                       key=_natural_key)
    return order


def _epub_ref(z: zipfile.ZipFile, doc: str, href: str) -> str | None:
    """! @brief The zip name an image reference in content document `doc` points at."""
    href = _html.unescape(href or '').split('#', 1)[0].strip()
    if not href or href.lower().startswith(('data:', 'http:', 'https:', '//')):
        return None
    base = os.path.dirname(doc)
    return _zip_join(base, _unquote(href), z) or _zip_join(base, href, z)


def _doc_images(z: zipfile.ZipFile, doc: str, raw: str) -> list[str]:
    out = []
    for _q, href in _IMG_REF.findall(raw):
        j = _epub_ref(z, doc, href)
        if j and _is_page_image(j) and j not in out:
            out.append(j)
    return out


def _read_doc(z: zipfile.ZipFile, name: str) -> str:
    try:
        return z.read(name).decode('utf-8', 'replace')
    except Exception:
        return ''


def epub_is_comic(abs_path: str) -> bool:
    """! @brief True when an epub's pages are pictures with (almost) no text: a comic
    converted by calibre, a fixed-layout manga. A sample of the spine decides, so a
    big novel costs a few small reads."""
    try:
        with zipfile.ZipFile(abs_path) as z:
            # an epub may say what it is: <meta name="cim:kind" content="book"/> keeps
            # picture-heavy pages whose HTML matters (text around the art, layouts
            # that break out of the panel) in the flowing reader
            for n in z.namelist():
                if n.lower().endswith(".opf"):
                    m = re.search(rb'<meta[^>]+name=["\']cim:kind["\'][^>]+content=["\'](\w+)', z.read(n))
                    if m:
                        return m.group(1).lower() == b"comic"
                    break
            spine = _epub_spine(z)
            if len(spine) < 2:
                return False
            if len(spine) <= 12:
                sample = spine
            else:
                step = len(spine) / 6
                sample = list(dict.fromkeys(spine[:6] + [spine[int(i * step)] for i in range(6)]))
            pictures = 0
            for doc in sample:
                raw = _read_doc(z, doc)
                text = _strip_tags(_SVG_BLOCK.sub(' ', _body_of(raw)))
                if len(text) >= 200:
                    return False        # a page of prose: a book, even if illustrated
                if _doc_images(z, doc, raw) and len(text) < 80:
                    pictures += 1
            return pictures >= 2 and pictures >= 0.6 * len(sample)
    except Exception:
        return False


def epub_page_images(abs_path: str) -> list[str]:
    """! @brief The pictures of an image epub in reading order (each spine document's
    images); every image in the zip, naturally sorted, when the spine names none."""
    with zipfile.ZipFile(abs_path) as z:
        out = []
        for doc in _epub_spine(z):
            for j in _doc_images(z, doc, _read_doc(z, doc)):
                if j not in out:
                    out.append(j)
        if not out:
            out = sorted((n for n in z.namelist()
                          if not n.endswith('/') and _is_page_image(n)), key=_natural_key)
        return out


## @property EPUB_ASSET
# Stands in a section's stored HTML for the address of the book's pictures; the quoted
# picture name follows. The section route puts the real address there.
EPUB_ASSET = '__epub__/'


def _asset_src(name: str) -> str:
    """! @brief The stored src of a picture that belongs to a book."""
    return EPUB_ASSET + _quote(name, safe='/')


def _images_to_assets(body: str, find) -> str:
    """! @brief A chapter's HTML with its pictures pointing at the book's own.
    @param find  fn(href) -> the picture's name in the book, or None."""
    def ref(href):
        """! @brief The stored src for a reference, or None."""
        j = find(href)
        return _asset_src(j) if j and _is_page_image(j) else None

    def svg(m):
        """! @brief An SVG wrapper as the pictures it shows."""
        refs = [ref(h) for _q, h in _IMG_REF.findall(m.group(0))]
        return ''.join(f'<img src="{r}" alt="">' for r in refs if r)

    def img(m):
        """! @brief One <img> with its src replaced."""
        return m.group(1) + '"' + (ref(m.group(3)) or m.group(3)) + '"'
    body = _SVG_BLOCK.sub(svg, body)
    return re.sub(r'(<img\b[^>]*?\ssrc\s*=\s*)(["\'])(.*?)\2', img, body, flags=re.I | re.S)


def folder_book_root(opf_path: str) -> str:
    """! @brief The top folder of an unpacked book: the one with META-INF/container.xml,
    else the folder of its OPF."""
    d = os.path.dirname(os.path.abspath(opf_path))
    up = d
    for _ in range(4):
        if os.path.isfile(os.path.join(up, 'META-INF', 'container.xml')):
            return up
        up = os.path.dirname(up)
    return d


def folder_asset(opf_path: str, name: str) -> str | None:
    """! @brief The path of a picture in an unpacked book, or None outside its folder."""
    root = folder_book_root(opf_path)
    p = os.path.normpath(os.path.join(root, name or ''))
    return p if p.startswith(root.rstrip(os.sep) + os.sep) and _is_page_image(p) else None


def _folder_ref(root: str, doc: str, href: str) -> str | None:
    """! @brief The name under `root` of a picture that the chapter file `doc` shows."""
    href = _html.unescape(href or '').split('#', 1)[0].strip()
    if not href or re.match(r'(?:[a-z][a-z0-9+.-]*:|/)', href, re.I):
        return None
    for h in (_unquote(href), href):
        p = os.path.normpath(os.path.join(os.path.dirname(doc), h))
        if p.startswith(root.rstrip(os.sep) + os.sep) and os.path.isfile(p):
            return os.path.relpath(p, root).replace('\\', '/')
    return None


def converted_name(rel_path: str) -> str:
    """! @brief The cache name of the EPUB Calibre made of a book (its pictures are in it)."""
    return hashlib.sha1(rel_path.encode('utf-8')).hexdigest() + '.epub'


def _doc_title(raw: str) -> str:
    m = re.search(r'<title[^>]*>(.*?)</title>', raw or '', re.I | re.S)
    return _strip_tags(m.group(1))[:120] if m else ''


class ExtractResult:
    __slots__ = ('status', 'sections', 'error', 'word_count')

    def __init__(self, status, sections=None, error='', word_count=0):
        self.status = status              # ok | needs_backend | failed | unsupported
        self.sections = sections or []    # [{'title':..., 'html':...}]
        self.error = error
        self.word_count = word_count

def extract_sections(abs_path: str, fmt: str, keep: str | None = None) -> ExtractResult:
    """! @brief Extract a flow book into sanitized HTML sections.

    Order of attack: a native Python reader if one exists for the format, then
    Calibre. `needs_backend` is a first-class result, not an error - the UI shows
    "install X to read these" rather than a stack trace.
    @param keep  where the EPUB of a Calibre conversion stays when it has pictures.
    """
    try:
        if fmt == 'pdf':
            return _extract_pdf(abs_path)
        if fmt in PAGED_FORMATS:
            return ExtractResult('unsupported', error='paged format - rendered on demand')
        if fmt == 'epub':
            return _extract_epub(abs_path)
        if fmt == 'opf-folder':
            return _extract_opf_folder(abs_path)
        if fmt == 'text':
            return _extract_text(abs_path)
        if fmt == 'html':
            return _extract_html(abs_path)
        if fmt == 'fb2':
            return _extract_fb2(abs_path)
        if fmt == 'docx':
            return _extract_docx(abs_path)
        if fmt == 'rtf':
            return _extract_rtf(abs_path)
    except Exception as e:
        return ExtractResult('failed', error=f'{type(e).__name__}: {e}')

    # Long tail: mobi, azw3, kfx, lit, chm, ceb, lrf, doc, palmdoc...
    return _extract_via_calibre(abs_path, fmt, keep)

def _finish(sections) -> ExtractResult:
    sections = [s for s in sections if s.get('html', '').strip()]
    words = sum(len(re.findall(r"\w+", _strip_tags(s['html']))) for s in sections)
    if not sections:
        return ExtractResult('failed', error='no readable text found')
    return ExtractResult('ok', sections, word_count=words)

def _extract_epub(path: str) -> ExtractResult:
    with zipfile.ZipFile(path) as z:
        sections = []
        for n in _epub_spine(z):
            try:
                raw = z.read(n).decode('utf-8', 'replace')
            except Exception:
                continue
            body = _images_to_assets(_body_of(raw), lambda href: _epub_ref(z, n, href))
            html = sanitize_html(body)
            if _placeholder_section(html):
                continue
            title = (_first_heading(body) or _doc_title(raw)
                     or os.path.splitext(os.path.basename(n))[0])
            sections.append({'title': title, 'html': html})
    return _finish(sections)


## @brief Words a converter leaves on a page whose picture it dropped (or never had).
_PLACEHOLDER_WORDS = {'cover', 'front cover', 'back cover', 'title page', 'titlepage',
                      'image', 'illustration', 'untitled'}


def _placeholder_section(html: str) -> bool:
    """! @brief True for a content document with nothing to read: no picture, and no
    text beyond a stub label like "COVER" (calibre's titlepage when the cover image
    is missing, a converter's cover.xhtml with only its <h1>)."""
    if re.search(r'<img\b', html or '', re.I):
        return False
    text = _strip_tags(html).strip().lower()
    return not text or text in _PLACEHOLDER_WORDS

def _extract_opf_folder(opf_path: str) -> ExtractResult:
    d = os.path.dirname(os.path.abspath(opf_path))
    root_dir = folder_book_root(opf_path)
    files = []
    try:
        root = ET.parse(opf_path).getroot()
        manifest = {el.get('id'): el.get('href')
                    for el in root.iter() if el.tag == _OPF + 'item'}
        for el in root.iter():
            if el.tag == _OPF + 'itemref':
                href = manifest.get(el.get('idref'))
                if href:
                    p = os.path.join(d, _unquote(href))
                    files.append(p if os.path.exists(p) else os.path.join(d, href))
    except Exception:
        pass
    if not files:
        files = sorted((os.path.join(d, f) for f in os.listdir(d)
                        if _ext(f) in ('.html', '.xhtml', '.htm')), key=_natural_key)
    sections = []
    for p in files:
        try:
            with open(p, 'r', encoding='utf-8', errors='replace') as f:
                raw = f.read()
        except Exception:
            continue
        body = _images_to_assets(_body_of(raw), lambda href: _folder_ref(root_dir, p, href))
        sections.append({'title': _first_heading(body) or os.path.basename(p),
                         'html': sanitize_html(body)})
    return _finish(sections)

# Chapter headings in plain-text books. Deliberately conservative: a false split
# just makes an extra section, but a false *merge* on a 900-page book is painful.
_CHAPTER_RE = re.compile(
    r'^\s{0,8}('
    r'chapter\s+(?:\d+|[ivxlcdm]+|one|two|three|four|five|six|seven|eight|nine|ten)'
    r'|part\s+(?:\d+|[ivxlcdm]+)'
    r'|prologue|epilogue|afterword|foreword|introduction'
    r'|\d{1,3}\.'
    r')\b.{0,80}$', re.I)

def _extract_text(path: str) -> ExtractResult:
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        raw = f.read()
    raw = _strip_gutenberg_boilerplate(raw)
    lines = raw.splitlines()

    sections, cur_title, cur = [], '', []
    for line in lines:
        if _CHAPTER_RE.match(line) and len(cur) > 20:
            sections.append({'title': cur_title or 'Start',
                             'html': _paras_to_html(cur)})
            cur_title, cur = line.strip(), []
        else:
            cur.append(line)
    sections.append({'title': cur_title or 'Text', 'html': _paras_to_html(cur)})
    return _finish(sections)

def _strip_gutenberg_boilerplate(text: str) -> str:
    start = re.search(r'\*\*\*\s*START OF (?:THE|THIS) PROJECT GUTENBERG.*?\*\*\*',
                      text, re.I)
    end = re.search(r'\*\*\*\s*END OF (?:THE|THIS) PROJECT GUTENBERG.*?\*\*\*',
                    text, re.I)
    if start:
        text = text[start.end():]
    if end:
        # `end` was found on the original string; re-find on the trimmed one.
        e2 = re.search(r'\*\*\*\s*END OF (?:THE|THIS) PROJECT GUTENBERG.*?\*\*\*',
                       text, re.I)
        if e2:
            text = text[:e2.start()]
    return text

def _paras_to_html(lines: list[str]) -> str:
    out, buf = [], []
    for line in lines:
        if line.strip():
            buf.append(line.strip())
        elif buf:
            out.append('<p>' + _html.escape(' '.join(buf)) + '</p>')
            buf = []
    if buf:
        out.append('<p>' + _html.escape(' '.join(buf)) + '</p>')
    return '\n'.join(out)

def _extract_html(path: str) -> ExtractResult:
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        raw = f.read()
    body = _body_of(raw)
    clean = sanitize_html(body)
    # Split on <h1>/<h2> so a single-file ao3 download with 40 chapters isn't
    # one 900 KB section the reader has to hold in the DOM all at once.
    parts = re.split(r'(?i)(?=<h[12][\s>])', clean)
    sections = []
    for p in parts:
        if not p.strip():
            continue
        sections.append({'title': _first_heading(p) or '', 'html': p})
    if not sections:
        sections = [{'title': '', 'html': clean}]
    return _finish(sections)

def _extract_fb2(path: str) -> ExtractResult:
    try:
        root = ET.parse(path).getroot()
    except Exception as e:
        return ExtractResult('failed', error=str(e))
    ns = {'fb': 'http://www.gribuser.ru/xml/fictionbook/2.0'}
    sections = []
    for body in root.findall('fb:body', ns):
        for sec in body.findall('fb:section', ns):
            title_el = sec.find('fb:title', ns)
            title = _strip_tags(ET.tostring(title_el, encoding='unicode')) \
                if title_el is not None else ''
            paras = []
            for p in sec.iter('{http://www.gribuser.ru/xml/fictionbook/2.0}p'):
                t = ''.join(p.itertext()).strip()
                if t:
                    paras.append('<p>' + _html.escape(t) + '</p>')
            sections.append({'title': title.strip(), 'html': '\n'.join(paras)})
    return _finish(sections)

def _extract_docx(path: str) -> ExtractResult:
    """! @brief A Word document with its formatting, tables and pictures (docx_html); only
    its plain text when the package is damaged."""
    try:
        parts = docx_html.convert(path, _is_page_image, _asset_src)
    except (ET.ParseError, KeyError, ValueError, zipfile.BadZipFile, RecursionError):
        return _extract_docx_raw(path)
    return _finish([{'title': s['title'], 'html': sanitize_html(s['html'])} for s in parts])

def _extract_docx_raw(path: str) -> ExtractResult:
    """! @brief The bare text of a damaged document: its <w:t> runs, by pattern."""
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read('word/document.xml').decode('utf-8', 'replace')
    except Exception as e:
        return ExtractResult('failed', error=str(e))
    # paragraphs are <w:p>...</w:p>; text is in <w:t>
    paras = []
    for pm in re.finditer(r'<w:p[ >].*?</w:p>', xml, re.S):
        runs = re.findall(r'<w:t[^>]*>(.*?)</w:t>', pm.group(0), re.S)
        text = _html.unescape(''.join(runs)).strip()
        if text:
            paras.append('<p>' + _html.escape(text) + '</p>')
    return _finish([{'title': '', 'html': '\n'.join(paras)}])

def _extract_rtf(path: str) -> ExtractResult:
    if not _HAVE_STRIPRTF:
        return ExtractResult('needs_backend',
                             error='install `striprtf` to read RTF')
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        text = _rtf_to_text(f.read(), errors='ignore')
    return _finish([{'title': '', 'html': _paras_to_html(text.splitlines())}])

# -- Calibre fallback ----------------------------------------------------------
_CALIBRE_FORMATS = {'mobi', 'azw3', 'kfx', 'lit', 'chm', 'ceb', 'lrf',
                    'doc', 'palmdoc', 'ereader', 'plucker', 'ztxt', 'opf'}

def have_calibre() -> bool:
    return _sh.which('ebook-convert') is not None

def _extract_via_calibre(abs_path: str, fmt: str, keep: str | None = None) -> ExtractResult:
    """! @brief Universal fallback. `ebook-convert IN OUT.epub` then read the epub.

    This is how the long tail gets handled without this repo growing six more
    fragile format parsers. Calibre is a big install, so it is optional and the
    failure mode is an actionable message.
    @param keep  where the EPUB stays when the book has pictures: they are served from it.
    """
    if not have_calibre():
        return ExtractResult(
            'needs_backend',
            error=f'{fmt} needs Calibre - install it and make `ebook-convert` '
                  f'available on PATH (apt install calibre)')
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, 'out.epub')
        try:
            cmd, env = _media.calibre_command('ebook-convert', abs_path, out)   # away from the app's lxml
            p = subprocess.run(cmd, capture_output=True, timeout=900, env=env)
        except subprocess.TimeoutExpired:
            return ExtractResult('failed', error='ebook-convert timed out (>15 min)')
        if p.returncode != 0 or not os.path.exists(out):
            tail = (p.stderr or b'').decode('utf-8', 'replace')[-400:]
            return ExtractResult('failed', error=f'ebook-convert failed: {tail}')
        res = _extract_epub(out)
        if keep and res.status == 'ok' and any(EPUB_ASSET in s['html'] for s in res.sections):
            _sh.copyfile(out, keep + '.part')
            os.replace(keep + '.part', keep)
        return res

# ==============================================================================
# 8. HTML SANITIZER
# ==============================================================================
## @brief The tags a book may use. Book HTML comes from the internet: this allowlist runs
# first, and the reader shows the result in a sandboxed frame.
_ALLOWED_TAGS = {
    'p', 'br', 'hr', 'div', 'span', 'blockquote', 'pre', 'code',
    'em', 'i', 'strong', 'b', 'u', 's', 'sub', 'sup', 'small', 'mark',
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'ul', 'ol', 'li', 'dl', 'dt', 'dd',
    'table', 'thead', 'tbody', 'tr', 'th', 'td', 'caption',
    'a', 'img', 'figure', 'figcaption', 'cite', 'q', 'abbr', 'ruby', 'rt', 'rp',
}
_ALLOWED_ATTRS = {
    'a': {'href', 'title'},
    'img': {'src', 'alt', 'title', 'width', 'height'},
    'td': {'colspan', 'rowspan'}, 'th': {'colspan', 'rowspan'},
    'ol': {'start', 'type'},
    '*': {'id', 'class', 'lang', 'dir'},
}
_VOID = {'br', 'hr', 'img'}
## @brief The links and picture sources a book may carry; anything else is dropped.
_SAFE_HREF = re.compile(r'(?:https?://|mailto:|#)', re.I)
_SAFE_SRC = re.compile(r'(?:' + re.escape(EPUB_ASSET) + r'|data:image/)', re.I)

def _clean_url(value: str) -> str:
    """! @brief A URL as browsers read it: no control characters, no outer spaces."""
    return re.sub(r'[\x00-\x1f\x7f]', '', value).strip()

class _Sanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'iframe', 'object', 'embed', 'form'):
            self.skip_depth += 1
            return
        if self.skip_depth or tag not in _ALLOWED_TAGS:
            return
        allowed = _ALLOWED_ATTRS.get(tag, set()) | _ALLOWED_ATTRS['*']
        kept, has_src = [], False
        for k, v in attrs:
            k = (k or '').lower()
            if k not in allowed or v is None:
                continue
            if k in ('href', 'src'):
                v = _clean_url(v)
                if not (_SAFE_HREF if k == 'href' else _SAFE_SRC).match(v):
                    continue
                has_src = has_src or k == 'src'
                if k == 'href' and not v.startswith('#'):
                    kept.append('target="_blank" rel="noopener noreferrer"')
            kept.append(f'{k}="{_html.escape(v, quote=True)}"')
        if tag == 'img' and not has_src:
            return
        self.out.append(f'<{tag}{" " + " ".join(kept) if kept else ""}>')

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'iframe', 'object', 'embed', 'form'):
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth or tag not in _ALLOWED_TAGS or tag in _VOID:
            return
        self.out.append(f'</{tag}>')

    def handle_data(self, data):
        if not self.skip_depth:
            self.out.append(_html.escape(data))

def sanitize_html(fragment: str) -> str:
    """! @brief Book HTML cut down to the allowed tags, attributes and URLs.
    @return HTML that comes out the same when sanitized again."""
    s = _Sanitizer()
    try:
        s.feed(fragment)
        s.close()
    except Exception:
        return _html.escape(_strip_tags(fragment))
    return ''.join(s.out)

class _Stripper(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.skip = max(0, self.skip - 1)

    def handle_data(self, d):
        if not self.skip:
            self.parts.append(d)

def _strip_tags(s: str) -> str:
    p = _Stripper()
    try:
        p.feed(s or '')
        p.close()
    except Exception:
        return re.sub(r'<[^>]+>', ' ', s or '')
    return re.sub(r'\s+', ' ', ''.join(p.parts)).strip()

def _body_of(raw: str) -> str:
    m = re.search(r'<body[^>]*>(.*)</body>', raw, re.I | re.S)
    return m.group(1) if m else raw

def _first_heading(fragment: str) -> str:
    m = re.search(r'<h[1-6][^>]*>(.*?)</h[1-6]>', fragment or '', re.I | re.S)
    return _strip_tags(m.group(1))[:120] if m else ''

# ==============================================================================
# 9. CHUNKING + EMBEDDINGS
# ==============================================================================

def chunk_sections(sections: list[dict]) -> list[dict]:
    """! @brief Split sections into overlapping ~CHUNK_CHARS passages on sentence
    boundaries. Returns [{'section', 'offset', 'text'}]; a section's own 'idx', when it
    has one, is its number.

    Overlap matters: a passage split mid-scene otherwise buries the very thing
    someone is searching for in the seam between two chunks.
    """
    chunks = []
    for at, sec in enumerate(sections):
        si = sec.get('idx', at)
        text = _strip_tags(sec.get('html', ''))
        if not text:
            continue
        pos = 0
        n = len(text)
        while pos < n:
            end = min(n, pos + CHUNK_CHARS)
            if end < n:
                # back off to the last sentence end in the final 300 chars
                window = text[max(pos, end - 300):end]
                m = list(re.finditer(r'[.!?]["\')\]]?\s', window))
                if m:
                    end = max(pos, end - 300) + m[-1].end()
            piece = text[pos:end].strip()
            if len(piece) > 80:
                chunks.append({'section': si, 'offset': pos, 'text': piece})
            if end >= n:
                break
            pos = max(pos + 1, end - CHUNK_OVERLAP)
    return chunks

def pack_emb(vec: np.ndarray) -> bytes:
    v = np.asarray(vec, dtype=np.float32).ravel()
    return struct.pack("<I", v.size) + v.tobytes()

def unpack_emb(blob) -> np.ndarray | None:
    if not blob:
        return None
    try:
        n = struct.unpack("<I", blob[:4])[0]
        return np.frombuffer(blob[4:4 + n * 4], dtype=np.float32).copy()
    except Exception:
        return None

def emb_sig(model_tag: str) -> str:
    return f"{EMB_SIG_PREFIX}:{model_tag}"

def rank_by_vector(qv: np.ndarray, rows) -> list[tuple]:
    """! @brief Score (rel_path, idx, section, offset, text, emb) rows against a query
    vector. Returns [(score, rel_path, idx, section, offset, text)] descending.
    Vectors from the OAI client are already L2-normalised, so this is a dot."""
    out = []
    q = np.asarray(qv, np.float32).ravel()
    qn = np.linalg.norm(q) or 1.0
    q = q / qn
    for r in rows:
        v = unpack_emb(r['emb'])
        if v is None or v.size != q.size:
            continue
        vn = np.linalg.norm(v) or 1.0
        out.append((float(np.dot(v / vn, q)), r['rel_path'], r['idx'],
                    r['section'], r['offset'], r['text']))
    out.sort(key=lambda t: -t[0])
    return out

# ==============================================================================
# 10. MISC
# ==============================================================================

def reader_for(fmt: str, kind: str | None = None) -> str:
    """! @brief 'paged' for PDFs, comic archives and comics packed as an epub."""
    return 'paged' if fmt in PAGED_FORMATS or (fmt == 'epub' and kind == 'comic') else 'flow'

def sort_title(title: str) -> str:
    """! @brief 'The Hobbit' -> 'hobbit, the' so browsing by title isn't 4000 T's."""
    t = (title or '').strip()
    m = re.match(r'^(a|an|the|der|die|das|le|la|les|el|los|las)\s+(.+)$', t, re.I)
    if m:
        return f"{m.group(2)}, {m.group(1)}".lower()
    return t.lower()

def cover_cache_name(rel_path: str) -> str:
    h = hashlib.sha1(rel_path.encode('utf-8')).hexdigest()
    return f"{h}.jpg"

def decode_image(data: bytes | None):
    """! @brief Encoded image bytes -> a BGR array, or None."""
    if not data or not _HAVE_CV2:
        return None
    try:
        return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return None

def make_cover_jpeg(data: bytes, max_edge: int = 640) -> bytes | None:
    """! @brief Normalise any cover image to a bounded JPEG. cv2 is already a hard dep."""
    if not data:
        return None
    try:
        arr = np.frombuffer(data, np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            return None
        h, w = img.shape[:2]
        scale = min(1.0, max_edge / max(h, w))
        if scale < 1.0:
            img = cv2.resize(img, (int(w * scale), int(h * scale)),
                             interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return buf.tobytes() if ok else None
    except Exception:
        return None

## @brief PyMuPDF is not thread-safe: one render at a time. The page cache below is
# what keeps that from mattering - a page or thumbnail is rendered once.
_PDF_LOCK = threading.Lock()


def render_pdf_page(abs_path: str, page: int, dpi: int = 150) -> bytes | None:
    key = ('pdf', page, int(dpi))
    hit = _page_cache_get(abs_path, key)
    if hit is not None:
        return hit
    with _PDF_LOCK:
        hit = _page_cache_get(abs_path, key)    # rendered while this request waited
        if hit is not None:
            return hit
        doc = _open_pdf(abs_path)
        if doc is None:
            return None
        try:
            if page < 0 or page >= doc.page_count:
                return None
            pix = doc.load_page(page).get_pixmap(dpi=dpi)
            data = pix.tobytes('jpeg') if hasattr(pix, 'tobytes') else pix.getImageData('jpeg')
        except Exception:
            return None
        finally:
            try:
                doc.close()
            except Exception:
                pass
    _page_cache_put(abs_path, key, data)
    return data


def pdf_page_text(abs_path: str, page: int) -> dict | None:
    """! @brief The text of a PDF page and where it stands, to lay over its picture.
    @return {"w", "h" (points), "spans": [{x, y, w, h (0..1 of the page), a (degrees),
             t, end (last of its line)}]}, or None for an unreadable page."""
    key = ('text', page)
    hit = _page_cache_get(abs_path, key)
    if hit is not None:
        return hit
    with _PDF_LOCK:
        doc = _open_pdf(abs_path)
        if doc is None:
            return None
        try:
            if page < 0 or page >= doc.page_count:
                return None
            pg = doc.load_page(page)
            W, H, turn = pg.rect.width or 1, pg.rect.height or 1, pg.rotation_matrix
            spans = []
            for block in pg.get_text("dict", flags=_PDF_TEXT_FLAGS).get("blocks", []):
                for line in block.get("lines", []):
                    c, s = line.get("dir") or (1, 0)
                    angle = round(math.degrees(math.atan2(c * turn.b + s * turn.d, c * turn.a + s * turn.c)))
                    parts = [sp for sp in line.get("spans", []) if sp.get("text")]
                    for i, sp in enumerate(parts):
                        r = fitz.Rect(sp["bbox"]) * turn
                        spans.append({"x": round(r.x0 / W, 5), "y": round(r.y0 / H, 5),
                                      "w": round(r.width / W, 5), "h": round(r.height / H, 5),
                                      "a": angle, "t": sp["text"], "end": i == len(parts) - 1})
        except Exception:
            return None
        finally:
            doc.close()
    out = {"w": W, "h": H, "spans": spans}
    _page_cache_put(abs_path, key, out)
    return out


## @property _PDF_TEXT_FLAGS
# Text only: no pictures, ligatures as letters, nothing outside the page.
_PDF_TEXT_FLAGS = (fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_MEDIABOX_CLIP) if _HAVE_FITZ else 0


def _extract_pdf(path: str) -> ExtractResult:
    """! @brief A PDF's text, one section per page ('idx' is the page, blank pages are left
    out); a title comes from the PDF's outline. 'unsupported' for a scan without text."""
    if not _HAVE_FITZ:
        return ExtractResult('needs_backend', error='install `pymupdf` to read PDF')
    with _PDF_LOCK:
        doc = _open_pdf(path)
        if doc is None:
            return ExtractResult('failed', error='this PDF cannot be opened')
        locked = bool(doc.needs_pass)
        titles = {}
        if not locked:
            for _lvl, title, page in doc.get_toc(simple=True):
                titles.setdefault(page - 1, (title or '').strip()[:120])
        count = 0 if locked else doc.page_count
    sections, words = [], 0
    try:
        for n in range(count):
            with _PDF_LOCK:
                blocks = doc.load_page(n).get_text("blocks", flags=_PDF_TEXT_FLAGS)
            paras = [' '.join(b[4].split()) for b in blocks if len(b) < 7 or b[6] == 0]
            paras = [p for p in paras if p]
            words += sum(len(re.findall(r"\w+", p)) for p in paras)
            if paras or titles.get(n):
                sections.append({'idx': n, 'title': titles.get(n, ''),
                                 'html': '\n'.join('<p>' + _html.escape(p) + '</p>' for p in paras)})
    finally:
        with _PDF_LOCK:
            doc.close()
    if locked:
        return ExtractResult('unsupported', error='this PDF needs a password')
    if not words:
        return ExtractResult('unsupported', error='no text in this PDF: its pages are pictures')
    return ExtractResult('ok', sections, word_count=words)


# -- rendered page cache ------------------------------------------------------------
# Paging through a comic asks for the same few pages over and over (the page, its
# neighbours, the thumbnail strip). Rendering a PDF page or pulling a page out of a
# rar / 7z is the slow part, so the bytes are kept, bounded by size. Keys carry the
# file's mtime + size, so an edited book never serves a stale page.
_PAGE_CACHE: "OrderedDict[tuple, bytes]" = OrderedDict()
_PAGE_CACHE_BYTES = [0]
PAGE_CACHE_LIMIT = 192 * 1024 * 1024
_PAGE_CACHE_LOCK = threading.Lock()


def _file_stamp(abs_path: str):
    try:
        st = os.stat(abs_path)
        return (abs_path, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _page_cache_get(abs_path: str, key: tuple):
    stamp = _file_stamp(abs_path)
    if stamp is None:
        return None
    with _PAGE_CACHE_LOCK:
        k = stamp + key
        v = _PAGE_CACHE.get(k)
        if v is not None:
            _PAGE_CACHE.move_to_end(k)
        return v


def _cache_size(v) -> int:
    """! @brief A cached value's size: exact for bytes, rough for lists and page text."""
    if isinstance(v, (bytes, bytearray)):
        return len(v)
    return 256 * (len(v["spans"]) + 1 if isinstance(v, dict) else len(v))


def _page_cache_put(abs_path: str, key: tuple, data):
    stamp = _file_stamp(abs_path)
    if stamp is None or data is None:
        return
    size = _cache_size(data)
    if size > PAGE_CACHE_LIMIT // 8:
        return
    with _PAGE_CACHE_LOCK:
        k = stamp + key
        old = _PAGE_CACHE.pop(k, None)
        if old is not None:
            _PAGE_CACHE_BYTES[0] -= _cache_size(old)
        _PAGE_CACHE[k] = data
        _PAGE_CACHE_BYTES[0] += size
        while _PAGE_CACHE_BYTES[0] > PAGE_CACHE_LIMIT and _PAGE_CACHE:
            _k, v = _PAGE_CACHE.popitem(last=False)
            _PAGE_CACHE_BYTES[0] -= _cache_size(v)


def cached_page_names(abs_path: str, fmt: str) -> list[str]:
    """! @brief comic_page_names, listed once per file version (a rar or 7z listing
    is a full read of its headers, and every page request needs it)."""
    key = ('names', fmt)
    hit = _page_cache_get(abs_path, key)
    if hit is not None:
        return list(hit)
    names = comic_page_names(abs_path, fmt)
    if names:
        _page_cache_put(abs_path, key, tuple(names))
    return names


def cached_comic_page(abs_path: str, fmt: str, name: str, thumb: bool = False) -> bytes | None:
    """! @brief One archive page's bytes; thumb=True gives a small JPEG instead of the
    full scan (the thumbnail strip would otherwise pull every full page)."""
    key = ('page', name, 'thumb' if thumb else 'full')
    hit = _page_cache_get(abs_path, key)
    if hit is not None:
        return hit
    data = comic_page_bytes(abs_path, fmt, name)
    if data is not None and thumb:
        data = make_cover_jpeg(data, max_edge=320) or data
    _page_cache_put(abs_path, key, data)
    return data

def page_count_for(abs_path: str, fmt: str) -> int | None:
    if fmt == 'pdf':
        doc = _open_pdf(abs_path)
        if doc is None:
            return None
        try:
            return doc.page_count
        finally:
            try:
                doc.close()
            except Exception:
                pass
    if fmt in COMIC_ARCHIVE_EXTS or fmt in ('cbz', 'cbr', 'cb7', 'cbt', 'cba'):
        return len(comic_page_names(abs_path, fmt))
    return None