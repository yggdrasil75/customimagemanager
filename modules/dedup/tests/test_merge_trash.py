"""! @file
@brief A dedup merge sends the merged files to the trash bin with their sidecars, and
never takes the kept file or what it shares with a merged one of the same name."""
import os
import shutil
import wave

import pytest

from cimtest import media_path, png_bytes, post_json


@pytest.fixture
def trash(client, host):
    """! @brief items(rel) -> the bin's entries of a file."""
    if host.get_service("trash") is None:
        pytest.skip("the trash module is off")
    return lambda rel: [i for i in client.get("/api/trash/list").get_json()["items"] if i["rel_path"] == rel]


def test_merged_pictures_are_in_the_trash(client, host, upload, trash):
    a, b = upload(name="mt_a.png", seed=811), upload(name="mt_b.png", seed=812)
    assert host.update_file(b, set={"description": "from b"})["success"]
    j = post_json(client, "/api/dedup_merge", {"target": a, "others": [b, a], "skip_retrain": True})
    assert j["success"], j
    assert os.path.exists(media_path(a)) and not os.path.exists(media_path(b))
    assert host.get_service("metadata").description.read(a) == "from b"
    item = trash(b)[0]
    assert item["restorable"] and any(m.endswith(".xmp") for m in item["members"])
    assert post_json(client, "/api/trash/restore", {"ids": [item["id"]]})["success"]
    assert host.get_service("metadata").description.read(b) == "from b"


def test_a_same_named_target_keeps_its_file_and_sidecar(client, app, host, trash):
    a, b = "mt_same.jxl", "mt_same.png"
    src = media_path(b)
    with open(src, "wb") as f:
        f.write(png_bytes(seed=813))
    shutil.copy(src, media_path("mt_same_src.png"))
    try:
        host.core.index_file(b, force=True)
        shutil.copy(src, media_path(a))
        host.core.index_file(a, force=True)
        assert host.update_file(a, set={"description": "kept"})["success"]
        assert post_json(client, "/api/dedup_merge", {"target": a, "others": [b], "skip_retrain": True})["success"]
        assert os.path.exists(media_path(a)) and not os.path.exists(media_path(b))
        assert host.get_service("metadata").description.read(a) == "kept"
        assert trash(b)[0]["members"] == ["mt_same.png"]
    finally:
        for n in (a, b, "mt_same.xmp", "mt_same_src.png"):
            if os.path.exists(media_path(n)):
                os.remove(media_path(n))
            app._purge_file_everywhere(n)


def test_merged_songs_are_in_the_trash(client, app, trash):
    rels = ["music/MT/x/one.wav", "music/MT/x/two.wav"]
    os.makedirs(media_path("music/MT/x"), exist_ok=True)
    try:
        for i, rel in enumerate(rels):
            with wave.open(media_path(rel), "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(bytes([i]) * 16000)
        assert post_json(client, "/api/dedup_merge", {"target": rels[0], "others": [rels[1]]})["success"]
        assert os.path.exists(media_path(rels[0])) and not os.path.exists(media_path(rels[1]))
        assert trash(rels[1])
    finally:
        shutil.rmtree(media_path("music/MT"), ignore_errors=True)
        for rel in rels:
            app._purge_file_everywhere(rel)
