"""! @file
@brief The library's version (/api/state lib_v): every change of the file list moves it -
whoever made it - so a page catches up with queued uploads, syncs and other users without
a reload; /api/folders counts once per version instead of on every call."""
import os
import shutil

import pytest
from PIL import Image


def _v(client):
    return client.get("/api/state").get_json()["lib_v"]


def _folders(client):
    return {f["path"]: f["count"] for f in client.get("/api/folders").get_json()["folders"]}


@pytest.fixture
def libdir(app):
    d = os.path.join(app.MEDIA_DIR, "libv_a")
    os.makedirs(d, exist_ok=True)
    yield d
    db = app._db()
    db.execute("DELETE FROM files WHERE rel_path LIKE 'libv_%'")
    db.commit()
    for x in ("libv_a", "libv_b"):
        shutil.rmtree(os.path.join(app.MEDIA_DIR, x), ignore_errors=True)


def _add(app, d, name):
    Image.new("RGB", (32, 24), (10, 200, 30)).save(os.path.join(d, name))
    assert app._index_file(f"libv_a/{name}", force=True)


def test_version_follows_adds_moves_and_deletes(app, client, libdir):
    v0 = _v(client)
    _add(app, libdir, "one.png")
    v1 = _v(client)
    assert v1 > v0, "a file was added"
    assert _folders(client).get("libv_a") == 1

    # re-indexing a file that did not change is not a change of the library
    assert not app._index_file("libv_a/one.png")
    assert _v(client) == v1
    db = app._db()                                  # nor is a write that changes nothing
    db.execute("UPDATE files SET mtime=mtime, rel_path=rel_path WHERE rel_path='libv_a/one.png'")
    db.commit()
    assert _v(client) == v1

    _add(app, libdir, "two.png")
    assert _folders(client).get("libv_a") == 2, "the cached folder list follows the new version"

    r = client.post("/api/move_folder", json={"folder": "libv_a", "new_folder": "libv_b"}).get_json()
    assert r["success"] and r["moved"] >= 2
    v2 = _v(client)
    assert v2 > v1, "a move is a change"
    f = _folders(client)
    assert f.get("libv_b") == 2 and "libv_a" not in f

    assert client.post("/api/delete", json={"filename": "libv_b/one.png"}).status_code == 200
    assert _v(client) > v2, "so is a delete"
    assert _folders(client).get("libv_b") == 1


def test_folder_counts_are_computed_once_per_version(app, client, libdir, monkeypatch):
    _add(app, libdir, "one.png")
    _folders(client)
    calls = []
    real = app._db

    class Spy:
        def __init__(self, c): self.c = c
        def execute(self, sql, *a):
            if sql.startswith("SELECT rel_path FROM files"):
                calls.append(sql)
            return self.c.execute(sql, *a)
        def __getattr__(self, k): return getattr(self.c, k)
    monkeypatch.setattr(app, "_db", lambda: Spy(real()))
    _folders(client); _folders(client)
    assert not calls, "same version: the cached counts"
    monkeypatch.setattr(app, "_db", real)
    _add(app, libdir, "two.png")
    monkeypatch.setattr(app, "_db", lambda: Spy(real()))
    _folders(client)
    assert len(calls) == 1, "a new version: counted again, once"