"""!
@file book_meta_write.py
@brief Write a book's editable metadata into the book file itself.

Every format that has a metadata home gets its fields written there, so the
file stays the source of truth and carries its metadata to any other reader:

    format          destination
    epub            OPF <metadata>: dc:title / creator / publisher / date /
                    language / description / subject / source / identifier,
                    calibre:series + series_index + rating, and EPUB 3
                    belongs-to-collection + group-position
    opf-folder      the same OPF, written in place
    pdf             Info dict (Title / Author / Subject / Keywords) + an XMP
                    packet (dc:*, prism:seriesTitle / seriesNumber / isbn,
                    calibre:series)
    cbz / cbt / cb7 ComicInfo.xml (the comics module's "comicinfo" service;
                    cbz also without it)
    fb2             <title-info> / <publish-info>
    docx            the core properties, and custom properties for what they have no
                    slot for (publisher, date, ISBN, rating, series number, source)
    html            <title> and <meta> in <head>
    mobi / azw3     the EXTH header (mobi_exth.py); what it has no record for
                    (series, source) goes to the XMP sidecar too, and all of it
                    for a copy-protected book
    anything else   the app's XMP sidecar (<stem>.xmp): dc:* + prism:*
                    (description -> dc:description; dc:subject is written by
                    whoever writes keywords, through the metadata service, and
                    never here)

Fields: title, authors, series, series_index, publisher, published, language,
isbn, identifiers, description, subjects, source, rating (0..5), and `keywords`
(only when given: the format's own keyword list, the native home of dc:subject).
Where a format has a keyword field of its own, `keywords` go there and `subjects`
to its genre / subject field (ComicInfo Tags / Genre, FB2 keywords / genre, DOCX
cp:keywords / dc:subject); where it has one list only (EPUB dc:subject, PDF
Keywords, HTML keywords) both land in it. Only DB-only data stays out of the file:
reading progress, bookmarks, text chunks, embeddings, triage decisions.

write(abs_path, fmt, fields) -> {"written": bool, "target": str, "error": str}

A generated cover (book_cover.py, for a book with none) goes into the format's
own cover slot with write_cover(abs_path, fmt, jpeg): EPUB / OPF folder a manifest
image item (EPUB 3 cover-image) + <meta name="cover">, FB2 <coverpage> + <binary>,
DOCX the package thumbnail (docProps/thumbnail.jpeg). PDFs and comics have none to
fill: their first page is their cover.
"""
import os
import re
import shutil
import tempfile
import zipfile
import html as _h
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as _xesc

import base64
from optional_deps import optional_import
from . import mobi_exth

fitz, _HAVE_FITZ = optional_import("pymupdf", quiet=True)   # PyMuPDF (new name)
if not _HAVE_FITZ:
    fitz, _HAVE_FITZ = optional_import("fitz", quiet=True)  # PyMuPDF < 1.24

DC_NS = "http://purl.org/dc/elements/1.1/"
OPF_NS = "http://www.idpf.org/2007/opf"
FB2_NS = "http://www.gribuser.ru/xml/fictionbook/2.0"
CP_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
DCTERMS_NS = "http://purl.org/dc/terms/"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
CALIBRE_NS = "http://calibre-ebook.com/xmp-namespace"
CALIBRE_SI_NS = "http://calibre-ebook.com/xmp-namespace-series-index"
CUSTOM_NS = "http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"
VT_NS = "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"
_DC = "{%s}" % DC_NS
_OPF = "{%s}" % OPF_NS
_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
## @property _CONTROL
# Characters XML can't hold.
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")

COMIC_FMTS = ("cbz", "cbt", "cb7")
EMBEDDED_FMTS = ("epub", "opf-folder", "pdf", "fb2", "docx", "html") + COMIC_FMTS


def _register_ns():
    """! @brief Keep the usual prefixes when ElementTree re-serialises XML."""
    for p, u in (("dc", DC_NS), ("opf", OPF_NS), ("dcterms", DCTERMS_NS), ("xsi", XSI_NS),
                 ("cp", CP_NS), ("vt", VT_NS)):
        ET.register_namespace(p, u)


def _subjects(fields):
    """! @brief subjects + keywords, de-duplicated case-insensitively, order kept."""
    seen, out = set(), []
    for s in list(fields.get("subjects") or []) + list(fields.get("keywords") or []):
        s = str(s).strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out


def _isbn(v):
    return re.sub(r"[^0-9Xx]", "", str(v or ""))


def _num(v):
    """! @brief Series index as text: 3.0 -> "3", 2.5 -> "2.5"."""
    if v in (None, ""):
        return ""
    try:
        f = float(v)
        return str(int(f)) if f == int(f) else str(f)
    except (TypeError, ValueError):
        return str(v)


