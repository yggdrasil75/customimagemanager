"""! @file
@brief Read a book file's own metadata (moved out of the books module's book_index).

Every format with a metadata home is read from it and normalised into one flat dict
(read_metadata); embedded_metadata lists what the file carries, raw, for a format tab.

    format          source
    epub            OPF <metadata> (dc:*, calibre:series / rating, belongs-to-collection)
    opf-folder      the same OPF, beside the unpacked book
    pdf             Info dict + the XMP packet (needs PyMuPDF)
    cbz / cb*       ComicInfo.xml (the comics module's "comicinfo" service; cbz also without)
    fb2             <title-info> / <publish-info>
    mobi / azw3     the EXTH header, then the XMP sidecar for what it does not say
    docx            the core properties and the custom ones the writer keeps beside them
    html            <title> and <meta> in <head>
    text            a Project Gutenberg style header
    anything else   the app's XMP sidecar (<stem>.xmp) over what the file says

A calibre metadata.opf beside a book fills what the file itself does not say. Library
heuristics (a title from the file name, page counts of comic archives) are the books
module's business, not this one's.
"""
import os
import re
import struct
import zipfile
import base64 as _b64
import html as _html
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

from optional_deps import optional_import
from . import mobi_exth
from .book_meta_write import COMIC_FMTS, COVER_ID, DOCX_CUSTOM, EMBEDDED_FMTS, docx_part, opf_name, read_pdf_xmp

fitz, _HAVE_FITZ = optional_import("pymupdf", quiet=True)   # PyMuPDF (new name)
if not _HAVE_FITZ:
    fitz, _HAVE_FITZ = optional_import("fitz", quiet=True)  # PyMuPDF < 1.24

## @property COMIC_READ_FMTS
# Comic archive formats whose ComicInfo.xml is read (cba has no reader).
COMIC_READ_FMTS = COMIC_FMTS + ("cbr", "cba")

## @property _comicinfo
# fn() -> the comics module's "comicinfo" service or None (bound in register()).
_comicinfo = None
## @property _xmp_reader
# fn(sidecar_path) -> the raw XMP dict of a sidecar (bound in register()).
_xmp_reader = None


def bind_comicinfo(getter):
    """! @brief How to reach the comics module's ComicInfo reader (a getter, because
    comics may register later, or be off)."""
    global _comicinfo
    _comicinfo = getter


def comicinfo_service():
    """! @brief The "comicinfo" service, or None when comics is off."""
    try:
        return _comicinfo() if _comicinfo else None
    except Exception:
        return None


def bind_xmp_reader(fn):
    """! @brief How to read a sidecar's raw XMP dict (the core exiv2 service)."""
    global _xmp_reader
    _xmp_reader = fn


def _ext(path: str) -> str:
    """! @brief The lower-case extension of a path."""
    return os.path.splitext(path)[1].lower()


def _read_head(path: str, n: int = 4096) -> bytes:
    """! @brief The first `n` bytes of a file (b"" when it cannot be read)."""
    try:
        with open(path, 'rb') as f:
            return f.read(n)
    except Exception:
        return b''


class _Stripper(HTMLParser):
    """! @brief Collects the text of an HTML fragment, without script / style."""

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
    """! @brief The text of an HTML fragment, whitespace collapsed."""
    p = _Stripper()
    try:
        p.feed(s or '')
        p.close()
    except Exception:
        return re.sub(r'<[^>]+>', ' ', s or '')
    return re.sub(r'\s+', ' ', ''.join(p.parts)).strip()


## @property EMPTY_META
# Every key read_metadata returns, with its empty value.
EMPTY_META = {
    'title': '', 'authors': [], 'series': '', 'series_index': None,
    'publisher': '', 'published': '', 'language': '', 'isbn': '',
    'identifiers': {}, 'description': '', 'subjects': [],
    'page_count': None, 'cover_bytes': None, 'source': '', 'rating': None,
}

## @property _EXT_FMTS
# The format id an extension stands for when nothing better is known.
_EXT_FMTS = {
    '.epub': 'epub', '.opf': 'opf-folder', '.pdf': 'pdf', '.fb2': 'fb2', '.docx': 'docx',
    '.htm': 'html', '.html': 'html', '.xhtml': 'html', '.txt': 'text',
    '.mobi': 'mobi', '.azw': 'mobi', '.azw3': 'azw3', '.kf8': 'azw3', '.prc': 'mobi',
    '.pdb': 'palmdoc', '.cbz': 'cbz', '.cbr': 'cbr', '.cb7': 'cb7', '.cbt': 'cbt', '.cba': 'cba',
    '.rtf': 'rtf', '.doc': 'doc', '.lit': 'lit', '.chm': 'chm', '.lrf': 'lrf', '.lrx': 'lrf',
    '.kfx': 'kfx', '.ceb': 'ceb',
}


