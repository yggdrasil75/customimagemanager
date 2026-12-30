"""! @file
@brief The declared-UI kit (modules/ui_kit.py, host.add_panel) and the rules that keep
front ends module-free:

  * a panel's callables become routes gated on its feature, its texts translate, and
    another module can add blocks that go away with it;
  * the desktop app reads panels, entry kinds and client services from data, and its
    code names no non-core module;
  * a module that draws UI of its own on the web page (a template, a script) declares
    the panel the desktop app draws instead - the ones that don't yet are listed in
    CUSTOM_UI_DEBT, which may only shrink.
"""
import ast
import glob
import os
import re
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
from flask import Flask

import features
from desktop import schema
from modules import ui_kit as ui
from modules.config_registry import ConfigRegistry
from modules.host import Host
from modules.iqa_train import module as iqt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# -- the kit ----------------------------------------------------------------------------
def test_kit_validates_what_it_builds():
    with pytest.raises(ValueError):
        ui.field("x", "X", "slider")
    with pytest.raises(ValueError):
        ui.field("x", "X", "select")                       # no options, no options_from
    with pytest.raises(ValueError):
        ui.action("a", "A")                                # neither url nor run
    with pytest.raises(ValueError):
        ui.form("f", [ui.field("a", "A"), ui.field("a", "B")])
    with pytest.raises(ValueError):
        ui.row_action("x")
    assert ui.field("x", "X", "select", options=[("a", "A"), {"value": "b", "label": "B"}, "c"])["options"] == \
        [["a", "A"], ["b", "B"], ["c", "c"]]
    assert ui.field("x", "X", show={"k": True})["show"] == [["k", [True]]]
    assert ui.parse_place("in:trainer|left:tools") == {"kind": "left", "arg": "tools", "host": "trainer"}
    assert ui.parse_place("settings:storage") == {"kind": "settings", "arg": "storage", "host": None}
    # a listing scope's tool area is "<arg>_tools", named by no list in the core
    assert ui.parse_place("area:shelf_tools") == {"kind": "area", "arg": "shelf_tools", "host": None}
    for bad in ("top", "left:other", "dialog:x", "in:trainer", "controls:x", "area:nowhere", "area:Bad_tools"):
        with pytest.raises(ValueError):
            ui.parse_place(bad)


def _host(app=None):
    """! @brief A Host on its own Flask app (routes may still be added), real features."""
    app = app or Flask("kit_test")
    core = SimpleNamespace(
        auth=SimpleNamespace(require_feature=lambda key, **kw: (lambda f: f)), features=features,
        capability_denials=lambda: {}, t=lambda key, default=None, **p: default or key)
    h = Host(app=app, db=lambda: None, config={}, logger=SimpleNamespace(
        info=lambda *a: None, warning=lambda *a: None, error=lambda *a: None), thread_manager=None,
        media_dir="/tmp", safe_path=lambda r, p: None, save_config=lambda: None,
        config_registry=ConfigRegistry(), core=core)
    return h, app


def test_add_panel_turns_callables_into_routes():
    h, app = _host()
    h._current_module = "kit_mod"
    got = {}
    h.add_panel("kp", "Kit panel", place="left", feature="kit.feat", blocks=[
        ui.status(lambda: {"lines": ["hi"]}, id="v"),
        ui.form("f", [ui.field("n", "N", "number")],
                fields_url=lambda values, changed: {"fields": [], "note": f"{changed}"},
                actions=[ui.action("go", "Go", run=lambda body: got.update(body) or "done")]),
    ])
    p = h.ui["panels"][0]
    assert p["where"] == {"kind": "left", "arg": None, "host": None} and p["module_id"] == "kit_mod"
    status, form = p["blocks"]
    assert status["url"] == "/api/ui/kit_mod/panel/kp/v/view"
    assert form["actions"][0]["url"] == "/api/ui/kit_mod/panel/kp/f/go" and "run" not in form["actions"][0]
    c = app.test_client()
    assert c.get(status["url"]).get_json() == {"lines": ["hi"], "success": True}
    assert c.post(form["fields_url"], json={"values": {}, "changed": "n"}).get_json()["note"] == "n"
    assert c.post(form["actions"][0]["url"], json={"n": 3}).get_json() == {"message": "done", "success": True}
    assert got == {"n": 3}
    assert ("kit.feat", "kit_mod", "panel kp") in h.feature_refs
    with pytest.raises(ValueError):
        h.add_panel("kp", "again", place="left", blocks=[])
    with pytest.raises(ValueError):
        h.add_panel("bad", "Bad", place="left", blocks=[{"type": "video"}])