def _atomic_replace(path, writer):
    """! @brief Write a new version next to `path` with writer(tmp_path), then
    swap it in, so a crash never leaves a half-written book."""
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".cimtmp-", suffix=os.path.splitext(path)[1], dir=d)
    os.close(fd)
    try:
        writer(tmp)
        try:
            shutil.copymode(path, tmp)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _rewrite_zip(path, replace, drop=()):
    """! @brief Copy a zip with some members replaced ({name: bytes}); an EPUB's
    `mimetype` stays first and stored, as the format requires.
    @param drop  names of members to leave out."""
    def w(tmp):
        with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w") as dst:
            names = src.namelist()
            order = (["mimetype"] if "mimetype" in names else []) + [n for n in names if n != "mimetype"]
            for n in order:
                if n in drop and n not in replace:
                    continue
                info = src.getinfo(n)
                data = replace.get(n, None)
                if data is None:
                    data = src.read(n)
                zi = zipfile.ZipInfo(n, date_time=info.date_time)
                zi.external_attr = info.external_attr
                zi.compress_type = zipfile.ZIP_STORED if n == "mimetype" else info.compress_type
                dst.writestr(zi, data)
            for n, data in replace.items():
                if n not in names:
                    dst.writestr(n, data, compress_type=zipfile.ZIP_DEFLATED)
    _atomic_replace(path, w)


# -- EPUB / OPF -----------------------------------------------------------------
def update_opf(opf_bytes, fields):
    """! @brief Return the OPF document with the editable fields rewritten.
    Elements for fields not in `fields` are left untouched."""
    _register_ns()
    root = ET.fromstring(opf_bytes)
    md = root.find(_OPF + "metadata")
    if md is None:
        md = ET.SubElement(root, _OPF + "metadata")
    uid_id = root.get("unique-identifier")
    epub3 = str(root.get("version") or "").startswith("3")

    def drop(pred):
        for el in list(md):
            if pred(el):
                md.remove(el)

    def add(tag, text, **attrs):
        el = ET.SubElement(md, tag, attrs)
        el.text = text
        return el

    def meta_name(el):
        return (el.get("name") or el.get("property") or "").lower()

    if "title" in fields:
        drop(lambda e: e.tag == _DC + "title")
        if fields["title"]:
            add(_DC + "title", fields["title"])
    if "authors" in fields:
        drop(lambda e: e.tag == _DC + "creator" and
             (e.get(_OPF + "role") or e.get("role") or "aut") == "aut")
        for a in fields["authors"] or []:
            add(_DC + "creator", a, **({_OPF + "role": "aut"} if not epub3 else {}))
    for key, tag in (("publisher", "publisher"), ("language", "language"),
                     ("description", "description"), ("source", "source")):
        if key in fields:
            if key == "language" and not fields[key]:
                continue                        # an EPUB must keep a language
            drop(lambda e, t=tag: e.tag == _DC + t)
            if fields[key]:
                add(_DC + tag, fields[key])
    if "published" in fields:
        drop(lambda e: e.tag == _DC + "date" and
             (e.get(_OPF + "event") or "publication") == "publication")
        if fields["published"]:
            add(_DC + "date", fields["published"])
    if "subjects" in fields or "keywords" in fields:
        drop(lambda e: e.tag == _DC + "subject")
        for s in _subjects(fields):
            add(_DC + "subject", s)
    if "isbn" in fields:
        def is_isbn(e):
            if e.tag != _DC + "identifier":
                return False
            scheme = (e.get(_OPF + "scheme") or e.get("scheme") or "").lower()
            return scheme == "isbn" or (e.text or "").lower().startswith("urn:isbn")
        uid_el = next((e for e in md if e.tag == _DC + "identifier" and e.get("id") == uid_id), None)
        if uid_el is not None and is_isbn(uid_el):
            uid_el.text = f"urn:isbn:{_isbn(fields['isbn'])}" if fields["isbn"] else uid_el.text
        else:
            drop(is_isbn)
            if fields["isbn"]:
                add(_DC + "identifier", f"urn:isbn:{_isbn(fields['isbn'])}")
    if "identifiers" in fields:
        for scheme, val in (fields["identifiers"] or {}).items():
            if scheme in ("uid", "isbn") or not val:
                continue
            drop(lambda e, s=scheme: e.tag == _DC + "identifier" and
                 (e.get(_OPF + "scheme") or "").lower() == s.lower() and e.get("id") != uid_id)
            add(_DC + "identifier", str(val), **{_OPF + "scheme": scheme})
    if "series" in fields or "series_index" in fields:
        coll_ids = {("#" + e.get("id")) for e in md
                    if e.tag == _OPF + "meta" and meta_name(e) == "belongs-to-collection" and e.get("id")}
        drop(lambda e: e.tag == _OPF + "meta" and (
            meta_name(e) in ("calibre:series", "calibre:series_index", "belongs-to-collection")
            or (meta_name(e) in ("group-position", "collection-type") and e.get("refines") in coll_ids)))
        series = fields.get("series") or ""
        if series:
            ET.SubElement(md, _OPF + "meta", {"name": "calibre:series", "content": series})
            idx = _num(fields.get("series_index"))
            if idx:
                ET.SubElement(md, _OPF + "meta", {"name": "calibre:series_index", "content": idx})
            if epub3:
                add(_OPF + "meta", series, property="belongs-to-collection", id="cim-series")
                add(_OPF + "meta", "series", refines="#cim-series", property="collection-type")
                if idx:
                    add(_OPF + "meta", idx, refines="#cim-series", property="group-position")
    if "rating" in fields:
        drop(lambda e: e.tag == _OPF + "meta" and meta_name(e) == "calibre:rating")
        r = int(fields["rating"] or 0)
        if r:
            ET.SubElement(md, _OPF + "meta", {"name": "calibre:rating", "content": str(r * 2)})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def opf_name(z):
    """! @brief The OPF package document's path inside an EPUB zip."""
    try:
        container = ET.fromstring(z.read("META-INF/container.xml"))
        for rf in container.iter():
            if rf.tag.endswith("rootfile") and rf.get("full-path"):
                return rf.get("full-path")
    except Exception:
        pass
    return next((n for n in z.namelist() if n.lower().endswith(".opf")), None)


