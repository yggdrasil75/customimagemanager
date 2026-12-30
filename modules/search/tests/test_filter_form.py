"""! @file
@brief The desktop's filter form (filter_form.py) reads and writes the search box as the page's does."""
import pytest

from modules.search import filter_form as ff

QUERY = ("beach sort:-date tagpath:cat date:2024-01-01..2024-02-01 tag:sun -tag:\"wet rain\" name:alice "
         "rating:>=4 kind:video ext:mp4|webm exif:Model:Canon%EOS fav:yes ratio:portrait min>=512 path:x width>100")


def test_a_search_fills_the_form():
    st, keep = ff.parse(QUERY)
    assert keep == ["tagpath:cat", "path:x", "width>100"]
    assert st == dict(ff.BLANK, text="beach", date_from="2024-01-01", date_to="2024-02-01", people="alice", tags_in="sun",
                      tags_out="wet rain", rating="4", media="video", file_type="mp4, webm", camera="Canon EOS", fav=True, orientation="portrait",
                      short_side="512", sort="date", descending=True)


def test_the_form_writes_the_search_and_keeps_what_it_does_not_know():
    st, _keep = ff.parse(QUERY)
    out = ff.compose(st, QUERY)
    assert sorted(ff.WORDS.findall(out)) == sorted(ff.WORDS.findall(QUERY))
    assert ff.compose(dict(ff.BLANK), QUERY) == "tagpath:cat path:x width>100"


@pytest.mark.parametrize("token", ["date:>=2024-01-01", "date:<=2024-01-01", "modified:2024-01-01", "location:new*york",
                                   "near:48.8,2.2,2", "name:ann*lee,bob", "sort:width"])
def test_one_token_comes_back_as_it_was(token):
    st, keep = ff.parse(token)
    assert keep == [] and ff.compose(st, token) == token


@pytest.mark.parametrize("token", ["name:a|b", "date:2024", "ratio:16:9", "rating:3..5", "sort:custom", "fav:no", "tag:a,b"])
def test_what_the_form_cannot_show_is_kept(token):
    st, keep = ff.parse(token)
    assert keep == [token] and st == ff.BLANK


def test_a_filled_form_replaces_a_ranked_search():
    assert ff.compose(dict(ff.BLANK), "sem:red car") == "sem:red car"
    assert ff.compose(dict(ff.BLANK, media="photo"), "sem:red car") == "kind:photo"


def test_file_types_are_read_as_people_type_them():
    assert ff.tokens(dict(ff.BLANK, file_type=".EPUB, pdf cbz")) == ["ext:epub|pdf|cbz"]
    assert ff.parse("kind:images")[0]["media"] == "photo" and ff.parse("kind:book")[0]["media"] == "book"


def test_the_dialog_is_declared_for_the_desktop_only(client):
    ui = client.get("/api/module_ui").get_json()
    panel = next(p for p in ui["panels"] if p["id"] == "search_filter")
    button = next(b for b in ui["buttons"] if b["id"] == "search_filter")
    assert panel["web"] is False and button["web"] is False and button["opens"] == "search_filter"
    view = client.get(panel["blocks"][0]["url"], query_string={"q": "kind:photo beach"}).get_json()
    form = (view.get("view") or view)["forms"]["filter"]
    assert form["values"]["media"] == "photo" and form["values"]["text"] == "beach"
    assert {"sort", "media", "file_type", "date_from"} <= {f["key"] for f in form["fields"]}
    assert len({f["group"] for f in form["fields"]}) == 2
    url = next(a["url"] for a in panel["blocks"][1]["actions"] if a["id"] == "apply")
    assert client.post(url, json={"q": "path:x", "media": "video", "sort": "width"}).get_json()["query"] == "path:x kind:video sort:width"
    assert client.post(url, json={"date_from": "soon"}).get_json()["success"] is False