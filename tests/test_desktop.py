"""! @file
@brief The desktop app (desktop/) and the portable release (portable.py): the declared-UI
reader against the real /api/modules and /api/module_ui payloads, the HTTP client and
the window's own code against the real app served over a socket (no screen needed),
the gallery's geometry and keys, the local-server launcher against a stand-in server,
and the portable update.
"""
import io
import json
import os
import sys
import tarfile
import textwrap
import threading
import time
import zipfile
from types import SimpleNamespace

import numpy as np
import pytest
from werkzeug.serving import make_server

from cimtest import png_bytes

import portable
from desktop import imaging, layout, schema
from desktop.client import Client, path_url
from desktop.server import ServerManager, is_local, is_up, launch_steps, port_of
from modules import overlay_kit as ov
from modules.pose import skeleton as sk
from optional_deps import optional_import

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
dpg, HAVE_DPG = optional_import("dearpygui.dearpygui", quiet=True)
if HAVE_DPG:
    from desktop import panels as dpanels
    from desktop import viewer as dviewer



# -- the declared UI, as the server sends it ---------------------------------------
def test_every_declared_field_has_a_widget(client):
    """A field kind the desktop renderer does not know would show read-only: a new kind
    in host.add_settings_field needs a widget in desktop/app.py render_field too."""
    mods = client.get("/api/modules").get_json()
    ui = client.get("/api/module_ui").get_json()
    pages = schema.settings_pages(mods, ui)
    fields = [f for p in pages for f in p["fields"]]
    assert len(fields) == len(mods["settings_fields"])
    unknown = sorted({f["key"] for f in fields if f["kind"] == "readonly"})
    assert not unknown, f"fields of a kind desktop/ cannot edit: {unknown}"
    placed = {(s["module_id"], s["id"]) for p in pages for s in p["sections"]}
    assert placed == {(s["module_id"], s["id"]) for s in ui.get("sections", [])}
    assert [p["id"] for p in pages if p["group"] == "general"][:1] == ["general"]


def test_declared_buttons_are_runnable_by_any_front_end(client):
    """Every host.add_button() posts to a route, opens a declared dialog panel (opens) or a
    module's web dialog (web_call), and finishes in a way desktop/app.py run_button knows."""
    ui = client.get("/api/module_ui").get_json()
    panels = {p["id"]: p for p in ui["panels"]}
    for b in ui["buttons"]:
        assert b.get("url") or b.get("web_call") or b.get("opens") or b.get("tab"), b
        if b.get("opens"):
            assert panels[b["opens"]]["where"]["kind"] in ("dialog", "drawer", "controls"), b
        assert b.get("on_done") in (None, "apply", "refile", "reload", "show_files"), b


def test_user_settings_fields_have_widgets(client):
    fields = client.get("/api/user/settings").get_json()["fields"]
    assert fields
    assert all(schema.field_spec(f)["kind"] != "readonly" for f in fields)


def test_module_pane_fields_get_a_page_per_module():
    payload = {"modules": [{"id": "m1", "name": "Mod One"}], "settings_tabs": [],
               "settings_fields": [{"key": "a", "label": "A", "kind": "toggle", "pane": "module",
                                    "module_id": "m1", "value": True},
                                   {"key": "b", "label": "B", "kind": "text", "pane": "general",
                                    "admin_only": True, "value": "x"}]}
    pages = {p["id"]: p for p in schema.settings_pages(payload, {}, is_admin=False)}
    assert pages["module:m1"]["label"] == "Mod One"
    assert [f["key"] for f in pages["module:m1"]["fields"]] == ["a"]
    assert pages["general"]["fields"] == []          # admin-only hidden from others


def test_coerce_per_kind():
    spec = lambda kind, value=None, **kw: schema.field_spec({"key": "k", "kind": kind, "value": value, **kw})
    assert spec("number", 3)["kind"] == "int" and schema.coerce(spec("number", 3), "7") == 7
    assert spec("number", 0.5)["kind"] == "number" and schema.coerce(spec("number", 0.5), "2.5") == 2.5
    assert schema.coerce(spec("toggle", False), 1) is True
    assert schema.coerce(spec("text"), None) == ""
    rows = spec("rows", [], columns=[{"key": "label"}, {"key": "query"}])
    assert schema.coerce(rows, [{"label": " a ", "query": "q", "id": "1"}, {"label": "", "query": " "}]) == \
        [{"label": "a", "query": "q", "id": "1"}]
    sel = spec("select", "b", options=[{"value": "a", "label": "Aa"}, ["b", "Bb"]])
    assert schema.option_label(sel, "b") == "Bb" and schema.option_value(sel, "Aa") == "a"
    assert spec("colour-wheel")["kind"] == "readonly"
    with pytest.raises(ValueError):
        schema.coerce(spec("number", 1), "x")


def test_status_view_blocks():
    v = schema.status_blocks({"view": {
        "lines": ["one"], "rows": [{"label": "L", "value": 3, "tone": "ok"}],
        "list": [{"text": "item", "tone": "warn"}],
        "table": {"head": ["h"], "rows": [["c"], {"cells": ["d"], "tone": "danger"}]},
        "pre": ["a", "b"], "link": {"url": "/x"}, "busy": True, "state": "on", "state_tone": "ok",
        "models": [{"value": "m", "label": "M"}]}})
    kinds = [b[0] for b in v["blocks"]]
    assert kinds == ["text", "row", "text", "table", "pre", "link"]
    assert v["blocks"][3][2] == [(["c"], None), (["d"], "danger")]
    assert v["blocks"][4][1] == "a\nb" and v["busy"] and v["state"] == "on"
    assert v["lists"] == {"models": [("m", "M")]}
    assert schema.status_blocks({"success": False, "error": "nope"})["blocks"] == [("text", "nope", "danger")]


def test_button_bodies():
    b = {"needs": "file"}
    assert schema.button_body(b)[1]
    assert schema.button_body(b, current="a.jpg") == ({"filename": "a.jpg"}, None)
    sel = {"needs": "selection", "options": [{"value": "png"}]}
    assert schema.button_body(sel, selection=["x", "y"], option="png") == \
        ({"filenames": ["x", "y"], "option": "png"}, None)
    assert schema.button_body({"needs": None}) == ({}, None)
    assert schema.reply_ok({"ok": True}) and not schema.reply_ok({"error": "x"})
    assert not schema.reply_ok({"success": False}) and schema.reply_ok({})


def test_buttons_and_options_fit_the_open_file():
    fits = schema.button_fits
    crop, live = {"kinds": ["image"]}, {"when": "motion", "kinds": ["image"]}
    assert fits({}, None) and fits(crop, {"media_kind": "image"}) and not fits(crop, {"media_kind": "video"})
    assert fits(crop, {})                                    # not known yet
    assert not fits(live, {"media_kind": "image"}) and fits(live, {"media_kind": "image", "motion": 1})


def test_gallery_entries():
    comic = {"kind": "comic", "folder": "c/one", "cover": "c/one/01.jpg", "title": "One"}
    assert schema.is_container(comic) and schema.entry_key(comic) == "c/one"
    assert schema.entry_thumb(comic) == "c/one/01.jpg" and schema.entry_title(comic) == "One"
    f = {"filename": "a/b.jpg", "rated": 4}
    assert not schema.is_container(f) and schema.entry_title(f) == "b.jpg"
    assert schema.tile_badges(f, [{"field": "rated", "text": "{value}*"}, {"field": "nope", "text": "x"}]) == ["4*"]
    tree = {"children": [{"path": "a", "name": "a", "total": 3,
                          "children": [{"path": "a/b", "name": "b", "count": 1, "children": []}]}]}
    assert schema.folder_rows(tree) == [(0, "a", "a", 3), (1, "a/b", "b", 1)]
    assert schema.parse_tags(" cat, dog,,cat ") == ["cat", "dog"]


def test_imaging_letterbox():
    im = imaging.decode(png_bytes(seed=3))
    w, h, buf = imaging.to_texture(im, (64, 64))
    assert (w, h) == (64, 64) and buf.shape == (64 * 64 * 4,) and 0.0 <= buf.min() <= buf.max() <= 1.0
    assert imaging.decode(b"not an image") is None
    assert imaging.fit_size(800, 400, 200, 200) == (200, 100)
    assert imaging.fit_size(10, 10, 200, 200) == (10, 10)


# -- the client against the real app over HTTP ----------------------------------------
@pytest.fixture(scope="module")
def served(app):
    srv = make_server("127.0.0.1", 0, app.app, threaded=True)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield "http://127.0.0.1:{}".format(srv.server_port)
    srv.shutdown()


def test_client_round_trip(served, upload):
    name = upload("desk pic.png", seed=11, folder="desk")
    c = Client(served)
    assert c.connect() is None                      # auth is off in the test app
    assert c.needs_bootstrap() is False
    listing = c.get("/api/list", folder="desk")
    assert name in [e.get("filename") for e in listing["files"]]
    meta = c.post("/api/metadata", {"action": "read", "filename": name})
    assert meta["success"] and "description" in meta["metadata"]
    status, data = c.get_bytes(path_url("/api/thumb/", name))
    assert status == 200 and imaging.decode(data) is not None
    reply, file = c.post_any("/api/metadata", {"action": "read", "filename": name})
    assert file is None and reply["success"]
    assert c.post("/api/no/such/route")["success"] is False
    assert path_url("/api/file/", "a b/c#d.jpg", v="1", x="") == "/api/file/a%20b/c%23d.jpg?v=1"


# -- the local server launcher ------------------------------------------------------------
STAND_IN = textwrap.dedent('''
    import sys, http.server
    port = int(sys.argv[sys.argv.index("--port") + 1])
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"enabled": false}'
            self.send_response(200 if self.path == "/api/auth/config" else 404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *a):
            pass
    http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
''')


def _free_port():
    srv = make_server("127.0.0.1", 0, lambda e, s: [])
    port = srv.server_port
    srv.server_close()
    return port


def test_launcher_helpers():
    assert is_local("http://127.0.0.1:8000") and is_local("http://localhost") and is_local("http://[::1]:9")
    assert not is_local("https://photos.example.com")
    assert port_of("http://x:8123") == 8123 and port_of("https://x") == 443
    steps = launch_steps("py", 8123, auto_install=False)
    assert [s[0][1] for s in steps] == ["native_build.py", "manager.py"]
    assert steps[-1] == (["py", "manager.py", "--host", "127.0.0.1", "--port", "8123"], False)
    assert launch_steps("py", 1)[0] == (["py", "module_deps.py"], True)


def test_launcher_starts_and_stops_a_local_server(tmp_path):
    (tmp_path / "manager.py").write_text(STAND_IN)
    (tmp_path / "native_build.py").write_text("")
    url = "http://127.0.0.1:{}".format(_free_port())
    m = ServerManager(url, root=str(tmp_path), python=sys.executable, auto_install=False,
                      log_path=str(tmp_path / "log.txt"))
    assert not m.ensure(start=False) and m.state == "stopped"
    assert m.ensure(timeout=30) and m.state == "running" and m.owned
    other = ServerManager(url, root=str(tmp_path))
    assert other.ensure() and other.state == "attached" and not other.owned
    other.stop()                                     # not its server: left alone
    assert is_up(url)
    m.stop()
    deadline = time.time() + 10
    while is_up(url, timeout=0.5) and time.time() < deadline:
        time.sleep(0.2)
    assert not is_up(url) and m.state == "stopped" and not m.owned


def test_launcher_reports_a_crash(tmp_path):
    (tmp_path / "manager.py").write_text("import sys; sys.exit(3)")
    (tmp_path / "native_build.py").write_text("")
    m = ServerManager("http://127.0.0.1:{}".format(_free_port()), root=str(tmp_path),
                      python=sys.executable, auto_install=False, log_path=str(tmp_path / "log.txt"))
    assert not m.ensure(timeout=20)
    assert m.state == "failed" and "code 3" in m.message


def test_remote_server_is_never_started():
    m = ServerManager("http://192.0.2.1:9")
    assert not m.ensure() and m.state == "failed" and m.proc is None


def test_listen_address(app):
    la = app._listen_address
    assert la([], {}) == ("0.0.0.0", 8000)
    assert la(["--host", "127.0.0.1", "--port=8123"], {}) == ("127.0.0.1", 8123)
    assert la(["--no-bundle"], {"CIM_HOST": "::1", "CIM_PORT": "9000"}) == ("::1", 9000)


def test_launcher_waits_for_a_slow_start(tmp_path):
    """A big library on a slow disk re-indexes for minutes before the server answers: the
    launcher waits while the process runs (no fixed timeout) and reports its log line."""
    (tmp_path / "manager.py").write_text('import time, sys\nprint("indexing library...", flush=True)\n'
                                         "time.sleep(4)\n" + STAND_IN)
    (tmp_path / "native_build.py").write_text("")
    m = ServerManager("http://127.0.0.1:{}".format(_free_port()), root=str(tmp_path), python=sys.executable,
                      auto_install=False, log_path=str(tmp_path / "log.txt"))
    said = []
    try:
        assert m.ensure(on_progress=said.append) and m.state == "running"
        assert any("indexing library" in s for s in said)
    finally:
        m.stop()


