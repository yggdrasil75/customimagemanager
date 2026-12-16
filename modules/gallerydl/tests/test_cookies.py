"""Pasted gallery-dl cookies: repaired when a cookies.txt lost its tabs, refused when
gallery-dl would read none, kept through the Fetch sites panel's save / load / save."""
import pytest

from modules.gallerydl import gdl

pytest.importorskip("gallery_dl")

TXT = "# Netscape HTTP Cookie File\n.donmai.us\tTRUE\t/\tFALSE\t2147483647\tsession\tabc 123\n"


def test_cookies_txt_with_tabs_is_kept():
    text, n, err = gdl.check_cookies(TXT)
    assert (text, n, err) == (TXT, 1, None)


def test_cookies_txt_whose_tabs_became_spaces_is_repaired():
    text, n, err = gdl.check_cookies(TXT.replace("\t", "  "))
    assert err is None and n == 1
    assert ".donmai.us\tTRUE\t/\tFALSE\t2147483647\tsession\tabc 123" in text, "the value keeps its space"


def test_unreadable_cookies_are_refused():
    _t, n, err = gdl.check_cookies(TXT.replace("\t", ""))
    assert n == 0 and err
    _t, n, err = gdl.check_cookies("just some words")
    assert n == 0 and err


def test_name_value_string_counts():
    assert gdl.check_cookies("session=abc; other=xyz")[1:] == (2, None)


def test_site_panel_keeps_cookies_and_refuses_broken_ones(client):
    ui = client.get("/api/module_ui").get_json()
    p = next((p for p in ui["panels"] if p["id"] == "gdl_sites"), None)
    if p is None:
        pytest.skip("gallerydl module off")
    form = next(b for b in p["blocks"] if b.get("type") == "form")
    act = {a["id"]: a["url"] for a in form["actions"]}
    auth = lambda: client.get("/api/gdl/config").get_json()["auth"]["danbooru"]
    d = client.post(act["save"], json={"site": "danbooru", "method": "cookies_text",
                                       "cookies_text": TXT.replace("\t", " ")}).get_json()
    assert d.get("success") is not False and "1 cookie" in d["message"]
    assert auth()["has_cookies"] and auth()["method"] == "cookies_text"
    vals = client.post(act["load"], json={"site": "danbooru"}).get_json()["form"]["values"]
    assert vals["cookies_text"] == "" and vals["method"] == "cookies_text"
    client.post(act["save"], json=vals)                       # blank keeps what is on file
    assert auth()["has_cookies"]
    d = client.post(act["save"], json={"site": "danbooru", "method": "cookies_text",
                                       "cookies_text": "garbage without tabs"}).get_json()
    assert d.get("success") is False and "Cookies not saved" in d["error"]
    assert auth()["has_cookies"], "the cookies on file stay"
