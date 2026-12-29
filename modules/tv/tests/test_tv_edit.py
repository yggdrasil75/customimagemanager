"""! @file
@brief The TV controls tab's editors: reading and saving a show (tvshow.nfo, cast order,
ids, lock, folder rename), a season (season.nfo, renumbering) and an episode (its .nfo,
guests, lock, Plex rename); the identify search / pick / again routes; the pure helpers."""
import os
import shutil
import time

import pytest

from modules.tv import tv_edit
from modules.tv import tv_identify as tid


# -- pure ------------------------------------------------------------------------------
def test_cleaners():
    assert tv_edit.as_list("Drama, Sci-Fi\nAction, ") == ["Drama", "Sci-Fi", "Action"]
    assert tv_edit.as_int(" 7 ") == 7 and tv_edit.as_int("x") is None and tv_edit.as_int("") is None
    assert tv_edit.as_people([{"name": " A ", "role": "R"}, {"name": ""}, "B"]) == [
        {"name": "A", "role": "R", "order": 0, "thumb": ""}, {"name": "B", "role": "", "order": 1, "thumb": ""}]
    assert tv_edit.as_people("A | Pilot | http://x/a.jpg\n\nB") == [
        {"name": "A", "role": "Pilot", "order": 0, "thumb": "http://x/a.jpg"},
        {"name": "B", "role": "", "order": 1, "thumb": ""}]
    assert tv_edit.people_text([{"name": "A", "role": "Pilot"}, {"name": "B"}]) == "A | Pilot\nB"
    assert tv_edit.truthy("on") and tv_edit.truthy(True) and not tv_edit.truthy("false")
    assert tv_edit.as_ids({"IMDb": "tt1", "tvdb": " ", "": "x"}) == {"imdb": "tt1"}
    s = tv_edit.clean_show({"title": " T ", "year": "2015", "genres": "a, b", "rating": "x"})
    assert s["title"] == "T" and s["year"] == 2015 and s["genres"] == ["a", "b"] and s["rating"] is None


def test_season_nfo_and_lock():
    text = tv_edit.build_season_nfo(2, "The Second", "More.", locked=True)
    assert tv_edit.parse_season_nfo(text) == {"name": "The Second", "plot": "More.", "season": 2, "lockdata": True}
    assert tv_edit.parse_season_nfo("<tvshow/>") == {} and tv_edit.parse_season_nfo("junk") == {}
    locked = tv_edit.with_lock('<?xml version="1.0"?>\n<tvshow><title>X</title></tvshow>', True)
    assert "<lockdata>true</lockdata>" in locked
    assert "lockdata" not in tv_edit.with_lock(locked, False)


# -- the routes ------------------------------------------------------------------------
SHOW = "tv/Twilight of the Dark Matter (2015)"


@pytest.fixture
def tree(app, host):
    if host.get_service("tv") is None:
        pytest.skip("tv not loaded")
    vm = host.get_service("video_metadata")
    if not callable(getattr(vm, "build_nfo", None)):
        pytest.skip("video_metadata cannot write .nfo files")
    rels = [f"{SHOW}/Season 01/Dark Matter - s01e0{n}.mkv" for n in (1, 2)]
    for r in rels:
        ap = os.path.join(app.MEDIA_DIR, r)
        os.makedirs(os.path.dirname(ap), exist_ok=True)
        with open(ap, "wb") as f:
            f.write(b"\x00" * 64)
        host.emit("file.index", rel_path=r, abs_path=ap, force=True)
    yield rels
    db = host.db()
    for t in ("tv_episodes", "tv_shows", "files"):
        db.execute(f"DELETE FROM {t} WHERE rel_path LIKE 'tv/%'")
    db.commit()
    shutil.rmtree(os.path.join(app.MEDIA_DIR, "tv"), ignore_errors=True)


def _text(app, rel):
    with open(os.path.join(app.MEDIA_DIR, rel), encoding="utf-8") as f:
        return f.read()


