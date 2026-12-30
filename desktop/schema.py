"""! @file
@brief API payloads -> plain specs a GUI draws. No GUI imports.

The web page renders the declared module UI in static/modules.js (settings
fields) and static/module_ui.js (sections, buttons, badges). This is the same
reading of the same payloads for any other front end: each function takes what a
route returns and gives back dicts with a fixed, small vocabulary, so a renderer
only has to know a handful of widget kinds.
"""

import json
import re
import urllib.parse

## @brief Widget kinds a renderer must draw; anything else the server sends is shown read-only.
KINDS = ("text", "password", "textarea", "json", "number", "int", "toggle", "select", "combo", "rows", "checks", "readonly",
         "date", "time", "datetime")

## @brief Status tones (module_ui.js TONE) as RGB.
TONES = {"ok": (74, 222, 128), "warn": (252, 211, 77), "danger": (248, 113, 113),
         "muted": (107, 114, 128), None: (209, 213, 219), "": (209, 213, 219)}

## @brief Image overlay tones (modules/overlay_kit.py TONES; the web page's --cim-overlay-<tone>
# CSS variables) as RGB: the desktop theme's colors for whatever a module draws over a picture.
OVERLAY_TONES = {"accent": (59, 130, 246), "accent2": (99, 102, 241), "accent3": (14, 165, 233),
                 "ok": (34, 197, 94), "warn": (245, 158, 11), "danger": (239, 68, 68),
                 "muted": (156, 163, 175), "selected": (16, 185, 129), "ink": (255, 255, 255),
                 "ink_dark": (0, 0, 0)}

## @brief The server's strings in the signed-in user's language (GET /api/i18n: the core's
# locales and every module's under "<module id>."); empty until read.
STRINGS = {}

## @brief Labels of core settings panes (their web page panes carry no label in the API).
CORE_PANES = {"general": "General", "storage": "Storage", "media": "Media", "models": "Models"}

## @brief Rail groups in display order (tiers.js organizeSettingsRail).
GROUP_ORDER = ("you", "general", "server", "modules", "module settings", "admin")


def set_strings(table):
    """! @brief Use `table` ({key: text}, GET /api/i18n's strings) for t()."""
    STRINGS.clear()
    STRINGS.update(table or {})


def t(key, default, **params):
    """! @brief The text for `key` in the server's strings (static/i18n.js _t), `default`
    (the English) while none were read or the key is missing; {name} filled from params."""
    s = STRINGS.get(key)
    s = s if isinstance(s, str) else default
    return re.sub(r"\{(\w+)\}", lambda m: str(params[m.group(1)]) if m.group(1) in params else m.group(0), s)


def tn(key, n, one, other, **params):
    """! @brief A count (static/i18n.js _tn): `key + ".one"` when n is 1, else `key + ".other"`,
    {n} filled; `one` / `other` are the English."""
    return t(key + (".one" if n == 1 else ".other"), one if n == 1 else other, n=n, **params)


def compact_count(n):
    """! @brief A count as the page's tab badges write it: 950, 1.1k, 12k, 3.4M."""
    n = int(n or 0)
    for div, suf in ((1_000_000, "M"), (1_000, "k")):
        if n >= div:
            v = n / div
            return ("{:.1f}".format(v).rstrip("0").rstrip(".") if v < 10 else str(int(v))) + suf
    return str(n)


# -- the window's fonts: Dear PyGui draws one font per item and cannot merge fonts, so a symbol
#    the window's font lacks comes out as "?". The app loads fallback fonts too (app.py
#    load_font -> set_fonts); a label is drawn in the first font that has every character
#    of it (fit_text, bound per item), and only when none does are symbols swapped for
#    plain stand-ins (STANDINS) or left out.
_FONTS = []          # [{"path", "pil", "missing", "known": {}}]; [0] is the window's font
## @brief Plain stand-ins for symbols no loaded font has (others are dropped).
STANDINS = {"\u2605": "*", "\u2606": "-", "\u00bd": ".5", "\u2026": "...", "\u2713": "v", "\u2714": "v",
            "\u2715": "x", "\u00d7": "x", "\u2190": "<", "\u2192": ">", "\u2191": "^", "\u2193": "v",
            "\u25b6": ">", "\u23f8": "||", "\u26a0": "!", "\u2022": "-", "\u00b7": "-"}


def set_fonts(paths):
    """! @brief The fonts the window can draw with: [0] the window's own, then its fallbacks
    in order (an empty list: Dear PyGui's own font, ASCII / Latin-1)."""
    _FONTS.clear()
    for path in paths or []:
        ent = {"path": path, "pil": None, "missing": None, "known": {}}
        try:
            from PIL import ImageFont
            ent["pil"] = ImageFont.truetype(path, 16)
            ent["missing"] = bytes(ent["pil"].getmask("\U0010fffd"))   # what it draws for "no glyph"
        except Exception:
            ent["pil"] = None
        _FONTS.append(ent)


