"""! @file
@brief book_metadata keyword contract: the flat list is the format's subject slot plus
the sidecar's dc:subject; the tree and other hierarchies go to the sidecar through a
(stub) metadata service; a write replaces the native slot through update_file (the
book writer) and the sidecar copy."""
import logging
import os
import zipfile
from types import SimpleNamespace

import pytest
from cimtest import media_path

from modules.book_metadata import book_meta_read as bmr, book_meta_write as bmw
from modules.book_metadata import keywords as kw, service as svc
from modules.book_metadata.tests.test_book_meta_formats import _cbz, _docx, _epub, _fb2


class _StubSidecar:
    """A stand-in for metadata.keywords: read_sidecar answers `data`, writes are recorded."""

    def __init__(self, data=None, result=None):
        self.data = data or {"tree": [], "has_tree": False, "keywords": [], "hierarchies": []}
        self.result = result or {"success": True, "changed": ["xmp:Xmp.dc.subject"]}
        self.writes = []

    def read_sidecar(self, rel):
        return dict(self.data)

    def write_sidecar(self, rel, tree=None, keywords=None, hierarchies=None):
        self.writes.append({"rel": rel, "tree": tree, "keywords": keywords, "hierarchies": hierarchies})
        return dict(self.result)


class _Host:
    """Enough of the module host for the service: paths, media kinds, update_file."""

    def __init__(self, root, sidecar):
        self.media_dir = str(root)
        self.logger = logging.getLogger("test.book_metadata")
        self.config = {}
        self.sidecar = sidecar
        self.media = SimpleNamespace(kind=lambda p: "book" if os.path.splitext(p)[1].lower()
                                     in (".epub", ".fb2", ".docx", ".cbz") else "image")
        self.core = SimpleNamespace(rel=lambda p: os.path.relpath(p, self.media_dir))
        self.calls = []
        self.books = None

    def safe_path(self, root, rel):
        return os.path.join(root, rel)

    def get_service(self, name):
        return SimpleNamespace(keywords=self.sidecar) if name == "metadata" else None

    def update_file(self, rel, set=None, xmp=None, force=False, **kw):
        self.calls.append({"rel": rel, "set": set, "xmp": xmp, "force": force})
        if set:
            out = self.books.writer(rel, os.path.join(self.media_dir, rel), set, False)
            return {"success": bool(out), "changed": list(set)}
        return {"success": True, "changed": []}


@pytest.fixture
def env(tmp_path):
    side = _StubSidecar()
    host = _Host(tmp_path, side)
    books = svc.BookMetadata(host)
    host.books = books
    return SimpleNamespace(host=host, books=books, kw=kw.BookKeywords(host, books), side=side,
                           root=tmp_path)


def _set_subjects(p, fmt, subjects=(), keywords=()):
    assert bmw.write(p, fmt, {"subjects": list(subjects), "keywords": list(keywords)})["written"]


def test_applies_by_kind_and_claim(env):
    _epub(env.root / "a.epub")
    (env.root / "t.txt").write_text("hello")
    assert env.kw.applies("a.epub")
    assert not env.kw.applies("t.txt")
    env.books.claim(lambda rel: rel == "t.txt")
    assert env.kw.applies("t.txt") and env.kw.applies(str(env.root / "t.txt"))


def test_read_merges_native_slot_and_sidecar(env):
    p = _epub(env.root / "a.epub")
    _set_subjects(p, "epub", ["Science Fiction", "space"])
    tree = [{"path": ["general", "cozy"], "applied": True}]
    env.side.data = {"tree": tree, "has_tree": True, "keywords": ["SPACE", "cozy"],
                     "hierarchies": [["place", "moon"]]}
    got = env.kw.read("a.epub")
    assert got == {"tree": tree, "has_tree": True, "keywords": ["Science Fiction", "space", "cozy"],
                   "hierarchies": [["place", "moon"]]}


@pytest.mark.parametrize("fmt,make", [("fb2", _fb2), ("docx", _docx), ("cbz", _cbz)])
def test_tag_slot_formats_read_their_keyword_list(env, fmt, make):
    p = make(env.root / f"b.{fmt}")
    _set_subjects(p, fmt, ["Genre"], ["?maybe", "kept"])
    assert env.kw.read(f"b.{fmt}")["keywords"] == ["?maybe", "kept"]   # verbatim, genre apart


def test_write_keywords_replaces_the_native_slot_and_the_sidecar(env):
    p = _epub(env.root / "a.epub")
    _set_subjects(p, "epub", ["Old"])
    tree = [{"path": ["general", "x"], "applied": True}]
    res = env.kw.write("a.epub", tree=tree, keywords=["x", "X", " y "], hierarchies=[["a", "b"]])
    assert res["success"] and "subjects" in res["changed"] and "xmp:Xmp.dc.subject" in res["changed"]
    assert bmr.read_metadata(p, "epub")["subjects"] == ["x", "y"]
    assert env.side.writes == [{"rel": "a.epub", "tree": tree, "keywords": ["x", "y"],
                                "hierarchies": [["a", "b"]]}]
    with zipfile.ZipFile(p) as z:
        assert z.namelist()[0] == "mimetype"


def test_write_tag_slot_keeps_the_genre(env):
    p = _fb2(env.root / "b.fb2")
    _set_subjects(p, "fb2", ["sf_space"], ["old"])
    assert env.kw.write("b.fb2", keywords=["new one"])["success"]
    m = bmr.read_metadata(p, "fb2")
    assert m["keywords"] == ["new one"] and m["subjects"] == ["sf_space"]


