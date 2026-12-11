"""! @file
@brief HTTP surface through the Flask test client. Every test uploads its own
files via the `upload` fixture, which deletes them afterwards."""
import io, os
import pytest
from cimtest import png_bytes, read_tags


def _read(client, fn):
    r = client.post("/api/metadata", json={"filename": fn, "action": "read"})
    assert r.status_code == 200 and r.get_json()["success"], r.get_data(as_text=True)
    return r.get_json()["metadata"]


def _write(client, fn, desc="", regions=None):
    """! @brief Write the core fields (tags belong to the tagging module: modules/tagging/tests)."""
    r = client.post("/api/metadata", json={"filename": fn, "action": "write", "description": desc,
                                            "regions": regions or []})
    assert r.get_json()["success"]


def _lst(client, **q):
    r = client.get("/api/list", query_string=q)
    j = r.get_json(); assert j["success"], j
    return j


BOX = {"class_name": "person", "cx": .5, "cy": .5, "w": .4, "h": .8, "confirmed": False,
       "region_tags": [], "region_description": ""}


def test_state_and_info(client):
    j = client.get("/api/state").get_json()
    assert "classes" in j and "brand_name" in j
    assert client.get("/api/info").status_code == 200
    assert client.get("/").status_code == 200


def test_upload_converts_indexes_and_dedupes(client, upload):
    fn = upload("photo.png", seed=1)
    assert fn == "photo.jxl"
    assert os.path.exists(os.path.join("media", fn))
    lst = _lst(client)
    assert any(f["filename"] == fn for f in lst["files"])
    row = next(f for f in lst["files"] if f["filename"] == fn)
    assert (row["width"], row["height"], row["kind"]) == (48, 32, "image")
    # byte-identical re-upload is reported as a duplicate, not stored twice
    r = client.post("/api/upload", data={"file": (io.BytesIO(png_bytes(seed=1)), "again.png"),
                                         "mode": "sync"}, content_type="multipart/form-data")
    j = r.get_json()
    assert j["duplicate"] is True and j["existing_file"] == fn
    assert not os.path.exists(os.path.join("media", "again.jxl"))


def test_upload_rejects_missing_file(client):
    r = client.post("/api/upload", data={}, content_type="multipart/form-data")
    assert r.status_code in (400, 200) and not (r.get_json() or {}).get("success", False)


def test_metadata_write_read(client, upload):
    fn = upload(seed=2)
    _write(client, fn, "hello", [BOX])
    m = _read(client, fn)
    assert m["description"] == "hello"
    assert m["regions"][0]["region_type"] == "person" and m["regions"][0]["region_name"] == ""
    assert _lst(client, q="hello")["total"] == 1
    assert _lst(client, q="zzz")["total"] == 0
    assert _lst(client, q="is:unconfirmed")["total"] == 1
    r = client.post("/api/metadata", json={"filename": "../etc/passwd", "action": "read"})
    assert r.get_json()["success"] is False


def test_metadata_write_leaves_tags_to_the_tagging_module(client, upload):
    """! @brief The core editor write no longer takes tags: a `tags` field is ignored and
    the file's tags (the tagging module's) are kept."""
    fn = upload(seed=3)
    assert client.post("/api/tagging/set", json={"filename": fn, "tags": ["cat"]}).get_json()["success"]
    r = client.post("/api/metadata", json={"filename": fn, "action": "write", "tags": ["dog"],
                                            "description": "d", "regions": []})
    assert r.get_json()["success"]
    assert [t["tag"] for t in read_tags(client, fn)] == ["general:cat"]
    assert _read(client, fn)["tags"] == ["general:cat"]              # the tagging enricher's field
    assert client.post("/api/bulk_tag", json={"filenames": [fn], "tags": ["x"]}).status_code == 404


def test_bulk_runs_in_background_past_inline_budget(client, upload, app, monkeypatch):
    """! @brief More files than BULK_INLINE_MAX: the request returns a job at once, the
    work finishes on its own thread, /api/job/<id> reports it; a missing file is an
    error in the job, not a reason to stall."""
    import time
    monkeypatch.setattr(app, "BULK_INLINE_MAX", 1)
    files = [upload(f"bg{i}.png", seed=40 + i) for i in range(3)]
    # tagging's bulk route runs on the core's run_bulk
    r = client.post("/api/tagging/bulk", json={"filenames": files + ["nope.png"], "add": ["bgtag"]}).get_json()
    assert r["success"] and r["background"] and r["job"]["total"] == 3
    jid = r["job"]["id"]
    for _ in range(200):
        j = client.get(f"/api/job/{jid}").get_json()["job"]
        if not j["running"]:
            break
        time.sleep(0.05)
    assert not j["running"] and j["done"] == 3 and j["errors"] == ["nope.png"]
    assert all("general:bgtag" in [t["tag"] for t in read_tags(client, f)] for f in files)
    assert client.get("/api/job/zzz").status_code == 404
    # under the budget it is still inline, with the old reply shape
    r = client.post("/api/tagging/bulk", json={"filenames": files[:1], "remove": ["bgtag"]}).get_json()
    assert r["success"] and not r["background"] and r["updated"] == 1


