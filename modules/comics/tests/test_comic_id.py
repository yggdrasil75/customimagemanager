"""! @file
@brief comic_id: the comics module's identify hook. Comic containers are told apart, a
comic in the wrong container keeps a comic name, documents (EPUB, DOCX) are left to the
books module, and damaged archives get no verdict."""
import io
import tarfile
import zipfile

from modules.comics import comic_id

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 60


def _zip(members, first=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        if first:
            z.writestr(zipfile.ZipInfo(first[0]), first[1])
        for name, data in members:
            z.writestr(name, data)
    return buf.getvalue()


def _tar():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for i in range(3):
            ti = tarfile.TarInfo("p%d.jpg" % i)
            ti.size = len(JPEG)
            t.addfile(ti, io.BytesIO(JPEG))
    return buf.getvalue()


PAGES = [("p%02d.jpg" % i, JPEG) for i in range(5)]


def test_containers(tmp_path):
    cases = {  # name: (bytes, fmt, extensions that fit)
        "comic.cbz": (_zip(PAGES + [("ComicInfo.xml", "<c/>")]), "cbz", {".cbz", ".zip"}),
        "calibre.cbz": (_zip(PAGES + [("metadata.opf", "<package/>")]), "cbz", {".cbz", ".zip"}),
        "few.cbz": (_zip([("a.jpg", JPEG), ("n.txt", "x"), ("i.txt", "y")]), "zip", {".zip", ".cbz"}),
        "comic.cbr": (b"Rar!\x1a\x07\x01\x00" + b"\x00" * 200, "rar", {".rar", ".cbr"}),
        "old.cbr": (b"Rar!\x1a\x07\x00" + b"\x00" * 200, "rar", {".rar", ".cbr"}),
        "comic.cb7": (b"7z\xbc\xaf\x27\x1c" + b"\x00" * 200, "7z", {".7z", ".cb7"}),
        "comic.cbt": (_tar(), "tar", {".tar", ".cbt"}),
    }
    for name, (data, fmt, exts) in cases.items():
        p = tmp_path / name
        p.write_bytes(data)
        found = comic_id.identify(str(p), name[name.rindex("."):])
        assert found and found[0] == fmt and found[2] == exts, (name, found)


def test_a_comic_in_the_wrong_container_keeps_a_comic_name(tmp_path):
    rar = tmp_path / "a.cbz"
    rar.write_bytes(b"Rar!\x1a\x07\x01\x00" + b"\x00" * 200)
    assert comic_id.identify(str(rar), ".cbz")[1] == ".cbr"
    assert comic_id.identify(str(rar), ".pdf")[1] == ".rar"   # not named as a comic: an archive
    z = tmp_path / "b.cbr"
    z.write_bytes(_zip(PAGES))
    assert comic_id.identify(str(z), ".cbr")[1] == ".cbz"


def test_documents_and_damage_are_not_claimed(tmp_path):
    cases = {
        "book.cbz": _zip(PAGES + [("META-INF/container.xml", "<c/>")], first=("mimetype", "application/epub+zip")),
        "doc.cbz": _zip([("word/document.xml", "<w/>")]),
        "cut.cbz": _zip(PAGES)[:100],
        "text.cbz": b"just some text",
    }
    for name, data in cases.items():
        p = tmp_path / name
        p.write_bytes(data)
        assert comic_id.identify(str(p), ".cbz") is None, name