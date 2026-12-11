"""! @file
@brief People module: person/face region creation, box reuse on rescan, and name
propagation from the Faces/Bodies tabs into the image's MWG regions.

Model-free tests hand _face_detect_batch fake detectors; the last test uses
the real picked detectors on tests/fixtures/person_single.jpg."""
import pytest
from cimtest import picked_model, picked_name, read_meta, write_meta, box, media_path

from modules.people import people_core as pc

PERSON = {"class_name": "person", "cx": .5, "cy": .55, "w": .4, "h": .8, "conf": .9}
FACE = {"cx": .5, "cy": .25, "w": .12, "h": .15, "conf": .9}


def _runs(persons=(PERSON,), faces=(FACE,)):
    return (lambda img, *a, **k: [dict(f) for f in faces],
            lambda img, *a, **k: [dict(p) for p in persons])


def _detect(fn, persons=(PERSON,), faces=(FACE,)):
    face_run, person_run = _runs(persons, faces)
    failed = pc._face_detect_batch([fn], face_run=face_run, person_run=person_run,
                                   faces=True, bodies=True)
    assert failed == 0


def _by_class(regions, cls):
    return [r for r in regions if r["class_name"] == cls]


def test_detection_writes_person_and_face_regions(client, upload):
    fn = upload(seed=101)
    _detect(fn)
    regs = read_meta(client, fn)["regions"]
    person, face = _by_class(regs, "person"), _by_class(regs, "face")
    assert len(person) == 1 and len(face) == 1, regs
    for r in person + face:
        assert r["region_type"] == r["class_name"], "type must be the class"
        assert r["region_name"] == "", "instance name starts blank"
        assert r["confirmed"] is False


def test_rescan_reuses_boxes(client, upload):
    """! @brief Detecting again (boxes jitter slightly between runs) must not stack boxes."""
    fn = upload(seed=102)
    _detect(fn)
    jitter_p = dict(PERSON, cx=.505, w=.41)
    jitter_f = dict(FACE, cy=.252)
    _detect(fn, persons=(jitter_p,), faces=(jitter_f,))
    regs = read_meta(client, fn)["regions"]
    assert len(_by_class(regs, "person")) == 1 and len(_by_class(regs, "face")) == 1, regs


def test_existing_named_box_survives_detection(client, upload):
    fn = upload(seed=103)
    write_meta(client, fn, regions=[box(class_name="person", region_name="jill", confirmed=True,
                                        cx=.5, cy=.55, w=.4, h=.8)])
    _detect(fn)
    person = _by_class(read_meta(client, fn)["regions"], "person")
    assert len(person) == 1
    assert person[0]["region_name"] == "jill" and person[0]["confirmed"] is True


def test_face_name_sets_instance_name_not_class(client, upload, app, ungated):
    fn = upload(seed=104)
    _detect(fn)
    db = app._db()
    n = db.execute("SELECT COUNT(*) FROM face_regions WHERE rel_path=?", (fn,)).fetchone()[0]
    if n == 0:
        pytest.skip("no face embedder cached the face (embed.faces unavailable)")
    db.execute("UPDATE face_regions SET cluster_id=9001 WHERE rel_path=?", (fn,)); db.commit()
    j = client.post("/api/faces/name", json={"cluster_id": 9001, "name": "jill"}).get_json()
    assert j["success"] and j["named"] == 1
    regs = read_meta(client, fn)["regions"]
    face = _by_class(regs, "face")
    assert len(face) == 1
    assert face[0]["region_name"] == "jill" and face[0]["confirmed"] is True
    assert face[0]["region_type"] == "face", "naming must not change the type"
    assert _by_class(regs, "person")[0]["region_name"] == "", "face naming must not touch the person box"
    assert client.post("/api/faces/name", json={"cluster_id": 9001, "name": ""}).get_json()["success"] is False


def test_body_name_sets_instance_name(client, upload, app, ungated):
    fn = upload(seed=105)
    _detect(fn)
    db = app._db()
    if not db.execute("SELECT COUNT(*) FROM body_regions WHERE rel_path=?", (fn,)).fetchone()[0]:
        pytest.skip("no body embedder cached the person (embed.bodies unavailable)")
    db.execute("UPDATE body_regions SET cluster_id=9002 WHERE rel_path=?", (fn,)); db.commit()
    assert client.post("/api/bodies/name", json={"cluster_id": 9002, "name": "jill"}).get_json()["success"]
    person = _by_class(read_meta(client, fn)["regions"], "person")
    assert person[0]["region_name"] == "jill" and person[0]["region_type"] == "person"