def test_review_boxes_and_confirm_all(client, upload):
    fn = upload(seed=6)
    _write(client, fn, regions=[BOX, dict(BOX, cx=.2, cy=.2, w=.1, h=.1, class_name="face")])
    j = client.post("/api/review_boxes", json={"filename": fn, "decisions": [
        {"index": 0, "action": "accept", "name": "girl"},
        {"index": 1, "action": "deny"}]}).get_json()
    assert (j["accepted"], j["denied"], j["remaining_unconfirmed"]) == (1, 1, 0)
    regs = _read(client, fn)["regions"]
    assert len(regs) == 1 and regs[0]["class_name"] == "girl" and regs[0]["confirmed"]
    assert "girl" in client.get("/api/box_labels").get_json()["labels"]
    _write(client, fn, regions=[BOX, BOX])
    assert client.post("/api/confirm_all", json={"filename": fn}).get_json()["confirmed"] == 2
    assert all(r["confirmed"] for r in _read(client, fn)["regions"])
    assert _lst(client, q="is:unconfirmed")["total"] == 0


def test_flag_and_review_list(client, upload):
    fn = upload(seed=7)
    assert client.post("/api/flag", json={"filename": fn, "delete": True, "reason": "dup"}).get_json()["success"]
    j = client.get("/api/review_list").get_json()
    assert j["success"] and j["total"] >= 1
    assert any(it.get("filename") == fn for it in j["items"])
    client.post("/api/flag", json={"filename": fn, "delete": False})
    assert not any(it.get("filename") == fn for it in client.get("/api/review_list").get_json()["items"])
    assert client.post("/api/flag", json={"filename": "nope.jxl", "delete": True}).get_json()["success"] is False


def test_albums(client, upload):
    a, b = upload("al1.png", seed=8), upload("al2.png", seed=9)
    assert client.post("/api/albums/create", json={"name": ""}).status_code == 400
    j = client.post("/api/albums/create", json={"name": "Trip", "files": [a]}).get_json()
    assert j["success"] and j["added"] == 1
    assert client.post("/api/albums/create", json={"name": "Trip"}).status_code == 409
    assert client.post("/api/albums/add", json={"album": "Trip", "files": [b]}).get_json()["added"] == 1
    names = {x["name"]: x for x in client.get("/api/albums").get_json()["albums"]}
    assert names["Trip"]["count"] == 2
    assert client.post("/api/albums/of", json={"filename": a}).get_json()["albums"] == ["Trip"]
    assert _lst(client, album="Trip")["total"] == 2
    assert client.post("/api/albums/remove", json={"album": "Trip", "files": [a]}).get_json()["removed"] == 1
    assert _lst(client, album="Trip")["total"] == 1
    assert client.post("/api/albums/rename", json={"name": "Trip", "new_name": "Trip2"}).get_json()["success"]
    assert client.post("/api/albums/of", json={"filename": b}).get_json()["albums"] == ["Trip2"]
    assert client.post("/api/albums/delete", json={"name": "Trip2"}).get_json()["success"]
    assert "Trip2" not in {x["name"] for x in client.get("/api/albums").get_json()["albums"]}
    assert client.post("/api/albums/of", json={"filename": b}).get_json()["albums"] == []


def test_folders_move_delete(client, upload):
    fn = upload("mv.png", seed=10)
    _write(client, fn, "keepme")
    assert client.post("/api/move", json={"filename": fn, "new_folder": "sub/deep"}).get_json()["success"]
    new = "sub/deep/mv.jxl"
    assert os.path.exists(os.path.join("media", new)) and not os.path.exists(os.path.join("media", fn))
    assert os.path.exists(os.path.join("media", "sub/deep/mv.xmp"))   # sidecar travels
    assert _read(client, new)["description"] == "keepme"
    assert _lst(client, folder="sub/deep")["total"] == 1
    paths = {f["path"] for f in client.get("/api/folders").get_json()["folders"]}
    assert any("sub" in p for p in paths)
    assert client.post("/api/move", json={"filename": new, "new_folder": "../out"}).get_json()["success"] is False
    assert client.post("/api/delete", json={"filename": new}).get_json()["success"]
    assert not os.path.exists(os.path.join("media", new))
    assert _lst(client, q="keepme")["total"] == 0
    assert client.post("/api/delete", json={"filename": "../../etc"}).get_json()["success"]  # rejected but 200


