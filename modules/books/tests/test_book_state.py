"""! @file
@brief What is kept beside a book: its page analysis through a move and a delete, embeddings
that are really there, and one reading position and one set of bookmarks for every device."""
import importlib.util
import io
import os
import pathlib
import zipfile

import numpy as np
import pytest
from PIL import Image

from cimtest import media_path
from modules.books import book_index as bi, book_routes as br


def _cbz(fp):
    with zipfile.ZipFile(fp, "w") as z:
        for i in range(3):
            b = io.BytesIO()
            Image.new("RGB", (120, 180), (250, 250, 250)).save(b, "PNG")
            z.writestr(f"p{i}.png", b.getvalue())


def _tale(fp):
    with open(fp, "w") as f:
        f.write("Title: A Tale\n\n" + "It was a dark night and the rain fell. " * 400)


@pytest.fixture
def shelf(client):
    """! @brief fn(rel, make) puts a book on the shelf; it is gone afterwards."""
    made = []

    def add(rel, make):
        made.append(rel)
        make(media_path(rel))
        assert br.index_one(rel)["status"] == "book"
        return rel
    yield add
    for rel in made:
        br.remove_book(rel)
        if os.path.exists(media_path(rel)):
            os.remove(media_path(rel))


@pytest.fixture
def model(monkeypatch):
    """! @brief A stand-in text embedding model; `state` steers it."""
    state = {"tag": "m1", "vec": lambda t: np.ones(4, np.float32)}
    monkeypatch.setitem(br.CTX, "embed_enabled", lambda: True)
    monkeypatch.setitem(br.CTX, "embed_tag", lambda: state["tag"])
    monkeypatch.setitem(br.CTX, "embed_space", lambda: state["tag"])
    monkeypatch.setitem(br.CTX, "embed_text", lambda t: state["vec"](t))
    return state


def _line(text):
    return {"text": text, "conf": .9, "cx": .5, "cy": .5, "w": .4, "h": .1}


def _analyse(monkeypatch, rel, text="POW said the hero"):
    monkeypatch.setitem(br.CTX, "ocr_fn", lambda: lambda bgr: {"engine": "fake", "text": text, "lines": [_line(text)]})
    br._comic_background(rel, True, True, False, False, False)


def _pages(rel):
    return br._db().execute("SELECT COUNT(*) FROM book_pages WHERE rel_path=?", (rel,)).fetchone()[0]


def test_comic_text_is_read_with_the_picked_ocr_model(client, shelf, monkeypatch, host):
    if host.get_service("comic_pages") is None:
        pytest.skip("comics module is off")
    rel = shelf("state_a.cbz", _cbz)
    _analyse(monkeypatch, rel)
    assert br.book_state["last_error"] == ""
    d = client.get("/api/books/comic/summary", query_string={"rel_path": rel}).get_json()
    assert d["with_ocr"] == d["with_text"] == 3 and d["ocr_available"]
    assert "POW" in client.get("/api/books/comic/text", query_string={"rel_path": rel}).get_json()["pages"][0]["text"]


def test_the_ocr_module_is_what_books_use(host, ungated, monkeypatch):
    fn = br.CTX["ocr_fn"]
    svc = host.get_service("ocr")
    if svc is None:
        pytest.skip("ocr module is off")

    class Picked:
        def available(self):
            return True
    monkeypatch.setattr(host.broker, "provider_for", lambda cap, role="fg": Picked())
    assert fn() is svc["run"]
    monkeypatch.setattr(host.broker, "provider_for", lambda cap, role="fg": None)
    assert fn() is None


def test_a_failing_ocr_model_stops_the_run_and_says_why(client, shelf, monkeypatch, host):
    if host.get_service("comic_pages") is None:
        pytest.skip("comics module is off")
    rel = shelf("state_b.cbz", _cbz)
    monkeypatch.setitem(br.CTX, "ocr_fn", lambda: lambda bgr: {"engine": None, "lines": [], "note": "no model"})
    br._comic_background(rel, False, True, False, False, False)
    assert br.book_state["last_error"] and _pages(rel) == 1


def test_page_analysis_moves_and_goes_with_the_book(shelf, monkeypatch):
    rel, new = shelf("state_c.cbz", _cbz), "state_c2.cbz"
    br._save_page(rel, 0, {"text": "kept"})
    br._save_page(new, 0, {"text": "a former book's"})
    assert br.rename_book(rel, new)
    assert _pages(rel) == 0 and br._page_row(new, 0)["text"] == "kept"
    br._purge_book(new)
    assert _pages(new) == 0


