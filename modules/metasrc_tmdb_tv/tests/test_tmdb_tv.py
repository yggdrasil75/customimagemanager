"""! @file
@brief TMDb TV source: the replies mapped to the metasrc "tv" fields, the credentials
(token as Bearer, else the key; a TMDb movie source's settings as the fallback), id
lookups through /find and a season's episodes with guests and crew (HTTP mocked)."""
import pytest

from modules.metasrc_tmdb_tv.module import IMG, episode_fields, show_fields

TV = {"id": 62425, "name": "Dark Matter", "original_name": "Dark Matter", "first_air_date": "2015-06-12",
      "overview": "Six people wake up.", "genres": [{"name": "Sci-Fi & Fantasy"}], "networks": [{"name": "Syfy"}],
      "status": "Ended", "vote_average": 7.1, "episode_run_time": [43], "poster_path": "/p.jpg",
      "backdrop_path": "/b.jpg", "external_ids": {"imdb_id": "tt4159076", "tvdb_id": 292174},
      "alternative_titles": {"results": [{"title": "Materia oscura"}]},
      "aggregate_credits": {"cast": [{"name": "Melissa O'Neil", "roles": [{"character": "Two"}], "order": 0,
                                      "profile_path": "/m.jpg"}]},
      "seasons": [{"season_number": 1, "poster_path": "/s1.jpg"}]}
SEASON = {"episodes": [{"season_number": 1, "episode_number": 1, "name": "Episode One", "air_date": "2015-06-12",
                        "overview": "They wake.", "still_path": "/e1.jpg",
                        "crew": [{"job": "Director", "department": "Directing", "name": "Dir"},
                                 {"job": "Writer", "department": "Writing", "name": "Wri"}],
                        "guest_stars": [{"name": "Guest", "character": "Android", "order": 0}]}]}


def test_mapping_is_pure():
    f = show_fields(TV)
    assert (f["title"], f["year"], f["runtime"], f["studios"]) == ("Dark Matter", 2015, 43, ["Syfy"])
    assert "originaltitle" not in f                           # same as the title
    assert f["ids"] == {"tmdb": "62425", "imdb": "tt4159076", "tvdb": "292174"}
    assert f["poster"] == IMG + "/p.jpg" and f["fanart"] == IMG + "/b.jpg"
    assert f["season_posters"] == {1: IMG + "/s1.jpg"} and f["aka"] == ["Materia oscura"]
    assert f["actors"][0]["role"] == "Two"
    e = episode_fields(SEASON["episodes"][0])
    assert (e["episode_title"], e["directors"], e["writers"], e["guests"][0]["name"]) == \
        ("Episode One", ["Dir"], ["Wri"], "Guest")


@pytest.fixture
def tmdb(host, monkeypatch):
    reg = host.get_service("metasrc")
    src = reg.get("tmdb_tv") if reg is not None else None
    if src is None:
        pytest.skip("metasrc_tmdb_tv not loaded")
    calls = []

    def fake(url, params=None, headers=None, **kw):
        calls.append((url, dict(params or {}), dict(headers or {})))
        if url.endswith("/search/tv"):
            return {"results": [{"id": 1, "name": "Twilight of the Dark Matter"}, TV]}
        if "/find/" in url:
            return {"tv_results": [TV]}
        if url.endswith("/tv/62425"):
            return TV
        if url.endswith("/season/1"):
            return SEASON
        if url.endswith("/season/1/episode/1"):
            return SEASON["episodes"][0]
        raise AssertionError(url)
    monkeypatch.setattr(reg, "http_json", fake)
    keys = ("metasrc_tmdb_tv_key", "metasrc_tmdb_tv_token", "metasrc_tmdb_key", "metasrc_tmdb_token")
    old = {k: host.config.get(k) for k in keys}
    for k in keys:
        host.config[k] = ""
    yield src, calls, host
    for k, v in old.items():
        host.config[k] = v if v is not None else ""


def test_credentials_and_calls(tmdb):
    src, calls, host = tmdb
    assert not reg_available(host, src)
    host.config["metasrc_tmdb_key"] = "moviekey"               # the movie source's key serves too
    assert reg_available(host, src)
    out = src["search"]({"q": "dark matter"})
    assert [c["title"] for c in out] == ["Twilight of the Dark Matter", "Dark Matter"]
    assert calls[-1][1]["api_key"] == "moviekey" and not calls[-1][2]
    host.config["metasrc_tmdb_tv_token"] = "tok"
    src["by_ids"]({"imdb": "tt4159076"})
    assert calls[-1][0].endswith("/find/tt4159076") and calls[-1][1]["external_source"] == "imdb_id"
    assert calls[-1][2] == {"Authorization": "Bearer tok"} and "api_key" not in calls[-1][1]
    d = src["detail"]("62425|1|1")
    assert d["title"] == "Dark Matter" and d["episode_title"] == "Episode One"
    assert [e["episode"] for e in src["episodes"]("62425", 1)] == [1]


def reg_available(host, src):
    return host.get_service("metasrc").available(src)
