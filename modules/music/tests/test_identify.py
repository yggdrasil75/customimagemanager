"""! @file
@brief The music identify pipeline and the Track / Album / Artist editors: path parsing,
which tags a match may correct, the ids in each tag format, the Plex target name; a song
with wrong tags in a wrong folder identified (AcoustID, MusicBrainz and the Cover Art
Archive stubbed: no network), corrected, renamed and given a cover; locked fields kept;
the editors' save routes retagging every track and marking the edits as locked."""
import os
import shutil
import wave

import pytest

from modules.music import music_identify as mid
from modules.music_metadata import audio_tags as at

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32


# -- pure helpers -------------------------------------------------------------------
def test_parse_path():
    assert mid.parse_path("Band/Album/03 - Song.flac") == \
        {"artist": "Band", "album": "Album", "title": "Song", "track": 3, "disc": None}
    assert mid.parse_path("Band/Album/2-05 Song.flac")["disc"] == 2
    assert mid.parse_path("Other - Song.mp3") == \
        {"artist": "Other", "album": "", "title": "Song", "track": None, "disc": None}
    assert mid.parse_path("Band/Song.mp3")["artist"] == "Band"


def test_plan_corrections():
    tags = {"title": "Twilight of the Dark Matter", "artist": "band", "album": "", "track": "3/12",
            "year": "", "genre": "Mine"}
    found = {"title": "Dark Matter", "artist": "Band", "album": "Night Sky", "track": 3,
             "year": "2001-05", "genre": "rock", "composer": "Cee"}
    # confident: the wrong title is replaced; case-only and "3/12" vs 3 differences are not
    p = mid.plan_corrections(tags, found, 0.95, 0.85)
    assert p == {"title": "Dark Matter", "album": "Night Sky", "year": "2001", "composer": "Cee"}
    # not confident, or fill mode: blanks only
    assert "title" not in mid.plan_corrections(tags, found, 0.5, 0.85)
    assert "title" not in mid.plan_corrections(tags, found, 0.95, 0.85, mode="fill")
    # a locked field is never touched
    assert "album" not in mid.plan_corrections(tags, found, 0.95, 0.85, locked={"album", "title"})


def test_raw_ids_per_format():
    ids = {"musicbrainz_albumid": "rel", "musicbrainz_artistid": ["a1", "a2"], "label": "L", "x": "y"}
    assert mid.raw_id_patch(".flac", ids) == {"MUSICBRAINZ_ALBUMID": "rel", "MUSICBRAINZ_ARTISTID": ["a1", "a2"],
                                              "LABEL": "L"}
    assert mid.raw_id_patch(".mp3", ids)["TXXX:MusicBrainz Album Id"] == "rel"
    assert mid.raw_id_patch(".m4a", ids)["----:com.apple.iTunes:MusicBrainz Album Id"] == "rel"
    assert mid.raw_id_patch(".wma", ids) == {}
    assert mid.read_ids(".flac", {"musicbrainz_albumid": "rel", "label": "L"}) == \
        {"musicbrainz_albumid": "rel", "label": "L"}


def test_target_rel():
    tags = {"albumartist": "AC/DC", "artist": "x", "album": "Back: In Black", "title": "Hells Bells",
            "track": "1", "disc": 1}
    assert mid.target_rel("music", tags, ".flac") == "music/AC_DC/Back_ In Black/01 - Hells Bells.flac"
    assert mid.target_rel("music", dict(tags, disc=2), ".flac", 2).endswith("/2-01 - Hells Bells.flac")
    assert mid.target_rel("music", dict(tags, album=""), ".flac") == ""


# -- the pipeline in the app ----------------------------------------------------------
def _wav(path, **tags):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    w = wave.open(path, "wb")
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(8000)
    w.writeframes(b"\0\0" * 800)
    w.close()
    assert at.write_audio_metadata(path, tags)
    return path


@pytest.fixture
def lib(app, host):
    """! @brief Songs in <media>/music, indexed; removed afterwards."""
    if mid.CTX.get("host") is None:
        pytest.skip("music module off")

    def add(rel, **tags):
        ap = _wav(os.path.join(app.MEDIA_DIR, rel), **tags)
        host.emit("file.index", rel_path=rel, abs_path=ap, force=True)
        return rel
    yield add
    db = host.db()
    # every row the core and the modules keep for these files goes, as on a real delete
    gone = {r[0] for t in ("files", "music", "metadata_index")
            for r in db.execute(f"SELECT DISTINCT rel_path FROM {t} WHERE rel_path LIKE 'music/%'")}
    for rel_ in gone:
        host.emit("file.deleted", rel_path=rel_)
    db.execute("DELETE FROM music WHERE rel_path LIKE 'music/%'")
    db.commit()
    shutil.rmtree(os.path.join(app.MEDIA_DIR, "music"), ignore_errors=True)


