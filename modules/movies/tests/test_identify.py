"""! @file
@brief The movie identify pipeline and the Movie editor: release-name cleanup and match
scoring (pure), the pipeline over a movies tree with a fake metadata source (a wrong
name corrected from the .nfo's id, a weak match left alone, a scene name filed as Title
(Year), report-only, a locked movie), the metasrc movie kind, and the editor's routes
(save, rename, lock, art, search and pick)."""
import io
import os
import shutil

import pytest
from cimtest import post_json

from modules.movies import editor, identify

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32


# -- identify.py: pure ------------------------------------------------------------------
@pytest.mark.parametrize("name, title, year", [
    ("Heat.1995.1080p.BluRay.x264-GRP", "Heat", 1995),
    ("The.Matrix.1999.REMASTERED.2160p.UHD", "The Matrix", 1999),
    ("2001 A Space Odyssey (1968) [imdb-tt0062622]", "2001 A Space Odyssey", 1968),
    ("Blade Runner 2049 (2017)", "Blade Runner 2049", 2017),
    ("1917.2019.1080p", "1917", 2019),
    ("Movie_Name_2010_720p", "Movie Name", 2010),
    ("S.H.I.E.L.D.2015.WEB-DL", "S.H.I.E.L.D", 2015),
    ("Twilight of the Dark Matter", "Twilight of the Dark Matter", None),
    ("Alien 1979", "Alien", 1979),
])
def test_clean_release_name(name, title, year):
    got = identify.clean_release_name(name)
    assert (got["title"], got["year"]) == (title, year)


def test_ids_in_names():
    assert identify.clean_release_name("Heat (1995) {tmdb-949} [imdb-tt0113277]")["ids"] == \
        {"imdb": "tt0113277", "tmdb": "949"}
    assert identify.ids_in("nothing here") == {}


def test_score_needs_strong_evidence():
    dm = {"title": "Dark Matter", "year": 2015, "ids": {"imdb": "tt4159076"}}
    # a title that only shares some words is a weak match ...
    assert identify.score([{"title": "Twilight of the Dark Matter"}], {}, dm) < 0.6
    # ... the id the .nfo carries makes it certain, the right title and year nearly so
    assert identify.score([{"title": "Twilight of the Dark Matter"}], {"imdb": "TT4159076"}, dm) == 1.0
    assert identify.score([{"title": "dark matter", "year": 2015}], {}, dm) == 0.99
    # the best hint counts (the folder can be right when the file is not)
    assert identify.score([{"title": "Twilight of the Dark Matter"}, {"title": "Dark.Matter", "year": 2015}], {}, dm) > 0.9
    # a year far off pulls it down
    assert identify.score([{"title": "Dark Matter", "year": 1990}], {}, dm) < 0.8
    assert identify.years_agree([{"title": "x", "year": 2016}], dm)
    assert not identify.years_agree([{"title": "x", "year": 1990}], dm)
    assert identify.years_agree([{"title": "x"}], dm)
    assert identify.title_score("Amélie & Co", "amelie and co") == 1.0


def test_names():
    assert identify.plex_name("Mission: Impossible", 1996) == "Mission - Impossible (1996)"
    assert identify.plex_name("Blade Runner", 1982, "Final Cut") == "Blade Runner (1982) {edition-Final Cut}"
    assert identify.safe_name('A/B*C?"D". ') == "A-BC'D'"
    assert identify.renamed("Old (2000).en.srt", ["Old (2000)"], "New (2001)") == "New (2001).en.srt"
    assert identify.renamed("Old (2000)-poster.jpg", ["Old (2000)"], "N") == "N-poster.jpg"
    assert identify.renamed("Older.mkv", ["Old"], "N") is None
    assert identify.renamed("poster.jpg", ["Old"], "N") is None