def empty_meta() -> dict:
    """! @brief A fresh EMPTY_META (its lists and dicts not shared)."""
    return dict(EMPTY_META, identifiers={}, authors=[], subjects=[])


def fmt_of(abs_path: str) -> str:
    """! @brief The format id of a book file: its extension, corrected by the bytes for a
    comic archive that is another kind of archive (a .cbz holding a RAR is "cbr")."""
    fmt = _EXT_FMTS.get(_ext(abs_path), 'unknown')
    if fmt in COMIC_READ_FMTS:
        head = _read_head(abs_path, 512)
        if head[:2] == b'PK':
            return 'cbz'
        if head[:4] == b'Rar!':
            return 'cbr'
        if head[:6] == b'7z\xbc\xaf\x27\x1c':
            return 'cb7'
        if len(head) > 262 and head[257:262] == b'ustar':
            return 'cbt'
    return fmt


def read_metadata(abs_path: str, fmt: str | None = None, covers: bool = True) -> dict:
    """! @brief Normalise the metadata a book file carries into one flat dict (EMPTY_META's
    keys, plus "keywords" where the format has a keyword list of its own beside its
    subjects: ComicInfo Tags, FB2 keywords, DOCX cp:keywords). Never raises.
    @param fmt     the format id (fmt_of(abs_path) when None).
    @param covers  False skips the cover image (and a PDF's first-page render)."""
    fmt = fmt or fmt_of(abs_path)
    meta = empty_meta()
    try:
        if fmt == 'epub':
            _meta_epub(abs_path, meta)
        elif fmt == 'opf-folder':
            _meta_opf_folder(abs_path, meta)
        elif fmt == 'pdf':
            _meta_pdf(abs_path, meta, covers)
        elif fmt in COMIC_READ_FMTS:
            _meta_comic(abs_path, fmt, meta)
        elif fmt == 'fb2':
            _meta_fb2(abs_path, meta)
        elif fmt in ('mobi', 'azw3', 'palmdoc'):
            _meta_mobi(abs_path, meta, covers)
        elif fmt == 'docx':
            _meta_docx(abs_path, meta)
        elif fmt == 'html':
            _meta_html(abs_path, meta)
        elif fmt == 'text':
            _meta_text(abs_path, meta)
    except Exception:
        pass
    _fill_from_calibre_opf(abs_path, fmt, meta)
    _overlay_sidecar(abs_path, fmt, meta)
    if not covers:
        meta['cover_bytes'] = None
    return meta


def calibre_opf(abs_path: str) -> str | None:
    """! @brief The metadata.opf a calibre library keeps beside a book: the one .opf in the
    book's folder, when that folder isn't an unpacked book (no chapters beside it)."""
    d = os.path.dirname(abs_path)
    try:
        files = os.listdir(d)
    except OSError:
        return None
    opfs = [f for f in files if f.lower().endswith('.opf')]
    if len(opfs) != 1 or any(_ext(f) in ('.htm', '.html', '.xhtml') for f in files) \
            or {f.lower() for f in files} & {'mimetype', 'container.xml', 'toc.ncx'}:
        return None
    return os.path.join(d, opfs[0])

def _fill_from_calibre_opf(abs_path: str, fmt: str, meta: dict):
    """! @brief Fill what the file itself doesn't say (title, authors, series, cover...)
    from a calibre metadata.opf beside it. Only gaps: the file's own metadata, and the
    edits this app writes into it, win."""
    if fmt == 'opf-folder':
        return
    opf = calibre_opf(abs_path)
    if not opf:
        return
    got = empty_meta()
    _meta_opf_folder(opf, got)
    for k, v in got.items():
        if k == 'identifiers':
            for ik, iv in v.items():
                meta['identifiers'].setdefault(ik, iv)
        elif v not in (None, '', [], {}) and meta.get(k) in (None, '', [], {}):
            meta[k] = v

def _overlay_sidecar(abs_path: str, fmt: str, meta: dict):
    """! @brief Read edits kept in the app's XMP sidecar back over what the file says.
    Formats that hold their own metadata ignore the sidecar; a MOBI book takes from it only
    what its header does not say, unless the header can't be written (copy protection)."""
    if fmt in EMBEDDED_FMTS:
        return
    side = os.path.splitext(abs_path)[0] + '.xmp'
    if not os.path.exists(side):
        return
    if fmt not in mobi_exth.MOBI_FMTS:
        _apply_sidecar(abs_path, side, meta)
        return
    got = empty_meta()
    _apply_sidecar(abs_path, side, got)
    file_first = mobi_exth.writable(abs_path)
    for k, v in got.items():
        if v not in (None, '', [], {}) and (not file_first or meta.get(k) in (None, '', [], {})):
            meta[k] = v