class _AcoustID:
    def __init__(self, match):
        self.match = match

    def status(self):
        return {"ok": True}

    def identify(self, path):
        return [self.match]

    def pick_release(self, m, album="", year=""):
        return m["releases"][0]

    def match_fields(self, m, rel):
        return {"title": m["title"], "artist": m["artist"], "album": rel["title"], "track": rel["track"],
                "year": rel["year"], "musicbrainz_recordingid": m["recording_id"],
                "musicbrainz_albumid": rel["id"], "musicbrainz_releasegroupid": "rg",
                "musicbrainz_artistid": ["art"], "acoustid_id": "aid"}


class _MB:
    def fields(self, rid, relid):
        return {"title": "Dark Matter", "artist": "Real Band", "album": "Night Sky", "albumartist": "Real Band",
                "year": "2001", "track": 3, "disc": 1, "genre": "rock", "composer": "Cee", "tags": None,
                "extra": {"recording": {"composers": ["Cee"], "performers": [{"name": "Ann", "role": "vocal"}],
                                        "isrcs": ["ISRC1"]},
                          "release": {"labels": ["Label"], "date": "2001-05-02", "disc_count": 1},
                          "ids": {"musicbrainz_recordingid": rid, "musicbrainz_albumid": relid,
                                  "musicbrainz_albumartistid": ["art"]}}}

    def artist(self, mbid, wiki=False):
        return {"name": "Real Band", "bio": "A real band.", "bio_url": "", "image_url": "https://x/a.jpg"}


class _CAA:
    def front(self, rel, rg=""):
        return JPEG, ".jpg"

    def fetch(self, url):
        return JPEG

    def image_ext(self, blob):
        return ".jpg" if blob[:3] == b"\xff\xd8\xff" else ""


@pytest.fixture
def stubs(host, monkeypatch):
    match = {"title": "Dark Matter", "artist": "Real Band", "recording_id": "rec", "acoustid": "aid",
             "score": 0.96, "artist_ids": ["art"],
             "releases": [{"id": "rel", "title": "Night Sky", "track": 3, "year": "2001"}]}
    fakes = {"acoustid": _AcoustID(match), "musicbrainz_detail": _MB(), "coverart": _CAA()}
    real = host.get_service
    monkeypatch.setattr(host, "get_service", lambda name, *a: fakes[name] if name in fakes else real(name, *a))
    return fakes


def test_pipeline_corrects_tags_renames_and_fetches_art(app, host, lib, stubs):
    rel = lib("music/Wrong Band/Whatever/twilight of the dark matter.wav",
              title="Twilight of the Dark Matter", artist="Wrong Band", album="Whatever")
    items = [{"rel": rel}]
    mid.run(items)
    it = items[0]
    want = "music/Real Band/Night Sky/03 - Dark Matter.wav"
    assert it["rel"] == want, it["log"]
    ap = os.path.join(app.MEDIA_DIR, want)
    tags = at.read_audio_metadata(ap)
    assert (tags["title"], tags["artist"], tags["album"], tags["track"], tags["year"]) == \
        ("Dark Matter", "Real Band", "Night Sky", 3, "2001")
    assert tags["composer"] == "Cee"
    raw = at.read_raw_tags(ap)
    assert raw["TXXX:MusicBrainz Track Id"] == "rec" and raw["TPUB"] == "Label" and raw["TSRC"] == "ISRC1"
    info = mid.file_info(want)
    assert info["source"] == "acoustid" and info["credits"]["composers"] == ["Cee"]
    assert info["release"]["labels"] == ["Label"]
    album_dir = os.path.dirname(ap)
    assert open(os.path.join(album_dir, "cover.jpg"), "rb").read() == JPEG
    artist_dir = os.path.dirname(album_dir)
    assert os.path.exists(os.path.join(artist_dir, "artist.jpg"))
    assert open(os.path.join(artist_dir, "artist.txt"), encoding="utf-8").read().startswith("A real band.")
    row = host.db().execute("SELECT title FROM music WHERE rel_path=?", (want,)).fetchone()
    assert row and row["title"] == "Dark Matter"


