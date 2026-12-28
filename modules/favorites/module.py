"""! @file
@brief Favorites module - a per-user favorite flag on files, Immich-style.

Every signed-in user keeps their own set of favorites (with auth off, or for an
anonymous viewer, the username is '' and everyone shares one set; '' counts as
an admin). The flag lives in a module-owned `favorites` table keyed by
(username, rel_path), written through host.update_file like every per-file row;
the table is the index the gallery queries.

Where the data lives: an admin's favorite is also written into the file, as the
sorted list of admin usernames who favorited it under the module's key in the
file's cim data (`core.set_file_data(rel, "favorites", [...])`); that file copy
is the source of truth for admins, so a deleted / rebuilt DB gets admins'
favorites back on a sync pull (`library.sync` direction "pull" rebuilds the
admin rows from the files, "push" writes admin rows the file is missing). A
non-admin's favorite stays in the DB only (the backup module's DB copies keep
it), which is why the table is "state". Optionally an admin favorite is also
mirrored into the file as a tag through the tagging feature while that module is on
(setting `favorites_tag`, default "favorite", the tag the Immich / Google Photos
importers write for imported favorites): an
admin favorite adds the tag, removing the last admin favorite of a file removes
it. The startup table check seeds rows from the files' data when the table is
empty, then (legacy) seeds rows for files that carry the tag but have no row.
Gallery and list rows are enriched with
`favorite: true|false` for the current user, the search token `fav:` filters
on it (`fav:yes` / `fav:me` mine, `fav:any` anyone's, `fav:no` not mine), the
sort key `sort:favorited` orders by when a file was favorited, and the front
end adds a heart badge on tiles, a toggle in the viewer (also the `f` key),
Favorite / Unfavorite buttons in the bulk bar and a Favorites gallery view.

Routes (feature "favorites")
  POST /api/favorites/set   {filenames: [...], favorite: true|false}
  GET  /api/favorites/list  ?q=&folder=&album=&offset=&limit=
                            -> {files: [gallery entry + {added}], total}
  GET  /api/favorites/count -> {count}
"""

import os
import time

from flask import g, jsonify, request

from modules import ui_kit as ui

MANIFEST = {
    "id":          "favorites",
    "name":        "Favorites",
    "version":     "1.1.1",
    "description": "Per-user favorites: hearts on tiles and in the viewer, bulk favorite, a "
                   "Favorites view and the fav: search token.",
    "core":        False,
    "requires":    [],
    "pip":         [],
    "assets":      [],
}

_DDL = """
CREATE TABLE IF NOT EXISTS favorites (
    username  TEXT NOT NULL,
    rel_path  TEXT NOT NULL,
    added     REAL,
    PRIMARY KEY (username, rel_path)
);
CREATE INDEX IF NOT EXISTS idx_favorites_file ON favorites(rel_path);
"""

FEATURE = "favorites"
DATA_KEY = "favorites"
MAX_LIMIT = 5000
_MEDIA = "COALESCE(files.media_kind,'image') IN ('image','video')"


def _sql_literal(s):
    """! @brief A string as a SQL literal (quotes doubled), for a parameterless ORDER BY."""
    return "'" + str(s or "").replace("'", "''") + "'"


