"""! @file
@brief book_metadata: every field of an edit is stored: in the format's own home (PDF XMP, DOCX
custom properties, ComicInfo), else in the sidecar, and none is lost by a later edit."""
import struct
import zipfile
import xml.etree.ElementTree as ET

import pytest

from modules.book_metadata import book_meta_read as bmr, book_meta_write as bmw, mobi_exth
from modules.book_metadata.tests.test_book_keywords import env
from modules.book_metadata.tests.test_book_meta_formats import JPG, _cbz, _docx, _epub, _fb2
from modules.comic_metadata import comicinfo

FULL = {"title": "T", "authors": ["Ann B", "Cy D"], "series": "Salt & Sea", "series_index": 2.5,
        "publisher": "Pine & Co", "published": "2020-05-01", "language": "en", "isbn": "9780306406157",
        "description": "About <nothing>", "subjects": ["Space"], "source": "https://x.org/?a=1&b=2",
        "rating": 4}
CALIBRE_XMP = (
    '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    '<rdf:Description rdf:about="" xmlns:calibre="http://calibre-ebook.com/xmp-namespace" '
    'xmlns:calibreSI="http://calibre-ebook.com/xmp-namespace-series-index">'
    '<calibre:series rdf:parseType="Resource"><rdf:value>Cal</rdf:value>'
    '<calibreSI:series_index>3.00</calibreSI:series_index></calibre:series>'
    '</rdf:Description></rdf:RDF></x:xmpmeta>')


def _pdf(path, xmp=None):
    """! @brief A one-page PDF. @return its path."""
    fitz = pytest.importorskip("pymupdf")
    doc = fitz.open()
    doc.new_page()
    if xmp:
        doc.set_xml_metadata(xmp)
    doc.save(str(path))
    doc.close()
    return str(path)


def _comicinfo(path, xml):
    """! @brief A .cbz with this ComicInfo.xml. @return its path."""
    p = _cbz(path)
    with zipfile.ZipFile(p, "a") as z:
        z.writestr("ComicInfo.xml", xml)
    return p


def _values(path):
    """! @brief The ComicInfo values of a .cbz."""
    return comicinfo.read(path, "cbz")["values"]


@pytest.mark.parametrize("fmt", ["pdf", "docx"])
def test_every_field_round_trips_twice(tmp_path, fmt):
    p = _pdf(tmp_path / "b.pdf") if fmt == "pdf" else _docx(tmp_path / "b.docx")
    for _ in range(2):
        assert bmw.write(p, fmt, FULL)["written"]
        m = bmr.read_metadata(p, fmt, covers=False)
        assert {k: m[k] for k in FULL} == FULL
    cleared = dict(FULL, publisher="", series="", series_index=None, isbn="", rating=0)
    assert bmw.write(p, fmt, cleared)["written"]
    m = bmr.read_metadata(p, fmt, covers=False)
    assert not any(m[k] for k in ("publisher", "series", "series_index", "isbn", "rating"))


def test_calibre_series_of_a_pdf_is_read(tmp_path):
    m = bmr.read_metadata(_pdf(tmp_path / "c.pdf", CALIBRE_XMP), "pdf", covers=False)
    assert (m["series"], m["series_index"]) == ("Cal", 3.0)


def test_docx_parts_are_declared_and_other_properties_stay(tmp_path):
    p = _docx(tmp_path / "b.docx")
    assert bmw.write(p, "docx", {"publisher": "One"})["written"]
    with zipfile.ZipFile(p) as z:
        assert z.namelist().count("docProps/custom.xml") == 1
        assert "/docProps/custom.xml" in z.read("[Content_Types].xml").decode()
        assert "docProps/custom.xml" in z.read("_rels/.rels").decode()
        root = ET.fromstring(z.read("docProps/custom.xml"))
    bmw._set_custom(root, "Client", "Someone")
    bmw._rewrite_zip(p, {"docProps/custom.xml": bmw._xml_bytes(root, bmw.CUSTOM_NS)})
    assert bmw.write(p, "docx", {"publisher": "Two", "rating": 3})["written"]
    with zipfile.ZipFile(p) as z:
        root = ET.fromstring(z.read("docProps/custom.xml"))
        assert z.read("_rels/.rels").decode().count("custom-properties") == 1
    assert {e.get("name"): "".join(e.itertext()) for e in root} == \
        {"Client": "Someone", "Publisher": "Two", "Rating": "3"}
    pids = [e.get("pid") for e in root]
    assert len(set(pids)) == 3 and all(int(x) >= 2 for x in pids)


def test_what_a_file_can_not_hold_is_kept_in_the_sidecar(env):
    p = env.root / "nohead.html"
    p.write_text("<p>no head here</p>")
    env.host.media.kind = lambda _p: "book"
    out = env.books.writer("nohead.html", str(p), dict(FULL, identifiers={"asin": "B1"}), False)
    assert out["target"] == "sidecar" and out["stored"]
    m = env.books.read("nohead.html")
    assert {k: m[k] for k in FULL} == FULL and m["identifiers"] == {"asin": "B1"}


