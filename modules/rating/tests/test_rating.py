"""! @file
@brief Rating module: user stars in the file and the `ratings` mirror, the service and
feature, the mirror following the files (index, external edits, rename, delete), the
legacy files-column fold, search / sort, the IQA scan through the picked iqa model,
and the rating fields it enriches onto /api/metadata."""
import os
import shutil

import pytest
from PIL import Image

from cimtest import read_meta, post_json, load_image, picked_model, picked_name

FOLDER = "rating_test"


@pytest.fixture
def svc(host):
    return host.get_service("rating")


@pytest.fixture
def jpeg(app, host):
    """! @brief make(name, index=True) -> rel: a small JPEG in the test folder, indexed."""
    made = []
    os.makedirs(os.path.join(app.MEDIA_DIR, FOLDER), exist_ok=True)

    def make(name, index=True):
        rel = f"{FOLDER}/{name}"
        Image.new("RGB", (16, 12), (len(name) * 9 % 255, 10, 10)).save(os.path.join(app.MEDIA_DIR, rel), "JPEG")
        made.append(rel)
        if index:
            host.core.index_file(rel, force=True)
        return rel
    yield make
    for rel in made:
        app._purge_file_everywhere(rel)
    shutil.rmtree(os.path.join(app.MEDIA_DIR, FOLDER), ignore_errors=True)


def _exif(app, rel):
    """! @brief The file's EXIF rating tags as {name: raw}."""
    from modules.metadata import exif_import
    out = {}
    for grp in exif_import.read_exif(os.path.join(app.MEDIA_DIR, rel)).get("groups", []):
        for f in grp.get("fields", []):
            if f.get("present") and f.get("name") in ("Rating", "RatingPercent"):
                out[f["name"]] = int(f["raw"])
    return out


def _list(client, q):
    j = client.get("/api/list", query_string={"q": q, "folder": FOLDER, "page": 0}).get_json()
    assert j.get("success", True) is not False, j
    return [f.get("filename") or f.get("rel_path") for f in j["files"]]


def test_user_stars_roundtrip(client, upload):
    fn = upload(seed=601)
    j = post_json(client, "/api/rating/set", {"filename": fn, "stars": 4})
    assert j["success"] and j["stars"] == 4
    m = read_meta(client, fn)
    assert m["rating"] == 4 and m["rating_user"] is True and m["effective_rating"] == 4
    assert post_json(client, "/api/rating/set", {"filename": fn, "stars": 9})["stars"] == 5   # clamped
    assert post_json(client, "/api/rating/set", {"filename": fn, "stars": "x"})["success"] is False
    # the old route name still works
    post_json(client, "/api/iqa_set", {"filename": fn, "stars": None})
    m = read_meta(client, fn)
    assert m["rating_user"] is False and m["rating"] is None


def test_set_writes_the_file_and_index_reads_it_back(app, host, svc, jpeg):
    rel = jpeg("a.jpg")
    assert svc.get(rel) == {"stars": None, "iqa": None, "user": False, "effective": None}
    res = svc.set(rel, 3)
    assert res == {"success": True, "stars": 3, "changed": True}
    assert _exif(app, rel) == {"Rating": 6, "RatingPercent": 60}
    # the mirror is rebuilt from the file: drop the row, re-index, the rating is back
    svc.drop(rel)
    assert svc.get(rel)["stars"] is None
    host.core.index_file(rel, force=True)
    assert svc.get(rel)["stars"] == 3
    assert svc.set(rel, None)["success"]
    assert _exif(app, rel) == {}
    assert svc.get(rel)["stars"] is None
    # core keeps no rating of its own
    assert "rating" not in host.core.read_metadata(os.path.join(app.MEDIA_DIR, rel))


def test_external_exif_edit_updates_the_mirror(app, host, svc, jpeg):
    rel = jpeg("b.jpg")
    # an EXIF editor write (any update_file exif=) fires file.metadata_changed
    res = host.core.update_file(rel, exif={"RatingPercent": 80})
    assert res["success"], res
    assert svc.get(rel)["stars"] == 4
    host.core.update_file(rel, exif={"RatingPercent": None})
    assert svc.get(rel)["stars"] is None


def test_read_and_write_go_through_the_metadata_service(app, host, svc, jpeg, upload):
    """The rating is read and written through metadata.read / metadata.write; a stored
    upload (a JXL: its rating lives in the sidecar) keeps it through a sidecar rebuild,
    like tags, the description and albums do."""
    rel = jpeg("m.jpg")
    md = host.get_service("metadata")
    assert md.write(rel, {"exif:RatingPercent": 40})["success"]
    assert svc.read(rel) == 2 and svc.get(rel)["stars"] == 2          # file.metadata_changed
    assert svc.set(rel, 5)["success"]
    assert str(md.read(rel, ["exif:Rating"])["exif:Rating"]) == "10"
    fn = upload(seed=611)
    assert svc.set(fn, 3)["success"] and svc.read(fn) == 3
    assert host.core.rebuild_sidecar(fn)["success"]
    assert svc.read(fn) == 3 and svc.get(fn)["stars"] == 3


