"""! @file
@brief Trash bin module: deleting a file is reversible.
======================================================================
The core raises `file.trash` (rel_path, abs_path, members) before it removes
a file, unless the request said `permanent: true`. This module claims the
event, moves the file and its sidecars out of the library and answers truthy,
so the core only drops the thumbnail and the DB rows. Two backends:

  * internal (default): members go to `<media_dir>/.trash/<id>/` keeping their
    file names (dot-folders are invisible to the library scan). A row in
    `trash_items` keeps the original rel_path, the member names, a snapshot
    of the files row (size, dimensions, kind, description), the file's tags
    (from the tagging service, while it is on; they also travel in the sidecar) and the
    thumbnail bytes, so the Trash view can show what was deleted and a
    restore puts everything back at the original path (with a " (restored)"
    suffix when the path is taken again) and re-indexes it from disk.
  * os: `send2trash` hands the members to the operating system's recycle
    bin. The row is still recorded (restorable=0) so the history is visible,
    but restoring is up to the OS. When `send2trash` is not installed the
    module falls back to the internal bin and logs a warning.

Settings (Modules tab, this module's row): `trash_backend` ("internal" |
"os") and `trash_retention_days` (default 30, 0 = keep forever). A daily
background sweep purges items older than the retention and prunes rows
whose folder vanished; it also runs once at startup.

Routes (feature "trash", section Library; read to view, write to change):
  GET  /api/trash/list?offset=&limit=   items, total, bytes
  GET  /api/trash/thumb/<id>            the stored thumbnail
  POST /api/trash/restore {ids}         move members back, re-index
  POST /api/trash/purge {ids}           delete forever
  POST /api/trash/empty                 delete everything forever
  GET  /api/trash/status                backend, availability, count, bytes, retention

Non-admin users see, restore and purge only the items they deleted; admins
see everything. The module publishes the service "trash" (`sweep`,
`trash_dir`, `backend`) for other modules and its tests.
"""
import json
import os
import secrets
import shutil
import threading
import time

from flask import request, jsonify, g, Response, has_request_context
from modules import ui_kit as ui

from optional_deps import optional_import

send2trash, _HAVE_SEND2TRASH = optional_import("send2trash", "send2trash", quiet=True)

MANIFEST = {
    "id":          "trash",
    "name":        "Trash bin",
    "version":     "1.0.0",
    "description": "Deleted files go to a recycle bin (the app's own, or the "
                   "OS one) and can be restored or purged from the Trash view.",
    "core":        False,
    "requires":    [],
    "pip":         [],
    "pip_optional": ["send2trash"],
    "assets":      [],
}

TRASH_DIRNAME = ".trash"
BACKENDS = ("internal", "os")
SWEEP_INTERVAL = 3600

_DDL = """
CREATE TABLE IF NOT EXISTS trash_items (
    id          TEXT PRIMARY KEY,
    rel_path    TEXT NOT NULL,
    members     TEXT NOT NULL DEFAULT '[]',   -- json: member file names
    size        INTEGER DEFAULT 0,
    deleted_at  REAL,
    deleted_by  TEXT DEFAULT '',
    width       INTEGER,
    height      INTEGER,
    media_kind  TEXT,
    tags        TEXT,
    description TEXT,
    thumb       BLOB,
    restorable  INTEGER DEFAULT 1,
    backend     TEXT DEFAULT 'internal'
);
CREATE INDEX IF NOT EXISTS idx_trash_deleted_at ON trash_items(deleted_at);
"""

_LIST_COLS = ("id", "rel_path", "members", "size", "deleted_at", "deleted_by",
              "width", "height", "media_kind", "tags", "description", "restorable", "backend")


def _new_id():
    """! @brief A unique item id: millisecond timestamp plus random hex."""
    return f"{int(time.time() * 1000):x}-{secrets.token_hex(4)}"


def _tiering():
    """! @brief The tiering module, or None (tests / tools without it)."""
    try:
        import tiering
        return tiering
    except Exception:
        return None