def test_locked_fields_and_lock_all_are_kept(app, host, lib, stubs):
    rel = lib("music/Mine/Mine/01 - My Title.wav", title="My Title", artist="Mine", album="Mine", track=1)
    mid.lock(rel, ["title", "filename"])
    items = [{"rel": rel}]
    mid.run(items)
    assert items[0]["rel"] == rel                          # filename locked: not moved
    tags = at.read_audio_metadata(os.path.join(app.MEDIA_DIR, rel))
    assert tags["title"] == "My Title" and tags["artist"] == "Real Band"
    rel2 = lib("music/Mine/Mine/02 - Other.wav", title="Other", artist="Mine", album="Mine", track=2)
    mid.lock(rel2, lock_all=True)
    items = [{"rel": rel2}]
    mid.run(items)
    assert items[0]["rel"] == rel2
    assert at.read_audio_metadata(os.path.join(app.MEDIA_DIR, rel2))["artist"] == "Mine"


def test_identify_route_inline(client, lib, stubs):
    rel = lib("music/A/B/x.wav", title="x", artist="A", album="B")
    r = client.post("/api/music/identify", json={"rel_paths": [rel]})
    j = r.get_json()
    assert r.status_code == 200 and j["success"], j
    assert j["items"][0]["rel_path"] == "music/Real Band/Night Sky/03 - Dark Matter.wav"
    assert client.post("/api/music/identify", json={}).status_code == 400
    assert client.get("/api/music/identify/status").get_json()["view"]["rows"]


# -- the editors --------------------------------------------------------------------
def test_meta_save_locks_the_edited_fields(client, lib):
    rel = lib("music/A/B/01 - x.wav", title="x", artist="A", album="B")
    r = client.post("/api/music/meta", json={"rel_path": rel, "title": "Fixed", "artist": "A"})
    assert r.get_json()["success"]
    locked, _ = mid.locked_fields(rel)
    assert "title" in locked and "artist" not in locked


def test_track_editor_saves_ids_and_lock_all(app, client, lib):
    rel = lib("music/A/B/01 - x.wav", title="x", artist="A", album="B")
    r = client.post("/api/music/editor/track/save",
                    json={"rel_path": rel, "raw": {"label": "Lbl", "musicbrainz_artistid": "a1, a2"},
                          "lock_all": True})
    j = r.get_json()
    assert j["success"] and j["lock_all"] and "label" in j["locked"], j
    raw = at.read_raw_tags(os.path.join(app.MEDIA_DIR, rel))
    assert raw["TPUB"] == "Lbl" and raw["TXXX:MusicBrainz Artist Id"] == ["a1", "a2"]
    g = client.get("/api/music/editor/track?rel_path=" + rel).get_json()
    assert g["raw"]["label"] == "Lbl" and g["lock_all"]
    assert client.post("/api/music/editor/track/save", json={"rel_path": "music/nope.wav"}).status_code == 404


def test_album_editor_retags_every_track_and_renames_the_folder(app, client, host, lib):
    a = lib("music/Band/Old Album/01 - One.wav", title="One", artist="Band", albumartist="Band", album="Old Album")
    b = lib("music/Band/Old Album/02 - Two.wav", title="Two", artist="Band", albumartist="Band", album="Old Album")
    with open(os.path.join(app.MEDIA_DIR, "music/Band/Old Album/folder.jpg"), "wb") as fh:
        fh.write(JPEG)
    g = client.get("/api/music/editor/album?album=Old+Album&artist=Band").get_json()
    assert g["success"] and g["track_count"] == 2 and g["folder"] == "music/Band/Old Album" and g["folder_is_album"]
    r = client.post("/api/music/editor/album/save", json={
        "album": "Old Album", "artist": "Band", "rename_folder": True, "description": "Liner notes",
        "fields": {"album": "New Album", "year": "1999", "genre": "Rock", "label": "Lbl"}})
    j = r.get_json()
    assert j["success"] and j["written"] == 2 and j["moved"] >= 3, j
    for old in (a, b):
        new = old.replace("Old Album", "New Album")
        ap = os.path.join(app.MEDIA_DIR, new)
        t = at.read_audio_metadata(ap)
        assert (t["album"], t["year"], t["genre"]) == ("New Album", "1999", "Rock")
        assert at.read_raw_tags(ap)["TPUB"] == "Lbl"
        locked, _ = mid.locked_fields(new)
        assert {"album", "year", "genre", "label"} <= locked
    assert not os.path.exists(os.path.join(app.MEDIA_DIR, "music/Band/Old Album"))
    folder = os.path.join(app.MEDIA_DIR, "music/Band/New Album")
    assert os.path.exists(os.path.join(folder, "folder.jpg"))
    assert open(os.path.join(folder, "album.txt"), encoding="utf-8").read().strip() == "Liner notes"
    # the cover: an image of the folder picked as cover.jpg
    r = client.post("/api/music/editor/album/cover", json={"album": "New Album", "artist": "Band",
                                                           "pick": "music/Band/New Album/folder.jpg"})
    assert r.get_json()["success"] and os.path.exists(os.path.join(folder, "cover.jpg"))