def test_settings_panel_gets_its_tab_and_extensions_carry_their_module():
    h, _app = _host()
    h._current_module = "a"
    h.add_panel("sp", "Settings panel", place="settings", blocks=[ui.text("x")])
    assert any(t["id"] == "sp" for t in h.settings_tabs)
    h._current_module = "b"
    h.extend_panel("sp", [ui.text("from b", id="bx")])
    assert h.ui["panels"][0]["blocks"][-1]["module_id"] == "b"
    with pytest.raises(ValueError):
        h.extend_panel("nope", [ui.text("x")])


def test_served_panels_translate_and_drop_blocks_of_modules_that_are_off(app, client, monkeypatch):
    host = app.module_host
    keep = list(host.ui["panels"])
    try:
        host.ui["panels"].append({"id": "kit_srv", "title": "T", "place": "dialog",
                                  "where": {"kind": "dialog", "arg": None, "host": None},
                                  "blocks": [{"type": "text", "id": "a", "text": "core text"},
                                             {"type": "text", "id": "b", "text": "off", "module_id": "kit_off_mod"}],
                                  "feature": None, "level": "read", "icon": "", "order": 1, "web": True,
                                  "module_id": None})
        real = app.module_registry.is_enabled
        monkeypatch.setattr(app.module_registry, "is_enabled", lambda mid: mid != "kit_off_mod" and real(mid))
        p = next(x for x in client.get("/api/module_ui").get_json()["panels"] if x["id"] == "kit_srv")
        assert [b["id"] for b in p["blocks"]] == ["a"]
    finally:
        host.ui["panels"][:] = keep


# -- the desktop's reading of declarations (no GUI) --------------------------------------
def test_desktop_form_state_follows_the_form_rules():
    form = ui.form("f", [ui.field("id", "", "hidden"),
                         ui.field("kind", "K", "select", options=[["a", "A"], ["b", "B"]], default="a"),
                         ui.field("name", "N", show={"kind": ["b"]}),
                         ui.field("tags", "T", "checks", options_from="tags")],
                   fields_url="/x", depends=["kind"])
    st = schema.FormState(form)
    assert st.values() == {"id": "", "kind": "a", "tags": []}           # name hidden: not posted
    assert st.set("kind", "b") is True                                 # a depends key: ask fields_url
    assert st.set("name", "n") is False
    assert st.values()["name"] == "n"
    assert st.fill({"name": "server"}) is False                        # the user's edit wins
    assert st.fill({"name": "server"}, force=True) and st.vals["name"] == "server"
    assert st.set_options({"tags": [["x", "X"]]}) and st.options_of(form["fields"][3]) == [("x", "X")]
    st.apply({"fields": [ui.field("extra", "E")], "values": {"extra": "v"}, "note": "n",
              "options": {"tags": [["y", "Y"]]}})
    assert st.values()["extra"] == "v" and st.note == "n" and st.options["tags"] == [["y", "Y"]]
    assert schema.cond_ok([["!kind", ["a"]]], {"kind": "b"}) and not schema.cond_ok([["kind", ["a"]]], {})
    assert schema.action_body({"a": 1}, {"filename": "f.jpg"}, "why", "x", {"id": 2}) == {"id": 2, "a": 1, "why": "x",
                                                                          "filename": "f.jpg"}


