"""! @file
@brief Every UI surface and every route it calls is gated on a registered feature: the
declared UI (buttons, panels, settings sections, tabs and panes, gallery views, tile badges,
overlays, client services, search providers and tokens, AI actions, user settings, settings
fields) and every route of the running app, built with all modules on. What is public or
open to any signed-in user on purpose is listed below with the reason. A UI element is never
gated weaker than the route it calls, and a requester without the feature is neither sent the
UI (the web page's and the desktop app's declarations) nor let through by the route."""
import functools
import glob
import os
import re
from types import SimpleNamespace

import pytest
from flask import Flask

import features
from cimtest import signed_in_as
from desktop import schema
from modules.config_registry import ConfigRegistry
from modules.host import Host

LEVEL = {"read": 1, "write": 2}
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

## @brief Declared UI kinds that carry no feature of their own, and why.
UNGATED_KINDS = {
    "entry_kind": "how front ends draw entries a search provider lists; the provider is gated",
    "custom_ui": "a record of UI a module draws itself; its tab, pane or button is gated",
    "centre_pane": "a template opened only from a gated tab, button or listing; its routes are gated",
    "app_modal": "a template opened only from a gated button; its routes are gated",
}

## @brief Declared UI elements open to every signed-in user, and why.
UNGATED_UI = {
    ("user_setting", "language"): "the user's own display language",
    ("user_setting", "search_quick_filters"): "the user's own search chips",
    ("user_setting", "gallery_libraries"): "which library sections the user's gallery shows",
    ("user_setting", "media_settings_view"): "simple or expert view of Settings > Media",
    **{("search_type", p): "sorts / filters by file properties every gallery reader sees"
       for p in ("sort:", "ratio:", "orient:", "mp:", "pixels:", "name:", "people:", "ext:", "path:",
                 "desc:", "artist:", "event:", "lang:", "kind:")},
}

## @brief Routes any signed-in user reaches without a feature gate, and why.
SIGNED_IN_ROUTES = {
    "/": "the page itself; the module UI it inlines is filtered per user",
    "/api/auth/logout": "ends the caller's own session",
    "/api/auth/me": "the caller's own account",
    "/api/auth/password": "changes the caller's own password (old password checked)",
    "/api/audit_log": "admins only, checked in the view",
    "/api/branding/logo": "the header logo",
    "/api/client_log": "a browser error into the server log",
    "/api/i18n": "the UI strings",
    "/api/info": "Settings > Info and the search box's token list; module sections carry a feature",
    "/api/metadata/write": "checks write on meta.<kind> in the view",
    "/api/metadata/fields": "field names only; values go through read / write",
    "/api/metadata/fields/read": "checks each key's feature in the view",
    "/api/metadata/fields/write": "checks each key's feature in the view",
    "/api/module_assets": "the module scripts the page loads",
    "/api/module_ui": "the declared UI, filtered to what the caller may use",
    "/api/desktop_code": "the enabled modules' desktop code: the same files as their served "
                         "static/*.js counterparts, nothing private (the desktop app decides whether to run it)",
    "/api/modules": "module list; settings tabs and fields only of tabs the caller may read",
    "/api/sections": "the library sections (page tabs, upload.py --dest)",
    "/api/state": "page bootstrap, no secrets",
    "/api/workers": "the header's background job indicator",
    "/api/update_settings": "checks every key against the permission of the tab that owns it",
    "/api/user/settings": "the caller's own preferences; feature-gated keys checked per key",
    "/modules/<module_id>/static/<path:filename>": "module scripts and styles",
    "/web/<path:filename>": "web front end scripts and styles",
    "/api/acl/me": "the caller's own upload scopes",
    "/api/profile/picture/<int:user_id>.jpg": "avatars shown beside user names",
    "/api/theme": "the caller's theme, needed to draw any page",
}

## @brief Prefixes past the login gate (host.add_public_prefix), and why each is safe.
PUBLIC_PREFIXES = {
    "/static/": "core scripts and styles",
    "/api/transport/pub/": "whether plain HTTP is accepted here; no secrets",
    "/api/family_share/inbound/": "paired servers and phones; every request is checked against the pairing",
    "/api/shared_links/pub/": "share links: token, expiry and password checked on every request",
    "/s/": "the share link page; same checks",
    "/api/oidc/": "single sign-on start and callback",
    "/api/remote_access/pub/": "how to reach this server from outside; no secrets",
    "/api/slideshow_cast/pub/": "the cast receiver; the cast session token is checked",
}

