"""! @file
@brief Translation catalogs: locales/<lang>.json for the app, and
modules/<id>/locales/<lang>.json for each module. Imports nothing from the app.

A catalog is a JSON object, nested or flat; nested keys join with ".". A
module's keys are read under its id, so "module.name" in
modules/faces/locales/en.json is "faces.module.name". English is the fallback
for every key a language leaves out. "{name}" in a string is replaced by the
matching parameter.
"""
import json
import os
import re

## @brief The language every other one falls back to.
DEFAULT = "en"
## @brief The app's own catalogs.
LOCALES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")

_PARAM = re.compile(r"\{(\w+)\}")
_LANG = re.compile(r"^[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*$")


def _flatten(d, prefix, out):
    """! @brief Nested dict -> {"a.b.c": str} (non-string leaves are skipped)."""
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            _flatten(v, key + ".", out)
        elif isinstance(v, str):
            out[key] = v
    return out


def _read(path):
    """! @brief One catalog file, or {} when missing or unreadable."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def fill(text, params):
    """! @brief Replace {name} with params["name"]; unknown names stay as written."""
    if not params:
        return text
    return _PARAM.sub(lambda m: str(params[m.group(1)]) if m.group(1) in params else m.group(0), text)


class Catalog:
    """! @brief The app's catalog plus every module's, merged per language."""

    def __init__(self, core_dir=LOCALES_DIR):
        self._dirs = [("", core_dir)]  # (key prefix, locales folder)
        self._cache = {}

    def add_module(self, module_id, module_dir):
        """! @brief Read modules/<folder>/locales/ under the "<id>." prefix, and also under
        "<folder>." when the folder is named differently from the manifest id
        (modules/search is "search_sort"): module code names its keys by folder."""
        folder = os.path.join(module_dir, "locales")
        if os.path.isdir(folder):
            for name in dict.fromkeys((module_id, os.path.basename(os.path.normpath(module_dir)))):
                self._dirs.append((name + ".", folder))
            self._cache.clear()

    def languages(self):
        """! @brief [{code, name}] of the languages the app's catalog has, English first."""
        core = self._dirs[0][1]
        try:
            codes = sorted(f[:-5] for f in os.listdir(core) if f.endswith(".json") and _LANG.match(f[:-5]))
        except OSError:
            codes = []
        if DEFAULT in codes:
            codes.remove(DEFAULT)
        codes.insert(0, DEFAULT)
        return [{"code": c, "name": _read(os.path.join(core, c + ".json")).get("_language") or c}
                for c in codes]

    def strings(self, lang=DEFAULT):
        """! @brief Every key in `lang`, English where it has none (cached)."""
        lang = lang if lang and _LANG.match(lang) else DEFAULT
        if lang not in self._cache:
            out = {}
            for code in dict.fromkeys((DEFAULT, lang)):
                for prefix, folder in self._dirs:
                    data = _read(os.path.join(folder, code + ".json"))
                    data.pop("_language", None)
                    _flatten(data, prefix, out)
            self._cache[lang] = out
        return self._cache[lang]

    def t(self, key, lang=DEFAULT, default=None, **params):
        """! @brief The text for `key`: `default`, else the key itself, when no catalog has it."""
        text = self.strings(lang).get(key)
        if text is None:
            text = key if default is None else default
        return fill(text, params)

    def best_match(self, accept):
        """! @brief The catalog language that best fits an Accept-Language list."""
        have = {c["code"].lower(): c["code"] for c in self.languages()}
        for lang in accept or ():
            lang = lang.lower().replace("_", "-")
            if lang in have:
                return have[lang]
            if lang.split("-")[0] in have:
                return have[lang.split("-")[0]]
        return DEFAULT