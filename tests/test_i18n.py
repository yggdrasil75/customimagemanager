"""! @file
@brief Translations: locales/<lang>.json for the app, modules/<id>/locales/<lang>.json per
module (read under "<id>."), English as the fallback, and the strings reaching the page,
the Modules tab and the settings payloads.
    ./run_tests.sh tests/test_i18n.py
"""
import glob
import json
import os

from flask import g

import i18n
from modules import registry

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_catalog_merges_modules_and_falls_back_to_english(tmp_path):
    _write(tmp_path / "core" / "en.json", {"_language": "English", "a": {"b": "Hi {name}"}, "only_en": "x"})
    _write(tmp_path / "core" / "de.json", {"_language": "Deutsch", "a": {"b": "Hallo {name}"}})
    _write(tmp_path / "mod" / "locales" / "en.json", {"module": {"name": "Mod"}})
    _write(tmp_path / "mod" / "locales" / "de.json", {"module": {"name": "Modul"}})
    c = i18n.Catalog(str(tmp_path / "core"))
    c.add_module("mod", str(tmp_path / "mod"))
    assert c.t("a.b", "de", name="Ana") == "Hallo Ana"
    assert c.t("only_en", "de") == "x"                      # missing in de -> English
    assert c.t("mod.module.name", "de") == "Modul"
    assert c.t("nope", "de") == "nope" and c.t("nope", "de", "Fallback") == "Fallback"
    assert c.t("a.b", "../etc") == "Hi {name}"              # not a language code -> English
    assert [x["code"] for x in c.languages()] == ["en", "de"]
    assert c.languages()[1]["name"] == "Deutsch"
    assert c.best_match(["de-AT", "en"]) == "de" and c.best_match(["fr"]) == "en"


def test_every_catalog_is_valid_json():
    for p in glob.glob(os.path.join(ROOT, "locales", "*.json")) + \
             glob.glob(os.path.join(ROOT, "modules", "*", "locales", "*.json")):
        with open(p, encoding="utf-8") as f:
            assert isinstance(json.load(f), dict), p


def test_every_module_has_an_english_catalog():
    core_keys = set(json.load(open(os.path.join(ROOT, "locales", "en.json"), encoding="utf-8")))
    for mid, folder in registry.folders().items():
        path = os.path.join(folder, "locales", "en.json")
        assert os.path.exists(path), f"{mid}: no locales/en.json"
        cat = json.load(open(path, encoding="utf-8"))
        assert cat.get("module", {}).get("name"), f"{mid}: locales/en.json has no module.name"
        assert mid not in core_keys, f"module id {mid!r} clashes with a top-level key in locales/en.json"


def test_page_and_payloads_use_the_catalog(client, app, monkeypatch):
    html = client.get("/").get_data(as_text=True)
    assert "window.CIM_I18N=" in html and '"storage.usage.drive"' in html
    mods = {m["id"]: m for m in client.get("/api/modules").get_json()["modules"]}
    fav = json.load(open(os.path.join(ROOT, "modules", "favorites", "locales", "en.json"), encoding="utf-8"))
    assert mods["favorites"]["name"] == fav["module"]["name"]
    # a translation overrides the code's English
    strings = dict(app.catalog.strings("en"), **{"favorites.module.name": "Favoris",
                                                  "user_fields.language.label": "Langue"})
    monkeypatch.setitem(app.catalog._cache, "en", strings)
    mods = {m["id"]: m for m in client.get("/api/modules").get_json()["modules"]}
    assert mods["favorites"]["name"] == "Favoris"
    fields = {f["key"]: f for f in client.get("/api/user/settings").get_json()["fields"]}
    assert fields["language"]["label"] == "Langue"
    assert {"value": "en", "label": "English"} in fields["language"]["options"]


def _flat_keys(d, prefix=""):
    out = set()
    for k, v in d.items():
        if isinstance(v, dict):
            out |= _flat_keys(v, f"{prefix}{k}.")
        else:
            out.add(prefix + k)
    return out


