"""! @file
@brief Comics module: cbz archives on the books shelf (paged reader) and folder comics."""
import copy
import io
import os
import tarfile
import time
import zipfile

import pytest
from cimtest import media_path, png_bytes
from modules.book_metadata import book_meta_read as bmr
from modules.books import book_routes as br
from modules.comics import comics_core as cc
from modules.encoding import convert


def _shelf(client, rel, tries=20):
    for _ in range(tries):
        for b in client.get("/api/books/list").get_json().get("books", []):
            if b["rel_path"] == rel:
                return b
        time.sleep(0.25)
    return None


def test_cbz_shelved_as_paged_comic(client, upload):
    fn = upload.media("comic.cbz")
    b = _shelf(client, fn)
    assert b, "cbz not shelved"
    assert b["kind"] == "comic" and b["reader"] == "paged"
    assert b["page_count"] >= 3


def test_shelved_cbz_is_one_gallery_tile(client, upload, host, tmp_path):
    # a sync indexes every library kind: the cbz gets a 0x0 files row beside its shelf
    # entry, which drew a second, broken image tile next to the book's cover
    path = tmp_path / "one_tile.cbz"
    with zipfile.ZipFile(path, "w") as z:
        for n in range(3):
            z.writestr("%03d.png" % n, png_bytes(seed=n))
    fn = upload.file(str(path), folder="one_tile_%d" % int(time.time() * 1000))
    assert _shelf(client, fn)
    host.core.index_file(fn, force=True)
    assert host.db().execute("SELECT 1 FROM files WHERE rel_path=?", (fn,)).fetchone()
    folder = fn.rsplit("/", 1)[0] if "/" in fn else ""
    files = client.get("/api/list", query_string={"folder": folder, "q": ""}).get_json()["files"]
    assert [f["kind"] for f in files if f.get("filename") == fn or f.get("rel_path") == fn] == ["book"]


def test_cbz_pages_render(client, upload):
    fn = upload.media("comic.cbz")
    b = _shelf(client, fn)
    for n in range(min(3, b["page_count"])):
        r = client.get(f"/api/books/page/{fn}", query_string={"n": n})
        assert r.status_code == 200 and r.content_type.startswith("image/"), f"page {n}"
    assert client.get(f"/api/books/page/{fn}", query_string={"n": 999}).status_code >= 400


def test_folder_comic_create_get_delete(client, upload):
    folder = "cim_test_comic"
    for i in range(3):
        upload(f"p{i}.png", seed=900 + i, folder=folder)
    j = client.post("/api/comic_create", json={"folder": folder, "title": "Test Comic",
                                               "author": "Me"}).get_json()
    assert j["success"], j
    c = client.get("/api/comic", query_string={"folder": folder}).get_json()
    assert c["success"] and c["comic"]["title"] == "Test Comic" and c["comic"]["author"] == "Me"
    assert client.post("/api/comic_update", json={"folder": folder, "title": "Renamed"}).get_json()["success"]
    assert client.get("/api/comic", query_string={"folder": folder}).get_json()["comic"]["title"] == "Renamed"
    assert client.post("/api/comic_delete", json={"folder": folder}).get_json()["success"]
    assert client.get("/api/comic", query_string={"folder": folder}).get_json()["success"] is False


def test_create_rejects_bad_folder(client):
    assert client.post("/api/comic_create", json={"folder": ""}).get_json()["success"] is False
    assert client.post("/api/comic_create", json={"folder": "../x"}).get_json()["success"] is False


# -- comic uploads under Settings -> Media -> Books -----------------------------------------
def _pages(seed):
    return {f"p{i:02}.png": png_bytes(seed=seed + i) for i in range(3)}


def _zip_bytes(pages):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, d in pages.items():
            z.writestr(n, d)
    return b.getvalue()


def _tar_bytes(pages):
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w") as t:
        for n, d in pages.items():
            ti = tarfile.TarInfo(n)
            ti.size = len(d)
            t.addfile(ti, io.BytesIO(d))
    return b.getvalue()


def _7z_bytes(pages):
    b = io.BytesIO()
    with convert.py7zr.SevenZipFile(b, "w") as a:
        for n, d in pages.items():
            a.writestr(d, n)
    return b.getvalue()


@pytest.fixture
def book_mode():
    saved = copy.deepcopy(convert.media_prefs())

    def set_(mode, target=".epub"):
        p = copy.deepcopy(saved)
        p["book"] = {"mode": mode, "target": target}
        convert.set_media_prefs(p)
    yield set_
    convert.set_media_prefs(saved)


@pytest.mark.parametrize("mode,target,want", [("all", ".epub", None), ("unsafe", ".epub", None),
                                              ("none", ".epub", None), ("all", ".pdf", None),
                                              ("all", ".cbz", ".cbz"), ("none", ".cbz", None)])
