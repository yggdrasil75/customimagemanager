"""! @file
@brief TV identify pipeline: name parsing and match scoring (pure), and the pipeline
against a fake "tv" metadata source: the right show is chosen over a longer title that
contains it ("Twilight of the Dark Matter"), files are renamed with their sidecars, .nfo
files are written, a weak match or a locked show is left alone, report mode writes
nothing, a picked show is applied without a search."""
import os
import shutil
import time

import pytest

from modules.tv import tv_identify as tid


# -- pure ---------------------------------------------------------------------------------
@pytest.mark.parametrize("name, want", [
    ("Dark.Matter.2015.S01E03.1080p.WEB-DL-GRP", ("Dark Matter", 2015)),
    ("Dark Matter (2015)", ("Dark Matter", 2015)),
    ("The.Office.US.S02E01.720p.HDTV.x264", ("The Office US", None)),
    ("Dark Matter", ("Dark Matter", None)),
    ("1923.S01E01.2160p", ("1923", None)),
    ("Show_Name_S01E01_x265", ("Show Name", None)),
])
def test_clean_release(name, want):
    assert tid.clean_release(name) == want


def test_norm_and_title_score():
    assert tid.norm_title("The Office (US)") == "office us"
    assert tid.norm_title("Law & Order") == "law and order"
    assert tid.norm_title("Amélie") == "amelie"
    assert tid.title_score("Dark Matter", ["Dark Matter"]) == 1.0
    assert tid.title_score("Dark Matter", ["Twilight of the Dark Matter"]) < 0.5
    assert tid.title_score("DarkMatter", ["Dark Matter"]) == pytest.approx(0.97)


def test_score_prefers_the_exact_show_and_ids():
    q = {"title": "Dark Matter", "year": 2015, "ids": {}}
    right = tid.score_candidate(q, {"title": "Dark Matter", "year": 2015})
    wrong = tid.score_candidate(q, {"title": "Twilight of the Dark Matter", "year": 2015})
    remake = tid.score_candidate(q, {"title": "Dark Matter", "year": 2024})
    assert right >= tid.MIN_SCORE > wrong and right > remake
    assert tid.score_candidate({"title": "x", "ids": {"tvdb": "1"}}, {"title": "y", "ids": {"tvdb": "1"}}) == 1.5
    assert tid.score_candidate({"title": "Dark Matter", "ids": {"tvdb": "1"}},
                               {"title": "Dark Matter", "ids": {"tvdb": "2"}}) < tid.MIN_SCORE
    # an alternative title counts too
    assert tid.score_candidate({"title": "La Casa de Papel"}, {"title": "Money Heist", "aka": ["La Casa de Papel"]}) == 1.0


def test_episode_agreement():
    known = {(1, 1): "Episode One", (1, 2): "Episode Two"}
    eps = [{"season": 1, "episode": 1, "episode_title": "Episode One"},
           {"season": 1, "episode": 2, "episode_title": "Something Else"}]
    assert tid.episode_agreement(known, eps) == 0.5
    assert tid.episode_agreement({}, eps) == 0.0


def test_guess_and_names():
    g = tid.guess("Dark.Matter.2015.S01E03.1080p.WEB-DL-GRP.mkv")
    assert (g["title"], g["year"], g["season"], g["episode"], g["show_folder"]) == ("Dark Matter", 2015, 1, 3, "")
    g = tid.guess("Dark Matter (2015) {tvdb-292174}/Season 01/Dark Matter - s01e02 - Two.mkv")
    assert (g["title"], g["year"], g["ids"], g["episode_title"]) == ("Dark Matter", 2015, {"tvdb": "292174"}, "Two")
    g = tid.guess("Dark.Matter.S01.1080p.BluRay/Dark.Matter.S01E04.1080p.BluRay.mkv")
    assert (g["title"], g["season"], g["episode"]) == ("Dark Matter", 1, 4)
    assert tid.guess("Show (2001)/Season 01/Trailers/promo.mkv") is None
    assert tid.guess("Show (2001)/random.mkv") is None
    assert tid.episode_file_name("Show (2001)", 1, 2, 3, "A: B?", ".mkv") == "Show (2001) - s01e02-e03 - A B.mkv"
    assert tid.season_folder_name(0) == "Specials" and tid.season_folder_name(3) == "Season 03"
    assert tid.season_poster_name(0, ".jpg") == "season-specials-poster.jpg"
    assert tid.ids_in("X {imdb-tt0123456} [tmdbid-55]") == {"imdb": "tt0123456", "tmdb": "55"}