def test_a_kept_value_gives_way_to_another_programs_edit(env):
    p = _epub(env.root / "e.epub")
    env.books.writer("e.epub", p, {"series_index": 4}, False)
    assert env.books.read("e.epub")["series_index"] == 4.0
    bmw.write(p, "epub", {"series": "New", "series_index": 7})
    assert env.books.read("e.epub")["series_index"] == 7.0


def test_a_comic_edit_leaves_what_it_can_not_express(env):
    p = _comicinfo(env.root / "c.cbz",
                   "<ComicInfo><Title>Old</Title><Series>S</Series><Number>Annual 2</Number><Volume>3</Volume>"
                   "<Month>5</Month><Penciller>Pen C</Penciller><StoryArc>Arc</StoryArc>"
                   "<CommunityRating>4.5</CommunityRating></ComicInfo>")
    assert env.books.writer("c.cbz", p, {"title": "New"}, False)["file_written"]
    v = _values(p)
    assert v.pop("Title") == "New"
    assert v == {"Series": "S", "Number": "Annual 2", "Volume": "3", "Month": "5", "Penciller": "Pen C",
                 "StoryArc": "Arc", "CommunityRating": "4.5"}


def test_a_damaged_comicinfo_is_not_replaced(tmp_path):
    p = _comicinfo(tmp_path / "bad.cbz", "<ComicInfo><Series>A & B</Series></ComicInfo>")
    with pytest.raises(ValueError):
        comicinfo.write(p, "cbz", {"Title": "X"})
    with zipfile.ZipFile(p) as z:
        assert b"A & B" in z.read("ComicInfo.xml")


def test_a_namespaced_comicinfo_is_edited_in_place(tmp_path):
    p = _comicinfo(tmp_path / "ns.cbz", '<ComicInfo xmlns="urn:x"><Series>A</Series></ComicInfo>')
    comicinfo.write(p, "cbz", {"Series": "B", "Number": "3"})
    with zipfile.ZipFile(p) as z:
        assert len(ET.fromstring(z.read("ComicInfo.xml"))) == 2
    m = bmr.read_metadata(p, "cbz")
    assert (m["series"], m["series_index"]) == ("B", 3.0)


@pytest.mark.parametrize("fmt", ["epub", "opf-folder", "fb2", "docx"])
def test_a_picked_cover_replaces_the_one_there(tmp_path, fmt):
    if fmt == "opf-folder":
        p = str(tmp_path / "content.opf")
        with zipfile.ZipFile(_epub(tmp_path / "x.epub", version="3.0")) as z:
            open(p, "wb").write(z.read("OEBPS/content.opf"))
    elif fmt == "epub":
        p = _epub(tmp_path / "x.epub", version="3.0")
    else:
        p = _fb2(tmp_path / "b.fb2") if fmt == "fb2" else _docx(tmp_path / "b.docx")
    assert bmw.write_cover(p, fmt, JPG)["written"]
    for picture in (JPG + b"one", JPG + b"two"):
        assert bmw.set_cover(p, fmt, picture) == {"written": True, "error": ""}
        assert bmr.read_metadata(p, fmt)["cover_bytes"] == picture
    assert not bmw.replace_generated_cover(p, fmt, b"a drawing")
    if fmt == "epub":
        with zipfile.ZipFile(p) as z:
            opf = z.read("OEBPS/content.opf").decode()
        assert opf.count("cover-image") == 1 and opf.count('name="cover"') == 1


def test_a_mobi_cover_is_read_and_replaced(tmp_path):
    header = bytearray(16 + 0xE8)
    header[16:20] = b"MOBI"
    for at, v in ((20, 0xE8), (28, 65001), (0x6C, 1), (0x80, 0x40)):
        struct.pack_into(">I", header, at, v)
    exth = b"EXTH" + struct.pack(">II", 24, 1) + struct.pack(">III", 201, 12, 1)
    records = [bytes(header) + exth, b"\x89PNG other", JPG, b"tail"]
    pos, table = 78 + 8 * len(records), b""
    for i, r in enumerate(records):
        table += struct.pack(">II", pos, i)
        pos += len(r)
    p = tmp_path / "b.mobi"
    p.write_bytes(b"\0" * 60 + b"BOOKMOBI" + b"\0" * 8 + struct.pack(">H", len(records)) + table + b"".join(records))
    assert bmr.read_metadata(str(p), "mobi")["cover_bytes"] == JPG
    longer = JPG + b"longer than before"
    assert bmw.set_cover(str(p), "mobi", longer) == {"written": True, "error": ""}
    assert mobi_exth.cover(str(p)) == longer
    assert p.read_bytes().endswith(longer + b"tail")


def test_a_format_without_a_cover_slot_says_so(tmp_path):
    p = tmp_path / "t.txt"
    p.write_text("hello")
    assert bmw.set_cover(str(p), "text", JPG) == {"written": False, "error": ""}