def set_font(path):
    """! @brief One font, no fallbacks (set_fonts)."""
    set_fonts([path] if path else [])


def has_glyph(ch, font=0):
    """! @brief Whether font `font` (0: the window's) draws `ch`, not its "no glyph" box."""
    if ord(ch) < 0x80:
        return True
    if not _FONTS:
        return font == 0 and ord(ch) < 0x100                     # Dear PyGui's font: Latin-1
    if font >= len(_FONTS):
        return False
    ent = _FONTS[font]
    k = ent["known"]
    if ch not in k:
        if ent["pil"] is None:
            k[ch] = font == 0                                      # unreadable by PIL: trust the window's
        else:
            try:
                k[ch] = bytes(ent["pil"].getmask(ch)) != ent["missing"]
            except Exception:
                k[ch] = False
    return k[ch]


def _no_emoji(text):
    return "".join(ch for ch in str(text or "") if ord(ch) < 0x1F000 and ch not in "\ufe0f\ufe0e\u200d")


def fit_text(text):
    """! @brief (text, font index) to draw a label with: emoji left out (no font here draws
    them), then the first loaded font that has every character (0: the window's; >0 a
    fallback the item is bound to), else the window's font with stand-ins (index 0)."""
    t = _no_emoji(text).strip() or str(text or "")
    for i in range(max(1, len(_FONTS))):
        if all(has_glyph(ch, i) for ch in t):
            return t, i
    return plain(t), 0


def plain(text):
    """! @brief A label the window's own font can draw, for text drawn without a font of its
    own: no emoji, and a symbol the font lacks as a plain stand-in (a star "*") or left out,
    instead of "?". Where the item can take a font, fit_text keeps the symbol instead."""
    out = [ch if has_glyph(ch) else STANDINS.get(ch, "") for ch in _no_emoji(text)]
    return "".join(out).strip() or "".join(STANDINS.get(c, c if c.isascii() else "") for c in str(text or "")).strip()


def button_label(b, default="?"):
    """! @brief A button's (label, font index) (fit_text); a label no loaded font draws any of
    (a rotate arrow, with no symbol font installed) takes the start of its title instead
    ("Rotate left"), not a blank."""
    lab, font = fit_text(b.get("label") or "")
    if lab and lab.strip(" -*<>^v.|x!"):
        return lab, font
    title = str(b.get("title") or "")
    short = re.split(r"[(:;.\n]", title, maxsplit=1)[0].strip()
    return fit_text(short[:24]) if short else (lab or default, 0)


def _options(opts):
    """! @brief [{value, label}] (or [[value, label]] / [value]) -> [(value, label)]."""
    out = []
    for o in opts or []:
        if isinstance(o, dict):
            v = o.get("value")
            out.append((v, plain(o.get("label") if o.get("label") is not None else v)))
        elif isinstance(o, (list, tuple)) and o:
            out.append((o[0], str(o[1] if len(o) > 1 else o[0])))
        else:
            out.append((o, str(o)))
    return out


def field_spec(f):
    """! @brief One settings field / user setting -> a widget spec.
    @return {key, label, kind, value, options, help, columns, is_set, editable}; `kind` is
            one of KINDS ("number" splits into "int" when the value is whole).
    """
    kind = f.get("kind") or "text"
    value = f.get("value")
    if kind == "number":
        kind = "int" if isinstance(value, int) and not isinstance(value, bool) else "number"
    elif kind not in KINDS:
        kind = "readonly"
    if kind == "rows" and not isinstance(value, list):
        value = []
    if kind == "checks":
        value = checked_values(f.get("options"), value)
    return {"key": f["key"], "label": f.get("label") or f["key"], "kind": kind, "value": value,
            "options": _options(f.get("options")), "help": f.get("help") or "",
            "columns": [dict(c) for c in (f.get("columns") or [])],
            "is_set": bool(f.get("is_set")), "editable": f.get("editable", True), "module_id": f.get("module_id")}


def checked_values(options, value):
    """! @brief A "checks" field's value -> the list of checked option values: a list as
    it is, an {value: bool} map with each missing option at its own "default"."""
    if isinstance(value, list):
        return list(value)
    value = value if isinstance(value, dict) else {}
    return [o.get("value") for o in options or [] if isinstance(o, dict)
            and (bool(value[o.get("value")]) if o.get("value") in value else bool(o.get("default")))]


