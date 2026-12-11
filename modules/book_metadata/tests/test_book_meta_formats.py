"""! @file
@brief book_metadata: each format's own metadata home is written and read back (moved
from the books module's tests): covers in the format's slot, keywords apart from subjects
where a format has both, and the format id found from a path."""
import io
import zipfile
import xml.etree.ElementTree as ET

import pytest
from PIL import Image

from modules.book_metadata import book_meta_read as bmr, book_meta_write as bmw

OPF = "{http://www.idpf.org/2007/opf}"
JPG = b"\xff\xd8\xff\xe0" + b"cover bytes" * 20


def _epub(path, title="No Cover Here", version="2.0"):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml",
                   '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:'
                   'opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf"'
                   ' media-type="application/oebps-package+xml"/></rootfiles></container>')
        para = "<p>" + "The quick brown fox jumps over the lazy dog. " * 30 + "</p>"
        z.writestr("OEBPS/c1.xhtml", f"<html><body><h1>One</h1>{para}</body></html>")
        z.writestr("OEBPS/content.opf",
                   f'<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="{version}">'
                   '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                   f'<dc:title>{title}</dc:title><dc:creator>Ann Author</dc:creator><dc:language>en</dc:language>'
                   '</metadata><manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
                   '</manifest><spine><itemref idref="c1"/></spine></package>')
    return str(path)


def _fb2(path):
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
        'xmlns:l="http://www.w3.org/1999/xlink"><description><title-info>'
        '<genre>prose</genre><author><first-name>Fb</first-name><last-name>Writer</last-name></author>'
        '<book-title>Fb Book</book-title><lang>en</lang></title-info></description>'
        '<body><section><p>' + "Words and more words. " * 40 + '</p></section></body></FictionBook>',
        encoding="utf-8")
    return str(path)


def _docx(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/'
                   'content-types"><Default Extension="xml" ContentType="application/xml"/>'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
                   'relationships+xml"/></Types>')
        z.writestr("_rels/.rels",
                   '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/'
                   'package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.'
                   'openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                   'Target="word/document.xml"/></Relationships>')
        z.writestr("docProps/core.xml",
                   '<?xml version="1.0"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.'
                   'org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/'
                   '1.1/"><dc:title>Doc Book</dc:title><dc:creator>Dee Writer</dc:creator>'
                   '</cp:coreProperties>')
        z.writestr("word/document.xml", "<w:document xmlns:w=\"http://schemas.openxmlformats.org/"
                   "wordprocessingml/2006/main\"><w:body/></w:document>")
    return str(path)


def _cbz(path):
    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, "PNG")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("001.png", buf.getvalue())
    return str(path)


def _epub_with(names: dict):
    """An EPUB holding `names` (under OEBPS/)."""
    b = io.BytesIO()
    opf = ('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>T</dc:title></metadata>'
           '<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>'
           '<spine><itemref idref="c1"/></spine></package>')
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml",
                   '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
                   'version="1.0"><rootfiles><rootfile full-path="OEBPS/content.opf" '
                   'media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", opf)
        z.writestr("OEBPS/c1.xhtml", "<html><body><p>text</p></body></html>")
        for n, data in names.items():
            z.writestr("OEBPS/" + n, data)
    return b.getvalue()


# -- covers in the format's own slot -------------------------------------------------
def test_epub_cover_written_into_the_file_and_read_back(tmp_path):
    for version in ("2.0", "3.0"):
        p = _epub(tmp_path / f"b{version}.epub", version=version)
        assert not bmr.read_metadata(p, "epub").get("cover_bytes")
        assert bmw.write_cover(p, "epub", JPG) == {"written": True, "error": ""}
        assert bmr.read_metadata(p, "epub")["cover_bytes"] == JPG
        assert bmr.read_metadata(p, "epub", covers=False)["cover_bytes"] is None
        with zipfile.ZipFile(p) as z:
            assert z.namelist()[0] == "mimetype"                  # still a valid epub
            root = ET.fromstring(z.read("OEBPS/content.opf"))
        item = next(e for e in root.iter(OPF + "item") if e.get("id") == bmw.COVER_ID)
        assert item.get("href") == bmw.COVER_NAME and item.get("media-type") == "image/jpeg"
        assert (item.get("properties") == "cover-image") == (version == "3.0")
        assert any(e.get("name") == "cover" and e.get("content") == bmw.COVER_ID
                   for e in root.iter(OPF + "meta"))
        # a second run leaves it alone
        assert bmw.write_cover(p, "epub", JPG)["written"] is False


def test_fb2_and_docx_covers(tmp_path):
    p = _fb2(tmp_path / "b.fb2")
    assert bmw.write_cover(p, "fb2", JPG)["written"]
    assert bmr.read_metadata(p, "fb2")["cover_bytes"] == JPG
    assert bmr.read_metadata(p, "fb2")["title"] == "Fb Book"       # rest of the file intact
    assert "coverpage" in open(p, encoding="utf-8").read()
    assert bmw.write_cover(p, "fb2", JPG)["written"] is False
    d = _docx(tmp_path / "b.docx")
    assert bmw.write_cover(d, "docx", JPG)["written"]
    assert bmr.read_metadata(d, "docx")["cover_bytes"] == JPG
    with zipfile.ZipFile(d) as z:
        assert "thumbnail" in z.read("_rels/.rels").decode()
        assert 'Extension="jpeg"' in z.read("[Content_Types].xml").decode()
    assert bmw.write_cover(d, "docx", JPG)["written"] is False