def _write_epub(path, fields):
    with zipfile.ZipFile(path) as z:
        opf = opf_name(z)
        if not opf:
            raise ValueError("no OPF package document")
        data = z.read(opf)
    _rewrite_zip(path, {opf: update_opf(data, fields)})
    return path


def _write_opf_folder(path, fields):
    with open(path, "rb") as f:
        data = update_opf(f.read(), fields)
    _atomic_replace(path, lambda tmp: open(tmp, "wb").write(data))
    return path


# -- PDF ------------------------------------------------------------------------
def _xmp_packet(fields):
    """! @brief A minimal XMP packet carrying the book fields (PDF metadata stream)."""
    def e(text):
        """! @brief Text as XML content."""
        return _xesc(_CONTROL.sub("", text))
    def seq(tag, kind, items):
        if not items:
            return ""
        lis = "".join(f"<rdf:li>{e(str(i))}</rdf:li>" for i in items)
        return f"<{tag}><rdf:{kind}>{lis}</rdf:{kind}></{tag}>"
    def alt(tag, val):
        return f'<{tag}><rdf:Alt><rdf:li xml:lang="x-default">{e(val)}</rdf:li></rdf:Alt></{tag}>' if val else ""
    def simple(tag, val):
        return f"<{tag}>{e(str(val))}</{tag}>" if val not in (None, "") else ""
    def calibre_series():
        """! @brief The series and its number the way calibre stores them."""
        if not fields.get("series"):
            return ""
        return (f'<calibre:series rdf:parseType="Resource"><rdf:value>{e(fields["series"])}</rdf:value>'
                + simple("calibreSI:series_index", _num(fields.get("series_index"))) + "</calibre:series>")
    body = "".join((
        alt("dc:title", fields.get("title") or ""),
        seq("dc:creator", "Seq", fields.get("authors") or []),
        seq("dc:publisher", "Bag", [fields["publisher"]] if fields.get("publisher") else []),
        seq("dc:date", "Seq", [fields["published"]] if fields.get("published") else []),
        seq("dc:language", "Bag", [fields["language"]] if fields.get("language") else []),
        alt("dc:description", fields.get("description") or ""),
        seq("dc:subject", "Bag", _subjects(fields)),
        simple("dc:source", fields.get("source")),
        simple("prism:isbn", _isbn(fields.get("isbn"))),
        simple("prism:seriesTitle", fields.get("series")),
        simple("prism:seriesNumber", _num(fields.get("series_index"))),
        calibre_series(),
        simple("xmp:Rating", int(fields["rating"]) if fields.get("rating") else ""),
    ))
    return ('<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:prism="http://prismstandard.org/namespaces/basic/3.0/" xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
            f'xmlns:calibre="{CALIBRE_NS}" xmlns:calibreSI="{CALIBRE_SI_NS}">'
            f"{body}</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end=\"w\"?>")


def _xmp_family(uri):
    """! @brief The short name of an XMP namespace, whatever its version ("" for others)."""
    if uri == DC_NS:
        return "dc"
    if uri == "http://ns.adobe.com/xap/1.0/":
        return "xmp"
    if uri == CALIBRE_NS:
        return "calibre"
    return "prism" if "prismstandard.org" in uri else ""


def _xmp_values(xml):
    """! @brief The top-level properties of an XMP packet.
    @return {"dc:publisher": [texts], ...}, names in lower case; {} when it can't be parsed."""
    m = re.search(r"<(?:\w+:)?(xmpmeta|RDF)\b.*</(?:\w+:)?\1\s*>", _CONTROL.sub("", xml or ""), re.S)
    try:
        root = ET.fromstring(m.group(0)) if m else None
    except ET.ParseError:
        root = None
    out = {}

    def put(tag, texts):
        """! @brief Keep the non-empty texts of one property."""
        uri, _, local = tag[1:].partition("}")
        fam = _xmp_family(uri) if tag.startswith("{") else ""
        texts = [t.strip() for t in texts if t and t.strip()]
        if fam and texts:
            out.setdefault(f"{fam}:{local.lower()}", texts)
    for desc in root.iter(_RDF + "Description") if root is not None else ():
        for k, v in desc.attrib.items():
            put(k, [v])
        for el in desc:
            items = list(el.iter(_RDF + "li")) or list(el.iter(_RDF + "value")) or [el]
            put(el.tag, ["".join(i.itertext()) for i in items])
            index = next((e.text for e in el.iter() if e.tag.endswith("}series_index")), None)
            if index:
                put("{%s}series_index" % CALIBRE_NS, [index])
    return out