def register(host):
    """! @brief Wire the favorites table, routes, enricher, search token, sort key and UI."""
    files_where = host.core.files_where

    def tr(key, **params):
        """! @brief This module's text `key` ("favorites.<key>" in locales/) in the request's language."""
        return host.core.t("favorites." + key, None, **params)

    host.register_feature(FEATURE, "Favorites", section="library",
                          section_label="Library maintenance", default="write")

    # -- settings ---------------------------------------------------------------
    host.add_config_key("favorites_tag", default="favorite",
                        validate=lambda v: str(v or "").strip().lstrip("?"))
    host.add_settings_field(key="favorites_tag", label="Mirror favorites as tag", kind="text",
                            pane="module",
                            help="Survives a database rebuild. Empty = off.")

    def _tag():
        """! @brief The mirror tag, or '' when the mirror is off."""
        return str(host.config.get("favorites_tag") or "").strip()

    # -- users ------------------------------------------------------------------
    def _user():
        """! @brief The current user's name; '' outside a request, with auth off (the core's
        stand-in 'anonymous' admin) or for an anonymous viewer: one shared set."""
        try:
            u = getattr(g, "user", None) or {}
            if u.get("source") == "disabled" or not u.get("id"):
                return ""
            return host.current_user() or ""
        except Exception:
            return ""

    # -- the file copy (admins) -------------------------------------------------
    def _file_list(rel):
        """! @brief The admin usernames the file lists as favoriting it."""
        v = host.core.file_data(rel, DATA_KEY)
        return sorted({str(x) for x in v if isinstance(x, str)}) if isinstance(v, list) else []

    def _write_list(rel, names):
        """! @brief Store the admin list in the file (None removes the key when empty)."""
        names = sorted(set(names))
        host.core.set_file_data(rel, DATA_KEY, names or None)

    def _pull(rel_paths=None):
        """! @brief Rebuild admin rows from the files: upsert every listed username and
        drop admin rows the file no longer lists; non-admin rows are never touched.
        @param rel_paths  files to pull; None = every indexed file.
        @return the number of rows added or removed.
        """
        db = host.db()
        if rel_paths is None:
            # books and songs have no files row, and a .txt book is known to its shelf only
            rel_paths = set(host.core.enumerate_library()) | {
                e["filename"] for e in host.core.provider_entries() if e.get("filename")}
        changed, now = 0, time.time()
        for rel in rel_paths:
            listed = set(_file_list(rel))
            have = {r["username"] for r in db.execute(
                "SELECT username FROM favorites WHERE rel_path=?", (rel,)).fetchall()}
            for name in sorted(listed - have):
                host.update_file(rel, table="favorites", key={"username": name},
                                 set={"added": now}, dont_write=True, commit=False)
                changed += 1
            for name in sorted(have - listed):
                if host.is_admin(name):
                    host.update_file(rel, table="favorites", key={"username": name},
                                     remove=True, dont_write=True, commit=False)
                    changed += 1
            db.commit()
        return changed

    def _push():
        """! @brief Make every file list the admins whose DB rows favorite it.
        @return the number of files written.
        """
        want = {}
        for r in host.db().execute("SELECT username, rel_path FROM favorites").fetchall():
            if host.is_admin(r["username"]):
                want.setdefault(r["rel_path"], set()).add(r["username"])
        written = 0
        for rel, names in want.items():
            cur = set(_file_list(rel))
            if not names <= cur:
                _write_list(rel, cur | names)
                written += 1
        return written

    def _on_sync(direction=None, rel_paths=None, **_kw):
        """! @brief library.sync: pull rebuilds admin rows from the files, push writes
        admin rows into the files."""
        if direction == "pull":
            n = _pull(rel_paths)
            if n:
                host.logger.info(f"favorites: sync pull changed {n} row(s)")
        elif direction == "push":
            n = _push()
            if n:
                host.logger.info(f"favorites: sync push wrote {n} file(s)")

    host.on("library.sync", _on_sync)

    # -- table + startup check --------------------------------------------------
    def _check(db):
        """! @brief Seed admin rows from the files' data when the table is empty, then
        (legacy) rows (username '') for files carrying the mirror tag but no row,
        and drop rows whose file is gone."""
        if db.execute("SELECT 1 FROM favorites LIMIT 1").fetchone() is None:
            n = _pull(None)
            if n:
                host.logger.info(f"favorites: seeded {n} favorites from file data")
        tag, tg = _tag(), host.get_service("tagging")
        if tag and tg is not None:
            sub, params = tg.files_with(tag, confirmed=True)
            try:
                rows = db.execute(
                    f"SELECT rel_path FROM files WHERE rel_path IN ({sub}) "
                    "AND rel_path NOT IN (SELECT rel_path FROM favorites)", list(params)).fetchall()
            except Exception as e:      # the tag mirror is not built yet
                host.logger.warning(f"favorites: could not look up tag '{tag}': {e}")
                rows = []
            now = time.time()
            for r in rows:
                host.update_file(r["rel_path"], table="favorites", key={"username": ""},
                                 set={"added": now}, dont_write=True, commit=False)
            if rows:
                host.logger.info(f"favorites: seeded {len(rows)} favorites from tag '{tag}'")
        for r in db.execute("SELECT DISTINCT rel_path FROM favorites WHERE rel_path NOT IN "
                            "(SELECT rel_path FROM files)").fetchall():
            fp = host.safe_path(host.media_dir, r["rel_path"])
            # a book or a song has no files row, so the disk decides; its folder gone too may
            # be a drive that is not mounted yet
            if not fp or (os.path.isdir(os.path.dirname(fp)) and not os.path.exists(fp)):
                host.update_file(r["rel_path"], table="favorites", where=("1=1", ()), remove=True,
                                 dont_write=True, commit=False)
        db.commit()

    # "state": non-admin rows exist only in the DB; admin rows are mirrored in the files.
    host.add_table(_DDL, kind="state", check=_check)

    # -- writes -----------------------------------------------------------------
    def _set(rel, user, favorite):
        """! @brief Flag or unflag one file for one user. An admin's change is also
        written into the file (the admin list, and the tag mirror); a non-admin's
        stays in the DB."""
        if favorite:
            host.update_file(rel, table="favorites", key={"username": user},
                             set={"added": time.time()}, dont_write=True)
        else:
            host.update_file(rel, table="favorites", key={"username": user},
                             remove=True, dont_write=True)
        if user != "" and not host.is_admin():  # '' (auth off / anonymous) is the admin set
            return
        cur = set(_file_list(rel))
        new = (cur | {user}) if favorite else (cur - {user})
        if new != cur:
            _write_list(rel, new)
        _mirror_tag(rel, favorite, bool(new))

    def _mirror_tag(rel, favorite, any_left):
        """! @brief Keep the mirror tag in step through the tagging feature (as the
        requester): added on a favorite, removed with the last admin favorite. Skipped
        while the mirror or tagging is off, or the requester may not edit tags."""
        tag, api = _tag(), host.feature_api("tagging")
        if not tag or api is None or (not favorite and any_left):
            return
        try:
            res = api.add(rel, [tag]) if favorite else api.remove(rel, [tag])
        except PermissionError as e:
            host.logger.debug(f"favorites: mirror tag on {rel} skipped: {e}")
            return
        if not res.get("success"):
            host.logger.warning(f"favorites: mirror tag on {rel}: {res.get('error')}")

    # -- routes -----------------------------------------------------------------
    def api_set():
        """! @brief POST {filenames, favorite}: set or clear the flag for the current user."""
        body = request.json or {}
        return jsonify(_set_many(body, bool(body.get("favorite", True))))

    def _is_media(fn):
        """! @brief Whether the library holds files of this type, a module's kinds included
        (a book may be a .txt or a .pdf, which the index leaves to its module)."""
        return host.media.is_library_file(fn) or \
            os.path.splitext(fn)[1].lower() in host.media.registered_exts()

    def _set_many(body, favorite):
        """! @brief Set or clear the flag on body's filenames. @return the reply."""
        names = body.get("filenames") or []
        if isinstance(names, str):
            names = [names]
        user = _user()
        done = []
        for fn in names:
            fn = str(fn or "").replace("\\", "/").strip("/")
            # any library file: books and songs live in their modules' tables, not in files
            fp = host.safe_path(host.media_dir, fn) if fn else None
            if not fp or not os.path.isfile(fp) or not _is_media(fn) \
                    or any(p.startswith(".") for p in fn.split("/")) or not host.check_path(fn):
                continue
            _set(fn, user, favorite)
            done.append(fn)
        n = len(done)
        msg = tr("ui.{}.{}".format("favorited" if favorite else "unfavorited", "one" if n == 1 else "other"), n=n)
        return {"success": True, "favorite": favorite, "files": done, "count": n, "message": msg}

    def _int(args, name, default, lo, hi):
        """! @brief A clamped integer argument."""
        try:
            v = int(args.get(name, default))
        except (TypeError, ValueError):
            v = default
        return max(lo, min(hi, v))

    def _elsewhere(rels, q, text, folder, structured):
        """! @brief The favorites among `rels` the plain gallery leaves out: books, songs and
        the like, as their module draws them, and (without a search) the pictures and videos
        of library sections (a movie). Archived files and such stay out, as in the grid.
        @return {rel: gallery entry}."""
        filters = [t for t in structured if t[0] != "sort"]
        out = {e["filename"]: e for e in host.core.provider_entries(text, folder, filters)
               if e.get("filename") in rels}
        if q:
            return out
        for rel in rels - set(out):
            row = host.core.get_file_row(rel)
            if row is None or not host.core.library_section(rel)[0] or not host.check_path(rel) \
                    or not (rel + "/").startswith(folder.strip("/") + "/" if folder.strip("/") else ""):
                continue
            if (row["media_kind"] or "image") in ("image", "video"):
                out[rel] = {"filename": rel, "width": row["width"], "height": row["height"],
                            "kind": row["media_kind"] or "image"}
        return out

    def api_list():
        """! @brief GET: the current user's favorites (_list) for the request's arguments."""
        return _list(request.args)

    def _list(args):
        """! @brief The current user's favorites within the gallery's q / folder / album
        (args, with offset and limit)."""
        q = (args.get("q") or "").strip()
        if q.lower().startswith("sem:") or q.startswith("~"):
            return jsonify({"success": False,
                            "error": tr("msg.no_semantic")}), 400
        folder, album = (args.get("folder") or "").strip(), (args.get("album") or "").strip()
        where_sql, params, text, structured = files_where(q, folder, album)
        params = list(params)
        mine = "files.rel_path IN (SELECT rel_path FROM favorites WHERE username=?)"
        where_sql = (where_sql + " AND " if where_sql else " WHERE ") + _MEDIA + " AND " + mine
        params.append(_user())
        offset = _int(args, "offset", 0, 0, 10 ** 9)
        limit = _int(args, "limit", 500, 1, MAX_LIMIT)
        db = host.db()
        added = {r["rel_path"]: r["added"] or 0 for r in db.execute(
            "SELECT rel_path, added FROM favorites WHERE username=?", (_user(),))}
        found = {r["rel_path"]: {"filename": r["rel_path"], "width": r["width"], "height": r["height"],
                                 "kind": r["kind"]} for r in db.execute(
            f"SELECT files.rel_path, files.width, files.height, COALESCE(files.media_kind,'image') AS kind "
            f"FROM files{where_sql}", params)}
        if not album and set(added) - set(found):
            found.update(_elsewhere(set(added) - set(found), q, text, folder, structured))
        order = sorted(found, key=lambda rel: (-added[rel], rel))
        files = [dict(found[rel], added=added[rel]) for rel in order[offset:offset + limit]]
        return jsonify({"success": True, "files": files, "total": len(order),
                        "offset": offset, "limit": limit})

    def api_count():
        """! @brief GET: how many files the current user has favorited."""
        n = host.db().execute("SELECT COUNT(*) FROM favorites WHERE username=?",
                              (_user(),)).fetchone()[0]
        return jsonify({"success": True, "count": n})

    host.add_route("/api/favorites/set", api_set, methods=["POST"], feature=FEATURE, level="write")
    host.add_route("/api/favorites/list", api_list, feature=FEATURE)
    host.add_route("/api/favorites/count", api_count, feature=FEATURE)

    # -- enricher ---------------------------------------------------------------
    def _enrich(db, rel_paths):
        """! @brief Gallery rows get favorite: true|false for the current user."""
        user = _user()
        out = {}
        for i in range(0, len(rel_paths), 400):
            chunk = rel_paths[i:i + 400]
            have = {r["rel_path"] for r in db.execute(
                "SELECT rel_path FROM favorites WHERE username=? AND rel_path IN (%s)"
                % ",".join("?" * len(chunk)), [user] + chunk).fetchall()}
            for rel in chunk:
                out[rel] = {"favorite": rel in have}
        return out

    host.register_file_enricher(_enrich)

    # -- search token + sort key ------------------------------------------------
    def _search(token, value):
        """! @brief fav:yes|me -> mine, fav:any -> anyone's, fav:no -> not mine."""
        v = (value or "").strip().lower()
        if v in ("yes", "me", "true", "1", "y", ""):
            return "files.rel_path IN (SELECT rel_path FROM favorites WHERE username=?)", [_user()]
        if v == "any":
            return "files.rel_path IN (SELECT rel_path FROM favorites)", []
        if v in ("no", "false", "0", "n"):
            return "files.rel_path NOT IN (SELECT rel_path FROM favorites WHERE username=?)", [_user()]
        return "", []

    host.register_search_type("fav:", _search,
                              help="fav:yes (or fav:me) - my favorites; fav:any - anyone's; fav:no - not mine")

    def _sort_expr():
        """! @brief ORDER BY expression: when the current user favorited the file (NULL if never)."""
        return ("(SELECT added FROM favorites WHERE favorites.rel_path=files.rel_path "
                f"AND favorites.username={_sql_literal(_user())})")

    host.register_sort_key("favorited", _sort_expr,
                           help="favorited = when you favorited the file")

    # -- events -----------------------------------------------------------------
    def _on_deleted(rel_path):
        """! @brief file.deleted: drop every user's row for the file."""
        host.update_file(table="favorites", where=("rel_path=?", (rel_path,)),
                         remove=True, dont_write=True)

    def _on_renamed(old_rel, new_rel):
        """! @brief file.renamed: repoint the rows."""
        host.update_file(table="favorites", where=("rel_path=?", (new_rel,)),
                         remove=True, dont_write=True, commit=False)
        host.update_file(table="favorites", where=("rel_path=?", (old_rel,)),
                         set={"rel_path": new_rel}, dont_write=True)

    host.on("file.deleted", _on_deleted)
    host.on("file.renamed", _on_renamed)

    _declare_ui(host, tr, _list, _user, _set_many)
    host.logger.info("favorites module: table, routes, fav: token, sort:favorited registered")


