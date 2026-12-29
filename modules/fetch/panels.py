"""! @file
@brief The fetch module's UI as declared panels (host.add_panel, modules/ui_kit.py),
so the web page and the desktop app draw the same thing with no script of this module:

  * the Fetch dialog (the header's Fetch button): URLs, the fetcher, its download
    options worked out from the fetcher and preset, the folder, an optional watch, and
    the queue with cancel / retry;
  * Settings > Watched fetches and Settings > Fetch defaults;
  * every importer's Settings tab (FetchRegistry.add_import_tab): its sources with
    their progress and actions, and the form to add or edit one.

A fetcher never needs UI code: its options schema becomes the dialog's fields, and
another module adds blocks to the dialog with host.extend_panel("fetch", ...).
"""
import html
import re
import time

from modules import ui_kit as ui

## @brief Fetcher option keys in the dialog's form carry this prefix (no clash with urls /
# folder / fetcher, and show conditions are rewritten to match).
OPT = "opt_"
_TAG = re.compile(r"<[^>]+>")


def plain_text(s):
    """! @brief HTML help text (an importer's intro) as plain text: <br> becomes a line
    break, other tags go, entities are decoded."""
    s = re.sub(r"<br\s*/?>", "\n", str(s or ""), flags=re.I)
    return html.unescape(_TAG.sub("", s)).strip()


def option_fields(schema, prefix=OPT):
    """! @brief A fetcher's options schema as ui_kit fields (keys and conditions prefixed)."""
    out = []
    for f in schema or []:
        kind = f.get("kind", "text")
        kind = kind if kind in ("select", "toggle", "number", "textarea", "text") else "text"
        show = [[("!" + prefix + k[1:]) if k.startswith("!") else prefix + k, v]
                for k, v in (f.get("show") or [])]
        opts = [[o.get("value"), o.get("label", o.get("value"))] if isinstance(o, dict) else [o, o]
                for o in f.get("options") or []]
        fld = ui.field(prefix + f["key"], f.get("label") or f["key"], kind, default=f.get("default"),
                       help=f.get("help"), placeholder=f.get("placeholder"), group=f.get("group"),
                       show=show, options=opts if kind == "select" else None)
        out.append(fld)
    return out


def prefixed(values, prefix=OPT):
    """! @brief Form values with `prefix` put on every key."""
    return {prefix + k: v for k, v in (values or {}).items()}


def unprefixed(values, prefix=OPT):
    """! @brief The form values that carry `prefix`, without it."""
    return {k[len(prefix):]: v for k, v in (values or {}).items() if k.startswith(prefix)}


def lines_of(text):
    """! @brief The non-blank lines of a text."""
    return [x.strip() for x in str(text or "").replace("\r", "").split("\n") if x.strip()]