## @brief (UI element id, route) pairs whose route is gated on another feature on purpose.
OTHER_FEATURE = {
    ("region_review", "/api/review_boxes"): "posted by the Review dialog only, which tab.review gates",
}



def _loaded(app, module_id):
    """! @brief Is the module registered on this server? Enabled is not enough: a plugin
    whose packages are missing (map without its Leaflet extras, say) is enabled but never
    registers its features or routes."""
    reg = app.module_registry
    plugin = reg._plugins.get(module_id)
    return reg.is_core(module_id) if plugin is None else bool(plugin.registered)

def _ui_items(app, host):
    """! @brief (kind, id, module, feature, level, [(url, method)]) of every declared UI element."""
    ui, out = host.ui, []
    for b in ui["buttons"]:
        urls = [(b["url"], "POST")] if b.get("url") and not b.get("opens") and not b.get("web_call") else []
        out.append(("button", b["id"], b["module_id"], b["feature"], b.get("level") or "write", urls))
    for s in ui["sections"]:
        urls = ([(s["status_url"], "GET")] if s.get("status_url") else []) + \
               [(a["url"], "POST", a.get("level") or "write") for a in s["actions"]]
        out.append(("settings_section", s["id"], s["module_id"], s["feature"], "read", urls))
    for p in ui["panels"]:
        urls = []
        for b in p["blocks"]:
            if b.get("type") == "status" and isinstance(b.get("url"), str):
                urls.append((b["url"], "GET"))
            if b.get("type") == "form":
                if isinstance(b.get("fields_url"), str):
                    urls.append((b["fields_url"], "POST"))
                urls += [(a["url"], "POST", a.get("level") or "write") for a in b.get("actions") or [] if a.get("url")]
        out.append(("panel", p["id"], p["module_id"], p["feature"], "read", urls))
    for k in ("left_tabs", "controls_tabs", "tile_badges", "client_services", "entry_kinds", "custom_ui"):
        for e in ui[k]:
            uid = e.get("id") or e.get("field") or e.get("name") or e.get("kind")
            urls = [(v, None) for v in e.values() if k == "client_services" and isinstance(v, str)
                    and v.startswith("/api/")]
            out.append((k.rstrip("s"), uid, e.get("module_id"), e.get("feature"), "read", urls))
    for v in ui["gallery_views"]:
        out.append(("gallery_view", v["id"], v["module_id"], v["feature"], "read", [(v["url"], "GET")]))
    for c in host.controls_panes:
        out.append(("controls_pane", c["tab_id"], c["module_id"], c["feature"], "read", []))
    for p in host.left_panes:
        out.append(("left_pane", p["template"], p["module_id"], p.get("feature"), "read", []))
    for kind, rows in (("centre_pane", host.centre_panes), ("app_modal", host.app_modals)):
        out += [(kind, r["template"], r["module_id"], None, "read", []) for r in rows]
    for name, o in host.overlays.items():
        out.append(("overlay", name, o["module_id"], o["feature"], "read", []))
    for fn in host.search_providers:
        out.append(("search_provider", f"{fn.__module__}.{fn.__qualname__}", None,
                    host.search_provider_features.get(id(fn)), "read", []))
    for prefix, h in host.search_help.items():
        out.append(("search_type", prefix, h["module_id"], host.search_type_features.get(prefix), "read", []))
    for g_ in host.ai_action_groups:
        out.append(("ai_actions", g_["source"], g_["module_id"], g_["feature"], "write", []))
    for key, s in host.user_settings.items():
        out.append(("user_setting", key, s["module_id"], s["feature"], "write", []))
    for t in host.settings_tabs:
        out.append(("settings_tab", t["id"], t["module_id"], t["feature"], "read", []))
    for f in host.settings_fields:
        tab = app._settings_tab_for_key(f["key"])
        out.append(("settings_field", f["key"], f["module_id"],
                    features.settings_tab_feature(tab) if tab else None, "write", []))
    return [i for i in out if not i[2] or _loaded(app, i[2])]


def _view_for(app, url, method):
    """! @brief The view function a request would reach, or None."""
    adapter = app.app.url_map.bind("localhost")
    for m in ([method] if method else ["GET", "POST"]):
        try:
            ep, _args = adapter.match(url.split("?")[0], method=m)
            return app.app.view_functions[ep]
        except Exception:
            continue
    return None


