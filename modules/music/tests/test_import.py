"""! @file
@brief The music import pipeline: missing tags from the metadata sources, lyrics (LRCLIB,
stubbed here) saved as .lrc and read back for the player, organizing a song uploaded
at the root into music/<artist>/<album>/, the upload's --organize-music hint, and LRC
parsing."""
import os
import shutil

import pytest

from cimtest import fixture as fixture_path
from modules.music import music_import as mi
from modules.music_metadata import audio_tags as at


def test_parse_lrc_synced_plain_offset_and_repeats():
    lines, synced = mi.parse_lrc("[ar:Someone]\n[offset:500]\n[00:01.50]one\n[00:03.00][00:10.00]chorus\n\n")
    assert synced and [(ln["t"], ln["text"]) for ln in lines] == [(1.0, "one"), (2.5, "chorus"), (9.5, "chorus")]
    lines, synced = mi.parse_lrc("just\nwords\n")
    assert not synced and [ln["text"] for ln in lines] == ["just", "words"] and lines[0]["t"] is None


def test_guess_from_name():
    assert mi.guess_from_name("x/03 - Song Name.mp3") == {"title": "Song Name", "artist": ""}
    assert mi.guess_from_name("Band - Song.flac") == {"artist": "Band", "title": "Song"}


def test_lookup_genres_go_to_the_tagging_service(host, monkeypatch):
    """A lookup's tags ({"genre": [...]}) are handed to the tagging service in their
    namespace; nothing happens while tagging is off."""
    reg = host.get_service("metasrc")
    if reg is None or mi.CTX.get("host") is None:
        pytest.skip("metasrc or music module off")
    calls, real = [], host.get_service

    class Fake:
        def add(self, rel, tags, ns=None, confirmed=True):
            calls.append((rel, list(tags), ns, confirmed))
            return {"success": True}
    fake = Fake()
    monkeypatch.setattr(host, "get_service", lambda name, *a: fake if name == "tagging" else real(name, *a))
    mi._hand_tags(reg, "music/a/b/x.mp3", {"genre": ["Rock", "Indie"]})
    assert calls == [("music/a/b/x.mp3", ["Rock", "Indie"], "genre", True)]
    monkeypatch.setattr(host, "get_service", lambda name, *a: None if name == "tagging" else real(name, *a))
    mi._hand_tags(reg, "music/a/b/x.mp3", {"genre": ["Pop"]})
    assert len(calls) == 1


@pytest.fixture
def song(tmp_path):
    """! @brief The fixture song with new tags (so its bytes are its own: no duplicate),
    title and artist kept, album and year cleared."""
    src = fixture_path("song.mp3")
    p = tmp_path / "imported_song.mp3"
    shutil.copy(src, p)
    tags = at.read_audio_metadata(str(p))
    if not (tags["title"] and tags["artist"]):
        pytest.skip("song.mp3 has no title / artist")
    assert at.write_audio_metadata(str(p), {"title": "Import Test Song", "artist": "Import Band",
                                            "album": "", "year": "", "albumartist": ""})
    return str(p)


@pytest.fixture
def fake_sources(app, host, monkeypatch):
    """! @brief A metadata source that knows the song, and LRCLIB answering synced lyrics."""
    reg = host.get_service("metasrc")
    if reg is None:
        pytest.skip("metasrc module off")
    asked = []

    def search(q):
        asked.append(q)
        return [{"id": "x1", "title": "Wrong", "fields": {"title": "Another Song", "artist": "Import Band"}},
                {"id": "x2", "title": "Right", "fields": {"title": "Import Test Song", "artist": "Import Band",
                                                          "album": "The Album", "year": "2001", "track": 4,
                                                          "tags": {"genre": ["Trip Hop"]}}}]
    reg.register({"id": "zz_test_music", "label": "Test", "kind": "music", "priority": 999, "search": search})
    lyr = []
    monkeypatch.setattr(mi, "fetch_lyrics", lambda t, a, al="", d=0.0: lyr.append((t, a)) or
                        {"synced": "[00:01.00]first line\n[00:02.50]second line", "plain": ""})
    yield {"asked": asked, "lyrics": lyr}
    reg._sources.pop("zz_test_music", None)


def test_import_fills_tags_finds_lyrics_and_organizes(client, upload, fake_sources, song):
    rel = upload.file(song, folder="imp_root")
    assert not rel.startswith("music/")
    j = client.post("/api/music/import", json={"rel_paths": [rel], "organize": True}).get_json()
    assert j["success"], j
    item = j["items"][0]
    moved = item["rel_path"]
    upload.made.append(moved)
    # the right candidate (title + artist match), written into the file
    assert fake_sources["asked"] and fake_sources["asked"][0]["title"] == "Import Test Song"
    # music/<artist>/<album>/ (named by the server's filename clean-up: "Import_Band" or "Import Band")
    parts = moved.split("/")
    assert parts[0] == "music" and parts[-1] == os.path.basename(rel), item["log"]
    assert parts[1].replace("_", " ") == "Import Band" and parts[2].replace("_", " ") == "The Album"
    ap = os.path.join("media", moved)
    tags = at.read_audio_metadata(ap)
    assert tags["album"] == "The Album" and tags["year"].startswith("2001")
    # the source's genres went to the tagging module (genre namespace), and moved along
    tg = client.application.module_host.get_service("tagging")
    if tg is not None:
        assert {"tag": "genre:Trip Hop", "confirmed": True} in tg.get(moved)
    # lyrics beside it, moved along, read back for the player
    assert os.path.exists(os.path.splitext(ap)[0] + ".lrc")
    ly = client.get("/api/music/lyrics", query_string={"rel_path": moved}).get_json()
    assert ly["success"] and ly["synced"] and ly["source"] == "lrc"
    assert [(x["t"], x["text"]) for x in ly["lines"]] == [(1.0, "first line"), (2.5, "second line")]
    # a track of the library now
    assert client.get("/api/music/songs", query_string={"q": "Import Test Song"}).get_json()
    # once it has lyrics, nobody asks again unless forced
    n = len(fake_sources["lyrics"])
    f = client.post("/api/music/lyrics/fetch", json={"rel_path": moved}).get_json()
    assert f["result"] == "has lyrics" and len(fake_sources["lyrics"]) == n
    f = client.post("/api/music/lyrics/fetch", json={"rel_path": moved, "force": True}).get_json()
    assert f["result"] == "saved" and len(fake_sources["lyrics"]) == n + 1


def test_upload_hint_queues_the_song(client, upload, monkeypatch, tmp_path, song):
    """upload.py --organize-music sends {"_organize_music": true} in the metadata; the
    music module queues the song with it. Without a hint, root audio is left alone
    unless the server organizes uploads."""
    got = []
    monkeypatch.setattr(mi, "enqueue", lambda rel, organize=None: got.append((rel, organize)))
    rel = upload.file(song, folder="imp_hint", metadata='{"_organize_music": true}')
    assert got == [(rel, True)]
    p2 = tmp_path / "other.mp3"
    shutil.copy(song, p2)
    at.write_audio_metadata(str(p2), {"title": "Other Hint Song"})
    upload.file(str(p2), folder="imp_hint")
    assert len(got) == 1                     # root audio, no hint, server says no
