"""! @file
@brief Ownership & sharing: files under users/<name>/ belong to that account;
albums carry owner + visibility; library (partner) and album shares open
them up. Auth is off in the test app (every request is an admin), so `as`
swaps g.user for a real non-admin account for the duration of a block."""
import io
import os
import time
import zipfile

import pytest
from PIL import Image
import features
from cimtest import png_bytes, signed_in_as


@pytest.fixture(scope="module")
def accounts(client):
    """! @brief Two real non-admin accounts (through the admin API; the test app's
    requests are all admin), removed afterwards."""
    out = {}
    for name in ("own_alice", "own_bob"):
        r = client.post("/api/auth/users/create", json={"username": name, "password": "pw", "role": "custom"})
        assert r.status_code == 200, r.get_json()
        out[name] = r.get_json()["user"]
    yield out
    for u in out.values():
        client.post("/api/auth/users/delete", json={"id": u["id"]})


def as_(app, acct):
    """! @brief Requests run as this real non-admin account."""
    return signed_in_as(app, {**acct, "is_admin": False, "features": features.effective_permissions(
        "custom", {"tab.albums": "write", "data.delete": "write", "data.upload": "write",
                   "settings.sharing": "write"})})


def as_admin(app, acct):
    """! @brief Like as_, but the account is an admin (a real id, unlike the test
    app's anonymous admin)."""
    return signed_in_as(app, {**acct, "is_admin": True, "features": features.effective_permissions("admin", {})})


def _names(client, **q):
    j = client.get("/api/list", query_string=q).get_json()
    assert j["success"], j
    return {f["filename"] for f in j["files"]}


def _albums(client):
    return {a["name"]: a for a in client.get("/api/albums").get_json()["albums"]}


def test_ownership_end_to_end(app, client, upload, accounts, host):
    assert host.has_service("ownership")
    alice, bob = accounts["own_alice"], accounts["own_bob"]
    pub = upload("own_pub.png", seed=11, scope="public")
    assert not pub.startswith("users/")
    with as_(app, alice):
        mine = upload("own_mine.png", seed=12, scope="personal")  # uploads default to public now
        assert upload("own_default.png", seed=19).startswith("own_default")   # ... like this one
        assert mine == "users/own_alice/own_mine.jxl"
        assert os.path.exists(os.path.join("media", mine))
        assert {pub, mine} <= _names(client)
        assert client.get(f"/api/thumb/{mine}").status_code == 200
        # can't upload into someone else's tree
        r = client.post("/api/upload", data={"file": (io.BytesIO(png_bytes(seed=13)), "own_sneak.png"),
                                             "mode": "sync", "scope": "public", "folder": "users/own_bob"},
                        content_type="multipart/form-data")
        assert r.status_code == 400
    assert not os.path.exists(os.path.join("media", "users", "own_bob"))

    with as_(app, bob):
        assert pub in _names(client) and mine not in _names(client)
        assert client.get(f"/api/thumb/{mine}").status_code != 200
        assert client.get(f"/api/file/{mine}").status_code != 200
        folders = {f["path"] for f in client.get("/api/folders").get_json()["folders"]}
        assert "users/own_alice" not in folders
        client.post("/api/delete", json={"filename": mine})
    assert os.path.exists(os.path.join("media", mine))      # bob's delete was ignored

    # albums: alice's album is private until shared
    with as_(app, alice):
        r = client.post("/api/albums/create", json={"name": "own_album", "files": [mine]})
        assert r.status_code == 200, r.get_json()
        a = _albums(client)["own_album"]
        assert a["owner"] == "own_alice" and a["visibility"] == "private" and a["level"] == "owner"
    with as_(app, bob):
        assert "own_album" not in _albums(client)
        assert client.post("/api/albums/add", json={"album": "own_album", "files": [pub]}).status_code == 403
        assert client.post("/api/albums/delete", json={"name": "own_album"}).status_code == 403
        assert client.post("/api/albums/share", json={"album": "own_album", "visibility": "public"}).status_code == 403
    with as_(app, alice):
        r = client.post("/api/albums/share",
                        json={"album": "own_album", "shares": [{"user_id": bob["id"], "level": "read"}]})
        assert r.status_code == 200 and r.get_json()["shares"][0]["username"] == "own_bob"
    with as_(app, bob):
        assert _albums(client)["own_album"]["level"] == "read"
        assert mine in _names(client, album="own_album")       # a shared album exposes its members
        assert client.get(f"/api/thumb/{mine}").status_code == 200
        assert mine in _names(client)                          # shared-album members show in the gallery too
        assert client.post("/api/albums/add", json={"album": "own_album", "files": [pub]}).status_code == 403
        client.post("/api/delete", json={"filename": mine})    # read share != write
    assert os.path.exists(os.path.join("media", mine))

    # public album: everyone sees it
    with as_(app, alice):
        client.post("/api/albums/share", json={"album": "own_album", "visibility": "public", "shares": []})
    with as_(app, bob):
        assert _albums(client)["own_album"]["level"] == "read"

    # partner (library) sharing
    with as_(app, alice):
        r = client.post("/api/share/library", json={"user_id": bob["id"], "level": "read"})
        assert r.status_code == 200
        assert client.get("/api/share/library").get_json()["partners"][0]["username"] == "own_bob"
    with as_(app, bob):
        assert mine in _names(client)
        assert "users/own_alice" in {f["path"] for f in client.get("/api/folders").get_json()["folders"]}
        j = client.get("/api/share/library").get_json()
        assert j["shared_with_me"][0]["username"] == "own_alice"
        client.post("/api/delete", json={"filename": mine})
    assert os.path.exists(os.path.join("media", mine))
    with as_(app, alice):
        client.post("/api/share/library", json={"user_id": bob["id"], "level": None})
        assert client.post("/api/albums/delete", json={"name": "own_album"}).status_code == 200
    with as_(app, bob):
        assert mine not in _names(client)

    # admin sees everything
    assert {pub, mine} <= _names(client)