def _apply_sidecar(abs_path: str, side: str, meta: dict):
    """! @brief The book fields an XMP sidecar holds, over those in `meta`."""
    try:
        with open(side, encoding='utf-8', errors='replace') as f:
            x = f.read()
    except Exception:
        return
    def items(tag):
        m = re.search(rf'<{tag}>(.*?)</{tag}>', x, re.S)
        if m:
            lis = re.findall(r'<rdf:li[^>]*>(.*?)</rdf:li>', m.group(1), re.S)
            return [_html.unescape(v).strip() for v in lis] or [_html.unescape(m.group(1)).strip()]
        m = re.search(rf'\s{tag}="([^"]*)"', x)
        return [_html.unescape(m.group(1)).strip()] if m else []
    v = items('dc:title')
    if v and v[0]:
        meta['title'] = v[0]
    v = items('dc:creator')
    if v:
        meta['authors'] = [a for a in v if a]
    for tag, key in (('dc:publisher', 'publisher'), ('dc:date', 'published'),
                     ('dc:language', 'language'), ('dc:source', 'source'),
                     ('prism:SeriesTitle', 'series')):
        v = items(tag)
        if v and v[0]:
            meta[key] = v[0][:10] if key == 'published' else v[0]
    v = items('prism:ISBN')
    if v and v[0]:
        meta['isbn'] = re.sub(r'[^0-9Xx]', '', v[0])
    v = items('prism:SeriesNumber')
    if v and v[0]:
        try:
            meta['series_index'] = float(v[0])
        except ValueError:
            pass
    v = items('prism:Genre')
    if v:
        meta['subjects'] = [s for s in v if s]
    side_kw = sidecar_values(abs_path)
    if side_kw["description"]:
        meta['description'] = side_kw["description"]


def _langalt_text(v) -> str:
    """! @brief The text of an XMP lang-alt value (x-default first)."""
    if isinstance(v, dict):
        return str(v.get('lang="x-default"') or next(iter(v.values()), "") or "")
    if isinstance(v, (list, tuple)):
        return str(v[0]) if v else ""
    return str(v or "")


def sidecar_values(abs_path: str) -> dict:
    """! @brief {"keywords", "description"} from the book's XMP sidecar: dc:subject and
    dc:description. None = the sidecar does not hold that property (unknown, not empty);
    a reconciled sidecar (xmp:MetadataDate set) is complete, so a missing one is empty."""
    out = {"keywords": None, "description": None}
    side = os.path.splitext(abs_path)[0] + '.xmp'
    if _xmp_reader is None or not os.path.isfile(side):
        return out
    try:
        x = _xmp_reader(side) or {}
    except Exception:
        return out
    own = "Xmp.xmp.MetadataDate" in x
    if "Xmp.dc.subject" in x or own:
        kw = x.get("Xmp.dc.subject") or []
        kw = [kw] if isinstance(kw, str) else list(kw)
        out["keywords"] = [str(k).strip() for k in kw if str(k).strip()]
    if "Xmp.dc.description" in x or own:
        out["description"] = _langalt_text(x.get("Xmp.dc.description")).strip()
    return out


def embedded_metadata(abs_path: str, fmt: str | None = None) -> list[dict]:
    """! @brief The metadata the FILE carries, listed raw: [{group, key, value}].
    This is what the format tab shows (EPUB / MOBI / PDF / FB2 / DOCX /
    ComicInfo); the Book tab holds the normalised, editable DB copy. Plain
    text and HTML carry nothing, so they return [] and get no tab. Never
    raises."""
    fmt = fmt or fmt_of(abs_path)
    out = []
    add = lambda g, k, v: out.append({"group": g, "key": k, "value": str(v).strip()}) \
        if v not in (None, "", [], {}) else None
    try:
        if fmt in ('epub', 'opf-folder'):
            if fmt == 'epub':
                with zipfile.ZipFile(abs_path) as z:
                    name = _epub_opf_name(z)
                    root = ET.fromstring(z.read(name)) if name else None
                    add("Package", "files", len(z.namelist()))
            else:
                root = ET.parse(abs_path).getroot()
            if root is not None:
                add("Package", "version", root.get("version"))
                add("Package", "unique-identifier", root.get("unique-identifier"))
                for el in root.iter():
                    if el.tag.startswith(_DC):
                        key = el.tag[len(_DC):]
                        qual = el.get(_OPF + 'role') or el.get('role') or \
                            el.get(_OPF + 'scheme') or el.get('scheme') or el.get(_OPF + 'event')
                        add("Dublin Core", f"{key} ({qual})" if qual else key, el.text)
                    elif el.tag == _OPF + 'meta':
                        add("OPF meta", el.get('name') or el.get('property') or 'meta',
                            el.get('content') or el.text)
                add("Package", "manifest items", sum(1 for e in root.iter(_OPF + 'item')))
                add("Package", "spine items", sum(1 for e in root.iter(_OPF + 'itemref')))
        elif fmt == 'pdf':
            doc = _open_pdf(abs_path)
            if doc is not None:
                try:
                    for k, v in (doc.metadata or {}).items():
                        add("Info", k, v)
                    add("Document", "pages", doc.page_count)
                    add("Document", "encrypted", "yes" if getattr(doc, "is_encrypted", False) else "")
                finally:
                    doc.close()
        elif fmt in ('mobi', 'azw3', 'palmdoc'):
            _raw_mobi(abs_path, add)
        elif fmt == 'fb2':
            root = ET.parse(abs_path).getroot()
            for block in root.iter():
                if not block.tag.endswith('}description'):
                    continue
                for section in block:                       # title-info, document-info, publish-info...
                    g = section.tag.split('}')[-1]
                    for el in section:
                        k = el.tag.split('}')[-1]
                        if k == 'author' or k == 'translator':
                            add(g, k, ' '.join((c.text or '').strip() for c in el if c.text))
                        elif k == 'sequence':
                            add(g, k, ' '.join(f"{a}={v}" for a, v in el.attrib.items()))
                        elif k == 'annotation':
                            add(g, k, _strip_tags(ET.tostring(el, encoding='unicode')))
                        else:
                            add(g, k, el.text)
        elif fmt == 'docx':
            with zipfile.ZipFile(abs_path) as z:
                for part, g in ((docx_part(z, 'core'), 'Core'), ('docProps/app.xml', 'App'),
                                (docx_part(z, 'custom'), 'Custom')):
                    try:
                        root = ET.fromstring(z.read(part))
                    except Exception:
                        continue
                    for el in root:
                        add(g, el.get('name') or el.tag.split('}')[-1], ''.join(el.itertext()))
        elif fmt == 'cbz':
            with zipfile.ZipFile(abs_path) as z:
                for n in z.namelist():
                    if os.path.basename(n).lower() == 'comicinfo.xml':
                        for el in ET.fromstring(z.read(n)):
                            add("ComicInfo", el.tag.split('}')[-1], el.text)
                        break
    except Exception:
        pass
    return out