# -- gallery geometry and navigation (desktop/layout.py) --------------------------------
def test_masonry_keeps_aspect_and_fills_the_shortest_column():
    m = layout.Masonry(130 * 3 + 8 * 2)            # three web-sized columns
    assert m.cols == 3 and m.col_w == 130
    tall, wide, sq, nxt = m.add(100, 200), m.add(200, 100), m.add(0, 0), m.add(100, 100)
    assert m.rects[tall][3] == 260 and m.rects[wide][3] == 65 and m.rects[sq][3] == 130
    # the 4th tile goes under the shortest column (the wide one), not below the tall one
    assert m.rects[nxt][0] == m.rects[wide][0] and m.rects[nxt][1] == 65 + 8
    assert m.hit(10, 10) == tall and m.hit(140, 80) == nxt and m.hit(135, 10) is None
    assert m.visible(0, 50) == [0, 1, 2] and m.visible(300, 400) == []
    assert layout.Masonry(100).cols == 1


def test_masonry_handles_a_long_listing():
    m = layout.Masonry(700)
    for i in range(20000):
        m.add(400 + i % 7 * 100, 300 + i % 5 * 120)
    top = m.total_height / 2
    shown = m.visible(top, top + 800)
    assert shown and all(m.rects[i][1] <= top + 800 and m.rects[i][1] + m.rects[i][3] >= top for i in shown)


def test_arrow_keys_and_shift_click():
    keys = ["a", "b", "c"]
    assert layout.step(keys, "b", "right") == "c" and layout.step(keys, "c", "right") is None
    assert layout.step(keys, "b", "left") == "a" and layout.step(keys, None, "right") == "a"
    assert layout.step(keys, "b", "home") == "a" and layout.step(keys, "a", "end") == "c"
    assert layout.step([], None, "right") is None
    assert layout.span(keys, "c", "a") == keys and layout.span(keys, None, "b") == ["b"]


def test_folders_without_files_show_their_subfolders():
    tree = {"count": 1, "total": 9, "children": [
        {"name": "trips", "path": "trips", "count": 0, "total": 8, "children": [
            {"name": "2024", "path": "trips/2024", "count": 8, "total": 8, "children": []}]}]}
    assert layout.recursive_for(tree, "trips", False)
    assert not layout.recursive_for(tree, "trips/2024", False) and layout.recursive_for(tree, "trips/2024", True)
    assert not layout.recursive_for(tree, "", True) and not layout.recursive_for(tree, "/", True)
    assert layout.crumbs("trips/2024") == [("All", ""), ("trips", "trips"), ("2024", "trips/2024")]


def test_desktop_strings_come_from_the_server_locales(client):
    """The desktop app's texts are the server's locales (GET /api/i18n, the page's
    CIM_I18N), the English standing in until they are read; a declared button that needs
    a listing scope names the scope by its banner's title."""
    d = client.get("/api/i18n").get_json()
    assert d["success"] and d["strings"]["module_ui.select_files"] and d["strings"]["desktop.loaded"]
    try:
        schema.set_strings({})
        assert schema.t("module_ui.select_files", "Select some files first.") == "Select some files first."
        schema.set_strings({"module_ui.select_files": "Erst Dateien waehlen.", "gallery.files.other": "{n} Dateien",
                            "module_ui.open_scope_first": "Erst {scope} oeffnen."})
        assert schema.button_body({"needs": "selection"})[1] == "Erst Dateien waehlen."
        assert schema.tn("gallery.files", 3, "1 file", "{n} files") == "3 Dateien"
        assert schema.tn("gallery.files", 1, "1 file", "{n} files") == "1 file"
        ui = {"panels": [{"id": "shelf_bar", "title": "Shelf", "where": {"kind": "scope", "arg": "shelf", "host": None}}]}
        assert schema.scope_args(ui) == ["shelf"]
        assert schema.button_body({"needs": "shelf"}, scopes={}, module_ui=ui) == (None, "Erst Shelf oeffnen.")
        assert schema.button_body({"needs": "shelf"}, scopes={"shelf": "a"}, module_ui=ui) == ({"shelf": "a"}, None)
        assert schema.panel_context({"x": 1}, "f.jpg", {"shelf": "a", "other": ""}) == \
            {"x": 1, "filename": "f.jpg", "shelf": "a"}
    finally:
        schema.set_strings(d["strings"])


def test_viewer_boxes_and_region_tags():
    assert layout.fit(200, 100, 400, 400) == (0, 100, 400, 200)
    pairs = layout.tag_list(["cat", "?dog"])
    assert pairs == [("cat", True), ("dog", False)] and layout.stored_tags(pairs) == ["cat", "?dog"]
    # emoji go; a symbol stays when the window's font has it (schema.has_glyph), else it goes
    assert schema.plain("\U0001F4DD Description") == "Description"
    assert schema.plain("\u2b07 Export") == ("\u2b07 Export" if schema.has_glyph("\u2b07") else "Export")

class _App:
    """! @brief What ViewerPane.draw_list reads of the desktop app; bg runs the job at once."""

    def __init__(self, regions):
        self.module_ui = {"client_services": [{"name": "overlay", "url": "/api/overlay", "items": "items"}]}
        self.calls = []
        self.client = SimpleNamespace(
            get=lambda path, **kw: self.calls.append(("GET", path)) or {"success": True, "items": []},
            post=lambda path, body: self.calls.append(("POST", body)) or {"success": True, "items": []})
        self.regions, self.region_idx, self.meta_for, self.regions_saved = regions, -1, None, "[]"

    def bg(self, fn, then=None, fail=None):
        r = fn()
        if then:
            then(r)


@pytest.mark.skipif(not HAVE_DPG, reason="dearpygui not installed")
def test_desktop_viewer_asks_only_when_the_drawing_changes(monkeypatch):
    """The desktop viewer asks for a file's saved state at once (GET), posts the regions
    only once they are edited, and never asks again for a selection change."""
    a = _App([{"cx": .5, "cy": .5, "w": .2, "h": .2, "class_name": "cat"}])
    v = dviewer.ViewerPane(a)
    monkeypatch.setattr(v, "set_providers", lambda p: None)
    v.key = "a b.jpg"
    v.draw_list()
    assert a.calls == [("GET", "/api/overlay/a%20b.jpg")]           # before the metadata arrived
    a.meta_for, a.regions_saved = "a b.jpg", json.dumps(a.regions, sort_keys=True)
    for idx in (0, -1, 0):
        a.region_idx = idx
        v.draw_list()
    assert len(a.calls) == 1, "the saved regions and the selection ask nothing"
    a.regions[0]["confirmed"] = False
    v.draw_list()
    v.draw_list()
    assert len(a.calls) == 2 and a.calls[1][0] == "POST"
    assert a.calls[1][1]["context"] == {"regions": a.regions} and "active" not in a.calls[1][1]["context"]
    v.forget()
    del a.regions[0]["confirmed"]
    v.draw_list()
    assert a.calls[-1][0] == "GET" and len(a.calls) == 3


@pytest.mark.skipif(not HAVE_DPG, reason="dearpygui not installed")
def test_desktop_viewer_draws_a_pose_skeleton(monkeypatch):
    """The pose module's overlay provider draws on the desktop with no code of its own:
    limbs as lines in the theme's accent3, keypoints as dots in accent2 faded by their
    visibility, a hidden keypoint left out; its layer toggle hides them."""
    kps = [{"x": .5, "y": .2, "v": .9}, {"x": .5, "y": .6, "v": .5}, {"x": .9, "y": .9, "v": .05}]
    items = [ov.normalize(i, "pose", 10) for i in
             sk.overlay_items({"edges": [[0, 1], [1, 2]], "people": [{"keypoints": kps}]})]
    a = _App([])
    a.client.get = lambda path, **kw: {"success": True, "items": items,
                                       "providers": [{"name": "pose", "label": "Skeleton", "layer": 10}]}
    calls = []
    fake = SimpleNamespace(
        delete_item=lambda *a, **k: None, get_value=lambda tag: True, draw_image=lambda *a, **k: None,
        does_item_exist=lambda tag: True,
        **{f"draw_{k}": (lambda kind: lambda *a, **kw: calls.append((kind, a, kw)))(k)
           for k in ("polyline", "polygon", "rectangle", "circle", "ellipse", "text")})
    monkeypatch.setattr(dviewer, "dpg", fake)
    v = dviewer.ViewerPane(a)
    monkeypatch.setattr(v, "set_providers", lambda p: None)
    v.key, v.tex, v.size, v.box = "p.jpg", "tex", (100, 100), (100, 100)
    v.draw()
    lines = [c for c in calls if c[0] == "polyline"]
    dots = [c for c in calls if c[0] == "circle"]
    assert len(lines) == 1 and lines[0][1][0] == [(50.0, 20.0), (50.0, 60.0)]
    assert lines[0][2]["color"] == (*schema.OVERLAY_TONES["accent3"], 128)
    assert [d[1][0] for d in dots] == [(50.0, 20.0), (50.0, 60.0)]
    assert [d[2]["fill"] for d in dots] == [(*schema.OVERLAY_TONES["accent2"], 230),
                                            (*schema.OVERLAY_TONES["accent2"], 128)]
    calls.clear()
    v.toggle_layer("pose", False)
    v.draw()
    assert calls == [], "the Skeleton layer toggle hides it"


# -- the portable release (portable.py) ------------------------------------------------
def test_release_names():
    assert portable.platform_tag("Linux", "x86_64") == "linux-x86_64"
    assert portable.platform_tag("Linux", "aarch64") == "linux-aarch64"
    assert portable.platform_tag("Windows", "AMD64") == "windows-x86_64"
    assert portable.archive_name("0.9.0", "windows-x86_64") == "CustomImageManager-v0.9.0-windows-x86_64.zip"
    assert portable.archive_name("v1.0", "linux-x86_64") == "CustomImageManager-v1.0-linux-x86_64.tar.gz"


def _release(path, fmt):
    files = {"CIM/manager.py": b"new", "CIM/media/a.jpg": b"x", "CIM/app_config.json": b"{}",
             "CIM/python/bin/python": b"py", "CIM/../evil": b"x", "CIM/venv/x": b"x"}
    if fmt == "zip":
        with zipfile.ZipFile(path, "w") as z:
            for n, b in files.items():
                z.writestr(n, b)
        return
    with tarfile.open(path, "w:gz") as t:
        for n, b in files.items():
            info = tarfile.TarInfo(n)
            info.size, info.mode = len(b), 0o755
            t.addfile(info, io.BytesIO(b))


@pytest.mark.parametrize("fmt", ["zip", "tar.gz"])
def test_update_keeps_the_library_and_stages_python(tmp_path, fmt):
    root = tmp_path / "install"
    (root / "media").mkdir(parents=True)
    (root / "media" / "a.jpg").write_bytes(b"mine")
    (root / "app_config.json").write_text('{"mine": 1}')
    (root / "manager.py").write_text("old")
    _release(str(tmp_path / ("r." + fmt)), fmt)
    n = portable.unpack_over(str(tmp_path / ("r." + fmt)), str(root))
    assert (root / "manager.py").read_text() == "new" and n == 2
    assert (root / "media" / "a.jpg").read_bytes() == b"mine"
    assert (root / "app_config.json").read_text() == '{"mine": 1}'
    assert (root / "python.new" / "bin" / "python").read_bytes() == b"py"
    assert not (tmp_path / "evil").exists() and not (root / "venv").exists()


def test_portable_is_told_apart_from_a_checkout(tmp_path):
    assert not portable.is_portable(str(tmp_path))
    (tmp_path / "python").mkdir()
    assert portable.is_portable(str(tmp_path))
    (tmp_path / ".git").mkdir()
    assert not portable.is_portable(str(tmp_path))


# -- the window itself, without a screen ------------------------------------------------
@pytest.fixture
def window(served, tmp_path, monkeypatch):
    """! @brief The desktop app's real window code against the test app, every widget built but no
    window on screen (no display or GPU needed)."""
    # ImportError too: a machine without X / GL libraries cannot load DearPyGui at all
    pytest.importorskip("dearpygui.dearpygui", exc_type=ImportError)
    import desktop.app as desktop_app
    monkeypatch.setattr(desktop_app, "CONFIG_PATH", str(tmp_path / "config.json"))
    d = desktop_app.Desktop(url=served, start_local=False)
    d.build(viewport=False)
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
        time.sleep(0.02)
    return False