def test_folder_tree_and_recursive_scope(client, upload):
    a = upload("ft_a.png", seed=31, folder="ftree")
    b = upload("ft_b.png", seed=32, folder="ftree/2026")
    c = upload("ft_c.png", seed=33, folder="ftree/2026/trip")
    flat = client.get("/api/folders").get_json()
    assert flat["success"] and "tree" not in flat                       # flat form unchanged
    j = client.get("/api/folders", query_string={"tree": 1}).get_json()
    assert j["success"] and j["folders"]
    root = j["tree"]
    assert root["path"] == "" and root["total"] >= 3
    node = next(n for n in root["children"] if n["name"] == "ftree")
    assert (node["path"], node["count"], node["total"]) == ("ftree", 1, 3)
    y = next(n for n in node["children"] if n["name"] == "2026")
    assert (y["path"], y["count"], y["total"]) == ("ftree/2026", 1, 2)
    t = y["children"][0]
    assert (t["name"], t["path"], t["count"], t["total"], t["children"]) == ("trip", "ftree/2026/trip", 1, 1, [])
    # direct children only by default; recursive=1 adds every subfolder
    assert {f["filename"] for f in _lst(client, folder="ftree")["files"]} == {a}
    assert {f["filename"] for f in _lst(client, folder="ftree", recursive=1)["files"]} == {a, b, c}
    assert {f["filename"] for f in _lst(client, folder="ftree/2026", recursive=1)["files"]} == {b, c}
    j = client.get("/api/list_all", query_string={"folder": "ftree", "recursive": 1}).get_json()
    assert set(j["filenames"]) == {a, b, c}


def test_serve_file_thumb_crop(client, upload):
    fn = upload("srv.png", seed=11)
    r = client.get(f"/api/thumb/{fn}")
    assert r.status_code == 200 and r.content_type.startswith("image/")
    r = client.get(f"/api/file/{fn}")
    assert r.status_code == 200 and r.content_type.startswith("image/")
    assert client.get("/api/file/../manager.py").status_code in (400, 403, 404)
    assert client.get("/api/thumb/missing.jxl").status_code in (404, 500)
    assert client.get(f"/api/is_animated/{fn}").get_json().get("animated") is False


def test_reconcile_purges_orphan_rows(client, upload, app):
    fn = upload("orph.png", seed=12)
    os.remove(os.path.join("media", fn))
    assert app._get_file_row(fn) is not None
    j = client.post("/api/reconcile", json={}).get_json()
    assert j["success"] and j["purged"] >= 1 and app._get_file_row(fn) is None


def test_settings_and_models(client):
    assert client.get("/api/models").status_code == 200
    assert client.post("/api/update_settings", json={}).status_code == 200
    assert client.get("/api/audit_log").status_code == 200
    assert client.get("/api/workers").status_code == 200


def test_bulk_query_and_dims(client, upload):
    a = upload("bulk_a.png", seed=21, folder="bulkq")
    b = upload("bulk_b.png", seed=22, folder="bulkq")
    _write(client, a, "cat dog")
    _write(client, b, "dog")
    # min/max = shorter/longer side (fixtures are 48x32); colon optional
    assert _lst(client, q="min<40", folder="bulkq")["total"] == 2
    assert _lst(client, q="min:<30", folder="bulkq")["total"] == 0
    assert _lst(client, q="max>=48", folder="bulkq")["total"] == 2
    # list_all is the unpaged id set for the same query
    j = client.get("/api/list_all", query_string={"q": "dog", "folder": "bulkq"}).get_json()
    assert j["success"] and set(j["filenames"]) == {a, b}
    j = client.get("/api/list_all", query_string={"q": "cat", "folder": "bulkq"}).get_json()
    assert j["success"] and set(j["filenames"]) == {a}
    assert client.get("/api/list_all", query_string={"q": "sem:x"}).get_json()["success"] is False

def test_next_page_reuses_the_module_results_of_the_first(app, client, monkeypatch):
    """Paging doesn't ask every search provider (music, books) for its whole result set
    again: page 0 asks, the next pages of that search reuse it; a library change or a
    new first page asks again."""
    calls = []

    def prov(text, folder, structured=None):
        calls.append(text)
        return [{"kind": "audio", "filename": f"zz_prov/{i:04d}.mp3", "rel_path": f"zz_prov/{i:04d}.mp3",
                 "width": 1, "height": 1} for i in range(450)]
    host = app.module_host
    monkeypatch.setattr(host, "search_providers", [prov])
    monkeypatch.setattr(host, "search_provider_features", {})
    app._provider_results_stale()
    q = "?q=&folder=zz_prov_none"
    a = client.get("/api/list" + q + "&page=0").get_json()
    b = client.get("/api/list" + q + "&page=1").get_json()
    assert len(calls) == 1, calls                     # page 1 reused page 0's results
    names = [f["filename"] for f in a["files"] + b["files"]]
    assert len(names) == len(set(names)) and a["total"] == b["total"] >= 450
    client.get("/api/list" + q + "&page=0")
    assert len(calls) == 2                            # a first page always asks
    client.get("/api/list" + q + "&page=1")
    host.emit("file.deleted", rel_path="zz_prov/0000.mp3")
    client.get("/api/list" + q + "&page=2")
    assert len(calls) == 3                            # a library change drops the cache