def _declare_ui(host, tr, list_route, user, set_many=None):
    """! @brief Favorites' UI, declared (no script, no CSS): a heart strip by the viewer's
    toggles (key f), a heart badge on favorite tiles, Favorite / Unfavorite for the
    selection, and "Favorites" in the gallery header listing them in the gallery."""
    def T(key, **p):
        """! @brief A translated UI string."""
        return tr("ui." + key, **p)

    host.add_tile_badge("favorite", "\u2665", title=T("favorites"), tone="danger", feature=FEATURE)

    def heart():
        """! @brief The open file's favorite button state."""
        rel = str(request.args.get("filename") or "")
        if not rel:
            return {"hidden": True}
        on = host.db().execute("SELECT 1 FROM favorites WHERE rel_path=? AND username=?",
                               (rel, user())).fetchone() is not None
        return {"actions": [ui.row_action("\u2665" if on else "\u2661", url="/api/favorites/set",
                                          body={"filenames": [rel], "favorite": not on}, key="f",
                                          variant="danger" if on else "secondary",
                                          title=T("remove_tip" if on else "add_tip").replace(" (f)", ""))]}

    host.add_panel("favorite_heart", T("favorites"), place="area:editor_actions", feature=FEATURE,
                   blocks=[ui.status(heart, id="heart")])

    def listing(args):
        """! @brief The favorites view's gallery listing."""
        r = list_route(args)
        d = (r[0] if isinstance(r, tuple) else r).get_json() or {}
        if d.get("success") is False:
            return r
        return {"files": [dict(f, favorite=True) for f in d.get("files") or []],
                "total": d.get("total", 0)}

    host.add_gallery_view("favorites", T("favorites"), listing, feature=FEATURE, title=T("view_tip"))

    def bar():
        # the favorites in the grid's scope (the strip gets the listing's q / folder / album)
        """! @brief The favorites view's strip: how many favorites are in scope."""
        r = list_route(dict(request.args, offset=0, limit=1))
        n = ((r[0] if isinstance(r, tuple) else r).get_json() or {}).get("total", 0)
        return {"lines": ["\u2665 " + T("favorites"), T("files.{}".format("one" if n == 1 else "other"), n=n)]}

    # over the grid while the favorites view shows, as the view's own bar was
    host.add_panel("favorites_bar", T("favorites"), place="view:favorites", feature=FEATURE,
                   blocks=[ui.status(bar, id="count")])
    host.add_button("gallery_bulk", "favorite_bulk", T("favorite"), run=lambda b: set_many(b, True),
                    needs="selection", feature=FEATURE, title=T("favorite_tip"), on_done="reload", variant="danger")
    host.add_button("gallery_bulk", "unfavorite_bulk", T("unfavorite"), run=lambda b: set_many(b, False),
                    needs="selection", feature=FEATURE, title=T("unfavorite_tip"), on_done="reload")