def test_desktop_view_blocks_cover_the_view_vocabulary():
    v = schema.view_blocks({
        "lines": ["l"], "progress": {"done": 1, "total": 4},
        "items": [{"title": "i", "badge": "b", "lines": ["x", {"text": "bad", "tone": "danger"}],
                   "progress": {"done": 2, "total": 4}, "actions": [{"label": "A", "url": "/a"}]}],
        "table": {"head": ["h"], "rows": [{"cells": ["c"], "actions": [{"label": "R", "url": "/r"}]}]},
        "chart": {"series": [{"name": "s", "points": [[0, 1], [1, 0.5]]}], "x_label": "epoch"},
        "options": {"o": [["v", "V"]]}, "forms": {"f": {"values": {"a": 1}}}, "disabled": ["go"]})
    kinds = [b[0] for b in v["blocks"]]
    assert kinds[0] == "progress" and {"text", "table", "item", "chart"} <= set(kinds)
    item = next(b for b in v["blocks"] if b[0] == "item")
    assert item[1:4] == ("i", "b", None) and item[4][1] == ("bad", "danger") and item[5] == 0.5
    assert item[7] is None                                   # no image on this item
    table = next(b for b in v["blocks"] if b[0] == "table")
    assert table[3] == [[{"label": "R", "url": "/r"}]]
    assert v["options"] == {"o": [("v", "V")]} and v["forms"]["f"]["values"] == {"a": 1}
    assert v["disabled"] == ["go"]


def test_desktop_places_panels_and_reads_kinds_and_services():
    mui = {"panels": [
        {"id": "a", "where": {"kind": "left", "arg": "tools", "host": "trainer"}, "order": 2},
        {"id": "b", "where": {"kind": "left", "arg": None, "host": None}, "order": 1},
        {"id": "s", "title": "S", "where": {"kind": "settings", "arg": None, "host": None}},
        {"id": "s2", "where": {"kind": "settings", "arg": "storage", "host": None}},
        {"id": "d", "where": {"kind": "dialog", "arg": None, "host": None}}],
        "entry_kinds": [{"kind": "comic", "opens": "folder", "aspect": None, "badge": "comic"}],
        "client_services": [{"name": "device_pairing", "save_url": "/s", "key_url": "/k"}]}
    assert [p["id"] for p in schema.panels_at(mui, "left")] == ["b", "a"]   # a host is a web page part
    assert schema.panel(mui, "d")["id"] == "d" and schema.panel(mui, "x") is None
    pages = {p["id"]: p for p in schema.settings_pages({"modules": [], "settings_fields": [], "settings_tabs": []}, mui)}
    assert [p["id"] for p in pages["s"]["panels"]] == ["s"]
    assert [p["id"] for p in pages["storage"]["panels"]] == ["s2"]
    assert schema.entry_kind(mui, {"kind": "comic"})["opens"] == "folder"
    assert schema.entry_kind(mui, {"kind": "image"}) is None
    assert schema.client_service(mui, "device_pairing")["key_url"] == "/k"


# -- rules ------------------------------------------------------------------------------
## @brief Modules the core ships (modules/loader.py): the desktop app may know these.
CORE_MODULES = {"auth", "capabilities", "metadata", "encoding", "threading", "theming", "cimlogger"}
## @brief Modules the desktop app still names because their UI was core when it was drawn.
# Shrink it: declare the UI (host.add_panel) and take the desktop code out. A module must
# not be added here.
DESKTOP_DEBT = set()
## @brief Module ids that are also the desktop's own words: a panel's row "actions" (panels.py)
# was there before the actions module. They are not matched as names; the module's routes
# (/api/actions...) still are.
GENERIC_WORDS = {"actions", "action"}


