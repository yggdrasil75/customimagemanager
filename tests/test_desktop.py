"""! @file
@brief The desktop app (desktop/) and the portable release (portable.py): the declared-UI
reader against the real /api/modules and /api/module_ui payloads, the HTTP client and
the window's own code against the real app served over a socket (no screen needed),
the gallery's geometry and keys, the local-server launcher against a stand-in server,
and the portable update.
"""
import io
import json
import sys
import tarfile
import textwrap
import threading
import time
import zipfile
from types import SimpleNamespace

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
        assert b.get("url") or b.get("web_call") or b.get("opens"), b
        if b.get("opens"):
            assert panels[b["opens"]]["where"]["kind"] in ("dialog", "drawer"), b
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
    assert schema.plain("\U0001F4DD Description") == "Description" and schema.plain("\u2b07 Export") == "\u2b07 Export"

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
    # tags are no core field: the desktop draws the tagging module's declared controls panel
    assert not dpg.does_item_exist("tag_add_input") and not dpg.does_item_exist("bulk_tag_input")
    view = d.controls.panel_views["ctab_tagging_editor"]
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
    assert dpg.does_item_exist("ptab_kit_left")
    pv = d.gallery.panel_views["ptab_kit_left"]
    d.gallery.on_tab("ptab_kit_left")
    assert _until(d, lambda: len(dpg.get_item_children(pv.status[0][1], 1) or []) > 0), "view drawn"
    # a Settings page holding a panel
    d.open_settings()
    assert _until(d, lambda: any(p["id"] == "fetch_watch" for p in getattr(d, "pages", [])))
    d.show_page("fetch_watch")
    assert "fetch_watch" in [p["id"] for p in d.pages if p.get("panels")]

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
    want = {schema.plain(b["label"]) for b in schema.buttons_for(d.module_ui, ("gallery_bulk", "gallery_tools"),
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
    view = d.gallery.panel_views["ptab_albums"]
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