def test_delete_purges_face_cache(client, upload, app):
    fn = upload(seed=106)
    _detect(fn)
    client.post("/api/delete", json={"filename": fn})
    db = app._db()
    for t in ("face_regions", "body_regions"):
        assert db.execute(f"SELECT COUNT(*) FROM {t} WHERE rel_path=?", (fn,)).fetchone()[0] == 0


@pytest.mark.parametrize("route", ["/api/faces/clusters", "/api/faces/progress",
                                   "/api/bodies/clusters", "/api/persons/directory",
                                   "/api/persons/review"])
def test_read_routes(client, route, ungated):
    r = client.get(route)
    assert r.status_code == 200 and r.get_json().get("success") is not False, r.get_data(as_text=True)[:200]


def test_real_detectors_on_single_person(client, upload, app):
    """! @brief The picked detect.persons / detect.faces on a real one-person photo."""
    picked_model(app, "detect.persons")
    fn = upload.media("person_single.jpg")
    assert pc._face_detect_batch([fn], faces=True, bodies=True) == 0
    regs = read_meta(client, fn)["regions"]
    assert len(_by_class(regs, "person")) == 1, (
        f"{len(_by_class(regs, 'person'))} person boxes from "
        f"{picked_name(app, 'detect.persons')} / {picked_name(app, 'detect')}; "
        f"tests/test_fixtures.py says whether person_single.jpg is the problem. Got: {regs}")
    assert all(r["region_type"] == r["class_name"] for r in regs)

def _fake_face_rows(db, rel, cluster_id, n, drawn, seed):
    import numpy as np
    rng = np.random.default_rng(seed)
    base = rng.normal(size=512).astype(np.float32); base /= np.linalg.norm(base)
    for i in range(n):
        v = base + rng.normal(scale=0.02, size=512).astype(np.float32); v /= np.linalg.norm(v)
        db.execute("INSERT INTO face_regions(rel_path,cx,cy,w,h,embedding,embed_mode,cluster_id,drawn) "
                   "VALUES (?,?,?,?,?,?,?,?,?)",
                   (rel, .1 + i * .05, .2, .1, .1, v.tobytes(), "arcface", cluster_id, drawn))
    db.commit()
    return base


def test_skip_tags_and_ai_generated_skip_the_scan(client, upload, app, host):
    fn = upload(seed=107)
    assert host.get_service("tagging").set(fn, ["anime"])["success"]
    app.state["face_skip_tags"] = "anime, illustration"
    try:
        assert pc._skip_scan_reason(fn) == "tag:anime"
        _detect(fn)
    finally:
        app.state["face_skip_tags"] = ""
    db = app._db()
    assert db.execute("SELECT face_done FROM files WHERE rel_path=?", (fn,)).fetchone()[0] == 1
    assert _by_class(read_meta(client, fn)["regions"], "face") == []
    assert pc._skip_scan_reason(fn) == ""
    db.execute("UPDATE files SET ai_generated=1 WHERE rel_path=?", (fn,)); db.commit()
    app.state["face_skip_ai_generated"] = True
    try:
        assert pc._skip_scan_reason(fn) == "ai_generated"
    finally:
        app.state["face_skip_ai_generated"] = False


def test_not_real_remembers_centroid(client, upload, app, ungated):
    """Every cluster is listed (the drawn-face pixel check that folded some away is gone);
    "Not a real person" drops a cluster and keeps its look-alikes out of future scans."""
    import numpy as np
    a, b = upload("drawn_a.png", seed=108), upload("drawn_b.png", seed=109)
    db = app._db()
    db.execute("DELETE FROM face_regions WHERE cluster_id IN (9101, 9102)")
    db.execute("DELETE FROM face_rejects")
    photo = _fake_face_rows(db, a, 9101, 3, 0.10, seed=1)
    drawn = _fake_face_rows(db, b, 9102, 3, 0.80, seed=2)
    try:
        j = client.get("/api/faces/clusters").get_json()
        assert {9101, 9102} <= {c["id"] for c in j["clusters"]} and "drawn_hidden" not in j

        j = client.post("/api/faces/not_real_cluster", json={"cluster_id": 9102}).get_json()
        assert j["success"] and j["marked"] == 3 and j["remembered"]
        assert db.execute("SELECT COUNT(*) FROM face_regions WHERE cluster_id=9102").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM face_regions WHERE rel_path=? AND not_face=1",
                          (b,)).fetchone()[0] == 3
        rejects = pc._reject_centroids("arcface")
        assert rejects is not None and rejects.shape == (1, 512)
        # a look-alike of the rejected character is auto-rejected; the photo person is not
        assert pc._near_reject(drawn + np.random.default_rng(3).normal(scale=0.02, size=512).astype(np.float32), rejects)
        assert not pc._near_reject(photo, rejects)
        assert pc._reject_centroids("appearance") is None
    finally:
        db.execute("DELETE FROM face_regions WHERE cluster_id IN (9101, 9102) OR rel_path IN (?,?)", (a, b))
        db.execute("DELETE FROM face_rejects"); db.commit()