def register(host, k):
    """! @brief Declare the fetch panels. `k` carries the module's helpers (registry, tr,
    attr, schema, presets, fetcher_public, add, defaults, watch_post, paused)."""
    T = lambda key, default=None, **p: host.core.t("fetch." + key, default, **p)
    reg = k.registry

    def label_of(fid):
        """! @brief A fetcher's label, or its id."""
        f = reg.get(fid) if fid else None
        return (k.attr(f, "label") or fid) if f else (fid or "")

    # -- the Fetch dialog -------------------------------------------------------------
    TONE = {"pending": "muted", "downloading": "warn", "done": "ok", "error": "danger", "canceled": "muted"}

    def dialog_view():
        """! @brief The Fetch dialog view."""
        fs = reg.available_fetchers()
        on = [f for f in fs if f["available"] and f["url"]]
        off = [f for f in fs if not f["available"] and f["url"]]
        lines = [T("ui.fetchers", "Fetchers: {list}", list=", ".join(f["label"] or f["id"] for f in on))] if on \
            else [T("ui.none_available", "No fetcher is available on this server.")]
        for f in off:
            hint = k.attr(reg.get(f["id"]), "install")
            lines.append(T("ui.not_installed", "{name} is on but not installed", name=f["label"] or f["id"])
                         + (" ({})".format(hint) if hint else ""))
        rows = host.db().execute("SELECT * FROM fetch_queue ORDER BY id DESC LIMIT 200").fetchall()
        items, counts = [], {}
        for r in rows:
            st = r["status"]
            counts[st] = counts.get(st, 0) + 1
            acts = []
            if st in ("pending", "downloading"):
                acts.append(ui.row_action(T("ui.cancel", "Cancel"), url="/api/fetch/cancel", body={"id": r["id"]}))
            elif st in ("done", "error", "canceled"):
                acts.append(ui.row_action(T("ui.retry", "Retry"), url="/api/fetch/add", body={"retry_id": r["id"]}))
            ln = []
            if r["folder"]:
                ln.append("-> " + r["folder"])
            if r["error"]:
                ln.append({"text": r["error"], "tone": "danger"})
            items.append({"title": r["target"] + (" ({})".format(label_of(r["fetcher"])) if r["fetcher"] else ""),
                          "badge": T("ui.status." + st, st), "badge_tone": TONE.get(st), "lines": ln,
                          "progress": {"done": r["downloaded"] or 0, "total": r["total"]} if r["total"] else None,
                          "actions": acts})
        state = ", ".join("{} {}".format(n, T("ui.status." + s, s)) for s, n in counts.items())
        return {"lines": lines, "items": items, "empty": T("ui.modal.nothing_queued", "Nothing queued."),
                "state": state, "live": any(s in counts for s in ("pending", "downloading")),
                "note": k.paused() or None,
                "options": {"fetchers": [["", T("ui.automatic", "Automatic (by URL)")]]
                            + [[f["id"], f["label"] or f["id"]] for f in on]}}

    def effective(values):
        """! @brief The fetcher the options are for: the one picked, else the first URL's."""
        fid = (values.get("fetcher") or "").strip()
        if fid:
            return fid, ""
        urls = lines_of(values.get("urls"))
        if not urls:
            return "", ""
        f = reg.for_target(urls[0])
        if f is None or k.attr(f, "url", True) is False:
            return "", T("ui.no_fetcher_url", "No fetcher on this server handles this URL.")
        return k.attr(f, "id"), T("ui.fetched_with", "Fetched with {name}.", name=k.attr(f, "label") or k.attr(f, "id"))

    def section_preset(pub, folder):
        """! @brief The library preset of the section a folder lies in."""
        sec = host.core.library_section(str(folder or "").strip("/") + "/x")[0] if folder else None
        return next((p for p in pub["presets"] if sec and sec in (p.get("sections") or [])), None)

    def dialog_fields(values, changed):
        """! @brief The Fetch dialog's fields for the fetcher the values pick."""
        fid, note = effective(values)
        f = reg.get(fid) if fid else None
        hidden = ui.field("_for", "", "hidden")
        if f is None:
            return {"fields": [hidden], "values": {"_for": ""}, "note": note}
        pub = k.fetcher_public(f)
        fields = [hidden]
        if pub["presets"]:
            fields.append(ui.field("preset", T("ui.modal.preset", "Preset"), "select",
                                   options=[["", T("ui.custom", "Custom")]]
                                   + [[p["id"], p.get("label") or p["id"]] for p in pub["presets"]]))
        fields += option_fields(pub["options"])
        if not pub["options"]:
            note = (note + " " if note else "") + T("ui.no_options", "{name} has no download options.",
                                                    name=pub["label"])
        out = {}
        if values.get("_for") != fid:
            out = dict(prefixed(pub["defaults"]), _for=fid, preset="")
            p = section_preset(pub, values.get("folder"))
            if p:
                out.update(prefixed(p.get("values")), preset=p["id"])
        elif changed == "preset" and values.get("preset"):
            p = next((x for x in pub["presets"] if x["id"] == values["preset"]), None)
            if p:
                out.update(prefixed(p.get("values")))
        elif changed == "folder" and not values.get("preset"):
            p = section_preset(pub, values.get("folder"))
            if p:
                out.update(prefixed(p.get("values")), preset=p["id"])
        return {"fields": fields, "values": out, "note": note}

    def dialog_add(body):
        """! @brief Queue the dialog's targets."""
        targets = lines_of(body.get("urls"))
        if not targets:
            return {"success": False, "error": T("ui.enter_one_url", "Enter at least one URL.")}
        folder = (body.get("folder") or "").strip()
        fid = (body.get("fetcher") or "").strip()
        opts = unprefixed(body) if body.get("_for") and body.get("_for") == effective(body)[0] else {}
        out, code = k.add({"targets": targets, "folder": folder, "fetcher": fid, "options": opts})
        if not out.get("success"):
            return out
        msg = T("ui.added." + ("one" if out["added"] == 1 else "other"), "{n} queued.", n=out["added"])
        none = [t for t, who in (out.get("fetchers") or {}).items() if not who]
        if none:
            msg += " " + T("ui.no_fetcher_for", "No fetcher handles {what}.",
                           what=none[0] if len(none) == 1 else T("ui.n_of_them", "{n} of them", n=len(none)))
        if body.get("watch"):
            every_h = max(1.0, float(body.get("every_h") or 24))
            w = k.watch_post({"targets": targets, "folder": folder, "every_h": every_h, "queued_now": True,
                              "fetcher": fid, "options": opts})
            msg += " " + (T("ui.watching", "Watching {n} (every {h}h).", n=w.get("added", 0), h=every_h)
                          if w.get("success") else T("ui.watch_failed", "Watch failed."))
        return {"message": msg, "form": {"id": "add", "values": {"urls": ""}}}

    def dialog_defaults(body):
        """! @brief Save the dialog's options as the fetcher's defaults."""
        fid = body.get("_for") or ""
        if not fid:
            return {"success": False, "error": T("ui.pick_fetcher", "Pick a fetcher (or enter a URL) first.")}
        out, _code = k.defaults({"fetcher": fid, "values": unprefixed(body)})
        if not out.get("success"):
            return out
        return {"message": T("ui.defaults_saved", "Saved as the defaults for {name}.", name=out["fetcher"]["label"])}

    host.add_panel("fetch", "Fetch", place="dialog", feature="fetch", blocks=[
        ui.status(dialog_view, id="queue", poll=2),
        ui.form("add", [
            ui.field("urls", "URLs (one per line)", "textarea", rows=3,
                     placeholder="https://site-a.com/artist\nhttps://site-b.com/artist"),
            ui.field("fetcher", "Fetch with", "select", options_from="fetchers"),
            ui.field("folder", "Folder (optional)", placeholder="videos/{uploader}",
                     help=plain_text(T("ui.modal.folder_help", ""))),
            ui.field("watch", "Watch: fetch again every", "toggle"),
            ui.field("every_h", "Hours", "number", default=24, min=1, show={"watch": [True]}),
        ], fields_url=dialog_fields, depends=["urls", "fetcher", "folder", "preset"], actions=[
            ui.action("add", "Add to queue", run=dialog_add, variant="ok"),
            ui.action("save_defaults", "Save as defaults", run=dialog_defaults,
                      title="Start every download with these options for this fetcher"),
            ui.action("clear", "Clear finished", url="/api/fetch/clear"),
        ]),
    ])
    host.add_button("header_tools", "fetch", "\u2b07 Fetch", opens="fetch", needs=None,
                    feature="fetch", variant="ok", title="Download from a URL")

    # -- Settings > Watched fetches -----------------------------------------------------
    def when(ts):
        """! @brief A date and time for a timestamp, or "never"."""
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else T("ui.never", "never")

    def watch_view():
        """! @brief The watch list view."""
        rows = host.db().execute("SELECT * FROM fetch_watch ORDER BY id").fetchall()
        items = []
        for w in rows:
            nxt = when(w["last_run"] + w["every_h"] * 3600) if w["enabled"] else "-"
            items.append({
                "title": w["target"], "badge": (T("ui.every", "every") + " {}h".format(w["every_h"]))
                if w["enabled"] else T("ui.paused", "paused"),
                "tone": None if w["enabled"] else "muted",
                "lines": (["-> " + w["folder"]] if w["folder"] else [])
                + [T("ui.last_next", "last {last} | next {next}", last=when(w["last_run"]), next=nxt)],
                "actions": [
                    ui.row_action(T("ui.run_now", "run now"), url="/api/fetch/watch/run", body={"id": w["id"]}),
                    ui.row_action(T("ui.pause", "Pause") if w["enabled"] else T("ui.resume", "Resume"),
                                  url="/api/fetch/watch", body={"id": w["id"], "enabled": not w["enabled"]}),
                    ui.row_action(T("ui.edit", "Edit"), fill="watch",
                                  values={"id": w["id"], "every_h": w["every_h"], "folder": w["folder"] or "",
                                          "enabled": bool(w["enabled"])}),
                    ui.row_action(T("ui.delete", "Delete"), url="/api/fetch/watch/delete", body={"id": w["id"]},
                                  confirm=T("ui.stop_watch_confirm", "Stop watching this URL?"), variant="danger"),
                ]})
        return {"items": items, "empty": T("ui.no_watches", "No watched fetches.")}

    def watch_save(body):
        """! @brief Add or update a watched target."""
        if not body.get("id"):
            return {"success": False, "error": T("ui.pick_watch", "Pick a watch (Edit) first.")}
        out = k.watch_post({"id": int(body["id"]), "every_h": body.get("every_h"),
                            "folder": (body.get("folder") or "").strip(), "enabled": bool(body.get("enabled"))})
        return out if not out.get("success") else {"message": T("ui.saved", "Saved.")}

    host.add_panel("fetch_watch", "Watched fetches", place="settings", feature="fetch", icon="\u23f0",
                   admin_only=False, blocks=[
                       ui.text(T("ui.watch_intro", "Each watched URL is re-queued at most once per interval.")),
                       ui.status(watch_view, id="watches"),
                       ui.form("watch", [
                           ui.field("id", "", "hidden"),
                           ui.field("every_h", "Every (hours)", "number", default=24, min=1),
                           ui.field("folder", "Folder"),
                           ui.field("enabled", "Enabled", "toggle", default=True),
                       ], title="Edit a watch", actions=[
                           ui.action("save", "Save", run=watch_save, variant="primary", on_done="clear")]),
                   ])

    # -- Settings > Fetch defaults --------------------------------------------------------
    def defaults_view():
        """! @brief The fetcher defaults view."""
        fs = [f for f in reg.all() if k.schema(f)]
        opts = []
        for f in fs:
            pub = k.fetcher_public(f)
            opts.append([pub["id"], pub["label"] + ("" if pub["available"] else
                                                    " " + T("ui.not_installed_short", "(not installed)"))])
        view = {"options": {"fetchers": opts}}
        if not opts:
            view["lines"] = [T("ui.no_defaults", "No fetcher with download options is on.")]
        else:
            view["forms"] = {"defaults": {"values": {"fetcher": opts[0][0]}}}
        return view

    def defaults_fields(values, changed):
        """! @brief The defaults form's fields for the chosen fetcher."""
        f = reg.get(values.get("fetcher") or "")
        if f is None:
            return {"fields": []}
        pub = k.fetcher_public(f)
        out = {"fields": option_fields(pub["options"])}
        if changed in (None, "fetcher"):
            out["values"] = prefixed(pub["defaults"])
        return out

    def defaults_save(body):
        """! @brief Save the chosen fetcher's defaults."""
        out, _c = k.defaults({"fetcher": body.get("fetcher"), "values": unprefixed(body)})
        return out if not out.get("success") else {"message": T("ui.saved", "Saved.")}

    def defaults_reset(body):
        """! @brief Reset the chosen fetcher's defaults."""
        out, _c = k.defaults({"fetcher": body.get("fetcher"), "reset": True})
        if not out.get("success"):
            return out
        return {"message": T("ui.reset_done", "Back to the built-in defaults."),
                "form": {"id": "defaults", "values": prefixed(out["fetcher"]["defaults"])}}

    host.add_panel("fetch_defaults", "Fetch defaults", place="settings", feature="fetch", icon="\u2b07",
                   admin_only=False, blocks=[
                       ui.text(T("ui.defaults_intro", "What each fetcher's downloads start from in the Fetch "
                                                       "dialog.")),
                       ui.status(defaults_view, id="fetchers"),
                       ui.form("defaults", [ui.field("fetcher", "Fetcher", "select", options_from="fetchers")],
                               fields_url=defaults_fields, depends=["fetcher"], actions=[
                                   ui.action("save", "Save", run=defaults_save, variant="primary"),
                                   ui.action("reset", "Reset", run=defaults_reset,
                                             confirm="Go back to the built-in defaults for this fetcher?")]),
                   ])