# EXTH record names (MobileRead wiki); unknown ids are shown by number.
_EXTH = {100: 'author', 101: 'publisher', 102: 'imprint', 103: 'description', 104: 'isbn',
         105: 'subject', 106: 'published', 107: 'review', 108: 'contributor', 109: 'rights',
         110: 'subject code', 111: 'type', 112: 'source', 113: 'asin', 114: 'version',
         117: 'adult', 118: 'retail price', 119: 'retail price currency', 125: 'resource count',
         129: 'KF8 cover URI', 200: 'dictionary short name', 204: 'creator software',
         205: 'creator major', 206: 'creator minor', 207: 'creator build', 208: 'watermark',
         501: 'cde type', 502: 'last update', 503: 'updated title', 504: 'asin',
         524: 'language', 525: 'writing mode', 527: 'page progression', 535: 'creator build number'}
_EXTH_INT = {114, 125, 204, 205, 206, 207, 535}

## @brief The PDB / MOBI / EXTH header records of a MOBI file, raw, through add(group, key, value).
def _raw_mobi(path, add):
    with open(path, 'rb') as f:
        data = f.read(4096)
        rec0_off = struct.unpack('>I', data[78:82])[0]
        f.seek(rec0_off)
        rec0 = f.read(16384)
    add("PDB", "name", data[:32].split(b'\0')[0].decode('latin-1', 'replace'))
    add("PDB", "type/creator", data[60:68].decode('latin-1', 'replace'))
    if rec0[16:20] != b'MOBI':
        return
    header_len = struct.unpack('>I', rec0[20:24])[0]
    add("MOBI", "type", struct.unpack('>I', rec0[24:28])[0])
    add("MOBI", "encoding", {1252: 'cp1252', 65001: 'utf-8'}.get(struct.unpack('>I', rec0[28:32])[0], ''))
    add("MOBI", "version", struct.unpack('>I', rec0[36:40])[0])
    name_off, name_len = struct.unpack('>II', rec0[0x54:0x5C])
    if name_len and name_off + name_len <= len(rec0):
        add("MOBI", "full name", rec0[name_off:name_off + name_len].decode('utf-8', 'replace'))
    if not (struct.unpack('>I', rec0[0x80:0x84])[0] & 0x40):
        return
    exth = 16 + header_len
    if rec0[exth:exth + 4] != b'EXTH':
        return
    count = struct.unpack('>I', rec0[exth + 8:exth + 12])[0]
    pos = exth + 12
    for _ in range(count):
        rec_type, rec_len = struct.unpack('>II', rec0[pos:pos + 8])
        payload = rec0[pos + 8:pos + rec_len]
        if rec_type in _EXTH_INT and len(payload) == 4:
            val = struct.unpack('>I', payload)[0]
        elif rec_type in (201, 202, 203, 121, 131, 300):     # offsets / binary
            val = ''
        else:
            val = payload.decode('utf-8', 'replace')
        add("EXTH", _EXTH.get(rec_type, f"#{rec_type}"), val)
        pos += rec_len

