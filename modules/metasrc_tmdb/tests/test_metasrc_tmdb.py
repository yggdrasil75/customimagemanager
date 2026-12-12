"""! @file
@brief TMDb movie source: the result and detail mapping (pure) and the source on the
metasrc service with the HTTP answered here (search by title / IMDb id / TMDb id)."""
import pytest

from modules.metasrc_tmdb import module as tmdb

_SEARCH = {"results": [{"id": 949, "title": "Heat", "original_title": "Heat", "release_date": "1995-12-15",
                        "overview": "Cops and robbers.", "poster_path": "/p.jpg", "backdrop_path": "/f.jpg",
                        "vote_average": 7.94}]}
_DETAIL = dict(_SEARCH["results"][0], imdb_id="tt0113277", runtime=170, tagline="A Los Angeles crime saga",
               genres=[{"name": "Crime"}, {"name": "Drama"}],
               production_companies=[{"name": "Regency"}, {"name": "Forward Pass"}],
               production_countries=[{"name": "United States of America"}],
               credits={"cast": [{"name": "Robert De Niro", "character": "Neil McCauley", "order": 1},
                                 {"name": "Al Pacino", "character": "Vincent Hanna", "order": 0,
                                  "profile_path": "/al.jpg"}],
                        "crew": [{"name": "Michael Mann", "job": "Director"}, {"name": "Michael Mann", "job": "Screenplay"},
                                 {"name": "Someone", "job": "Editor"}]},
               release_dates={"results": [{"iso_3166_1": "DE", "release_dates": [{"certification": "16"}]},
                                          {"iso_3166_1": "US", "release_dates": [{"certification": ""},
                                                                                 {"certification": "R"}]}]},
               external_ids={"imdb_id": "tt0113277", "wikidata_id": "Q492389"})


def test_candidate_and_details_mapping():
    c = tmdb.candidate(_SEARCH["results"][0])
    assert c["id"] == "949" and c["thumb"] == "https://image.tmdb.org/t/p/w185/p.jpg"
    f = c["fields"]
    assert (f["title"], f["year"], f["rating"], f["ids"]) == ("Heat", 1995, 7.9, {"tmdb": "949"})
    assert f["poster"] == "https://image.tmdb.org/t/p/original/p.jpg"
    d = tmdb.details(_DETAIL)
    assert d["genres"] == ["Crime", "Drama"] and d["runtime"] == 170 and d["mpaa"] == "R"
    assert d["directors"] == ["Michael Mann"] and d["writers"] == ["Michael Mann"]
    assert [a["name"] for a in d["actors"]] == ["Al Pacino", "Robert De Niro"]
    assert d["actors"][0]["role"] == "Vincent Hanna" and d["actors"][0]["thumb"].endswith("/w185/al.jpg")
    assert d["ids"] == {"tmdb": "949", "imdb": "tt0113277", "wikidata": "Q492389"}
    assert d["studios"] == ["Regency", "Forward Pass"] and d["tags"] == {"genre": ["Crime", "Drama"]}


@pytest.fixture
def source(host, monkeypatch):
    reg = host.get_service("metasrc")
    if reg is None or reg.get("tmdb") is None:
        pytest.skip("metasrc_tmdb is not loaded")
    calls = []

    def fake(url, params=None, headers=None, **kw):
        calls.append((url, dict(params or {}), headers))
        if "/find/" in url:
            return {"movie_results": _SEARCH["results"]}
        if url.endswith("/movie/949"):
            return _DETAIL
        return _SEARCH if params.get("year") != 1990 else {"results": []}
    monkeypatch.setattr(reg, "http_json", fake)
    old = (host.config.get("metasrc_tmdb_key"), host.config.get("metasrc_tmdb_token"))
    host.set_config("metasrc_tmdb_key", "k", save=False)
    host.set_config("metasrc_tmdb_token", "", save=False)
    yield reg.get("tmdb"), calls
    host.set_config("metasrc_tmdb_key", old[0] or "", save=False)
    host.set_config("metasrc_tmdb_token", old[1] or "", save=False)


def test_search_by_title_imdb_and_tmdb_id(source, host):
    src, calls = source
    assert src["kind"] == "movie" and src["available"]()
    assert src["search"]({"title": "Heat", "year": 1995, "q": "Heat"})[0]["id"] == "949"
    assert calls[-1][1]["query"] == "Heat" and calls[-1][1]["year"] == 1995 and calls[-1][1]["api_key"] == "k"
    # no hit with the year: asked again without it
    assert src["search"]({"title": "Heat", "year": 1990})[0]["id"] == "949"
    assert "year" not in calls[-1][1]
    assert src["search"]({"imdb": "tt0113277", "title": "x"})[0]["fields"]["title"] == "Heat"
    assert "/find/tt0113277" in calls[-1][0] and calls[-1][1]["external_source"] == "imdb_id"
    assert src["search"]({"ids": {"tmdb": "949"}})[0]["id"] == "949"
    assert src["detail"]("949")["actors"][0]["name"] == "Al Pacino"
    assert "credits" in calls[-1][1]["append_to_response"]
    # a read access token goes as a Bearer header instead of the key
    host.set_config("metasrc_tmdb_token", "tok", save=False)
    src["search"]({"title": "Heat"})
    assert calls[-1][2] == {"Authorization": "Bearer tok"} and "api_key" not in calls[-1][1]