def _cbz():
    """! @brief A three-page comic archive."""
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for i in range(3):
            z.writestr(f"p{i}.png", png_bytes(seed=60 + i))
    return b.getvalue()


def test_books_in_a_personal_tree_stay_private(app, client, upload, accounts):
    """! @brief Books and comics live in their own table and reach the gallery through a
    search provider: they follow the same rule as images. Another account sees them
    nowhere (gallery tiles, shelf, authors, status, detail, cover, download)."""
    alice, bob = accounts["own_alice"], accounts["own_bob"]
    with as_(app, alice):
        j = upload._post({"file": (io.BytesIO(_cbz()), "own_comic.cbz"), "mode": "sync", "scope": "personal"},
                         "own_comic.cbz")
    rel = j["filename"]
    assert rel.startswith("users/own_alice/")
    for _ in range(20):
        if any(b["rel_path"] == rel for b in client.get("/api/books/list").get_json()["books"]):
            break
        time.sleep(0.25)
    shelf = client.get("/api/books/status").get_json()["books"]          # the admin counts it
    with as_(app, alice):
        assert rel in _names(client)
        assert any(b["rel_path"] == rel for b in client.get("/api/books/list").get_json()["books"])
    with as_(app, bob):
        assert rel not in _names(client)
        assert rel not in _names(client, folder="users/own_alice")
        assert not any(b["rel_path"] == rel for b in client.get("/api/books/list").get_json()["books"])
        assert client.get("/api/books/status").get_json()["books"] == shelf - 1
        assert client.get("/api/books/detail", query_string={"rel_path": rel}).status_code == 404
        assert client.get(f"/api/books/cover/{rel}").status_code == 404
        assert client.get(f"/api/books/download/{rel}").status_code == 404
        assert client.get("/api/books/page/" + rel, query_string={"n": 0}).status_code == 404
        assert client.post("/api/books/delete", json={"rel_path": rel}).status_code == 404
    assert os.path.exists(os.path.join("media", rel))
    assert any(b["rel_path"] == rel for b in client.get("/api/books/list").get_json()["books"])  # admin
    client.post("/api/books/delete", json={"rel_path": rel})


def test_gallery_drops_provider_results_the_viewer_may_not_see(app, client, accounts, monkeypatch):
    """! @brief The core checks every injected result against the access policies, so a
    provider that forgets to filter cannot leak another account's files."""
    alice, bob = accounts["own_alice"], accounts["own_bob"]
    hidden = "users/own_alice/leak/secret.thing"
    public = "leak/public.thing"

    def leaky(text, folder, structured=None):
        return [{"kind": "thing", "rel_path": hidden}, {"kind": "thing", "rel_path": public},
                {"kind": "thing", "folder": "pub_comic", "cover": "users/own_alice/c.jpg"}]
    host = app.module_host
    monkeypatch.setattr(host, "search_providers", list(host.search_providers) + [leaky])
    with as_(app, bob):
        names = {f.get("rel_path") or f.get("folder") for f in
                 client.get("/api/list").get_json()["files"]}
        assert public in names
        assert hidden not in names
        assert "pub_comic" not in names          # its cover is in alice's tree
    with as_(app, alice):
        names = {f.get("rel_path") or f.get("folder") for f in
                 client.get("/api/list").get_json()["files"]}
        assert hidden in names