def test_a_book_counts_as_embedded_only_with_a_vector(shelf, model):
    rel = shelf("state_d.txt", _tale)
    row = lambda: br._db().execute("SELECT emb_status FROM books WHERE rel_path=?", (rel,)).fetchone()[0]
    sig = bi.emb_sig("m1")
    for bad in (None, np.zeros(4), np.full(4, np.nan)):
        model["vec"] = lambda t: bad
        with pytest.raises(RuntimeError):
            br._embed_one(rel, sig)
        assert row() == "failed" and rel in br.sweep_pending(None, 9999)
    model["vec"] = lambda t: np.ones(4)
    br._embed_one(rel, sig)
    assert row() == "ok" and rel not in br.sweep_pending(None, 9999)
    model["tag"] = "m2"
    assert rel in br.sweep_pending(None, 9999)
    model["tag"] = "m1"
    br._db().execute("DELETE FROM book_chunks WHERE rel_path=?", (rel,))
    br._db().commit()
    assert rel in br.sweep_pending(None, 9999)


def test_every_book_gets_an_embedding(client, shelf, model):
    comic = shelf("state_e.cbz", _cbz)
    tale = shelf("state_f.txt", _tale)
    br._db().execute("UPDATE books SET emb_status='ok' WHERE rel_path=?", (comic,))
    br._db().commit()
    br._embed_background()
    assert not br.sweep_pending(None, 9999), br.book_state["last_error"]
    p = br.sweep_progress(None)
    assert p["done"] == p["total"] >= 2
    assert client.get("/api/books/status").get_json()["embedded"] == p["total"]
    br._embed_background(force=True)
    n = br._db().execute("SELECT COUNT(DISTINCT rel_path) FROM book_chunks WHERE rel_path IN (?, ?)",
                         (comic, tale)).fetchone()[0]
    assert n == 2


def test_text_read_from_pages_is_embedded_with_its_page(shelf, model):
    rel = shelf("state_g.cbz", _cbz)
    br._save_page(rel, 2, {"text": "The hero argues with the villain on the bridge about nothing at all, again and again."})
    assert [(c["section"], "bridge" in c["text"]) for c in br._passages(rel)] == [(2, True)]


def test_saves_within_one_clock_tick_are_told_apart(client, shelf, monkeypatch):
    rel = shelf("state_i.cbz", _cbz)
    post = lambda **kw: client.post("/api/books/progress", json={"rel_path": rel, **kw}).get_json()
    tick = br.time.time()
    monkeypatch.setattr(br.time, "time", lambda: tick)
    a = post(percent=50, base=0)["progress"]
    b = post(percent=100, base=a["updated"])["progress"]
    assert b["updated"] > a["updated"]
    assert post(percent=0, base=a["updated"]).get("stale")
    assert not post(percent=0, base=b["updated"]).get("stale")


def test_position_and_bookmarks_are_shared_both_ways(client, shelf):
    rel = shelf("state_h.cbz", _cbz)
    post = lambda sub, **kw: client.post("/api/books/" + sub, json={"rel_path": rel, **kw}).get_json()
    sync = lambda: client.get("/api/books/sync", query_string={"rel_path": rel}).get_json()
    a = post("progress", locator="p1", percent=50, base=0)["progress"]
    b = post("progress", percent=100, base=a["updated"])["progress"]
    assert b["locator"] == "p2" and sync()["progress"] == b
    late = post("progress", locator="p0", percent=0, base=a["updated"])
    assert late["stale"] and late["progress"] == b and sync()["progress"] == b
    assert post("progress", locator="p0", percent=0, base=b["updated"])["progress"]["locator"] == "p0"
    one, two = post("bookmarks", locator="p1", label="web"), post("bookmarks", percent=100, label="phone")
    assert two["locator"] == "p2"
    assert [m["label"] for m in sync()["bookmarks"]] == ["web", "phone"]
    assert client.post("/api/books/bookmarks/delete", json={"id": one["id"]}).get_json()["success"]
    client.delete("/api/books/bookmarks", json={"id": two["id"]})
    assert sync()["bookmarks"] == []


def test_a_percentage_finds_its_place_in_a_text(client, shelf):
    rel = shelf("state_i.txt", _tale)
    r = client.post("/api/books/progress", json={"rel_path": rel, "percent": 40}).get_json()
    assert r["progress"]["locator"] == "s0:0.400"


def test_a_mobi_edit_is_in_the_file_and_the_series_beside_it(client, shelf):
    path = os.path.join(os.path.dirname(__file__), "..", "..", "book_metadata", "tests", "test_mobi_exth.py")
    spec = importlib.util.spec_from_file_location("mobi_kit", path)
    kit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kit)
    rel = shelf("state_j.mobi", lambda fp: kit.mobi(pathlib.Path(fp), kit.RECORDS))
    get = lambda: client.get("/api/books/detail", query_string={"rel_path": rel}).get_json()["book"]
    assert get()["title"] == "Own Title" and get()["publisher"] == "Press"
    r = client.post("/api/books/meta", json={"rel_path": rel, "title": "New", "series": "Saga", "publisher": ""})
    assert r.get_json()["success"]
    m = bi.read_metadata(media_path(rel), "mobi")
    assert (m["title"], m["series"], m["publisher"], m["authors"]) == ("New", "Saga", "", ["Ann Author"])
    os.remove(media_path("state_j.xmp"))
    assert bi.read_metadata(media_path(rel), "mobi")["title"] == "New"
