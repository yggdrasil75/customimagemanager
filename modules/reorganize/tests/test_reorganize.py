"""! @file
@brief Reorganize module: template rendering, preview, run (moves with sidecars and
rows), collisions, undo, skip folders, empty-folder removal."""
import os
from datetime import datetime, timezone

import pytest

from modules.reorganize import template as tpl

COLS = ("d_actual", "d_original", "d_capture", "d_digitized", "d_modified")
FOLDER = "reorg_src"


def _set_date(host, fn, iso, col="d_original"):
    db = host.db()
    db.execute("UPDATE files SET " + ", ".join(f"{c}=NULL, {c}_epoch=NULL" for c in COLS)
               + " WHERE rel_path=?", (fn,))
    if iso:
        ep = datetime.fromisoformat(iso).replace(tzinfo=timezone.utc).timestamp()
        db.execute(f"UPDATE files SET {col}=?, {col}_epoch=? WHERE rel_path=?", (iso[:10], ep, fn))
    db.commit()


@pytest.fixture
def templates(host):
    """! @brief Set the image template for a test and restore the previous one after."""
    saved = {k: host.config.get(k) for k in ("reorganize_template_image", "reorganize_skip_folders",
                                             "reorganize_date_fallback_mtime", "reorganize_keep_owner_tree")}

    def _set(**kw):
        for k, v in kw.items():
            host.set_config("reorganize_" + k, v, save=False)
    yield _set
    for k, v in saved.items():
        host.set_config(k, v, save=False)


def _post(client, url, body):
    r = client.post(url, json=body)
    j = r.get_json()
    assert r.status_code == 200, (r.status_code, j)
    assert j["success"], j
    return j


def _media(*parts):
    return os.path.join("media", *parts)


def _cleanup(client, names):
    for n in names:
        client.post("/api/delete", json={"filename": n})


# -- template unit tests -----------------------------------------------------------
CTX = {"kind": "image", "year": "2021", "month": "03", "day": "04", "date": "2021-03-04",
       "folder": "a/b", "top": "a", "owner": "", "album": "Trip", "albums": "Trip, Zoo",
       "person": "Ann", "tag": "cat", "tag_prefix": lambda p: "Bob" if p == "artist:" else "",
       "make": "Canon", "model": "EOS R5", "camera": "Canon EOS R5", "rating": "4",
       "artist": "", "title": "", "genre": "", "series": "", "name": "pic", "ext": ".jpg",
       "sha8": "deadbeef"}


def test_render_tokens_keep_name():
    assert tpl.render("{year}/{year}-{month}/{album}", CTX) == "2021/2021-03/Trip/pic.jpg"
    assert tpl.render("{camera}/{person}", CTX) == "Canon EOS R5/Ann/pic.jpg"
    assert tpl.render("{tag:artist:}/{sha8}", CTX) == "Bob/deadbeef/pic.jpg"


def test_render_name_ext_filters_and_defaults():
    assert tpl.render("{kind|upper}/{name}_{sha8}{ext}", CTX) == "IMAGE/pic_deadbeef.jpg"
    assert tpl.render("x/{album|slug}-{name}", CTX) == "x/trip-pic.jpg"      # ext appended
    ctx = dict(CTX, year="", month="", album="")
    assert tpl.render("{year|default:Undated}/{year}-{month}", ctx) == "Undated/pic.jpg"
    assert tpl.render("{unknown}/{album}/keep", ctx) == "keep/pic.jpg"
    assert tpl.render("{month|pad2}", dict(CTX, month="3")) == "03/pic.jpg"


def test_render_sanitises_and_confines():
    def clean(s):
        return s.replace("?", "_")
    assert tpl.render("/../{album}?x/..", dict(CTX, album="a/b"), clean) == "a-b_x/pic.jpg"
    assert tpl.render("", CTX) == "pic.jpg"
    assert not tpl.render("{year}", CTX).startswith("/")