def test_editor_field_cleaning():
    f = editor.clean_fields({"title": " Home video ", "year": "2020", "rating": "11", "runtime": "x",
                             "genres": "Family, , Comedy", "actors": "Ann | Herself | https://x/a.jpg\n\nBob",
                             "ids": "imdb: tt1\nbad line\nTMDB : 5", "lockdata": "on"})
    assert f["title"] == "Home video" and f["year"] == 2020 and f["rating"] is None and f["runtime"] is None
    assert f["genres"] == ["Family", "Comedy"] and f["ids"] == {"imdb": "tt1", "tmdb": "5"} and f["lockdata"]
    assert f["actors"] == [{"name": "Ann", "role": "Herself", "thumb": "https://x/a.jpg", "order": 0},
                           {"name": "Bob", "role": "", "thumb": "", "order": 1}]
    rows = editor.parse_actors([{"name": "B", "role": "r"}, {"name": ""}, "C"])
    assert [(a["name"], a["order"]) for a in rows] == [("B", 0), ("C", 1)]
    assert editor.actors_text(rows) == "B | r\nC"
    assert editor.ids_text({"imdb": "tt1"}) == "imdb: tt1"
    assert editor.clean_fields({"year": "99999"})["year"] is None


# -- the module ---------------------------------------------------------------------------
def _write(app, rel, data=b""):
    ap = os.path.join(app.MEDIA_DIR, rel)
    os.makedirs(os.path.dirname(ap), exist_ok=True)
    with open(ap, "wb") as f:
        f.write(data)
    return ap


def _exists(app, rel):
    return os.path.exists(os.path.join(app.MEDIA_DIR, rel))


def _read(app, rel):
    with open(os.path.join(app.MEDIA_DIR, rel), encoding="utf-8") as f:
        return f.read()


def _row(app, rel):
    return app.module_host.db().execute("SELECT * FROM movies WHERE rel_path=?", (rel,)).fetchone()


DARK = {"id": "dm", "title": "Dark Matter", "subtitle": "2015",
        "fields": {"title": "Dark Matter", "year": 2015, "ids": {"imdb": "tt4159076", "tmdb": "1"},
                   "poster": "https://img/dm.jpg"}}
TWILIGHT = {"id": "tw", "title": "Twilight of the Dark Matter",
            "fields": {"title": "Twilight of the Dark Matter", "year": 2015, "ids": {"tmdb": "2"}}}
HEAT = {"id": "heat", "title": "Heat", "fields": {"title": "Heat", "year": 1995, "ids": {"tmdb": "949"}}}
_DETAIL = {"dm": {"plot": "Six people wake up on a ship.", "genres": ["Science Fiction"],
                  "actors": [{"name": "Marc Bendavid", "role": "One"}, {"name": "Melissa O'Neil", "role": "Two"}],
                  "directors": ["T. J. Scott"], "fanart": "https://img/dm-f.jpg"},
           "heat": {"actors": [{"name": "Al Pacino", "role": "Vincent Hanna"}], "genres": ["Crime"]},
           "tw": {}}


@pytest.fixture
def movies(app, host, monkeypatch):
    """! @brief The metadata sources reduced to one fake movie source, art downloads answered
    here; the movies tree and its rows dropped afterwards."""
    reg = host.get_service("metasrc")
    if reg is None or host.get_service("movies") is None:
        pytest.skip("movies / metasrc not loaded")
    state = {"results": [DARK, TWILIGHT, HEAT], "queries": []}

    def search(q):
        state["queries"].append(q)
        return [dict(c, fields=dict(c["fields"])) for c in state["results"]]
    fake = {"id": "fakemovie", "label": "Fake", "kind": "movie", "search": search,
            "detail": lambda cid: _DETAIL.get(cid, {})}
    monkeypatch.setattr(reg, "_sources", {"fakemovie": fake})
    vm = host.get_service("video_metadata")

    def download(url, dest):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as fh:
            fh.write(JPEG)
        return True
    monkeypatch.setattr(vm, "download_image", download)
    yield state
    db = app.module_host.db()
    db.execute("DELETE FROM movies WHERE rel_path LIKE 'movies/%'")
    db.commit()
    shutil.rmtree(os.path.join(app.MEDIA_DIR, "movies"), ignore_errors=True)