def coerce(spec, raw):
    """! @brief A widget's raw value -> what /api/update_settings expects for the field.
    @throws ValueError when a number field holds no number.
    """
    kind = spec["kind"]
    if kind == "int":
        return int(raw)
    if kind == "number":
        return float(raw)
    if kind == "toggle":
        return bool(raw)
    if kind == "rows":
        cols = [c["key"] for c in spec["columns"]]
        rows = []
        for r in raw or []:
            # text, but a star column stays true / false
            row = {k: (bool(r.get(k)) if isinstance(r.get(k), bool) else str(r.get(k, "")).strip())
                   for k in cols}
            if any(v not in ("", False) for v in row.values()):
                if r.get("id") is not None:
                    row["id"] = r["id"]
                if r.get("locked"):                 # a row the list keeps as it is
                    row["locked"] = True
                rows.append(row)
        return rows
    if kind == "select":
        return raw
    if kind == "checks":
        return [v for v in (raw or [])]
    if kind == "json":
        return json.loads(raw) if isinstance(raw, str) else raw     # ValueError: not JSON
    return "" if raw is None else str(raw)


def option_label(spec, value):
    """! @brief The label a select shows for `value` (the value itself when unknown)."""
    for v, label in spec["options"]:
        if v == value:
            return label
    return "" if value is None else str(value)


def option_value(spec, label):
    """! @brief The value behind a select's shown label."""
    for v, lab in spec["options"]:
        if lab == label:
            return v
    return label


def display_value(value):
    """! @brief A value of an unknown kind as text."""
    if isinstance(value, (dict, list)):
        return json.dumps(value, indent=1, ensure_ascii=False)
    return "" if value is None else str(value)


def settings_pages(modules_payload, module_ui=None, is_admin=True):
    """! @brief /api/modules + /api/module_ui -> the Settings window's pages.

    A field goes to the page of its `pane` (a core pane or a module's tab); fields
    with pane "module" (the web page's per-module popover) get a page per module.
    Sections of /api/module_ui join the page of their pane.
    @return [{id, label, group, fields: [field_spec], sections: [section]}] in rail order.
    """
    names = {m["id"]: m.get("name") or m["id"] for m in modules_payload.get("modules", [])}
    pages = {}

    def page(pid, label=None, group="general"):
        """! @brief The page `pid`, created on first use."""
        if pid not in pages:
            pages[pid] = {"id": pid, "label": plain(label or CORE_PANES.get(pid) or pid.replace("_", " ").title()),
                          "group": group, "fields": [], "sections": []}
        return pages[pid]

    for pid, label in CORE_PANES.items():
        page(pid, label, "general")
    for t in modules_payload.get("settings_tabs", []):
        if t.get("admin_only") and not is_admin:
            continue
        page(t["id"], t.get("label"), t.get("group") or "modules")
    for f in modules_payload.get("settings_fields", []):
        if f.get("admin_only") and not is_admin:
            continue
        pane = f.get("pane") or "general"
        if pane == "module":
            mid = f.get("module_id") or "core"
            p = page("module:" + mid, names.get(mid, mid), "module settings")
        else:
            p = page(pane)
        p["fields"].append(field_spec(f))
    for s in (module_ui or {}).get("sections", []):
        page(s["pane"])["sections"].append(s)
    for p in pages.values():
        p["sections"].sort(key=lambda s: s.get("order", 100))
        p.setdefault("panels", [])
    for spec in panels_at(module_ui, "settings"):
        pane = spec["where"].get("arg") or spec["id"]
        page(pane, spec.get("title"), "modules").setdefault("panels", []).append(spec)
    rank = {g: i for i, g in enumerate(GROUP_ORDER)}
    keep = [p for p in pages.values() if p["fields"] or p["sections"] or p.get("panels")
            or p["id"] in CORE_PANES]
    return sorted(keep, key=lambda p: (rank.get(p["group"], len(rank)), p["group"], p["label"].lower()))


## @brief Keys of a status view with a fixed meaning (anything else may be an options_from list).
_VIEW_KEYS = {"lines", "rows", "list", "table", "log", "pre", "items", "series", "image"}


def _local_src(s):
    """! @brief A picture a view may show: one of the server's routes or a data: URL."""
    return (s.startswith("/") and not s.startswith("//")) or s.startswith("data:image/")