def _drop_tier_links(folder):
    """! @brief Delete the library links in a bin item for good, with the tier objects
    they point at (tiering.safe_remove). A link moved into the bin keeps its object
    alive (tiering counts links anywhere in media/); purging the item must release it
    on purpose, or the object stays as a lost file."""
    tr = _tiering()
    if tr is None or not os.path.isdir(folder):
        return
    for n in os.listdir(folder):
        p = os.path.join(folder, n)
        if os.path.islink(p):
            try:
                tr.safe_remove(p)
            except OSError:
                pass


def _move(src, dst):
    """! @brief Move a file, same filesystem first (os.replace), then shutil.move."""
    try:
        os.replace(src, dst)
    except OSError:
        shutil.move(src, dst)


def _row_dict(row):
    """! @brief A trash_items row as the JSON the list endpoint returns."""
    d = {k: row[k] for k in _LIST_COLS}
    try:
        d["members"] = json.loads(row["members"] or "[]")
    except Exception:
        d["members"] = []
    d["name"] = os.path.basename(row["rel_path"] or "")
    d["restorable"] = bool(row["restorable"])
    return d


def register(host):
    """! @brief Wire the trash bin into the host: settings, table, event hook, routes, sweep."""
    core = host.core

    def tr(key, **params):
        """! @brief This module's text `key` ("trash.<key>" in locales/) in the request's language."""
        return core.t("trash." + key, None, **params)

    trash_dir = os.path.join(host.media_dir, TRASH_DIRNAME)

    host.add_table(_DDL, kind="state")
    host.register_feature("trash", "Trash bin", section="library",
                          section_label="Library", default="write")

    # -- settings ------------------------------------------------------------
    def _validate_backend(v):
        """! @brief Accept only a known backend name."""
        v = str(v or "internal").strip().lower()
        if v not in BACKENDS:
            raise ValueError("backend must be one of " + ", ".join(BACKENDS))
        return v

    def _validate_days(v):
        """! @brief Retention in whole days, 0 = keep forever."""
        return max(0, int(float(v or 0)))

    host.add_config_key("trash_backend", default="internal", validate=_validate_backend)
    host.add_config_key("trash_retention_days", default=30, validate=_validate_days)
    host.add_settings_field(
        key="trash_backend", label="Trash backend", kind="select", pane="module",
        options=[{"value": "internal", "label": "Internal bin (media/.trash)"},
                 {"value": "os", "label": "OS recycle bin (send2trash)"}],
        help="The OS bin needs send2trash.")
    host.add_settings_field(
        key="trash_retention_days", label="Keep deleted files for (days)", kind="number",
        pane="module", help="0 keeps them until purged by hand.")

    def backend():
        """! @brief The effective backend: "os" only when send2trash imports."""
        want = str(host.config.get("trash_backend") or "internal").lower()
        if want == "os" and not _HAVE_SEND2TRASH:
            host.logger.warning("trash: backend 'os' chosen but send2trash is not installed; using the internal bin")
            return "internal"
        return want if want in BACKENDS else "internal"

    def retention_days():
        """! @brief Current retention, in days (0 = forever)."""
        try:
            return max(0, int(host.config.get("trash_retention_days") or 0))
        except (TypeError, ValueError):
            return 30

    # -- who is asking -------------------------------------------------------
    def viewer():
        """! @brief (username, is_admin) for the request; anonymous (auth off) is an admin."""
        u = g.get("user") if has_request_context() else None
        return (u or {}).get("username", ""), not u or not u.get("id") or host.is_admin()

    def scope_clause():
        """! @brief (sql, params) restricting trash rows to what the viewer may see."""
        user, admin = viewer()
        if admin:
            return "1=1", []
        return "deleted_by=?", [user]

    # -- the delete hook -------------------------------------------------------
    def snapshot_tags(rel_path):
        """! @brief The file's tags as JSON [{"tag", "confirmed"}] for the bin's record,
        from the tagging service; None while tagging is off or the file has none."""
        tg = host.get_service("tagging")
        if tg is None:
            return None
        try:
            got = tg.get(rel_path)
        except Exception as e:
            host.logger.debug(f"trash: no tags for {rel_path}: {e}")
            return None
        return json.dumps(got) if got else None

    def on_trash(rel_path, abs_path, members, **_kw):
        """! @brief Claim a delete: move the members into the bin and record the item.
        @return True when the members were moved away (the core skips its removal).
        """
        members = [m for m in (members or []) if m and os.path.exists(m)]
        if not members:
            return None
        if abs_path not in members:
            members.insert(0, abs_path)
        db = host.db()
        row = db.execute("SELECT width, height, media_kind, description "
                         "FROM files WHERE rel_path=?", (rel_path,)).fetchone()
        tags = snapshot_tags(rel_path)
        thumb = None
        try:
            got = core.thumb_bytes(rel_path, abs_path)
            if got and got[1] == "image/jpeg":
                thumb = got[0]
        except Exception as e:
            host.logger.debug(f"trash: no thumbnail for {rel_path}: {e}")
        size = 0
        for m in members:
            try:
                size += os.path.getsize(m)
            except OSError:
                pass
        item_id = _new_id()
        be = backend()
        names = [os.path.basename(m) for m in members]
        if be == "os":
            tr = _tiering()
            for m in members:
                if tr is not None and os.path.islink(m):
                    # the OS bin gets the link only: its tier object is deleted on purpose
                    tr.discard(os.path.realpath(m))
                send2trash(m)
            restorable = 0
        else:
            dest = os.path.join(trash_dir, item_id)
            os.makedirs(dest, exist_ok=True)
            for m, name in zip(members, names):
                _move(m, os.path.join(dest, name))
            restorable = 1
        db.execute(
            "INSERT OR REPLACE INTO trash_items (id, rel_path, members, size, deleted_at, deleted_by, "
            "width, height, media_kind, tags, description, thumb, restorable, backend) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (item_id, rel_path, json.dumps(names), size, time.time(), viewer()[0],
             row["width"] if row else None, row["height"] if row else None,
             row["media_kind"] if row else None, tags,
             row["description"] if row else None, thumb, restorable, be))
        db.commit()
        return True

    host.on("file.trash", on_trash)

    # -- item operations -------------------------------------------------------
    def fetch_items(ids):
        """! @brief The viewer's rows for `ids` (write: those they may change)."""
        ids = [str(i) for i in (ids or []) if i]
        if not ids:
            return []
        sql, params = scope_clause()
        q = "SELECT * FROM trash_items WHERE %s AND id IN (%s)" % (sql, ",".join("?" * len(ids)))
        return host.db().execute(q, params + ids).fetchall()

    def purge_row(row):
        """! @brief Delete an item's files (internal bin) and its row."""
        item_dir = os.path.join(trash_dir, row["id"])
        if row["backend"] != "os" and os.path.isdir(item_dir):
            _drop_tier_links(item_dir)
            shutil.rmtree(item_dir, ignore_errors=True)
        db = host.db()
        db.execute("DELETE FROM trash_items WHERE id=?", (row["id"],))
        db.commit()

    def restore_row(row):
        """! @brief Move an item's members back into the library and re-index it.
        @return (new rel_path, None) or (None, error).
        """
        if not row["restorable"] or row["backend"] == "os":
            return None, tr("msg.not_restorable")
        item_dir = os.path.join(trash_dir, row["id"])
        try:
            names = json.loads(row["members"] or "[]")
        except Exception:
            names = []
        names = [n for n in names if os.path.exists(os.path.join(item_dir, n))]
        if not names:
            return None, tr("msg.gone")
        rel = row["rel_path"]
        primary = os.path.basename(rel)
        if primary not in names:
            primary = names[0]
        base = os.path.splitext(primary)[0]
        target = host.safe_path(host.media_dir, rel)
        if not target:
            return None, tr("msg.unsafe_path")
        dest_dir = os.path.dirname(target)
        os.makedirs(dest_dir, exist_ok=True)
        new_base = base
        while any(os.path.exists(os.path.join(dest_dir, new_base + n[len(base):])) for n in names):
            new_base += " (restored)"
        if not host.check_path(core.rel(os.path.join(dest_dir, new_base + primary[len(base):])), write=True):
            return None, tr("msg.no_write")
        new_rel = ""
        for n in names:
            new_name = new_base + n[len(base):]
            _move(os.path.join(item_dir, n), os.path.join(dest_dir, new_name))
            if n == primary:
                new_rel = core.rel(os.path.join(dest_dir, new_name))
        shutil.rmtree(item_dir, ignore_errors=True)
        db = host.db()
        db.execute("DELETE FROM trash_items WHERE id=?", (row["id"],))
        db.commit()
        try:
            core.index_file(new_rel, force=True)
        except Exception as e:
            host.logger.error(f"trash: re-index of {new_rel} failed: {e}")
        return new_rel, None

    def totals(sql, params):
        """! @brief (count, bytes) of the rows matching a scope clause."""
        r = host.db().execute(f"SELECT COUNT(*) AS n, COALESCE(SUM(size), 0) AS b "
                              f"FROM trash_items WHERE {sql}", params).fetchone()
        return int(r["n"]), int(r["b"])

    # -- retention sweep -------------------------------------------------------
    def sweep():
        """! @brief Purge items older than the retention; drop rows whose folder vanished.
        @return the number of rows removed.
        """
        db = host.db()
        removed = 0
        days = retention_days()
        if days > 0:
            cutoff = time.time() - days * 86400
            for row in db.execute("SELECT * FROM trash_items WHERE deleted_at < ?", (cutoff,)).fetchall():
                purge_row(row); removed += 1
        for row in db.execute("SELECT * FROM trash_items WHERE backend != 'os'").fetchall():
            if not os.path.isdir(os.path.join(trash_dir, row["id"])):
                purge_row(row); removed += 1
        # folders in the bin no row knows about are leftovers of a lost DB: keep them
        return removed

    def _sweep_loop():
        """! @brief Daemon loop: sweep every hour (cheap; the retention is in days)."""
        while True:
            time.sleep(SWEEP_INTERVAL)
            try:
                sweep()
            except Exception as e:
                host.logger.error(f"trash sweep failed: {e}")

    def _start():
        """! @brief Startup: sweep once and start the hourly sweep thread."""
        try:
            n = sweep()
            if n:
                host.logger.info(f"trash: startup sweep removed {n} item(s)")
        except Exception as e:
            host.logger.error(f"trash startup sweep failed: {e}")
        threading.Thread(target=_sweep_loop, name="trash-sweep", daemon=True).start()

    host.on_startup(_start)

    # -- routes --------------------------------------------------------------
    def api_list():
        """! @brief GET: a page of the viewer's trash items (_list)."""
        return _list(request.args)

    def _list(args, cap=500):
        """! @brief Page of the viewer's trash items, newest first (args offset, limit)."""
        try:
            offset = max(0, int(args.get("offset", 0)))
            limit = max(1, min(cap, int(args.get("limit", 200))))
        except ValueError:
            return jsonify({"success": False, "error": tr("msg.bad_offset")}), 400
        sql, params = scope_clause()
        cols = ", ".join(_LIST_COLS)
        rows = host.db().execute(
            f"SELECT {cols} FROM trash_items WHERE {sql} ORDER BY deleted_at DESC, id DESC "
            f"LIMIT ? OFFSET ?", params + [limit, offset]).fetchall()
        total, nbytes = totals(sql, params)
        return jsonify({"success": True, "items": [_row_dict(r) for r in rows],
                        "total": total, "bytes": nbytes, "offset": offset, "limit": limit})

    def api_thumb(item_id):
        """! @brief The thumbnail stored with an item, or 404."""
        sql, params = scope_clause()
        row = host.db().execute(f"SELECT thumb FROM trash_items WHERE id=? AND {sql}",
                                [item_id] + params).fetchone()
        if not row or not row["thumb"]:
            return "", 404
        return Response(bytes(row["thumb"]), mimetype="image/jpeg",
                        headers={"Cache-Control": "private, max-age=86400"})

    def ids_of(body):
        """! @brief Item ids of a request: `ids`, or the trash view's entries selected in the
        gallery (`filenames` "trash/<id>/<name>", the bulk bar's buttons)."""
        ids = list(body.get("ids") or [])
        for fn in body.get("filenames") or []:
            parts = str(fn).split("/")
            if len(parts) >= 3 and parts[0] == "trash" and parts[1]:
                ids.append(parts[1])
        return ids

    def api_restore():
        """! @brief Restore items: {ids} or {filenames} (trash view entries).
        @return restored [{id, rel_path}] and errors [{id, error}]."""
        body = request.json or {}
        rows = fetch_items(ids_of(body))
        restored, errors = [], []
        for row in rows:
            try:
                new_rel, err = restore_row(row)
            except Exception as e:
                new_rel, err = None, str(e)
            if err:
                errors.append({"id": row["id"], "error": err})
            else:
                restored.append({"id": row["id"], "rel_path": new_rel})
        core.audit("trash_restore", f"restored={len(restored)} errors={len(errors)}")
        msg = tr("ui.restored_errors", n=len(restored), failed=len(errors), error=errors[0]["error"]) if errors \
            else tr("ui.restored", n=len(restored))
        return jsonify({"success": True, "restored": restored, "errors": errors, "message": msg})

    def api_purge():
        """! @brief Delete items forever: {ids} or {filenames} (trash view entries)."""
        return jsonify(purge_ids(ids_of(request.json or {})))

    def purge_ids(ids):
        """! @brief Delete the viewer's items `ids` forever. @return the reply."""
        rows = fetch_items(ids)
        for row in rows:
            purge_row(row)
        core.audit("trash_purge", f"purged={len(rows)}")
        return {"success": True, "purged": len(rows), "message": tr("ui.purged", n=len(rows))}

    def api_empty():
        """! @brief Delete every item the viewer may see."""
        sql, params = scope_clause()
        rows = host.db().execute(f"SELECT * FROM trash_items WHERE {sql}", params).fetchall()
        for row in rows:
            purge_row(row)
        core.audit("trash_empty", f"purged={len(rows)}")
        return jsonify({"success": True, "purged": len(rows), "message": tr("ui.purged", n=len(rows))})

    def api_status():
        """! @brief Backend in use, available backends, count, bytes, retention."""
        sql, params = scope_clause()
        count, nbytes = totals(sql, params)
        return jsonify({"success": True, "backend": backend(),
                        "configured_backend": host.config.get("trash_backend") or "internal",
                        "available_backends": ["internal"] + (["os"] if _HAVE_SEND2TRASH else []),
                        "send2trash": bool(_HAVE_SEND2TRASH),
                        "count": count, "bytes": nbytes,
                        "retention_days": retention_days(), "dir": trash_dir})

    host.add_route("/api/trash/list", api_list, feature="trash")
    host.add_route("/api/trash/thumb/<item_id>", api_thumb, feature="trash")
    host.add_route("/api/trash/status", api_status, feature="trash")
    host.add_route("/api/trash/restore", api_restore, methods=["POST"], feature="trash",
                   level="write", action="trash_restore")
    host.add_route("/api/trash/purge", api_purge, methods=["POST"], feature="trash",
                   level="write", action="trash_purge")
    host.add_route("/api/trash/empty", api_empty, methods=["POST"], feature="trash",
                   level="write", action="trash_empty")

    _declare_ui(host, tr, _list, api_status, ids_of, purge_ids)

    host.provide_service("trash", {"sweep": sweep, "trash_dir": trash_dir,
                                   "backend": backend, "send2trash": _HAVE_SEND2TRASH})
    host.logger.info("trash module registered (backend=%s)" % backend())