def test_format_without_a_slot_is_not_touched(tmp_path):
    p = tmp_path / "t.txt"
    p.write_text("hello")
    assert bmw.write_cover(str(p), "text", b"x") == {"written": False, "error": ""}
    assert p.read_text() == "hello"


def test_old_generated_covers_are_redrawn_and_real_ones_left_alone(tmp_path):
    ours = tmp_path / "ours.epub"
    ours.write_bytes(_epub_with({bmw.COVER_NAME: b"old drawing"}))
    real = tmp_path / "real.epub"
    real.write_bytes(_epub_with({"cover.jpg": b"the publisher's cover"}))
    assert bmw.replace_generated_cover(str(ours), "epub", b"new drawing")
    assert not bmw.replace_generated_cover(str(real), "epub", b"new drawing")
    with zipfile.ZipFile(ours) as z:
        assert z.read("OEBPS/" + bmw.COVER_NAME) == b"new drawing"
    with zipfile.ZipFile(real) as z:
        assert z.read("OEBPS/cover.jpg") == b"the publisher's cover"
        assert "OEBPS/" + bmw.COVER_NAME not in z.namelist()


# -- keywords vs subjects: formats with a keyword field of their own keep the two apart ---
@pytest.mark.parametrize("fmt", ["fb2", "docx", "cbz"])
def test_keywords_and_subjects_round_trip_apart(tmp_path, fmt):
    p = {"fb2": lambda: _fb2(tmp_path / "b.fb2"), "docx": lambda: _docx(tmp_path / "b.docx"),
         "cbz": lambda: _cbz(tmp_path / "b.cbz")}[fmt]()
    res = bmw.write(p, fmt, {"keywords": ["cozy", "re-read"], "subjects": ["Science Fiction"]})
    assert res["written"], res
    m = bmr.read_metadata(p, fmt)
    assert m.get("keywords") == ["cozy", "re-read"], m.get("keywords")
    assert "tags" not in m
    assert "Science Fiction" in m["subjects"] and "cozy" not in m["subjects"]
    bmw.write(p, fmt, {"keywords": []})
    assert not bmr.read_metadata(p, fmt).get("keywords")


def test_one_list_formats_read_back_their_subjects(tmp_path):
    """! @brief EPUB dc:subject and HTML meta keywords hold subjects and keywords together."""
    p = _epub(tmp_path / "s.epub")
    assert bmw.write(p, "epub", {"subjects": ["Space"], "keywords": ["cozy", "space"]})["written"]
    assert bmr.read_metadata(p, "epub")["subjects"] == ["Space", "cozy"]
    h = tmp_path / "s.html"
    h.write_text("<html><head><title>H</title></head><body>x</body></html>")
    assert bmw.write(str(h), "html", {"subjects": ["a"], "keywords": ["b"]})["written"]
    m = bmr.read_metadata(str(h), "html")
    assert m["title"] == "H" and m["subjects"] == ["a", "b"]


def test_edit_round_trip_epub_fields(tmp_path):
    p = _epub(tmp_path / "e.epub")
    fields = {"title": "Edited Title", "authors": ["New Author", "Second Author"],
              "series": "The Series", "series_index": 3, "publisher": "Some Press",
              "isbn": "9780306406157", "rating": 4}
    assert bmw.write(p, "epub", fields)["written"]
    m = bmr.read_metadata(p, "epub")
    assert m["title"] == "Edited Title" and m["authors"] == ["New Author", "Second Author"]
    assert m["series"] == "The Series" and m["series_index"] == 3.0
    assert m["publisher"] == "Some Press" and m["isbn"] == "9780306406157" and m["rating"] == 4
    with zipfile.ZipFile(p) as z:
        assert z.namelist()[0] == "mimetype"
        assert z.getinfo("mimetype").compress_type == zipfile.ZIP_STORED


def test_no_embedded_home_says_sidecar(tmp_path):
    p = tmp_path / "t.txt"
    p.write_text("Title: A Tale\nAuthor: Some One\n\nIt was a dark night.")
    res = bmw.write(str(p), "text", {"title": "X"})
    assert res == {"written": False, "target": "sidecar", "error": ""}
    patch = bmw.sidecar_patch({"title": "X", "keywords": ["a"], "description": ""})
    assert patch == {"dc.title": "X", "dc.description": None}
    m = bmr.read_metadata(str(p), "text")
    assert m["title"] == "A Tale" and m["authors"] == ["Some One"]


def test_fmt_of(tmp_path):
    assert bmr.fmt_of("a/b.epub") == "epub"
    assert bmr.fmt_of("a/metadata.opf") == "opf-folder"
    assert bmr.fmt_of("x.HTM") == "html" and bmr.fmt_of("x.txt") == "text"
    assert bmr.fmt_of("x.png") == "unknown"
    rar = tmp_path / "really_rar.cbz"
    rar.write_bytes(b"Rar!\x1a\x07\x00" + b"\0" * 100)
    assert bmr.fmt_of(str(rar)) == "cbr"
    assert bmr.fmt_of(_cbz(tmp_path / "z.cbr")) == "cbz"
