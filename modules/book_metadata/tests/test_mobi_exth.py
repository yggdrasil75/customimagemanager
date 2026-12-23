"""! @file
@brief MOBI / AZW3 details come from the file's own header and edits go into it; the sidecar
only adds what the header does not say, and stands in for a copy-protected book."""
import struct

import pytest

from modules.book_metadata import book_meta_read as bmr, book_meta_write as bmw, mobi_exth


def _header(title, records, codec="utf-8", drm=0):
    rec = bytearray(16 + 232)
    struct.pack_into(">H", rec, 12, drm)
    rec[16:20] = b"MOBI"
    struct.pack_into(">I", rec, 20, 232)
    struct.pack_into(">I", rec, 28, 65001 if codec == "utf-8" else 1252)
    struct.pack_into(">I", rec, 0x80, 0x40)
    body = b"".join(struct.pack(">II", k, len(v) + 8) + v for k, v in records)
    exth = b"EXTH" + struct.pack(">II", 12 + len(body), len(records)) + body
    exth += b"\0" * (-len(exth) % 4)
    name = title.encode(codec)
    struct.pack_into(">II", rec, 0x54, len(rec) + len(exth), len(name))
    return bytes(rec) + exth + name + b"\0\0"


def mobi(path, records, title="Own Title", second=None, **kw):
    """! @brief A MOBI file: header, two text records and, with `second`, a KF8 header."""
    parts = [_header(title, list(records) + ([(121, struct.pack(">I", 3))] if second else []), **kw),
             b"TEXT-ONE" * 40, b"TEXT-TWO" * 30]
    if second:
        parts += [_header(title, second, **kw), b"KF8-TEXT" * 20]
    pos = 78 + 8 * len(parts) + 2
    head = bytearray(pos)
    head[:4] = b"book"
    head[60:68] = b"BOOKMOBI"
    struct.pack_into(">H", head, 76, len(parts))
    for i, p in enumerate(parts):
        struct.pack_into(">II", head, 78 + 8 * i, pos, 2 * i)
        pos += len(p)
    path.write_bytes(bytes(head) + b"".join(parts))
    return str(path)


def _records(path):
    data = open(path, "rb").read()
    offs = mobi_exth._offsets(data)
    return [data[a:b] for a, b in zip(offs, offs[1:] + [len(data)])]


RECORDS = [(100, b"Ann Author"), (101, b"Press"), (103, b"<p>About &amp; more</p>"), (105, b"Fantasy"),
           (113, b"B000TEST"), (524, b"en"), (129, b"kindle:embed:0001")]


def _sidecar(path, inner):
    path.write_text('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-'
                    'syntax-ns#"><rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:prism="p">'
                    + inner + '</rdf:Description></rdf:RDF></x:xmpmeta>')


OLD = ("<dc:title>Sidecar Title</dc:title><dc:publisher>Sidecar Press</dc:publisher>"
       "<prism:SeriesTitle>The Saga</prism:SeriesTitle>")


@pytest.mark.parametrize("name", ["b.mobi", "b.azw", "b.azw3"])
def test_the_file_wins_over_the_sidecar(tmp_path, monkeypatch, name):
    p = mobi(tmp_path / name, RECORDS)
    _sidecar(tmp_path / "b.xmp", OLD)
    monkeypatch.setattr(bmr, "_xmp_reader", lambda side: {"Xmp.xmp.MetadataDate": "2026-01-01"})
    m = bmr.read_metadata(p)
    assert (m["title"], m["authors"], m["publisher"]) == ("Own Title", ["Ann Author"], "Press")
    assert m["description"] == "About & more" and m["language"] == "en" and m["subjects"] == ["Fantasy"]
    assert m["series"] == "The Saga"


def test_a_protected_book_takes_edits_from_the_sidecar(tmp_path, monkeypatch):
    monkeypatch.setattr(bmr, "_xmp_reader", None)
    p = mobi(tmp_path / "b.azw", RECORDS, drm=2)
    before = open(p, "rb").read()
    _sidecar(tmp_path / "b.xmp", OLD)
    m = bmr.read_metadata(p)
    assert (m["title"], m["publisher"], m["authors"]) == ("Sidecar Title", "Sidecar Press", ["Ann Author"])
    assert bmw.write(p, "mobi", {"title": "X"}) == {"written": False, "target": "sidecar", "error": ""}
    assert open(p, "rb").read() == before


def test_edits_go_into_both_headers_and_the_text_stays(tmp_path):
    p = mobi(tmp_path / "b.azw3", RECORDS, second=RECORDS)
    before = _records(p)
    edit = {"title": "A Much Longer New Title " * 4, "authors": ["One", "Zwei Ü"], "publisher": "",
            "description": "About & more", "subjects": ["A", "B"], "published": "2020-01-02"}
    assert bmw.write(p, "azw3", edit)["written"]
    m = bmr.read_metadata(p)
    assert m["title"] == edit["title"].strip() and m["authors"] == ["One", "Zwei Ü"]
    assert m["publisher"] == "" and m["subjects"] == ["A", "B"] and m["published"] == "2020-01-02"
    after = _records(p)
    assert [after[i] for i in (1, 2, 4)] == [before[i] for i in (1, 2, 4)]
    second = mobi_exth.Header(after[3])
    assert second.values(100) == ["One", "Zwei Ü"]
    assert (103, b"<p>About &amp; more</p>") in second.records and (129, b"kindle:embed:0001") in second.records
    assert mobi_exth.Header(after[0]).number(121) == 3


def test_an_old_encoding_keeps_every_letter(tmp_path):
    p = mobi(tmp_path / "b.mobi", [(100, "Zoë".encode("cp1252"))], title="Café", codec="cp1252")
    assert bmr.read_metadata(p)["authors"] == ["Zoë"] and bmr.read_metadata(p)["title"] == "Café"
    assert bmw.write(p, "mobi", {"authors": ["Лев", "Zoë"]})["written"]
    assert bmr.read_metadata(p)["authors"] == ["Лев", "Zoë"]


@pytest.mark.parametrize("cut", [60, 90, 200, 330])
def test_a_damaged_file_is_left_alone(tmp_path, cut):
    p = mobi(tmp_path / "b.mobi", RECORDS)
    data = open(p, "rb").read()[:cut]
    open(p, "wb").write(data)
    bmr.read_metadata(p)
    assert not bmw.write(p, "mobi", {"title": "X"})["written"]
    assert open(p, "rb").read() == data
