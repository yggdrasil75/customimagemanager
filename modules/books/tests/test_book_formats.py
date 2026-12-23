"""! @file
@brief What a book's text keeps: Word formatting, tables and pictures; pictures of unpacked
books and of Calibre conversions; the text of a PDF."""
import io
import os
import re
import shutil
import zipfile

import pytest
from PIL import Image

from cimtest import media_path
from modules.books import book_index as bi, book_routes as br

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
WP = 'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"'


def png():
    b = io.BytesIO()
    Image.new("RGB", (30, 20), (200, 30, 30)).save(b, "PNG")
    return b.getvalue()


def p(text, props="", run=""):
    return f"<w:p><w:pPr>{props}</w:pPr><w:r><w:rPr>{run}</w:rPr><w:t>{text}</w:t></w:r></w:p>"


def item(text, num, level=0):
    return p(text, f'<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="{num}"/></w:numPr>')


PICTURE = ('<w:p><w:r><w:drawing><wp:inline><wp:extent cx="952500" cy="10"/><wp:docPr descr="A &quot;map&quot;"/>'
           '<a:blip r:embed="rId5"/></wp:inline></w:drawing></w:r></w:p>')
TABLE = ('<w:tbl><w:tr><w:trPr><w:tblHeader/></w:trPr><w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr>' + p("Head")
         + '</w:tc></w:tr><w:tr><w:tc><w:tcPr><w:vMerge w:val="restart"/></w:tcPr>' + p("Tall") + '</w:tc><w:tc>'
         + p("One") + '</w:tc></w:tr><w:tr><w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc><w:tc>' + p("Two")
         + '</w:tc></w:tr></w:tbl>')
BODY = "".join((
    p("First chapter", '<w:pStyle w:val="H1"/>'),
    p("Bold &amp; brave", run="<w:b/><w:i/>"), p("plain", run='<w:b w:val="0"/>'),
    '<w:p><w:r><w:t xml:space="preserve">See </w:t></w:r><w:hyperlink r:id="rId6"><w:r><w:t>the site</w:t></w:r>'
    '</w:hyperlink><w:ins><w:r><w:t> added</w:t></w:r></w:ins><w:del><w:r><w:delText>gone</w:delText></w:r></w:del>'
    '<w:r><w:footnoteReference w:id="2"/></w:r></w:p>',
    item("dot", 1), item("deeper", 1, 1), item("dot again", 1), item("first", 2), item("second", 2),
    p("middle", '<w:jc w:val="center"/>'), PICTURE, TABLE,
    p("Second chapter", '<w:pStyle w:val="H1"/>'), p("The end.")))


def docx(path, body=BODY, damaged=False):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f"<w:document {W} {R} {A} {WP}><w:body>{body}"
                   + ("" if damaged else "</w:body></w:document>"))
        z.writestr("word/styles.xml", f'<w:styles {W}><w:style w:styleId="Base"><w:name w:val="heading 1"/></w:style>'
                   '<w:style w:styleId="H1"><w:name w:val="My style"/><w:basedOn w:val="Base"/></w:style></w:styles>')
        z.writestr("word/numbering.xml", f'<w:numbering {W}><w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0">'
                   '<w:numFmt w:val="bullet"/></w:lvl><w:lvl w:ilvl="1"><w:numFmt w:val="bullet"/></w:lvl></w:abstractNum>'
                   '<w:abstractNum w:abstractNumId="1"><w:lvl w:ilvl="0"><w:numFmt w:val="lowerLetter"/></w:lvl>'
                   '</w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num><w:num w:numId="2">'
                   '<w:abstractNumId w:val="1"/></w:num></w:numbering>')
        z.writestr("word/footnotes.xml", f'<w:footnotes {W}><w:footnote w:id="2">{p("A note.")}</w:footnote></w:footnotes>')
        z.writestr("word/_rels/document.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
                   '2006/relationships"><Relationship Id="rId5" Target="media/image 1.png"/><Relationship Id="rId6" '
                   'Target="https://example.org/" TargetMode="External"/></Relationships>')
        z.writestr("word/media/image 1.png", png())
    return str(path)


@pytest.fixture
def shelf(client):
    """! @brief fn(rel, make) puts a book on the shelf; it is gone afterwards."""
    made = []

    def add(rel, make):
        fp = media_path(rel)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        made.append((rel, fp))
        make(fp)
        assert br.index_one(rel)["status"] == "book"
        return rel
    yield add
    for rel, fp in made:
        br.remove_book(rel)
        if os.path.exists(fp):
            os.remove(fp)