def read_pdf_xmp(xml, meta):
    """! @brief Fill fields the PDF Info dict has no slot for from its XMP packet
    (publisher, date, language, source, series, ISBN, rating), calibre's series included."""
    x = _xmp_values(xml)

    def first(*names):
        """! @brief The first text of the first property that has one."""
        return next((x[n][0] for n in names if n in x), "")
    if first("dc:publisher"):
        meta["publisher"] = first("dc:publisher")
    for key, names in (("published", ("dc:date",)), ("language", ("dc:language",)),
                       ("source", ("dc:source",)), ("series", ("prism:seriestitle", "calibre:series"))):
        v = first(*names)
        if v and not meta.get(key):
            meta[key] = v[:10] if key == "published" else v
    if first("prism:isbn") and not meta.get("isbn"):
        meta["isbn"] = _isbn(first("prism:isbn"))
    for key, names, conv in (("series_index", ("prism:seriesnumber", "calibre:series_index"), float),
                             ("rating", ("xmp:rating",), lambda r: max(0, min(5, int(float(r)))))):
        v = first(*names)
        if v and meta.get(key) is None:
            try:
                meta[key] = conv(v)
            except ValueError:
                pass


def _write_pdf(path, fields):
    if not _HAVE_FITZ:
        raise RuntimeError("PyMuPDF not installed")
    doc = fitz.open(path)
    try:
        if doc.needs_pass:
            raise ValueError("encrypted PDF")
        info = dict(doc.metadata or {})
        info.update({"title": fields.get("title") or "",
                     "author": "; ".join(fields.get("authors") or []),
                     "subject": fields.get("description") or "",
                     "keywords": ", ".join(_subjects(fields))})
        doc.set_metadata({k: v for k, v in info.items()
                          if k in ("title", "author", "subject", "keywords", "creator",
                                   "producer", "creationDate", "modDate", "trapped")})
        doc.set_xml_metadata(_xmp_packet(fields))
        _atomic_replace(path, lambda tmp: doc.save(tmp, garbage=0, deflate=True))
    finally:
        doc.close()
    return path


# -- comics (ComicInfo.xml) -------------------------------------------------------
def comicinfo_patch(fields):
    """! @brief ComicInfo.xml values for the book fields."""
    p = {}
    if "title" in fields:
        p["Title"] = fields["title"] or ""
    if "series" in fields:
        p["Series"] = fields["series"] or ""
    if "series_index" in fields:
        p["Number"] = _num(fields["series_index"])
    if "authors" in fields:
        p["Writer"] = ", ".join(fields["authors"] or [])
    if "publisher" in fields:
        p["Publisher"] = fields["publisher"] or ""
    if "description" in fields:
        p["Summary"] = fields["description"] or ""
    if "published" in fields:
        parts = (fields["published"] or "").split("-")
        for i, k in enumerate(("Year", "Month", "Day")):
            p[k] = parts[i].lstrip("0") if i < len(parts) and parts[i] else ""
    if "subjects" in fields:
        p["Genre"] = ", ".join(fields["subjects"] or [])
    if "keywords" in fields:
        p["Tags"] = ", ".join(fields["keywords"] or [])
    if "language" in fields:
        p["LanguageISO"] = fields["language"] or ""
    if "source" in fields:
        p["Web"] = fields["source"] or ""
    if "isbn" in fields:
        p["GTIN"] = _isbn(fields["isbn"])
    if "rating" in fields:
        p["CommunityRating"] = str(int(fields["rating"] or 0)) if fields["rating"] else ""
    return p


def _write_comic(path, fmt, fields, comicinfo=None):
    """! @brief ComicInfo.xml through the comics module's `comicinfo` service
    (cbz / cbt / cb7); without it, written here (cbz only)."""
    patch = comicinfo_patch(fields)
    if comicinfo and comicinfo["can_write"](fmt):
        res = comicinfo["write"](path, fmt, patch)
        if isinstance(res, dict) and res.get("success") is False:
            raise ValueError(res.get("error") or "ComicInfo write failed")
        return path
    if fmt != "cbz":
        raise ValueError(f"{fmt}: ComicInfo needs the comics module")
    with zipfile.ZipFile(path) as z:
        name = next((n for n in z.namelist() if os.path.basename(n).lower() == "comicinfo.xml"), None)
        root = ET.fromstring(z.read(name)) if name else ET.Element("ComicInfo")
    for k, v in patch.items():
        el = root.find(k)
        if not v:
            if el is not None:
                root.remove(el)
            continue
        if el is None:
            el = ET.SubElement(root, k)
        el.text = v
    _rewrite_zip(path, {name or "ComicInfo.xml": ET.tostring(root, encoding="utf-8", xml_declaration=True)})
    return path