def status_blocks(view):
    """! @brief A settings section's status reply -> drawable blocks (module_ui.js renderStatus).
    @return {blocks: [(kind, ...)], busy, live, state, state_tone, lists: {key: [(value, label)]}}
            with blocks ("text", text, tone) / ("row", label, value, tone) /
            ("table", head, [[cells], tone]) / ("pre", text) / ("link", url, label) /
            ("image", src, alt, size).
    """
    if not isinstance(view, dict) or view.get("success") is False:
        err = (view or {}).get("error") if isinstance(view, dict) else None
        return {"blocks": [("text", err or "status unavailable", "danger")], "busy": False,
                "live": False, "state": "", "state_tone": None, "lists": {}}
    if isinstance(view.get("view"), dict):
        view = view["view"]
    b = []
    for line in view.get("lines") or []:
        b.append(("text", _no_emoji(line), None))
    for r in view.get("rows") or []:
        b.append(("row", _no_emoji(r.get("label", "")), _no_emoji(display_value(r.get("value"))), r.get("tone")))
    for i in view.get("list") or []:
        b.append(("text", "- " + _no_emoji(i.get("text", "")), i.get("tone")))
    t = view.get("table")
    if t:
        rows = []
        for r in t.get("rows") or []:
            cells = r.get("cells") if isinstance(r, dict) else r
            rows.append(([display_value(c) for c in cells or []], r.get("tone") if isinstance(r, dict) else None))
        b.append(("table", [str(h) for h in t.get("head") or []], rows))
    for entry in view.get("log") or []:
        b.append(("text", str(entry.get("text", "")), "muted"))
    if view.get("note"):
        b.append(("text", _no_emoji(view["note"]), "muted"))
    img = view.get("image")
    if isinstance(img, dict) and _local_src(str(img.get("src") or "")):
        b.append(("image", str(img["src"]), str(img.get("alt") or ""), int(img.get("size") or 160)))
    if view.get("pre") is not None:
        pre = view["pre"]
        b.append(("pre", "\n".join(pre) if isinstance(pre, list) else str(pre)))
    link = view.get("link")
    if link and link.get("url"):
        b.append(("link", link["url"], link.get("label") or link["url"]))
    lists = {k: _options(v) for k, v in view.items()
             if k not in _VIEW_KEYS and isinstance(v, list) and v and isinstance(v[0], dict) and "value" in v[0]}
    return {"blocks": b, "busy": bool(view.get("busy")), "live": bool(view.get("live")),
            "state": _no_emoji(view.get("state") or ""), "state_tone": view.get("state_tone"),
            "lists": lists}


def buttons_for(module_ui, areas, needs=None, view=None):
    """! @brief Declared buttons of the given control areas (host.add_button).
    @param needs  keep only buttons needing this ("file", "selection", a listing scope's
                  argument, None = any).
    @param view   the gallery view showing ("grid", an add_gallery_view id): a button
                  declared for some views only (views=) is left out of the others.
    """
    out = []
    for b in (module_ui or {}).get("buttons", []):
        if b.get("area") in areas and (needs is None or b.get("needs") == needs) \
                and (view is None or not b.get("views") or view in b["views"]):
            out.append(b)
    return out


def button_fits(b, meta):
    """! @brief Whether a declared button or select option is for the open file: its `when`
    field is set in the file's metadata, and its `kinds` hold the file's media kind (one not
    known yet fits)."""
    meta = meta or {}
    kind = meta.get("media_kind")
    return (not b.get("when") or bool(meta.get(b["when"]))) and \
        (not b.get("kinds") or not kind or kind in b["kinds"])


def gallery_view(module_ui, vid):
    """! @brief The declaration of a module's gallery view (host.add_gallery_view), or None."""
    return next((v for v in (module_ui or {}).get("gallery_views", []) if v["id"] == vid), None)


def scope_args(module_ui):
    """! @brief The listing scopes' arguments, from the panels placed "scope:<arg>" (an
    argument's tool area is "<arg>_tools"), in panel order."""
    out = []
    for p in panels_at(module_ui, "scope"):
        arg = (p.get("where") or {}).get("arg")
        if arg and arg not in out:
            out.append(arg)
    return out


def scope_title(module_ui, arg):
    """! @brief What the user calls listing scope `arg`: its first banner panel's title."""
    p = next((p for p in panels_at(module_ui, "scope") if (p.get("where") or {}).get("arg") == arg), None)
    return plain((p or {}).get("title") or arg)


def button_body(button, current=None, selection=(), scopes=None, option=None, module_ui=None):
    """! @brief The POST body a declared button sends (module_ui.js needsBody / runButton).
    @param scopes     {arg: value} of the listing scopes set now; a button whose `needs`
                      names one gets its value under that argument.
    @param module_ui  names the missing scope in the error (its banner's title).
    @return (body, error): error is the reason the button cannot run now (translated).
    """
    body = {}
    needs = button.get("needs")
    if needs == "file":
        if not current:
            return None, t("module_ui.select_image", "Select a file first.")
        body["filename"] = current
    elif needs == "selection":
        if not selection:
            return None, t("module_ui.select_files", "Select some files first.")
        body["filenames"] = list(selection)
        if current and current in selection:     # the open file among them (a new stack's cover)
            body["filename"] = current
    elif needs == "folder":
        folder = (scopes or {}).get("folder") or ""
        if not folder or folder == "/":
            return None, t("module_ui.open_folder_first", "Open a folder first.")
        body["folder"] = folder
    elif needs and needs != "upload":
        value = (scopes or {}).get(needs)
        if not value:
            return None, t("module_ui.open_scope_first", "Open one first ({scope}).",
                           scope=scope_title(module_ui, needs))
        body[needs] = value
    if button.get("options") and option is not None:
        body["option"] = option
    if button.get("body"):                       # fixed fields (add_button body=: an action's id)
        body.update(button["body"])
    return body, None