def _pictures(client, rel, idx=0):
    r = client.get(f"/api/books/section/{rel}?idx={idx}").get_json()
    assert r["success"], r
    return re.findall(r'<img src="([^"]+)"', r["html"])


def test_docx_keeps_formatting_lists_tables_and_notes(tmp_path):
    res = bi.extract_sections(docx(tmp_path / "a.docx"), "docx")
    assert res.status == "ok" and [s["title"] for s in res.sections] == ["First chapter", "Second chapter"]
    h = res.sections[0]["html"]
    flat = re.sub(r"\n", "", h)
    assert "<h1>First chapter</h1>" in h
    assert "<strong><em>Bold &amp; brave</em></strong>" in h and "<p>plain</p>" in h
    assert 'href="https://example.org/">the site</a> added<sup>' in h and "gone" not in h
    assert '<div id="note1" class="cim-note"><sup>1</sup> A note.</div>' in h
    assert "<ul><li>dot<ul><li>deeper</li></ul></li><li>dot again</li></ul>" in flat
    assert '<ol type="a"><li>first</li><li>second</li></ol>' in flat
    assert '<p class="cim-center">middle</p>' in h
    assert '<th colspan="2">Head</th>' in h and '<td rowspan="2">Tall</td>' in h and "<td>Two</td>" in h
    assert bi.sanitize_html(h) == h


def test_docx_pictures_are_served(client, shelf):
    rel = shelf("fmt/pic ture.docx", docx)
    src = _pictures(client, rel)
    assert len(src) == 1 and src[0].startswith("/api/books/asset/")
    r = client.get(src[0])
    assert r.status_code == 200 and r.data == png() and r.mimetype == "image/png"


def test_a_damaged_docx_still_gives_its_text(tmp_path):
    res = bi.extract_sections(docx(tmp_path / "a.docx", damaged=True), "docx")
    assert res.status == "ok" and "The end." in res.sections[0]["html"]


OPF = ('<package xmlns="http://www.idpf.org/2007/opf"><manifest><item id="a" href="text/ch%201.xhtml"/></manifest>'
       '<spine><itemref idref="a"/></spine></package>')


def test_unpacked_book_pictures_are_served_from_its_folder_only(client, shelf):
    def make(fp):
        top = os.path.dirname(os.path.dirname(fp))
        for d in ("META-INF", "images", "OEBPS/text"):
            os.makedirs(os.path.join(top, d), exist_ok=True)
        open(os.path.join(top, "META-INF/container.xml"), "w").write("<container/>")
        open(fp, "w").write(OPF)
        open(os.path.join(os.path.dirname(top), "secret.png"), "wb").write(png())
        open(os.path.join(top, "images/a b.png"), "wb").write(png())
        open(os.path.join(top, "OEBPS/text/ch 1.xhtml"), "w").write(
            "<html><body><h1>One</h1><p>" + "Words of the book. " * 20 + '</p><img src="../../images/a%20b.png"/>'
            '<img src="../../../secret.png"/></body></html>')
    rel = shelf("fmtdir/book/OEBPS/content.opf", make)
    try:
        src = _pictures(client, rel)
        assert len(src) == 1
        r = client.get(src[0])
        assert r.status_code == 200 and r.data == png()
        for name in ("../secret.png", "/etc/x.png", "images/../../secret.png"):
            assert client.get(f"/api/books/asset/{rel}", query_string={"name": name}).status_code == 404
    finally:
        shutil.rmtree(media_path("fmtdir"))