def test_show_editor_saves_nfo_cast_lock_and_renames(app, client, host, tree):
    j = client.get("/api/tv/edit/show", query_string={"show": SHOW}).get_json()
    assert j["success"] and j["fields"]["title"] == "Twilight of the Dark Matter" and j["fields"]["year"] == 2015
    assert not j["locked"] and not j["has_nfo"]
    cast = [{"name": "Second Actor", "role": "Two"}, {"name": "First Actor", "role": "One"}, {"name": ""}]
    r = client.post("/api/tv/edit/show/save", json={
        "show": SHOW, "lock": True, "rename": True,
        "fields": {"title": "Dark Matter", "year": "2015", "sorttitle": "Dark Matter", "genres": "Sci-Fi, Drama",
                   "plot": "Six wake up.", "status": "Ended", "studios": "Syfy", "actors": cast,
                   "ids": {"tvdb": "292174", "imdb": ""}}}).get_json()
    assert r["success"], r
    new = "tv/Dark Matter (2015)"
    assert r["show"] == new and not os.path.exists(os.path.join(app.MEDIA_DIR, SHOW))
    nfo = _text(app, f"{new}/tvshow.nfo")
    assert "<title>Dark Matter</title>" in nfo and "<lockdata>true</lockdata>" in nfo and "292174" in nfo
    assert nfo.index("Second Actor") < nfo.index("First Actor")         # the order given is kept
    j = client.get("/api/tv/edit/show", query_string={"show": new}).get_json()
    assert j["locked"] and j["fields"]["genres"] == ["Sci-Fi", "Drama"]
    assert [a["name"] for a in j["fields"]["actors"]] == ["Second Actor", "First Actor"]
    shows = client.get("/api/tv/shows").get_json()["shows"]
    assert [s["title"] for s in shows if s["rel_path"] == new] == ["Dark Matter"]
    assert next(s for s in shows if s["rel_path"] == new)["locked"]
    # the identify pipeline leaves the locked show alone
    items = [{"rel": f"{new}/Season 01/Dark Matter - s01e01.mkv"}]
    tid.run(items)
    assert items[0]["_stop"].startswith("locked")
    assert client.post("/api/tv/edit/show/save", json={"show": new, "fields": {"title": ""}}).status_code == 400
    assert client.post("/api/tv/edit/show/save", json={"show": "loose/x", "fields": {"title": "x"}}).status_code == 404


def test_show_patch_changes_only_what_it_is_given(app, client, host, tree):
    """! The editor's top saves the plot alone: the cast, ids, genres and the lock stay."""
    get = lambda: client.get("/api/tv/edit/show", query_string={"show": SHOW}).get_json()
    r = client.post("/api/tv/edit/show/save", json={"show": SHOW, "lock": True, "fields": {
        "title": "T", "year": 2015, "plot": "Old", "genres": ["Drama"], "ids": {"imdb": "tt1"},
        "actors": [{"name": "A", "role": "R"}]}})
    assert r.get_json()["success"]
    before = get()
    r = client.post("/api/tv/edit/show/save", json={"show": SHOW, "patch": True, "fields": {"plot": "New"}})
    assert r.get_json()["success"] and r.get_json()["show"] == SHOW
    after = get()
    assert after["fields"].pop("plot") == "New" and before["fields"].pop("plot") == "Old"
    assert after["fields"] == before["fields"] and after["locked"]


def test_episode_editor_saves_nfo_and_renames(app, client, host, tree):
    rel = tree[0]
    j = client.get("/api/tv/edit/episode", query_string={"rel_path": rel}).get_json()
    assert j["success"] and j["fields"]["season"] == 1 and j["fields"]["episode"] == 1
    assert j["fields"]["episode_title"] in ("", None)      # "Dark Matter" before the marker is the show
    r = client.post("/api/tv/edit/episode/save", json={
        "rel_path": rel, "rename": True, "lock": True,
        "fields": {"season": 1, "episode": 1, "episode_title": "Episode One", "aired": "2015-06-12",
                   "episode_plot": "They wake.", "directors": "Dir A, Dir B", "writers": "Wri",
                   "guests": [{"name": "Guest", "role": "Android"}]}}).get_json()
    assert r["success"], r
    new = r["rel_path"]
    assert new == f"{SHOW}/Season 01/Twilight of the Dark Matter (2015) - s01e01 - Episode One.mkv"
    nfo = _text(app, new[:-4] + ".nfo")
    for want in ("Episode One", "2015-06-12", "Dir B", "Guest", "<lockdata>true</lockdata>"):
        assert want in nfo
    row = host.db().execute("SELECT * FROM tv_episodes WHERE rel_path=?", (new,)).fetchone()
    assert row and row["title"] == "Episode One" and row["locked"] == 1
    j = client.get("/api/tv/edit/episode", query_string={"rel_path": new}).get_json()
    assert j["locked"] and j["fields"]["directors"] == ["Dir A", "Dir B"]
    bad = client.post("/api/tv/edit/episode/save", json={"rel_path": new, "fields": {"season": ""}})
    assert bad.status_code == 400


def test_desktop_panel_reads_and_saves_the_open_episode(app, client, host, tree):
    rel = tree[1]
    v = client.get("/api/ui/tv/panel/tv_editor/status/view", query_string={"filename": rel}).get_json()
    vals = v["forms"]["edit"]["values"]
    assert vals["season"] == "1" and vals["episode"] == "2" and vals["lockdata"] is False
    # the panel posts its form flat, with the open file as filename and text for the lists
    r = client.post("/api/tv/edit/episode/save", json={
        "filename": rel, "season": "1", "episode": "2", "episode_title": "Two", "directors": "D",
        "guests": "Guest | Android", "lockdata": True, "rename": False}).get_json()
    assert r["success"] and r["rel_path"] == rel, r
    nfo = _text(app, rel[:-4] + ".nfo")
    for want in ("<title>Two</title>", "Android", "<lockdata>true</lockdata>"):
        assert want in nfo
    v = client.get("/api/ui/tv/panel/tv_editor/status/view", query_string={"filename": rel}).get_json()
    assert v["forms"]["edit"]["values"]["guests"] == "Guest | Android"
    assert v["forms"]["edit"]["values"]["lockdata"] is True
    empty = client.get("/api/ui/tv/panel/tv_editor/status/view", query_string={"filename": "nope.jpg"}).get_json()
    assert empty["forms"]["edit"]["hidden"]