def reply_ok(reply):
    """! @brief A route's reply read the way module_ui.js does: success unless it says no."""
    if not isinstance(reply, dict):
        return False
    if "success" in reply:
        return bool(reply["success"])
    return reply.get("ok") is not False and not reply.get("error")


def refused(reply):
    """! @brief The settings a save did not take: {key: reason} (tiers.js postSettings). One that
    was "applied" but whose follow-up failed is stored."""
    errs = reply.get("errors") if isinstance(reply, dict) else None
    return {k: v for k, v in errs.items() if not str(v).startswith("applied")} if isinstance(errs, dict) else {}


def failures(reply):
    """! @brief The items a bulk action could not do, as texts (a job's or a reply's `errors`)."""
    errs = reply.get("errors") if isinstance(reply, dict) else None
    if isinstance(errs, dict):
        errs = ["{}: {}".format(k, v) for k, v in errs.items()]
    return [str(e) for e in errs] if isinstance(errs, list) else []


# -- gallery entries --------------------------------------------------------------
def entry_key(e):
    """! @brief The identity of a gallery entry: a file's rel_path, or a container's folder."""
    return e.get("filename") or e.get("rel_path") or e.get("folder") or ""


def entry_thumb(e):
    """! @brief The rel_path whose thumbnail stands for the entry (a comic shows its cover),
    or the module route that serves it (an entry's `thumb_url` or `cover_url`, "/api/...").
    Empty for an entry whose `cover_url` is: it has no picture."""
    url = str(e.get("thumb_url") or e.get("cover_url") or "")
    if url.startswith("/api/"):
        return url
    if e.get("cover_url") == "":
        return ""
    return e.get("cover") or e.get("filename") or e.get("rel_path") or ""


def entry_title(e):
    """! @brief A tile's caption."""
    return str(e.get("title") or entry_key(e).rsplit("/", 1)[-1])


def is_container(e):
    """! @brief True for entries that open as a folder (comics) rather than a file."""
    return not e.get("filename") and bool(e.get("folder"))


def tile_badges(e, badges):
    """! @brief Badge texts a gallery tile shows (host.add_tile_badge)."""
    out = []
    for b in badges or []:
        v = e.get(b.get("field"))
        on = (v == b["when"]) if b.get("when") is not None else bool(v)
        if on:
            out.append(_no_emoji(str(b.get("text", "")).replace("{value}", str(v))))   # font: fit_text
    return out


def folder_rows(tree, depth=0):
    """! @brief /api/folders?tree=1 -> [(depth, path, name, total)] depth first."""
    out = []
    for c in (tree or {}).get("children", []):
        out.append((depth, c["path"], c["name"], c.get("total", c.get("count", 0))))
        out.extend(folder_rows(c, depth + 1))
    return out


def parse_tags(text):
    """! @brief "a, b,  c" -> ["a", "b", "c"] (empties and repeats dropped, order kept)."""
    seen, out = set(), []
    for t in (text or "").split(","):
        t = t.strip()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out

# -- declared panels (host.add_panel, modules/ui_kit.py) ------------------------------
def where_on_desktop(spec):
    """! @brief A panel's placement here: hosts (the web trainer's sub-tabs) are web page
    parts, so a hosted panel takes its fallback. -> {"kind", "arg"}."""
    w = dict(spec.get("where") or {})
    return {"kind": w.get("kind"), "arg": w.get("arg")}


def panels_at(module_ui, kind):
    """! @brief The panels placed at `kind` (left | controls | settings | dialog | area | view |
    scope | drawer), in order."""
    out = [p for p in (module_ui or {}).get("panels", []) if where_on_desktop(p)["kind"] == kind]
    return sorted(out, key=lambda p: (p.get("order", 100), p["id"]))


def panel(module_ui, pid):
    """! @brief A declared panel by id, or None."""
    return next((p for p in (module_ui or {}).get("panels", []) if p["id"] == pid), None)


def left_tabs(module_ui, module_order=()):
    """! @brief The left tabs after Gallery, in the modules' load order as the page's bar has
    them: panels placed "left" / "left:tools" ({kind: "panel", spec}) and module-drawn panes
    (register_left_pane with a tab; {kind: "pane", desktop: the panel the module declared for
    the desktop, else None}). Each: {id, label, kind, group, controls_tab, feature, module_id}."""
    ui = module_ui or {}
    rank = {m: i for i, m in enumerate(module_order or ())}
    out = []
    for t in ui.get("left_tabs", []):
        out.append({"id": t["id"], "label": t.get("label") or t["id"], "kind": "pane",
                    "group": t.get("group"), "controls_tab": t.get("controls_tab"),
                    "desktop": t.get("desktop"), "feature": t.get("feature"),
                    "module_id": t.get("module_id")})
    for p in panels_at(ui, "left"):
        out.append({"id": p["id"], "label": p.get("title") or p["id"], "kind": "panel", "spec": p,
                    "group": "tools" if where_on_desktop(p)["arg"] == "tools" else None,
                    "controls_tab": None, "feature": p.get("feature"), "module_id": p.get("module_id")})
    n = len(rank)
    return sorted(out, key=lambda t: rank.get(t.get("module_id"), n))