def test_force_owner_tree():
    assert tpl.force_owner_tree("2021/a.jpg", "users/ann/x/a.jpg") == "users/ann/2021/a.jpg"
    assert tpl.force_owner_tree("users/ann/2021/a.jpg", "users/ann/x/a.jpg") == "users/ann/2021/a.jpg"
    assert tpl.force_owner_tree("2021/a.jpg", "public/a.jpg") == "2021/a.jpg"
    assert tpl.with_suffix("a/b.jpg", 2) == "a/b (2).jpg"


# -- preview / run on real files --------------------------------------------------------
def test_preview_uses_dates_and_reports_in_place(client, host, upload, templates):
    templates(template_image="{year|default:Undated}/{year}-{month}", skip_folders="imports",
              date_fallback_mtime=True)
    a = upload("ra.png", seed=31, folder=FOLDER)
    b = upload("rb.png", seed=32, folder=FOLDER)
    _set_date(host, a, "2021-03-04T10:00:00")
    _set_date(host, b, None)
    j = _post(client, "/api/reorganize/preview", {"filenames": [a, b]})
    by = {i["from"]: i for i in j["items"]}
    assert by[a]["to"] == "2021/2021-03/ra.jxl" and by[a]["changed"]
    assert by[b]["changed"] and by[b]["to"].startswith("20")          # mtime fallback
    templates(date_fallback_mtime=False)
    j = _post(client, "/api/reorganize/preview", {"filenames": [b]})
    assert j["items"][0]["to"] == "Undated/rb.jxl"
    # a file already at its target is reported, not moved
    templates(template_image=FOLDER)
    j = _post(client, "/api/reorganize/preview", {"folder": FOLDER})
    assert all(not i["changed"] and i["reason"] == "already in place" for i in j["items"])


def test_preview_tag_tokens_come_from_tagging(client, host, upload, templates):
    """! @brief {tag} is the first confirmed tag (a general one without its namespace),
    {tag:artist:} the rest of the artist tag; suggestions are ignored."""
    tg = host.get_service("tagging")
    if tg is None:
        pytest.skip("tagging module not loaded")
    templates(template_image="{tag:artist:|default:NoArtist}/{tag|default:NoTag}")
    fn = upload("rt.png", seed=34, folder=FOLDER)
    try:
        assert tg.add(fn, ["maybe"], confirmed=False)["success"]
        j = _post(client, "/api/reorganize/preview", {"filenames": [fn]})
        assert j["items"][0]["to"] == "NoArtist/NoTag/rt.jxl"
        assert tg.set(fn, ["cat", "artist:Bob"])["success"]
        j = _post(client, "/api/reorganize/preview", {"filenames": [fn]})
        assert j["items"][0]["to"] == "Bob/cat/rt.jxl"
    finally:
        _cleanup(client, [fn])


def test_run_moves_file_with_sidecar_and_rows(client, host, upload, templates):
    templates(template_image="{year}/{album|default:NoAlbum}", date_fallback_mtime=True)
    fn = upload("rc.png", seed=33, folder=FOLDER)
    tg = host.get_service("tagging")
    if tg is not None:
        assert tg.set(fn, ["keeptag"])["success"]
    _set_date(host, fn, "2020-05-06T10:00:00")
    client.post("/api/albums/create", json={"name": "ReorgAlbum"})
    assert _post(client, "/api/albums/add", {"album": "ReorgAlbum", "files": [fn]})["added"] == 1
    j = _post(client, "/api/reorganize/run", {"filenames": [fn], "dry_run": True, "sync": True})
    assert j["dry_run"] and os.path.exists(_media(fn))                   # a dry run moves nothing
    j = _post(client, "/api/reorganize/run", {"filenames": [fn], "dry_run": False, "sync": True})
    st = j["status"]
    assert st["moved"] == 1 and not st["errors"], st
    new = [r[0] for r in host.db().execute(
        "SELECT rel_to FROM reorganize_log WHERE rel_from=?", (fn,))][0]
    try:
        assert new == "2020/ReorgAlbum/rc.jxl"
        assert os.path.exists(_media(new)) and not os.path.exists(_media(fn))
        assert os.path.exists(_media(os.path.splitext(new)[0] + ".xmp"))
        assert not os.path.exists(_media(FOLDER))                           # emptied folder removed
        lst = client.get("/api/list", query_string={"folder": os.path.dirname(new)}).get_json()
        assert any(f["filename"] == new for f in lst["files"])
        if tg is not None:
            assert [t["tag"] for t in tg.get(new)] == ["general:keeptag"]
        members = [r[0] for r in host.db().execute(
            "SELECT rel_path FROM album_members WHERE album='ReorgAlbum'")]
        assert members == [new]                                             # album membership followed
        assert host.db().execute("SELECT 1 FROM files WHERE rel_path=?", (fn,)).fetchone() is None
        s = client.get("/api/reorganize/status").get_json()
        assert s["success"] and not s["running"] and s["last_run"]["moved"] == 1
        # undo brings it back
        j = _post(client, "/api/reorganize/undo", {})
        assert j["restored"] == 1
        assert os.path.exists(_media(fn)) and not os.path.exists(_media(new))
        if tg is not None:
            assert [t["tag"] for t in tg.get(fn)] == ["general:keeptag"]
    finally:
        _cleanup(client, [new, fn])
        client.post("/api/albums/delete", json={"name": "ReorgAlbum"})