# -- importer settings tabs (FetchRegistry.add_import_tab) --------------------------------
## @brief The schedule fields every importer source has (common=True).
COMMON = [
    {"key": "every_h", "label": "Check every (hours, 0 = only by hand)", "kind": "number", "default": 0},
    {"key": "overwrite_dates", "label": "Let the source's dates win over the file's own", "kind": "toggle",
     "default": False},
]

## @brief The tagging fields every importer source has while the tagging module is on: the
# tag texts the import hands to it (a known namespace prefix such as "meta:" is kept).
TAG_FIELDS = [
    {"key": "favorite_tag", "label": "Tag favorites as", "kind": "text", "default": "favorite",
     "help": "Empty: favorites get no tag."},
    {"key": "archived_tag", "label": "Tag archived items as", "kind": "text", "default": "archived"},
    {"key": "hidden_tag", "label": "Tag hidden items as", "kind": "text", "default": "hidden"},
    {"key": "source_tag", "label": "Also tag every import with", "kind": "text", "default": "",
     "help": "For example immich, to find everything this source brought in."},
]


def import_fields(fields, common=True, tagging=True):
    """! @brief An importer's declared fields as ui_kit fields: secrets become password
    inputs (never sent back), a "path" a select of what is in the import folder.
    @param common   add the shared schedule fields.
    @param tagging  with common, add the shared tagging fields too (the tagging module is on)."""
    out = [ui.field("id", "", "hidden")]
    shared = (COMMON[:1] + (TAG_FIELDS if tagging else []) + COMMON[1:]) if common else []
    for f in list(fields) + shared:
        kind = f.get("kind", "text")
        if f.get("secret"):
            kind = "password"
        if kind == "path":
            out.append(ui.field(f["key"], f.get("label") or f["key"], "select", options_from="paths",
                                default=f.get("default"), help=f.get("help")))
            continue
        kind = kind if kind in ui.FIELD_KINDS else "text"
        out.append(ui.field(f["key"], f.get("label") or f["key"], kind, default=f.get("default"),
                            help=f.get("help"), placeholder=f.get("placeholder"),
                            options=f.get("options") if kind == "select" else None))
    return out


