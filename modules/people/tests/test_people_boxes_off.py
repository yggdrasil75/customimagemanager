"""! @file
@brief People with the boxes module off: the scan still runs (the file is marked done,
no region is written), cached faces cluster (when the faces module is there), a cluster
is named, a face is assigned to
a new person (a record with an id), and the People routes and search answer from the
people DB; only writing face / person boxes into the file's regions is skipped."""
from cimtest import run_app

_OFF_SCRIPT = '''
    import io, json
    import numpy as np
    import manager
    manager.state["auth"]["enabled"] = False
    from cimtest import png_bytes
    from modules.capabilities import capabilities
    capabilities.capability_denials = lambda: {}
    from modules.people import people_core as pc
    from modules.people import personlib
    h, c, out = manager.module_host, manager.app.test_client(), {}
    out["loaded"] = [h.core.module_loaded("people"), h.get_service("boxes") is None]
    db = manager._db()

    def up(seed, name):
        r = c.post("/api/upload", data={"file": (io.BytesIO(png_bytes(seed=seed)), name), "mode": "sync"},
                   content_type="multipart/form-data")
        return r.get_json()["filename"]
    f1, f2 = up(93, "ppl_off_1.png"), up(94, "ppl_off_2.png")
    regions = lambda rel: manager.read_metadata(manager.get_safe_path(manager.MEDIA_DIR, rel))["regions"]
    face = {"cx": .3, "cy": .3, "w": .15, "h": .2, "conf": .9}
    out["scan"] = pc._face_detect_batch([f1], face_run=lambda img, *a, **k: [dict(face)],
                                        person_run=lambda img, *a, **k: [], faces=True, bodies=False)
    out["done"] = db.execute("SELECT face_done FROM files WHERE rel_path=?", (f1,)).fetchone()[0]
    out["scan_regions"] = regions(f1)
    # the cache an embedder leaves (no face model on a test box): one look-alike per file
    v = np.random.default_rng(5).normal(size=512).astype(np.float32)
    for rel, noise in ((f1, 0.0), (f2, 0.01)):
        w = v + noise
        db.execute("DELETE FROM face_regions WHERE rel_path=?", (rel,))
        db.execute("INSERT INTO face_regions(rel_path,cx,cy,w,h,embedding,embed_mode) VALUES (?,?,?,?,?,?,?)",
                   (rel, .3, .3, .15, .2, (w / np.linalg.norm(w)).tobytes(), "arcface"))
    db.commit()
    out["faces"] = h.get_service("faces") is not None
    out["clusters_found"] = pc._recluster()
    if h.get_service("faces") is None:           # no face module here: what it would cluster
        db.execute("UPDATE face_regions SET cluster_id=9601 WHERE rel_path IN (?,?)", (f1, f2))
        db.commit()
    cids = {r[0] for r in db.execute("SELECT cluster_id FROM face_regions WHERE rel_path IN (?,?)", (f1, f2))}
    out["one_cluster"] = len(cids) == 1 and -1 not in cids
    cid = cids.pop()
    j = c.post("/api/faces/name", json={"cluster_id": cid, "name": "Ann"}).get_json()
    out["named"] = j["success"]
    out["names"] = sorted(r[0] for r in db.execute("SELECT name FROM face_regions WHERE cluster_id=?", (cid,)))
    j = c.post("/api/faces/assign", json={"filename": f2, "region": {"cx": .7, "cy": .3, "w": .1, "h": .1},
                                         "name": "Dora"}).get_json()
    out["assign"] = [j["success"], bool(j.get("uuid"))]
    out["record"] = (personlib.read(pc.MEDIA_DIR, j["uuid"]) or {}).get("name")
    out["directory"] = sorted(p["name"] for p in c.get("/api/persons/directory").get_json()["people"])
    out["cluster_names"] = sorted(x.get("name") or "" for x in c.get("/api/faces/clusters?show_drawn=1").get_json()["clusters"])
    out["search"] = c.get("/api/list", query_string={"q": f"person:{cid}"}).get_json()["total"]
    out["in_file"] = len(c.get("/api/faces/in_file", query_string={"filename": f2}).get_json()["faces"])
    out["regions"] = [regions(f1), regions(f2)]
    out["page"] = c.get("/").status_code
    print("RESULT " + json.dumps(out))
'''


def test_people_without_boxes(tmp_path):
    out = run_app(_OFF_SCRIPT, tmp_path / "work", off=("boxes",))
    assert out["loaded"] == [True, True]
    assert out["scan"] == 0 and out["done"] == 1 and out["scan_regions"] == []
    assert out["one_cluster"] and (out["clusters_found"] >= 1 or not out["faces"])
    assert out["named"] and out["names"] == ["Ann", "Ann"]
    assert out["assign"] == [True, True] and out["record"] == "Dora"
    assert {"Ann", "Dora"} <= set(out["directory"])
    assert "Ann" in out["cluster_names"]
    assert out["search"] == 2
    assert out["in_file"] == 2
    assert out["regions"] == [[], []], "no face box is written into the files"
    assert out["page"] == 200