def test_window_browses_navigates_and_saves(window, upload):
    d = window
    names = [upload("w{}.png".format(i), seed=40 + i, folder="deskui/inner") for i in range(3)]
    d.start()
    assert _until(d, lambda: d.client is not None and d.gallery.entries), "signed in and listed"
    d.gallery.set_folder("deskui")            # no files of its own: its subfolder's show
    assert _until(d, lambda: sorted(d.gallery.keys()) == sorted(names) and not d.gallery.loading)
    keys = d.gallery.keys()
    d.on_key(dpg.mvKey_Right)
    assert _until(d, lambda: d.current == keys[0] and d.meta_for == keys[0])
    d.on_key(dpg.mvKey_Right)
    assert _until(d, lambda: d.current == keys[1])
    d.on_key(dpg.mvKey_End)
    assert _until(d, lambda: d.current == keys[-1])
    d.on_key(dpg.mvKey_Home)
    assert _until(d, lambda: d.current == keys[0] and d.meta_for == keys[0])
    dpg.set_value("meta_desc", "ui-test description")
    d.controls.changed()
    stored = lambda: d.client.post("/api/metadata", {"action": "read", "filename": keys[0]})["metadata"]
    assert _until(d, lambda: dpg.get_value("save_indicator") == "saved", 15)
    assert stored()["description"] == "ui-test description"
    # tags are no core field: the desktop draws the tagging module's declared panel in the
    # editor, under the albums line, as the page draws its tag box (editor_fields) - no tab
    assert not dpg.does_item_exist("tag_add_input") and not dpg.does_item_exist("bulk_tag_input")
    assert "ctab_tagging_editor" not in d.controls.panel_views
    view = next(v for v in d.controls.strips if v.spec["id"] == "tagging_editor")
    assert not view.compact and dpg.get_item_parent(view.holder) in ("editor_fields", dpg.get_alias_id("editor_fields"))
    st, _g = view.forms["add"]
    st.fill({"tags": "ui-test, second"}, force=True)
    view.run_action("add", st.spec["actions"][0])
    tagged = lambda: {t["tag"] for t in d.client.get("/api/tagging/file", filename=keys[0])["tags"]}
    assert _until(d, lambda: {"general:ui-test", "general:second"} <= tagged(), 15)
    d.set_selection(set(keys[1:]))
    assert dpg.is_item_shown("bulk_bar") and dpg.get_value("bulk_count") == "2 selected"
    d.on_key(dpg.mvKey_Escape)
    assert not d.selected

def test_checks_field():
    opts = [{"value": "music", "label": "Music", "default": True}, {"value": "movies", "label": "Movies"}]
    spec = schema.field_spec({"key": "k", "kind": "checks", "value": {}, "options": opts})
    assert spec["kind"] == "checks" and spec["value"] == ["music"]          # each option's default
    spec = schema.field_spec({"key": "k", "kind": "checks", "value": {"music": False, "movies": True},
                              "options": opts})
    assert spec["value"] == ["movies"]
    assert schema.coerce(spec, ["movies", "music"]) == ["movies", "music"]


def test_callback_defaults_survive_dispatch():
    """`lambda s, a, u=i` (the loop-variable idiom) keeps i: dpg's own run_callbacks
    filled u with user_data (None), so removing a tag raised TypeError."""
    app = pytest.importorskip("desktop.app")
    got = []
    app.run_callbacks([
        (lambda s, a, u=7: got.append(u), "btn", None, None),
        (lambda s, a, u: got.append(u), "chk", True, "music"),
        (lambda s, a: got.append(a), "inp", "text", None),
        (lambda *_: got.append(len(_)), "x", 1, 2),
        (lambda: got.append("none"), "x", 1, 2),
        (None, "x", 1, 2),
    ])
    assert got == [7, "music", "text", 3, "none"]


# -- pairing: never over plain HTTP ----------------------------------------------------------
@pytest.fixture
def plain_remote(window, monkeypatch):
    """! @brief Make the test server look like another machine on plain HTTP, with one-click
    pairing stubbed (the real exchange needs a second machine)."""
    import upload as upload_mod
    from desktop import route
    calls = []
    state = {"plain": True}
    monkeypatch.setattr(upload_mod, "plain_http_warning", lambda url: "plain" if state["plain"] else "")
    monkeypatch.setattr(route, "pair_with_server",
                        lambda client, path, name="": calls.append(client) or {"note": ""})
    monkeypatch.setattr(window, "show_check_words", lambda note="": None)
    return calls, state


def _confirm_button(label):
    for child in dpg.get_item_children("confirm_win", 1) or []:
        for item in dpg.get_item_children(child, 1) or [child]:
            if dpg.get_item_label(item) == label:
                return dpg.get_item_callback(item)
    raise AssertionError("no button " + label)


def test_plain_http_asks_before_the_password_is_sent(window, plain_remote):
    d = window
    dpg.set_value("lg_pass", "secret")
    d.start()
    assert _until(d, lambda: dpg.does_item_exist("confirm_win")), "asked before signing in"
    assert d.client is None, "the password was not sent"
    _confirm_button("Pair by code")()
    assert dpg.get_value("lg_code_node") and dpg.is_item_shown("lg_link_mine")
    assert dpg.get_value("lg_link_mine").startswith("fs1."), "this app's code, to paste in the web app"
    assert d.client is None and not plain_remote[0], "no pairing over the plain-HTTP connection"


def test_sign_in_anyway_is_remembered(window, plain_remote):
    d = window
    dpg.set_value("lg_pass", "secret")
    d.start()
    assert _until(d, lambda: dpg.does_item_exist("confirm_win"))
    _confirm_button("Sign in anyway")()
    assert _until(d, lambda: d.client is not None and not dpg.is_item_shown("login"))
    assert d.url in d.cfg["plain_http_ok"]


def test_one_click_pairing_is_refused_over_plain_http(window, plain_remote):
    d = window
    calls, state = plain_remote
    d.cfg["plain_http_ok"] = [dpg.get_value("lg_url").strip().rstrip("/")]
    d.start()
    assert _until(d, lambda: d.client is not None and not dpg.is_item_shown("login"))
    d.pair_from_app()
    for _ in range(20):
        d.pump(); time.sleep(0.02)
    assert not calls, "plain HTTP: pair by code instead"
    state["plain"] = False                     # HTTPS, the link, or this machine
    d.modules = {}                             # the library's list not (yet) there: asked fresh
    d.pair_from_app()
    # the stub runs on the worker; what pairing saves happens after, on the window's loop
    assert _until(d, lambda: d.url in d.cfg.get("link_always", [])), \
        "paired (the server said both modules are on): this server uses the link from now on"
    assert calls

def test_window_draws_declared_panels(window):
    """Declared panels (host.add_panel) are drawn from /api/module_ui alone: a dialog a
    declared button opens, a Settings page, and a left tab - their views read and their
    forms filled from them."""
    d = window
    d.start()
    assert _until(d, lambda: d.client is not None and schema.panel(d.module_ui, "fetch"))
    assert any(b.get("opens") == "fetch" for b in schema.buttons_for(d.module_ui, ("header_tools",)))
    view = d.open_panel("fetch")
    st = view.forms["add"][0]
    assert _until(d, lambda: st.options.get("fetchers")), "the view's options reached the form"
    assert _until(d, lambda: "_for" in st.vals), "fields_url answered on the first draw"
    assert d.open_panel("no_such_panel") is None
    # the same declaration as a left tab: drawn into the left tab bar and refreshed on show
    spec = dict(schema.panel(d.module_ui, "fetch_watch"), id="kit_left", where={"kind": "left", "arg": None})
    d.module_ui["panels"].append(spec)
    d.gallery.build_panel_tabs()
    assert dpg.does_item_exist("ltab_kit_left")
    pv = d.gallery.panel_views["ltab_kit_left"]
    d.gallery.on_tab("ltab_kit_left")
    assert _until(d, lambda: len(dpg.get_item_children(pv.status[0][1], 1) or []) > 0), "view drawn"
    # a Settings page holding a panel
    d.open_settings()
    assert _until(d, lambda: any(p["id"] == "fetch_watch" for p in getattr(d, "pages", [])))
    d.show_page("fetch_watch")
    assert "fetch_watch" in [p["id"] for p in d.pages if p.get("panels")]
    # a secret's box: empty whatever is saved, sends what is typed, Remove sends ""
    sink = {}
    with dpg.window() as win:
        d.render_field(schema.field_spec({"key": "k", "label": "K", "kind": "password", "value": "", "is_set": True}),
                       win, sink)
    every, todo = [], [win]
    while todo:
        kids = [i for slot in dpg.get_item_children(todo.pop()).values() for i in slot]
        every += kids
        todo += kids
    box = next(i for i in every if "InputText" in dpg.get_item_type(i))
    remove = next(i for i in every if "Button" in dpg.get_item_type(i))
    assert dpg.get_value(box) == "" and dpg.get_item_configuration(box)["password"] and sink == {}
    dpg.get_item_callback(box)(box, "new")
    assert sink == {"k": "new"}
    dpg.get_item_callback(box)(box, "")
    assert sink == {}, "typed and erased: the saved one stays"
    dpg.get_item_callback(remove)()
    assert sink == {"k": ""}
    dpg.delete_item(win)

def test_window_draws_the_overlay(window):
    """The viewer draws the core overlay's draw list (the "overlay" client service) for the
    regions it holds (edited, not saved: they are posted; the selection is not, it is
    highlighted here), clicks hit-test its items, and nothing is drawn while no module
    registers a provider."""
    d = window
    d.start()
    assert _until(d, lambda: d.client is not None and d.module_ui.get("client_services") is not None)
    if not schema.client_service(d.module_ui, "overlay"):
        pytest.skip("no module registers an overlay provider (the boxes module is off)")
    d.viewer.key = d.meta_for = "deskui/none.png"
    d.regions_saved = "[]"
    d.regions = [{"class_name": "cat", "cx": .5, "cy": .5, "w": .4, "h": .4, "confirmed": False},
                 {"class_name": "ship", "cx": .2, "cy": .2, "w": .2, "h": .2, "confirmed": True,
                  "obb": [[.1, .2], [.2, .1], [.3, .2], [.2, .3]]}]
    d.region_idx = 0
    mine = lambda: [i for i in d.viewer.draw_list() if i.get("region") is not None]
    assert _until(d, lambda: mine() and mine()[0].get("tone") == "warn")
    a, b = mine()
    assert a["line"] == "normal" and a["hover"] == "cat (?)" and a["shape"] == "rect"
    assert b["tone"] == "accent" and b["line"] == "normal" and b["shape"] == "polygon"
    v = d.viewer                                     # drawn: closed polylines, badges with text
    v.tex, v.size, v.box = dpg.add_static_texture(1, 1, [1, 1, 1, 1], parent="texreg"), (1, 1), (100, 100)
    dpg.set_value("toggle_regions", True)
    v.draw()
    kinds = [dpg.get_item_type(i).split("::")[-1] for i in dpg.get_item_children("media_boxes", 2)]
    assert "mvDrawPolyline" in kinds and kinds.count("mvDrawText") == 3      # "1?", its hover caption, "2"
    asked = v._ov_want
    d.region_idx = 1                                 # selecting another region asks nothing
    v.draw_list()
    assert v._ov_want == asked and v._ov_got == asked
    assert schema.STRINGS.get("viewer.layers_title"), "the server's strings were read"
    # a toggle per provider the reply listed (pose and trainer register one too), none for one
    toggles = [k for k in dpg.get_item_children("overlay_layers", 1) if dpg.get_item_type(k).endswith("mvCheckbox")]
    assert len(toggles) == (len(v.providers) if len(v.providers) > 1 else 0)
    v.set_providers([{"name": a["provider"], "label": "Boxes"}, {"name": "pose", "label": "Pose"}])
    checks = [k for k in dpg.get_item_children("overlay_layers", 1) if dpg.get_item_type(k).endswith("mvCheckbox")]
    assert [dpg.get_item_label(k) for k in checks] == ["Boxes", "Pose"]
    v.toggle_layer(a["provider"], False)             # a layer toggle
    v.draw()
    assert not dpg.get_item_children("media_boxes", 2)
    v.toggle_layer(a["provider"], True)
    v.set_providers([{"name": a["provider"], "label": "Boxes"}])
    assert not dpg.get_item_children("overlay_layers", 1)
    d.regions[0]["confirmed"] = True                 # an edit: asked again
    assert _until(d, lambda: mine()[0].get("tone") == "accent")
    d.module_ui = dict(d.module_ui, client_services=[])
    assert d.viewer.draw_list() == []


def test_window_draws_a_form_in_columns(window):
    """A form declared with columns= (API keys' permissions): its groups dealt into a
    table of that many columns, the head fields and buttons above it, every field still
    bound to the form's values."""
    d = window
    d.start()
    assert _until(d, lambda: d.client is not None and schema.panel(d.module_ui, "fetch"))
    f = lambda k, g=None: {"key": k, "label": k, "kind": "select", "default": "", "help": None,
                           "placeholder": None, "options": [["", "-"], ["read", "Read"]],
                           "options_from": None, "show": [], "group": g}
    spec = {"id": "cols_dlg", "title": "Cols", "place": "dialog", "where": {"kind": "dialog", "arg": None},
            "feature": None, "module_id": "t", "order": 1, "blocks": [
                {"type": "form", "id": "k", "title": None, "fields_url": None, "depends": [], "columns": 2,
                 "fields": [dict(f("name"), kind="text", options=[]), f("p1", "A"), f("p2", "A"), f("p3", "B")],
                 "actions": [{"id": "make", "label": "Create", "url": "/api/none"}]}]}
    d.module_ui["panels"].append(spec)
    view = d.open_panel("cols_dlg")
    st, g = view.forms["k"]
    kids = dpg.get_item_children(g, 1) or []
    tables = [k for k in kids if dpg.get_item_type(k).endswith("mvTable")]
    assert len(tables) == 1
    assert len(dpg.get_item_children(tables[0], 0) or []) == 2, "two columns"
    view.changed("k", "p3", "read")
    assert st.values()["p3"] == "read"