def add_import_tab(host, specs, tab_id, label, *, fetcher, title, fields, intro="", sources_label="Sources",
                   add_label="Add", icon="\U0001f4e5", admin_only=True, common=True):
    """! @brief An importer's Settings tab, declared as a panel: its sources (status view
    from /api/import/<fetcher>/view) and the add / edit form (saved through
    /api/import/<fetcher>/save_form). See FetchRegistry.add_import_tab."""
    base = f"/api/import/{fetcher}"
    specs[fetcher] = {"fields": list(fields), "common": common, "tab": tab_id}
    # the tagging fields only while the tagging module is on (fetch loads after it)
    tag_fields = host.get_service("tagging") is not None
    host.add_panel(tab_id, label, place="settings", feature="import", icon=icon, admin_only=admin_only, blocks=[
        ui.text(title, id="heading"),
        ui.text(plain_text(intro), id="intro"),
        ui.text(sources_label, id="sources", tone="ok"),
        ui.status(base + "/view", id="list", poll=3),
        ui.form("source", import_fields(fields, common, tag_fields), title=add_label, actions=[
            ui.action("save_run", "Save and import now", url=base + "/save_form?run=1", variant="ok",
                      on_done="clear"),
            ui.action("save", "Save", url=base + "/save_form", on_done="clear"),
            ui.action("cancel", "Clear the form", run=lambda body: None, on_done="clear", level="read"),
        ]),
    ])