def _index(host, app, rel, data=b"\x00" * 64):
    ap = _write(app, rel, data)
    host.emit("file.index", rel_path=rel, abs_path=ap, force=True)
    return rel


def test_pipeline_is_registered(host):
    svc = host.get_service("task_pipeline")
    if svc is None:
        pytest.skip("task_pipeline not loaded")
    from modules.movies import identify_pipeline as ip
    assert ip._registered[0] and ip.PID == "movie_identify"


def test_wrong_name_corrected_from_the_nfo_id(app, host, client, movies):
    old = "movies/Twilight of the Dark Matter (2015)"
    _write(app, f"{old}/movie.nfo", b"<movie><title>Twilight of the Dark Matter</title>"
                                    b"<uniqueid type=\"imdb\">tt4159076</uniqueid></movie>")
    _write(app, f"{old}/Twilight of the Dark Matter (2015).en.srt", b"1\n00:00:01,000 --> 00:00:02,000\nHi\n")
    _write(app, f"{old}/Trailers/Teaser.mkv", b"\x00" * 8)
    rel = _index(host, app, f"{old}/Twilight of the Dark Matter (2015).mkv")
    j = post_json(client, "/api/movies/identify", {"rel_paths": [rel]})
    assert j["success"] and j["counts"].get("identified") == 1 and j["counts"].get("renamed") == 1, j
    new = "movies/Dark Matter (2015)"
    assert _exists(app, f"{new}/Dark Matter (2015).mkv") and not _exists(app, old)
    assert _exists(app, f"{new}/Dark Matter (2015).en.srt") and _exists(app, f"{new}/Trailers/Teaser.mkv")
    nfo = _read(app, f"{new}/movie.nfo")
    assert "<title>Dark Matter</title>" in nfo and "Marc Bendavid" in nfo and "tt4159076" in nfo
    assert _exists(app, f"{new}/poster.jpg") and _exists(app, f"{new}/fanart.jpg")
    r = _row(app, f"{new}/Dark Matter (2015).mkv")
    assert r and r["title"] == "Dark Matter" and r["year"] == 2015 and "Marc Bendavid" in r["actors"]
    assert r["poster_rel"] == f"{new}/poster.jpg" and r["directors"] == '["T. J. Scott"]'
    # searched by id first
    assert movies["queries"][0].get("imdb") == "tt4159076"
    # the list finds it by a cast member
    assert client.get("/api/movies", query_string={"actor": "Marc Bendavid"}).get_json()["total"] == 1


def test_weak_match_is_left_alone(app, host, client, movies):
    movies["results"] = [DARK]
    rel = _index(host, app, "movies/Twilight of the Dark Matter.mkv")
    j = post_json(client, "/api/movies/identify", {"rel_paths": [rel]})
    assert j["success"] and j["counts"].get("unmatched") == 1
    assert _exists(app, rel) and not _exists(app, "movies/Twilight of the Dark Matter.nfo")
    assert not _exists(app, "movies/Dark Matter (2015)")


def test_scene_name_filed_as_title_year(app, host, client, movies):
    stem = "Heat.1995.1080p.BluRay.x264-GRP"
    _write(app, f"movies/{stem}.en.srt", b"")
    rel = _index(host, app, f"movies/{stem}.mkv")
    j = post_json(client, "/api/movies/identify", {"rel_paths": [rel]})
    assert j["counts"].get("renamed") == 1, j
    assert _exists(app, "movies/Heat (1995)/Heat (1995).mkv")
    assert _exists(app, "movies/Heat (1995)/Heat (1995).en.srt")
    assert "Al Pacino" in _read(app, "movies/Heat (1995)/Heat (1995).nfo")
    assert _exists(app, "movies/Heat (1995)/Heat (1995)-poster.jpg") is False      # HEAT has no art URL
    assert not _exists(app, f"movies/{stem}.mkv")