# -- FB2 ------------------------------------------------------------------------
def _write_fb2(path, fields):
    ET.register_namespace("", FB2_NS)
    ET.register_namespace("l", "http://www.w3.org/1999/xlink")
    tree = ET.parse(path)
    root = tree.getroot()
    n = "{%s}" % FB2_NS
    desc = root.find(n + "description")
    if desc is None:
        desc = ET.Element(n + "description")
        root.insert(0, desc)
    ti = desc.find(n + "title-info")
    if ti is None:
        ti = ET.SubElement(desc, n + "title-info")

    def setone(parent, tag, text):
        el = parent.find(n + tag)
        if not text:
            if el is not None:
                parent.remove(el)
            return None
        if el is None:
            el = ET.SubElement(parent, n + tag)
        el.text = text
        return el

    if "authors" in fields:
        for a in ti.findall(n + "author"):
            ti.remove(a)
        for i, a in enumerate(fields["authors"] or []):
            el = ET.Element(n + "author")
            parts = a.split()
            ET.SubElement(el, n + "first-name").text = " ".join(parts[:-1]) or a
            if len(parts) > 1:
                ET.SubElement(el, n + "last-name").text = parts[-1]
            ti.insert(i, el)
    if "title" in fields:
        setone(ti, "book-title", fields["title"])
    if "subjects" in fields:
        for g in ti.findall(n + "genre"):
            ti.remove(g)
        for i, s in enumerate(fields["subjects"] or []):
            g = ET.Element(n + "genre")
            g.text = s
            ti.insert(i, g)
    if "description" in fields:
        ann = ti.find(n + "annotation")
        if ann is not None:
            ti.remove(ann)
        if fields["description"]:
            ann = ET.SubElement(ti, n + "annotation")
            for para in [p for p in fields["description"].split("\n") if p.strip()]:
                ET.SubElement(ann, n + "p").text = para.strip()
    if "keywords" in fields:
        # FB2's free keyword list; title-info order: genre, author, book-title, annotation,
        # keywords, date, ...
        for k in ti.findall(n + "keywords"):
            ti.remove(k)
        if fields["keywords"]:
            kids = list(ti)
            after = [i for i, el in enumerate(kids)
                     if el.tag in (n + "genre", n + "author", n + "book-title", n + "annotation")]
            el = ET.Element(n + "keywords")
            el.text = ", ".join(fields["keywords"])
            ti.insert(after[-1] + 1 if after else 0, el)
    if "language" in fields:
        setone(ti, "lang", fields["language"])
    if "series" in fields or "series_index" in fields:
        for s in ti.findall(n + "sequence"):
            ti.remove(s)
        if fields.get("series"):
            attrs = {"name": fields["series"]}
            if _num(fields.get("series_index")):
                attrs["number"] = _num(fields["series_index"])
            ET.SubElement(ti, n + "sequence", attrs)
    if any(k in fields for k in ("publisher", "published", "isbn")):
        pi = desc.find(n + "publish-info")
        if pi is None:
            pi = ET.SubElement(desc, n + "publish-info")
        if "publisher" in fields:
            setone(pi, "publisher", fields["publisher"])
        if "published" in fields:
            setone(pi, "year", (fields["published"] or "")[:4])
        if "isbn" in fields:
            setone(pi, "isbn", _isbn(fields["isbn"]))
    _atomic_replace(path, lambda tmp: tree.write(tmp, encoding="utf-8", xml_declaration=True))
    return path


# -- DOCX -------------------------------------------------------------------------
_OPC_CT = "http://schemas.openxmlformats.org/package/2006/content-types"
_OPC_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_OPC_THUMB = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"
_CT_PART, _RELS_PART = "[Content_Types].xml", "_rels/.rels"
## @property _CORE_PART
# (name, content type, relationship type) of a document's core properties.
_CORE_PART = ("docProps/core.xml", "application/vnd.openxmlformats-package.core-properties+xml",
              "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties")
## @property _CUSTOM_PART
# The same for its custom properties.
_CUSTOM_PART = ("docProps/custom.xml", "application/vnd.openxmlformats-officedocument.custom-properties+xml",
                "http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties")
## @property DOCX_CUSTOM
# Book field -> the custom property of a Word document that holds it.
DOCX_CUSTOM = {"publisher": "Publisher", "published": "Published", "isbn": "ISBN", "rating": "Rating",
               "series_index": "Series Number", "source": "Source"}


def _xml_bytes(root, default_ns):
    """! @brief An XML part serialised with `default_ns` as its default namespace."""
    ET.register_namespace("", default_ns)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def docx_part(z, kind):
    """! @brief The member that holds a document's "core" or "custom" properties, or None."""
    name, _ctype, rtype = {"core": _CORE_PART, "custom": _CUSTOM_PART}[kind]
    names = set(z.namelist())
    try:
        rels = ET.fromstring(z.read(_RELS_PART))
    except (KeyError, ET.ParseError):
        rels = ()
    tail = rtype.rsplit("/", 1)[-1]
    linked = [(el.get("Target") or "").lstrip("/") for el in rels
              if (el.get("Type") or "").rsplit("/", 1)[-1] == tail]
    return next((n for n in linked + [name] if n in names), None)


def _add_relationship(rels, rtype, target):
    """! @brief Point the package at a part, in place of any other of that type."""
    for el in list(rels):
        if el.get("Type") == rtype:
            rels.remove(el)
    ids = {el.get("Id") for el in rels}
    rid = next("rId%d" % i for i in range(1, 10000) if "rId%d" % i not in ids)
    ET.SubElement(rels, "{%s}Relationship" % _OPC_REL, {"Id": rid, "Type": rtype, "Target": target})


def _set_custom(root, name, value):
    """! @brief Set a custom property of a Word document ("" removes it)."""
    tag = "{%s}property" % CUSTOM_NS
    for el in [e for e in root.findall(tag) if (e.get("name") or "").lower() == name.lower()]:
        root.remove(el)
    if not value:
        return
    pids = [int(e.get("pid")) for e in root.findall(tag) if (e.get("pid") or "").isdigit()]
    el = ET.SubElement(root, tag, {"fmtid": "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}",
                                   "pid": str(max(pids + [1]) + 1), "name": name})
    ET.SubElement(el, "{%s}lpwstr" % VT_NS).text = _CONTROL.sub("", value)