def test_collisions_get_suffixes(client, host, upload, templates):
    templates(template_image="reorg_dst/{name|default:x}{ext}")
    a = upload("same.png", seed=34, folder=FOLDER + "/one")
    b = upload("same.png", seed=35, folder=FOLDER + "/two")
    j = _post(client, "/api/reorganize/preview", {"filenames": [a, b]})
    tos = [i["to"] for i in j["items"]]
    assert tos == ["reorg_dst/same.jxl", "reorg_dst/same (2).jxl"]
    assert j["items"][1]["reason"] == "collision"
    j = _post(client, "/api/reorganize/run", {"filenames": [a, b], "dry_run": False, "sync": True})
    assert j["status"]["moved"] == 2, j
    try:
        assert os.path.exists(_media("reorg_dst/same.jxl")) and os.path.exists(_media("reorg_dst/same (2).jxl"))
        assert not os.path.exists(_media(FOLDER, "one")) and not os.path.exists(_media(FOLDER, "two"))
        j = _post(client, "/api/reorganize/undo", {})
        assert j["restored"] == 2 and os.path.exists(_media(a)) and os.path.exists(_media(b))
    finally:
        _cleanup(client, ["reorg_dst/same.jxl", "reorg_dst/same (2).jxl", a, b])


def test_skip_folders_and_owner_tree(client, host, upload, templates):
    templates(template_image="flat", skip_folders="imports, reorg_skip", keep_owner_tree=True)
    s = upload("sk.png", seed=36, folder="reorg_skip/sub")
    d = upload("dt.png", seed=37, folder=".reorg_dot")
    o = upload("ow.png", seed=38, folder="users/reorg_user/photos")
    j = _post(client, "/api/reorganize/preview", {"filenames": [s, d, o]})
    by = {i["from"]: i for i in j["items"]}
    assert by[s]["reason"] == "skipped folder" and not by[s]["changed"]
    assert by[d]["reason"] == "dot folder" and not by[d]["changed"]
    assert by[o]["to"] == "users/reorg_user/flat/ow.jxl" and by[o]["changed"]
    j = _post(client, "/api/reorganize/run", {"filenames": [s, d], "dry_run": False, "sync": True})
    assert j["status"]["moved"] == 0 and j["status"]["skipped"] == 2
    assert os.path.exists(_media(s)) and os.path.exists(_media(d))


def test_scope_and_nothing_to_undo(client, host, upload, templates):
    templates(template_image="{year}")
    fn = upload("sc.png", seed=39, folder=FOLDER + "/deep")
    j = _post(client, "/api/reorganize/preview", {"folder": FOLDER})
    assert any(i["from"] == fn for i in j["items"])                       # subtree scope
    assert client.post("/api/reorganize/run", json={"filenames": ["nope/missing.jxl"], "sync": True}
                       ).get_json()["status"]["skipped"] == 1
    host.db().execute("DELETE FROM reorganize_log"); host.db().commit()
    r = client.post("/api/reorganize/undo", json={})
    assert r.status_code == 404
    t = client.get("/api/reorganize/tokens").get_json()
    assert t["success"] and "year" in t["tokens"] and t["templates"]["image"] == "{year}"