def test_every_ui_element_is_gated(app, host):
    """! @brief A declared UI element without a feature is shown to every signed-in user:
    gate it (the module's own feature is the default when it owns one) or list it above."""
    bad = []
    for kind, uid, mod, feature, _level, _urls in _ui_items(app, host):
        if feature:
            if not features.is_registered(feature):
                bad.append(f"{mod}: {kind} {uid} gated on unregistered {feature!r}")
        elif kind not in UNGATED_KINDS and (kind, uid) not in UNGATED_UI:
            bad.append(f"{mod or 'core'}: {kind} {uid}")
    assert not bad, "UI without a feature gate:\n" + "\n".join(bad)


def test_every_route_is_gated_or_documented(app):
    """! @brief A route with no feature gate, no admin check and no public prefix is open to
    every signed-in user: gate it, or list it above with the reason."""
    bad = []
    for rule in app.app.url_map.iter_rules():
        view = app.app.view_functions[rule.endpoint]
        if getattr(view, "_cim_gate", None) or getattr(view, "_cim_admin", False):
            continue
        if app._auth.is_public(rule.rule.split("<")[0]) or rule.rule in SIGNED_IN_ROUTES:
            continue
        bad.append(f"{rule.rule} ({rule.endpoint})")
    assert not bad, "routes without a feature gate:\n" + "\n".join(sorted(bad))


def test_public_prefixes_are_documented(app):
    """! @brief Every prefix past the login gate is one of the known, checked ones."""
    unknown = [p for p in app._auth._PUBLIC_PREFIXES if p not in PUBLIC_PREFIXES]
    assert not unknown, f"public prefixes nobody reviewed: {unknown}"


def test_ui_is_never_weaker_than_its_route(app, host):
    """! @brief The route a UI element calls is gated, on the element's feature, at least at
    the level the element implies (a button that writes needs a route that checks write)."""
    bad = []
    for kind, uid, mod, feature, level, urls in _ui_items(app, host):
        for spec in urls:
            url, method = spec[0], spec[1]
            need = spec[2] if len(spec) > 2 else (level if kind == "button" else "read")
            view = _view_for(app, url, method)
            if view is None:
                bad.append(f"{mod}: {kind} {uid} -> {url}: no such route")
                continue
            gate, admin = getattr(view, "_cim_gate", None), getattr(view, "_cim_admin", False)
            if not gate:
                if not admin and url not in SIGNED_IN_ROUTES:
                    bad.append(f"{mod}: {kind} {uid} -> {url}: route not gated")
                continue
            if kind == "client_service" or (uid, url) in OTHER_FEATURE:
                continue
            if feature and gate[0] != feature:
                bad.append(f"{mod}: {kind} {uid} ({feature}) -> {url} ({gate[0]})")
            elif LEVEL[gate[1]] < LEVEL[need]:
                bad.append(f"{mod}: {kind} {uid} needs {need} -> {url} checks {gate[1]}")
    assert not bad, "UI gated differently from its route:\n" + "\n".join(bad)


def _user(perms):
    """! @brief A non-admin "custom" account with these overrides."""
    return {"id": 9911, "username": "ui_security", "is_admin": False, "role": "custom", "source": "local",
            "group_id": None, "perms": {}, "features": features.effective_permissions("custom", perms)}


def _export_buttons(ui):
    """! @brief The export module's buttons in a declaration (web) and as the desktop app picks them."""
    web = [b for b in ui["buttons"] if b.get("module_id") == "export"]
    desk = [b for b in schema.buttons_for(ui, ("editor_actions", "gallery_bulk", "album_tools"))
            if b.get("module_id") == "export"]
    return web, desk


def test_denied_user_gets_no_ui_and_403(app, client, host):
    """! @brief Without the export feature neither front end is sent the Export buttons and
    the routes refuse; with read (export only downloads) both work."""
    if not _loaded(app, "export"):
        pytest.skip("export module off")
    run = next(b["url"] for b in host.ui["buttons"] if b["id"] == "export_selection")
    with signed_in_as(app, _user({"export": "block"})):
        web, desk = _export_buttons(client.get("/api/module_ui").get_json())
        assert web == [] and desk == []
        assert client.post("/api/export", json={"files": ["x.png"]}).status_code == 403
        assert client.post(run, json={"filenames": ["x.png"]}).status_code == 403
    with signed_in_as(app, _user({"export": "read"})):
        web, desk = _export_buttons(client.get("/api/module_ui").get_json())
        assert web and desk
        assert client.post("/api/export", json={"files": ["missing_ui_security.png"]}).status_code == 404


