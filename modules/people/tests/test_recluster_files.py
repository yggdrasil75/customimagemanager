"""! @file
@brief A recluster believes the files: a name changed or cleared in a file replaces what the
face cache says, stale suggestions go, and faces the files say nothing about keep theirs."""
import numpy as np
import pytest

from cimtest import box, post_json
from modules.people import people_core as pc


@pytest.fixture
def faces(app, host, upload, monkeypatch):
    """! @brief add(seed, group, region name, row name, confirmed) -> (rel, face id): a picture
    with one face, in its file and in the cache; faces of one group look alike."""
    made, db = [], app._db()
    kept = db.execute("SELECT * FROM face_regions").fetchall()
    db.execute("DELETE FROM face_regions")
    db.commit()
    monkeypatch.setattr(pc, "_body_on", lambda: False)
    monkeypatch.setattr(pc, "_faces", lambda: {
        "cluster": lambda vecs, mode=None, eps=None: [int(np.argmax(v)) for v in vecs]})
    monkeypatch.setattr(pc, "_faces_read", {})

    def add(seed, group, said, cached, confirmed=1, region=True):
        rel = upload(seed=seed)
        made.append(rel)
        if region:
            host.update_file(rel, set={"regions": [box(class_name="face", region_type="face", region_name=said,
                                                       cx=.3, cy=.3, w=.2, h=.2)]})
        vec = np.eye(8, dtype=np.float32)[group]
        db.execute("DELETE FROM face_regions WHERE rel_path=?", (rel,))
        fid = db.execute("INSERT INTO face_regions(rel_path, cx, cy, w, h, embedding, embed_mode, name, confirmed, "
                         "cluster_id) VALUES (?,.3,.3,.2,.2,?,'arcface',?,?,?)",
                         (rel, vec.tobytes(), cached, confirmed, 900 + group)).lastrowid
        db.commit()
        return rel, fid
    yield add
    db.execute("DELETE FROM face_regions")
    for r in kept:
        db.execute(f"INSERT INTO face_regions({','.join(r.keys())}) VALUES ({','.join('?' * len(r))})", tuple(r))
    db.commit()


def _row(app, fid):
    r = app._db().execute("SELECT name, confirmed, cluster_id FROM face_regions WHERE id=?", (fid,)).fetchone()
    return r[0], r[1], r[2]


def test_the_name_in_the_file_wins(app, client, faces):
    _a, one = faces(9701, 1, "Ann", "Bob")
    _b, two = faces(9702, 1, "", "", 0)
    assert post_json(client, "/api/faces/scan", {})["success"]
    assert _row(app, one)[:2] == ("Ann", 1)
    assert _row(app, two)[:2] == ("Ann", 0) and _row(app, one)[2] == _row(app, two)[2]


def test_a_name_the_file_no_longer_has_is_not_put_back(app, client, faces):
    _a, one = faces(9703, 2, "", "Bob")
    _b, two = faces(9704, 2, "", "Bob", 0)
    assert post_json(client, "/api/faces/scan", {})["success"]
    assert _row(app, one)[:2] == ("", 0) and _row(app, two)[:2] == ("", 0)


def test_faces_the_file_says_nothing_about_keep_their_name(app, client, faces):
    _a, one = faces(9705, 3, "", "Cy", region=False)
    assert post_json(client, "/api/faces/scan", {})["success"]
    assert _row(app, one)[:2] == ("Cy", 1)


def test_a_denied_name_given_again_in_the_file_counts(app, client, faces):
    _a, one = faces(9706, 4, "Dee", "", 0)
    _b, two = faces(9707, 4, "Dee", "Dee")
    app._db().execute("UPDATE face_regions SET not_name='Dee' WHERE id=?", (one,))
    app._db().commit()
    assert post_json(client, "/api/faces/scan", {})["success"]
    assert _row(app, one)[:2] == ("Dee", 1) and _row(app, one)[2] == _row(app, two)[2] >= 0


def test_unknown_and_carved_off_faces_lose_the_name_in_the_file(app, client, host, faces):
    for seed, url, body in ((9708, "/api/faces/unknown", {}), (9709, "/api/faces/split", {"mode": "new"})):
        rel, fid = faces(seed, 5, "Eve", "Eve")
        assert post_json(client, url, {"ids": [fid], **body})["success"]
        assert not host.core.read_metadata(app.get_safe_path(app.MEDIA_DIR, rel))["regions"][0].get("region_name")
        assert post_json(client, "/api/faces/scan", {})["success"]
        assert _row(app, fid)[:2] == ("", 0)


def test_a_background_recluster_reads_changed_files_only(app, host, faces, monkeypatch):
    rel, fid = faces(9710, 6, "Flo", "Bob")
    pc._recluster()
    assert _row(app, fid)[:2] == ("Flo", 1)
    read = []
    real = pc._faces_from_file
    monkeypatch.setattr(pc, "_faces_from_file", lambda r: read.append(r) or real(r))
    pc._recluster()
    assert read == []
    pc._recluster(everything=True)
    assert read == [rel]


def test_a_name_that_can_not_be_written_is_not_reported_saved(app, client, faces, monkeypatch):
    _rel, fid = faces(9711, 7, "", "", 0)
    monkeypatch.setattr(pc, "update_file", _failing(pc.update_file))
    r = client.post("/api/faces/name", json={"cluster_id": 907, "name": "Gus"}).get_json()
    assert not r["success"] and r["error"]
    assert _row(app, fid)[:2] == ("", 0)


def _failing(real):
    """! @brief update_file whose writes to files fail; cache rows still go through."""
    def f(*a, **kw):
        return real(*a, **kw) if kw.get("dont_write") else {"success": False, "changed": [], "error": "disk full"}
    return f