def test_per_library_templates_and_scope(app, client, host, upload, templates):
    """Each library has its own template inside its own folder, an empty one leaves the
    library alone, and a run scoped to one library touches nothing else."""
    host.register_library_section("reolib", label="Reo", kinds={"image"})
    saved = host.config.get("reorganize_library_templates")
    try:
        templates(template_image="{year}")
        inside = upload("in.png", seed=81, folder="reolib/loose")
        outside = upload("out.png", seed=82, folder=FOLDER + "/lib")
        _set_date(host, inside, "2019-05-01"); _set_date(host, outside, "2018-02-01")
        t = client.get("/api/reorganize/tokens").get_json()
        assert {"reolib", "photos"} <= {lib["id"] for lib in t["libraries"]}
        assert t["library_templates"]["reolib"] == ""                  # no default: left alone
        j = _post(client, "/api/reorganize/preview", {"library": "reolib"})
        assert [i["from"] for i in j["items"]] == [inside]
        assert not j["items"][0]["changed"] and j["items"][0]["reason"] == "library not organized"
        # an unsaved edit previews inside the library's folder
        j = _post(client, "/api/reorganize/preview", {"library": "reolib",
                                                      "templates": {"libraries": {"reolib": "{year}"}}})
        moved_to = "reolib/2019/" + os.path.basename(inside)
        assert j["items"][0]["to"] == moved_to
        host.set_config("reorganize_library_templates", {"reolib": "{year}"}, save=False)
        # the photos scope never sees the library's files
        j = _post(client, "/api/reorganize/preview", {"library": "photos", "folder": FOLDER})
        assert outside in [i["from"] for i in j["items"]] and inside not in [i["from"] for i in j["items"]]
        j = _post(client, "/api/reorganize/run", {"library": "reolib", "sync": True, "dry_run": False})
        assert j["status"]["moved"] == 1
        assert os.path.exists(_media(moved_to)) and os.path.exists(_media(outside))
        _cleanup(client, [moved_to, outside])
    finally:
        host.set_config("reorganize_library_templates", saved, save=False)
        app.mt.unregister_library_section("reolib")
        host._refresh_section_filter()


def test_a_photos_template_never_moves_files_into_a_library(client, host, upload, templates):
    """Music/ is the music library in any case; a per-kind template pointing there leaves
    the file where it is (songs are organized by the music library's own template)."""
    templates(template_image="Music/{year}")
    fn = upload("intolib.png", seed=91, folder=FOLDER + "/x")
    j = _post(client, "/api/reorganize/preview", {"filenames": [fn]})
    assert not j["items"][0]["changed"] and "music library" in j["items"][0]["reason"]
    _cleanup(client, [fn])


def test_audio_default_is_not_the_music_library():
    from modules.reorganize import module as rm
    assert not rm._DEFAULT_TEMPLATES["audio"].lower().startswith("music")