def test_tree_only_write_leaves_the_file_alone(env):
    _epub(env.root / "a.epub")
    tree = [{"path": ["a"], "applied": True}]
    assert env.kw.write("a.epub", tree=tree)["success"]
    assert not [c for c in env.host.calls if c["set"]]
    assert env.side.writes == [{"rel": "a.epub", "tree": tree, "keywords": None, "hierarchies": None}]


def test_unchanged_keywords_skip_the_book_rewrite(env):
    p = _epub(env.root / "a.epub")
    _set_subjects(p, "epub", ["a", "b"])
    assert env.kw.write("a.epub", keywords=["a", "b"])["success"]
    assert not [c for c in env.host.calls if c["set"]]
    assert env.side.writes[0]["keywords"] == ["a", "b"]


def test_nothing_to_write(env):
    _epub(env.root / "a.epub")
    assert env.kw.write("a.epub") == {"success": True, "changed": []}
    assert not env.side.writes and not env.host.calls


def test_sidecar_failure_is_reported(env):
    _epub(env.root / "a.epub")
    env.side.result = {"success": False, "changed": [], "error": "disk full"}
    res = env.kw.write("a.epub", tree=[])
    assert res == {"success": False, "changed": [], "error": "disk full"}


def test_empty_keywords_clear(env):
    p = _docx(env.root / "d.docx")
    _set_subjects(p, "docx", ["subj"], ["t1"])
    assert env.kw.write("d.docx", keywords=[], hierarchies=[])["success"]
    m = bmr.read_metadata(p, "docx")
    assert not m.get("keywords") and m["subjects"] == ["subj"]
    assert env.side.writes[-1]["keywords"] == [] and env.side.writes[-1]["hierarchies"] == []


def test_writer_merges_onto_a_field_source_and_reports(env):
    p = _epub(env.root / "a.epub", title="File Title")
    seen = []
    env.books.field_source(lambda rel: {"fmt": "epub", "fields": {"title": "Shelf Title",
                                                                  "publisher": "DB Press"}})
    env.books.on_written(lambda rel, ap, fields, out: seen.append((rel, fields["title"], out["target"])))
    out = env.books.writer("a.epub", p, {"series": "S"}, False)
    assert out == {"file_written": True, "target": "file"}
    m = bmr.read_metadata(p, "epub")
    assert (m["title"], m["publisher"], m["series"]) == ("Shelf Title", "DB Press", "S")
    assert seen == [("a.epub", "Shelf Title", "file")]


def test_writer_without_a_home_goes_to_the_sidecar(env):
    (env.root / "t.txt").write_text("Title: T\n\nbody")
    out = env.books.writer("t.txt", str(env.root / "t.txt"), {"description": "d"}, False)
    assert out == {"file_written": True, "target": "sidecar"}
    xmp = [c["xmp"] for c in env.host.calls if c["xmp"]]
    assert xmp and xmp[-1]["dc.description"] == "d" and xmp[-1]["dc.title"] == "T"
    assert "dc.subject" not in xmp[-1]                      # the keyword contract's, not the writer's
    assert any(c["force"] for c in env.host.calls)          # the sidecar was made first


def test_keywords_of_a_format_without_a_slot_go_to_the_sidecar_only(env):
    (env.root / "t.txt").write_text("Title: T\n\nbody")
    env.books.claim(lambda rel: rel == "t.txt")
    assert env.kw.write("t.txt", keywords=["a", "b"])["success"]
    assert not [c for c in env.host.calls if c["set"]]
    assert env.side.writes == [{"rel": "t.txt", "tree": None, "keywords": ["a", "b"], "hierarchies": None}]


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
    assert bm is not None and bm.keywords is not None
    for name in ("applies", "read", "write"):
        assert callable(getattr(bm.keywords, name))
    assert "keywords" in bm.fields and "tags" not in bm.fields and bm.cover_name == bmw.COVER_NAME


def test_keywords_round_trip_through_the_app(app, host):
    """! @brief With the real metadata service: an epub's dc:subject and its sidecar's
    tree come back from read(), and the books shelf row follows the native write."""
    rel = "bm_kw_book.epub"
    p = _epub(media_path(rel), title="Kw Book")
    bm = host.get_service("book_metadata")
    books = host.get_service("books")
    if books:
        books["index_one"](rel)
    try:
        assert bm.keywords.applies(rel)
        tree = [{"path": ["general", "cozy"], "applied": True}]
        res = bm.keywords.write(rel, tree=tree, keywords=["cozy", "sea"])
        assert res["success"], res
        assert bmr.read_metadata(p, "epub")["subjects"] == ["cozy", "sea"]
        got = bm.keywords.read(rel)
        assert got["keywords"] == ["cozy", "sea"]
        assert got["has_tree"] and got["tree"] == tree
        if books:
            row = app.module_host.db().execute("SELECT subjects FROM books WHERE rel_path=?",
                                               (rel,)).fetchone()
            assert row and row["subjects"] == '["cozy", "sea"]'
    finally:
        db = app.module_host.db()
        db.execute("DELETE FROM books WHERE rel_path=?", (rel,))
        db.commit()
        for ext in (".epub", ".xmp"):
            try:
                os.remove(os.path.splitext(p)[0] + ext)
            except OSError:
                pass