# -- epub ----------------------------------------------------------------------
_DC = '{http://purl.org/dc/elements/1.1/}'
_OPF = '{http://www.idpf.org/2007/opf}'

## @brief An EPUB's OPF metadata and its cover image.
def _meta_epub(path: str, meta: dict):
    with zipfile.ZipFile(path) as z:
        opf_name = _epub_opf_name(z)
        if not opf_name:
            return
        root = ET.fromstring(z.read(opf_name))
        _parse_opf(root, meta)
        cover = _epub_cover_name(z, root, opf_name)
        if cover:
            try:
                meta['cover_bytes'] = z.read(cover)
            except Exception:
                pass

## @brief The OPF package document's path inside an EPUB zip.
def _epub_opf_name(z: zipfile.ZipFile) -> str | None:
    return opf_name(z)

## @brief Fill `meta` from an OPF package document's <metadata>.
def _parse_opf(root: ET.Element, meta: dict):
    for el in root.iter():
        tag = el.tag
        txt = (el.text or '').strip()
        if tag == _DC + 'title' and txt and not meta['title']:
            meta['title'] = txt
        elif tag == _DC + 'creator' and txt:
            role = el.get(_OPF + 'role') or el.get('role') or ''
            if role in ('', 'aut'):
                meta['authors'].append(txt)
        elif tag == _DC + 'publisher' and txt:
            meta['publisher'] = txt
        elif tag == _DC + 'date' and txt and not meta['published']:
            meta['published'] = txt[:10]
        elif tag == _DC + 'language' and txt:
            meta['language'] = txt
        elif tag == _DC + 'description' and txt:
            meta['description'] = _strip_tags(txt)
        elif tag == _DC + 'subject' and txt:
            meta['subjects'].append(txt)
        elif tag == _DC + 'source' and txt and not meta['source']:
            meta['source'] = txt
        elif tag == _DC + 'identifier' and txt:
            scheme = (el.get(_OPF + 'scheme') or el.get('scheme') or '').lower()
            if scheme == 'isbn' or txt.lower().startswith('urn:isbn'):
                meta['isbn'] = re.sub(r'[^0-9Xx]', '', txt)[-13:]
            elif scheme:
                meta['identifiers'][scheme] = txt
            else:
                meta['identifiers'].setdefault('uid', txt)
        elif tag == _OPF + 'meta':
            name = (el.get('name') or el.get('property') or '').lower()
            content = el.get('content') or txt
            if not content:
                continue
            if name in ('calibre:series', 'belongs-to-collection'):
                meta['series'] = content
            elif name in ('calibre:series_index', 'group-position'):
                try:
                    meta['series_index'] = float(content)
                except ValueError:
                    pass
            elif name == 'calibre:rating':
                try:
                    meta['rating'] = int(round(float(content) / 2))
                except ValueError:
                    pass
    # de-dupe authors, preserve order
    seen, out = set(), []
    for a in meta['authors']:
        if a not in seen:
            seen.add(a)
            out.append(a)
    meta['authors'] = out

## @brief The zip member holding an EPUB's cover image, or None.
def _epub_cover_name(z, opf_root, opf_name) -> str | None:
    return _zip_join(os.path.dirname(opf_name), _opf_cover_href(opf_root), z)

## @brief The href of the image an OPF names as the book's cover, or None.
def _opf_cover_href(opf_root) -> str | None:
    cover_id = None
    for el in opf_root.iter():
        if el.tag == _OPF + 'meta' and (el.get('name') or '').lower() == 'cover':
            cover_id = el.get('content')
    manifest = {}
    for el in opf_root.iter():
        if el.tag == _OPF + 'item':
            manifest[el.get('id')] = (el.get('href'), el.get('media-type') or '')
    if cover_id and cover_id in manifest:
        href = manifest[cover_id][0]
        if href:
            return href
    # properties="cover-image" (epub3)
    for el in opf_root.iter():
        if el.tag == _OPF + 'item' and 'cover-image' in (el.get('properties') or ''):
            return el.get('href')
    # last resort: a manifest image whose name says cover
    for _id, (href, mt) in manifest.items():
        if href and mt.startswith('image/') and 'cover' in href.lower():
            return href
    return None

def _own_cover_href(opf_root):
    """! @brief The cover an OPF came with. @return (href, named): named is False when the OPF
    names a cover this app drew, though a picture called cover is still in the book."""
    named = _opf_cover_href(opf_root)
    items = [el for el in opf_root.iter() if el.tag == _OPF + 'item']
    drawn = next((el.get('href') for el in items if el.get('id') == COVER_ID), None)
    if named != drawn:
        return named, True
    return next((el.get('href') for el in items if el.get('id') != COVER_ID and 'cover' in (el.get('href') or '').lower()
                 and (el.get('media-type') or '').startswith('image/')), None), False


