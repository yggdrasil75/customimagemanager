"""! @file
@brief A book's own subject / keyword slot as the native home of XMP dc:subject: read
through the metadata service before the book is adopted, adopted into the sidecar when
the books module indexes it, written whenever dc:subject changes (the tagging module);
and the book writer (field sources, the sidecar for formats without a home)."""
import logging
import os
import pathlib
from types import SimpleNamespace

import pytest
from cimtest import media_path

from modules.book_metadata import book_meta_read as bmr, book_meta_write as bmw
from modules.book_metadata import service as svc
from modules.book_metadata.tests.test_book_meta_formats import _epub, _fb2


class _Host:
    """Enough of the module host for the service: paths, media kinds, update_file."""

    def __init__(self, root):
        self.media_dir = str(root)
        self.logger = logging.getLogger("test.book_metadata")
        self.config = {}
        self.media = SimpleNamespace(kind=lambda p: "book" if os.path.splitext(p)[1].lower()
                                     in (".epub", ".fb2", ".docx", ".cbz") else "image")
        self.data = {}
        self.core = SimpleNamespace(
            rel=lambda p: os.path.relpath(p, self.media_dir),
            file_data=lambda rel, key: self.data.get((rel, key)),
            set_file_data=lambda rel, key, value: self.data.update({(rel, key): value}) or {"success": True})
        self.calls = []
        self.books = None

    def safe_path(self, root, rel):
        return os.path.join(root, rel)

    def get_service(self, name):
        return None

    def update_file(self, rel, set=None, xmp=None, force=False, **kw):
        self.calls.append({"rel": rel, "set": set, "xmp": xmp, "force": force})
        if set:
            out = self.books.writer(rel, os.path.join(self.media_dir, rel), set, False)
            return {"success": bool(out), "changed": list(set)}
        return {"success": True, "changed": []}


@pytest.fixture
def env(tmp_path):
    host = _Host(tmp_path)
    books = svc.BookMetadata(host)
    host.books = books
    return SimpleNamespace(host=host, books=books, root=tmp_path)


def _set_subjects(p, fmt, subjects=(), keywords=()):
    assert bmw.write(p, fmt, {"subjects": list(subjects), "keywords": list(keywords)})["written"]


def test_the_slot_of_each_format():
    assert svc.slot("epub") == "subjects" and svc.slot("pdf") == "subjects"
    assert svc.slot("fb2") == "keywords" and svc.slot("docx") == "keywords" and svc.slot("cbz") == "keywords"
    assert svc.slot("text") is None
    assert svc.slot_patch("fb2", ["a"]) == {"keywords": ["a"]} and svc.slot_patch("text", ["a"]) == {}
    assert svc.dedupe(["x", "X", " y ", ""]) == ["x", "y"]


def test_writer_merges_onto_a_field_source_and_reports(env):
    p = _epub(env.root / "a.epub", title="File Title")
    seen = []
    env.books.field_source(lambda rel: {"fmt": "epub", "fields": {"title": "Shelf Title",
                                                                  "publisher": "DB Press"}})
    env.books.on_written(lambda rel, ap, fields, out: seen.append((rel, fields["title"], out["target"])))
    out = env.books.writer("a.epub", p, {"series": "S"}, False)
    assert out == {"file_written": True, "target": "file", "stored": True}
    m = bmr.read_metadata(p, "epub")
    assert (m["title"], m["publisher"], m["series"]) == ("Shelf Title", "DB Press", "S")
    assert seen == [("a.epub", "Shelf Title", "file")]


def test_writer_without_a_home_goes_to_the_sidecar(env):
    (env.root / "t.txt").write_text("Title: T\n\nbody")
    out = env.books.writer("t.txt", str(env.root / "t.txt"), {"description": "d"}, False)
    assert out == {"file_written": True, "target": "sidecar", "stored": True}
    xmp = [c["xmp"] for c in env.host.calls if c["xmp"]]
    assert xmp and xmp[-1]["dc.description"] == "d" and xmp[-1]["dc.title"] == "T"
    assert "dc.subject" not in xmp[-1]                      # the tagging module's, not the writer's
    assert any(c["force"] for c in env.host.calls)          # the sidecar was made first