def controls_modes(module_ui):
    """! @brief {tab id: {"mode": bool, "kinds": [entry kinds], "pane": id}} for every
    controls tab and the panels made for some kinds (add_panel kinds=), a desktop panel standing for a pane (register_controls_pane(desktop=)) under its own id
    too, so the panel shows exactly when the pane would."""
    out = {}
    for t in (module_ui or {}).get("controls_tabs", []):
        rule = {"mode": bool(t.get("mode_tab")), "kinds": list(t.get("kinds") or ()), "pane": t["id"]}
        out[t["id"]] = rule
        if t.get("desktop"):
            out[t["desktop"]] = rule
    for p in (module_ui or {}).get("panels", []):
        if p.get("kinds"):
            out[p["id"]] = {"mode": False, "kinds": list(p["kinds"]), "pane": p["id"]}
    return out


def controls_tab_shown(tab_id, modes, left_claim=None, entry_kind=None):
    """! @brief Whether controls tab `tab_id` shows (panes.js applyControlsMode and
    applyMediaModeTabs): a mode tab while the active left tab claims it or the open file is
    of one of its kinds; another tab with kinds for a file of those, not while a mode tab shows;
    the Editor and every other tab always.
    @param left_claim  the controls tab the active left tab claims (its controls_tab), or None.
    @param entry_kind  the open file's gallery entry kind ("image", "audio", "book", ...)."""
    rule = modes.get(tab_id)
    claimed = {r["pane"] for r in modes.values() if r["mode"] and
               (r["pane"] == left_claim or (entry_kind and entry_kind in r["kinds"]))}
    if rule and rule["mode"]:
        return rule["pane"] in claimed
    if rule and rule["kinds"]:
        return not claimed and (not entry_kind or entry_kind in rule["kinds"])
    return True


def suggested(field, values, reply=None):
    """! @brief The values a text field offers (ui_kit field suggest=).
    @param values  the form's values: a list can depend on another field's.
    @param reply   the answer of the field's suggest url, when it has one."""
    sg = field.get("suggest") or {}
    if sg.get("url"):
        rows = (reply or {}).get(sg.get("list") or "") or []
        found = [r.get(sg.get("value")) if isinstance(r, dict) else r for r in rows]
    else:
        lists = sg.get("lists") or {}
        found = lists.get(str(values.get(sg.get("by")) or "")) or []
    return [str(v) for v in found if v not in (None, "")]


def with_suggestion(field, text, value):
    """! @brief A text field's value once `value` was picked: added to a comma separated list
    (what is typed after the last comma is replaced when `value` starts with it), else in
    place of the text."""
    if not (field.get("suggest") or {}).get("many"):
        return value
    parts = [p.strip() for p in str(text or "").split(",") if p.strip()]
    if parts and value.lower().startswith(parts[-1].lower()):
        parts.pop()
    return ", ".join(parts + ([value] if value not in parts else []))


def cond_ok(conds, vals):
    """! @brief A field's `show` conditions (module_panels.js condOk): every [key, allowed]
    holds; "!key" means the value is none of them."""
    for key, allowed in conds or []:
        neg = key.startswith("!")
        v = vals.get(key[1:] if neg else key)
        hit = any(str(a) == str(v) for a in allowed or [])
        if hit == neg:
            return False
    return True


def _empty(f):
    """! @brief A field's empty value: its default, else the kind's blank."""
    return f.get("default") if f.get("default") is not None else (
        [] if f["kind"] == "checks" else False if f["kind"] == "toggle" else "")