def _write_docx(path, fields):
    """! @brief The core and custom properties of a Word document; a part it lacks is added
    with its content type and relationship."""
    _register_ns()
    with zipfile.ZipFile(path) as z:
        core_name, custom_name = docx_part(z, "core"), docx_part(z, "custom")
        root = ET.fromstring(z.read(core_name)) if core_name else ET.Element("{%s}coreProperties" % CP_NS)
        custom = ET.fromstring(z.read(custom_name)) if custom_name else ET.Element("{%s}Properties" % CUSTOM_NS)
        types, rels = ET.fromstring(z.read(_CT_PART)), ET.fromstring(z.read(_RELS_PART))

    def setone(tag, text):
        """! @brief Set one core property, added only when there is something to say."""
        el = root.find(tag)
        if el is None:
            if not text:
                return
            el = ET.SubElement(root, tag)
        el.text = _CONTROL.sub("", text or "")
    for key, tag, sep in (("title", _DC + "title", ""), ("authors", _DC + "creator", "; "),
                          ("description", _DC + "description", ""), ("keywords", "{%s}keywords" % CP_NS, ", "),
                          ("subjects", _DC + "subject", ", "), ("language", _DC + "language", ""),
                          ("series", "{%s}category" % CP_NS, "")):
        if key in fields:
            setone(tag, sep.join(fields[key] or []) if sep else fields[key])
    for key, name in DOCX_CUSTOM.items():
        if key in fields:
            v = fields[key]
            _set_custom(custom, name, _num(v) if key == "series_index" else _isbn(v) if key == "isbn"
                        else str(v or ""))
    out = {core_name or _CORE_PART[0]: ET.tostring(root, encoding="utf-8", xml_declaration=True)}
    if custom_name or len(custom):
        out[custom_name or _CUSTOM_PART[0]] = _xml_bytes(custom, CUSTOM_NS)
    new = [p for p, had in ((_CORE_PART, core_name), (_CUSTOM_PART, custom_name)) if not had and p[0] in out]
    for name, ctype, rtype in new:
        ET.SubElement(types, "{%s}Override" % _OPC_CT, {"PartName": "/" + name, "ContentType": ctype})
        _add_relationship(rels, rtype, name)
    if new:
        out[_CT_PART], out[_RELS_PART] = _xml_bytes(types, _OPC_CT), _xml_bytes(rels, _OPC_REL)
    _rewrite_zip(path, out)
    return path


# -- HTML ---------------------------------------------------------------------------
def _write_html(path, fields):
    with open(path, "rb") as f:
        raw = f.read()
    text = raw.decode("utf-8", "replace")
    m = re.search(r"<head[^>]*>(.*?)</head>", text, re.I | re.S)
    if not m:
        raise ValueError("no <head>")
    head = m.group(1)
    def set_meta(head, name, val):
        head = re.sub(rf'\s*<meta[^>]+name=["\']{re.escape(name)}["\'][^>]*>', "", head, flags=re.I)
        if val:
            head += f'\n<meta name="{name}" content="{_h.escape(val, quote=True)}">'
        return head
    if "title" in fields:
        head = re.sub(r"\s*<title[^>]*>.*?</title>", "", head, flags=re.I | re.S)
        if fields["title"]:
            head = f"\n<title>{_h.escape(fields['title'])}</title>" + head
    if "authors" in fields:
        head = set_meta(head, "author", ", ".join(fields["authors"] or []))
    if "description" in fields:
        head = set_meta(head, "description", fields["description"])
    if "subjects" in fields or "keywords" in fields:
        head = set_meta(head, "keywords", ", ".join(_subjects(fields)))
    for key, name in (("publisher", "dc.publisher"), ("published", "dc.date"),
                      ("language", "dc.language"), ("source", "dc.source"),
                      ("series", "calibre:series")):
        if key in fields:
            head = set_meta(head, name, fields[key])
    if "isbn" in fields:
        head = set_meta(head, "dc.identifier", f"urn:isbn:{_isbn(fields['isbn'])}" if fields["isbn"] else "")
    new = text[:m.start(1)] + head + "\n" + text[m.end(1):]
    _atomic_replace(path, lambda tmp: open(tmp, "wb").write(new.encode("utf-8")))
    return path


# -- sidecar ---------------------------------------------------------------------------
def sidecar_patch(fields):
    """! @brief XMP sidecar tokens for formats without an embedded home (plain text, ...). Same homes as everywhere else in the app: description is
    dc:description, the publisher's subjects prism:Genre. dc:subject (the flat
    keywords) and the keyword trees are written through the metadata service by
    whoever writes keywords, and are left alone here. A field
    given empty maps to None, which deletes the property, so a cleared value
    doesn't come back from the sidecar on re-index."""
    p = {}
    if "description" in fields:
        p["dc.description"] = fields["description"] or None
    if "title" in fields:
        p["dc.title"] = fields["title"] or None
    if "authors" in fields:
        p["dc.creator"] = list(fields["authors"] or []) or None
    if "publisher" in fields:
        p["dc.publisher"] = [fields["publisher"]] if fields["publisher"] else None
    if "published" in fields:
        p["dc.date"] = [fields["published"]] if fields["published"] else None
    if "language" in fields:
        p["dc.language"] = [fields["language"]] if fields["language"] else None
    if "source" in fields:
        p["dc.source"] = fields["source"] or None
    if "isbn" in fields:
        p["prism.ISBN"] = _isbn(fields["isbn"]) or None
    if "series" in fields:
        p["prism.SeriesTitle"] = fields["series"] or None
    if "series_index" in fields:
        p["prism.SeriesNumber"] = _num(fields["series_index"]) or None
    if "subjects" in fields:
        p["prism.Genre"] = list(fields["subjects"] or []) or None
    return p