def test_face_flags_file_data_round_trip(client, upload, app, ungated):
    """! @brief "Not a face" and "unknown" are per-face user decisions: they are kept in
    the file (Xmp.cim.Data "people") and a sync pull rebuilds them after the rows go."""
    fn = upload("flags_rt.png", seed=110)
    db = app._db()
    db.execute("DELETE FROM face_regions WHERE rel_path=?", (fn,))
    _fake_face_rows(db, fn, 9201, 3, 0.1, seed=4)
    try:
        ids = [r[0] for r in db.execute("SELECT id FROM face_regions WHERE rel_path=? ORDER BY cx", (fn,))]
        assert client.post("/api/faces/not_face", json={"ids": [ids[0]]}).get_json()["success"]
        assert client.post("/api/faces/unknown", json={"ids": [ids[1]]}).get_json()["success"]
        d = app.file_data(fn, "people")
        assert [round(b["cx"], 3) for b in d["rejects"]] == [0.1]
        assert [round(b["cx"], 3) for b in d["unknown"]] == [0.15]
        # the DB loses every row: a pull brings both decisions back as tombstone rows
        db.execute("DELETE FROM face_regions WHERE rel_path=?", (fn,)); db.commit()
        app.module_host.emit("library.sync", direction="pull", rel_paths=[fn])
        got = {round(r[0], 3): (r[1], r[2], r[3]) for r in db.execute(
            "SELECT cx, not_face, unknown, cluster_id FROM face_regions WHERE rel_path=?", (fn,))}
        assert got == {0.1: (1, 0, -1), 0.15: (0, 1, -1)}
        # push restores a missing file copy; unmark clears it
        assert app.set_file_data(fn, "people", None)["success"]
        app.module_host.emit("library.sync", direction="push", rel_paths=None)
        assert app.file_data(fn, "people") == d
        flagged = [r[0] for r in db.execute(
            "SELECT id FROM face_regions WHERE rel_path=? AND (not_face=1 OR unknown=1)", (fn,))]
        assert client.post("/api/faces/unmark", json={"ids": flagged}).get_json()["success"]
        assert app.file_data(fn, "people") is None
    finally:
        db.execute("DELETE FROM face_regions WHERE rel_path=?", (fn,)); db.commit()


def test_merge_candidates_rank_look_alikes_and_merge_nothing(client, upload, app, ungated):
    import numpy as np
    a, b = upload("merge_cand.png", seed=131), upload("merge_cand_b.png", seed=132)
    db = app._db()
    db.execute("DELETE FROM face_regions WHERE cluster_id IN (9201, 9202, 9203)")
    base = _fake_face_rows(db, a, 9201, 3, 0.0, seed=11)
    _fake_face_rows(db, b, 9203, 3, 0.0, seed=12)                       # someone else
    rng = np.random.default_rng(13)                                       # the same face again
    for i in range(3):
        v = base + rng.normal(scale=0.02, size=512).astype(np.float32); v /= np.linalg.norm(v)
        db.execute("INSERT INTO face_regions(rel_path,cx,cy,w,h,embedding,embed_mode,cluster_id) "
                   "VALUES (?,?,?,?,?,?,?,?)", (a, .1 + i * .05, .6, .1, .1, v.tobytes(), "arcface", 9202))
    db.commit()
    try:
        j = client.get("/api/faces/merge_candidates?cluster_id=9201").get_json()
        assert j["success"]
        sim = {int(k): v for k, v in j["similar"].items()}
        assert sim[9202] > 0.9 and sim[9203] < 0.3 and 9201 not in sim
        counts = dict(db.execute("SELECT cluster_id, COUNT(*) FROM face_regions WHERE cluster_id IN "
                                 "(9201, 9202, 9203) GROUP BY cluster_id").fetchall())
        assert counts == {9201: 3, 9202: 3, 9203: 3}                     # ranking only
        assert not client.get("/api/faces/merge_candidates").get_json()["success"]
    finally:
        db.execute("DELETE FROM face_regions WHERE cluster_id IN (9201, 9202, 9203)")
        db.commit()


