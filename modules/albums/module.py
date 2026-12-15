"""! @file
@brief Albums module: named, many-to-many sets of files.

Membership is kept in each member's sidecar as mwg-coll:Collections: this module
registers the metadata package's `albums` sidecar part (the metadata package owns the
serialization and is the one writer) and mirrors it into `album_members`. Album-level
data (description, sort, cover, created) lives in the `albums` table and is mirrored
into the cover file's cim:Data. See README.md.

Owns: the `albums` service and the `tab.albums` feature (service.py), the albums /
album_members tables, the update_file field `albums` (the sidecar part), the gallery's
listing scope `album=` and its order, the search token album:, the /api/albums* routes,
the declared UI (panels.py: the Albums tab, the album banner over the grid, the editor's
album strip, the dialogs and the bulk "Album" button), and the album part of a sync and
of a sidecar rebuild. With the module off the core has no album code at all and mwg-coll in the
sidecars is carried over untouched.
"""

import threading

from flask import jsonify, request

from . import panels
from . import service as S

MANIFEST = {
    "id":          "albums",
    "name":        "Albums",
    "version":     "1.0.0",
    "description": "Albums: named sets of files, kept in each file's sidecar (mwg-coll:Collections), "
                   "with the Albums tab, album search and per-album order.",
    "core":        False,
    "requires":    ["metadata"],
    "pip":         [],
    "assets":      [],
}

# The permission: read = see albums, write = create / edit them.
FEATURE = "tab.albums"


def _unquote(value):
    """! @brief A search token's value without its quotes."""
    return str(value or "").strip().strip('"').strip()