def test_comics_are_never_sent_to_calibre(client, upload, book_mode, mode, target, want):
    """! @brief A comic stays a comic: with an .epub / .pdf target it is kept as uploaded
    (the reader opens every comic archive), repacked only when .cbz is the target. A .cbr
    that is really a zip, a .cbt and a .cb7 (py7zr 1.x has no read()) all make it, with or
    without a ComicInfo.xml."""
    book_mode(mode, target)
    made = [("a.cbr", _zip_bytes(_pages(910))), ("b.cbt", _tar_bytes(_pages(920)))]
    if convert.py7zr is not None:
        made.append(("c.cb7", _7z_bytes(_pages(930))))
    for name, data in made:
        j = upload._post({"file": (io.BytesIO(data), name), "mode": "sync", "folder": f"cm_{mode}_{target[1:]}"}, name)
        fn = j["filename"]
        assert fn.endswith(want or name[-4:]), (name, fn)
        b = _shelf(client, fn)
        assert b and b["kind"] == "comic" and b["page_count"] == 3, (name, b)
        r = client.get(f"/api/books/page/{fn}", query_string={"n": 0})
        assert r.status_code == 200 and r.content_type.startswith("image/")

# -- tags: the tagging module's, never comic.json's or the editor's own -------------------
def _tagging(app):
    tg = app.module_host.get_service("tagging")
    if tg is None:
        pytest.skip("tagging module off")
    return tg


@pytest.fixture
def png_kept():
    """Images stored as uploaded (this box may have no cjxl)."""
    saved = copy.deepcopy(convert.media_prefs())
    p = copy.deepcopy(saved)
    p["image"] = {"mode": "none", "target": ".png"}
    convert.set_media_prefs(p)
    yield
    convert.set_media_prefs(saved)


def test_folder_comic_tags_are_the_cover_pages_tags(client, upload, app, png_kept):
    tg = _tagging(app)
    folder = "cim_test_comic_tags"
    for i in range(2):
        upload(f"p{i}.png", seed=940 + i, folder=folder)
    assert client.post("/api/comic_create", json={"folder": folder, "title": "T"}).get_json()["success"]
    try:
        o = client.get("/api/comics/open", query_string={"target": folder}).get_json()
        cover = o["page_files"][0]
        assert o["values"]["Tags"] == ""
        w = client.post("/api/comics/write", json={"target": folder, "patch": {
            "Title": "T2", "Tags": "cozy, character:reimu"}}).get_json()
        assert w["success"] and {"tag": "Tags", "value": "cozy, character:reimu"} in w["written"], w
        assert sorted(t["tag"] for t in tg.get(cover)) == ["character:reimu", "general:cozy"]
        o = client.get("/api/comics/open", query_string={"target": folder}).get_json()
        assert sorted(o["values"]["Tags"].split(", ")) == ["character:reimu", "cozy"]
        data = client.get("/api/comic", query_string={"folder": folder}).get_json()["comic"]
        assert sorted(data["tags"]) == ["character:reimu", "cozy"]
        assert "tags" not in (cc._load_comic_json(folder) or {})     # not kept in comic.json

        # a suggestion survives an edit of the confirmed tags
        tg.add(cover, ["maybe"], confirmed=False)
        client.post("/api/comics/write", json={"target": folder, "patch": {"Tags": "cozy"}})
        got = {t["tag"]: t["confirmed"] for t in tg.get(cover)}
        assert got == {"general:cozy": True, "general:maybe": False}, got

        # the page pipeline's merged tags land on the cover as suggestions
        merged = cc._merge_comic_analyses(folder, [("p0.png", {"tags": ["sky", "cozy"]})], summarize=False)
        assert merged["tags"] == ["sky", "cozy"]
        got = {t["tag"]: t["confirmed"] for t in tg.get(cover)}
        assert got["general:sky"] is False and got["general:cozy"] is True
    finally:
        client.post("/api/comic_delete", json={"folder": folder})


def test_archive_comic_tags_go_through_the_tagging_module(client, app):
    tg = _tagging(app)
    rel = "tags_comic.cbz"
    p = media_path(rel)
    with zipfile.ZipFile(p, "w") as z:
        for n in range(2):
            z.writestr("%03d.png" % n, png_bytes(seed=950 + n))
    try:
        br.index_one(rel)
        w = client.post("/api/comics/write", json={"target": rel, "patch": {
            "Series": "Run", "Tags": "cozy, genre:space"}}).get_json()
        assert w["success"], w
        assert sorted(t["tag"] for t in tg.get(rel)) == ["general:cozy", "genre:space"]
        m = bmr.read_metadata(p, "cbz")
        assert m["series"] == "Run"
        # ComicInfo Tags is the flat copy (confirmed leaves) the keyword contract keeps
        assert m.get("keywords") == ["cozy", "space"], m.get("keywords")
        o = client.get("/api/comics/open", query_string={"target": rel}).get_json()
        assert sorted(o["values"]["Tags"].split(", ")) == ["cozy", "genre:space"]
    finally:
        db = app.module_host.db()
        db.execute("DELETE FROM books WHERE rel_path=?", (rel,))
        db.commit()
        for ext in (".cbz", ".xmp"):
            try:
                os.remove(p[:-4] + ext)
            except OSError:
                pass