def test_report_only_and_whole_section(app, host, client, movies):
    rel = _index(host, app, "movies/Heat.1995.720p.mkv")
    j = post_json(client, "/api/movies/identify", {"organize": "report"})
    assert j["success"] and j["counts"].get("identified") == 1 and not j["counts"].get("renamed")
    assert _exists(app, rel) and _exists(app, "movies/Heat.1995.720p.nfo")


def test_locked_movie_is_skipped_unless_forced(app, host, client, movies):
    folder = "movies/Odd Name (2015)"
    nfo = b"<movie><title>Odd Name</title><uniqueid type=\"imdb\">tt4159076</uniqueid><lockdata>true</lockdata></movie>"
    _write(app, f"{folder}/Odd Name (2015).nfo", nfo)
    rel = _index(host, app, f"{folder}/Odd Name (2015).mkv")
    j = post_json(client, "/api/movies/identify", {"rel_paths": [rel]})
    assert j["counts"].get("locked") == 1 and _exists(app, rel)
    assert _read(app, f"{folder}/Odd Name (2015).nfo") == nfo.decode()
    assert _row(app, rel)["locked"] == 1


def test_identify_route_refuses_nothing(client, movies):
    r = client.post("/api/movies/identify", json={"rel_paths": ["movies/none.mkv"]})
    assert r.status_code == 400


def test_metasrc_movie_kind(app, host, client, movies):
    rel = _index(host, app, "movies/Heat (1995)/Heat (1995).mkv")
    j = post_json(client, "/api/metasrc/search", {"kind": "movie", "rel_path": rel})
    assert j["success"] and j["current"]["title"] == "Heat"
    cand = next(c for c in j["candidates"] if c["id"] == "heat")
    j = post_json(client, "/api/metasrc/apply", {"kind": "movie", "rel_path": rel, "source": "fakemovie",
                                                 "id": "heat", "fields": cand["fields"]})
    assert j["success"], j
    assert "Al Pacino" in _read(app, "movies/Heat (1995)/Heat (1995).nfo")
    assert "Al Pacino" in _row(app, rel)["actors"]


# -- the Movie editor ---------------------------------------------------------------------------
def test_editor_reads_and_saves_a_home_video(app, host, client, movies):
    rel = _index(host, app, "movies/VID_0001.mp4")
    j = client.get("/api/movies/editor", query_string={"rel_path": rel}).get_json()
    assert j["success"] and j["movie"]["title"] == "VID 0001" and j["view"]["forms"]["edit"]["values"]["title"]
    assert client.get("/api/movies/editor", query_string={"rel_path": "nope.mkv"}).status_code == 404
    fields = {"title": "Our Wedding", "year": 2020, "plot": "The day.", "genres": "Family",
              "actors": [{"name": "Ann", "role": "Bride"}, {"name": "Bob", "role": "Groom"}],
              "ids": {"custom": "w1"}, "lockdata": True}
    j = post_json(client, "/api/movies/editor/save", {"rel_path": rel, "fields": fields})
    assert j["success"] and j["rel_path"] == rel, j
    nfo = _read(app, "movies/VID_0001.nfo")
    assert "<title>Our Wedding</title>" in nfo and "<lockdata>true</lockdata>" in nfo and "Bride" in nfo
    assert _row(app, rel)["title"] == "Our Wedding" and _row(app, rel)["locked"] == 1
    # a title is needed
    r = client.post("/api/movies/editor/save", json={"rel_path": rel, "fields": {"title": " "}})
    assert r.status_code == 400
    # rename: filed as Title (Year) with its .nfo
    j = post_json(client, "/api/movies/editor/save", {"rel_path": rel, "fields": fields, "rename": True})
    new = "movies/Our Wedding (2020)/Our Wedding (2020).mp4"
    assert j["success"] and j["rel_path"] == new and _exists(app, new), j
    assert _exists(app, "movies/Our Wedding (2020)/Our Wedding (2020).nfo") and not _exists(app, rel)
    # the pipeline leaves the locked movie alone
    j = post_json(client, "/api/movies/identify", {"rel_paths": [new]})
    assert j["counts"].get("locked") == 1


