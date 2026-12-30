"""! @file
@brief Song pictures: made once, when a song is indexed (as books get their covers),
never drawn on request. A song with cover art (embedded, or an image in its folder)
shows that; one without gets a 4:1 waveform written into its own cover slot
(music_generate_covers), so the file keeps it. The gallery picture is kept in
.musiccache, recorded in music_art and sent by /api/music/art; it follows renames and
goes with the file. Audio outside the music sections carries it as song_art in the
gallery list and opens in the player like a track."""
import io
import os
import shutil
import subprocess

import pytest
from PIL import Image

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _mk(app, rel, cover=None, index=True):
    """! @brief A 3 s tone as an mp3 at rel; cover = an RGB colour to embed as its art."""
    ap = os.path.join(app.MEDIA_DIR, rel)
    os.makedirs(os.path.dirname(ap), exist_ok=True)
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3"]
    if cover:
        png = ap + ".cover.png"
        Image.new("RGB", (64, 64), cover).save(png)
        cmd += ["-i", png, "-map", "0:a", "-map", "1:v", "-c:v", "png",
                "-disposition:v", "attached_pic", "-id3v2_version", "3"]
    subprocess.run(cmd + [ap], check=True)
    if cover:
        os.remove(png)
    if index:
        app._index_file(rel, force=True)
    return rel


@pytest.fixture
def songs(app, host):
    made = []
    saved = host.config.get("music_generate_covers", True)
    yield lambda rel, cover=None, index=True: made.append(_mk(app, rel, cover, index)) or rel
    host.set_config("music_generate_covers", saved, save=False)
    db = app.module_host.db()
    for rel in made:
        host.emit("file.deleted", rel_path=rel)
        db.execute("DELETE FROM files WHERE rel_path=?", (rel,))
    db.commit()
    for d in ("loose_songs", "music"):
        shutil.rmtree(os.path.join(app.MEDIA_DIR, d), ignore_errors=True)


def _ml():
    from modules.music_metadata import audio_tags
    return audio_tags


def _art_row(app, rel):
    return app.module_host.db().execute("SELECT * FROM music_art WHERE rel_path=?", (rel,)).fetchone()


def _art(client, rel):
    r = client.get("/api/music/art/" + rel)
    assert r.status_code == 200, f"{rel}: {r.status_code} {r.get_data(as_text=True)[:80]}"
    assert r.mimetype.startswith("image/")
    return Image.open(io.BytesIO(r.data)).convert("RGB")


def _blue(im):
    px = list(im.getdata())
    return sum(1 for p in px if p[2] > 200 and p[2] > p[0] + 60) / len(px)


def test_song_without_art_gets_a_waveform_cover_in_the_file(app, client, songs):
    for rel in (songs("loose_songs/plain.mp3"), songs("music/Art/Alb/plain.mp3")):
        ap = os.path.join(app.MEDIA_DIR, rel)
        assert _ml().generated_cover(ap), "the waveform is now the file's own cover art"
        row = _art_row(app, rel)
        assert row["ours"] == 1 and row["art"] and row["width"] == 4 * row["height"]
        assert row["mtime"] == pytest.approx(os.path.getmtime(ap)), "recorded after the write"
        im = _art(client, rel)
        assert im.size == (row["width"], row["height"]) and _blue(im) > 0.05
        # indexed again: nothing is drawn or written a second time
        before = os.path.getmtime(ap)
        app._index_file(rel, force=False)
        assert os.path.getmtime(ap) == before