def test_artist_editor_renames_the_artist_everywhere(app, client, lib):
    a = lib("music/Bnad/Album/01 - One.wav", title="One", artist="Bnad", albumartist="Bnad", album="Album")
    lib("music/Bnad/Album/02 - Two.wav", title="Two", artist="Bnad", album="Album", albumartist="Bnad")
    r = client.post("/api/music/editor/artist/save", json={
        "name": "Bnad", "rename_folder": True, "description": "Who they are.",
        "fields": {"name": "Band", "sort_name": "Band, The", "musicbrainz_artistid": "a1"}})
    j = r.get_json()
    assert j["success"] and j["written"] == 2 and j["name"] == "Band", j
    new = a.replace("Bnad", "Band")
    ap = os.path.join(app.MEDIA_DIR, new)
    t = at.read_audio_metadata(ap)
    assert t["artist"] == "Band" and t["albumartist"] == "Band"
    raw = at.read_raw_tags(ap)
    assert raw["TSO2"] == "Band, The" and raw["TXXX:MusicBrainz Album Artist Id"] == "a1"
    assert "albumartist" in mid.locked_fields(new)[0]
    assert open(os.path.join(app.MEDIA_DIR, "music/Band/artist.txt"), encoding="utf-8").read().strip() == \
        "Who they are."
    g = client.get("/api/music/editor/artist?name=Band").get_json()
    assert g["success"] and g["fields"]["sort_name"] == "Band, The" and g["description"] == "Who they are."


def test_a_description_alone_leaves_the_tracks_as_they_are(app, client, lib):
    a = lib("music/Band/Album/01 - One.wav", title="One", artist="Band", albumartist="Band", album="Album")
    for kind, who, name in (("album", {"album": "Album", "artist": "Band"}, "Band/Album/album.txt"),
                            ("artist", {"name": "Band"}, "Band/artist.txt")):
        r = client.post(f"/api/music/editor/{kind}/save", json={**who, "description": "About " + kind}).get_json()
        assert r["success"] and r["written"] == 0
        with open(os.path.join(app.MEDIA_DIR, "music", name), encoding="utf-8") as fh:
            assert fh.read().strip() == "About " + kind
    assert not {"album", "albumartist", "artist"} & set(mid.locked_fields(a)[0])


# -- the embed and cluster steps ---------------------------------------------------------
def test_embed_step_uses_its_model_and_clusters_only_at_a_runs_end(lib, monkeypatch):
    rel = lib("music/Band/Album/01 - Song.wav", title="Song", artist="Band", album="Album", track="1")
    calls = {"embed": [], "cluster": 0}

    def embed_one(r, ap, provider=None, force=True):
        calls["embed"].append((r, provider, force))
        return True

    def recluster():
        calls["cluster"] += 1
        return 4, None
    monkeypatch.setitem(mid.CTX, "embed_one", embed_one)
    monkeypatch.setitem(mid.CTX, "recluster", recluster)
    mid.step_embed([{"rel": rel, "abs": "x", "log": []}], {"backend": "clap"}, {})
    mid.step_embed([{"rel": rel, "abs": "x", "log": []}], {"backend": "picked", "force": True}, {})
    assert calls["embed"] == [(rel, "clap", False), (rel, None, True)]
    items = [{"rel": rel}]
    mid.run(items)                                        # a few chosen songs: clusters stay
    assert calls["cluster"] == 0 and items[0].get("embedded")
    items = [{"rel": rel}]
    mid.run(items, env={"final": True})                   # a library run's end
    assert calls["cluster"] == 1 and "clusters: 4" in items[0]["log"]
    assert mid.embed_provider("picked") is None and mid.embed_provider("") is None
    assert mid.provider_choices()[0]["value"] == "picked"
