"""! @file
@brief Kept originals: what the app replaced is found, shown, downloaded and exported, the
true one first, across a second re-encode and a rename; a link planted in a file's data
reaches nothing outside the stores."""
import io
import os
import shutil

import pytest
from PIL import Image

from cimtest import media_path, post_json
import modules.encoding as enc

STORE = ".cim/reencoded"


@pytest.fixture
def jpeg(host):
    """! @brief A JPEG stored as it is, and the stores emptied afterwards."""
    rel = "orig_t/shot.jpg"
    os.makedirs(os.path.dirname(media_path(rel)), exist_ok=True)
    Image.effect_noise((64, 48), 60).convert("RGB").save(media_path(rel), "JPEG", quality=92)
    host.core.index_file(rel, force=True)
    yield rel
    for r in host.db().execute("SELECT rel_path FROM files WHERE rel_path LIKE 'orig_t%'").fetchall():
        host.core.delete_file(r[0], permanent=True)
    for d in ("orig_t", ".cim/reencoded/orig_t", ".cim/upscale_originals/orig_t"):
        shutil.rmtree(media_path(d), ignore_errors=True)


def _reencode(app, target, mode="all"):
    old = app.state.get("media_storage")
    app.module_host.set_config("media_storage", {"image": {"mode": mode, "target": target}}, save=False)
    try:
        st = enc._state["jobs"].run_now("reencode", "image", keep_originals=True, folder="orig_t")
        assert st["converted"] == 1 and not st["errors"], st
    finally:
        app.module_host.set_config("media_storage", old, save=False)


def _originals(client, rel):
    return client.get("/api/originals", query_string={"filename": rel}).get_json()["originals"]


def test_the_first_original_survives_a_second_reencode_and_a_rename(app, client, host, jpeg):
    with open(media_path(jpeg), "rb") as f:
        was = f.read()
    assert _originals(client, jpeg) == []
    _reencode(app, ".webp")
    _reencode(app, ".png")
    ok, err = host.core.move_file("orig_t/shot.png", "orig_t/sub/renamed.png")
    assert ok, err
    got = _originals(client, "orig_t/sub/renamed.png")
    assert [(o["name"], o["source"]) for o in got] == [("shot.jpg", "reencoded")]
    ask = {"filename": "orig_t/sub/renamed.png", "id": got[0]["id"]}
    r = client.post("/api/originals/download", json=ask)
    assert r.data == was and "shot.jpg" in r.headers["Content-Disposition"]
    assert client.get("/api/originals/view", query_string=ask).data == was          # a JPEG shows as it is
    assert "/api/originals/view?" in post_json(client, "/api/originals/show", ask)["view"]["image"]["src"]
    # export: the true original, the stored file
    ex = lambda f: client.post("/api/export", json={"files": [ask["filename"]], "format": f})
    assert ex("original").data == was
    with open(media_path(ask["filename"]), "rb") as f:
        assert ex("stored").data == f.read()


def test_a_copy_kept_before_links_is_found_by_name_and_linked_on_rename(client, host, jpeg):
    kept = media_path(f"{STORE}/orig_t/shot.tif")
    os.makedirs(os.path.dirname(kept))
    Image.new("RGB", (8, 8), (200, 10, 10)).save(kept)
    with open(media_path(f"{STORE}/orig_t/shot.mp4"), "wb") as f:      # another file's: a clip
        f.write(b"x")
    assert [o["name"] for o in _originals(client, jpeg)] == ["shot.tif"]
    assert host.core.move_file(jpeg, "orig_t/b.jpg")[0]
    got = _originals(client, "orig_t/b.jpg")
    assert [o["name"] for o in got] == ["shot.tif"]
    r = client.get("/api/originals/view", query_string={"filename": "orig_t/b.jpg", "id": got[0]["id"]})
    assert r.mimetype == "image/jpeg"                                   # a browser can't show a TIFF
    assert Image.open(io.BytesIO(r.data)).size == (8, 8)


def test_a_kept_raw_comes_first(client, host, jpeg):
    raw = media_path(".raws/t.dng")
    os.makedirs(os.path.dirname(raw), exist_ok=True)
    with open(raw, "wb") as f:
        f.write(b"raw bytes")
    host.db().execute("INSERT INTO raws(uid, path, orig_name, derived_rel, added) VALUES "
                      "('t1','.raws/t.dng','DSC1.DNG',?,1e12)", (jpeg,))
    host.db().commit()
    try:
        link = enc.service().keep_original(jpeg, media_path(jpeg), STORE)
        enc.service().link_original(jpeg, link)
        assert [o["source"] for o in _originals(client, jpeg)] == ["raw", "reencoded"]
        r = client.post("/api/export", json={"files": [jpeg], "format": "original"})
        assert r.data == b"raw bytes" and "DSC1.DNG" in r.headers["Content-Disposition"]
    finally:
        host.db().execute("DELETE FROM raws WHERE uid='t1'")
        host.db().commit()
        os.remove(raw)


@pytest.mark.parametrize("link", ["../../app_config.json", STORE + "/../../../app_config.json", "library.db", 7])
def test_a_planted_link_reaches_nothing(client, host, jpeg, link):
    host.core.set_file_data(jpeg, "encoding", {"original": link})
    assert _originals(client, jpeg) == []


def test_the_strip_shows_only_with_an_original(client, host, jpeg):
    p = next(p for p in client.get("/api/module_ui").get_json()["panels"] if p["id"] == "originals_strip")
    url = p["blocks"][0]["url"]
    assert client.get(url, query_string={"filename": jpeg}).get_json()["hidden"] is True
    enc.service().keep_original(jpeg, media_path(jpeg), STORE)
    a = client.get(url, query_string={"filename": jpeg}).get_json()["actions"][0]
    assert a["open"] == "originals" and a["context"] == {"filename": jpeg}
    assert client.get("/api/originals", query_string={"filename": ".cim/reencoded/" + jpeg}).status_code == 404


def test_versions_offer_the_first_one(client, host, jpeg):
    if host.get_service("revisions") is None:
        pytest.skip("revisions module not loaded")
    with open(media_path(jpeg), "rb") as f:
        was = f.read()
    buf = io.BytesIO()
    Image.new("RGB", (20, 20)).save(buf, "JPEG")
    r = client.post("/api/revisions/upload", data={"path": jpeg, "file": (io.BytesIO(buf.getvalue()), "n.jpg")},
                    content_type="multipart/form-data").get_json()
    assert r["success"], r
    got = _originals(client, jpeg)
    assert [(o["name"], o["source"]) for o in got] == [("shot (v1).jpg", "revisions")]
    assert client.post("/api/export", json={"files": [jpeg], "format": "original"}).data == was
    first = r["versions"][-1]
    v = client.get(f"/api/revisions/{first['id']}/view")
    assert v.data == was and v.mimetype == "image/jpeg" and "attachment" not in (v.headers.get("Content-Disposition") or "")