def test_cluster_faces_pages_every_face_least_certain_first(client, upload, app, ungated):
    import numpy as np
    a, b = upload("allfaces_a.png", seed=141), upload("allfaces_b.png", seed=142)
    db = app._db()
    db.execute("DELETE FROM face_regions WHERE cluster_id=9301")
    base = _fake_face_rows(db, a, 9301, 5, 0.0, seed=21)
    rng = np.random.default_rng(22)                       # one stranger swept in
    odd = rng.normal(size=512).astype(np.float32); odd /= np.linalg.norm(odd)
    odd_id = db.execute("INSERT INTO face_regions(rel_path,cx,cy,w,h,embedding,embed_mode,cluster_id) "
                        "VALUES (?,?,?,?,?,?,?,?)", (b, .5, .5, .1, .1, odd.tobytes(), "arcface", 9301)).lastrowid
    db.commit()
    try:
        j = client.get("/api/faces/cluster_faces?cluster_id=9301&limit=4").get_json()
        assert j["success"] and j["total"] == 6 and len(j["faces"]) == 4
        assert j["faces"][0]["id"] == odd_id and j["faces"][0]["dist"] > j["faces"][1]["dist"]
        rest = client.get("/api/faces/cluster_faces?cluster_id=9301&offset=4&limit=4").get_json()["faces"]
        assert len(rest) == 2 and not ({f["id"] for f in rest} & {f["id"] for f in j["faces"]})
        assert len(client.get("/api/faces/cluster_faces?cluster_id=9301&order=newest").get_json()["faces"]) == 6
        assert client.get("/api/faces/cluster_faces").status_code == 400
    finally:
        db.execute("DELETE FROM face_regions WHERE cluster_id=9301")
        db.commit()


def test_a_hand_drawn_named_face_joins_the_people_list(client, upload, app, ungated):
    import contextlib, os, time
    from modules.people import personlib
    fn = upload("hand_face.png", seed=151)
    db = app._db()
    try:
        write_meta(client, fn, regions=[box(class_name="face", region_name="Hand Drawn Harriet",
                                                     cx=.4, cy=.4, w=.2, h=.3)])
        row = db.execute("SELECT id, cluster_id, name, confirmed FROM face_regions WHERE rel_path=?", (fn,)).fetchone()
        assert row and row["cluster_id"] >= 0 and row["name"] == "Hand Drawn Harriet" and row["confirmed"] == 1
        names = [c["name"] for c in client.get("/api/faces/clusters").get_json()["clusters"]]
        assert "Hand Drawn Harriet" in names
        # embedded in the background - when a face embedder is installed (the
        # ultralight install has none: the face still joins the person, unembedded)
        if pc._faces() is not None:
            for _ in range(100):
                if db.execute("SELECT embedding FROM face_regions WHERE id=?", (row["id"],)).fetchone()[0] is not None:
                    break
                time.sleep(0.1)
            assert db.execute("SELECT embedding FROM face_regions WHERE id=?", (row["id"],)).fetchone()[0] is not None
        # saving again doesn't add it twice
        write_meta(client, fn, regions=[box(class_name="face", region_name="Hand Drawn Harriet",
                                                     cx=.4, cy=.4, w=.2, h=.3)])
        assert db.execute("SELECT COUNT(*) FROM face_regions WHERE rel_path=?", (fn,)).fetchone()[0] == 1
        # a box drawn over a face the scan already found names that face, no second row
        db.execute("INSERT INTO face_regions(rel_path,cx,cy,w,h,cluster_id) VALUES (?,?,?,?,?,-1)",
                   (fn, .8, .8, .1, .1))
        db.commit()
        write_meta(client, fn, regions=[
            box(class_name="face", region_name="Hand Drawn Harriet", cx=.4, cy=.4, w=.2, h=.3),
            box(class_name="face", region_name="Hand Drawn Harriet", cx=.805, cy=.8, w=.1, h=.1)])
        rows = db.execute("SELECT cx, name FROM face_regions WHERE rel_path=? ORDER BY cx", (fn,)).fetchall()
        assert [(round(r["cx"], 2), r["name"]) for r in rows] == [(0.4, "Hand Drawn Harriet"), (0.8, "Hand Drawn Harriet")]
        # while the scan saves a file, its named boxes are the scan's
        pc._scan_saving.add(fn)
        try:
            assert pc._add_hand_face(fn, {"cx": .2, "cy": .7, "w": .1, "h": .1}, "Someone") == 0
        finally:
            pc._scan_saving.discard(fn)
    finally:
        cids = [r[0] for r in db.execute("SELECT DISTINCT cluster_id FROM face_regions WHERE rel_path=? "
                                         "AND cluster_id>=0", (fn,))]
        ph = ",".join("?" * len(cids)) or "NULL"
        uids = [r[0] for r in db.execute(f"SELECT uuid FROM persons WHERE cluster_id IN ({ph})", cids)]
        db.execute("DELETE FROM face_regions WHERE rel_path=?", (fn,))
        db.execute(f"DELETE FROM persons WHERE cluster_id IN ({ph})", cids)
        db.commit()
        for u in uids:
            with contextlib.suppress(FileNotFoundError):
                os.remove(personlib._path(pc.MEDIA_DIR, u))
        pc.rebuild_persons_cache()


