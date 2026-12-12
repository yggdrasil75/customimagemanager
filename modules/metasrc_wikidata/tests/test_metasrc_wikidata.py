"""! @file
@brief Wikidata movie source: the SPARQL it sends (by IMDb id, item id or title) and the
mapping of the answers (pure), and the source on the metasrc service with HTTP mocked."""
import pytest

from modules.metasrc_wikidata import module as wd


def _b(**kw):
    return {k: {"value": v} for k, v in kw.items()}


_FOUND = {"results": {"bindings": [
    _b(item="http://www.wikidata.org/entity/Q492389", itemLabel="Heat", itemDescription="1995 film by Michael Mann",
       d="1995-12-15T00:00:00Z", imdbid="tt0113277"),
    _b(item="http://www.wikidata.org/entity/P31", itemLabel="not an item")]}}
_DETAIL = {"results": {"bindings": [
    _b(p="label", v="Heat"), _b(p="description", v="1995 film by Michael Mann"),
    _b(p="genre", v="http://www.wikidata.org/entity/Q959790", vLabel="crime film"),
    _b(p="genre", v="http://www.wikidata.org/entity/Q959790", vLabel="crime film"),
    _b(p="director", v="http://www.wikidata.org/entity/Q51564", vLabel="Michael Mann"),
    _b(p="cast", v="http://www.wikidata.org/entity/Q41163", vLabel="Al Pacino", role="Vincent Hanna"),
    _b(p="cast", v="http://www.wikidata.org/entity/Q36949", vLabel="Robert De Niro"),
    _b(p="cast", v="http://www.wikidata.org/entity/Q36949", vLabel="Robert De Niro", role="Neil McCauley"),
    _b(p="cast", v="http://www.wikidata.org/entity/Q999", vLabel="Q999"),
    _b(p="date", v="1996-02-22T00:00:00Z"), _b(p="date", v="1995-12-15T00:00:00Z"),
    _b(p="imdb", v="tt0113277"), _b(p="tmdb", v="949"), _b(p="duration", v="170"),
    _b(p="poster", v="http://commons.wikimedia.org/wiki/Special:FilePath/Heat.jpg"),
]}}


def test_find_query_by_id_and_title():
    assert 'wdt:P345 "tt0113277"' in wd.find_query({"imdb": "TT0113277", "title": "x"})
    assert "VALUES ?item { wd:Q492389 }" in wd.find_query({"ids": {"wikidata": "q492389"}})
    q = wd.find_query({"title": 'Say "Hi"\n'})
    assert 'mwapi:search "Say \\"Hi\\"";' in q and "wd:Q11424" in q
    assert wd.find_query({}) == ""
    assert wd.literal('a\\b') == '"a\\\\b"'


def test_candidates_and_details_mapping():
    c = wd.candidates(_FOUND)
    assert len(c) == 1 and c[0]["id"] == "Q492389"
    assert c[0]["fields"] == {"title": "Heat", "year": 1995, "premiered": "1995-12-15",
                              "ids": {"wikidata": "Q492389", "imdb": "tt0113277"}}
    d = wd.details(_DETAIL)
    assert d["title"] == "Heat" and d["year"] == 1995 and d["premiered"] == "1995-12-15"
    assert d["genres"] == ["crime film"] and d["directors"] == ["Michael Mann"] and d["runtime"] == 170
    assert d["actors"] == [{"name": "Al Pacino", "role": "Vincent Hanna", "order": 0, "thumb": ""},
                           {"name": "Robert De Niro", "role": "Neil McCauley", "order": 1, "thumb": ""}]
    assert d["ids"] == {"imdb": "tt0113277", "tmdb": "949"} and d["poster"].startswith("https://commons.")
    assert wd.details({}) == {}


def test_source_on_the_service(host, monkeypatch):
    reg = host.get_service("metasrc")
    if reg is None or reg.get("wikidata") is None:
        pytest.skip("metasrc_wikidata is not loaded")
    sent = []
    monkeypatch.setattr(reg, "http_json", lambda url, params=None, **kw: sent.append(params["query"]) or
                        (_DETAIL if "VALUES ?item { wd:Q492389 }" in params["query"] and "?p" in params["query"]
                         else _FOUND))
    src = reg.get("wikidata")
    assert src["kind"] == "movie"
    assert src["search"]({"title": "Heat", "q": "Heat"})[0]["id"] == "Q492389"
    d = src["detail"]("Q492389")
    assert d["ids"]["wikidata"] == "Q492389" and d["actors"][0]["name"] == "Al Pacino"
    assert src["detail"]("not-an-id") == {}