def test_editor_desktop_form_values(app, host, client, movies):
    """! The desktop panel posts its flat text values (cast and ids as lines)."""
    rel = _index(host, app, "movies/Clip (2001).mkv")
    j = post_json(client, "/api/movies/editor/save", {"filename": rel, "title": "Clip", "year": "2001",
                                                      "actors": "Ann | Herself", "ids": "imdb: tt0000001",
                                                      "lockdata": False, "rename": False})
    assert j["success"], j
    got = client.get("/api/movies/editor", query_string={"filename": rel}).get_json()
    assert got["movie"]["actors"][0]["role"] == "Herself" and got["movie"]["ids"]["imdb"] == "tt0000001"
    assert got["view"]["forms"]["edit"]["values"]["actors"].startswith("Ann | Herself")


def test_editor_art(app, host, client, movies):
    folder = "movies/Heat (1995)"
    rel = _index(host, app, f"{folder}/Heat (1995).mkv")
    _write(app, f"{folder}/still.jpg", JPEG)
    j = post_json(client, "/api/movies/editor/art", {"rel_path": rel, "kind": "poster", "from_rel": f"{folder}/still.jpg"})
    assert j["success"] and j["poster_rel"] == f"{folder}/poster.jpg", j
    j = post_json(client, "/api/movies/editor/art", {"rel_path": rel, "kind": "fanart", "url": "https://img/f.png"})
    assert j["success"] and j["fanart_rel"] == f"{folder}/fanart.png"
    r = client.post("/api/movies/editor/art", data={"rel_path": rel, "kind": "poster",
                                                    "file": (io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16), "p.png")},
                    content_type="multipart/form-data")
    assert r.get_json()["success"] and _exists(app, f"{folder}/poster.png") and not _exists(app, f"{folder}/poster.jpg")
    r = client.post("/api/movies/editor/art", data={"rel_path": rel, "kind": "poster",
                                                    "file": (io.BytesIO(b"not an image"), "p.png")},
                    content_type="multipart/form-data")
    assert r.status_code == 400
    assert client.post("/api/movies/editor/art", json={"rel_path": rel, "kind": "banner"}).status_code == 400
    r = client.post("/api/movies/editor/art", json={"rel_path": rel, "kind": "poster", "from_rel": "elsewhere/x.jpg"})
    assert r.status_code == 400


def test_editor_search_and_pick(app, host, client, movies):
    rel = _index(host, app, "movies/Something Else (2015).mkv")
    j = post_json(client, "/api/movies/editor/search", {"rel_path": rel, "q": "Dark Matter 2015"})
    assert j["success"] and j["candidates"][0]["id"] == "dm" and j["candidates"][0]["score"] > 0.9
    assert j["view"]["list"][0]["actions"][0]["url"] == "/api/movies/editor/apply"
    j = post_json(client, "/api/movies/editor/search", {"rel_path": rel, "id": "tt4159076"})
    assert j["candidates"][0]["score"] == 1.0
    pick = j["candidates"][0]
    j = post_json(client, "/api/movies/editor/apply", {"rel_path": rel, "source": pick["source"], "id": pick["id"],
                                                       "fields": pick["fields"], "rename": True})
    assert j["success"] and j["rel_path"] == "movies/Dark Matter (2015)/Dark Matter (2015).mkv", j
    assert "Marc Bendavid" in _read(app, "movies/Dark Matter (2015)/Dark Matter (2015).nfo")
    # Re-identify works on a locked movie too
    post_json(client, "/api/movies/editor/save", {"rel_path": j["rel_path"], "fields": {
        "title": "Dark Matter", "year": 2015, "ids": {"imdb": "tt4159076"}, "lockdata": True}})
    j = post_json(client, "/api/movies/editor/identify", {"rel_path": j["rel_path"], "rename": False})
    assert j["success"] and any(x.startswith("lookup:") for x in j["log"]), j