def test_gallery_leaves_out_results_of_a_feature_the_viewer_lacks(app, client, accounts, monkeypatch):
    """! @brief A provider registered with feature= gives nothing to a user without read
    on it (book tiles for someone blocked from the Books tab)."""
    bob = accounts["own_bob"]

    def books(text, folder, structured=None):
        return [{"kind": "book", "rel_path": "shelf/a_book.epub"}]
    host = app.module_host
    monkeypatch.setattr(host, "search_providers", list(host.search_providers) + [books])
    monkeypatch.setitem(host.search_provider_features, id(books), "tab.books")

    def names(perms):
        with signed_in_as(app, {**bob, "is_admin": False,
                                "features": features.effective_permissions("custom", perms)}):
            return {f.get("rel_path") for f in client.get("/api/list").get_json()["files"]}
    assert "shelf/a_book.epub" in names({"tab.books": "read"})
    assert "shelf/a_book.epub" not in names({"tab.books": "block"})


def _jpeg_size(data):
    """! @brief (w, h) of JPEG bytes."""
    img = Image.open(io.BytesIO(data))
    assert img.format == "JPEG"
    return img.size


def test_profile_pictures(app, client, accounts, host):
    alice, bob = accounts["own_alice"], accounts["own_bob"]
    pic_dir = os.path.join(host.media_dir, ".profiles")
    try:
        with as_(app, alice):
            # a 400x300 PNG -> stored as a 256x256 JPEG
            r = client.post("/api/profile/picture",
                            data={"file": (io.BytesIO(png_bytes(400, 300, seed=21)), "me.png")},
                            content_type="multipart/form-data")
            assert r.status_code == 200, r.get_data(as_text=True)
            j = r.get_json()
            assert j["success"] and j["has_picture"] and j["url"].startswith(f"/api/profile/picture/{alice['id']}.jpg?v=")
            assert os.path.isfile(os.path.join(pic_dir, f"{alice['id']}.jpg"))
            r = client.get(f"/api/profile/picture/{alice['id']}.jpg")
            assert r.status_code == 200 and r.mimetype == "image/jpeg"
            assert _jpeg_size(r.data) == (256, 256)
            etag = r.headers.get("ETag")
            assert etag and r.headers.get("Cache-Control")
            uploaded = r.data
            assert client.get(f"/api/profile/picture/{alice['id']}.jpg",
                              headers={"If-None-Match": etag}).status_code == 304
            # the library response carries avatars for the people listed
            lib = client.get("/api/share/library").get_json()
            assert lib["me"]["has_picture"] and lib["me"]["picture_url"] == j["url"]
            row = next(u for u in lib["users"] if u["id"] == bob["id"])
            assert row["has_picture"] is False and row["picture_url"].startswith(f"/api/profile/picture/{bob['id']}.jpg")
            # garbage is refused
            r = client.post("/api/profile/picture", data={"file": (io.BytesIO(b"not an image"), "x.png")},
                            content_type="multipart/form-data")
            assert r.status_code == 400
            # non-admin cannot touch someone else's picture
            r = client.post(f"/api/profile/picture?user_id={bob['id']}",
                            data={"file": (io.BytesIO(png_bytes(seed=22)), "x.png")},
                            content_type="multipart/form-data")
            assert r.status_code == 403
            assert client.post(f"/api/profile/picture/delete?user_id={bob['id']}").status_code == 403
            # delete -> the generated initials avatar is served instead
            r = client.post("/api/profile/picture/delete")
            assert r.status_code == 200 and r.get_json()["has_picture"] is False
            assert not os.path.exists(os.path.join(pic_dir, f"{alice['id']}.jpg"))
            r = client.get(f"/api/profile/picture/{alice['id']}.jpg")
            assert r.status_code == 200 and r.mimetype == "image/jpeg"
            assert _jpeg_size(r.data) == (256, 256) and r.data != uploaded
            assert r.headers.get("ETag") and r.headers["ETag"] != etag
            # any signed-in user may fetch any user's picture
            assert client.get(f"/api/profile/picture/{bob['id']}.jpg").status_code == 200
            assert client.get("/api/profile/picture/999999.jpg").status_code == 404

        # the admin (auth off: the anonymous admin has no account of its own, so
        # it must name a target) sets bob's picture
        r = client.post("/api/profile/picture",
                        data={"file": (io.BytesIO(png_bytes(seed=23)), "x.png")},
                        content_type="multipart/form-data")
        assert r.status_code == 401
        with as_admin(app, alice):
            r = client.post(f"/api/profile/picture?user_id={bob['id']}",
                            data={"file": (io.BytesIO(png_bytes(seed=23)), "x.png")},
                            content_type="multipart/form-data")
            assert r.status_code == 200, r.get_data(as_text=True)
            assert r.get_json()["user_id"] == bob["id"]
        assert os.path.isfile(os.path.join(pic_dir, f"{bob['id']}.jpg"))
        with as_(app, bob):
            assert client.get("/api/share/library").get_json()["me"]["has_picture"] is True
        with as_admin(app, alice):
            assert client.post(f"/api/profile/picture/delete?user_id={bob['id']}").status_code == 200
        assert not os.path.exists(os.path.join(pic_dir, f"{bob['id']}.jpg"))
    finally:
        for u in (alice, bob):
            try:
                os.remove(os.path.join(pic_dir, f"{u['id']}.jpg"))
            except OSError:
                pass