class FormState:
    """! @brief A declared form's values, without widgets: what the user changed, the
    fields fields_url added, the option lists a view sent, which fields show, and the body
    an action posts. The renderer redraws from it."""

    def __init__(self, spec):
        """! @brief Form state for a form block spec."""
        self.spec = spec
        self.dyn = []
        self.vals = {f["key"]: _empty(f) for f in spec.get("fields", [])}
        self.touched = set()
        self.options = {}
        self.note = ""
        self.result = None

    def fields(self):
        """! @brief The form's fields: declared ones, then dependent ones the module added."""
        return list(self.spec.get("fields", [])) + list(self.dyn)

    def options_of(self, f):
        """! @brief [(value, label)] of a select / checks field (its own, else the view's)."""
        return _options(f.get("options") or self.options.get(f.get("options_from") or "", []))

    def shown(self, f):
        """! @brief True when a field is drawn (not hidden, its show condition met)."""
        return f["kind"] != "hidden" and cond_ok(f.get("show"), self.vals)

    def values(self):
        """! @brief What an action posts: the shown fields and the hidden ones."""
        return {f["key"]: self.vals.get(f["key"]) for f in self.fields()
                if f.get("editable", True) and (f["kind"] == "hidden" or cond_ok(f.get("show"), self.vals))}

    def set(self, key, value, user=True):
        """! @brief A value changed. @return True when fields_url must be asked again."""
        self.vals[key] = value
        if user:
            self.touched.add(key)
        deps = self.spec.get("depends") or []
        return bool(user and self.spec.get("fields_url") and (not deps or key in deps))

    def fill(self, values, force=False):
        """! @brief Put values in (not over the user's edits unless `force`).
        @return True when something changed."""
        changed = False
        for k, v in (values or {}).items():
            if not force and k in self.touched:
                continue
            if self.vals.get(k) != v:
                self.vals[k] = v
                changed = True
        if force:
            self.touched = set()
        return changed or force

    def set_options(self, opts):
        """! @brief The view's option lists. @return True when they changed."""
        nxt = dict(self.options, **(opts or {}))
        if nxt == self.options:
            return False
        self.options = nxt
        return True

    def apply(self, d):
        """! @brief A fields_url reply, or an action's / view's "form": {fields?, values?, note?}."""
        if isinstance(d.get("fields"), list):
            self.dyn = list(d["fields"])
            for f in self.dyn:
                if f["key"] not in self.vals or f["key"] not in self.touched:
                    self.vals[f["key"]] = (d.get("values") or {}).get(f["key"], self.vals.get(f["key"], _empty(f)))
        for k, v in (d.get("values") or {}).items():
            self.vals[k] = v
            self.touched.discard(k)
        if "note" in d:
            self.note = str(d.get("note") or "")
        if "result" in d:              # an action's result shown in the form (a new key)
            self.result = d.get("result") if isinstance(d.get("result"), dict) else None
        if isinstance(d.get("options"), dict):
            self.options = dict(self.options, **d["options"])

    def clear(self):
        """! @brief Forget which fields the user touched."""
        self.touched = set()
        self.vals = {f["key"]: _empty(f) for f in self.fields()}


def view_blocks(view):
    """! @brief A panel status view -> drawable blocks: status_blocks' plus
    ("progress", label, fraction), ("item", title, badge, tone, [(text, tone)], fraction|None,
    [row actions], image src|None), ("chart", series, x_label), ("tabs", [(id, label, blocks)]),
    ("section", title, note, open, blocks),
    and table rows with their actions as ("table", head, [[cells], tone], [[row actions]]).
    @return status_blocks' dict plus "options", "forms", "disabled", "actions", "hidden" and
            "reorder" (a scope banner's route for a dragged order, or None)."""
    base = status_blocks(view)
    if not isinstance(view, dict) or view.get("success") is False:
        return dict(base, options={}, forms={}, disabled=[], actions=[], hidden=False, reorder=None)
    v = view["view"] if isinstance(view.get("view"), dict) else view
    blocks = []
    for b in base["blocks"]:
        if b[0] == "table":
            acts = [list((r.get("actions") if isinstance(r, dict) else None) or [])
                    for r in (v.get("table") or {}).get("rows") or []]
            blocks.append(("table", b[1], b[2], acts))
        else:
            blocks.append(b)
    if isinstance(v.get("stars"), dict):                      # a star rating (ui_kit.stars)
        blocks.append(("stars", v["stars"]))
    p = v.get("progress")
    if isinstance(p, dict) and p.get("total"):
        blocks.insert(0, ("progress", str(p.get("label") or "{} / {}".format(p.get("done", 0), p["total"])),
                          min(1.0, float(p.get("done") or 0) / float(p["total"]))))
    for it in v.get("items") or []:
        ip = it.get("progress") or {}
        frac = min(1.0, float(ip.get("done") or 0) / float(ip["total"])) if ip.get("total") else None
        lines = [(l, None) if isinstance(l, str) else (str(l.get("text", "")), l.get("tone"))
                 for l in it.get("lines") or []]
        img = str(it.get("image") or "")
        blocks.append(("item", str(it.get("title", "")), str(it.get("badge") or ""), it.get("tone"),
                       lines, frac, list(it.get("actions") or []),
                       img if _local_src(img) else None))
    if v.get("items") == [] and v.get("empty"):
        blocks.append(("text", str(v["empty"]), "muted"))
    c = v.get("chart")
    if isinstance(c, dict) and any(s.get("points") for s in c.get("series") or []):
        blocks.append(("chart", [(str(s.get("name", "")), [(float(x), float(y)) for x, y in s.get("points") or []])
                                 for s in c["series"]], str(c.get("x_label") or "")))
    for sec in v.get("sections") or []:
        if isinstance(sec, dict):
            blocks.append(("section", _no_emoji(sec.get("title") or ""), _no_emoji(sec.get("note") or ""), bool(sec.get("open")),
                           view_blocks(sec.get("view") or {})["blocks"]))
    tabs = [(str(t.get("id")), str(t.get("label") or t.get("id")), view_blocks(t.get("view") or {})["blocks"])
            for t in v.get("tabs") or [] if isinstance(t, dict)]
    if tabs:
        blocks.append(("tabs", tabs))
    opts = {k: _options(o) for k, o in (v.get("options") or {}).items()}
    return dict(base, blocks=blocks, options=opts, forms=dict(v.get("forms") or {}),
                disabled=list(v.get("disabled") or []), actions=list(v.get("actions") or []),
                hidden=bool(v.get("hidden")), reorder=str(v["reorder"]) if v.get("reorder") else None)


