"""! @file
@brief A song answers to the same metadata fields as every other media kind, and
both live in the song file itself: the description is its comment (ID3 COMM, Vorbis
COMMENT, MP4, ASF) and its tags are keywords (ID3 TKWD, MP4 keyw, Vorbis / ASF KEYWORDS).
The index is a cache: rebuilt from scratch, it gets everything back from the file."""
import json
import os
import shutil
import subprocess

import pytest

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _tone(path, ext):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    extra = {"opus": ["-c:a", "libopus"], "aac": ["-c:a", "aac", "-f", "adts"]}.get(ext, [])
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=1"] + extra + [path], check=True)


@pytest.mark.parametrize("ext", ["mp3", "wav", "aiff", "flac", "ogg", "opus", "m4a", "wma", "aac"])
def test_comment_and_fields_roundtrip_every_container(tmp_path, ext):
    from modules.music import music_lib as ml
    p = str(tmp_path / f"t.{ext}")
    _tone(p, ext)
    assert ml.write_audio_metadata(p, {"title": "Tïtle", "artist": "A", "comment": "A cömment",
                                       "keywords": ["chill", "nïght"]})
    m = ml.read_audio_metadata(p)
    assert (m["title"], m["artist"], m["comment"], m["keywords"]) == \
        ("Tïtle", "A", "A cömment", ["chill", "nïght"])
    assert m["duration"] > 0.5, "the tagged file still reads as audio"
    assert ml.write_audio_metadata(p, {"comment": "", "artist": "", "keywords": []}), \
        "clearing must not abort the write"
    m = ml.read_audio_metadata(p)
    assert (m["title"], m["artist"], m["comment"], m["keywords"]) == ("Tïtle", "", "", [])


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


def test_song_tags_and_description(app, client, host, song):
    from modules.music import music_lib as ml
    rel, ap = song
    r = client.post("/api/music/meta", json={"rel_path": rel, "tags": ["chill", "night"],
                                             "description": "Late set"}).get_json()
    assert r["success"] and r["file_written"], r
    m = ml.read_audio_metadata(ap)
    assert m["comment"] == "Late set", "description is the file's comment"
    assert m["keywords"] == ["chill", "night"], "tags are in the file"
    assert not os.path.exists(os.path.splitext(ap)[0] + ".xmp"), "no sidecar for a song"
    assert os.path.exists(os.path.splitext(ap)[0] + ".txt"), "lyrics beside the song are kept"

    db = app.module_host.db()
    row = db.execute("SELECT tags, comment FROM music WHERE rel_path=?", (rel,)).fetchone()
    assert json.loads(row["tags"]) == ["chill", "night"] and row["comment"] == "Late set"

    # the index is a cache: rebuilt from scratch, the tags come back from the file
    db.execute("DELETE FROM music WHERE rel_path=?", (rel,))
    db.commit()
    host.get_service("music")["upsert"](rel, ap, force=True)
    row = db.execute("SELECT tags, comment FROM music WHERE rel_path=?", (rel,)).fetchone()
    assert json.loads(row["tags"]) == ["chill", "night"] and row["comment"] == "Late set"

    # cleared tags stay cleared
    assert client.post("/api/music/meta", json={"rel_path": rel, "tags": []}).get_json()["success"]
    host.get_service("music")["upsert"](rel, ap, force=True)
    row = db.execute("SELECT tags FROM music WHERE rel_path=?", (rel,)).fetchone()
    assert json.loads(row["tags"]) == []


def test_database_only_tags_move_into_the_file(app, host, song):
    """Tags from when they lived only in the index are written into the file once."""
    from modules.music import music_lib as ml
    rel, ap = song
    db = app.module_host.db()
    db.execute("UPDATE music SET tags=? WHERE rel_path=?", (json.dumps(["old", "tags"]), rel))
    db.commit()
    host.get_service("music")["upsert"](rel, ap, force=True)
    assert ml.read_audio_metadata(ap)["keywords"] == ["old", "tags"]
    row = db.execute("SELECT tags FROM music WHERE rel_path=?", (rel,)).fetchone()
    assert json.loads(row["tags"]) == ["old", "tags"]


def test_keywords_use_the_exiftool_fields(tmp_path):
    """ID3 'TKWD' PodcastKeywords and MP4 'keyw' Keyword, one comma-separated value."""
    import mutagen
    from modules.music import music_lib as ml
    for ext, key in (("mp3", "TKWD"), ("m4a", "keyw"), ("wav", "TKWD")):
        p = str(tmp_path / f"k.{ext}")
        _tone(p, ext)
        assert ml.write_audio_metadata(p, {"keywords": ["chill", "night"]})
        f = mutagen.File(p)
        frame = f.tags[key] if key in f.tags else None
        assert frame is not None, f"{ext}: no {key} in {list(f.tags.keys())}"
        assert list(getattr(frame, "text", frame)) == ["chill, night"]