def own_cover(abs_path, fmt):
    """! @brief The cover an EPUB or unpacked book came with, also where one drawn by this
    app was put over it.
    @return (bytes or None, named): see _own_cover_href."""
    try:
        if fmt == 'epub':
            with zipfile.ZipFile(abs_path) as z:
                opf = _epub_opf_name(z)
                href, named = _own_cover_href(ET.fromstring(z.read(opf)))
                member = _zip_join(os.path.dirname(opf), href, z)
                return (z.read(member) if member else None), named
        if fmt == 'opf-folder':
            href, named = _own_cover_href(ET.parse(abs_path).getroot())
            folder = os.path.dirname(os.path.abspath(abs_path))
            path = os.path.normpath(os.path.join(folder, href)) if href else ''
            if path.startswith(folder + os.sep) and os.path.isfile(path):
                with open(path, 'rb') as f:
                    return f.read(), named
    except Exception:
        pass
    return None, False


## @brief A manifest href resolved against the OPF's folder, as a zip member name (or None).
def _zip_join(base, href, z) -> str | None:
    if not href:
        return None
    cand = os.path.normpath(os.path.join(base, href)).replace('\\', '/')
    names = set(z.namelist())
    if cand in names:
        return cand
    if href in names:
        return href
    return None

## @brief An unpacked book's (or a calibre) OPF and the cover image beside it.
def _meta_opf_folder(opf_path: str, meta: dict):
    try:
        root = ET.parse(opf_path).getroot()
    except Exception:
        return
    _parse_opf(root, meta)
    d = os.path.dirname(opf_path)
    named = os.path.normpath(_opf_cover_href(root) or '')
    named = [] if os.path.isabs(named) or named.startswith('..') else [named]
    for cand in named + ['cover.jpg', 'cover.jpeg', 'cover.png']:
        p = os.path.join(d, cand)
        if os.path.isfile(p):
            try:
                with open(p, 'rb') as f:
                    meta['cover_bytes'] = f.read()
            except Exception:
                pass
            break

# -- pdf -----------------------------------------------------------------------
def _meta_pdf(path: str, meta: dict, covers: bool = True):
    """! @brief Info dict + XMP packet, the page count and (covers) the first page as a JPEG."""
    doc = _open_pdf(path)
    if doc is None:
        return
    try:
        info = doc.metadata or {}
        meta['title'] = (info.get('title') or '').strip()
        author = (info.get('author') or '').strip()
        if author:
            meta['authors'] = [a.strip() for a in re.split(r'[;&]| and ', author) if a.strip()]
        # Info has no publisher slot ("producer" is the software that made the
        # PDF); publisher, date, language, series and ISBN come from the XMP.
        meta['description'] = (info.get('subject') or '').strip()
        kw = (info.get('keywords') or '').strip()
        if kw:
            meta['subjects'] = [k.strip() for k in re.split(r'[,;]', kw) if k.strip()]
        meta['page_count'] = doc.page_count
        try:
            read_pdf_xmp(doc.get_xml_metadata() or '', meta)
        except Exception:
            pass
        if covers:
            try:
                pix = doc.load_page(0).get_pixmap(dpi=96)
                meta['cover_bytes'] = pix.tobytes('jpeg') if hasattr(pix, 'tobytes') \
                    else pix.getImageData('jpeg')
            except Exception:
                pass
    finally:
        try:
            doc.close()
        except Exception:
            pass

## @brief The PDF opened with PyMuPDF, or None (not installed, or unreadable).
def _open_pdf(path):
    if not _HAVE_FITZ:
        return None
    try:
        return fitz.open(path)
    except Exception:
        return None


def _meta_comic(path: str, fmt: str, meta: dict):
    """! @brief A comic archive's ComicInfo.xml (its pages and cover are the books module's)."""
    # ComicInfo.xml is the de-facto standard metadata file inside cb* archives.
    data = None
    svc = comicinfo_service()
    try:
        if svc:
            data = svc["read_bytes"](path, fmt)
    except Exception:
        data = None
    if data is None:
        if fmt == 'cbz':
            try:
                with zipfile.ZipFile(path) as z:
                    for n in z.namelist():
                        if os.path.basename(n).lower() == 'comicinfo.xml':
                            data = z.read(n)
                            break
            except Exception:
                pass
    if data:
        _parse_comicinfo(data, meta)

