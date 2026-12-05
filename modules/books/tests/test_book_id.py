"""! @file
@brief book_id: the books module's identify hook. Each document / text format is right
under its own name (the cross check of every format under every name runs through the
registry in the integrity tests); damaged, truncated or unknown bytes, comics and other kinds' files get no verdict."""
import io
import os
import struct
import zipfile

import pytest

from modules.books import book_id

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 60


def zip_bytes(members, first=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if first:
            z.writestr(zipfile.ZipInfo(first[0]), first[1], compress_type=zipfile.ZIP_STORED)
        for name, data in members:
            z.writestr(name, data)
    return buf.getvalue()


def palm(code, name=b"My_Book", n=3, body=300):
    first = 78 + 8 * n + 2
    hdr = name.ljust(32, b"\x00") + b"\x00" * 28 + code + b"\x00" * 8 + struct.pack(">H", n)
    recs = b"".join(struct.pack(">II", first + 100 * i, i) for i in range(n)) + b"\x00\x00"
    return hdr + recs + b"\x00" * body


def cfb(stream):
    """! @brief A minimal OLE2 compound file whose directory holds `stream`."""
    end, free = 0xFFFFFFFE, 0xFFFFFFFF
    hdr = bytearray(512)
    hdr[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HHHHH", hdr, 0x18, 0x3E, 3, 0xFFFE, 9, 6)
    struct.pack_into("<III", hdr, 0x2C, 1, 1, 0)           # 1 FAT sector, directory at 1
    struct.pack_into("<IIIII", hdr, 0x38, 4096, end, 0, end, 0)
    struct.pack_into("<109I", hdr, 0x4C, *([0] + [free] * 108))
    fat = struct.pack("<128I", *([0xFFFFFFFD, end] + [free] * 126))

    def entry(name, typ):
        e = bytearray(128)
        raw = (name + "\x00").encode("utf-16-le")
        e[0:len(raw)] = raw
        struct.pack_into("<H", e, 64, len(raw))
        e[66] = typ
        struct.pack_into("<III", e, 68, free, free, free)
        return bytes(e)
    return bytes(hdr) + fat + entry("Root Entry", 5) + entry(stream, 2) + b"\x00" * 256


EPUB = zip_bytes([("META-INF/container.xml", "<container/>"), ("c.opf", "<package/>")],
                 first=("mimetype", "application/epub+zip"))
FILES = {  # name: bytes; each must be right under its own extension
    "book.epub": EPUB,
    "nomime.epub": zip_bytes([("META-INF/container.xml", "<container/>"), ("x.html", "<p/>")]),
    "book.docx": zip_bytes([("[Content_Types].xml", "<x/>"), ("word/document.xml", "<w/>")]),
    "book.mobi": palm(b"BOOKMOBI"),
    "blank.mobi": palm(b"BOOKMOBI", name=b""),
    "book.azw3": palm(b"BOOKMOBI"),
    "palmdoc.pdb": palm(b"TEXtREAd"),
    "book.kfx": b"CONT\x02\x00" + b"\x00" * 100,
    "book.lit": b"ITOLITLS" + b"\x00" * 100,
    "book.chm": b"ITSF\x03\x00\x00\x00" + b"\x00" * 100,
    "book.lrf": b"L\x00R\x00F\x00\x00\x00" + b"\x00" * 100,
    "book.doc": cfb("WordDocument"),
    "book.pdf": b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n",
    "junkfirst.pdf": b"\x00junk-from-a-mailer\x00\n%PDF-1.4\n" + b"x" * 100 + b"\n%%EOF\n",
    "book.rtf": b"{\\rtf1\\ansi Some text.}",
    "book.fb2": b'<?xml version="1.0"?><FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
                b'<body/></FictionBook>',
    "utf16.fb2": '<?xml version="1.0" encoding="utf-16"?><FictionBook><body/></FictionBook>'.encode("utf-16"),
    "book.html": b"<!DOCTYPE html><html><body><p>Chapter one.</p></body></html>",
    "plain.htm": b"Just words, no tags at all.\n",
    "mentions.html": b"<html><body>Every PDF starts with %PDF-1.7 and so on.</body></html>",
    "book.opf": b'<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf"/>',
    "protein.pdb": b"HEADER    HYDROLASE    01-JAN-00   1ABC\nATOM      1  N   ALA A   1\n" * 10,
    "latin1.txt": "Café crème, naïve.\n".encode("latin-1") * 20,
}


@pytest.fixture(scope="module")
def books(tmp_path_factory):
    d = tmp_path_factory.mktemp("books")
    out = {}
    for name, data in FILES.items():
        (d / name).write_bytes(data)
        out[name] = str(d / name)
    return out


def test_each_format_is_right_under_its_own_name(books):
    for name, p in books.items():
        found = book_id.identify(p)
        assert found is not None and os.path.splitext(name)[1] in found[2], (name, found)


def test_what_a_name_may_say(books):
    names = lambda n: book_id.identify(books[n])[2]
    assert {".mobi", ".azw", ".azw3", ".pdb"} <= names("book.mobi")
    assert ".txt" in names("book.html") and ".pdb" in names("protein.pdb")
    assert ".doc" not in names("book.rtf")                   # RTF saved as .doc
    assert ".epub" not in names("plain.htm")
    assert ".pdf" not in names("mentions.html")              # mentioning %PDF- makes no PDF


def test_an_ole2_file_of_another_kind(tmp_path):
    p = tmp_path / "sheet.doc"
    p.write_bytes(cfb("Workbook"))
    assert book_id.identify(str(p))[1] == ".xls"
    q = tmp_path / "other.epub"
    q.write_bytes(cfb("SomethingElse"))
    fmt, ext, exts = book_id.identify(str(q))
    assert fmt == "ole2" and ext is None and ".doc" in exts  # no single right name


def test_a_download_that_is_an_error_page(tmp_path):
    p = tmp_path / "song.mp3"
    p.write_bytes(b"<!DOCTYPE html><html><head><title>404</title></head><body>Not found</body></html>")
    assert book_id.identify(str(p))[1] == ".html"


def test_no_verdict_without_proof(tmp_path):
    cases = {
        "cut.epub": EPUB[:200],                              # a zip cut short
        "cut.mobi": palm(b"BOOKMOBI")[:120],                 # records point past the end
        "empty.pdf": b"",
        "msf.pdb": b"Microsoft C/C++ MSF 7.00\r\n\x1aDS\x00\x00\x00" + b"\x00" * 200,
        "comic.cbz": zip_bytes([("p%d.jpg" % i, JPEG) for i in range(5)]),   # the comics module's
        "archive.cbr": b"Rar!\x1a\x07\x01\x00" + b"\x00" * 200,
        "song.mp3": b"ID3\x04\x00\x00\x00\x00\x00\x10" + b"\x00" * 16 + b"\xff\xfb\x90\x00" * 10,
        "pic.pdf": b"\x89PNG\r\n\x1a\n" + b"\x00" * 64,
    }
    for name, data in cases.items():
        p = tmp_path / name
        p.write_bytes(data)
        assert book_id.identify(str(p)) is None, (name, book_id.identify(str(p)))