# -- the pipeline against a fake source ------------------------------------------------
SHOWS = {
    "1": {"title": "Twilight of the Dark Matter", "year": 2015, "ids": {"tvdb": "999"}},
    "2": {"title": "Dark Matter", "year": 2015, "plot": "Six people wake up.", "genres": ["Science-Fiction"],
          "ids": {"tvdb": "292174", "imdb": "tt4159076"}, "studios": ["Syfy"],
          "actors": [{"name": "Melissa O'Neil", "role": "Two"}]},
}
EPISODES = {("2", 1): [{"season": 1, "episode": n, "episode_title": t, "aired": f"2015-06-{11 + n:02d}",
                        "episode_plot": f"Plot {n}.", "directors": ["Director"], "writers": ["Writer"],
                        "guests": [{"name": "Guest", "role": "Android"}]}
                       for n, t in ((1, "Episode One"), (2, "Episode Two"), (3, "Episode Three"))]}


@pytest.fixture
def fake_tv(host, monkeypatch):
    """! @brief The metasrc registry with one fake "tv" source (and only that one)."""
    reg = host.get_service("metasrc")
    if reg is None or host.get_service("tv") is None:
        pytest.skip("metasrc / tv not loaded")
    calls = {"search": 0}

    def search(q):
        calls["search"] += 1
        return [{"id": k, "title": v["title"], "fields": dict(v)} for k, v in SHOWS.items()
                if "dark matter" in (q.get("q") or "").lower()]
    src = {"id": "faketv", "label": "Fake TV", "kind": "tv", "search": search,
           "detail": lambda cid: dict(SHOWS[str(cid).split("|")[0]]),
           "by_ids": lambda ids: [{"id": k, "title": v["title"], "fields": dict(v)} for k, v in SHOWS.items()
                                  if ids.get("tvdb") and v["ids"].get("tvdb") == ids["tvdb"]],
           "episodes": lambda sid, season: [dict(e) for e in EPISODES.get((sid, season), [])]}
    reg.register(src)
    monkeypatch.setattr(reg, "for_kind", lambda kind: [src] if kind == "tv" else [])
    yield calls
    reg._sources.pop("faketv", None)


@pytest.fixture
def tvdir(app):
    yield os.path.join(app.MEDIA_DIR, "tv")
    db = app.module_host.db()
    for t in ("tv_episodes", "tv_shows"):
        db.execute(f"DELETE FROM {t} WHERE rel_path LIKE 'tv/%'")
    db.execute("DELETE FROM files WHERE rel_path LIKE 'tv/%'")
    db.commit()
    shutil.rmtree(os.path.join(app.MEDIA_DIR, "tv"), ignore_errors=True)


def _put(app, rel, data=b"\x00" * 64):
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


def _vm_can_write(host):
    vm = host.get_service("video_metadata")
    return callable(getattr(vm, "build_nfo", None))


def test_loose_release_file_is_identified_renamed_and_described(app, host, fake_tv, tvdir):
    rel = "tv/Dark.Matter.2015.S01E03.1080p.WEB-DL-GRP.mkv"
    _put(app, rel)
    _put(app, "tv/Dark.Matter.2015.S01E03.1080p.WEB-DL-GRP.en.srt", b"1\n00:00:01,000 --> 00:00:02,000\nHi\n")
    items = [{"rel": rel}]
    tid.run(items)
    it = items[0]
    want = "tv/Dark Matter (2015)/Season 01/Dark Matter (2015) - s01e03 - Episode Three.mkv"
    assert it["rel"] == want, it["log"]
    assert it["match"]["title"] == "Dark Matter" and it["match"]["strong"]
    assert _exists(app, want) and not _exists(app, rel)
    assert _exists(app, want[:-4] + ".en.srt")
    if _vm_can_write(host):
        show_nfo = _read(app, "tv/Dark Matter (2015)/tvshow.nfo")
        assert "<title>Dark Matter</title>" in show_nfo and "Melissa O'Neil" in show_nfo and "292174" in show_nfo
        ep_nfo = _read(app, want[:-4] + ".nfo")
        assert "Episode Three" in ep_nfo and "Guest" in ep_nfo and "2015-06-14" in ep_nfo
    row = host.db().execute("SELECT * FROM tv_episodes WHERE rel_path=?", (want,)).fetchone()
    assert row and row["season"] == 1 and row["episode"] == 3 and row["show_rel"] == "tv/Dark Matter (2015)"