def star_states(s):
    """! @brief A view's `stars` as [(n, "on" | "half" | "off")]: lit to the value, a half star
    for .5 (module_panels.js starsHtml)."""
    v = s.get("value")
    v = None if v is None else float(v)
    out = []
    for i in range(1, int(s.get("max") or 5) + 1):
        on = v is not None and v >= i - 0.001
        out.append((i, "on" if on else "half" if v is not None and v >= i - 0.5 else "off"))
    return out


def moved_order(order, src, dst):
    """! @brief `order` after moving `src` onto `dst`: before it when moving up, after it when
    moving down (a tile dragged onto another, module_panels.js movedOrder)."""
    out = list(order)
    if src not in out or dst not in out or src == dst:
        return out
    to = out.index(dst)
    out.remove(src)
    out.insert(to, src)
    return out


def panel_context(extra=None, filename=None, scopes=None):
    """! @brief What a panel's requests carry (ui_kit: Context): an opener's context, the
    open file (controls / area panels) and every listing scope set ({arg: value})."""
    c = dict(extra or {})
    if filename and "filename" not in c:
        c["filename"] = filename
    for arg, value in (scopes or {}).items():
        if value and arg not in c:
            c[arg] = value
    return c


def context_query(ctx):
    """! @brief A panel's context as a status GET's query: lists (the selection a dialog was
    opened for) as JSON, read back with ui_kit.arg_list (module_panels.js does the same)."""
    return urllib.parse.urlencode({k: json.dumps(v) if isinstance(v, (list, dict)) else v
                                   for k, v in (ctx or {}).items() if v not in (None, "")})


def action_body(form_values, context=None, ask_field=None, ask_value=None, base=None):
    """! @brief The JSON an action or row action posts (module_panels.js runAction): the
    panel's context, then the row action's body, then the form's values, then an asked one."""
    body = dict(context or {})
    body.update(base or {})
    body.update(form_values or {})
    if ask_field:
        body[ask_field] = ask_value
    return body


def entry_kind(module_ui, e):
    """! @brief How a gallery entry of a module's kind behaves (host.add_entry_kind):
    {kind, label, aspect, opens, badge}, or None for the core kinds (image, video, audio)."""
    k = e.get("kind")
    return next((x for x in (module_ui or {}).get("entry_kinds", []) if x.get("kind") == k), None)


def client_service(module_ui, name):
    """! @brief A service a module offers front ends (host.offer_client_service), or None."""
    return next((x for x in (module_ui or {}).get("client_services", []) if x.get("name") == name), None)

# -- date / time fields (ui_kit kinds date | time | datetime) --------------------------------
_DATE_RE = re.compile(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})")
_TIME_RE = re.compile(r"(?:^|[T ])\s*(\d{1,2}):(\d{2})(?::(\d{2}))?")


def split_datetime(value):
    """! @brief "YYYY-MM-DD[THH:MM[:SS]]" / "HH:MM[:SS]" -> ((y, m, d) | None, (h, mi, s) | None)."""
    v = str(value or "")
    dm, tm = _DATE_RE.match(v), _TIME_RE.search(v)
    date = tuple(int(x) for x in dm.groups()) if dm else None
    time_ = (int(tm.group(1)), int(tm.group(2)), int(tm.group(3) or 0)) if tm else None
    return date, time_


def join_datetime(kind, date=None, time_=None):
    """! @brief The field value of a date / time / datetime kind from its parts ("" when
    the part the kind needs is missing)."""
    d = "{:04d}-{:02d}-{:02d}".format(*date) if date else ""
    t = "{:02d}:{:02d}:{:02d}".format(*time_) if time_ else ""
    if kind == "date":
        return d
    if kind == "time":
        return t
    return (d + "T" + (t or "00:00:00")) if d else ""


def normalize_datetime(kind, value):
    """! @brief A typed value in the kind's form, or None when it is not one ("" stays "")."""
    if not str(value or "").strip():
        return ""
    date, time_ = split_datetime(value)
    if kind == "time":
        date = None
    if (kind in ("date", "datetime") and not date) or (kind == "time" and not time_):
        return None
    try:
        import datetime as _dt
        if date:
            _dt.date(*date)
        if time_:
            _dt.time(*time_)
    except ValueError:
        return None
    return join_datetime(kind, date, time_)