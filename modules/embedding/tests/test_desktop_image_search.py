"""! @file
@brief Searching from the desktop window: what is typed lists what the page lists, and a picture
from this computer finds the pictures like it."""
import threading
import time

import pytest
from werkzeug.serving import make_server

from cimtest import png_bytes
from desktop.client import Client

QUERIES = ("srch", "-tag:none", "date:>=2000", "modified:>=2000", "ext:jxl", "ext:gif", "kind:photo", "kind:video",
           "ratio:landscape", "ratio:portrait", "orient:landscape", "width>=60", "mp:<1", "path:srch", "name:nobody",
           "is:untagged", "sort:-width", "sort:name", "people:0", "rating:0", "tag:none", 'location:"no where"')


@pytest.fixture
def served(app):
    """! @brief The test app on a port of its own: its address."""
    srv = make_server("127.0.0.1", 0, app.app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture
def window(served, tmp_path, monkeypatch):
    """! @brief The desktop window against the test app, without a screen."""
    pytest.importorskip("dearpygui.dearpygui", exc_type=ImportError)
    import desktop.app as desktop_app
    monkeypatch.setattr(desktop_app, "CONFIG_PATH", str(tmp_path / "config.json"))
    d = desktop_app.Desktop(url=served, start_local=False)
    d.build(viewport=False)
    d.start()
    yield d
    d.keep_server = True
    d.shutdown()


def _until(d, cond, seconds=30):
    end = time.time() + seconds
    while time.time() < end:
        d.pump()
        d.tick()
        if cond():
            return True
        time.sleep(.02)
    return False


def test_every_search_lists_what_the_page_lists(window, client, upload):
    for i in range(3):
        upload(f"srch{i}.png", seed=880 + i, folder="srch_desk")
    g = window.gallery
    assert _until(window, lambda: window.client is not None and g.entries)
    for folder in ("", "srch_desk"):
        g.set_folder(folder)
        for q in QUERIES:
            want = client.get("/api/list", query_string={"q": q, "folder": folder}).get_json()
            g.search_typed(q)
            assert _until(window, lambda: g.query == q and g.last_search == q and not g.loading), q
            assert g.keys() == [f.get("filename") or f.get("rel_path") for f in want["files"]], (folder, q)


def _button(window, uid):
    return next(b for b in window.module_ui["buttons"] if b["id"] == uid)


def test_a_picture_from_this_computer_is_sent_and_its_likes_shown(window, tmp_path, monkeypatch):
    import dearpygui.dearpygui as dpg
    assert _until(window, lambda: window.client is not None and window.module_ui.get("buttons"))
    path = tmp_path / "ask.png"
    path.write_bytes(png_bytes(seed=9))
    got = {}

    def request(self, method, url, body=None, headers=None, timeout=60):
        got.update(url=url, body=body().read(), type=headers["Content-Type"])
        return 200, {"success": True, "files": [{"filename": "like.jxl", "kind": "image", "width": 4, "height": 4}]}
    monkeypatch.setattr(Client, "request", request)
    sender = dpg.add_button(parent="gallery_tools")
    window.run_button(_button(window, "search_image"), None, sender)
    dpg.get_item_callback("dlg_pick")(None, {"selections": {"ask.png": str(path)}})
    assert _until(window, lambda: window.gallery.keys() == ["like.jxl"])
    assert got["url"] == "/api/embedding/search_image"
    assert path.read_bytes() in got["body"] and "multipart/form-data" in got["type"]


@pytest.mark.parametrize("q, other", [("sem:red car", "about:red_car"), ("~red car", "about:red_car"),
                                      ("kind:photo about:red_car", "sem:red car"), ("beach", None)])
def test_rank_and_filter_switch(client, q, other):
    url = next(b["url"] for b in client.get("/api/module_ui").get_json()["buttons"] if b["id"] == "semantic_switch")
    got = client.post(url, json={"q": q}).get_json()
    assert got.get("query") == other and got["success"] is (other is not None)


def test_a_reply_puts_its_search_into_the_box(window):
    import dearpygui.dearpygui as dpg
    assert _until(window, lambda: window.client is not None and window.module_ui.get("buttons"))
    window.gallery.query = "sem:red car"
    window.run_button(_button(window, "semantic_switch"), None, dpg.add_button(parent="gallery_tools"))
    assert _until(window, lambda: window.gallery.query == "about:red_car")
    assert dpg.get_value("search_input") == "about:red_car"