def test_panel_actions_follow_their_level(app, client):
    """! @brief A panel shown at read leaves out the actions that need write (API keys: the
    list shows, Create does not)."""
    if not _loaded(app, "api_keys"):
        pytest.skip("api_keys module off")

    def actions(perms):
        with signed_in_as(app, _user(perms)):
            ui = client.get("/api/module_ui").get_json()
        panel = next((p for p in ui["panels"] if p["id"] == "api_keys"), None)
        return None if panel is None else {a["id"] for b in panel["blocks"] for a in b.get("actions") or []}
    assert actions({"api_keys": "block"}) is None
    assert "create" not in actions({"api_keys": "read"})
    assert "create" in actions({"api_keys": "write"})
    with signed_in_as(app, _user({"api_keys": "read"})):
        assert client.post("/api/auth/keys/create", json={"name": "x"}).status_code == 403


def test_settings_of_unreadable_tabs_are_not_served(app, client):
    """! @brief /api/modules carries setting values: only of tabs the requester may read."""
    with signed_in_as(app, _user({"settings.modules": "block", "settings.models": "block"})):
        d = client.get("/api/modules").get_json()
    tabs = {app._settings_tab_for_key(f["key"]) for f in d["settings_fields"]}
    assert "modules" not in tabs and "models" not in tabs
    assert all(t["feature"] not in ("settings.modules", "settings.models") for t in d["settings_tabs"])


def test_ai_actions_follow_their_feature(app, client, host):
    """! @brief An AI action gated on a feature is neither listed nor run for a requester
    without it, whatever their ai_tooling level."""
    grp = next((g_ for g_ in host.ai_action_groups if g_["feature"] and g_["feature"] != "ai_tooling"
                and (not g_["module_id"] or _loaded(app, g_["module_id"]))), None)
    if grp is None:
        pytest.skip("no feature-gated AI action loaded")
    acts = list(grp["list"]())
    aid = f"{grp['source']}:{acts[0]['id']}"
    with signed_in_as(app, _user({"ai_tooling": "write", grp["feature"]: "block"})):
        listed = {a["id"] for t in client.get("/api/ai/actions").get_json()["groups"] for a in t["actions"]}
        assert aid not in listed
        r = client.post("/api/ai/run", json={"action": aid, "filename": "x.png"}).get_json()
        assert not r["success"]


# -- the host's defaults, on a host of its own --------------------------------------------
def _host(can):
    """! @brief A Host on its own Flask app whose requester may read what `can(feature, level)` says."""
    def require(key, level="read", **kw):
        def deco(fn):
            @functools.wraps(fn)
            def gated(*a, **k):
                return fn(*a, **k)
            gated._cim_gate = (key, level)
            return gated
        return deco
    core = SimpleNamespace(auth=SimpleNamespace(require_feature=require), features=features,
                           capability_denials=lambda: {}, t=lambda key, default=None, **p: default or key)
    h = Host(app=Flask("ui_security_test"), db=lambda: None, config={}, logger=SimpleNamespace(
        info=lambda *a: None, warning=lambda *a: None, error=lambda *a: None), thread_manager=None,
        media_dir=".", safe_path=lambda root, rel: os.path.join(root, rel), save_config=lambda: None,
        config_registry=ConfigRegistry(), core=core)
    h.can = can
    return h


