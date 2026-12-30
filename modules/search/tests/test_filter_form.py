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


def test_the_dialogs_are_declared_for_the_desktop_only(client):
    ui = client.get("/api/module_ui").get_json()
    panels, buttons = ({x["id"]: x for x in ui[k]} for k in ("panels", "buttons"))

    def dialog(uid, q):
        """! @brief A dialog's form as its view fills it for the search `q`, and fn(action, values) -> reply."""
        panel = panels[uid]
        assert panel["web"] is False and buttons[uid]["web"] is False
        assert buttons[uid]["opens"] == uid and buttons[uid]["area"] == "search_tools"
        view = client.get(panel["blocks"][0]["url"], query_string={"q": q}).get_json()
        urls = {a["id"]: a["url"] for a in panel["blocks"][1]["actions"]}
        return (view.get("view") or view)["forms"][panel["blocks"][1]["id"]], \
            lambda act, **vals: client.post(urls[act], json=dict(vals, q=q)).get_json()
    form, post = dialog("search_filter", "kind:photo beach sort:width path:x")
    keys = {f["key"] for f in form["fields"]}
    assert form["values"]["media"] == "photo" and {"media", "file_type", "date_from"} <= keys and not keys & {"text", "sort"}
    assert len({f["group"] for f in form["fields"]}) == 2
    assert post("apply", media="video")["query"] == "beach path:x kind:video sort:width"
    assert post("clear")["query"] == "beach path:x sort:width"
    assert post("apply", date_from="soon")["success"] is False
    form, post = dialog("search_sort", "kind:photo beach sort:width")
    assert form["values"] == {"sort": "width", "descending": False}
    assert post("apply", sort="height", descending=True)["query"] == "beach kind:photo sort:-height"
    assert post("apply", sort="", descending=False)["query"] == "beach kind:photo"