def test_song_with_art_keeps_it(app, client, songs):
    for rel in (songs("loose_songs/art.mp3", (220, 20, 20)), songs("music/Art/Alb/art.mp3", (220, 20, 20))):
        ap = os.path.join(app.MEDIA_DIR, rel)
        assert not _ml().generated_cover(ap)
        row = _art_row(app, rel)
        assert row["ours"] == 0 and row["width"] == row["height"]
        im = _art(client, rel)
        r, g, b = im.getpixel((im.width // 2, im.height // 2))
        assert r > 180 and g < 70 and b < 70, "its own red cover, not a waveform"


def test_folder_cover_counts_as_art(app, client, songs):
    d = os.path.join(app.MEDIA_DIR, "music", "Art", "Folder")
    os.makedirs(d, exist_ok=True)
    Image.new("RGB", (80, 80), (20, 200, 20)).save(os.path.join(d, "cover.jpg"))
    rel = songs("music/Art/Folder/song.mp3")
    assert not _ml().generated_cover(os.path.join(app.MEDIA_DIR, rel)), "no waveform written"
    assert _art_row(app, rel)["ours"] == 0
    assert _art(client, rel).getpixel((40, 40))[1] > 150, "the folder's green cover"


def test_setting_off_writes_nothing(app, client, host, songs):
    host.set_config("music_generate_covers", False, save=False)
    rel = songs("loose_songs/off.mp3")
    assert not _ml().generated_cover(os.path.join(app.MEDIA_DIR, rel))
    assert _art_row(app, rel)["art"] == ""
    assert client.get("/api/music/art/" + rel).status_code == 404     # the tile shows a note


def test_backfill_gives_old_songs_a_picture(app, client, host, songs):
    rel = songs("music/Art/Alb/old.mp3", index=False)
    host.get_service("music")["upsert"](rel, os.path.join(app.MEDIA_DIR, rel))  # indexed before pictures
    assert _art_row(app, rel) is None
    host.emit("library.reconcile")
    import time
    for _ in range(100):
        if _art_row(app, rel) is not None:
            break
        time.sleep(0.1)
    assert _art_row(app, rel)["ours"] == 1
    _art(client, rel)


def test_old_song_gets_its_picture_when_viewed(app, client, host, songs):
    rel = songs("loose_songs/viewed.mp3", index=False)
    host.get_service("music")["upsert"](rel, os.path.join(app.MEDIA_DIR, rel))  # indexed before pictures
    assert _art_row(app, rel) is None
    im = _art(client, rel)                              # the tile asks: made now
    row = _art_row(app, rel)
    assert row["ours"] == 1 and im.size == (row["width"], row["height"])


def test_missing_picture_is_made_again_when_viewed(app, client, songs):
    rel = songs("loose_songs/lost.mp3", (220, 20, 20))
    os.remove(os.path.join(app.MEDIA_DIR, ".musiccache", _art_row(app, rel)["art"]))
    im = _art(client, rel)
    assert im.getpixel((im.width // 2, im.height // 2))[0] > 180, "its red cover again"


def test_picture_follows_rename_and_goes_with_the_file(app, client, host, songs):
    rel = songs("loose_songs/a.mp3")
    new = "loose_songs/b.mp3"
    os.rename(os.path.join(app.MEDIA_DIR, rel), os.path.join(app.MEDIA_DIR, new))
    host.emit("file.renamed", old_rel=rel, new_rel=new)
    assert _art_row(app, rel) is None and _art_row(app, new)["art"]
    _art(client, new)
    os.rename(os.path.join(app.MEDIA_DIR, new), os.path.join(app.MEDIA_DIR, rel))   # for cleanup
    name = _art_row(app, new)["art"]
    host.emit("file.deleted", rel_path=new)
    assert _art_row(app, new) is None
    assert not os.path.exists(os.path.join(app.MEDIA_DIR, ".musiccache", name))


def test_thumbnail_settings_rebuild(app, client, host, songs):
    """! @brief Regenerate thumbnails (encoding) redoes the picture at the new size and
    keeps the waveform already in the file."""
    import modules.encoding.song_art as sa
    rel = songs("loose_songs/size.mp3")
    ap = os.path.join(app.MEDIA_DIR, rel)
    w0, before = _art_row(app, rel)["width"], os.path.getmtime(ap)
    assert rel in host.get_service("music")["song_thumbs"]()
    old = sa.thumb_params
    sa.thumb_params = lambda: (128, 80, "jpeg")          # as if Settings > Media changed
    try:
        assert host.get_service("music")["rebuild_thumb"](rel)
    finally:
        sa.thumb_params = old
    row = _art_row(app, rel)
    assert (row["width"], row["height"]) == (128, 32) and w0 != 128
    assert os.path.getmtime(ap) == before


def test_a_track_in_the_gallery_names_its_picture(app, client, songs):
    rel = songs("music/Art/Alb/art #1.mp3", (220, 20, 20))
    files = client.get("/api/list?folder=music/Art/Alb").get_json()["files"]
    item = next(f for f in files if f["filename"] == rel)
    assert item["kind"] == "audio" and item["width"] == item["height"] > 1
    assert client.get(item["thumb_url"]).status_code == 200


def test_loose_song_in_gallery_list_and_player(app, client, songs):
    rel = songs("loose_songs/plain.mp3")
    files = client.get("/api/list?folder=loose_songs").get_json()["files"]
    item = next(f for f in files if f["filename"] == rel)
    assert item["song_art"]["w"] == 4 * item["song_art"]["h"]
    assert item["width"] == 4 * item["height"] and client.get(item["thumb_url"]).status_code == 200
    d = client.get("/api/music/track?rel_path=" + rel).get_json()
    assert d["success"] and d["song"]["rel_path"] == rel
    assert d["song"]["title"] == "plain" and d["song"]["duration"] > 2
    assert client.get("/api/music/stream/" + rel).status_code == 200
    # still not a track of the library
    assert client.get("/api/music/songs?q=loose_songs").get_json().get("songs", []) == []


def test_section_track_listed_with_its_picture(app, client, songs):
    rel = songs("music/Art/Alb/plain.mp3")
    items = client.get("/api/list?folder=music/Art/Alb").get_json()["files"]
    item = next(f for f in items if f.get("rel_path") == rel)
    assert item["kind"] == "audio" and item["art"]["w"] == 4 * item["art"]["h"]

def test_turning_covers_on_gives_existing_songs_a_waveform(app, client, host, songs):
    """Songs indexed while waveform covers were off get one when the setting is turned
    on, and on the next library sync, though the files did not change."""
    host.set_config("music_generate_covers", False, save=False)
    rels = [songs("loose_songs/was_off.mp3"), songs("music/Art/Alb/was_off.mp3")]
    for rel in rels:
        assert _art_row(app, rel)["art"] == ""
    r = client.post("/api/update_settings", json={"music_generate_covers": True}).get_json()
    assert r["success"] and not r.get("errors"), r
    import time
    for _ in range(150):
        if all(_art_row(app, rel)["art"] for rel in rels):
            break
        time.sleep(0.1)
    for rel in rels:
        assert _art_row(app, rel)["ours"] == 1 and _art_row(app, rel)["art"]
        assert _ml().generated_cover(os.path.join(app.MEDIA_DIR, rel))
        _art(client, rel)


def test_editing_audio_outside_the_music_folders_does_not_make_it_a_track(app, client, songs):
    """! A description saved on it (the editor's top) must not list it twice in the gallery."""
    rel = songs("loose_songs/edited.mp3")
    r = client.post("/api/metadata", json={"action": "write", "filename": rel, "description": "mine", "regions": []})
    assert r.get_json()["success"]
    assert app.module_host.db().execute("SELECT 1 FROM music WHERE rel_path=?", (rel,)).fetchone() is None
    files = client.get("/api/list?folder=loose_songs").get_json()["files"]
    assert [f.get("filename") for f in files] == [rel]
    d = client.post("/api/metadata", json={"action": "read", "filename": rel}).get_json()
    assert d["metadata"]["description"] == "mine"