def _bytes(n):
    """! @brief 1536 -> "1.5 KB"."""
    n, i, units = float(n or 0), 0, ("B", "KB", "MB", "GB", "TB")
    while n >= 1024 and i < len(units) - 1:
        n, i = n / 1024, i + 1
    return "{:.1f} {}".format(n, units[i]) if i else "{} B".format(int(n))


def _declare_ui(host, tr, list_route, status_route, ids_of, purge_ids):
    """! @brief The trash bin's UI, declared (no script, no CSS): "Trash" in the gallery's
    view switcher lists the bin in the grid (entries "trash/<id>/<name>" of kind
    "trashed": their stored thumbnail, a click selects) under a strip of the totals with
    Empty trash; Restore on the bulk bar there. "Delete forever" on the bulk bar deletes
    the selection without passing through the bin (bin items: for good)."""
    def T(key, **p):
        """! @brief A translated UI string."""
        return tr("ui." + key, **p)

    def Tn(key, n):
        """! @brief A translated count string (one / other)."""
        return T("{}.{}".format(key, "one" if n == 1 else "other"), n=n)

    host.add_entry_kind("trashed", label=T("trash"), opens="select")

    def when(ts):
        """! @brief A date and time for a timestamp, or ""."""
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else ""

    def listing(args):
        """! @brief The trash view's gallery listing."""
        r = list_route(args, cap=10 ** 7)
        d = (r[0] if isinstance(r, tuple) else r).get_json() or {}
        if d.get("success") is False:
            return r
        files = []
        for it in d.get("items") or []:
            ids = {"ids": [it["id"]]}
            acts = [ui.row_action(T("restore"), url="/api/trash/restore", body=ids, variant="ok")] \
                if it["restorable"] else []
            acts.append(ui.row_action(T("delete_forever"), url="/api/trash/purge", body=ids, variant="danger",
                                      confirm=Tn("purge_confirm", 1)))
            # each tile as the bin drew it: name, deleted date and size, its own buttons
            files.append({"filename": "trash/{}/{}".format(it["id"], it["name"]), "kind": "trashed",
                          "title": it["name"], "thumb_url": "/api/trash/thumb/{}".format(it["id"]),
                          "width": it.get("width") or 0, "height": it.get("height") or 0,
                          "rel_path": it["rel_path"], "deleted_at": it["deleted_at"],
                          "caption": [it["name"], "{} - {}{}".format(when(it["deleted_at"]), _bytes(it["size"]),
                                                                      "" if it["restorable"] else " - " + T("os_bin"))],
                          "hint": it["rel_path"] + "\n" + (T("deleted_by", when=when(it["deleted_at"]), who=it["deleted_by"])
                                                           if it.get("deleted_by") else T("deleted_at", when=when(it["deleted_at"]))),
                          "actions": acts})
        return {"files": files, "total": d.get("total", len(files))}

    host.add_gallery_view("trash", T("trash"), listing, feature="trash", title=T("trash_tip"))
    host.add_button("gallery_bulk", "trash_restore", T("restore_selected"), url="/api/trash/restore",
                    needs="selection", feature="trash", variant="ok", on_done="reload", views=["trash"])

    def totals():
        """! @brief The trash view's strip: totals and Empty trash."""
        st = status_route().get_json()
        line = Tn("items", st.get("count") or 0) + ", " + _bytes(st.get("bytes")) + \
            (T("os_bin_suffix") if st.get("backend") == "os" else "") + \
            (T("kept_days", n=st["retention_days"]) if st.get("retention_days") else "")
        return {"lines": [line], "actions": [ui.row_action(T("empty_trash"), url="/api/trash/empty", variant="danger",
                                                           confirm=T("empty_confirm", n=st.get("count") or 0))]}

    # over the grid while the trash view shows, as the view's own bar was
    host.add_panel("trash_bar", T("trash"), place="view:trash", feature="trash", blocks=[ui.status(totals, id="totals")])

    def forever(body):
        """! @brief Delete the selected items forever."""
        files = [str(f) for f in body.get("filenames") or [] if f]
        ids = ids_of({"filenames": files})
        if ids:                              # bin items (the trash view): for good
            return purge_ids(ids)
        deleted, failed = 0, 0
        for fn in files:
            try:
                if host.core.delete_file(fn, permanent=True) is None:
                    failed += 1
                else:
                    deleted += 1
            except Exception as e:
                host.logger.error(f"trash: delete forever {fn}: {e}")
                failed += 1
        host.core.audit("bulk_delete", f"deleted={deleted} errors={failed} permanent=True")
        return {"message": T("deleted_errors", n=deleted, failed=failed) if failed else T("purged", n=deleted)}

    host.add_button("gallery_bulk", "trash_forever", T("delete_forever"), run=forever, needs="selection",
                    feature="data.delete", variant="danger", title=T("delete_forever_tip"),
                    confirm=T("forever_confirm_any"), on_done="reload")