def test_rename_and_delete_follow_the_file(app, host, svc, jpeg):
    rel = jpeg("c.jpg")
    svc.set(rel, 5)
    new = f"{FOLDER}/c2.jpg"
    host.emit("file.renamed", old_rel=rel, new_rel=new)
    assert svc.get(new)["stars"] == 5 and svc.get(rel)["stars"] is None
    host.emit("file.deleted", rel_path=new)
    assert svc.get(new)["stars"] is None


def test_feature_actions(host, svc, jpeg):
    rel = jpeg("f.jpg")
    api = host.feature_api("rating")
    assert api is not None
    assert api.set(rel, 2)["success"]
    assert api.get(rel)["stars"] == 2
    assert {a["action"] for a in host.feature_actions_for("rating")} == {"get", "set"}


def test_search_and_sort(client, host, svc, jpeg):
    a, b, c = jpeg("s1.jpg"), jpeg("s2.jpg"), jpeg("s3.jpg")
    svc.set(a, 5)
    svc.set(b, 2)
    svc.set_iqa(c, 3.5, 0.1, "fake", commit=True)        # an estimate only
    assert sorted(_list(client, "rating:>=4")) == [a]
    assert sorted(_list(client, "rating:2..4")) == [b, c]
    assert sorted(_list(client, "-rating:>=3")) == [b]
    assert sorted(_list(client, "is:rated")) == [a, b]
    assert sorted(_list(client, "is:unrated")) == [c]
    assert _list(client, "sort:-rating") == [a, c, b]
    # the user stars only (what tiering and the other modules see)
    assert svc.user_stars([a, b, c]) == {a: 5, b: 2}


def test_storage_tiers_rank_through_the_module(app, svc, jpeg):
    """! @brief Tiering knows no ratings: this module's priority hook ranks your stars
    (3+ ahead of unrated, 2- behind); an IQA estimate does not count."""
    a, b, c = jpeg("t1.jpg"), jpeg("t2.jpg"), jpeg("t3.jpg")
    svc.set(a, 5)
    svc.set(b, 1)
    svc.set_iqa(c, 5.0, 0.0, "fake", commit=True)
    assert app.tiering._priorities([a, b, c]) == {a: 2.5, b: -1.5}


def test_enricher_on_listing_rows(client, svc, jpeg):
    a = jpeg("e.jpg")
    svc.set(a, 4)
    j = client.get("/api/list", query_string={"folder": FOLDER, "page": 0}).get_json()
    row = next(f for f in j["files"] if f["filename"] == a)
    assert (row["rating"], row["rating_user"], row["effective_rating"]) == (4, True, 4)


def test_legacy_files_columns_are_folded_once(host, svc, jpeg):
    """! @brief A library from before the module owned ratings: files.rating / rating_user
    and the iqa_* columns go into `ratings`, and are blanked so a later clear sticks."""
    from modules.rating.module import _migrate_legacy
    a, b, c = jpeg("l1.jpg"), jpeg("l2.jpg"), jpeg("l3.jpg")
    db = host.db()
    cols = {r["name"] for r in db.execute("PRAGMA table_info(files)").fetchall()}
    for col, typ in (("rating", "INTEGER"), ("rating_user", "INTEGER DEFAULT 0"), ("iqa_score", "REAL"),
                     ("iqa_brisque", "REAL"), ("iqa_model", "TEXT"), ("iqa_manual", "INTEGER DEFAULT 0")):
        if col not in cols:
            db.execute(f"ALTER TABLE files ADD COLUMN {col} {typ}")
    db.execute("UPDATE files SET rating=4, rating_user=1 WHERE rel_path=?", (a,))
    db.execute("UPDATE files SET iqa_score=2.5, iqa_brisque=40, iqa_model='brisque' WHERE rel_path=?", (b,))
    db.execute("UPDATE files SET iqa_score=3, iqa_manual=1 WHERE rel_path=?", (c,))
    db.commit()
    _migrate_legacy(db, host.logger)
    assert svc.get(a) == {"stars": 4, "iqa": None, "user": True, "effective": 4}
    assert svc.get(b)["iqa"] == 2.5 and svc.get(b)["stars"] is None
    assert svc.get(c)["stars"] == 3
    assert db.execute("SELECT COUNT(*) FROM files WHERE rating IS NOT NULL OR iqa_score IS NOT NULL "
                      "OR rating_user<>0 OR iqa_manual<>0").fetchone()[0] == 0
    # cleared afterwards: a second fold brings nothing back
    svc.set(a, None)
    _migrate_legacy(db, host.logger)
    assert svc.get(a)["stars"] is None