def test_wrong_show_folder_and_nfo_are_corrected(app, host, fake_tv, tvdir):
    """The motivating bug: a folder (and its old .nfo) named for the wrong show."""
    old = "tv/Twilight of the Dark Matter (2015)"
    _put(app, f"{old}/tvshow.nfo", b"<tvshow><title>Twilight of the Dark Matter</title>"
                                   b"<uniqueid type=\"tvdb\">999</uniqueid></tvshow>")
    rels = [f"{old}/Season 01/Dark Matter - s01e0{n}.mkv" for n in (1, 2)]
    for r in rels:
        _put(app, r)
    items = [{"rel": r} for r in rels]
    tid.run(items)
    # the folder's own title disagrees with the old match's: the .nfo is not trusted, so the
    # tvdb id 999 does not pull in the wrong show; the file names say "Dark Matter"
    assert [it["rel"] for it in items] == [
        "tv/Dark Matter (2015)/Season 01/Dark Matter (2015) - s01e01 - Episode One.mkv",
        "tv/Dark Matter (2015)/Season 01/Dark Matter (2015) - s01e02 - Episode Two.mkv"], [it["log"] for it in items]
    assert not _exists(app, old)
    assert fake_tv["search"] >= 1


def test_weak_match_and_lock_and_report_leave_files_alone(app, host, fake_tv, tvdir):
    weak = "tv/Unknown Thing (1999)/Season 01/Unknown Thing - s01e01.mkv"
    _put(app, weak)
    items = [{"rel": weak}]
    tid.run(items)
    assert items[0]["rel"] == weak and items[0]["_stop"].startswith("no show found")
    # locked: nothing happens unless forced
    locked = "tv/Dark Matter/Season 01/Dark Matter - s01e01.mkv"
    _put(app, locked)
    _put(app, "tv/Dark Matter/tvshow.nfo", b"<tvshow><title>Dark Matter</title><lockdata>true</lockdata></tvshow>")
    items = [{"rel": locked}]
    tid.run(items)
    assert items[0]["_stop"].startswith("locked") and _exists(app, locked)
    # report only: the plan is logged, nothing moves or is written
    items = [{"rel": locked}]
    tid.run(items, {"report": True, "force": True})
    assert items[0]["rel"] == locked and items[0]["plan"].endswith("Dark Matter (2015) - s01e01 - Episode One.mkv")
    assert _exists(app, locked) and not _exists(app, "tv/Dark Matter/Season 01/Dark Matter - s01e01.nfo")


def test_forced_show_skips_the_search(app, host, fake_tv, tvdir):
    rel = "tv/Whatever/Season 01/Whatever - s01e02.mkv"
    _put(app, rel)
    items = [{"rel": rel}]
    tid.run(items, {"force": True, "force_show": {"source": "faketv", "id": "2"}})
    assert fake_tv["search"] == 0
    assert items[0]["rel"] == "tv/Dark Matter (2015)/Season 01/Dark Matter (2015) - s01e02 - Episode Two.mkv"


def test_identify_route_and_status(client, app, host, fake_tv, tvdir):
    rel = "tv/Dark.Matter.2015.S01E01.720p.HDTV.mkv"
    _put(app, rel)
    j = client.post("/api/tv/identify", json={"filenames": [rel], "option": "report"}).get_json()
    assert j["success"], j
    for _ in range(200):
        if not tid.JOB["running"]:
            break
        time.sleep(0.05)
    st = client.get("/api/tv/identify/status").get_json()
    assert st["success"] and st["job"]["total"] == 1 and st["report"][0]["rel"] == rel
    assert st["view"]["table"]["rows"]
    assert _exists(app, rel)                       # report only
    assert client.post("/api/tv/identify", json={"filenames": ["nope/x.mkv"]}).status_code == 400


def test_tv_kind_is_registered_on_metasrc(host):
    reg = host.get_service("metasrc")
    if reg is None or host.get_service("tv") is None:
        pytest.skip("metasrc / tv not loaded")
    h = reg.kind_handler("tv")
    assert callable(h.get("write")) and callable(h.get("query")) and callable(h.get("current"))
