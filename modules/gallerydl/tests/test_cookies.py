"""Pasted gallery-dl cookies: repaired when a cookies.txt lost its tabs, refused when
gallery-dl would read none, kept through the Fetch sites panel's save / load / save."""
import os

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


def test_cookies_reach_gallery_dl_in_a_file_that_goes_with_the_job(client, host, monkeypatch, tmp_path):
    """! @brief The job's folder holds the cookies.txt while gallery-dl runs; nothing else on disk does."""
    fetch = host.get_service("fetch")
    if fetch is None or fetch.get("gallerydl") is None:
        pytest.skip("gallerydl module off")
    client.post("/api/gdl/config", json={"site": "danbooru", "auth": {"method": "cookies_text", "cookies_text": TXT}})
    seen = {}

    def look(url, opts=None, **_kw):
        path = next(v for _p, k, v in gdl._opts_to_kvlist(opts) if k == "cookies")
        with open(path) as f:
            seen.update(path=path, text=f.read())
        return {"site": "danbooru", "fields": ["tags"]}
    monkeypatch.setattr(gdl, "discover_fields", look)
    url = "https://danbooru.donmai.us/posts/1"
    assert client.post("/api/gdl/fields", json={"url": url}).get_json()["success"]
    assert seen["text"] == TXT and not os.path.exists(seen["path"])
    monkeypatch.setattr(gdl, "download", lambda url, dest, opts=None, on_file=None: look(url, opts))
    fetch.get("gallerydl")["fetch"](url, str(tmp_path))
    assert os.path.dirname(seen["path"]) == str(tmp_path) and seen["text"] == TXT
    with open("app_config.json") as f:
        assert "abc 123" not in f.read()
    client.post("/api/gdl/config", json={"site": "danbooru", "forget": True})