def test_scan_with_fake_iqa(client, upload, fake_model):
    fake_model("iqa", lambda img, *a, **k: {"raw": 1.0, "quality": 0.9})
    fn = upload(seed=602)
    j = client.post("/api/iqa_scan", json={"filenames": [fn]}).get_json()
    assert j["success"] and j["scored"] == 1
    m = read_meta(client, fn)
    assert m["rating_iqa"] is not None and m["effective_rating"] == m["rating_iqa"]
    assert m["rating_user"] is False


def test_user_rating_beats_model(client, upload, fake_model):
    fake_model("iqa", lambda img, *a, **k: {"raw": 0.0, "quality": 0.1})
    fn = upload(seed=603)
    client.post("/api/rating/set", json={"filename": fn, "stars": 5})
    client.post("/api/iqa_scan", json={"filenames": [fn], "force": True})
    assert read_meta(client, fn)["effective_rating"] == 5


def test_models_route(client):
    j = client.get("/api/iqa_models").get_json()
    assert j["success"] and isinstance(j["models"], list)


def test_real_iqa_prefers_sharp(client, upload, app):
    """! @brief The picked iqa model rates the sharp fixture above a blurred copy."""
    import cv2, io
    picked_model(app, "iqa")
    img = load_image("person_single.jpg")
    blur = cv2.GaussianBlur(img, (0, 0), 6)
    names = []
    for i, im in enumerate((img, blur)):
        ok, buf = cv2.imencode(".png", im)
        j = client.post("/api/upload", data={"file": (io.BytesIO(buf.tobytes()), f"iqa{i}.png"),
                                             "mode": "sync"}, content_type="multipart/form-data").get_json()
        names.append(j["filename"]); upload.made.append(j["filename"])
    post_json(client, "/api/iqa_scan", {"filenames": names, "force": True})
    sharp, blurred = (read_meta(client, n)["rating_iqa"] for n in names)
    who = picked_name(app, "iqa")
    assert sharp is not None and blurred is not None, \
        f"{who} scored nothing (sharp={sharp}, blurred={blurred})"
    assert sharp >= blurred, f"{who}: sharp rated {sharp} stars, heavily blurred copy {blurred}"


def _stars_strip(client):
    ui = client.get("/api/module_ui").get_json()
    p = next(p for p in ui["panels"] if p["id"] == "rating_stars")
    assert p.get("web", True) is not False, "the page draws the declared strip too"
    return next(b for b in p["blocks"] if b["type"] == "status")["url"]


def test_ratings_are_declared_badges_and_a_strip(client, upload):
    """No rating script: the tile badges and the stars of the open file are declarations,
    and a set answers with the row fields its tile shows (reply tiles)."""
    ui = client.get("/api/module_ui").get_json()
    badges = {b["field"]: b for b in ui["tile_badges"] if b["module_id"] == "rating"}
    assert badges["rating_stars_user"]["tone"] == "warn" and badges["rating_stars_est"]["tone"] == "muted"
    fn = upload(seed=761)
    v = client.get(_stars_strip(client) + "?filename=" + fn).get_json()
    v = v.get("view", v)
    st = v["stars"]
    assert (st["url"], st["field"], st["max"], st.get("keys")) == ("/api/rating/set", "stars", 5, True)
    assert st["value"] is None and st["label"] == "unscored"
    d = client.post("/api/rating/set", json={"filename": fn, "stars": 3}).get_json()
    assert d["tiles"][fn]["rating_stars_user"] == "★★★"
    assert d["tiles"][fn]["rating_stars_est"] is None
    row = next(f for f in client.get("/api/list?q=" + os.path.basename(fn)).get_json()["files"]
               if f["filename"] == fn)
    assert row["rating_stars_user"] == "★★★"


def test_a_reader_gets_no_star_buttons(app, client, upload):
    from cimtest import signed_in_as
    fn = upload(seed=762)
    url = _stars_strip(client)
    with signed_in_as(app, {"id": 97, "username": "rate_reader", "is_admin": False,
                            "features": {"rating": 1, "ai.iqa": 1}}):
        v = client.get(url + "?filename=" + fn).get_json()
        v = v.get("view", v)
        assert v["lines"] and not v["actions"] and "url" not in v["stars"], "the stars show, read-only"
        r = client.post("/api/rating/set", json={"filename": fn, "stars": 5})
        assert r.status_code == 403 or r.get_json().get("success") is False


def test_star_text():
    from modules.rating.module import star_text
    assert (star_text(None), star_text(0.2), star_text(3.5), star_text(5)) == \
        (None, "|", "★★★½", "★" * 5)