## @brief Fill `meta` from a ComicInfo.xml document.
def _parse_comicinfo(data: bytes, meta: dict):
    try:
        root = ET.fromstring(data)
    except Exception:
        return
    def t(tag):
        el = root.find('{*}' + tag)
        return (el.text or '').strip() if el is not None and el.text else ''
    if t('Title'):
        meta['title'] = t('Title')
    if t('Series'):
        meta['series'] = t('Series')
        if not meta['title']:
            meta['title'] = t('Series')
    if t('Number'):
        try:
            meta['series_index'] = float(t('Number'))
        except ValueError:
            pass
    # Authors are the Writer field (what the app writes); the art credits only
    # stand in when a file names no writer.
    for tag in ('Writer',) if t('Writer') else ('Penciller', 'Inker', 'Colorist'):
        v = t(tag)
        if v:
            meta['authors'].extend(a.strip() for a in v.split(',') if a.strip())
    if t('Publisher'):
        meta['publisher'] = t('Publisher')
    if t('Summary'):
        meta['description'] = t('Summary')
    if t('Year'):
        meta['published'] = '-'.join([t('Year')] + [x.zfill(2) for x in (t('Month'), t('Day')) if x])
    if t('Genre'):
        meta['subjects'] = [g.strip() for g in t('Genre').split(',') if g.strip()]
    if root.find('{*}Tags') is not None:   # ComicInfo's own keyword list (Genre is separate)
        meta['keywords'] = [g.strip() for g in t('Tags').split(',') if g.strip()]
    if t('LanguageISO'):
        meta['language'] = t('LanguageISO')
    if t('Web'):
        meta['source'] = t('Web')
    if t('GTIN'):
        meta['isbn'] = re.sub(r'[^0-9Xx]', '', t('GTIN'))
    if t('CommunityRating'):
        try:
            meta['rating'] = int(round(float(t('CommunityRating'))))
        except ValueError:
            pass

# -- fb2 -----------------------------------------------------------------------
## @brief An FB2's <title-info> / <publish-info> and its first image as the cover.
def _meta_fb2(path: str, meta: dict):
    try:
        root = ET.parse(path).getroot()
    except Exception:
        return
    ns = {'fb': 'http://www.gribuser.ru/xml/fictionbook/2.0'}
    def find(p):
        el = root.find(p, ns)
        return (el.text or '').strip() if el is not None and el.text else ''
    meta['title'] = find('.//fb:title-info/fb:book-title')
    for a in root.findall('.//fb:title-info/fb:author', ns):
        parts = [(a.find(f'fb:{k}', ns).text or '').strip()
                 for k in ('first-name', 'middle-name', 'last-name')
                 if a.find(f'fb:{k}', ns) is not None]
        name = ' '.join(p for p in parts if p)
        if name:
            meta['authors'].append(name)
    meta['language'] = find('.//fb:title-info/fb:lang')
    ann = root.find('.//fb:title-info/fb:annotation', ns)
    if ann is not None:
        meta['description'] = _strip_tags(ET.tostring(ann, encoding='unicode'))
    for g in root.findall('.//fb:title-info/fb:genre', ns):
        if g.text:
            meta['subjects'].append(g.text.strip())
    # <keywords> is FB2's free keyword list (<genre> is a fixed vocabulary)
    if root.find('.//fb:title-info/fb:keywords', ns) is not None:
        kw = find('.//fb:title-info/fb:keywords')
        meta['keywords'] = [k.strip() for k in re.split(r'[,;]', kw) if k.strip()]
    meta['publisher'] = find('.//fb:publish-info/fb:publisher')
    meta['published'] = find('.//fb:publish-info/fb:year')
    isbn = find('.//fb:publish-info/fb:isbn')
    if isbn:
        meta['isbn'] = re.sub(r'[^0-9Xx]', '', isbn)
    seq = root.find('.//fb:title-info/fb:sequence', ns)
    if seq is not None:
        meta['series'] = seq.get('name') or ''
        try:
            meta['series_index'] = float(seq.get('number') or 0) or None
        except ValueError:
            pass
    page = root.find('.//fb:title-info/fb:coverpage/fb:image', ns)
    href = next((v for k, v in page.attrib.items() if k.endswith('href')), '') if page is not None else ''
    pictures = root.findall('.//fb:binary', ns)
    for b in sorted(pictures, key=lambda b: '#' + (b.get('id') or '') != href):
        if (b.get('content-type') or '').startswith('image/') and b.text:
            try:
                meta['cover_bytes'] = _b64.b64decode(b.text)
            except Exception:
                pass
            break

# -- mobi / azw ----------------------------------------------------------------
def _meta_mobi(path: str, meta: dict, covers: bool = True):
    """! @brief A MOBI book's EXTH records, in the encoding its header names, and (covers)
    its cover picture."""
    try:
        h = mobi_exth.first_header(path)
    except (OSError, ValueError, struct.error):
        return

    def one(kind):
        """! @brief The last text of a record type, '' without one."""
        return _html.unescape((h.values(kind) or [''])[-1])
    meta['title'] = one(503) or _html.unescape(h.title)
    meta['authors'] = [_html.unescape(a) for a in h.values(100)]
    meta['subjects'] = [_html.unescape(s) for s in h.values(105)]
    meta['publisher'] = one(101)
    meta['description'] = _strip_tags((h.values(103) or [''])[-1])
    meta['isbn'] = re.sub(r'[^0-9Xx]', '', one(104))
    meta['published'] = one(106)[:10]
    meta['language'] = one(524)
    asin = one(113)
    if asin:
        meta['identifiers']['asin'] = asin
    if covers:
        meta['cover_bytes'] = mobi_exth.cover(path)