def test_an_ownerless_album_says_so_and_sharing_claims_it(app, client, accounts):
    """An album from before ownership (or made by a sync) had no badge and no share
    button, while owned ones did, with nothing saying why. It now reports itself as
    unowned (public, shareable by anyone who can edit it) and sharing it claims it."""
    db = app._db()
    db.execute("DELETE FROM album_owners WHERE album='own_legacy'")
    db.execute("INSERT OR REPLACE INTO albums(name, description, cover, created) VALUES ('own_legacy','','',0)")
    db.commit()
    try:
        alice = accounts["own_alice"]
        with as_(app, alice):
            a = _albums(client)["own_legacy"]
            assert a.get("unowned") is True and a["level"] == "owner" and a["shares"] == []
            r = client.post("/api/albums/share", json={"album": "own_legacy", "visibility": "private"})
            assert r.status_code == 200, r.get_json()
            a = _albums(client)["own_legacy"]
            assert not a.get("unowned") and a["owner"] == "own_alice" and a["visibility"] == "private"
        with as_(app, accounts["own_bob"]):
            assert "own_legacy" not in _albums(client)        # now alice's private album
    finally:
        db.execute("DELETE FROM album_owners WHERE album='own_legacy'")
        db.execute("DELETE FROM albums WHERE name='own_legacy'")
        db.commit()


def test_album_sharing_in_the_albums_tab(app, client, upload, accounts, host):
    """The albums module's Albums tab gets a privacy badge on every album and, for the
    owner, a Share button opening the declared share dialog, whose form saves the shares."""
    if not host.has_service("albums"):
        pytest.skip("albums module off")
    alice, bob = accounts["own_alice"], accounts["own_bob"]
    panels = {p["id"]: p for p in host.ui["panels"]}
    lst = next(b["url"] for b in panels["albums"]["blocks"] if b["id"] == "list")
    dlg = panels["ownership_album_share"]
    assert dlg["where"]["kind"] == "dialog"
    view = next(b["url"] for b in dlg["blocks"] if b["type"] == "status")
    save = next(b for b in dlg["blocks"] if b["type"] == "form")["actions"][0]["url"]
    with as_(app, alice):
        pic = upload("own_share_ui.png", seed=31, scope="personal")
        assert client.post("/api/albums/create", json={"name": "ui_share", "files": [pic]}).status_code == 200
        item = next(i for i in client.get(lst).get_json()["items"] if i["title"] == "ui_share")
        assert item["badge"] == "private"
        share = next(a for a in item["actions"] if a.get("open") == "ownership_album_share")
        assert share["context"] == {"album": "ui_share"}
        v = client.get(view, query_string={"album": "ui_share"}).get_json()
        keys = [f["key"] for f in v["forms"]["share"]["fields"]]
        assert keys[0] == "public" and "user_{}".format(bob["id"]) in keys
        r = client.post(save, json={"album": "ui_share", "public": False, "user_{}".format(bob["id"]): "read"})
        assert r.get_json()["success"]
        item = next(i for i in client.get(lst).get_json()["items"] if i["title"] == "ui_share")
        assert item["badge"] == "shared with 1"
    with as_(app, bob):
        item = next(i for i in client.get(lst).get_json()["items"] if i["title"] == "ui_share")
        assert item["badge"] == "own_alice | view only"
        assert [a["label"] for a in item["actions"]] == ["Open"]      # no rename, delete or share
        assert not client.post(save, json={"album": "ui_share", "public": True}).get_json()["success"]
    with as_(app, alice):
        assert client.post("/api/albums/delete", json={"name": "ui_share"}).status_code == 200