def test_ui_defaults_to_the_modules_only_feature():
    """! @brief A module that owns one feature gets its UI and the routes made for it gated on
    that feature without naming it; one that owns several must name one."""
    h = _host(lambda f, level="read": True)
    h._current_module = "cimsec_one"
    h.register_feature("cimsec.one", "UI security test", section="cimsec", section_label="UI security test")
    h.add_button("gallery_bulk", "go", "Go", run=lambda body: None, needs="selection")
    h.add_panel("cimsec_panel", "P", place="dialog", blocks=[h.kit.text("x")])
    h.add_tile_badge("cimsec_field", "B")
    h.register_search_provider(lambda text, folder, structured=None: [])
    btn = h.ui["buttons"][-1]
    assert btn["feature"] == "cimsec.one" and btn["level"] == "write"
    assert h.app.view_functions[next(r["endpoint"] for r in h.routes if r["rule"] == btn["url"])]._cim_gate \
        == ("cimsec.one", "write")
    assert h.ui["panels"][-1]["feature"] == "cimsec.one"
    assert h.ui["tile_badges"][-1]["feature"] == "cimsec.one"
    assert list(h.search_provider_features.values()) == ["cimsec.one"]
    h._current_module = "cimsec_two"
    for k in ("cimsec.a", "cimsec.b"):
        h.register_feature(k, k, section="cimsec", section_label="UI security test")
    h.add_button("gallery_bulk", "two", "Two", url="/api/x")
    assert h.ui["buttons"][-1]["feature"] is None
    h.add_panel("cimsec_settings", "S", place="settings", blocks=[h.kit.text("x")])
    assert h.ui["panels"][-1]["feature"] == "settings.cimsec_settings"


def test_gated_search_token_passes_on_or_matches_nothing():
    """! @brief A requester without a token's feature gets the previous handler of the prefix
    (another module's values of a shared prefix such as is:), else no match."""
    allowed = {"cimsec.tok": False}
    h = _host(lambda f, level="read": allowed.get(f, True))
    h._current_module = "cimsec_tok"
    h.register_search_type("cimsec:", lambda tok, v: ("prev = ?", [v]))
    h.register_search_type("cimsec:", lambda tok, v: ("mine = ?", [v]), feature="cimsec.tok")
    h.register_search_type("cimsec2:", lambda tok, v: ("mine = ?", [v]), feature="cimsec.tok")
    assert h.search_types["cimsec:"]("cimsec:a", "a") == ("prev = ?", ["a"])
    assert h.search_types["cimsec2:"]("cimsec2:a", "a") == ("0", [])
    allowed["cimsec.tok"] = True
    assert h.search_types["cimsec:"]("cimsec:a", "a") == ("mine = ?", ["a"])


# -- module scripts that post to write routes ---------------------------------------------
## @brief (script, route feature) pairs whose write controls are not behind a write gate of
## that feature in the script itself, and why that is safe.
_SETTINGS_PANE = "drawn in its Settings pane, which carries data-write-gate and is re-gated on every change (tiers.js)"
_DECLARED = "opened only by its declared button (module.py), which a reader is never sent"
SCRIPT_WRITE_GATE_EXEMPT = {
    ("modules/encoding/static/media_settings.js", "settings.media"): _SETTINGS_PANE,
    ("modules/library_pipeline/static/library_pipeline.js", "settings.pipeline"): _SETTINGS_PANE,
    ("modules/pipeline/static/pipelines.js", "settings.pipeline"): _SETTINGS_PANE,
    ("modules/pipeline_graph/static/pipeline_graph.js", "settings.pipeline"): _SETTINGS_PANE,
    ("modules/ownership/static/ownership.js", "settings.sharing"): _SETTINGS_PANE,
    ("modules/ownership/static/ownership.js", "settings.users"): "the reset button goes in Settings > Users rows; "
                                                                  + _SETTINGS_PANE,
    ("modules/ownership/static/ownership.js", "data.upload"): "adds the scope to the core uploader's own posts; "
                                                              "draws no upload control",
    ("modules/vlm/static/book_tools.js", "ai.llm"): "registerBookTool (books.js) write-gates every tool on its feature",
    # the buttons that open these are declared in Python now (host.add_button): the server
    # leaves them out of a reader's /api/module_ui (test_declared_write_buttons_reach_writers_only)
    ("modules/meta_editor/static/meta_editor.js", "annot.meta"): _DECLARED,
    ("modules/comics/static/comic.js", "comics.make"): _DECLARED,
    ("modules/reorganize/static/reorganize.js", "reorganize"): _DECLARED,
}

_JS_STR = r"""(['"`])((?:\\.|(?!\1).)*)\1"""


def _script_api_literals(src):
    """! @brief (paths, bases) a script names: "/api/..." literals and template strings (a
    ${...} part becomes one path segment), and the "/api/.../" constants it joins paths to
    (const API = "/api/meta_editor/"; API + "save"), which stand for every route under them."""
    consts = {m.group(1): m.group(3) for m in re.finditer(
        r"""\bconst\s+(\w+)\s*=\s*(['"])(/api/[^'"]*)\2\s*;""", src)}
    out = set()
    for m in re.finditer(_JS_STR, src):
        s = m.group(2)
        for name, val in consts.items():
            s = s.replace("${" + name + "}", val)
        if s.startswith("/api/"):
            out.add(re.sub(r"\$\{[^}]*\}", "x", s).split("?")[0])
    return out, {v for v in consts.values() if v.endswith("/")}