# -- covers -------------------------------------------------------------------------
## @brief Names a generated cover is stored under (also how a second run sees it is there).
COVER_ID = "cim-cover"
COVER_NAME = "cim-cover.jpg"
## @brief Names a cover set with set_cover is stored under, so no redraw takes it for a drawing.
PICKED_ID = "cim-picked-cover"
PICKED_NAME = "cim-picked-cover.jpg"
## @brief Formats with a standard cover slot (others keep the cover in the app's cache only).
COVER_FMTS = ("epub", "opf-folder", "fb2", "docx")


def _opf_with_cover(opf_bytes, picked=False):
    """! @brief The OPF with a cover image item (EPUB 3 `cover-image`) and the EPUB 2
    `<meta name="cover">` that older readers look for.
    @param picked  replace any other cover, else None when a generated one is there."""
    _register_ns()
    cover_id, href = (PICKED_ID, PICKED_NAME) if picked else (COVER_ID, COVER_NAME)
    root = ET.fromstring(opf_bytes)
    manifest = root.find(_OPF + "manifest")
    if manifest is None:
        manifest = ET.SubElement(root, _OPF + "manifest")
    if not picked and any(el.get("id") == COVER_ID for el in manifest):
        return None
    for el in list(manifest):
        if el.get("id") in (COVER_ID, PICKED_ID):
            manifest.remove(el)
        elif "cover-image" in (el.get("properties") or "").split():
            rest = " ".join(p for p in el.get("properties").split() if p != "cover-image")
            el.set("properties", rest)
            if not rest:
                del el.attrib["properties"]
    attrs = {"id": cover_id, "href": href, "media-type": "image/jpeg"}
    if str(root.get("version") or "").startswith("3"):
        attrs["properties"] = "cover-image"
    ET.SubElement(manifest, _OPF + "item", attrs)
    md = root.find(_OPF + "metadata")
    if md is None:
        md = ET.SubElement(root, _OPF + "metadata")
    for el in list(md):
        if el.tag == _OPF + "meta" and (el.get("name") or "").lower() == "cover":
            md.remove(el)
    ET.SubElement(md, _OPF + "meta", {"name": "cover", "content": cover_id})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _cover_epub(path, jpeg, picked=False):
    """! @brief The cover as an image of the EPUB. @return False when a generated one is there."""
    with zipfile.ZipFile(path) as z:
        opf = opf_name(z)
        if not opf:
            raise ValueError("no OPF package document")
        data = z.read(opf)
        names = set(z.namelist())
    base = os.path.dirname(opf)
    base += "/" if base else ""
    member = base + (PICKED_NAME if picked else COVER_NAME)
    new = _opf_with_cover(data, picked)
    if new is None or (member in names and not picked):
        return False
    _rewrite_zip(path, {opf: new, member: jpeg}, drop=(base + COVER_NAME,))
    return True


def _cover_opf_folder(path, jpeg, picked=False):
    """! @brief The cover as an image beside the OPF. @return False when a generated one is there."""
    old = os.path.join(os.path.dirname(path), COVER_NAME)
    img = os.path.join(os.path.dirname(path), PICKED_NAME) if picked else old
    with open(path, "rb") as f:
        new = _opf_with_cover(f.read(), picked)
    if new is None or (os.path.exists(img) and not picked):
        return False
    _atomic_replace(img, lambda tmp: open(tmp, "wb").write(jpeg))
    _atomic_replace(path, lambda tmp: open(tmp, "wb").write(new))
    if picked and os.path.exists(old):
        os.remove(old)
    return True


def _cover_fb2(path, jpeg, picked=False):
    """! @brief The cover as the FB2's <coverpage>. @return False when a generated one is there."""
    XL = "http://www.w3.org/1999/xlink"
    ET.register_namespace("", FB2_NS)
    ET.register_namespace("l", XL)
    tree = ET.parse(path)
    root = tree.getroot()
    n = "{%s}" % FB2_NS
    name = PICKED_NAME if picked else COVER_NAME
    ours = [b for b in root.findall(n + "binary") if b.get("id") in (COVER_NAME, PICKED_NAME)]
    if not picked and any(b.get("id") == COVER_NAME for b in ours):
        return False
    for b in ours:
        root.remove(b)
    desc = root.find(n + "description")
    if desc is None:
        desc = ET.Element(n + "description")
        root.insert(0, desc)
    ti = desc.find(n + "title-info")
    if ti is None:
        ti = ET.SubElement(desc, n + "title-info")
    old = ti.find(n + "coverpage")
    if old is not None:
        ti.remove(old)
    cp = ET.Element(n + "coverpage")
    ET.SubElement(cp, n + "image", {"{%s}href" % XL: "#" + name})
    after = (n + "lang", n + "src-lang", n + "translator", n + "sequence")
    pos = next((i for i, el in enumerate(ti) if el.tag in after), len(ti))
    ti.insert(pos, cp)
    b = ET.SubElement(root, n + "binary", {"id": name, "content-type": "image/jpeg"})
    b.text = base64.b64encode(jpeg).decode("ascii")
    _atomic_replace(path, lambda tmp: tree.write(tmp, encoding="utf-8", xml_declaration=True))
    return True


