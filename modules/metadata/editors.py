"""! @file editors.py
@brief The EXIF / IPTC / XMP controls tabs, declared (modules/ui_kit.py) so every front end
draws them: the web page through the core's kit renderer, the desktop app through its own.
Each tab reads the open file with the format's reader and shows its groups (EXIF IFDs,
IPTC records, XMP namespaces) with the tags the schema does not know listed apart.

EXIF is edited: a writable tag is a field of the kit's kind for it (an enum a dropdown, a
count a number, a date a datetime picker, long text a textarea); a camera-recorded,
generated or binary tag is a read-only field in its place. Save writes only the tags whose
value changed (an emptied tag is deleted) through the core's update_file. IPTC and XMP are
shown (no IPTC writer; the XMP the app keeps is edited through the description, tags and
rating). "Show empty fields" and "Show unmapped groups" are filters of the tab: the view
is read again with them.
"""
import os

from flask import request

from modules import ui_kit as ui

NUMERIC = {"int8u", "int16u", "int32u"}
TITLES = {"exif": "EXIF", "iptc": "IPTC", "xmp": "XMP"}
GROUPS = {"exif": "groups", "iptc": "records", "xmp": "namespaces"}


def exif_to_field(raw):
    """! @brief An EXIF date "YYYY:MM:DD HH:MM:SS" -> the kit's datetime "YYYY-MM-DDTHH:MM:SS"."""
    s = str(raw or "").strip()
    if len(s) >= 19 and s[4] == ":" and s[7] == ":":
        return s[:4] + "-" + s[5:7] + "-" + s[8:10] + "T" + s[11:19]
    return s


def field_to_exif(value):
    """! @brief The kit's datetime -> an EXIF date ("" stays "")."""
    s = str(value or "").strip().replace(" ", "T")
    if not s:
        return ""
    day, _, time_ = s.partition("T")
    time_ = (time_ or "00:00:00")
    if len(time_) == 5:
        time_ += ":00"
    return day.replace("-", ":") + " " + time_[:8]


def display(f, t):
    """! @brief A read-only value as text: binary, lang-alt {lang: text}, lists, scalars."""
    if f.get("dtype") == "binary":
        return t("binary_present") if f.get("present") else t("none")
    v = f.get("display", f.get("raw"))
    if isinstance(v, dict):
        items = sorted(v.items(), key=lambda kv: 0 if "x-default" in kv[0] else 1)
        return "; ".join(f"{k.split('=')[-1].strip(chr(34))}: {x}" for k, x in items)
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v)
    return "" if v is None else str(v)


def exif_field(f, key, can_write, t):
    """! @brief (kit field, its value) for one EXIF tag: editable in the kind its type
    asks for, else read-only in its place."""
    editable = can_write and f.get("writable") and not f.get("generated") \
        and f.get("dtype") not in ("binary", "undef")
    raw = f.get("raw") if f.get("present") else ""
    note = " ".join(x for x in (f.get("note") or "", "[{}]".format(f.get("tag_hex") or f.get("dtype") or ""),
                                t("generated") if f.get("generated") else
                                ("" if f.get("writable") else t("read_only"))) if x)
    if not editable:
        return ui.field(key, f["name"], help=note, editable=False), display(f, t) if f.get("present") else ""
    if f.get("values"):
        opts = [["", t("unset")]] + [[k, "{}  ({})".format(v, k)] for k, v in f["values"].items()]
        if f.get("present") and str(raw) not in f["values"]:
            opts.append([str(raw), "⚠ " + t("unknown_value", value=raw)])
        return ui.field(key, f["name"], "select", options=opts, help=note), "" if raw is None else str(raw)
    if f.get("dtype") == "date":
        return ui.field(key, f["name"], "datetime", help=note), exif_to_field(raw)
    if f.get("multiline"):
        return ui.field(key, f["name"], "textarea", rows=2, help=note), "" if raw is None else str(raw)
    if f.get("dtype") in NUMERIC:
        return ui.field(key, f["name"], "number", help=note), raw if raw not in (None, "") else ""
    return ui.field(key, f["name"], help=note, placeholder=t("empty")), "" if raw is None else str(raw)


def field_key(g, f):
    """! @brief A tag's form key: its group and name (XMP repeats names across namespaces,
    EXIF across IFDs)."""
    grp = "".join(ch if ch.isalnum() else "_" for ch in str(g.get("ifd") or g.get("ns") or g.get("name")
                                                            or g.get("number") or ""))
    return "t_{}__{}".format(grp, f.get("name"))