def test_every_key_the_app_uses_is_in_its_catalog():
    """_t('k') / _tn('k', n) in static/*.js, t('k') in templates and _tr("k") in manager.py
    name keys of locales/en.json."""
    import re
    have = _flat_keys(json.load(open(os.path.join(ROOT, "locales", "en.json"), encoding="utf-8")))
    missing = []
    files = glob.glob(os.path.join(ROOT, "static", "*.js")) + glob.glob(os.path.join(ROOT, "templates", "**", "*.html"), recursive=True) \
        + [os.path.join(ROOT, "manager.py")]
    for p in files:
        src = open(p, encoding="utf-8").read()
        for fn, key in re.findall(r"\b(_tn|_tr|_t|t)\(\s*['\"]([\w.]+)['\"]", src):
            if key.endswith((".", "_")):
                continue                        # a prefix completed at runtime
            want = [key + ".one", key + ".other"] if fn == "_tn" else [key]
            missing += [f"{os.path.relpath(p, ROOT)}: {w}" for w in want if w not in have]
    assert not missing, "\n".join(sorted(set(missing)))


def test_every_key_a_module_uses_is_in_a_catalog():
    """Module scripts, templates and Python name keys that exist: _t / _tn / t('k') in
    modules/*/static and templates, core.t / host t("k") and a module's own tr("k")
    helper (prefixed with "<module id>."), and the `const T = (k, p) => _t("<prefix>" + k)`
    shorthand module scripts use."""
    import re
    have = _flat_keys(json.load(open(os.path.join(ROOT, "locales", "en.json"), encoding="utf-8")))
    for cat in glob.glob(os.path.join(ROOT, "modules", "*", "locales", "en.json")):
        mid = cat.split(os.sep)[-3]
        have |= {f"{mid}.{k}" for k in _flat_keys(json.load(open(cat, encoding="utf-8")))}
    missing = []

    def check(p, fn, key):
        if key.endswith((".", "_")):
            return                              # a prefix completed at runtime
        want = [key + ".one", key + ".other"] if fn == "_tn" else [key]
        missing.extend(f"{os.path.relpath(p, ROOT)}: {w}" for w in want if w not in have)

    for p in glob.glob(os.path.join(ROOT, "modules", "*", "static", "*.js")) + \
            glob.glob(os.path.join(ROOT, "modules", "*", "templates", "**", "*.html"), recursive=True):
        src = open(p, encoding="utf-8").read()
        # a bare t() translates in a Jinja template only (scripts may have their own t)
        calls = r"(_tn|_t|t)" if p.endswith(".html") else r"(_tn|_t)"
        for fn, key in re.findall(r"(?<![\w.])%s\(\s*['\"]([\w.]+)['\"]" % calls, src):
            check(p, fn, key)
        # const T = (k, p) => _t("integrity." + k, p);  ->  T("row.recheck")
        for name, prefix in re.findall(r"const\s+(\w+)\s*=\s*\(\w+(?:,\s*\w+)?\)\s*=>\s*_t\(\s*['\"]([\w.]+)['\"]\s*\+", src):
            for key in re.findall(r"(?<![\w.])%s\(\s*['\"]([\w.]+)['\"]" % re.escape(name), src):
                check(p, "_t", prefix + key)
    for p in glob.glob(os.path.join(ROOT, "modules", "*", "*.py")):
        mid = p.split(os.sep)[-2]
        src = open(p, encoding="utf-8").read()
        for key in re.findall(r"core\.t\(\s*['\"]([\w.]+)['\"]", src):
            check(p, "_t", key)
        # a module's own helper: def tr(key, **params): return core.t("<id>." + key, ...)
        if re.search(r"def tr\(key.*\n(?:.*\n){0,3}?.*core\.t\(\s*['\"]%s\.['\"]\s*\+\s*key" % re.escape(mid), src):
            for key in re.findall(r"(?<![\w.])tr\(\s*['\"]([\w.]+)['\"]", src):
                check(p, "_t", f"{mid}.{key}")
    assert not missing, "\n".join(sorted(set(missing)))


def test_core_module_catalogs_are_loaded(app):
    """A core module's modules/<id>/locales (encoding: Settings -> Media) is read like a
    plugin's: its keys resolve at runtime instead of showing the raw key."""
    assert app.catalog.t("encoding.media.unavailable", "en", None, reason="x") != "encoding.media.unavailable"
    assert "x" in app.catalog.t("encoding.media.unavailable", "en", None, reason="x")