def test_window_gallery_view_switcher(window):
    """The modules' gallery views (add_gallery_view: archive, favorites, trash) are a
    switcher beside Select all: picking one lists its route in the same grid, and the
    bulk bar keeps the buttons declared for that view."""
    d = window
    d.start()
    assert _until(d, lambda: d.client is not None and d.module_ui.get("gallery_views"))
    g = d.gallery
    labels = dpg.get_item_configuration("gallery_view_combo")["items"]
    assert labels[0] == "Gallery" and len(labels) == 1 + len(d.module_ui["gallery_views"])
    vid = d.module_ui["gallery_views"][0]["id"]
    g.set_view(vid)
    assert g.list_url() == schema.gallery_view(d.module_ui, vid)["url"]
    assert _until(d, lambda: not g.loading), "the view's listing came back"
    shown = {dpg.get_item_label(b) for grp in dpg.get_item_children("gallery_bulk", 1) or []
             for b in dpg.get_item_children(grp, 1) or []}
    # as the window labels them: in a fallback font when the main one lacks a symbol
    want = {schema.button_label(b)[0] for b in schema.buttons_for(d.module_ui, ("gallery_bulk", "gallery_tools"),
                                                                    needs="selection", view=vid)}
    assert want <= shown
    g.set_view("grid")
    assert g.list_url() == "/api/list"


def test_window_view_strips_drawers_and_tabs(window):
    """The pieces the module tabs needed, drawn here too: a gallery view's strip above the
    grid (the archive's counts and Pack now), a drawer at the right edge that the same
    opener closes, and a view's tabs in a tab bar."""
    d = window
    d.start()
    assert _until(d, lambda: d.client is not None and d.module_ui.get("gallery_views"))
    g = d.gallery
    vid = next(p["where"]["arg"] for p in d.module_ui["panels"] if p["where"]["kind"] == "view")
    g.set_view(vid)
    assert g.view_strips and _until(d, lambda: len(dpg.get_item_children("gallery_view_strips", 1) or []) > 0)
    g.set_view("grid")
    assert not (dpg.get_item_children("gallery_view_strips", 1) or [])
    spec = {"id": "dr_test", "title": "Drawer", "place": "drawer", "where": {"kind": "drawer", "arg": None},
            "feature": None, "module_id": "t", "order": 1, "blocks": [{"type": "text", "id": "x", "text": "hi"}]}
    d.module_ui["panels"].append(spec)
    v = d.open_panel("dr_test", {"scope": "album"})
    assert v is not None and dpg.get_item_pos(v.parent)[0] > 0
    assert d.open_panel("dr_test", {"scope": "file"}) is v and v.extra == {"scope": "file"}
    assert d.open_panel("dr_test", {"scope": "file"}) is None and not dpg.does_item_exist(v.parent)
    with dpg.window(tag="tabs_probe"):
        pass
    dpanels.draw_blocks(d, "tabs_probe", schema.view_blocks(
        {"tabs": [{"id": "a", "label": "A", "view": {"lines": ["x"]}}, {"id": "b", "label": "B", "view": {}}]})["blocks"],
        tabs={"open": "b"})
    bars = [k for k in dpg.get_item_children("tabs_probe", 1) if dpg.get_item_type(k).endswith("mvTabBar")]
    assert bars and dpg.get_item_user_data(dpg.get_value(bars[0])) == "b"
    dpg.delete_item("tabs_probe")


def test_window_draws_tile_captions(window):
    """A module entry's caption lines (a trash item's name, date and size) are drawn on its
    tile; its buttons are noted there and come up on a right click."""
    d = window
    d.start()
    assert _until(d, lambda: d.client is not None)
    d.gallery.show_files([{"filename": "trash/1a/x.jpg", "kind": "trashed", "width": 40, "height": 40, "tags": [],
                           "caption": ["x.jpg", "2026-12-01 - 4 KB"],
                           "actions": [{"label": "Restore", "url": "/api/trash/restore", "body": {"ids": ["1a"]}}]}])
    assert _until(d, lambda: not d.gallery.dirty)
    texts = [dpg.get_item_configuration(t).get("text") for t in dpg.get_item_children("grid_tiles", 2) or []]
    assert "x.jpg" in texts and any(str(t).startswith("right click: Restore") for t in texts)


def test_window_draws_the_albums_panels(window, upload):
    """The albums module's UI is declared (add_panel), never named here: its left tab,
    the open album's banner over the grid (a row action's scope= opens the album), the
    editor's strip and the bulk bar's dialog button are drawn from /api/module_ui."""
    d = window
    d.start()
    assert _until(d, lambda: d.client is not None and d.module_ui.get("panels") is not None)
    tab = schema.panel(d.module_ui, "albums")
    if tab is None:
        pytest.skip("the albums module is off")
    assert not dpg.does_item_exist("tab_albums") and not dpg.does_item_exist("album_pick")
    rel = upload("desk_alb.png", seed=71, folder="deskalb")
    view = d.gallery.panel_views["ltab_albums"]
    st, _g = view.forms["new"]
    st.fill({"name": "DeskAlb"}, force=True)
    view.run_action("new", st.spec["actions"][0])
    titles = lambda: [dpg.get_value(t) for g in [view.status[0][1]]
                      for t in _texts(g)]
    assert _until(d, lambda: "DeskAlb" in titles()), "the list read again after Create"
    d.client.post("/api/albums/add", {"album": "DeskAlb", "files": [rel]})
    view.row_action({"label": "Open", "scope": {"album": "DeskAlb"}})
    assert d.gallery.scopes == {"album": "DeskAlb"} and dpg.is_item_shown("scope_bar_album")
    assert not dpg.is_item_shown("folder_crumbs")
    bar = d.gallery.scope_strips[0]
    assert bar.scope_strip and bar.spec["id"] == "album_bar"
    assert _until(d, lambda: d.gallery.reorder is not None), "the banner's view allows a dragged order"
    assert _until(d, lambda: [schema.entry_key(e) for e in d.gallery.entries] == [rel])
    assert any(s.spec["id"] == "album_file" for s in d.controls.strips)
    assert any(b["id"] == "album_add" for b in schema.buttons_for(d.module_ui, ("bulk_primary",), needs="selection"))
    d.set_selection({rel})
    dlg = d.open_button_panel(next(b for b in d.module_ui["buttons"] if b["id"] == "album_add"))
    assert dlg is not None and dlg.extra == {"filenames": [rel]}
    body, err = schema.button_body({"needs": "album"}, scopes={}, module_ui=d.module_ui)
    assert body is None and schema.scope_title(d.module_ui, "album") in err
    d.gallery.set_scope("album", "")
    assert not dpg.is_item_shown("scope_bar_album") and d.gallery.reorder is None and d.gallery.scopes == {}
    d.client.post("/api/albums/delete", {"name": "DeskAlb"})


def _texts(item):
    """! @brief Every text widget's tag under a DearPyGui item."""
    out = []
    for k in dpg.get_item_children(item, 1) or []:
        if dpg.get_item_type(k).endswith("mvText"):
            out.append(k)
        out += _texts(k)
    return out


# -- the look: palette, scheme and layout from /api/theme (desktop/theme.py) -----------------
def test_desktop_look_follows_the_servers_palette_scheme_and_layout(client):
    """The window is coloured by the palette the user picked (its ramps, the same data the
    page's CSS is made from), the light scheme inverts the page colours but keeps the
    buttons' dark fills, and every layout tells the desktop what it shows."""
    from desktop import theme
    payload = client.get("/api/theme").get_json()
    pals = {p["id"]: p for p in payload["themes"]["palette"]}
    assert {"blue", "purple", "orange"} <= set(pals)
    for pid, pal in pals.items():
        look = theme.Look(dict(payload, selected={"palette": pid, "scheme": "dark", "layout": "advanced"}))
        assert look.ui()["accent"] == theme.rgb(pal["ramps"]["accent"][5]), pid
        assert look.variant("primary")[0] == theme.rgb(pal["ramps"]["accent"][7]), pid
    purple = dict(payload, selected={"palette": "purple", "scheme": "light", "layout": "advanced"})
    light = theme.Look(purple)
    assert light.ui()["window"] == theme.rgb(theme.DEFAULT_RAMPS["gray"][1]), "a light page"
    assert light.variant("primary")[0] == theme.rgb(pals["purple"]["ramps"]["accent"][7]), "dark fills"
    layouts = {t["id"]: t for t in payload["themes"]["layout"]}
    assert all("desktop" in t for t in layouts.values()), "every layout has a desktop spec"
    simple = theme.Look(dict(payload, selected={"palette": "blue", "layout": "simple"}))
    assert simple.gallery_only and simple.hidden("upload") and not simple.tab_shown("review")
    assert simple.tab_shown("gallery") and not simple.tab_shown("movies")
    adv = theme.Look(dict(payload, selected={"palette": "blue", "layout": "advanced"}))
    assert not adv.gallery_only and adv.tab_shown("movies") and adv.tab_shown("review")
    assert theme.Look(None).ui()["accent"] == theme.rgb(theme.DEFAULT_RAMPS["accent"][5]), "no theming module"


def test_layout_desktop_spec_is_checked():
    from modules.theming.module import check_desktop
    assert check_desktop({"columns": "gallery", "hide": ["upload"], "scale": 9}) == \
        {"columns": "gallery", "hide": ["upload"], "scale": 1.5}
    for bad in ({"columns": "two"}, {"hide": ["everything"]}, {"colour": "red"}):
        with pytest.raises(ValueError):
            check_desktop(bad)


# -- which tabs show (the page's media modes and left-tab claims) -----------------------------
def test_controls_tabs_follow_the_open_file_and_the_left_tab(client):
    """A picture shows the Editor, the metadata tabs and the always-on tabs, never a mode
    tab (Book, Track, Person, Trainer...); a file of a kind a mode tab names, or the left
    tab that claims it, shows that one and hides EXIF / IPTC / XMP. A desktop panel standing
    for a pane (register_controls_pane(desktop=)) follows the pane's rule."""
    ui = client.get("/api/module_ui").get_json()
    modes = schema.controls_modes(ui)
    tabs = [t["id"] for t in ui["controls_tabs"]] + [p["id"] for p in schema.panels_at(ui, "controls")]
    mode_tabs = {t for t in tabs if modes.get(t, {}).get("mode")}
    assert mode_tabs, "the test app has mode tabs"
    picture = {p["id"] for p in ui["panels"] if "image" in p["kinds"]}
    assert {"exif", "iptc", "xmp"} <= picture
    for t in tabs:
        assert schema.controls_tab_shown(t, modes, None, "image") == (t not in mode_tabs), t
    claims = {lt["controls_tab"]: lt["id"] for lt in ui["left_tabs"] if lt.get("controls_tab")}
    for pane, left in claims.items():
        shown = {t for t in tabs if schema.controls_tab_shown(t, modes, pane, "image")}
        assert pane in shown or any(modes.get(t, {}).get("pane") == pane for t in shown), left
        assert not shown & picture, left
    lens = schema.controls_modes({"panels": [{"id": "lens", "kinds": ["image"]}]})
    assert [schema.controls_tab_shown("lens", lens, None, k) for k in ("image", None, "video", "book")] == \
        [True, True, False, False]
    for t in ui["controls_tabs"]:
        for kind in t.get("kinds") or ():
            assert schema.controls_tab_shown(t["id"], modes, None, kind), (t["id"], kind)
    assert "tagging_editor" not in tabs, "tags are a field of the editor, not a tab"


def test_left_tabs_are_every_declared_tab(client):
    ui = client.get("/api/module_ui").get_json()
    order = [m["id"] for m in client.get("/api/modules").get_json()["modules"]]
    got = schema.left_tabs(ui, order)
    assert {t["id"] for t in got} == {t["id"] for t in ui["left_tabs"]} | {p["id"] for p in schema.panels_at(ui, "left")}
    rank = {m: i for i, m in enumerate(order)}
    assert [rank.get(t["module_id"], len(rank)) for t in got] == sorted(rank.get(t["module_id"], len(rank))
                                                                       for t in got)
    assert schema.compact_count(950) == "950" and schema.compact_count(1100) == "1.1k" \
        and schema.compact_count(12500) == "12k" and schema.compact_count(3_400_000) == "3.4M"


# -- modules' own desktop code (desktop/extensions.py) ------------------------------------------
def test_module_desktop_code_loads_for_enabled_modules_only(tmp_path):
    from desktop import extensions
    d = tmp_path / "modules" / "mapx" / "desktop"
    d.mkdir(parents=True)
    (d / "pane.py").write_text("def register(ext):\n    ext.left_tab('mapx', lambda app, parent: None)\n"
                               "    ext.controls_tab('mapx_edit', lambda app, parent: None)\n")
    bad = tmp_path / "modules" / "broken" / "desktop"
    bad.mkdir(parents=True)
    (bad / "x.py").write_text("def register(ext):\n    raise RuntimeError('boom')\n")
    r = extensions.Registry(str(tmp_path)).load(["mapx", "broken", "absent"])
    assert r.has_left("mapx") and r.has_controls("mapx_edit") and r.left["mapx"][0] == "mapx"
    assert list(r.errors) == ["cim_desktop_ext.broken.x"] and "boom" in r.errors["cim_desktop_ext.broken.x"]
    assert not extensions.Registry(str(tmp_path)).load(["broken"]).has_left("mapx"), "off: not loaded"


def test_module_desktop_code_only_from_a_trusted_encrypted_link_or_this_install():
    """The server's code runs only over the encrypted link, a server on this machine gets
    this install's own files, any other server none; the user's switch turns both off."""
    from desktop import extensions as x
    assert x.policy(linked=True, local=False, trusted=True) == x.SERVER
    assert x.policy(linked=True, local=False, trusted=False) is None, "linked, but untrusted"
    assert x.policy(linked=False, local=True, trusted=True) == x.LOCAL
    assert x.policy(linked=False, local=True, trusted=False) is None
    assert x.policy(linked=False, local=False, trusted=True) is None, "plain link to another machine"