def register(host, readers):
    """! @brief The three tabs. @param readers {"exif": read_exif, "iptc": ..., "xmp": ...}."""
    m = host.core

    def t(key, **p):
        return m.t("metadata.ui.ed." + key, None, **p)

    def arg_on(name):
        return str(request.args.get(name) or "").lower() in ("1", "true", "on", "yes")

    def open_file():
        fp, err = m.resolve_media((request.args.get("filename") or "").strip())
        return None if err else fp

    def unknown_section(g, title):
        """! @brief A group's tags the schema does not know, as a collapsed section."""
        unk = g.get("unknown") or []
        if not unk:
            return None
        return {"title": "{} - {}".format(title, t("unmapped_tags", n=len(unk))), "open": False,
                "view": {"rows": [{"label": u.get("name"), "value": display(u, t)} for u in unk]}}

    def counts(groups):
        present = sum(1 for g in groups for f in g.get("fields") or [] if f.get("present"))
        unknown = sum(len(g.get("unknown") or []) for g in groups)
        return present, unknown

    def view_for(kind):
        def view():
            fp = open_file()
            if not fp:
                return {"lines": [], "forms": {"edit": {"hidden": True}}}
            try:
                data = readers[kind](fp)
            except Exception as e:                       # a damaged file: say so in the tab
                host.logger.error(f"{kind} read {fp}: {e}")
                return {"lines": [t(f"{kind}.read_error", error=str(e))], "state_tone": "danger",
                        "forms": {"edit": {"hidden": True}}}
            groups = data.get(GROUPS[kind]) or []
            show_empty, show_unmapped = arg_on("show_empty"), arg_on("show_unmapped")
            present, unknown = counts(groups)
            plural = lambda k, n: t("{}.{}".format(k, "one" if n == 1 else "other"), b=n)
            src = data.get("source")
            lines = ["\u2190 " + os.path.basename(src) if src else t(f"{kind}.none_found"),
                     "{} \u00b7 {}".format(plural("populated", present), plural("unmapped_n", unknown))]
            fields, values, sections = [], {}, []
            can_write = kind == "exif" and host.can("meta.exif", "write")
            shown = 0
            for g in groups:
                if not (show_unmapped or g.get("mapped") or g.get("unknown")):
                    continue
                title = g.get("title") or g.get("name") or g.get("ns") or "?"
                if kind == "exif" and g.get("ifd"):
                    title = "[{}] {}".format(g["ifd"], title)
                for f in g.get("fields") or []:
                    if not (f.get("present") or show_empty):
                        continue
                    key = field_key(g, f)
                    if kind == "exif":
                        fd, v = exif_field(f, key, can_write, t)
                    else:
                        note = " ".join(x for x in (f.get("note") or "", f.get("dtype") or "",
                                                    t("feeds_title", field=f["feeds"]) if f.get("feeds") else "") if x)
                        fd, v = ui.field(key, f.get("name"), help=note, editable=False), display(f, t)
                    fd["group"] = title
                    fields.append(fd)
                    values[key] = v
                    shown += 1
                sec = unknown_section(g, title)
                if sec:
                    sections.append(sec)
            if not shown:
                lines.append(t("no_populated") if not show_empty else t(f"{kind}.nothing_to_show"))
            return {"lines": lines, "sections": sections,
                    "forms": {"edit": {"fields": fields, "values": values}}}
        return view

    def save(body):
        """! @brief Write the EXIF tags whose value changed (an emptied one is deleted)."""
        fp, err = m.resolve_media((body or {}).get("filename") or "")
        if err:
            return {"success": False, "error": t("read_failed")}
        rel = m.rel(fp)
        if not host.check_path(rel, write=True):
            return {"success": False, "error": m.t("metadata.msg.no_write_access", None)}
        data = readers["exif"](fp)
        patch = {}
        for g in data.get("groups") or []:
            for f in g.get("fields") or []:
                key = field_key(g, f)
                if key not in body or not f.get("writable") or f.get("generated") \
                        or f.get("dtype") in ("binary", "undef"):
                    continue
                new = body[key]
                if f.get("dtype") == "date":
                    new = field_to_exif(new)
                old = f.get("raw") if f.get("present") else ""
                new_s = "" if new is None else str(new).strip()
                if isinstance(new, float) and new.is_integer():
                    new_s = str(int(new))
                if new_s != ("" if old is None else str(old)):
                    patch[f["name"]] = new_s
        if not patch:
            return {"success": True, "message": t("nothing_changed")}
        out = m.update_file(fp, exif=patch)
        res = out.get("exif") or {"success": False, "error": out.get("error")}
        if not res.get("success", False):
            return {"success": False, "error": t("save_error", error=res.get("error") or t("write_failed"))}
        msg = t("saved", written=len(res.get("written") or []), deleted=len(res.get("deleted") or []))
        if res.get("rejected"):
            msg += t("rejected", n=len(res["rejected"]))
        if res.get("skipped"):
            msg += t("skipped", n=len(res["skipped"]))
        return {"success": True, "message": msg, "refile": True}

    for kind in ("exif", "iptc", "xmp"):
        filters = [ui.field("show_empty", m.t("metadata.ui.show_empty", "Show empty fields"), "toggle",
                            context=True),
                   ui.field("show_unmapped", m.t(f"metadata.ui.{kind}.show_unmapped", "Show unmapped groups"),
                            "toggle", context=True)]
        actions = [ui.action("save", m.t("common.save", "Save"), run=save, variant="primary")] \
            if kind == "exif" else []
        host.add_panel(kind, TITLES[kind], place="controls", feature="meta." + kind, kinds=("image", "video"),
                       blocks=[
            ui.status(view_for(kind), id="read"),
            ui.form("edit", filters, actions=actions),
        ])