def test_desktop_code_names_no_non_core_module():
    """The desktop app knows the functions modules add UI through, never a module. An area of
    the core's own page (search_tools: any module's buttons in the search box) is no module."""
    mods = {os.path.basename(d) for d in glob.glob(os.path.join(ROOT, "modules", "*"))
            if os.path.isdir(d) and not os.path.basename(d).startswith("_")} - CORE_MODULES - DESKTOP_DEBT
    # a module's id, its singular ("albums" -> "album": a scope argument) and its tool area
    names = mods | {m[:-1] for m in mods if m.endswith("s") and not m.endswith("ss")}
    routes = set(names)
    names -= GENERIC_WORDS
    areas = {a for p in glob.glob(os.path.join(ROOT, "templates", "**", "*.html"), recursive=True)
             for a in re.findall(r'data-ext-area="(\w+)"', open(p, encoding="utf-8").read())}
    hits = []
    for path in glob.glob(os.path.join(ROOT, "desktop", "*.py")):
        tree = ast.parse(open(path, encoding="utf-8").read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                s = node.value
                if s in areas:
                    continue
                for m in routes:
                    if (m in names and (s == m or s == m + "_tools")) or re.search(r"/api/%s(/|\b)" % re.escape(m), s):
                        hits.append(f"{os.path.basename(path)}:{node.lineno}: {s!r}")
    assert not hits, "desktop code names modules:\n" + "\n".join(hits)


def _scope_args():
    """! @brief The listing scope arguments the modules declare (add_panel place "scope:<arg>")."""
    args = set()
    for path in glob.glob(os.path.join(ROOT, "modules", "*", "*.py")):
        args |= set(re.findall(r"""place=["']scope:(\w+)["']""", open(path, encoding="utf-8").read()))
    return args


def test_core_front_ends_name_no_listing_scope():
    """Listing scopes and their tool areas come from the declared scope panels: neither the
    core page scripts nor the desktop app quote a scope argument or its "<arg>_tools" area."""
    args = _scope_args()
    assert "album" in args, "the albums module declares its scope"
    words = args | {a + "_tools" for a in args}
    hits = []
    for path in glob.glob(os.path.join(ROOT, "static", "*.js")) + glob.glob(os.path.join(ROOT, "desktop", "*.py")):
        src = open(path, encoding="utf-8").read()
        for m in re.finditer(r"""(['"`])(\w+)\1""", src):
            if m.group(2) in words:
                hits.append(f"{os.path.relpath(path, ROOT)}:{src[:m.start()].count(chr(10)) + 1}: {m.group(0)}")
    assert not hits, "core front ends name a listing scope:\n" + "\n".join(hits)


## @brief UI a module still draws itself on the web page with no desktop counterpart
# (module -> kinds of it). Shrink it: give the UI a panel (host.add_panel), or keep the
# web UI and declare the panel the desktop app draws (desktop=<panel id>). An entry that
# is fixed must be removed from here; a new module must not need one.
CUSTOM_UI_DEBT = {
    "api_docs": {"script", "template"},
   
    "books": {"script", "template", "left pane", "controls pane", "centre pane", "dialog"},
    "comics": {"script", "template", "centre pane", "controls pane"},
    "dedup": {"script", "template", "dialog", "button"},
    "dedup_train": {"script", "template", "left pane"}, "embedding": {"script"},
    "encoding": {"script"}, "esrgan": {"script"}, "family_share": {"script"},
    "integrity": {"script"}, "intermediate_theme": {"script"},
    "kobold_chat": {"script"}, "library_pipeline": {"script"},
    "map": {"script", "template", "left pane"}, "memories": {"script"}, "meta_editor": {"script"},
    "metasrc": {"script"},
    "motion_photos": {"script"}, "movies": {"script", "template", "left pane"},
    "music": {"script", "template", "left pane", "centre pane", "controls pane"},
    "notifications": {"script"}, "ownership": {"script", "template", "controls pane"},
    "panorama": {"script", "template", "centre pane"},
    "people": {"script", "template", "left pane", "controls pane", "centre pane"},
    "pipeline": {"script"}, "pipeline_graph": {"script"},
    "reorganize": {"script"}, "revisions": {"script", "template", "controls pane"},
    "search": {"script"}, "shared_links": {"template"},
    "simple_theme": {"script"}, "slideshow": {"script"}, "slideshow_cast": {"script", "template"},
    "stacks": {"script"}, "tagging": {"script"}, "task_pipeline": {"script"}, "theming": {"script"},
    "timeline": {"script"}, "trainer": {"script", "template", "left pane", "controls pane"},
    "tv": {"script", "template", "left pane"},
    "vlm": {"script"},
}
_PANE_CALLS = {"register_left_pane": "left pane", "register_controls_pane": "controls pane",
               "register_centre_pane": "centre pane", "register_app_modal": "dialog"}


def _custom_ui(mod_dir):
    """! @brief The kinds of self-drawn web UI a module ships, read from its files. A script
    that is the web side of a client service (offer_client_service(..., script=<file>):
    other front ends get the same through the service's routes) is not self-drawn UI."""
    kinds = set()
    # only what the module loads: the scripts and templates its Python names (MANIFEST
    # assets, add_asset, a pane's template); a file left on disk draws nothing
    named, trees = set(), []
    for path in glob.glob(os.path.join(mod_dir, "*.py")):
        try:
            trees.append(ast.parse(open(path, encoding="utf-8").read()))
        except SyntaxError:
            continue
        named |= {n.value for n in ast.walk(trees[-1]) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    pages = "".join(open(p, encoding="utf-8").read() for p in glob.glob(os.path.join(mod_dir, "templates", "*.html")))
    scripts = {n for n in (os.path.basename(p) for p in glob.glob(os.path.join(mod_dir, "static", "*.js")))
               if any(n in x for x in named) or n in pages}   # (a URL to it, or a page template's tag)
    if any(any(t in x for x in named) for t in
           (os.path.basename(p) for p in glob.glob(os.path.join(mod_dir, "templates", "*.html")))):
        kinds.add("template")
    for tree in trees:
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            kw = {k.arg for k in node.keywords}
            name = node.func.attr
            if name == "offer_client_service":
                scripts -= {k.value.value for k in node.keywords
                            if k.arg == "script" and isinstance(k.value, ast.Constant)}
            if name in _PANE_CALLS and "desktop" not in kw:
                kinds.add(_PANE_CALLS[name])
            # a web_call with url= / run= runs for the other front ends: not web-only
            if name == "add_button" and "web_call" in kw and not kw & {"desktop", "url", "run"}:
                kinds.add("button")
    if scripts:
        kinds.add("script")
    return kinds


def test_self_drawn_web_ui_declares_its_desktop_panel():
    found = {}
    for d in sorted(glob.glob(os.path.join(ROOT, "modules", "*"))):
        if os.path.isdir(d) and not os.path.basename(d).startswith("_"):
            k = _custom_ui(d)
            if k:
                found[os.path.basename(d)] = k
    new = {m: sorted(k - CUSTOM_UI_DEBT.get(m, set())) for m, k in found.items()
           if k - CUSTOM_UI_DEBT.get(m, set())}
    assert not new, ("self-drawn web UI without a desktop panel (use host.add_panel, or declare "
                     f"desktop=<panel id>): {new}")
    fixed = {m: sorted(k - found.get(m, set())) for m, k in CUSTOM_UI_DEBT.items() if k - found.get(m, set())}
    assert not fixed, f"no longer self-drawn: take these out of CUSTOM_UI_DEBT: {fixed}"


def test_converted_modules_ship_no_ui_code():
    """iqa_train and the fetch family are declared panels only."""
    for mod in ("iqa_train", "fetch", "gallerydl", "ytdlp", "immich_import", "google_photos_import",
                "apple_photos_import", "webcomic", "scrape"):
        assert not _custom_ui(os.path.join(ROOT, "modules", mod)), mod


def test_iqa_train_panel_declares_and_answers_without_its_model():
    """The module needs torch to load in the app; its panel is plain declarations, so it can
    be checked on a bare host: the view answers even with no personal scorer."""
    h, app = _host()
    h._current_module = "iqa_train"
    iqt.register(h)
    p = next(x for x in h.ui["panels"] if x["id"] == "iqa_train")
    assert p["where"] == {"kind": "left", "arg": "tools", "host": "trainer"}
    view_url = next(b for b in p["blocks"] if b["type"] == "status")["url"]
    with app.test_request_context("/"):
        pass
    v = app.test_client().get(view_url).get_json()
    assert v["success"] and "build" in v["disabled"] and "stop" in v["disabled"]   # no scorer, not running
    form = next(b for b in p["blocks"] if b["type"] == "form")
    assert {a["id"] for a in form["actions"]} == {"build", "pack", "bench", "stop"}
    assert {f["key"] for f in form["fields"]} >= {"sizes_text", "sizes", "datasets_text", "required", "epochs"}


def test_view_image_is_a_local_route_or_data_url():
    """! `image` in a view (a QR code): a module route or a data: URL; anything else is dropped."""
    b = schema.status_blocks({"image": {"src": "data:image/png;base64,AAAA", "alt": "QR"}})["blocks"]
    assert b == [("image", "data:image/png;base64,AAAA", "QR", 160)]
    assert schema.status_blocks({"image": {"src": "/api/twofactor/qr.png", "size": 96}})["blocks"][0][3] == 96
    assert schema.status_blocks({"image": {"src": "https://elsewhere/x.png"}})["blocks"] == []


def test_row_action_key_and_context_lists():
    """! A strip button's shortcut is one letter; a list in a dialog's context reaches a
    status GET as JSON and back through ui.arg_list."""
    assert ui.row_action("F", url="/x", key="F")["key"] == "f"
    with pytest.raises(ValueError):
        ui.row_action("F", url="/x", key="ctrl+f")
    q = schema.context_query({"filenames": ["a,b.jpg", "c.jpg"], "album": "", "filename": "x.jpg"})
    args = {k: v[0] for k, v in parse_qs(q).items()}
    assert "album" not in args and ui.arg_list(args, "filenames") == ["a,b.jpg", "c.jpg"]
    assert ui.arg_list(args, "filename") == ["x.jpg"] and ui.arg_list(args, "none") == []


def test_entry_thumb_route():
    """! An entry's own thumbnail route wins over /api/thumb (only a route of this server)."""
    assert schema.entry_thumb({"filename": "a.jpg", "thumb_url": "/api/trash/thumb/7"}) == "/api/trash/thumb/7"
    assert schema.entry_thumb({"filename": "a.jpg", "thumb_url": "https://x/y.jpg"}) == "a.jpg"
    assert schema.entry_thumb({"filename": "a.epub", "cover_url": "/api/x/cover/a.epub?v=1"}) == "/api/x/cover/a.epub?v=1"
    assert schema.entry_thumb({"filename": "a.epub", "cover_url": ""}) == ""


def test_a_picture_fills_its_tile_undistorted():
    from desktop import layout
    assert layout.cover_uv(100, 100, 50, 50) == ((0, 0), (1, 1)) == layout.cover_uv(0, 0, 5, 5)
    assert layout.cover_uv(400, 100, 100, 100) == ((0.375, 0), (0.625, 1))
    assert layout.cover_uv(100, 200, 100, 100) == ((0, 0.25), (1, 0.75))


def test_entry_kinds_may_be_select_only():
    h = SimpleNamespace(ui={"entry_kinds": []}, _current_module="m")
    Host.add_entry_kind(h, "archived", opens="select")
    assert h.ui["entry_kinds"][0]["opens"] == "select"
    with pytest.raises(ValueError):
        Host.add_entry_kind(h, "x", opens="explode")


def test_form_columns_is_one_to_three():
    assert ui.form("f", [ui.field("a", "A", group="G")], columns=2)["columns"] == 2
    assert ui.form("f")["columns"] == 1
    with pytest.raises(ValueError):
        ui.form("f", columns=4)


def test_buttons_for_a_gallery_view():
    """! A button declared views= shows in those gallery views only (the trash's Restore)."""
    mui = {"buttons": [{"area": "gallery_bulk", "id": "a", "needs": "selection", "views": None},
                       {"area": "gallery_bulk", "id": "r", "needs": "selection", "views": ["trash"]},
                       {"area": "gallery_bulk", "id": "g", "needs": "selection", "views": ["grid"]}],
           "gallery_views": [{"id": "trash", "url": "/api/ui/trash/view/trash/list"}]}
    ids = lambda v: [b["id"] for b in schema.buttons_for(mui, ("gallery_bulk",), view=v)]
    assert ids("grid") == ["a", "g"] and ids("trash") == ["a", "r"] and len(ids(None)) == 3
    assert schema.gallery_view(mui, "trash")["url"].endswith("/list") and schema.gallery_view(mui, "x") is None


def test_view_tabs_sections_and_form_results():
    """! The view keys the original module tabs needed: `tabs` (Stats' box), `sections`
    (collapsible groups: datasets' zoos, version's releases) and a form's `result`
    (the new API key shown in the form)."""
    v = schema.view_blocks({"tabs": [{"id": "a", "label": "A (1)", "view": {"lines": ["x"]}}],
                            "sections": [{"title": "Zoo", "note": "(2)", "open": True,
                                          "view": {"table": {"rows": [["d1", ""]]}}}]})
    kinds = [b[0] for b in v["blocks"]]
    assert kinds == ["section", "tabs"]
    sec, tabs = v["blocks"]
    assert sec[1:4] == ("Zoo", "(2)", True) and sec[4][0][0] == "table"
    assert tabs[1][0][:2] == ("a", "A (1)") and tabs[1][0][2][0] == ("text", "x", None)
    st = schema.FormState(ui.form("new", [ui.field("name", "Name")]))
    st.apply({"result": {"state": "Copy it now", "pre": "cim_x"}})
    assert st.result["pre"] == "cim_x"


def test_drawer_and_view_places_and_filter_fields():
    assert ui.parse_place("drawer")["kind"] == "drawer"
    assert ui.parse_place("view:trash") == {"kind": "view", "arg": "trash", "host": None}
    for bad in ("drawer:x", "view:"):
        with pytest.raises(ValueError):
            ui.parse_place(bad)
    assert ui.field("user_id", "Account", "select", options=[["", "-"]], context=True)["context"] is True
    assert "context" not in ui.field("x", "X")


def test_scope_place_row_action_scope_and_selection():
    """! A listing scope's banner (place "scope:<arg>"), a row action that sets the scope
    and one that posts the gallery's selection; the desktop reads a banner's reorder route
    and moves a dragged tile as the web page does."""
    assert ui.parse_place("scope:album") == {"kind": "scope", "arg": "album", "host": None}
    with pytest.raises(ValueError):
        ui.parse_place("scope:")
    assert ui.parse_place("area:editor_fields")["arg"] == "editor_fields"
    assert ui.row_action("Open", scope={"album": "Trip"}) == {"label": "Open", "variant": "secondary",
                                                              "scope": {"album": "Trip"}}
    assert ui.row_action("Rm", url="/x", needs="selection")["needs"] == "selection"
    for bad in ({"scope": {"a": 1, "b": 2}}, {"scope": {"album": "x"}, "url": "/x"}, {"needs": "selection"},
                {"url": "/x", "needs": "file"}):
        with pytest.raises(ValueError):
            ui.row_action("x", **bad)
    v = schema.view_blocks({"lines": ["Album: Trip"], "reorder": "/api/x/order"})
    assert v["reorder"] == "/api/x/order" and schema.view_blocks({"lines": []})["reorder"] is None
    assert schema.moved_order(["a", "b", "c", "d"], "a", "c") == ["b", "c", "a", "d"]
    assert schema.moved_order(["a", "b", "c", "d"], "d", "b") == ["a", "d", "b", "c"]
    assert schema.moved_order(["a", "b"], "a", "x") == ["a", "b"]
    mui = {"panels": [{"id": "s", "where": {"kind": "scope", "arg": "album", "host": None}}]}
    assert [p["id"] for p in schema.panels_at(mui, "scope")] == ["s"]


def test_row_action_tab_and_settings_field_kinds(client):
    """A view's row action can show a left tab or a Settings pane; a json settings field
    round-trips its value through the desktop's coerce; a rows column with options is a
    dropdown and the columns are resolved per request."""
    assert ui.row_action("Review", tab="review") == {"label": "Review", "variant": "secondary", "tab": "review"}
    assert ui.row_action("Backups", tab="settings:backup")["tab"] == "settings:backup"
    with pytest.raises(ValueError):
        ui.row_action("x", tab="review", url="/api/x")
    spec = schema.field_spec({"key": "pipeline_tree", "kind": "json", "value": {"start": "a"}})
    assert spec["kind"] == "json" and schema.coerce(spec, '{"start": "b"}') == {"start": "b"}
    with pytest.raises(ValueError):
        schema.coerce(spec, "{not json")
    fields = {f["key"]: f for f in client.get("/api/modules").get_json()["settings_fields"]}
    if "pipeline_tree" in fields:
        assert fields["pipeline_tree"]["kind"] == "json" and isinstance(fields["pipeline_tree"]["value"], dict)
    if "actions_list" in fields:
        cols = {c["key"]: c for c in fields["actions_list"]["columns"]}
        assert set(cols) == {"name", "kind", "star", "option", "value"}
        kinds = [o[0] for o in cols["kind"]["options"]]
        assert "posterize" in kinds and "color" in kinds
        # the option follows the row's tool: a dropdown of that tool's own choices
        assert any(o[0] == "sepia" for o in cols["option"]["variants"]["color"]["options"])
        # and the desktop's coerce keeps the list as rows
        spec = schema.field_spec(fields["actions_list"])
        sent = schema.coerce(spec, fields["actions_list"]["value"])
        keep = lambda rows: [(r["id"], r["star"], bool(r.get("locked"))) for r in rows]
        assert keep(sent) == keep(fields["actions_list"]["value"])
        assert all(isinstance(r["star"], bool) for r in sent)


def test_declared_settings_panels_answer(client):
    """Settings drawn from declarations (Integrity, Upscale, Reorganize) answer their views."""
    ui_ = client.get("/api/module_ui").get_json()
    panels = {p["id"]: p for p in ui_.get("panels", [])}
    for pid in ("integrity_tools", "reorganize_pane", "upscale_recent"):
        if pid not in panels:
            continue
        for b in panels[pid]["blocks"]:
            if b.get("type") == "status":
                d = client.get(b["url"]).get_json()
                v = d.get("view", d)
                assert any(k in v for k in ("lines", "list", "note", "items")), (pid, v)
    if "integrity_tools" in panels:
        url = next(b["url"] for b in panels["integrity_tools"]["blocks"] if b.get("type") == "status")
        acts = (client.get(url).get_json().get("view") or client.get(url).get_json())["actions"]
        assert any(a.get("tab") == "review" for a in acts)


def test_date_time_kinds_and_read_only_fields():
    """Date / time / datetime are core field kinds (each front end draws its picker), and
    editable=False shows a field in its place without posting it (a camera's EXIF tag)."""
    for kind in ("date", "time", "datetime"):
        assert ui.field("d", "Day", kind)["kind"] == kind
    ro = ui.field("make", "Make", editable=False)
    assert ro["editable"] is False and "editable" not in ui.field("x", "X")
    st = schema.FormState(ui.form("f", [ro, ui.field("artist", "Artist"), ui.field("when", "When", "datetime")]))
    st.fill({"make": "Canon", "artist": "me", "when": "2019-07-04T15:30:00"}, force=True)
    assert st.values() == {"artist": "me", "when": "2019-07-04T15:30:00"}, "a read-only field is not posted"
    # the desktop's picker values
    assert schema.normalize_datetime("date", "2019-7-4") == "2019-07-04"
    assert schema.normalize_datetime("time", "9:05") == "09:05:00"
    assert schema.normalize_datetime("datetime", "2019-07-04 15:30") == "2019-07-04T15:30:00"
    assert schema.normalize_datetime("date", "2019-02-30") is None
    assert schema.normalize_datetime("time", "") == ""
    assert schema.join_datetime("datetime", (2019, 7, 4), (15, 30, 0)) == "2019-07-04T15:30:00"
    assert schema.split_datetime("2019-07-04T15:30:05") == ((2019, 7, 4), (15, 30, 5))


def test_tiles_reply_is_documented_and_drawn_by_both_front_ends():
    assert "tiles {filename: {field: value}}" in ui.__doc__
    root = os.path.join(os.path.dirname(__file__), "..")
    for path, needle in (("static/module_panels.js", "refreshTiles(d.tiles)"),
                         ("static/module_ui.js", "refreshTiles(d.tiles)"),
                         ("static/gallery.js", "function refreshTiles"),
                         ("desktop/panels.py", 'd.get("tiles")'),
                         ("desktop/app.py", 'reply.get("tiles")')):
        with open(os.path.join(root, path), encoding="utf-8") as f:
            assert needle in f.read(), path


def test_what_follows_from_other_declarations_is_worked_out(host, client):
    """A tab takes the pane because a left tab claims it or its kinds are no pictures, and a
    panel is desktop-only because something names it: no module says either itself."""
    ui = client.get("/api/module_ui").get_json()
    tabs = {t["id"]: t["mode_tab"] for t in ui["controls_tabs"]}
    want = {"book": True, "book_fmt": True, "comic": True, "music": True, "person": True, "tv": True,
            "movie_edit": True, "trainer": True, "owner": False, "versions": False}
    assert {k: v for k, v in tabs.items() if k in want} == {k: v for k, v in want.items() if k in tabs}
    assert "book" in tabs and "person" in tabs
    named = {c["desktop"] for c in host.ui["custom_ui"] if c["desktop"]}
    assert named and not [p["id"] for p in ui["panels"] if p["id"] in named and p["web"]]
    said_twice = [p["id"] for p in host.ui["panels"] if p["id"] in named and not p["web"]]
    assert not said_twice, f"drop web=False: desktop= already says it ({said_twice})"


def test_a_picture_tab_with_kinds_does_not_take_the_pane(host):
    e = lambda *kinds: {"id": "not_claimed", "kinds": list(kinds)}
    takes = lambda *kinds: host.ui_derived("controls_tabs", e(*kinds))["mode_tab"]
    assert [takes(), takes("image"), takes("image", "book"), takes("book")] == [False, False, False, True]