def test_module_desktop_code_from_the_server_checks_each_file(tmp_path):
    import hashlib
    from desktop import extensions
    good = "def register(ext):\n    ext.left_tab('srv', lambda app, parent: None)\n"
    evil = "def register(ext):\n    ext.left_tab('evil', lambda app, parent: None)\n"
    sha = lambda t: hashlib.sha256(t.encode()).hexdigest()
    files = [{"module": "srv", "name": "pane.py", "source": good, "sha256": sha(good)},
             {"module": "srv", "name": "evil.py", "source": evil, "sha256": sha(good)},       # tampered
             {"module": "off", "name": "x.py", "source": evil, "sha256": sha(evil)},          # not enabled
             {"module": "srv", "name": "../up.py", "source": evil, "sha256": sha(evil)}]      # bad name
    r = extensions.Registry(str(tmp_path)).load(["srv"], sources=files)
    assert r.has_left("srv") and not r.has_left("evil")
    assert r.loaded == ["cim_desktop_ext.srv.pane"]
    assert "checksum" in r.errors["cim_desktop_ext.srv.evil"]
    assert not r.unload().has_left("srv"), "untrusted: nothing registered"


def test_server_hands_out_enabled_modules_desktop_code(client):
    import hashlib
    d = client.get("/api/desktop_code").get_json()
    assert d["success"]
    by = {(f["module"], f["name"]): f for f in d["files"]}
    assert ("panorama", "pano.py") in by
    f = by[("panorama", "pano.py")]
    assert f["sha256"] == hashlib.sha256(f["source"].encode()).hexdigest()
    with open(os.path.join(ROOT, "modules", "panorama", "desktop", "pano.py"), encoding="utf-8") as fh:
        assert fh.read() == f["source"]


# -- the window, per module ------------------------------------------------------------------------
def test_window_draws_every_modules_tabs(window, upload):
    """Every module's declared tabs are in the window: each left tab (a panel, the module's
    desktop code, its declared desktop panel, else the web offer) and Review; each controls
    tab. Only panes still listed as web-only debt (test_module_ui_kit.CUSTOM_UI_DEBT) may
    fall back to the web offer, and the Simple layout keeps only its own tabs."""
    from desktop.gallery import WebOffer
    from test_module_ui_kit import CUSTOM_UI_DEBT
    d = window
    upload("layout pic.png", seed=71, folder="desklayout")
    d.start()
    assert _until(d, lambda: d.client is not None and d.module_ui.get("left_tabs") is not None
                  and dpg.does_item_exist("ltab_review"))
    for t in schema.left_tabs(d.module_ui, list(d.modules)):
        tag = "ltab_" + t["id"]
        assert dpg.does_item_exist(tag), t["id"]
        view = d.gallery.panel_views[tag]
        if isinstance(view, WebOffer):
            assert "left pane" in CUSTOM_UI_DEBT.get(t["module_id"], ()), \
                "{}: a left tab with no desktop version that the debt list does not name".format(t["id"])
        if t.get("group") == "tools":
            assert not dpg.is_item_shown(tag), "a tools tab sits under More"
            d.gallery.select_tab(tag)
            assert dpg.is_item_shown(tag) and d.left_tab == t["id"]
            d.gallery.select_tab("tab_gallery")
            assert not dpg.is_item_shown(tag)
    for t in d.module_ui["controls_tabs"]:
        covered = t.get("desktop") and schema.panel(d.module_ui, t["desktop"])
        assert dpg.does_item_exist("ctab_" + (t["desktop"] if covered else t["id"])), t["id"]
    # the Simple layout: its tabs only, the gallery fills the window, a file opens over it
    payload = d.client.get("/api/theme")
    d.apply_look(dict(payload, selected=dict(payload["selected"], layout="simple")))
    d.gallery.build_panel_tabs()
    assert not dpg.does_item_exist("ltab_review") and d.look.gallery_only
    assert dpg.is_item_shown("left_pane") and not dpg.is_item_shown("editor_region")
    d.gallery.load()
    assert _until(d, lambda: d.gallery.keys())
    d.open_file(d.gallery.keys()[0])
    assert d.viewing and dpg.is_item_shown("editor_region") and not dpg.is_item_shown("left_pane")
    # the Simple layout's own desktop code (modules/simple_theme/desktop): prev / next, the people
    # beside the picture, and Meta is the read-only description / tags / albums, not the editor
    assert d.layout_for == "simple" and dpg.is_item_shown("viewer_side") and dpg.does_item_exist("sv_pos")
    d.toggle_meta()
    assert dpg.is_item_shown("sv_meta_simple") and not dpg.is_item_shown("controls_pane")
    d.on_key(dpg.mvKey_Escape)
    assert not d.viewing and dpg.is_item_shown("left_pane")
    # Intermediate: the tabs in a column down the left, Meta shows the editor beside the picture
    d.apply_look(dict(payload, selected=dict(payload["selected"], layout="intermediate")))
    assert d.layout_for == "intermediate"
    assert dpg.is_item_shown("left_side") and not dpg.is_item_shown("left_tabs")
    labels = [dpg.get_item_label(i) for i in dpg.get_item_children("left_side", 1) or []]
    assert labels and labels[0].strip() == dpg.get_item_label("tab_gallery")
    d.open_file(d.gallery.keys()[0])
    d.toggle_meta()
    assert dpg.is_item_shown("controls_pane") and dpg.is_item_shown("controls_tab_main")
    d.apply_look(dict(payload, selected=dict(payload["selected"], layout="advanced")))
    assert d.layout_obj is None and dpg.is_item_shown("left_tabs") and not dpg.is_item_shown("left_side")


def test_window_pairing_words_leave_with_the_dialog(window, monkeypatch):
    """The check words show in their dialog only: the status bar never holds them, and a
    status message clears by itself."""
    from desktop import route
    d = window
    monkeypatch.setattr(route, "words", lambda path: ["apple", "river", "stone", "cloud"])
    d.show_check_words()
    assert "APPLE" in dpg.get_value("check_words_text")
    assert "apple" not in (dpg.get_value("sb_msg") or "").lower()
    d.notify("hello")
    assert dpg.get_value("sb_msg").endswith("hello")
    d.timers = [(0, s, fn) for _, s, fn in d.timers]      # every timer due now
    d.pump()
    assert dpg.get_value("sb_msg") == ""


@pytest.mark.skipif(not HAVE_DPG, reason="dearpygui not installed")
def test_panorama_desktop_view_projects_the_sphere():
    """The panorama module's desktop 360 view (modules/panorama/desktop/pano.py) looks at the
    part of the equirectangular picture its heading points to, and leaves the part a partial
    sphere does not cover black."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("pano_desk", os.path.join(ROOT, "modules", "panorama", "desktop",
                                                                            "pano.py"))
    pano = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pano)
    src = np.zeros((100, 200, 4), np.uint8)
    src[..., 3] = 255
    src[:, :50, 0] = 255           # lon -180..-90: red
    src[:, 50:100, 1] = 255        # lon -90..0: green
    src[:, 100:150, 2] = 255       # lon 0..90: blue
    centre = lambda out: out.reshape(20, 40, 4)[10, 20]
    assert centre(pano.render(src, 45, 0, 60, 40, 20))[2] == 1.0, "heading 45: the blue quarter"
    assert centre(pano.render(src, -45, 0, 60, 40, 20))[1] == 1.0, "heading -45: the green quarter"
    part = {"full_w": 400, "full_h": 200, "crop_w": 200, "crop_h": 100, "crop_left": 0, "crop_top": 50}
    out = pano.render(src, 135, 0, 60, 40, 20, pano=part).reshape(20, 40, 4)
    assert out[10, 20, :3].sum() == 0, "outside the covered part: black"


def test_labels_fit_the_window_font_and_stars_are_drawn():
    """Dear PyGui has one font per item and no merging: a label goes to the first loaded font
    that has all of it (a fallback such as Segoe UI Symbol keeps "\u2605 Rate" whole); only
    when none has a symbol does it become a plain stand-in ("*"), a label of only such
    symbols takes its title's start, and the star rating is drawn, not a glyph."""
    import glob
    from desktop import schema
    dejavu = next(iter(glob.glob("/usr/share/fonts/**/DejaVuSans.ttf", recursive=True)), None)
    lib = next(iter(glob.glob("/usr/share/fonts/**/LiberationSans-Regular.ttf", recursive=True)), None)
    try:
        if lib:
            schema.set_fonts([lib])                              # no star, no fallback
            assert not schema.has_glyph("\u2605")
            assert schema.fit_text("\u2605 Rate") == ("* Rate", 0)
            assert schema.button_label({"label": "\u21ba", "title": "Rotate left (lossless)"}) == ("Rotate left", 0)
            if dejavu:
                schema.set_fonts([lib, dejavu])                  # a fallback that has the star
                assert schema.fit_text("\u2605 Rate") == ("\u2605 Rate", 1), "the fallback font, symbol kept"
                assert schema.fit_text("Clear") == ("Clear", 0), "the window's font when it can"
                assert schema.button_label({"label": "\u21ba", "title": "Rotate left"}) == ("\u21ba", 1)
                assert schema.plain("\u2605 Rate") == "* Rate", "text drawn without a font of its own"
        schema.set_fonts([])                                     # Dear PyGui's own font: Latin-1 only
        assert schema.fit_text("\u2605 Rate") == ("* Rate", 0) and schema.plain("caf\u00e9") == "caf\u00e9"
        assert schema.fit_text("\U0001F504 Sync") == ("Sync", 0), "emoji: no font here draws them"
        assert schema.tile_badges({"r": "\u2605\u2605"}, [{"field": "r", "text": "{value}"}]) == ["\u2605\u2605"]
    finally:
        schema.set_fonts([])
    states = schema.star_states({"value": 3.5, "max": 5})
    assert [s for _i, s in states] == ["on", "on", "on", "half", "off"]
    assert [s for _i, s in schema.star_states({"value": None})] == ["off"] * 5
    v = schema.view_blocks({"view": {"lines": ["Q"], "stars": {"value": 2, "max": 5, "url": "/r", "keys": True}}})
    assert ("stars", {"value": 2, "max": 5, "url": "/r", "keys": True}) in v["blocks"]
    src = open(os.path.join(ROOT, "desktop", "panels.py"), encoding="utf-8").read()
    assert "add_image_button(tex[look]" in src and 'label="\\u2605"' not in src, "stars are images"

def _ancestors(tag):
    """! @brief The aliases of every container above `tag` (DearPyGui parents)."""
    out, it = [], dpg.get_item_parent(tag)
    while it:
        out.append(dpg.get_item_alias(it) or it)
        it = dpg.get_item_parent(it)
    return out


def test_window_editor_parts_and_sync_in_settings(window, upload):
    """The controls pane as the page draws it: the open file's shared fields (description,
    the modules' fields: tags, albums, quality) above the tabs, so every tab shows them; the
    Edit tab with the edit tools (crop, rotate...) and the Actions; the status in a
    footer under the tabs. The viewer's master toggle reads Overlays; Sync is in Settings >
    Storage and runs a sync to its end."""
    d = window
    fn = upload("parts.png", seed=77, folder="deskparts")
    d.start()
    assert _until(d, lambda: d.client is not None and d.gallery.entries)
    top = _ancestors("meta_desc")
    assert "editor_panel" in top and "controls_tabs" not in top, "the description is above the tabs"
    assert "controls_tabs" not in _ancestors("editor_fields")
    assert "controls_tab_main" in _ancestors("edit_tools") and "controls_tab_main" in _ancestors("ext_ai_tools")
    assert "controls_tab_main" in _ancestors("regions_list")
    assert "controls_tabs" not in _ancestors("status_text") and "editor_footer" in _ancestors("status_text")
    assert dpg.get_item_label("controls_tab_main") == schema.t("common.edit", "Edit")
    assert dpg.get_item_label("toggle_regions") == schema.t("viewer.overlays", "Overlays")
    assert not dpg.does_item_exist("ai_tooling_links") and not dpg.does_item_exist("btn_reconcile")
    edit_ids = {b["id"] for b in schema.buttons_for(d.module_ui, ("edit_tools",), needs="file")}
    view_ids = {b["id"] for b in schema.buttons_for(d.module_ui, ("viewer_toggles",), needs="file")}
    if "crop" in edit_ids or "crop" in view_ids:       # the meta_editor module is on
        assert {"crop", "rotate_left", "location"} <= edit_ids and not {"crop", "rotate_left"} & view_ids
    if any(p["id"] == "rating_stars" for p in d.module_ui.get("panels", [])):
        rating = next(p for p in d.module_ui["panels"] if p["id"] == "rating_stars")
        assert rating["place"] == "area:editor_fields"
    # Sync: Settings > Storage
    d.open_settings()
    assert _until(d, lambda: any(p["id"] == "storage" for p in getattr(d, "pages", [])))
    d.show_page("storage")
    assert dpg.does_item_exist("btn_reconcile") and dpg.does_item_exist("sync_status")
    disks = lambda: d.client.get("/api/tiers/status")["disks"]
    assert _until(d, lambda: len(dpg.get_item_children(dpg.get_item_children("storage_usage", 1)[0], 1)) >= 3 * len(disks()))
    d.sync_library("quick")
    assert _until(d, lambda: (dpg.get_value("sync_status") or "").startswith(
        schema.t("sync.done", "Synced", mode="", purged="", pushed="", indexed="")[:6]), 60), \
        dpg.get_value("sync_status")
    assert fn


