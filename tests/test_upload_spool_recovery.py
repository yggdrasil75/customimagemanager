"""! @file
@brief A file the janitor re-ingested from the spool after its queue job was lost sits in
the library root under the spool's name ("up-<random>-<name>") with no sidecar
metadata. A later upload of the same bytes with a real name and folder moves it there
and gives it that upload's metadata."""
import io, json, os
from cimtest import png_bytes


def _read(client, fn):
    r = client.post("/api/metadata", json={"filename": fn, "action": "read"})
    assert r.status_code == 200 and r.get_json()["success"], r.get_data(as_text=True)
    return r.get_json()["metadata"]


def _post(client, name, seed, folder="", metadata=None):
    r = client.post("/api/upload", data={
        "file": (io.BytesIO(png_bytes(seed=seed)), name), "mode": "sync", "folder": folder,
        "metadata": json.dumps(metadata or {})}, content_type="multipart/form-data")
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def test_spool_name_pattern(app):
    m = app
    assert m._is_spool_named("up-08u3pthv-ac6294cc-66bd-4171-be55-1b25f340139d.jxl")
    assert m._is_spool_named("up-ftp-k2_9x0aa-IMG_0001.jxl")
    assert m._is_spool_named("up-a_b9x0a-photo.jxl")          # "__" folded by the cleanup
    assert not m._is_spool_named("upload-photo.jxl")
    assert not m._is_spool_named("up-photo.jxl")
    assert m._is_lost_upload("up-08u3pthv-photo.jxl")
    assert not m._is_lost_upload("trip/up-08u3pthv-photo.jxl")  # a user put it there


def test_reupload_moves_lost_spool_file_and_restores_metadata(app, client, upload):
    seed = 9071
    # what the janitor does with an orphaned spool file: its own name, root, no metadata
    assert app._janitor_reingest_one(png_bytes(seed=seed), "up-08u3pthv-beach.png") == "done"
    lost = "up-08u3pthv-beach.jxl"
    assert os.path.exists(os.path.join("media", lost))

    j = _post(client, "beach.png", seed, folder="trips/2026",
              metadata={"description": "Sunset at the beach"})
    try:
        assert j["duplicate"] is True
        assert j["existing_file"] == j["filename"] == "trips/2026/beach.jxl"
        assert j["moved_from"] == lost
        assert not os.path.exists(os.path.join("media", lost))
        assert not os.path.exists(os.path.join("media", "up-08u3pthv-beach.xmp"))
        assert os.path.exists(os.path.join("media", "trips/2026/beach.jxl"))
        assert "Sunset at the beach" in (_read(client, "trips/2026/beach.jxl").get("description") or "")
        row = app._get_file_row("trips/2026/beach.jxl")
        assert row is not None and app._get_file_row(lost) is None

        # a second re-upload finds it by name now: nothing moves again
        j2 = _post(client, "beach.png", seed, folder="trips/2026")
        assert j2["duplicate"] is True and j2["existing_file"] == "trips/2026/beach.jxl"
        assert "moved_from" not in j2
    finally:
        upload.made.append("trips/2026/beach.jxl")
        upload.made.append(lost)


def test_reupload_takes_free_name_when_target_is_taken(app, client, upload):
    # a stray sidecar holds the name: the moved file must not adopt it
    os.makedirs(os.path.join("media", "trips/dock"), exist_ok=True)
    stray = os.path.join("media", "trips/dock/dock.xmp")
    with open(stray, "w") as fh:
        fh.write("<x:xmpmeta xmlns:x='adobe:ns:meta/'/>")
    assert app._janitor_reingest_one(png_bytes(seed=9073), "up-q1w2e3r4-dock.png") == "done"
    j = _post(client, "dock.png", 9073, folder="trips/dock")
    try:
        assert j["duplicate"] is True and j["moved_from"] == "up-q1w2e3r4-dock.jxl"
        assert j["existing_file"] == "trips/dock/dock_1.jxl"
        assert os.path.exists(stray)
    finally:
        upload.made.append(j["existing_file"])
        os.remove(stray)


def test_ordinary_duplicate_is_not_moved(app, client, upload):
    first = upload("keep.png", seed=9074, folder="albums/a")
    j = _post(client, "other.png", 9074, folder="albums/b")
    assert j["duplicate"] is True and j["existing_file"] == first
    assert "moved_from" not in j
    assert not os.path.exists(os.path.join("media", "albums/b/other.jxl"))