def test_season_editor_names_and_renumbers(app, client, host, tree):
    j = client.get("/api/tv/edit/season", query_string={"show": SHOW, "season": 1}).get_json()
    assert j["success"] and j["episodes"] == 2 and j["folder"] == f"{SHOW}/Season 01"
    r = client.post("/api/tv/edit/season/save", json={"show": SHOW, "season": 1,
                                                      "fields": {"season": 1, "name": "Awakening", "plot": "P"}}).get_json()
    assert r["success"], r
    assert "Awakening" in _text(app, f"{SHOW}/Season 01/season.nfo")
    seasons = client.get("/api/tv/seasons", query_string={"show": SHOW}).get_json()["seasons"]
    assert seasons[0]["label"] == "Awakening"
    r = client.post("/api/tv/edit/season/save", json={"show": SHOW, "season": 1,
                                                      "fields": {"season": 2, "name": "Awakening"}}).get_json()
    assert r["success"] and r["season"] == 2, r
    eps = client.get("/api/tv/episodes", query_string={"show": SHOW}).get_json()["episodes"]
    assert sorted((e["season"], e["episode"]) for e in eps) == [(2, 1), (2, 2)]
    assert all("/Season 02/" in e["rel_path"] for e in eps)
    assert client.post("/api/tv/edit/season/save", json={"show": SHOW, "season": 2,
                                                         "fields": {"season": -1}}).status_code == 400


def test_identify_routes(app, client, host, tree, monkeypatch):
    reg = host.get_service("metasrc")
    if reg is None:
        pytest.skip("metasrc not loaded")
    src = {"id": "faketv2", "label": "Fake", "kind": "tv",
           "search": lambda q: [{"id": "7", "title": "Dark Matter", "fields": {"title": "Dark Matter", "year": 2015}}],
           "detail": lambda cid: {"title": "Dark Matter", "year": 2015},
           "episodes": lambda sid, season: [{"season": season, "episode": 1, "episode_title": "One"},
                                            {"season": season, "episode": 2, "episode_title": "Two"}]}
    reg.register(src)
    monkeypatch.setattr(reg, "for_kind", lambda kind: [src] if kind == "tv" else [])
    try:
        j = client.post("/api/tv/identify/search", json={"show": SHOW, "q": "dark matter"}).get_json()
        assert j["success"] and j["candidates"][0]["id"] == "7" and j["candidates"][0]["score"] >= 1.0
        j = client.post("/api/ui/tv/panel/tv_editor/edit/search", json={"filename": tree[0], "q": "dark matter"}).get_json()
        row = j["view"]["list"][0]
        assert "Dark Matter" in row["text"] and row["actions"][0]["url"] == "/api/tv/identify/pick"
        j = client.post("/api/tv/identify/pick", json={"show": SHOW, "source": "faketv2", "id": "7"}).get_json()
        assert j["success"] and j.get("job"), j
        for _ in range(200):
            if not tid.JOB["running"]:
                break
            time.sleep(0.05)
        assert os.path.exists(os.path.join(
            app.MEDIA_DIR, "tv/Dark Matter (2015)/Season 01/Dark Matter (2015) - s01e02 - Two.mkv"))
        assert client.post("/api/tv/identify/again", json={"show": "tv/Nope"}).status_code == 404
        assert client.post("/api/tv/identify/pick", json={"show": "tv/Dark Matter (2015)", "source": "nope",
                                                          "id": "1"}).status_code == 400
    finally:
        reg._sources.pop("faketv2", None)


def test_a_picture_that_cannot_be_downloaded_is_reported(app, client, host, tree, monkeypatch):
    monkeypatch.setattr(host.get_service("video_metadata"), "download_image", lambda url, path: False)
    j = client.post("/api/tv/edit/show/save", json={"show": SHOW, "fields": {
        "title": "Dark Matter", "year": 2015, "poster": "http://x.org/p.jpg", "fanart": "not an address"}}).get_json()
    assert j["success"] and j["art_failed"] == ["poster", "fanart"] and "poster, fanart" in j["message"], j
    j = client.post("/api/tv/edit/episode/save", json={"rel_path": tree[0], "fields": {
        "season": 1, "episode": 1, "thumb": "http://x.org/t.jpg"}}).get_json()
    assert j["success"] and j["art_failed"] == ["thumb"], j
    j = client.post("/api/tv/edit/episode/save", json={"rel_path": tree[0], "fields": {"season": 1, "episode": 1}}).get_json()
    assert j["success"] and "art_failed" not in j, j