def test_window_shows_files_without_a_picture(window, upload, app):
    """A file of any kind shows its own fields in the top, and one with nothing to draw (a track
    or book without a cover) does not keep the last file's picture on screen; with no file
    open nothing of the last one stays."""
    d = window
    pic = upload("shown.png", seed=78, folder="deskkinds")
    root = os.path.join(app.MEDIA_DIR, "deskkinds")
    others = ["deskkinds/" + n for n in ("a.mp3", "b.epub", "c.cbz", "d.pdf")]
    for rel in others:
        with open(os.path.join(root, os.path.basename(rel)), "wb") as fh:
            fh.write(b"no picture in here")
    d.start()
    assert _until(d, lambda: d.client is not None and d.gallery.entries)
    d.client.post("/api/metadata", {"action": "write", "filename": pic, "description": "the picture", "regions": []})
    try:
        for rel in others:
            d.open_file(pic)
            assert _until(d, lambda: d.meta_for == pic and d.viewer.tex)
            assert dpg.get_value("meta_desc") == "the picture"
            d.open_file(rel)
            assert dpg.get_value("meta_desc") == "", "not the last file's while this one's is read"
            assert _until(d, lambda: d.meta_for == rel and d.viewer.tex is None), rel
            assert dpg.is_item_shown("editor_panel")
        d.open_file(pic)
        assert _until(d, lambda: d.meta_for == pic and dpg.get_value("meta_desc") == "the picture")
        d.gallery.entries = []                    # the last file listed is deleted: nothing to open next
        d.after_delete(pic)
        assert d.current is None and dpg.get_value("meta_desc") == ""
    finally:
        for rel in others:
            os.remove(os.path.join(root, os.path.basename(rel)))


def test_window_actions_bars_run_and_star(window, upload, app):
    """The actions module's client service in the window: the Edit tab's bar (starred
    buttons, then group / action / Run) and the bulk bar's, built from the service's list;
    Run goes through the declared-button runner (an image tool saves a new version or a
    copy), and a star saves the user's own list."""
    d = window
    if not any(s.get("name") == "action_picker" for s in (app.module_host.ui.get("client_services") or [])):
        pytest.skip("actions module off")
    fn = upload("act pic.png", seed=5, folder="deskact")
    d.start()
    assert _until(d, lambda: d.client is not None and d.gallery.entries)
    assert _until(d, lambda: d.ext.service("actions") and d.ext.service("actions").data.get("actions"))
    actions = d.ext.service("actions")                 # modules/actions/desktop/actions_bar.py
    labels = {a["label"] for a in actions.data["actions"]}
    assert {"Sepia", "Posterize (4 levels)"} <= labels
    kids = lambda tag: dpg.get_item_children(tag, 1) or []
    assert kids(kids("ext_ai_tools")[0]), "the Edit tab's bar is drawn, first in its area"
    assert kids(kids("gallery_bulk")[0]), "the bulk bar's"
    # run a tool on the open file the way the bar's Run does
    d.open_file(fn)
    assert _until(d, lambda: d.meta_for == fn)
    sepia = next(a for a in actions.data["actions"] if a["label"] == "Sepia")
    btn = dpg.add_button(parent="ext_ai_tools", label="t")
    d.run_button(sepia["file"], None, btn)
    folder = os.path.join(app.MEDIA_DIR, os.path.dirname(fn))
    before = os.path.getmtime(os.path.join(app.MEDIA_DIR, fn))
    assert _until(d, lambda: os.path.getmtime(os.path.join(app.MEDIA_DIR, fn)) != before
                  or any("sepia" in n for n in os.listdir(folder)), 60)
    # a star: the user's own list
    actions.star(sepia["id"], True)
    assert _until(d, lambda: sepia["id"] in (actions.data.get("starred") or []), 30)
    actions.star(sepia["id"], False)
    assert _until(d, lambda: sepia["id"] not in (actions.data.get("starred") or []), 30)
    assert actions.data.get("own")
    actions.reset()                                   # back to the admin's list
    assert _until(d, lambda: actions.data.get("own") is False, 30)
    # module code off for this server: no bar, and no heading over nothing
    d.set_code_trusted(False)
    assert _until(d, lambda: d.ext.service("actions") is None)
    assert dpg.is_item_shown("ai_tooling") == bool(kids("ext_ai_tools"))


def test_window_rows_editor_stars_panels_and_locked_rows(window):
    """The rows editor of a settings page: a star per row, an arrow opening the row's panel
    whose fields follow the row's tool (a prompt box, a number), locked rows as text whose
    star alone changes, and what it hands the save (stars true / false, locked kept)."""
    d = window
    cols = [{"key": "name", "label": "Name", "width": 2},
            {"key": "kind", "label": "Tool", "options": [["prompt", "Prompt"], ["posterize", "Posterize"]]},
            {"key": "star", "label": "*", "type": "star", "width": "40px", "optional": True},
            {"key": "option", "label": "Option", "detail": True, "by": "kind", "optional": True, "variants": {
                "prompt": {"label": "Where the answer goes", "options": [["description", "Description"], ["tags", "Tags"]]}}},
            {"key": "value", "label": "Value", "detail": True, "by": "kind", "optional": True, "variants": {
                "prompt": {"label": "Prompt", "multiline": True},
                "posterize": {"label": "Levels", "number": {"min": 2, "max": 64, "step": 1}, "default": 4}}}]
    spec = {"key": "actions_list", "columns": cols, "value": [
        {"id": "p1", "name": "Light", "kind": "prompt", "option": "tags", "value": "Describe it", "star": False},
        {"id": "pose.pose", "name": "Pose", "kind": "module", "kind_text": "Pose", "star": True, "locked": True}]}
    sink = {}
    with dpg.window(label="rows test"):
        holder = dpg.add_group()
    d.rows_editor(spec, holder, sink)

    def items(kind=None):
        out = []
        def walk(t):
            for i in dpg.get_item_children(t, 1) or []:
                if kind is None or dpg.get_item_type(i).endswith(kind):
                    out.append(i)
                walk(i)
        walk(holder)
        return out
    buttons = lambda: {dpg.get_item_label(i): i for i in items("mvButton")}
    # a locked row: text, its star, no remove and no arrow
    texts = [dpg.get_value(i) for i in items("mvText")]
    assert "Pose" in texts
    labels = [dpg.get_item_label(i) for i in items("mvButton")]
    assert labels.count("x") == 1 and labels.count(">") == 1          # the preset's only
    assert labels.count("[*]") == 1 and labels.count("[ ]") == 1
    assert not any(dpg.get_item_type(i).endswith("mvInputText") and dpg.get_value(i) == "Describe it" for i in items())
    # the arrow: the panel with the prompt's own fields
    arrow = buttons()[">"]
    dpg.get_item_callback(arrow)(arrow, None)
    ins = [i for i in items("mvInputText") if dpg.get_value(i) == "Describe it"]
    assert ins and dpg.get_item_configuration(ins[0])["multiline"], "the prompt is a big box"
    assert "Where the answer goes" in [dpg.get_value(i) for i in items("mvText")]
    # another tool: a number with its default, no option
    kind = next(i for i in items("mvCombo") if dpg.get_value(i) == "Prompt")
    dpg.get_item_callback(kind)(kind, "Posterize")
    assert sink["actions_list"][0]["kind"] == "posterize" and sink["actions_list"][0]["option"] == ""
    nums = items("mvInputDouble")
    assert nums and dpg.get_value(nums[0]) == 4.0
    assert "Levels" in [dpg.get_value(i) for i in items("mvText")]
    # stars: the locked row's off, the preset's on
    stars = lambda: [i for i in items("mvButton") if dpg.get_item_label(i) in ("[*]", "[ ]")]
    for row in (1, 0):                                   # Pose's, then the preset's (rows in order)
        dpg.get_item_callback(stars()[row])()
    out = {r["id"]: r for r in sink["actions_list"]}
    assert out["pose.pose"]["star"] is False and out["pose.pose"]["locked"] is True
    assert out["p1"]["star"] is True
    sent = schema.coerce(schema.field_spec(dict(spec, kind="rows")), sink["actions_list"])
    assert {r["id"]: (r["star"], bool(r.get("locked"))) for r in sent} == {"p1": (True, False), "pose.pose": (False, True)}


# -- saved servers, the folder view, Location in the right pane ----------------------------
def test_saved_servers_file(tmp_path):
    from desktop import saved
    p = str(tmp_path / "servers.json")
    assert saved.load(p) == [] and saved.find(p, "http://a") is None
    saved.put(p, {"url": "http://a", "username": "Ann", "token": "t1"})
    saved.put(p, {"url": "http://b", "username": "bob", "token": "t2"})
    saved.put(p, {"url": "http://a", "username": "ann", "token": "t3"})      # the same user: replaced
    assert [(s["url"], s["token"]) for s in saved.load(p)] == [("http://a", "t3"), ("http://b", "t2")]
    assert saved.find(p, "http://b")["token"] == "t2" and saved.find(p, "http://b", "ann") is None
    if os.name != "nt":
        assert os.stat(p).st_mode & 0o077 == 0, "holds session tokens: this user's only"
    saved.forget(p, "http://a", "ANN")
    assert [s["url"] for s in saved.load(p)] == ["http://b"]


@pytest.fixture
def with_auth(app):
    """! @brief The test app with sign-in on and one account (desk / desk-pass-1)."""
    auth = app._authmgr
    with app.app.app_context():
        auth.create_local_user("desk", "desk-pass-1", is_admin=True)
        uid = auth.get_user("desk")["id"]
    app.state["auth"]["enabled"] = True
    yield auth
    app.state["auth"]["enabled"] = False
    with app.app.app_context():
        auth.revoke_user_sessions(uid)
        auth._db().execute("DELETE FROM auth_users WHERE id=?", (uid,))
        auth._db().commit()


def test_saved_server_reconnects_without_a_password(served, with_auth, tmp_path, monkeypatch):
    pytest.importorskip("dearpygui.dearpygui", exc_type=ImportError)
    import desktop.app as desktop_app
    from desktop import saved
    monkeypatch.setattr(desktop_app, "CONFIG_PATH", str(tmp_path / "config.json"))

    def window():
        d = desktop_app.Desktop(url=served, start_local=False)
        d.build(viewport=False)
        return d
    d = window()
    try:
        d.start()
        assert _until(d, lambda: d.server.state == "attached")
        dpg.set_value("lg_user", "desk")
        dpg.set_value("lg_pass", "desk-pass-1")
        d.do_login()
        assert _until(d, lambda: d.client is not None and d.gallery.tree)
    finally:
        d.shutdown()
    assert "desk-pass-1" not in "".join(f.read_text() for f in tmp_path.iterdir() if f.is_file())
    entry = saved.load(d.saved_path)[0]
    assert entry["username"] == "desk" and entry["token"]
    d = window()                                  # the next run: straight in, and it can write
    try:
        d.start()
        assert _until(d, lambda: d.client is not None and d.gallery.tree)
        assert d.user["username"] == "desk" and not d.client.password
        assert d.client.post("/api/user/settings", {})["success"], "the session's CSRF token came along"
        # plain HTTP to another machine: the token is not sent unasked
        monkeypatch.setattr(desktop_app.upload, "plain_http_warning", lambda url: "plain")
        assert d._resumable() is None
        d.cfg["plain_http_ok"] = [d.url]
        assert d._resumable()
        d.tunnel = SimpleNamespace(close=lambda: None)          # over the link: the same server only
        d.link_pub = "someone else"
        assert d._resumable() is None
        d.tunnel = None
        # a session ended on the server: back to the sign-in window, the entry asks again
        with with_auth.app.app_context():
            with_auth.revoke_user_sessions(d.user["id"])
        d.show_login()
        d.connect_saved(saved.load(d.saved_path)[0])
        assert _until(d, lambda: "has ended" in (dpg.get_value("lg_msg") or ""))
        assert d.client is None and not saved.load(d.saved_path)[0]["token"]
        # signed in again, then signed out: the token goes
        dpg.set_value("lg_pass", "desk-pass-1")
        d.do_login()
        assert _until(d, lambda: d.client is not None)
        assert saved.load(d.saved_path)[0]["token"]
        d.sign_out()
        assert not saved.load(d.saved_path)[0]["token"]
    finally:
        d.shutdown()


def test_each_server_has_its_own_pairing(window):
    import upload as upload_mod
    d = window
    a, b = "https://a", "https://b"
    assert d.link_file(a, pairing=True) == d.link_path
    upload_mod.write_link_config({"priv": "x", "server_pub": "A"}, d.link_path)
    d._use_link_for(a)
    assert d.link_file(a, pairing=True) == d.link_path
    other = d.link_file(b, pairing=True)
    assert other != d.link_path and d.link_file(b) == d.link_path, "until b is paired"
    upload_mod.write_link_config({"priv": "y", "server_pub": "B"}, other)
    assert d.link_file(b) == other and d.link_file(a) == d.link_path