def test_covers_posters_and_listed_folders_stay_out_of_people(client, upload, app, ungated):
    """! @brief Excluded pictures are still scanned (automation runs on them); their faces
    just don't join a person. A face someone named there stays."""
    saved = {k: app.state.get(k) for k in ("face_skip_artwork", "face_skip_folders")}
    try:
        app.state["face_skip_artwork"] = True
        app.state["face_skip_folders"] = "wallpapers\n*/scans"
        assert pc.people_excluded("music/Artist/Album/cover.jpg").startswith("section:")
        assert pc.people_excluded("movies/Heat (1995)/poster.jpg").startswith("section:")
        assert pc.people_excluded("books/Dune/cover.jxl").startswith("section:")
        assert pc.people_excluded("photos/2019/folder.jpg") == "artwork"
        assert pc.people_excluded("photos/The Matrix (1999)-fanart.jpg") == "artwork"
        assert pc.people_excluded("wallpapers/a.jpg") == "folder:wallpapers"
        assert pc.people_excluded("home/scans/x.jpg") == "folder:*/scans"
        assert pc.people_excluded("photos/2019/IMG_back.jpg") == ""
        assert pc.people_excluded("wallpapers-old/a.jpg") == ""
        assert pc._skip_scan_reason("music/Artist/Album/cover.jpg") == ""      # still scanned
        app.state["face_skip_artwork"] = False
        assert pc.people_excluded("photos/2019/folder.jpg") == ""

        app.state["face_skip_artwork"] = True
        cov = upload("cover.png", seed=161, folder="skiptest")
        keep = upload("skip_keep.png", seed=162, folder="skiptest")
        db = app._db()
        _fake_face_rows(db, cov, 9401, 2, 0.0, seed=31)
        _fake_face_rows(db, keep, 9402, 2, 0.0, seed=32)
        db.execute("UPDATE face_regions SET name='Named', confirmed=1 WHERE rel_path=? AND cx<0.12", (cov,))
        db.commit()
        assert pc.detach_excluded_faces() == 1
        rows = db.execute("SELECT rel_path, cluster_id, confirmed FROM face_regions WHERE rel_path IN (?, ?)",
                          (cov, keep)).fetchall()
        assert len(rows) == 4                                               # nothing deleted
        assert sorted(r["cluster_id"] for r in rows if r["rel_path"] == cov) == [-1, 9401]
        assert {r["cluster_id"] for r in rows if r["rel_path"] == keep} == {9402}
    finally:
        app.state.update(saved)
        app._db().execute("DELETE FROM face_regions WHERE rel_path LIKE 'skiptest/%'")
        app._db().commit()

