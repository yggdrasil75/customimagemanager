"""! @file
@brief TVmaze source: the replies mapped to the metasrc "tv" fields, id lookups, a
season's episodes and an episode's guests and crew (HTTP mocked)."""
import pytest

from modules.metasrc_tvmaze.module import credits_fields, episode_fields, show_fields, strip_html

SHOW = {"id": 1825, "name": "Dark Matter", "premiered": "2015-06-12", "status": "Ended",
        "genres": ["Drama", "Science-Fiction"], "summary": "<p><b>Dark Matter</b> follows six people.</p>",
        "network": {"name": "Syfy"}, "rating": {"average": 7.4}, "runtime": 60,
        "externals": {"imdb": "tt4159076", "thetvdb": 292174},
        "image": {"medium": "m.jpg", "original": "o.jpg"},
        "_embedded": {"cast": [{"person": {"name": "Melissa O'Neil", "image": {"original": "p.jpg"}},
                                "character": {"name": "Two"}}],
                      "akas": [{"name": "Materia oscura"}],
                      "seasons": [{"number": 1, "image": {"original": "s1.jpg"}}, {"number": 2, "image": None}]}}
EPS = [{"id": 1, "season": 1, "number": 1, "name": "Episode One", "airdate": "2015-06-12",
        "summary": "<p>They wake.</p>", "image": {"original": "e1.jpg"}},
       {"id": 2, "season": 1, "number": 2, "name": "Episode Two", "airdate": "2015-06-19"},
       {"id": 3, "season": 2, "number": 1, "name": "S2", "airdate": "2016-07-01"}]
EP_CREDITS = {"id": 1, "_embedded": {
    "guestcast": [{"person": {"name": "Guest"}, "character": {"name": "Android"}}],
    "guestcrew": [{"guestCrewType": "Director", "person": {"name": "Dir"}},
                  {"guestCrewType": "Writer", "person": {"name": "Wri"}}]}}


def test_mapping_is_pure():
    assert strip_html("<p>a <b>b</b></p>") == "a b"
    f = show_fields(SHOW)
    assert (f["title"], f["year"], f["plot"], f["studios"]) == ("Dark Matter", 2015, "Dark Matter follows six people.", ["Syfy"])
    assert f["ids"] == {"tvmaze": "1825", "imdb": "tt4159076", "tvdb": "292174"}
    assert f["actors"] == [{"name": "Melissa O'Neil", "role": "Two", "order": 0, "thumb": "p.jpg"}]
    assert f["aka"] == ["Materia oscura"] and f["season_posters"] == {1: "s1.jpg"}
    assert f["tags"] == {"genre": ["Drama", "Science-Fiction"]} and f["poster"] == "o.jpg"
    e = episode_fields(EPS[0])
    assert (e["season"], e["episode"], e["episode_title"], e["aired"], e["episode_plot"], e["thumb"]) == \
        (1, 1, "Episode One", "2015-06-12", "They wake.", "e1.jpg")
    c = credits_fields(EP_CREDITS["_embedded"]["guestcast"], EP_CREDITS["_embedded"]["guestcrew"])
    assert c["directors"] == ["Dir"] and c["writers"] == ["Wri"] and c["guests"][0]["role"] == "Android"


@pytest.fixture
def tvmaze(host, monkeypatch):
    reg = host.get_service("metasrc")
    src = reg.get("tvmaze") if reg is not None else None
    if src is None:
        pytest.skip("metasrc_tvmaze not loaded")
    calls = []

    def fake(url, params=None, **kw):
        calls.append((url, params))
        if url.endswith("/search/shows"):
            return [{"score": 0.9, "show": {"id": 9, "name": "Twilight of the Dark Matter"}},
                    {"score": 0.8, "show": dict(SHOW, _embedded=None)}]
        if url.endswith("/lookup/shows"):
            return dict(SHOW, _embedded=None)
        if url.endswith("/shows/1825"):
            return SHOW
        if url.endswith("/shows/1825/episodes"):
            return EPS
        if url.endswith("/episodebynumber"):
            return EPS[1]
        if url.endswith("/episodes/1") or url.endswith("/episodes/2"):
            return EP_CREDITS
        raise AssertionError(url)
    monkeypatch.setattr(reg, "http_json", fake)
    return src, calls


def test_search_lookup_and_detail(tvmaze):
    src, calls = tvmaze
    out = src["search"]({"q": "dark matter", "season": 1, "episode": 2})
    assert [c["title"] for c in out] == ["Twilight of the Dark Matter", "Dark Matter"]
    assert out[1]["id"] == "1825|1|2"
    assert [c["id"] for c in src["by_ids"]({"imdb": "tt4159076"})] == ["1825"]
    assert calls[-1][1] == {"imdb": "tt4159076"}
    d = src["detail"]("1825|1|2")
    assert d["title"] == "Dark Matter" and d["episode_title"] == "Episode Two" and d["guests"][0]["name"] == "Guest"
    assert "_id" not in d
    eps = src["episodes"]("1825", 1)
    assert [e["episode"] for e in eps] == [1, 2]
    assert src["episode_credits"](1)["directors"] == ["Dir"]