def test_whole_set_edits_leave_the_keyword_slot_alone(env):
    p = _fb2(env.root / "b.fb2")
    _set_subjects(p, "fb2", ["sf_space"], ["mine"])
    env.books.field_source(lambda rel: {"fmt": "fb2", "fields": {"title": "Shelf"}})
    env.books.writer("b.fb2", p, {"title": "New"}, False)
    m = bmr.read_metadata(p, "fb2")
    assert m["title"] == "New" and m["keywords"] == ["mine"]
    assert "keywords" not in svc.FILE_KEYS and "tags" not in svc.META_KEYS


def test_service_is_published(host):
    bm = host.get_service("book_metadata")
    assert bm is not None and not hasattr(bm, "keywords"), "keywords are the tagging module's"
    assert callable(bm.keyword_slot.read) and callable(bm.keyword_slot.write)
    assert "keywords" in bm.fields and "tags" not in bm.fields and bm.cover_name == bmw.COVER_NAME


@pytest.fixture
def book(app, host):
    made = []

    def make(rel, maker=_epub, **kw):
        p = str(maker(pathlib.Path(media_path(rel)), **kw) or media_path(rel))
        made.append(p)
        return rel, p
    yield make
    db = app.module_host.db()
    for p in made:
        rel = os.path.relpath(p, app.MEDIA_DIR)
        db.execute("DELETE FROM books WHERE rel_path=?", (rel,))
        for ext in (os.path.splitext(p)[1], ".xmp"):
            try:
                os.remove(os.path.splitext(p)[0] + ext)
            except OSError:
                pass
    db.commit()


def test_tags_follow_into_the_book_and_back(app, host, book):
    """The book's subjects read as tags before anything is written; adopted into the
    sidecar on index; a tag write puts dc:subject into the sidecar and the subjects into
    the book (the books shelf row follows); a tree-only write leaves the book alone."""
    tg = host.get_service("tagging")
    if tg is None:
        pytest.skip("tagging module off")
    rel, p = book("bm_kw_book.epub", title="Kw Book")
    _set_subjects(p, "epub", ["space"])
    assert [t["tag"] for t in tg.get(rel)] == ["general:space"], "read from the book's own slot"
    books = host.get_service("books")
    if books:
        books["index_one"](rel)
        side = host.get_service("metadata").read(rel, ["xmp:dc:subject"])["xmp:dc:subject"]
        assert side == ["space"], "adopted into the sidecar"
    assert tg.set(rel, ["cozy", "sea"])["success"]
    assert bmr.read_metadata(p, "epub")["subjects"] == ["cozy", "sea"]
    assert [t["tag"] for t in tg.get(rel)] == ["general:cozy", "general:sea"]
    if books:
        row = app.module_host.db().execute("SELECT subjects FROM books WHERE rel_path=?", (rel,)).fetchone()
        assert row and row["subjects"] == '["cozy", "sea"]'


def test_a_tag_slot_keeps_the_genre(host, book):
    tg = host.get_service("tagging")
    if tg is None:
        pytest.skip("tagging module off")
    rel, p = book("bm_kw.fb2", maker=_fb2)
    _set_subjects(p, "fb2", ["sf_space"], ["old"])
    assert tg.set(rel, ["new one"])["success"]
    m = bmr.read_metadata(p, "fb2")
    assert m["keywords"] == ["new one"] and m["subjects"] == ["sf_space"]
    assert tg.set(rel, [])["success"]
    m = bmr.read_metadata(p, "fb2")
    assert not m.get("keywords") and m["subjects"] == ["sf_space"]