def register(host):
    core = host.core
    svc = S.Albums(host)
    md = host.get_service("metadata")

    def tr(key, **params):
        return core.t("albums." + key, None, **params)

    def _check(db):
        try:
            S.migrate(db, host.logger)
        except Exception as e:
            host.logger.error(f"albums migration: {e}")

    # description / sort / cover / created exist only here (mirrored into the cover file's
    # cim:Data for a rebuild, but the DB is where they are edited)
    host.add_table(S.ALBUMS_DDL, kind="state")
    # from each file's mwg-coll:Collections; the check (which alters both tables) runs
    # once both exist
    host.add_table(S.MEMBERS_DDL, kind="mirrored", check=_check)

    md.sidecar.register_part(md.sidecar.albums_part())

    # None: the write carried an unreadable sidecar's albums verbatim, membership unknown
    def _after_write(filepath, values):
        if values.get("albums") is not None:
            svc.sync(core.rel(filepath), values["albums"])
    md.sidecar.register_after_write("albums", _after_write)

    def _need_edit(name):
        if not svc.can_edit(name):
            raise PermissionError(tr("errors.no_write_access_album", name=name))

    def _add_action(rel_paths, album):
        if svc.exists(album):
            _need_edit(album)
        for r in rel_paths or ():
            if not host.check_path(r, write=True):
                raise PermissionError(tr("errors.no_write_access", rel=r))
        return svc.add(rel_paths, album)

    def _remove_action(rel_paths, album):
        _need_edit(album)
        for r in rel_paths or ():
            if not host.check_path(r, write=True):
                raise PermissionError(tr("errors.no_write_access", rel=r))
        return svc.remove(rel_paths, album)

    rels_param = {"type": "array", "items": {"type": "string"}, "description": "rel paths"}
    album_param = {"type": "string", "description": "the album's name"}
    host.register_feature(FEATURE, "Albums tab (read=view, write=create/edit)",
                          section="gallery_tabs", section_label="Gallery tabs", default="read",
                          actions={
        "list": {"fn": svc.list,
                 "level": "read", "description": "Every album you may see: name, count, cover, level.",
                 "params": {"type": "object", "properties": {}}},
        "of": {"fn": svc.names, "level": "read", "description": "A file's albums.",
               "params": {"type": "object", "properties": {
                   "rel": {"type": "string", "description": "the file's rel path"}}, "required": ["rel"]}},
        "add": {"fn": _add_action, "description": "Add files to an album (created if new).",
                "params": {"type": "object", "properties": {"rel_paths": rels_param, "album": album_param},
                           "required": ["rel_paths", "album"]}},
        "remove": {"fn": _remove_action, "description": "Remove files from an album.",
                   "params": {"type": "object", "properties": {"rel_paths": rels_param, "album": album_param},
                              "required": ["rel_paths", "album"]}},
    })
    host.provide_service("albums", svc)

    host.on("file.indexed", lambda rel_path, abs_path=None: svc.refresh(rel_path, abs_path))
    def _on_changed(rel_path, abs_path=None, fields=()):
        svc.flush_created()
        if S.touches(fields):
            svc.refresh(rel_path, abs_path)
    host.on("file.metadata_changed", _on_changed)
    host.on("file.deleted", lambda rel_path: svc.drop(rel_path))
    host.on("file.renamed", lambda old_rel, new_rel: svc.repoint(old_rel, new_rel))

    def _on_sync(direction, rel_paths=None):
        if direction == "pull":
            svc.rebuild(rel_paths)
            svc.restore(rel_paths)
        elif direction == "push":
            svc.push()
    host.on("library.sync", _on_sync)

    def _on_sidecar_rebuild(rel_path):
        names = S.clean_names(svc.names(rel_path) + svc.salvage(rel_path))
        if not names:
            return None
        kept = {r["album"]: (r["added"], r["position"]) for r in host.db().execute(
            "SELECT album, added, position FROM album_members WHERE rel_path=?", (rel_path,))}

        def restore():
            ok = svc.set_names(rel_path, names)
            db = host.db()
            for album, (added, pos) in kept.items():
                db.execute("UPDATE album_members SET added=?, position=? WHERE album=? AND rel_path=?",
                           (added, pos, album, rel_path))
                if pos is not None:
                    svc.set_position(rel_path, album, pos)
            db.commit()
            return {"success": ok}
        return restore
    host.on("sidecar.rebuild", _on_sidecar_rebuild)

    # the mirror may have fallen behind while this module was off (files indexed, moved or
    # deleted without it): at start, in the background, the files indexed since the last
    # pass (files rowid above the mark) and the rows whose file left the library are read
    # again (svc.stale). Cheap when nothing changed: two queries.
    host.add_config_key("albums_backfill_rowid", default=-1,
                        validate=lambda v: int(v) if str(v).lstrip("-").isdigit() else -1)

    def _backfill():
        top, rels = svc.stale(int(host.config.get("albums_backfill_rowid", -1)))
        if not rels and top == host.config.get("albums_backfill_rowid"):
            return

        def run():
            svc.rebuild(rels)
            host.set_config("albums_backfill_rowid", top)
        threading.Thread(target=run, daemon=True, name="albums_backfill").start()
    host.on_startup(_backfill)

    host.register_listing_scope("album", svc.files_in, order=svc.order)

    def _album_token(negate):
        def handler(tok, value):
            name = _unquote(value)
            if not name:
                return "", []
            sql, params = svc.files_in(name)
            return (f"NOT ({sql})" if negate else sql), params
        return handler
    host.register_search_type("album:", _album_token(False),
                              help='album:<name> - files in that album (album:"Summer 2024"; '
                                   '-album: negates)')
    host.register_search_type("-album:", _album_token(True))
    host.search_help.pop("-album:", None)

    def _body():
        return request.json or {}

    def _files(d):
        files = d.get("files") or d.get("filenames") or ([d["filename"]] if d.get("filename") else [])
        return [str(f) for f in files if str(f).strip()]

    def api_albums():
        """! @brief Every album with its count and cover."""
        return jsonify({"success": True, "albums": svc.enrich(svc.list())})

    def api_create():
        """! @brief Create an album, optionally with files.
        @param description  its description (optional).
        @param sort         its sort token (optional).
        @param files        rel paths to add (optional)."""
        d = _body()
        name = str(d.get("name", "")).strip()
        if not name:
            return jsonify({"success": False, "error": tr("errors.name_required")}), 400
        if svc.exists(name):
            return jsonify({"success": False, "error": tr("errors.exists")}), 409
        try:
            svc.sort_clean(d.get("sort"))
        except ValueError as e:
            return jsonify({"success": False, "error": str(e)}), 400
        svc.create(name, d.get("description", ""), d.get("sort"))
        files = _files(d)
        added = svc.add(files, name) if files else 0
        return jsonify({"success": True, "name": name, "added": added})

    def api_delete():
        """! @brief Delete an album (removed from every member's sidecar; files stay)."""
        name = str(_body().get("name", "")).strip()
        if not name:
            return jsonify({"success": False, "error": tr("errors.name_required")}), 400
        if svc.level(name) != "owner":
            return jsonify({"success": False, "error": tr("errors.owner_delete")}), 403
        members = svc.members(name, ordered=False)
        svc.delete(name)
        return jsonify({"success": True, "removed": len(members)})

    def api_rename():
        """! @brief Rename an album in every member's sidecar."""
        d = _body()
        old = str(d.get("name", "")).strip()
        new = str(d.get("new_name", "")).strip()
        if not old or not new:
            return jsonify({"success": False, "error": core.t("errors.both_names_are_required", None)}), 400
        if old == new:
            return jsonify({"success": True, "changed": 0})
        if svc.level(old) != "owner":
            return jsonify({"success": False, "error": tr("errors.owner_rename")}), 403
        if svc.exists(new):
            return jsonify({"success": False, "error": tr("errors.exists")}), 409
        return jsonify({"success": True, "changed": svc.rename(old, new)})

    def api_add():
        """! @brief Add files to an album (created if new).
        @param files  rel paths."""
        d = _body()
        name = str(d.get("album", "")).strip()
        files = _files(d)
        if not name or not files:
            return jsonify({"success": False, "error": tr("errors.album_and_files")}), 400
        if not svc.can_edit(name):
            return jsonify({"success": False, "error": tr("errors.cannot_add")}), 403
        return jsonify({"success": True, "added": svc.add(files, name)})

    def api_remove():
        """! @brief Remove files from an album.
        @param files  rel paths."""
        d = _body()
        name = str(d.get("album", "")).strip()
        files = _files(d)
        if not name or not files:
            return jsonify({"success": False, "error": tr("errors.album_and_files")}), 400
        if not svc.can_edit(name):
            return jsonify({"success": False, "error": tr("errors.cannot_remove")}), 403
        return jsonify({"success": True, "removed": svc.remove(files, name), "relist": True})

    def api_set_cover():
        """! @brief Set an album's cover file.
        @param cover      a member's rel path ('' = the first member).
        @param filenames  instead of cover: the one selected file (the album banner's button)."""
        d = _body()
        name = str(d.get("album", "")).strip()
        if not name:
            return jsonify({"success": False, "error": tr("errors.name_required")}), 400
        if not svc.can_edit(name):
            return jsonify({"success": False, "error": tr("errors.cannot_edit")}), 403
        cover = d.get("cover")
        if cover is None:
            picked = d.get("filenames") or []
            if len(picked) != 1:
                return jsonify({"success": False, "error": tr("cover_select_one")}), 400
            cover = picked[0]
        svc.set_cover(name, str(cover).strip())
        return jsonify({"success": True, "cover": svc.cover(name)})

    def _edit_target(d):
        name = str(d.get("album", "")).strip()
        if not name:
            return None, (jsonify({"success": False, "error": tr("errors.name_required")}), 400)
        if not svc.exists(name):
            return None, (jsonify({"success": False, "error": tr("errors.no_such_album")}), 404)
        if not svc.can_edit(name):
            return None, (jsonify({"success": False, "error": tr("errors.cannot_edit")}), 403)
        return name, None

    def api_describe():
        """! @brief Set an album's description (mirrored into its cover file).
        @param description  the text ('' clears it)."""
        d = _body()
        name, err = _edit_target(d)
        if err:
            return err
        return jsonify({"success": True, "description": svc.set_description(name, d.get("description", ""))})

    def api_sort():
        """! @brief Set an album's grid order.
        @param sort   a sort token ('' = by path; added, manual or a search sort: key, "-" for descending)."""
        d = _body()
        name, err = _edit_target(d)
        if err:
            return err
        try:
            sort = svc.set_sort(name, d.get("sort"))
        except ValueError as e:
            return jsonify({"success": False, "error": str(e)}), 400
        return jsonify({"success": True, "sort": sort, "relist": True})

    def api_order():
        """! @brief Reorder album members by hand: the listed members take the slots they
        already hold in the album's current order, in the order given (so one page of the
        grid can be reordered alone). The album's sort becomes "manual".
        @param rel_paths  members in their new order."""
        d = _body()
        name, err = _edit_target(d)
        if err:
            return err
        moved = svc.reorder(name, d.get("rel_paths") or [])
        if moved is None:
            return jsonify({"success": False, "error": tr("errors.no_members_given")}), 400
        return jsonify({"success": True, "moved": moved, "sort": "manual", "relist": True})

    def api_of():
        """! @brief The albums a file is in (those the requester may see) and every album
        they may see."""
        fn = str(_body().get("filename", "")).strip()
        visible = svc.list()
        names = {a["name"] for a in visible}
        return jsonify({"success": True, "albums": [a for a in svc.names(fn) if a in names],
                        "all": [a["name"] for a in visible]})

    host.add_route("/api/albums", api_albums, feature=FEATURE)
    host.add_route("/api/albums/create", api_create, methods=["POST"], feature=FEATURE, level="write",
                   action="album_create", fields=("name",))
    host.add_route("/api/albums/delete", api_delete, methods=["POST"], feature=FEATURE, level="write",
                   action="album_delete", fields=("name",))
    host.add_route("/api/albums/rename", api_rename, methods=["POST"], feature=FEATURE, level="write",
                   action="album_rename", fields=("name", "new_name"))
    host.add_route("/api/albums/add", api_add, methods=["POST"], feature=FEATURE, level="write",
                   action="album_add", fields=("album", "files"))
    host.add_route("/api/albums/remove", api_remove, methods=["POST"], feature=FEATURE, level="write",
                   action="album_remove", fields=("album", "files"))
    host.add_route("/api/albums/set_cover", api_set_cover, methods=["POST"], feature=FEATURE,
                   level="write")
    host.add_route("/api/albums/describe", api_describe, methods=["POST"], feature=FEATURE,
                   level="write", action="album_describe", fields=("album",))
    host.add_route("/api/albums/sort", api_sort, methods=["POST"], feature=FEATURE, level="write",
                   action="album_sort", fields=("album", "sort"))
    host.add_route("/api/albums/order", api_order, methods=["POST"], feature=FEATURE, level="write",
                   action="album_order", fields=("album",))
    host.add_route("/api/albums/of", api_of, methods=["POST"], feature=FEATURE)

    panels.register(host, svc, FEATURE)
    host.logger.info("albums module: service, feature, tables, sidecar part, listing scope, routes and UI registered")