def test_library_sidecars_follow_their_items(app, client, host, templates):
    """In a library only the items (tracks) are placed by the template; cover art, artist
    pictures and .lrc / .cue files follow them as song, album or artist sidecars - a
    folder.jpg has no artist or album, and used to land in "Unknown artist/Unknown album"."""
    import shutil
    host.register_library_section("reomus", label="Reo music", kinds={"audio", "image", "book"},
                                  sidecars={".cue", ".lrc", ".log"})
    root = os.path.join(host.media_dir, "reomus")
    files = {
        "reomus/Cellos/Album (copy)/01 Song.flac": b"fLaC", "reomus/Cellos/Album (copy)/01 Song.lrc": b"[00:01]x",
        "reomus/Cellos/Album (copy)/01 Song.jpg": b"jpg",
        "reomus/Cellos/Album (copy)/01 Song.xmp": b"<x/>", "reomus/Cellos/Album (copy)/02 Other.flac": b"fLaC",
        "reomus/Cellos/Album (copy)/Folder.jpg": b"jpg", "reomus/Cellos/Album (copy)/album.cue": b"FILE",
        "reomus/Cellos/backdrop.jpg": b"jpg", "reomus/Lonely/poster.jpg": b"jpg"}
    saved = host.config.get("reorganize_library_templates")
    try:
        for rel, data in files.items():
            os.makedirs(os.path.dirname(os.path.join(host.media_dir, rel)), exist_ok=True)
            with open(os.path.join(host.media_dir, rel), "wb") as f:
                f.write(data)
        host.set_config("reorganize_library_templates", {"reomus": "Sorted/{name}"}, save=False)
        pick = ["reomus/Cellos/Album (copy)/01 Song.flac", "reomus/Cellos/Album (copy)/02 Other.flac",
                "reomus/Cellos/Album (copy)/Folder.jpg", "reomus/Cellos/Album (copy)/01 Song.jpg", "reomus/Cellos/backdrop.jpg", "reomus/Lonely/poster.jpg"]
        j = _post(client, "/api/reorganize/preview", {"filenames": pick})
        got = {i["from"]: i for i in j["items"]}
        track = got["reomus/Cellos/Album (copy)/01 Song.flac"]["to"]          # the name is cleaned
        assert track.startswith("reomus/Sorted/01") and track.endswith(".flac")
        # album sidecars: where the folder's tracks go (the .cue was found on disk)
        assert got["reomus/Cellos/Album (copy)/Folder.jpg"]["to"] == "reomus/Sorted/Folder.jpg"
        assert got["reomus/Cellos/Album (copy)/album.cue"]["to"] == "reomus/Sorted/album.cue"
        # a song sidecar keeps to its track, under the track's new name; .xmp / .lrc are
        # carried by the track's own move (the core's related files)
        assert got["reomus/Cellos/Album (copy)/01 Song.jpg"]["to"] == track[:-len(".flac")] + ".jpg"
        for own in ("01 Song.xmp", "01 Song.lrc"):
            e = got["reomus/Cellos/Album (copy)/" + own]
            assert not e["changed"] and e["reason"] == "moves with its item", e
        # nothing beside it to follow: left alone; "Unknown artist" is never invented
        assert not got["reomus/Lonely/poster.jpg"]["changed"]
        assert not any("Unknown" in i["to"] for i in j["items"])
        # the artist picture: the tracks below it go to reomus/Sorted, whose parent is the
        # section folder itself - no artist level to follow, so it stays
        assert not got["reomus/Cellos/backdrop.jpg"]["changed"]
        # with an artist level in the template it follows the artist folder
        host.set_config("reorganize_library_templates", {"reomus": "ArtistX/AlbumY/{name}"}, save=False)
        got = {i["from"]: i for i in _post(client, "/api/reorganize/preview", {"filenames": pick})["items"]}
        assert got["reomus/Cellos/backdrop.jpg"]["to"] == "reomus/ArtistX/backdrop.jpg"
        assert got["reomus/Cellos/Album (copy)/Folder.jpg"]["to"] == "reomus/ArtistX/AlbumY/Folder.jpg"
        # a run moves the album together, sidecars included, all planned before anything moves
        j = _post(client, "/api/reorganize/run", {"filenames": pick, "sync": True, "dry_run": False})
        assert not j["status"]["errors"], j["status"]["errors"]
        stem = os.path.splitext(os.path.basename(track))[0]
        for rel in (f"ArtistX/AlbumY/{stem}.flac", f"ArtistX/AlbumY/{stem}.lrc", f"ArtistX/AlbumY/{stem}.xmp",
                    f"ArtistX/AlbumY/{stem}.jpg",
                    "ArtistX/AlbumY/Folder.jpg", "ArtistX/AlbumY/album.cue", "ArtistX/backdrop.jpg"):
            assert os.path.exists(os.path.join(root, rel)), rel
        assert os.path.exists(os.path.join(root, "Lonely", "poster.jpg"))
    finally:
        host.set_config("reorganize_library_templates", saved, save=False)
        shutil.rmtree(root, ignore_errors=True)
        db = host.db()
        db.execute("DELETE FROM files WHERE rel_path LIKE 'reomus/%'"); db.commit()
        app.mt.unregister_library_section("reomus")
        host._refresh_section_filter()