def _script_write_gates(src):
    """! @brief The feature keys a script gates writes on: data-write-gate (markup, attrs or
    setAttribute) and CIMFeatures.canWrite, with simple string constants resolved."""
    consts = {m.group(1): m.group(3) for m in re.finditer(
        r"""\bconst\s+(\w+)\s*=\s*(['"])([\w.]+)\2\s*;""", src)}
    keys = set(re.findall(r"""data-write-gate=\\?["']([\w.]+)""", src))
    keys |= set(re.findall(r"""["']data-write-gate["']\s*[:,]\s*["']([\w.]+)["']""", src))
    keys |= set(re.findall(r"""canWrite\(\s*["']([\w.]+)["']""", src))
    for name in re.findall(r"""data-write-gate=["']\s*\+\s*(\w+)|["']data-write-gate["']\s*[:,]\s*(\w+)\b|"""
                           r"""canWrite\(\s*(\w+)\s*\)|data-write-gate="\$\{(\w+)\}""", src):
        keys |= {consts[n] for n in name if n in consts}
    return keys


def _write_routes(app):
    """! @brief {endpoint: (rule, feature)} of every POST route that checks write."""
    out = {}
    for rule in app.app.url_map.iter_rules():
        if "POST" not in (rule.methods or ()):
            continue
        gate = getattr(app.app.view_functions[rule.endpoint], "_cim_gate", None)
        if gate and gate[1] == "write":
            out[rule.endpoint] = (rule.rule, gate[0])
    return out


def _routes_named(app, routes, lit):
    """! @brief The write route (rule, feature) a script's path names, or None."""
    try:
        ep, _ = app.app.url_map.bind("localhost").match(lit.rstrip("/") or lit, method="POST")
    except Exception:
        return None
    return routes.get(ep)


def test_module_scripts_gate_their_write_controls(app):
    """! @brief A module script that posts to a route checking write draws the controls that
    do so behind a write gate of that route's feature (data-write-gate on them or their
    container, in the script or the module's templates, or CIMFeatures.canWrite):
    data-feature hides them at block only, so a read-only user would see buttons that
    answer 403. Exemptions are listed above with the reason."""
    routes = _write_routes(app)
    bad = []
    # the scripts the page loads (a file no module loads any more is not on the page)
    served = {os.path.normcase(os.path.abspath(a["path"])) for a in app._module_assets_list()}
    for path in sorted(glob.glob(os.path.join(ROOT, "modules", "*", "static", "*.js"))):
        rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
        mod = rel.split("/")[1]
        if not _loaded(app, mod) or os.path.normcase(os.path.abspath(path)) not in served:
            continue
        src = open(path, encoding="utf-8").read()
        gates = _script_write_gates(src)
        for tpl in glob.glob(os.path.join(ROOT, "modules", mod, "templates", "**", "*.html"), recursive=True):
            gates |= _script_write_gates(open(tpl, encoding="utf-8").read())
        need = {}
        paths, bases = _script_api_literals(src)
        hits = [_routes_named(app, routes, p) for p in paths]
        hits += [r for b in bases for r in routes.values() if r[0].startswith(b)]
        for rule, feature in filter(None, hits):
            need.setdefault(feature, set()).add(rule)
        for feature, rules in sorted(need.items()):
            if feature not in gates and (rel, feature) not in SCRIPT_WRITE_GATE_EXEMPT:
                bad.append(f"{rel}: {feature} ({', '.join(sorted(rules)[:3])})")
    assert not bad, "write controls not behind a write gate:\n" + "\n".join(bad)