def test_pictures_of_a_converted_book_are_kept_moved_and_removed(client, shelf, monkeypatch):
    epub = io.BytesIO()
    with zipfile.ZipFile(epub, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("c.xhtml", "<html><body><h1>One</h1><p>" + "Words. " * 60 + '</p><img src="i.png"/></body></html>')
        z.writestr("i.png", png())

    class Done:
        returncode = 0

    def run(cmd, **kw):
        open(cmd[-1], "wb").write(epub.getvalue())
        return Done
    monkeypatch.setattr(bi, "have_calibre", lambda: True)
    monkeypatch.setattr(bi._media, "calibre_command", lambda *a: (list(a), {}))
    monkeypatch.setattr(bi.subprocess, "run", run)
    rel = shelf("fmt/old.lit", lambda fp: open(fp, "wb").write(b"ITOLITLS" + b"\0" * 64))
    src = _pictures(client, rel)
    assert client.get(src[0]).data == png()
    assert br.rename_book(rel, "fmt/new.lit")
    os.rename(media_path(rel), media_path("fmt/new.lit"))
    try:
        assert client.get(_pictures(client, "fmt/new.lit")[0]).data == png()
    finally:
        br.remove_book("fmt/new.lit")
        os.remove(media_path("fmt/new.lit"))
    assert not os.path.exists(br._converted("fmt/new.lit")) and not os.path.exists(br._converted(rel))


def _pdf(fp, turn=0, text=True):
    fitz = pytest.importorskip("pymupdf")
    doc = fitz.open()
    for i in range(3):
        pg = doc.new_page(width=400, height=600)
        if text and i != 1:
            pg.insert_text((50, 100), f"Words on page {i + 1} of the paper.")
        pg.set_rotation(turn)
    if text:
        doc.set_toc([[1, "Opening", 1], [1, "Closing", 3]])
    doc.save(fp)


def test_pdf_has_text_pages_and_an_outline(client, shelf):
    rel = shelf("fmt/paper.pdf", _pdf)
    b = client.get("/api/books/detail", query_string={"rel_path": rel}).get_json()["book"]
    assert (b["reader"], b["kind"], b["text_status"], b["page_count"]) == ("paged", "book", "ok", 3)
    assert client.get(f"/api/books/page/{rel}?n=0").mimetype == "image/jpeg"
    d = client.get(f"/api/books/text/{rel}?n=2").get_json()
    s = d["spans"][0]
    assert d["w"] == 400 and s["t"] == "Words on page 3 of the paper." and s["a"] == 0 and s["end"]
    assert abs(s["x"] - 50 / 400) < .01 and s["y"] < 100 / 600 < s["y"] + s["h"]
    assert client.get(f"/api/books/text/{rel}?n=1").get_json()["spans"] == []
    assert client.get(f"/api/books/text/{rel}?n=9").status_code == 404
    toc = client.get(f"/api/books/toc/{rel}").get_json()["toc"]
    assert [(t["idx"], t["title"]) for t in toc] == [(0, "Opening"), (2, "Closing")]
    assert "page 3" in client.get(f"/api/books/section/{rel}?idx=2").get_json()["html"]


def test_text_of_a_turned_pdf_page_follows_the_picture(tmp_path):
    fp = str(tmp_path / "t.pdf")
    _pdf(fp, turn=90)
    d = bi.pdf_page_text(fp, 0)
    s = d["spans"][0]
    assert (d["w"], d["h"]) == (600, 400) and s["a"] == 90 and s["h"] > s["w"] and s["x"] > .8


def test_scanned_pdf_says_so_and_stays_readable(client, shelf):
    rel = shelf("fmt/scan.pdf", lambda fp: _pdf(fp, text=False))
    b = client.get("/api/books/detail", query_string={"rel_path": rel}).get_json()["book"]
    assert b["text_status"] == "unsupported" and b["page_count"] == 3


def test_books_read_by_an_older_version_are_read_again(client, shelf):
    rel, pdf = shelf("fmt/stale.docx", docx), shelf("fmt/stale.pdf", _pdf)
    db = br._db()
    db.execute("UPDATE book_sections SET html='<p>flat</p>' WHERE rel_path=?", (rel,))
    db.execute("DELETE FROM book_sections WHERE rel_path=?", (pdf,))
    db.execute("UPDATE books SET text_rev=0, emb_status='ok' WHERE rel_path IN (?, ?)", (rel, pdf))
    db.commit()
    br.reread_stale()
    assert "<table>" in client.get(f"/api/books/section/{rel}?idx=0").get_json()["html"]
    rows = db.execute("SELECT text_rev, text_status, emb_status FROM books WHERE rel_path IN (?, ?)",
                      (rel, pdf)).fetchall()
    assert [tuple(r) for r in rows] == [(bi.TEXT_REV, "ok", "pending")] * 2


@pytest.mark.parametrize("name", ["b.mobi", "b.lit", "b.azw3"])
def test_a_wrong_extension_does_not_ask_for_calibre(tmp_path, name):
    with zipfile.ZipFile(tmp_path / name, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("c.xhtml", "<html><body><p>x</p></body></html>")
    assert bi.classify(str(tmp_path / name)).fmt == "epub"
