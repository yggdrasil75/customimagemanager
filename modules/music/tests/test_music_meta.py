"""! @file
@brief A song answers to the same metadata fields as every other media kind, stored in
the song file itself: the description is its comment (ID3 COMM, Vorbis COMMENT, MP4,
ASF). Its tags are the tagging module's: the track editor saves them through the
`tagging` feature (nothing while it is off), the index keeps no copy, and the radio's
seasons see them through tagging's file enricher. The index is a cache: rebuilt from
scratch, it gets everything back from the file. The format round trips are
music_metadata's tests (test_audio_tags.py)."""
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from modules.music_metadata import audio_tags as at

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _tone(path, ext):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    extra = {"opus": ["-c:a", "libopus"], "aac": ["-c:a", "aac", "-f", "adts"]}.get(ext, [])
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=1"] + extra + [path], check=True)


@pytest.fixture
def song(app, host):
    rel = "music/Meta Artist/Meta Album/meta_song.mp3"
    ap = os.path.join(app.MEDIA_DIR, rel)
    _tone(ap, "mp3")
    lyrics = os.path.splitext(ap)[0] + ".txt"
    with open(lyrics, "w") as f:
        f.write("la la la\n")
    app._index_file(rel, force=True)
    yield rel, ap
    host.emit("file.deleted", rel_path=rel)
    db = app.module_host.db()
    db.execute("DELETE FROM files WHERE rel_path=?", (rel,))
    db.commit()
    shutil.rmtree(os.path.join(app.MEDIA_DIR, "music"), ignore_errors=True)


def _tags(host, rel):
    """! @brief {tag: confirmed} of a file, from the tagging service."""
    return {t["tag"]: t["confirmed"] for t in host.get_service("tagging").get(rel)}


@pytest.fixture
def tagging(host):
    if host.get_service("tagging") is None:
        pytest.skip("tagging module off")
    return host.get_service("tagging")


def test_song_description_is_the_comment(app, client, host, song):
    rel, ap = song
    r = client.post("/api/music/meta", json={"rel_path": rel, "description": "Late set"}).get_json()
    assert r["success"] and r["file_written"], r
    assert at.read_audio_metadata(ap)["comment"] == "Late set", "description is the file's comment"
    assert os.path.exists(os.path.splitext(ap)[0] + ".txt"), "lyrics beside the song are kept"
    db = app.module_host.db()
    assert db.execute("SELECT comment FROM music WHERE rel_path=?", (rel,)).fetchone()["comment"] == "Late set"
    # the index is a cache: rebuilt from scratch, the comment comes back from the file
    db.execute("DELETE FROM music WHERE rel_path=?", (rel,))
    db.commit()
    host.get_service("music")["upsert"](rel, ap, force=True)
    assert db.execute("SELECT comment FROM music WHERE rel_path=?", (rel,)).fetchone()["comment"] == "Late set"


def test_editor_tags_go_through_tagging(app, client, host, song, tagging):
    rel, ap = song
    r = client.post("/api/music/meta", json={"rel_path": rel, "tags": ["chill", "genre:Trip Hop"],
                                             "title": "Meta Song"}).get_json()
    assert r["success"] and "tags_error" not in r, r
    assert _tags(host, rel) == {"general:chill": True, "genre:Trip Hop": True}
    assert at.read_audio_metadata(ap)["title"] == "Meta Song"
    db = app.module_host.db()
    assert db.execute("SELECT tags FROM music WHERE rel_path=?", (rel,)).fetchone()["tags"] in (None, "[]"), \
        "the index keeps no copy of the tags"

    # a suggestion the editor still lists stays a suggestion; one it drops is removed
    tagging.add(rel, ["maybe", "nope"], confirmed=False)
    r = client.post("/api/music/meta", json={"rel_path": rel, "tags": "chill, maybe, night"}).get_json()
    assert r["success"], r
    assert _tags(host, rel) == {"general:chill": True, "general:maybe": False, "general:night": True}

    # cleared tags stay cleared, a re-index brings nothing back
    assert client.post("/api/music/meta", json={"rel_path": rel, "tags": []}).get_json()["success"]
    host.get_service("music")["upsert"](rel, ap, force=True)
    assert _tags(host, rel) == {}


def test_editor_tags_are_skipped_while_tagging_is_off(client, host, song, monkeypatch):
    rel, ap = song
    real = host.feature_api
    monkeypatch.setattr(host, "feature_api", lambda key: None if key == "tagging" else real(key))
    r = client.post("/api/music/meta", json={"rel_path": rel, "tags": ["chill"], "title": "Off"}).get_json()
    assert r["success"] and "tags_error" not in r, r
    assert at.read_audio_metadata(ap)["title"] == "Off"
    assert at.read_audio_metadata(ap)["keywords"] == [], "no fallback write of tags"


def test_keyword_writes_only_move_the_index_stamp(app, host, song, monkeypatch):
    """music_metadata's keyword contract writes the file's keyword slot; the music index
    hears it (on_written) and only takes the file's new stamp, so no re-index follows."""
    rel, ap = song
    calls = []
    monkeypatch.setattr(host.get_service("metadata"), "keywords", SimpleNamespace(
        read_sidecar=lambda r: {}, write_sidecar=lambda r, **kw: calls.append(kw) or
        {"success": True, "changed": []}), raising=False)
    kw = host.get_service("music_metadata").keywords
    assert kw.applies(rel)
    res = kw.write(rel, keywords=["chill", "night"])
    assert res["success"], res
    assert at.read_audio_metadata(ap)["keywords"] == ["chill", "night"]
    db = app.module_host.db()
    row = db.execute("SELECT mtime FROM music WHERE rel_path=?", (rel,)).fetchone()
    assert abs(row["mtime"] - os.path.getmtime(ap)) < 1e-6
    assert host.get_service("music")["upsert"](rel, ap) is False, "nothing to re-index"
    assert calls and calls[-1]["keywords"] == ["chill", "night"]


def test_radio_seasons_match_the_tagging_tags(client, host, song, tagging):
    rel, _ap = song
    keep = host.config["music_radio_seasons"]
    try:
        host.config["music_radio_seasons"] = keep + [
            {"id": "rainy", "name": "Rainy", "terms": "drizzle", "start": "01-01", "end": "12-31"}]
        count = lambda: {x["id"]: x for x in client.get(  # noqa: E731
            "/api/music/radio/seasons").get_json()["seasons"]}["rainy"]["songs"]
        assert count() == 0
        tagging.add(rel, ["mood|drizzle"])
        assert count() == 1, "a tag's words count like the title's"
    finally:
        host.config["music_radio_seasons"] = keep