def test_module_script_gates_name_registered_features(app):
    """! @brief A gate on a key nobody registered fails open in the browser (features.js lets
    an unknown key through): every data-feature / data-write-gate / canWrite key a module
    script or template names is a registered feature."""
    bad = []
    files = glob.glob(os.path.join(ROOT, "modules", "*", "static", "*.js")) + \
        glob.glob(os.path.join(ROOT, "modules", "*", "templates", "**", "*.html"), recursive=True)
    for path in sorted(files):
        rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
        if not _loaded(app, rel.split("/")[1]):
            continue
        src = open(path, encoding="utf-8").read()
        keys = _script_write_gates(src) | set(re.findall(r"""data-feature=\\?["']([\w.]+)["']""", src))
        bad += [f"{rel}: {k}" for k in sorted(keys) if not features.is_registered(k)]
    assert not bad, "gated on unregistered features:\n" + "\n".join(bad)


def test_core_write_buttons_are_write_gated():
    """! @brief Core buttons that call a write route carry data-write-gate on its feature:
    data-feature hides them at block only, so a read-only user would get a 403."""
    want = {"controls_pane.html": [("moveCurrentFile()", "data.move"), ("deleteCurrentFile()", "data.delete")]}
    for name, buttons in want.items():
        src = open(os.path.join(ROOT, "templates", "partials", name), encoding="utf-8").read()
        for call, feature in buttons:
            tag = re.search(r"<button[^>]*onclick=\"%s\"[^>]*>" % re.escape(call), src)
            assert tag and f'data-write-gate="{feature}"' in tag.group(0), (name, call)

def test_declared_write_buttons_reach_writers_only(app, client):
    """! @brief The buttons that moved from module scripts to declarations (pose, rating,
    stacks, meta_editor) are gated by the server: a reader's /api/module_ui
    has none of the ones that write, so neither front end draws a button that answers 403
    (the page's data-write-gate did this when the scripts drew them). Pose, Rate and Smart
    Tag are actions now: test_actions_reach_writers_only."""
    want = {"pose": ("ai.pose", {"pose_remove"}), "rating": ("ai.iqa", {"rate_library"}),
            "stacks": ("stacks", {"stack_selected", "stacks_rescan"}),
            "meta_editor": ("annot.meta", {"rotate_left", "rotate_sel_right"})}
    checked = 0
    for mod, (feature, ids) in want.items():
        if not _loaded(app, mod):
            continue
        checked += 1
        for level, present in (("read", False), ("write", True)):
            with signed_in_as(app, _user({feature: level})):
                got = {b["id"] for b in client.get("/api/module_ui").get_json()["buttons"]
                       if b.get("module_id") == mod}
            assert (ids <= got) is present and (not (ids & got)) is (not present), (mod, level, got)
    if not checked:
        pytest.skip("none of the modules is loaded")


def test_actions_reach_writers_only(app, client, ungated):
    """! @brief An action is offered to run (a button spec) only to who may run it: write on
    its own feature (and on ai_tooling, the actions route's gate); a reader sees it listed
    with no button, and a run is refused."""
    if app.module_host.get_service("actions") is None:
        pytest.skip("actions module off")
    for level, runs in (("read", False), ("write", True)):
        with signed_in_as(app, _user({"ai_tooling": "write", "ai.autotag": level})):
            acts = {a["id"]: a for a in client.get("/api/actions").get_json()["actions"]}
            det = acts.get("core.detect")
            assert det is not None, level
            assert (det["file"] is not None) is runs and (det["selection"] is not None) is runs, level
            if not runs:
                r = client.post("/api/actions/run", json={"action": "core.detect", "filename": "x.png"}).get_json()
                assert r["success"] is False


def test_settings_fields_say_whether_the_requester_may_change_them(app, client):
    """A reader of a Settings tab sees its fields disabled on both front ends: /api/modules
    marks each field `editable` for the requester (the save of it is refused anyway)."""
    from cimtest import signed_in_as
    from desktop import schema
    key = "reorganize_dry_run_default"
    if not any(f["key"] == key for f in client.get("/api/modules").get_json()["settings_fields"]):
        pytest.skip("reorganize module off")
    field = lambda: next(f for f in client.get("/api/modules").get_json()["settings_fields"] if f["key"] == key)
    assert field()["editable"] is True, "an admin"
    reader = {"id": 94, "username": "settings_reader", "is_admin": False,
              "features": {"settings.reorganize": 1, "reorganize": 1}}
    with signed_in_as(app, reader):
        f = field()
        assert f["editable"] is False
        assert schema.field_spec(f)["editable"] is False, "the desktop draws it disabled"
        r = client.post("/api/update_settings", json={key: not f["value"]})
        assert r.status_code == 403 and key in r.get_json()["denied"], "and its save is refused"