def test_regroup_splits_a_wrongly_merged_person(client, upload, app, ungated):
    """Two people merged into one (and named as one) come apart by look: the preview
    finds the two groups, and applying it gives the second group a person of its own,
    named or unnamed, with the wrong name gone from its faces."""
    a, b = upload("regroup_a.png", seed=141), upload("regroup_b.png", seed=142)
    db = app._db()
    db.execute("DELETE FROM face_regions WHERE cluster_id IN (9401, 9402)")
    _fake_face_rows(db, a, 9401, 6, 0.0, seed=31)
    _fake_face_rows(db, b, 9402, 4, 0.0, seed=32)
    other = {r[0] for r in db.execute("SELECT id FROM face_regions WHERE cluster_id=9402")}
    try:
        assert client.post("/api/faces/merge", json={"src": 9402, "dst": 9401, "confirm": True}).get_json()["success"]
        db.execute("UPDATE face_regions SET name='Ann', confirmed=1 WHERE cluster_id=9401"); db.commit()
        j = client.post("/api/faces/regroup", json={"cluster_id": 9401}).get_json()
        assert j["success"] and [g["count"] for g in j["groups"]] == [6, 4]
        assert set(j["groups"][1]["ids"]) == other and j["groups"][1]["names"] == {"Ann": 4}
        assert j["groups"][0]["faces"] and {"id", "rel", "cx"} <= set(j["groups"][0]["faces"][0])
        # forced into three groups with k
        j3 = client.post("/api/faces/regroup", json={"cluster_id": 9401, "k": 3}).get_json()
        assert len(j3["groups"]) == 3 and sum(g["count"] for g in j3["groups"]) == 10
        r = client.post("/api/faces/regroup", json={"cluster_id": 9401, "groups": [g["ids"] for g in j["groups"]],
                                                    "keep": 0, "names": {"1": "Bob"}}).get_json()
        assert r["success"] and len(r["made"]) == 1 and r["made"][0]["name"] == "Bob"
        new = r["made"][0]["cluster_id"]
        rows = db.execute("SELECT id, cluster_id, name, confirmed FROM face_regions WHERE id IN (%s)"
                          % ",".join("?" * len(other)), list(other)).fetchall()
        assert {(x[1], x[2], x[3]) for x in rows} == {(new, "Bob", 1)}
        assert db.execute("SELECT COUNT(*) FROM face_regions WHERE cluster_id=9401 AND name='Ann'").fetchone()[0] == 6
        assert not client.post("/api/faces/regroup", json={"cluster_id": 9401, "groups": [[1]]}).get_json()["success"]
    finally:
        db.execute("DELETE FROM face_regions WHERE rel_path IN (?, ?)", (a, b))
        db.commit()


def test_not_this_person_takes_the_face_out_for_good(client, upload, app, ungated, monkeypatch):
    """"Not this person" on a face of a named person: the face leaves the person, loses the
    name (in the index and in the file), and a later recluster does not put it back - it
    used to keep its confirmed name, so it came straight back (at the end of the list)."""
    import numpy as np
    from modules.people import people_core as pc
    a = upload("deny_a.png", seed=151)
    db = app._db()
    db.execute("DELETE FROM face_regions WHERE cluster_id=9501")
    base = _fake_face_rows(db, a, 9501, 6, 0.0, seed=41)
    db.execute("UPDATE face_regions SET name='Ann', confirmed=1 WHERE cluster_id=9501"); db.commit()
    ids = [r[0] for r in db.execute("SELECT id FROM face_regions WHERE cluster_id=9501 ORDER BY id")]
    try:
        j = client.post("/api/faces/split", json={"id": ids[0]}).get_json()
        assert j["success"], j
        row = db.execute("SELECT cluster_id, name, confirmed FROM face_regions WHERE id=?", (ids[0],)).fetchone()
        assert tuple(row) == (-1, "", 0)
        assert client.get("/api/faces/cluster_faces?cluster_id=9501").get_json()["total"] == 5
        # the next recluster: everything that looks like Ann groups together again
        # other tests' faces may still be in the table (other sizes): they join nobody
        fake = {"cluster": lambda vecs, mode=None, eps=None: [0 if v.shape == base.shape and float(np.dot(v, base)) > 0.9
                                                             else -1 for v in vecs]}
        monkeypatch.setattr(pc, "_faces", lambda: fake)
        pc._recluster_table("face_regions", "arcface", lambda m: None)
        pc._propagate_cluster_names(db, "face_regions"); db.commit()
        row = db.execute("SELECT cluster_id, name FROM face_regions WHERE id=?", (ids[0],)).fetchone()
        assert row[0] == -1 and row[1] == "", "the denied face came back to Ann"
        back = db.execute("SELECT COUNT(DISTINCT cluster_id), MIN(name) FROM face_regions WHERE id IN (%s)"
                          % ",".join("?" * 5), ids[1:]).fetchone()
        assert tuple(back) == (1, "Ann")
        # giving it to a person by hand lifts the "not Ann" memory
        assert client.post("/api/faces/assign", json={"face_id": ids[0], "filename": a, "name": "Ann"}).get_json()["success"]
        assert db.execute("SELECT COALESCE(not_name,'') FROM face_regions WHERE id=?", (ids[0],)).fetchone()[0] == ""
    finally:
        db.execute("DELETE FROM face_regions WHERE rel_path=?", (a,))
        db.commit()