def _cover_docx(path, jpeg, picked=False):
    """! @brief The package thumbnail (docProps/thumbnail.jpeg): Windows and Office show it."""
    member = "docProps/thumbnail.jpeg"
    with zipfile.ZipFile(path) as z:
        thumbs = [n for n in z.namelist() if n.lower().startswith("docprops/thumbnail.")]
        if member in thumbs and not picked:
            return False
        ct = ET.fromstring(z.read(_CT_PART))
        rels = ET.fromstring(z.read(_RELS_PART))
    if not any(el.get("Extension", "").lower() == "jpeg" for el in ct):
        ET.SubElement(ct, "{%s}Default" % _OPC_CT, {"Extension": "jpeg", "ContentType": "image/jpeg"})
    for el in list(ct):
        if (el.get("PartName") or "").lstrip("/") in thumbs:
            ct.remove(el)
    _add_relationship(rels, _OPC_THUMB, member)
    _rewrite_zip(path, {_CT_PART: _xml_bytes(ct, _OPC_CT), _RELS_PART: _xml_bytes(rels, _OPC_REL),
                        member: jpeg}, drop=thumbs)
    return True


_COVER_WRITERS = {"epub": _cover_epub, "opf-folder": _cover_opf_folder, "fb2": _cover_fb2, "docx": _cover_docx}


def set_cover(abs_path, fmt, jpeg):
    """! @brief Make a picture the book's cover, in place of the one it has.
    @return {"written": bool, "error": str}: written False with no error for a format
    (or a MOBI book) without a place for one."""
    try:
        if fmt in mobi_exth.MOBI_FMTS:
            return {"written": mobi_exth.set_cover(abs_path, jpeg, _atomic_replace), "error": ""}
        fn = _COVER_WRITERS.get(fmt)
        return {"written": bool(fn and fn(abs_path, jpeg, picked=True)), "error": ""}
    except Exception as e:
        return {"written": False, "error": f"{type(e).__name__}: {e}"}


def write_cover(abs_path, fmt, jpeg):
    """! @brief Put a cover image into the book's own cover slot.
    @return {"written": bool, "error": str}: written False with no error when the format
    has no cover slot or the book already holds a cover written here."""
    try:
        fn = _COVER_WRITERS.get(fmt)
        if fn is None:
            return {"written": False, "error": ""}
        return {"written": bool(fn(abs_path, jpeg)), "error": ""}
    except Exception as e:
        return {"written": False, "error": f"{type(e).__name__}: {e}"}


def replace_generated_cover(abs_path, fmt, jpeg):
    """! @brief Swap a cover this app generated earlier (stored as COVER_NAME) for a new
    drawing. A cover the book came with is never touched.
    @return True when a generated cover was there and was replaced."""
    if fmt == "epub":
        with zipfile.ZipFile(abs_path) as z:
            member = next((n for n in z.namelist()
                           if n == COVER_NAME or n.endswith("/" + COVER_NAME)), None)
        if not member:
            return False
        _rewrite_zip(abs_path, {member: jpeg})
        return True
    if fmt == "opf-folder":
        img = os.path.join(os.path.dirname(abs_path), COVER_NAME)
        if not os.path.exists(img):
            return False
        _atomic_replace(img, lambda tmp: open(tmp, "wb").write(jpeg))
        return True
    if fmt == "fb2":
        ET.register_namespace("", FB2_NS)
        ET.register_namespace("l", "http://www.w3.org/1999/xlink")
        tree = ET.parse(abs_path)
        b = next((x for x in tree.getroot().findall("{%s}binary" % FB2_NS)
                  if x.get("id") == COVER_NAME), None)
        if b is None:
            return False
        b.text = base64.b64encode(jpeg).decode("ascii")
        _atomic_replace(abs_path, lambda tmp: tree.write(tmp, encoding="utf-8", xml_declaration=True))
        return True
    return False


def write(abs_path, fmt, fields, comicinfo=None):
    """! @brief Write `fields` into the book at `abs_path`.
    @return {"written": bool, "target": path or "sidecar", "error": str}.
    "sidecar" means the caller should write sidecar_patch(fields) through the
    core (the format has no embedded metadata home).
    @param comicinfo  the comics module's "comicinfo" service, when it is on."""
    try:
        if fmt == "epub":
            return {"written": True, "target": _write_epub(abs_path, fields), "error": ""}
        if fmt == "opf-folder":
            return {"written": True, "target": _write_opf_folder(abs_path, fields), "error": ""}
        if fmt == "pdf":
            return {"written": True, "target": _write_pdf(abs_path, fields), "error": ""}
        if fmt in COMIC_FMTS:
            return {"written": True, "target": _write_comic(abs_path, fmt, fields, comicinfo), "error": ""}
        if fmt == "fb2":
            return {"written": True, "target": _write_fb2(abs_path, fields), "error": ""}
        if fmt == "docx":
            return {"written": True, "target": _write_docx(abs_path, fields), "error": ""}
        if fmt == "html":
            return {"written": True, "target": _write_html(abs_path, fields), "error": ""}
        if fmt in mobi_exth.MOBI_FMTS and mobi_exth.writable(abs_path):
            return {"written": True, "target": mobi_exth.write(abs_path, fields, _atomic_replace), "error": ""}
    except Exception as e:                      # fall back to the sidecar, say why
        return {"written": False, "target": "sidecar", "error": f"{type(e).__name__}: {e}"}
    return {"written": False, "target": "sidecar", "error": ""}