# -- docx / html / text --------------------------------------------------------
def _meta_docx(path: str, meta: dict):
    """! @brief A Word document's core and custom properties, and its thumbnail as the cover."""
    with zipfile.ZipFile(path) as z:
        thumb = next((n for n in z.namelist() if n.lower().startswith('docprops/thumbnail.')
                      and n.lower().rsplit('.', 1)[-1] in ('jpeg', 'jpg', 'png')), None)
        if thumb:
            meta['cover_bytes'] = z.read(thumb)
        core, custom = docx_part(z, 'core'), docx_part(z, 'custom')
        core, custom = core and z.read(core), custom and z.read(custom)
    if custom:
        _docx_custom(ET.fromstring(custom), meta)
    if not core:
        return
    root = ET.fromstring(core)
    CP = '{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}'
    for el in root.iter():
        txt = (el.text or '').strip()
        if not txt:
            continue
        if el.tag == _DC + 'title':
            meta['title'] = txt
        elif el.tag == _DC + 'creator':
            meta['authors'].extend(a.strip() for a in txt.split(';') if a.strip())
        elif el.tag == _DC + 'description':
            meta['description'] = txt
        elif el.tag == _DC + 'language':
            meta['language'] = txt
        elif el.tag == CP + 'category':
            meta['series'] = txt
        elif el.tag == _DC + 'subject':
            meta['subjects'] = [k.strip() for k in re.split(r'[,;]', txt) if k.strip()]
    # cp:keywords is the document's keyword list (Word / Explorer "Tags"); dc:subject its subject
    kw = root.find(CP + 'keywords')
    if kw is not None:
        meta['keywords'] = [k.strip() for k in re.split(r'[,;]', kw.text or '') if k.strip()]

def _docx_custom(root, meta: dict):
    """! @brief The book fields among a Word document's custom properties."""
    have = {(el.get('name') or '').lower(): ''.join(el.itertext()).strip() for el in root}
    for key, name in DOCX_CUSTOM.items():
        v = have.get(name.lower())
        if not v:
            continue
        try:
            meta[key] = {'rating': lambda t: max(0, min(5, int(float(t)))), 'series_index': float,
                         'isbn': lambda t: re.sub(r'[^0-9Xx]', '', t)}.get(key, str)(v)
        except ValueError:
            pass


## @brief An HTML book's <title> and <meta> tags.
def _meta_html(path: str, meta: dict):
    head = _read_head(path, 65536).decode('utf-8', 'replace')
    m = re.search(r'<title[^>]*>(.*?)</title>', head, re.I | re.S)
    if m:
        meta['title'] = _html.unescape(_strip_tags(m.group(1))).strip()
    for name, key in (('author', 'author'), ('description', 'description'),
                      ('keywords', 'subjects'), ('dc.publisher', 'publisher'),
                      ('dc.date', 'published'), ('dc.language', 'language'),
                      ('dc.source', 'source'), ('calibre:series', 'series'),
                      ('dc.identifier', 'isbn')):
        m = re.search(rf'<meta[^>]+name=["\']{re.escape(name)}["\'][^>]+content=["\'](.*?)["\']',
                      head, re.I | re.S)
        if m:
            v = _html.unescape(m.group(1)).strip()
            if key == 'author':
                meta['authors'].extend(a.strip() for a in v.split(',') if a.strip())
            elif key == 'subjects':
                meta['subjects'] = [k.strip() for k in re.split(r'[,;]', v) if k.strip()]
            elif key == 'isbn':
                if v.lower().startswith('urn:isbn'):
                    meta['isbn'] = re.sub(r'[^0-9Xx]', '', v)
            else:
                meta[key] = v
    if 'archiveofourown.org' in head:
        m = re.search(r'archiveofourown\.org/works/(\d+)', head)
        if m:
            meta['identifiers']['ao3'] = m.group(1)

## @brief A plain-text book's Project Gutenberg style header (Title: / Author: / Language:).
def _meta_text(path: str, meta: dict):
    head = _read_head(path, 8192).decode('utf-8', 'replace')
    lines = [l.strip() for l in head.splitlines() if l.strip()][:12]
    # Project Gutenberg headers are extremely regular and extremely common.
    for l in lines:
        m = re.match(r'^(?:Title|TITLE):\s*(.+)$', l)
        if m:
            meta['title'] = m.group(1).strip()
        m = re.match(r'^(?:Author|AUTHOR):\s*(.+)$', l)
        if m:
            meta['authors'].append(m.group(1).strip())
        m = re.match(r'^Language:\s*(.+)$', l)
        if m:
            meta['language'] = m.group(1).strip()[:16]
    if not meta['title'] and lines:
        first = lines[0]
        if len(first) < 120:
            meta['title'] = first