def test_changing_the_server_forgets_the_last_library(window, upload):
    d = window
    fn = upload("gone.png", seed=91, folder="deskswitch")
    d.start()
    assert _until(d, lambda: d.client is not None and d.gallery.entries)
    d.gallery.set_folder("deskswitch")
    d.open_file(fn)
    assert _until(d, lambda: d.meta_for == fn)
    d.set_selection({fn})
    d.library = ("http://other", "")
    d._signed_in(d.client, None)
    assert d.current is None and not d.selected and d.gallery.folder == "" and d.viewer.key is None


def test_folder_tiles():
    tree = {"count": 1, "children": [
        {"path": "a", "name": "a", "count": 0, "total": 3, "children": [
            {"path": "a/b", "name": "b", "count": 3, "total": 3, "children": []}]}]}
    names = lambda f: [(e["title"], e["folder"]) for e in layout.dir_entries(tree, f)]
    assert names("") == names("/") == [("a", "a")]
    assert names("a") == [("..", ""), ("b", "a/b")]
    assert names("a/b") == [("..", "a")] and names("gone/x") == [("..", "gone")]
    assert layout.moved_path("a/b/1.jpg", "c") == "c/1.jpg" and layout.moved_path("a/1.jpg", "") == "1.jpg"


def test_window_folder_view(window, upload, app, monkeypatch):
    """Folders before the files with ".." first; one click selects and puts the folder's
    controls in the right pane, two open it; a drop moves files and folders."""
    d, g = window, window.gallery
    top = upload("top.png", seed=61, folder="deskfv")
    inner = upload("in.png", seed=62, folder="deskfv/one")
    other = upload("ot.png", seed=63, folder="deskfv/two")
    d.start()
    assert _until(d, lambda: d.client is not None and g.entries)
    g.set_folder("deskfv")
    g.set_folder_view(True)
    titles = lambda: [e["title"] for e in g.entries if e.get("kind") == layout.DIR]
    settled = lambda: not g.loading and g.entries
    assert _until(d, lambda: settled() and titles() == ["..", "one", "two"])
    assert g.keys() == [top], "this folder's own files only; folders are no files to walk"
    assert json.load(open(os.path.join(os.path.dirname(d.saved_path), "config.json")))["folder_view"] is True
    at = {"i": None}
    tile = lambda title: next(i for i, e in enumerate(g.entries) if schema.entry_title(e) == title)
    monkeypatch.setattr(dpg, "is_item_hovered", lambda item: item == "gallery_draw" and at["i"] is not None)
    monkeypatch.setattr(dpg, "get_drawing_mouse_pos",
                        lambda: [v + 3 for v in g.masonry.rects[at["i"]][:2]])
    shown = lambda item: dpg.get_item_configuration(item)["show"]

    def drag(a, b):
        at["i"] = tile(a)
        g.click()
        g.press_y -= 50                              # the pointer has moved: frames pass mid-drag
        at["i"] = tile(b)
        d.tick()
        g.release()
        at["i"] = None

    # one click selects the folder: its controls, not the file's
    at["i"] = tile("one")
    g.click(); g.release()
    assert g.picked == "deskfv/one" and shown("folder_panel") and not shown("editor_panel")
    d.on_key(dpg.mvKey_Delete)                        # never the file behind it
    assert not dpg.does_item_exist("confirm_win")
    # a click on a file opens it when let go; the file's controls are back
    base = schema.entry_title(g.entry(top))
    at["i"] = tile(base)
    g.click()
    assert d.current is None
    g.release()
    assert d.current == top and g.picked is None and shown("editor_panel") and not shown("folder_panel")
    # two clicks open, ".." goes up
    at["i"] = tile("one")
    g.double_click()
    at["i"] = None
    assert _until(d, lambda: settled() and g.keys() == [inner] and titles() == [".."])
    at["i"] = 0
    g.double_click()
    at["i"] = None
    assert g.folder == "deskfv" and _until(d, lambda: settled() and len(titles()) == 3)
    # a file dropped on a folder, its unsaved description with it
    assert _until(d, lambda: d.meta_for == top)
    dpg.set_value("meta_desc", "moved along")
    d.controls.changed()
    drag(base, "one")
    new = "deskfv/one/" + top.rsplit("/", 1)[1]
    assert _until(d, lambda: d.current == new and settled() and g.keys() == [])
    assert d.client.post("/api/metadata", {"action": "read", "filename": new})["metadata"]["description"] == "moved along"
    # nothing to do: onto itself, a folder onto ".." of where it is not
    drag("one", "one")
    assert not dpg.does_item_exist("confirm_win")
    # a folder dropped on a folder asks, then moves with all it holds; the open file follows
    drag("one", "two")
    _confirm_button("Yes")()
    assert _until(d, lambda: settled() and titles() == ["..", "two"])
    assert d.current == "deskfv/two/one/" + top.rsplit("/", 1)[1]
    # rename from the right pane: it stays selected under its new name
    g.pick_folder("deskfv/two")
    d.controls.rename_folder()
    dpg.set_value("ask_input", "three")
    dpg.get_item_callback("ask_input")()
    assert _until(d, lambda: settled() and titles() == ["..", "three"])
    assert g.picked == "deskfv/three" and dpg.get_value("folder_name") == "deskfv/three" and shown("folder_panel")
    d.controls.select_folder_files()
    assert _until(d, lambda: len(d.selected) == 3)
    # files dragged up: the selection, onto ".."
    d.set_selection(set())
    g.set_folder("deskfv/three")
    f = "deskfv/three/" + other.rsplit("/", 1)[1]
    assert _until(d, lambda: settled() and g.keys() == [f])
    drag(schema.entry_title(g.entry(f)), "..")
    assert _until(d, lambda: settled() and g.keys() == [])
    back = "deskfv/" + other.rsplit("/", 1)[1]
    assert os.path.exists(os.path.join(app.MEDIA_DIR, back))
    # a search looks below, without folder tiles; off: the plain listing again
    g.set_folder("deskfv")
    g.query = os.path.splitext(inner.rsplit("/", 1)[1])[0]
    g.load()
    assert _until(d, lambda: settled() and len(g.keys()) == 1 and not titles())
    g.query = ""
    g.set_folder_view(False)
    assert _until(d, lambda: settled() and g.keys() == [back] and not titles())
    # put the files back where the fixture deletes them
    for now, was in ((back, other), ("deskfv/three/one/" + inner.rsplit("/", 1)[1], inner),
                     ("deskfv/three/one/" + top.rsplit("/", 1)[1], top)):
        assert d.client.post("/api/move", {"filename": now, "new_folder": os.path.dirname(was)})["success"]


def test_window_location_in_the_right_pane(window, upload):
    d = window
    a, b = (upload("loc{}.png".format(i), seed=70 + i, folder="deskloc") for i in range(2))
    d.start()
    assert _until(d, lambda: d.client is not None and d.gallery.entries)
    if not schema.panel(d.module_ui, "meta_location"):
        pytest.skip("meta_editor module off")
    d.gallery.set_folder("deskloc")
    d.open_file(a)
    assert _until(d, lambda: d.meta_for == a)
    button = next(x for x in d.module_ui["buttons"] if x["opens"] == "meta_location" and x["needs"] == "file")
    assert d.open_button_panel(button) is None, "no window"
    view = d.controls.panel_views["ctab_meta_location"]
    assert dpg.get_item_alias(dpg.get_value("controls_tabs")) == "ctab_meta_location"
    form = view.forms["where"][0]
    save = form.spec["actions"][0]
    pos = lambda f: d.client.get("/api/meta_editor/info", filename=f)["lat"]
    assert _until(d, lambda: not view.waiting), "the open file's position is in"
    form.set("text", "48.8584, 2.2945")
    view.run_action("where", save)
    assert _until(d, lambda: pos(a) is not None and form.vals["lat"] == 48.8584 and not form.vals["text"])
    # another file: its own position, nothing typed for the last one left over
    form.set("text", "1, 2")
    d.open_file(b)
    assert _until(d, lambda: form.vals["lat"] == "" and form.vals["text"] == "")
    # the selection, until it changes
    d.set_selection({a, b})
    d.open_button_panel(next(x for x in d.module_ui["buttons"] if x["opens"] == "meta_location"
                             and x["needs"] == "selection"))
    assert view.context()["filenames"] == sorted([a, b])
    assert _until(d, lambda: not view.waiting)
    form.set("text", "10, 20")
    view.run_action("where", save)
    assert _until(d, lambda: pos(a) == pos(b) == 10)
    d.set_selection(set())
    assert "filenames" not in view.context()


def test_a_paired_server_is_linked_only_over_plain_http(window, monkeypatch):
    """A paired server ("auto"): plain HTTP to another machine uses the link, HTTPS and this
    machine stay direct; when the link fails but the address answers, the user is asked, and
    nothing goes unencrypted before the answer."""
    from desktop import route
    import upload as up
    d, modes = window, []

    def fake(url, mode, path, say=None):
        modes.append(mode)
        return url, None, "no direct link"
    monkeypatch.setattr(route, "open_route", fake)
    monkeypatch.setattr(up, "answers", lambda *a, **k: True)

    def connect(url):
        dpg.set_value("lg_url", url)
        n = len(modes)
        d.ensure_server(then=lambda: None)
        assert _until(d, lambda: len(modes) > n and dpg.get_item_configuration("lg_go")["enabled"])
        return modes[-1]
    plain = "http://192.168.1.20:8000"
    urls = ["https://media.example", "http://127.0.0.1:8000", plain]
    d.cfg["link_always"] = list(urls)
    assert [connect(u) for u in urls] == ["auto", "auto", "on"]
    assert dpg.does_item_exist("confirm_win"), "asked before going without the link"
    assert d.client is None and plain not in d.unlinked
    dpg.delete_item("confirm_win")
    d.unlinked.add(plain)                       # "Connect unencrypted"
    assert connect(plain) == "off"
    d._use_link_for(plain)                      # paired again: the link again
    assert connect(plain) == "on"


# -- the panes ---------------------------------------------------------------------------
def test_pane_sizes_keep_their_minimums():
    """Whatever was dragged to, every pane fits the smallest window; wide pictures stack."""
    lay = layout
    w, h = 1270 - 16, 700 - 60
    for want in ({}, {"left_w": 10, "right_w": 10, "bottom_h": 10, "top_h": 10, "top_w": 10},
                 {"left_w": 9999, "right_w": 9999, "bottom_h": 9999, "top_h": 9999, "top_w": 9999}):
        for stacked in (False, True):
            s = lay.pane_sizes(want, w, h, stacked)
            assert s["left_w"] >= lay.MIN_LEFT and s["right_w"] >= lay.MIN_RIGHT and s["bottom_h"] >= lay.MIN_BOTTOM
            assert w - s["left_w"] - 6 - (0 if stacked else s["right_w"] + 6) >= lay.MIN_VIEW
            assert h - s["bottom_h"] - 6 >= lay.MIN_VIEW_H and h - s["top_h"] >= lay.MIN_TABS_H
            assert lay.MIN_HALF <= s["top_w"] <= w - s["left_w"] - 6 - lay.MIN_HALF
    assert lay.is_wide(1200, 600) and not lay.is_wide(600, 600) and not lay.is_wide(0, 0)
    assert lay.drop_side("left", 1200, 900, 1500, 950) == "right"
    assert lay.drop_side("controls", 1200, 900, 1500, 950) == "bottom"
    assert lay.move_over(list("abcd"), "a", "c") == list("bcad") and lay.move_over(list("abcd"), "d", "b") == list("adbc")
    assert lay.saved_order(list("axbc"), list("cab")) == list("caxb")      # a new tab stays behind its neighbor
    assert lay.rows([100, 100, 300, 50], 250) == [[0, 1], [2], [3]]


def test_window_panes_stack_move_and_are_remembered(window):
    """A wide picture puts the controls under it; bars resize, grips and dropped tabs move, and
    config.json keeps it; Reset the layout takes it all back."""
    import desktop.app as desktop_app
    d = window
    d.start()
    assert _until(d, lambda: d.client is not None and dpg.does_item_exist("ltab_review"))
    names = lambda g: [dpg.get_item_alias(i) for i in dpg.get_item_children(g, 1)]
    across = lambda g: dpg.get_item_configuration(g)["horizontal"]
    d.viewer.size = (600, 900)
    d.layout_columns()
    assert across("file_side") and not across("controls_parts")
    d.viewer.size = (1200, 600)
    d.layout_columns()
    assert d.stacked and not across("file_side") and across("controls_parts")
    # a bar drag: 50 px up, then let go
    was = d.shown["bottom_h"]
    d.drag("controls_splitter", 700, 500)
    d.drag("controls_splitter", 700, 450)
    d.drag(None, 700, 450)
    assert desktop_app.load_config()["bottom_h"] == was + 50
    # the controls' grip to the left: beside the picture, the columns mirrored
    d.drag("controls_grip", 700, 500)
    d.drag("controls_grip", 100, 300)
    d.drag(None, 100, 300)
    assert not d.stacked and names("columns") == ["file_side", "left_splitter", "left_pane"]
    assert names("file_side") == ["controls_pane", "controls_splitter", "editor_region"]
    assert desktop_app.load_config()["dock"] == "side" and desktop_app.load_config()["flip"]
    # a click on a grip moves nothing
    d.drag("left_grip", 30, 40)
    d.drag(None, 30, 40)
    assert d.flip
    # a tab dropped on another keeps its place when the tabs are built again
    tabs = names("left_tabs")
    d.move_tab("left_tabs", tabs[1], tabs[3])
    d.gallery.build_panel_tabs()
    assert names("left_tabs")[1:4] == [tabs[2], tabs[3], tabs[1]]
    d.reset_panes()
    assert names("left_tabs") == tabs and d.stacked and not d.flip and d.shown["bottom_h"] == was


