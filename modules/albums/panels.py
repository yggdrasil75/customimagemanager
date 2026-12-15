"""! @file
@brief The albums module's UI, declared with the UI kit (modules/ui_kit.py): the Albums
left tab, the open album's banner over the grid, the album strip in the editor, the Add
to album and Edit album dialogs and the bulk bar's Album button. The web page and the
desktop app both draw these declarations; the module ships no script or template.
"""
import urllib.parse

from flask import request

from modules import ui_kit as ui

# The album orders every library has: (token, label key under "albums.sort."). A module's
# own sorts (Albums.register_sort) go in before "-path".
BASE_SORTS = (("", "path"), ("taken", "taken"), ("-taken", "taken_desc"), ("added", "added"),
              ("-added", "added_desc"), ("-path", "path_desc"), ("manual", "manual"))


def register(host, svc, feature):
    """! @brief Declare the panels and the button. Every status view reads the panel's
    context (`album` while an album is open, `filename` in the editor's strip and the
    dialogs opened from it, `filenames` for the selection) from the request."""
    core = host.core

    def tr(key, **params):
        return core.t("albums." + key, None, **params)

    def trn(key, n, **params):
        return tr(f"{key}.{'one' if n == 1 else 'other'}", n=n, **params)

    def sorts(current=""):
        out = [[tok, tr("sort." + key)] for tok, key in BASE_SORTS]
        at = next(i for i, s in enumerate(out) if s[0] == "-path")
        out[at:at] = [[tok, core.t(key, None) or tok] for tok, key in svc.extra_sorts]
        if current and current not in [s[0] for s in out]:
            out.append([current, current])
        return out

    def thumb(rel):
        return "/api/thumb/" + urllib.parse.quote(rel) if rel else None

    def album_list():
        q = request.args.get("q", "").strip().lower()
        rows = svc.enrich(svc.list())
        shown = [a for a in rows if not q or q in a["name"].lower()]
        extra = svc.decorate(shown)
        labels = dict((tok, label) for tok, label in sorts())
        write = host.can(feature, "write")
        items = []
        for a in shown:
            name = a["name"]
            count = trn("images", a["count"])
            if a["sort"]:
                count += " - " + tr("sort_order") + ": " + labels.get(a["sort"], a["sort"])
            lines = ([a["description"]] if a["description"] else []) + [{"text": count, "tone": "muted"}]
            lines += [{"text": n, "tone": "muted"} for n in a.get("notes") or []]
            acts = [ui.row_action(tr("open_label"), scope={"album": name}, title=tr("open"), variant="primary")]
            if write and (a.get("level") or svc.level(name)) == "owner":
                acts += [ui.row_action(core.t("common.rename", None), url="/api/albums/rename", body={"name": name},
                                       ask={"label": tr("rename_prompt"), "field": "new_name", "default": name},
                                       title=tr("rename")),
                         ui.row_action(core.t("common.delete", None), url="/api/albums/delete", body={"name": name},
                                       confirm=tr("confirm_delete", name=name), variant="danger",
                                       title=tr("delete_title"))]
            acts += extra[name]["actions"]
            items.append({"title": name, "badge": " | ".join(extra[name]["badges"]) or None,
                          "lines": lines, "actions": acts, "image": thumb(a["cover"])})
        view = {"items": items, "forms": {"new": {"hidden": not write}}}
        if not rows:
            view["lines"] = [tr("no_albums_yet"), tr("select_images_in_the_gallery") + " "
                             + tr("or_create_an_empty_album")]
        elif not shown:
            view["lines"] = [tr("no_match")]
        return view

    host.add_panel("albums", "Albums", place="left", feature=feature, blocks=[
        ui.form("find", [ui.field("q", "Filter", placeholder="Filter albums...", context=True)]),
        ui.form("new", [ui.field("name", "New album", placeholder="Name"),
                        ui.field("description", "Description", placeholder="Optional")],
                actions=[ui.action("create", "Create", url="/api/albums/create", variant="primary",
                                   on_done="clear")]),
        ui.status(album_list, id="list"),
    ])

    def banner():
        name = request.args.get("album", "").strip()
        a = svc.get(name) if name and svc.level(name) else None
        if a is None:
            return {"lines": [name]}
        edit = svc.can_edit(name)
        lines = [tr("bar.album") + ": " + name]
        if a["description"] or edit:
            lines.append(a["description"] or tr("add_description"))
        lines.append(tr("sort_order") + ": " + dict((t, l) for t, l in sorts(a["sort"])).get(a["sort"], a["sort"]))
        if not edit:
            return {"lines": lines}
        return {"lines": lines, "reorder": "/api/albums/order", "actions": [
            ui.row_action(core.t("common.edit", None), open="album_edit", title=tr("bar.edit_description")),
            ui.row_action(tr("bar.remove"), url="/api/albums/remove", body={"album": name}, needs="selection",
                          confirm=tr("confirm_remove_selected", name=name), variant="danger",
                          title=tr("bar.remove_title")),
            ui.row_action(tr("bar.cover"), url="/api/albums/set_cover", body={"album": name},
                          needs="selection", title=tr("bar.cover_title")),
        ]}

    host.add_panel("album_bar", "Album", place="scope:album", feature=feature,
                   blocks=[ui.status(banner, id="bar")])

    def edit_view():
        name = request.args.get("album", "").strip()
        a = svc.get(name) if name else None
        if a is None or not svc.can_edit(name):
            return {"lines": [tr("errors.cannot_edit")], "forms": {"edit": {"hidden": True}}}
        return {"state": name, "options": {"sorts": sorts(a["sort"])},
                "forms": {"edit": {"values": {"description": a["description"], "sort": a["sort"]}}}}

    def save(body):
        name = str(body.get("album") or "").strip()
        if not svc.exists(name):
            return {"success": False, "error": tr("errors.no_such_album")}
        if not svc.can_edit(name):
            return {"success": False, "error": tr("errors.cannot_edit")}
        try:
            svc.set_sort(name, body.get("sort"))
        except ValueError as e:
            return {"success": False, "error": str(e)}
        svc.set_description(name, body.get("description") or "")
        return {"message": tr("saved", name=name), "relist": True}

    host.add_panel("album_edit", "Edit album", place="dialog", feature=feature, blocks=[
        ui.status(edit_view, id="info"),
        ui.form("edit", [ui.field("description", "Description", "textarea", rows=3),
                         ui.field("sort", "Sort order", "select", options_from="sorts")],
                actions=[ui.action("save", "Save", run=save, variant="primary", on_done="close")]),
    ])

    def add_view():
        files = ui.arg_list(request.args, "filenames") or ui.arg_list(request.args, "filename")
        names = [a["name"] for a in svc.list() if svc.can_edit(a["name"])]
        return {"lines": [trn("add_which", len(files))],
                "options": {"albums": [["", "-"]] + [[n, n] for n in names]}}

    def add(body):
        name = str(body.get("new_name") or "").strip() or str(body.get("album") or "").strip()
        files = [str(f) for f in body.get("filenames") or [body.get("filename")] if f and str(f).strip()]
        if not name:
            return {"success": False, "error": tr("errors.name_required")}
        if not files:
            return {"success": False, "error": tr("select_first")}
        if not svc.can_edit(name):
            return {"success": False, "error": tr("errors.cannot_add")}
        return {"message": trn("added", svc.add(files, name), name=name)}

    host.add_panel("album_add", "Add to album", place="dialog", feature=feature, blocks=[
        ui.status(add_view, id="info"),
        ui.form("add", [ui.field("album", "Album", "select", options_from="albums"),
                        ui.field("new_name", "Or a new album", placeholder="Name")],
                actions=[ui.action("add", "Add", run=add, variant="primary", on_done="close")]),
    ])
    host.add_button("bulk_primary", "album_add", "Album", opens="album_add", needs="selection",
                    feature=feature, title="Add every selected file to an album")

    def file_albums():
        rel = request.args.get("filename", "").strip()
        if not rel:
            return {"hidden": True}
        visible = {a["name"] for a in svc.list()}
        names = [n for n in svc.names(rel) if n in visible]
        write = host.can(feature, "write")
        acts = []
        for n in names:
            acts.append(ui.row_action(n, scope={"album": n}, title=tr("open")))
            if write and svc.can_edit(n):
                acts.append(ui.row_action(tr("editor.remove"), url="/api/albums/remove",
                                          body={"album": n, "files": [rel]}, title=tr("remove_from", name=n)))
        if write:
            acts.append(ui.row_action(tr("editor.add"), open="album_add", title=tr("editor.add_title")))
        head = tr("editor.albums") + (" ({})".format(len(names)) if names else ": " + tr("not_in_any"))
        return {"lines": [head], "actions": acts}

    host.add_panel("album_file", "Albums", place="area:editor_fields", feature=feature,
                   blocks=[ui.status(file_albums, id="chips")])