def test_declared_ui_models_sections_and_features_are_translated(app, client, monkeypatch):
    """Texts modules declare in Python (left / controls tabs, buttons, settings sections,
    import tabs, tile badges, library sections, Models-tab capabilities and providers,
    permission catalog) are looked up under stable keys, the English as the default."""
    seen = []

    def fake(key, default=None, **params):
        seen.append(key)
        return default
    monkeypatch.setattr(app, "_tr", fake)
    with app.app.test_request_context("/"):
        g.user = {"username": "anonymous", "is_admin": True}   # the declarations are per requester
        ui = app._module_ui()
        app._models_payload()
        app._sections_reply()
        import features
        features.catalog()
    kinds = {k.split(".")[1] for k in seen if k.count(".") >= 2}
    for want in ("left_tabs", "buttons", "capabilities", "models", "library_sections"):
        assert want in kinds or any(k.startswith(want + ".") for k in seen), (want, sorted(kinds))
    assert any(k.startswith("features.") for k in seen) and any(k.startswith("feature_sections.") for k in seen)
    # a left tab of a module: "<module>.left_tabs.<id>", English kept when no catalog has it
    tab = next(t for t in ui["left_tabs"] if t.get("module_id"))
    assert f"{tab['module_id']}.left_tabs.{tab['id'].replace('.', '_')}" in seen and tab["label"]


## @brief Generic phrases translated once, in the core catalog: a module uses these keys
# (_t("common.save"), core.t("errors.file_not_found")) instead of its own copy, so a
# translator does not translate "File not found." in twenty places.
SHARED_KEYS = ("common.add", "common.cancel", "common.close", "common.delete", "common.remove",
               "common.save", "common.next", "common.prev", "common.retry", "common.refresh",
               "common.apply", "common.edit", "common.rename", "common.back", "common.stop",
               "common.loading", "common.saving", "common.saved",
               "errors.failed", "errors.file_not_found", "errors.save_failed", "errors.delete_failed",
               "errors.network_error", "errors.request_failed", "errors.decode_failed",
               "errors.failed_with", "errors.nothing_selected", "errors.not_found",
               "errors.load_failed", "errors.unknown", "errors.no_file")
## @brief Key families the core looks up by convention under "<module>." (a field's label,
# a tab's name, ...): they can't point at a shared key, so a duplicate there is allowed.
_CONVENTION = ("module.", "fields.", "user_fields.", "tabs.", "left_tabs.", "controls_tabs.", "buttons.",
               "sections.", "panels.", "tile_badges.", "capabilities.", "models.", "library_sections.",
               "ai_actions.", "pipeline_stages.", "features.", "feature_sections.", "fetchers.", "sources.",
               "schema.", "category.", "level.", "reason.", "ai.targets.")


## @brief The same English with another meaning, which a translator may need to word
# differently: allowed to stay separate. Say why when adding one.
SHARED_EXCEPTIONS = {
    "ownership.ui.acl.rights.delete.dir": "the name of a permission (the 'delete' right), not a button",
    "ownership.ui.acl.rights.delete.file": "the name of a permission (the 'delete' right), not a button",
    "stats.ui.col.failed": "a table column header (a count of failed jobs), not a message",
}


def test_shared_phrases_are_not_copied_into_other_keys():
    """A catalog entry (core or module) that says the same as a shared phrase ("File not
    found.", "Save", "Loading...") must use the shared key instead."""
    import re
    norm = lambda s: re.sub(r"[.!:…]+$", "", str(s).strip()).lower()
    core = dict(_flat_items(json.load(open(os.path.join(ROOT, "locales", "en.json"), encoding="utf-8"))))
    missing = [k for k in SHARED_KEYS if k not in core]
    assert not missing, f"shared keys missing from locales/en.json: {missing}"
    phrases = {norm(core[k]): k for k in SHARED_KEYS}
    copies = []
    cats = [(None, os.path.join(ROOT, "locales", "en.json"))] + \
        [(p.split(os.sep)[-3], p) for p in glob.glob(os.path.join(ROOT, "modules", "*", "locales", "en.json"))]
    for mid, path in cats:
        for k, v in _flat_items(json.load(open(path, encoding="utf-8"))):
            full = k if mid is None else f"{mid}.{k}"
            if isinstance(v, str) and norm(v) in phrases and full != phrases[norm(v)] \
                    and not k.startswith(_CONVENTION) and full not in SHARED_EXCEPTIONS:
                copies.append(f"{full} = {v!r}: use {phrases[norm(v)]}")
    assert not copies, "\n".join(sorted(copies))


def _flat_items(d, p=""):
    for k, v in d.items():
        if isinstance(v, dict):
            yield from _flat_items(v, p + k + ".")
        else:
            yield p + k, v