def test_a_text_field_offers_values():
    by = {"suggest": {"by": "media", "lists": {"": ["epub", "mp4"], "book": ["epub"]}, "many": True}}
    assert schema.suggested(by, {"media": "book"}) == ["epub"] and schema.suggested(by, {}) == ["epub", "mp4"]
    url = {"suggest": {"url": "/x", "list": "people", "value": "name"}}
    assert schema.suggested(url, {}, {"people": [{"name": "Ann"}, {"name": None}]}) == ["Ann"]
    assert schema.suggested(url, {}) == [] and schema.suggested({}, {}) == []
    assert schema.with_suggestion(by, "pdf, ep", "epub") == "pdf, epub"
    assert schema.with_suggestion(by, "", "epub") == "epub"
    assert schema.with_suggestion(url, "Canon", "Nikon") == "Nikon"


def test_enter_searches_and_select_all_drops_an_old_answer(window, monkeypatch):
    d = window
    d.start()
    assert _until(d, lambda: d.client is not None and not d.gallery.loading)
    dpg.set_value("search_input", "zz-nothing")
    monkeypatch.setattr(dpg, "get_focused_item", lambda: dpg.get_alias_id("search_input"))
    d.on_key(dpg.mvKey_Return)
    assert d.gallery.query == "zz-nothing" and d.gallery.loading
    picked = []
    monkeypatch.setattr(d, "set_selection", picked.append)
    monkeypatch.setattr(d, "bg", lambda work, done, failed=None: picked.append(done))
    d.gallery.select_all_matching()
    done = picked.pop()
    d.gallery.gen += 1
    done({"success": True, "filenames": ["old.jxl"]})
    assert picked == []


def test_the_search_modules_dialog_is_drawn_from_its_declaration(window):
    """Dates have a calendar, a text field's list follows another field, and a picked value
    reaches the form: all from what the module declares."""
    d = window
    d.start()
    assert _until(d, lambda: d.client is not None and d.module_ui)
    view = d.open_panel("search_filter", {"q": "kind:video"})
    assert _until(d, lambda: view.forms["filter"][0].fields())
    st = view.forms["filter"][0]
    fields = {f["key"]: f for f in st.fields()}
    assert fields["date_from"]["kind"] == "date" and st.vals["media"] == "video"
    before = set(dpg.get_windows())
    box = dpg.add_input_text(parent=view.parent, default_value="")
    dpg.get_item_rect_min, real = (lambda i: (0, 0)), dpg.get_item_rect_min
    try:
        view.suggest("filter", fields["file_type"], box)
    finally:
        dpg.get_item_rect_min = real
    win = (set(dpg.get_windows()) - before).pop()
    lst = next(i for i in dpg.get_item_children(win, 1) if dpg.get_item_type(i).endswith("mvListbox"))
    assert "mp4" in dpg.get_item_configuration(lst)["items"]
    dpg.get_item_callback(lst)(lst, "mp4")
    assert st.vals["file_type"] == "mp4"


def test_the_row_over_the_grid(window):
    """One row, as on the page: folder, search, its tools, the view, and a "..." menu for the
    rest. A tool that needs a folder is not in the menu without one, nothing is there twice,
    and the saved searches show only while the search box is in use."""
    d = window
    d.start()
    assert _until(d, lambda: d.client is not None and d.module_ui and dpg.get_item_children("search_tools", 1))
    g = d.gallery
    row = dpg.get_item_parent("search_input")
    for item in ("folder_crumbs", "folder_tree_btn", "search_tools", "gallery_view_combo", "gallery_more_btn"):
        assert dpg.get_item_parent(item) == row, item
    menu = dpg.get_alias_id("gallery_more_pop")
    for item in ("btn_upload_files", "btn_upload_folder", "btn_select_all", "gallery_tools"):
        assert dpg.get_alias_id(dpg.get_item_parent(item) or "") == menu or dpg.get_item_parent(item) in (
            menu, "gallery_more_pop"), item
    names = [dpg.get_item_label(b) for b in dpg.get_item_children("gallery_tools", 1) if "Button" in dpg.get_item_type(b)]
    assert len(names) == len(set(names))
    needs = [b for b in schema.buttons_for(d.module_ui, ("gallery_tools",)) if b.get("needs") == "folder"]
    assert len(g.folder_tools) == len(needs) > 0
    visible = lambda: {dpg.get_item_configuration(b)["show"] for b in g.folder_tools}
    assert visible() == {False}
    g.folder = "some/where/very/deep"
    g.render_crumbs()
    assert visible() == {True} and [dpg.get_item_label(b) for b, _p in g.crumbs] == ["All", "..", "deep"]
    g.folder = ""
    g.render_crumbs()
    assert visible() == {False}
    used = []
    b = dpg.add_button(parent="gallery_tools", callback=lambda s, a, u="x": used.append(u))
    g.closes_more(b)
    dpg.configure_item("gallery_more_pop", show=True)
    dpg.get_item_callback(b)(b, None)
    assert used == ["x"] and not dpg.get_item_configuration("gallery_more_pop")["show"]
    d.state = dict(d.state, search_quick_filters=[])
    g.show_quick()
    assert not dpg.does_item_exist("quick_filters_pop")
    d.state = dict(d.state, search_quick_filters=[{"label": "New", "query": "date:2024"}])
    dpg.get_item_rect_min, real = (lambda i: (0, 0)), dpg.get_item_rect_min
    try:
        g.show_quick()
    finally:
        dpg.get_item_rect_min = real
    assert dpg.does_item_exist("quick_filters_pop")
    g.apply_quick("date:2024")
    assert g.query == "date:2024" and not dpg.does_item_exist("quick_filters_pop")


def test_a_compact_dialog_folds_its_side_group(window):
    d = window
    d.start()
    assert _until(d, lambda: d.client is not None and d.module_ui)
    for q, wide in (("kind:video", False), ("ratio:tall", True)):
        view = d.open_panel("search_filter", {"q": q})
        assert _until(d, lambda: view.forms["filter"][0].fields())
        assert (dpg.get_item_width(view.parent) > 600) is wide
        view.fold("filter", not wide)
        assert (dpg.get_item_width(view.parent) > 600) is not wide
        view.close()


def test_delete_asks_only_for_a_large_selection(window, monkeypatch):
    d, sent = window, []
    monkeypatch.setattr(d, "post", lambda path, body=None, **k: sent.append((path, body)))
    d.current = "a.jpg"
    d.controls.delete_current()
    d.selected = {"a.jpg", "b.jpg"}
    d.gallery.bulk_delete()
    assert sent == [("/api/delete", {"filename": "a.jpg"}), ("/api/bulk_delete", {"filenames": ["a.jpg", "b.jpg"]})]
    assert not dpg.does_item_exist("confirm_win")
    d.selected = {"{}.jpg".format(i) for i in range(201)}
    d.gallery.bulk_delete()
    assert len(sent) == 2 and dpg.does_item_exist("confirm_win")
    dpg.delete_item("confirm_win")


def test_ctrl_click_after_a_click_selects_both(window, monkeypatch):
    """The clicked file belongs to the selection; one opened by a search does not. Deleting
    the open file with others opens the next one left."""
    d = window
    g, at, down = d.gallery, {"i": 0}, set()
    g.entries = [{"filename": "{}.jpg".format(i), "kind": "image", "width": 4, "height": 4} for i in range(4)]
    g.masonry = layout.masonry_for(g.entries, 400)
    monkeypatch.setattr(dpg, "is_item_hovered", lambda item: item == "gallery_draw")
    monkeypatch.setattr(dpg, "get_drawing_mouse_pos", lambda: [v + 3 for v in g.masonry.rects[at["i"]][:2]])
    monkeypatch.setattr(dpg, "is_key_down", lambda k: k in down)
    monkeypatch.setattr(d, "open_file", lambda key: setattr(d, "current", key))
    monkeypatch.setattr(g, "load", lambda *a, **k: None)
    monkeypatch.setattr(g, "foldered", lambda: False)

    def click(i, ctrl=False):
        at["i"] = i
        down.clear()
        down.update({dpg.mvKey_LControl} if ctrl else ())
        g.click()
    click(0)
    assert d.current == "0.jpg" and not d.selected
    click(1, ctrl=True)
    assert d.selected == {"0.jpg", "1.jpg"}
    sent = []
    monkeypatch.setattr(d, "post", lambda path, body=None, then=None, **k: (sent.append(body), then({"success": True})))
    g.bulk_delete()
    assert sent == [{"filenames": ["0.jpg", "1.jpg"]}] and d.current == "2.jpg" and not d.selected
    click(3, ctrl=True)
    assert d.selected == {"3.jpg"}, "2.jpg was opened by the delete, not by a click"
    click(3, ctrl=True)
    click(2)
    click(2, ctrl=True)
    assert d.selected == {"2.jpg"}


def test_listing_again_keeps_the_place(window, monkeypatch):
    """Whatever an action relists stays where it was scrolled to, the deleted file gone at
    once; another search or folder starts at the top."""
    d = window
    g, scroll, asked = d.gallery, {"y": 0}, []
    files = [{"filename": "{:04d}.jpg".format(i), "kind": "image", "width": 4, "height": 4} for i in range(1000)]

    class Fake:
        def get(self, url, page=0, **k):
            asked.append(page)
            return {"success": True, "files": files[page * 200:page * 200 + 200], "total": len(files), "page_size": 200}
    monkeypatch.setattr(d, "client", Fake())
    monkeypatch.setattr(d, "bg", lambda work, done, failed=None, pool=None: done(work()))
    monkeypatch.setattr(dpg, "get_y_scroll", lambda item: scroll["y"])
    monkeypatch.setattr(dpg, "set_y_scroll", lambda item, y: scroll.update(y=y))
    monkeypatch.setattr(d, "open_file", lambda key: setattr(d, "current", key))
    g.load()
    g.load(reset=False)
    g.load(reset=False)
    y = int(g.masonry.rects[450][1])

    def again(run):
        scroll["y"] = y
        del asked[:]
        run()
        return scroll["y"] == y
    assert again(g.load) and asked == [0, 1, 2] and len(g.entries) == 600 and g.next_page == 3
    d.current = "0450.jpg"
    assert again(lambda: (files.pop(450), d.after_delete("0450.jpg")))
    assert d.current == "0451.jpg" and "0450.jpg" not in g.keys() and g.total == 999
    assert g.keys() == [f["filename"] for f in files[:600]], "the next page follows on without a gap"
    d.current = "0002.jpg"
    scroll["y"] = 0
    del asked[:]
    g.load()
    assert asked == [0] and g.next_page == 1, "pages out of view are not read again"
    g.query = "cat"
    d.current = None
    assert not again(g.load) and scroll["y"] == 0
    monkeypatch.undo()


def test_the_total_follows_a_delete_over_real_connections(app, upload, served):
    """Each request may come on a new connection: none reads the count of a closed one."""
    names = [upload("cnt{}.png".format(i), seed=700 + i, folder="counted") for i in range(6)]
    c = Client(served)
    total = lambda: {c.get("/api/list", folder="counted", page=0)["total"] for _ in range(4)}
    assert total() == {6}
    for left in range(5, -1, -1):
        c.post("/api/bulk_delete", {"filenames": [names[left]]})
        assert total() == {left}


def test_a_refreshed_view_keeps_its_boxes(window):
    """A polled view is filled anew in the same boxes, so its lists stay scrolled and its
    sections folded as they were; a box is made again only when the view's shape changes."""
    def view(n, **more):
        return schema.view_blocks(dict({"lines": ["line {}".format(n)], "items": [{"title": "CPU {}".format(n)}],
                                        "sections": [{"title": "More", "note": str(n), "view": {"lines": ["x"]}}],
                                        "tabs": [{"id": "a", "label": "Jobs ({})".format(n), "view": {
                                            "table": {"head": ["Job"], "rows": [["job {}".format(n)]]}}},
                                            {"id": "b", "label": "Recent", "view": {"note": "none"}}]}, **more))["blocks"]
    with dpg.window(tag="keep_probe"):
        pass
    tabs = {}
    one = dpanels.draw_blocks(window, "keep_probe", view(1), None, 600, tabs=tabs)
    two = dpanels.draw_blocks(window, "keep_probe", view(2), None, 600, tabs=tabs, was=one)
    assert [d["box"] for d in one] == [d["box"] for d in two] == dpg.get_item_children("keep_probe", 1)
    texts, labels = [], []

    def walk(item):
        for child in dpg.get_item_children(item, 1):
            labels.append(dpg.get_item_label(child))
            if "mvText" in dpg.get_item_type(child):
                texts.append(dpg.get_value(child))
            walk(child)
    walk("keep_probe")
    assert {"line 2", "CPU 2", "job 2"} <= set(texts) and not {"line 1", "CPU 1", "job 1"} & set(texts)
    assert "Jobs (2)###a" in labels
    box = tabs["frames"]["a"]
    three = dpanels.draw_blocks(window, "keep_probe", view(3, items=[]), None, 600, tabs=tabs, was=two)
    assert len(dpg.get_item_children("keep_probe", 1)) == len(three) == len(two) - 1
    assert tabs["frames"]["a"] != box and not dpg.does_item_exist(box)
    dpg.delete_item("keep_probe")