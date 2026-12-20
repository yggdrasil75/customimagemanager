"""! @file
@brief The right-panel editors behind the Music tab: Track (what the identify pipeline
found, ids, label, "leave this song alone"), Album and Artist (every track of the album /
artist retagged at once, the folder renamed, cover / picture / biography).

Every hand edit is marked in the songs' cim data ("music_identify".locked, see
music_identify.lock) so the identify pipeline never overwrites it.

Routes (tab.music; saving needs write):
  GET  /api/music/editor/track?rel_path=         ids, label, sort names, info, locks
  POST /api/music/editor/track/save              {rel_path, raw?, lock_all?, locked?, unlock?}
  GET  /api/music/editor/album?album=&artist=    the album's common fields, folder, art
  POST /api/music/editor/album/save              {album, artist, fields, description?, rename_folder?}
  POST /api/music/editor/album/cover             {album, artist, fetch | pick} or a file upload
  GET  /api/music/editor/artist?name=            the artist's fields, folder, picture, bio
  POST /api/music/editor/artist/save             {name, fields, description?, rename_folder?}
  POST /api/music/editor/artist/picture          {name, fetch | pick} or a file upload
"""
import os
import shutil

from flask import jsonify, request

from . import music_identify as mid

## @brief Album fields that are tags of every track (the audio writer's fields).
ALBUM_TAGS = ("album", "albumartist", "year", "genre")
## @brief Album fields kept as the tracks' raw tags (music_identify's tag maps).
ALBUM_RAW = ("label", "musicbrainz_albumid", "musicbrainz_releasegroupid", "tracktotal", "disctotal")
## @brief Artist fields kept as the tracks' raw tags.
ARTIST_RAW = ("artistsort", "albumartistsort", "musicbrainz_artistid", "musicbrainz_albumartistid")
## @brief Image extensions a cover / picture may be saved as.
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
## @brief Description file written for an artist / album biography.
BIO_NAME = {"artist": "artist.txt", "album": "album.txt"}

CTX = {}


def _remove_library_file(path):
    """! @brief Delete a library file; a tier link takes its tier object along (marked
    deleted with it, so tiering never relinks it)."""
    try:
        import tiering
    except Exception:
        os.remove(path)
        return
    tiering.safe_remove(path)


def _host():
    """! @brief The host register() kept."""
    return CTX["host"]


def _err(key, code=400):
    """! @brief A JSON error reply with the editor message `key`."""
    return jsonify({"success": False, "error": CTX["tr"]("editor." + key)}), code


def _clean(v):
    """! @brief A form value as stripped text ("" for None)."""
    return "" if v is None else str(v).strip()


def album_tracks(album, artist):
    """! @brief The rel paths of an album's tracks, as the Albums view groups them
    (album, else "(unknown)"; album artist, else artist, else "(unknown)")."""
    rows = _host().db().execute(
        f"SELECT rel_path FROM music WHERE {CTX['alb']}=? AND {CTX['name']}=? ORDER BY disc, track, rel_path",
        (album or "(unknown)", artist or "(unknown)")).fetchall()
    return [r["rel_path"] for r in rows]


def artist_tracks(name):
    """! @brief The rel paths of an artist's tracks, as the Artists view groups them."""
    rows = _host().db().execute(f"SELECT rel_path FROM music WHERE {CTX['name']}=? ORDER BY rel_path",
                                (name or "(unknown)",)).fetchall()
    return [r["rel_path"] for r in rows]


def _row(rel):
    """! @brief A track's music row as a dict, {} when it has none."""
    r = _host().db().execute("SELECT * FROM music WHERE rel_path=?", (rel,)).fetchone()
    return dict(r) if r else {}


def _raw(rel):
    """! @brief The raw values (ids, label, sort names) a track's tags hold."""
    ap = _host().safe_path(_host().media_dir, rel)
    amd = _host().get_service("music_metadata")
    if not ap or not os.path.exists(ap) or amd is None:
        return {}
    return mid.read_ids(os.path.splitext(ap)[1], amd.read_raw(ap))


def _first(values):
    """! @brief The common value of a list ("" when they differ, the shared one otherwise)."""
    vals = {v if not isinstance(v, list) else tuple(v) for v in values if v not in (None, "", [])}
    if len(vals) != 1:
        return ""
    v = vals.pop()
    return list(v) if isinstance(v, tuple) else v


def common_dir(rels):
    """! @brief The one folder all `rels` are in ("" when they are in several)."""
    dirs = {r.rsplit("/", 1)[0] for r in rels if "/" in r}
    return dirs.pop() if len(dirs) == 1 else ""


def _write_raw(rel, values):
    """! @brief Raw tags (music_identify's names) into a track; None deletes one."""
    ap = _host().safe_path(_host().media_dir, rel)
    ext = os.path.splitext(ap or "")[1]
    keep = {k: v for k, v in values.items() if v not in (None, "", [])}
    patch = mid.raw_id_patch(ext, keep)
    for k, v in values.items():
        if v in (None, "", []):
            gone = mid.raw_id_patch(ext, {k: "x"})
            patch.update({tag: None for tag in gone})
    if not patch:
        return {"success": True}
    return _host().core.update_file(rel, patch={"audio": patch})


def _split_ids(v):
    """! @brief An id field as text or a list (several artist ids, comma separated)."""
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    parts = [x.strip() for x in str(v or "").split(",") if x.strip()]
    return parts if len(parts) > 1 else (parts[0] if parts else "")


def move_folder(old_dir, new_dir):
    """! @brief Move every file under a section folder to another (each through the
    core's move_file, so rows, history and module tables follow; files the library does
    not know are moved as they are). @return (moved count, [errors])."""
    host = _host()
    src = host.safe_path(host.media_dir, old_dir)
    dst = host.safe_path(host.media_dir, new_dir)
    if not src or not dst or not os.path.isdir(src):
        return 0, ["folder not found"]
    if os.path.normcase(src) == os.path.normcase(dst):
        return 0, []
    moved, errors = 0, []
    for base, _dirs, files in os.walk(src, topdown=False):
        for n in sorted(files):
            ap = os.path.join(base, n)
            if not os.path.exists(ap):          # a sidecar moved with its file
                continue
            rel = os.path.relpath(ap, host.media_dir).replace(os.sep, "/")
            target = new_dir + rel[len(old_dir):]
            if os.path.exists(host.safe_path(host.media_dir, target) or ""):
                errors.append(f"{target}: exists")
                continue
            if host.media.is_library_file(n):
                ok, err = host.core.move_file(rel, target)
            else:                               # .cue / .log / .txt: not indexed, move as is
                ok, err = False, ""
                try:
                    os.makedirs(os.path.dirname(host.safe_path(host.media_dir, target)), exist_ok=True)
                    shutil.move(ap, host.safe_path(host.media_dir, target))
                    ok = True
                except OSError as e:
                    err = str(e)
            if ok:
                moved += 1
            else:
                errors.append(f"{rel}: {err}")
        try:
            os.rmdir(base)                      # empty now
        except OSError:
            pass
    return moved, errors


def _rename_dir(old_dir, new_name):
    """! @brief old_dir renamed (same parent) to a cleaned `new_name`. @return (new dir, moved, errors)."""
    name = mid.clean_segment(new_name)
    if not old_dir or not name:
        return old_dir, 0, []
    parent = old_dir.rsplit("/", 1)[0] if "/" in old_dir else ""
    new_dir = f"{parent}/{name}" if parent else name
    if new_dir == old_dir:
        return old_dir, 0, []
    moved, errors = move_folder(old_dir, new_dir)
    return new_dir, moved, errors


def save_image(folder_rel, stem, blob, ext, replace=True):
    """! @brief An image saved as <folder>/<stem><ext> (an older <stem>.* replaced), indexed.
    @return its rel path."""
    host = _host()
    folder = host.safe_path(host.media_dir, folder_rel)
    if not folder or not os.path.isdir(folder):
        raise FileNotFoundError(folder_rel)
    for e in IMAGE_EXTS + (".jxl", ".avif"):
        old = os.path.join(folder, stem + e)
        if replace and os.path.exists(old) and e != ext:
            _remove_library_file(old)
            host.core.delete_file_row(f"{folder_rel}/{stem}{e}")
    ap = os.path.join(folder, stem + ext)
    with open(ap, "wb") as fh:
        fh.write(blob)
    rel = f"{folder_rel}/{stem}{ext}"
    try:
        host.core.thumb_drop(rel)
        host.core.index_file(rel, force=True)
    except Exception as e:
        host.logger.warning(f"music editor: index {rel}: {e}")
    return rel


def _image_from_request(folder_rel, stem, caa_args):
    """! @brief The image a cover / picture request names: an upload, a fetch (Cover Art
    Archive for an album, the artist's Wikidata picture for an artist) or a file of the
    folder to pick. @return (rel saved, error key)."""
    host = _host()
    caa = host.get_service("coverart")
    up = request.files.get("file") if request.files else None
    body = request.get_json(silent=True) or request.form or {}
    blob, ext = None, ""
    if up is not None:
        blob = up.read()
        ext = caa.image_ext(blob) if caa is not None else os.path.splitext(up.filename or "")[1].lower()
    elif body.get("pick"):
        pick = str(body["pick"]).strip("/")
        ap = host.safe_path(host.media_dir, pick)
        if not ap or not os.path.isfile(ap) or not host.check_path(pick, write=False):
            return None, "not_found"
        if pick.rsplit("/", 1)[0] != folder_rel:
            return None, "not_in_folder"
        with open(ap, "rb") as fh:
            blob = fh.read()
        ext = os.path.splitext(ap)[1].lower()
    elif body.get("fetch"):
        if caa is None:
            return None, "no_coverart"
        try:
            blob, ext = caa_args(caa, body)
        except Exception as e:
            host.logger.warning(f"music editor: fetch: {e}")
            return None, "fetch_failed"
    if not blob:
        return None, "no_image"
    if ext not in IMAGE_EXTS:
        return None, "bad_image"
    return save_image(folder_rel, stem, blob, ".jpg" if ext == ".jpeg" else ext), ""


def register(host, *, tr, name_sql, album_sql, section_dirs, folder_info):
    """! @brief The editors' routes. Called by the music module.
    @param name_sql / album_sql  the SQL the Artists / Albums views group by.
    @param section_dirs  rel -> (album folder, artist folder) rel paths.
    @param folder_info   folder rel -> {"image", "description_rel", "description"}."""
    CTX.update(host=host, tr=tr, name=name_sql, alb=album_sql)

    def _can(rels):
        """! @brief The paths among `rels` the requester may write."""
        return [r for r in rels if host.check_path(r, write=True)]

    # -- track --------------------------------------------------------------------
    def track_get():
        """! @brief GET ?rel_path= -> {raw, info, locked, lock_all, lockable}."""
        rel = str(request.args.get("rel_path") or "").strip("/")
        if not rel or not host.check_path(rel, write=False) or not _row(rel):
            return _err("not_found", 404)
        locked, lock_all = mid.locked_fields(rel)
        return jsonify({"success": True, "rel_path": rel, "raw": _raw(rel), "info": mid.file_info(rel),
                        "locked": sorted(locked), "lock_all": lock_all, "lockable": list(mid.LOCKABLE)})

    def track_save():
        """! @brief POST {rel_path, raw?: {label, musicbrainz_*, ...}, lock_all?, locked?,
        unlock?: [...]}: the raw values into the file, the locks into its cim data."""
        d = request.get_json(silent=True) or {}
        rel = str(d.get("rel_path") or "").strip("/")
        if not rel or not host.check_path(rel, write=True) or not _row(rel):
            return _err("not_found", 404)
        raw = {k: _split_ids(v) for k, v in (d.get("raw") or {}).items() if k in mid.RAW_KEYS}
        if raw:
            res = _write_raw(rel, raw)
            if not res.get("success"):
                return jsonify({"success": False, "error": res.get("error") or tr("editor.save_failed")}), 500
        locks = set(d.get("locked") or ()) | ({"label"} if "label" in raw else set())
        if d.get("unlock") is not None:
            have, _all = mid.locked_fields(rel)
            mid.set_info(rel, locked=sorted((have - set(d["unlock"])) | locks) or None)
        mid.lock(rel, locks, d.get("lock_all"))
        locked, lock_all = mid.locked_fields(rel)
        return jsonify({"success": True, "message": host.core.t("common.saved", None), "locked": sorted(locked),
                        "lock_all": lock_all})

    # -- album --------------------------------------------------------------------
    def album_view(rels):
        """! @brief The Album editor's fields, cover choices and folder for the album's tracks."""
        rows = [_row(r) for r in rels]
        raws = [_raw(r) for r in rels[:50]]
        folder, _ = section_dirs(rels[0])
        info = folder_info(folder)
        same_dir = common_dir(rels)
        imgs = []
        ad = host.safe_path(host.media_dir, folder) if folder else None
        if ad and os.path.isdir(ad):
            imgs = [f"{folder}/{n}" for n in sorted(os.listdir(ad))
                    if os.path.splitext(n)[1].lower() in IMAGE_EXTS + (".jxl", ".avif")]
        return {"tracks": rels,
                "fields": {"album": _first(r.get("album") for r in rows),
                           "albumartist": _first(r.get("albumartist") or r.get("artist") for r in rows),
                           "year": _first(str(r.get("year") or "")[:4] for r in rows),
                           "genre": _first(r.get("genre") for r in rows),
                           **{k: _first(x.get(k) for x in raws) for k in ALBUM_RAW}},
                "track_count": len(rels),
                "disc_count": len({r.get("disc") for r in rows if r.get("disc")}) or 1,
                "folder": folder, "folder_is_album": bool(folder and same_dir == folder),
                "art_rel": info.get("image"), "images": imgs,
                "description": info.get("description"), "description_rel": info.get("description_rel")}

    def album_get():
        """! @brief GET ?album=&artist= -> the Album editor's view."""
        a = request.args
        rels = [r for r in album_tracks(a.get("album"), a.get("artist")) if host.check_path(r, write=False)]
        if not rels:
            return _err("not_found", 404)
        return jsonify({"success": True, **album_view(rels)})

    def album_save():
        """! @brief POST {album, artist, fields: {album, albumartist, year, genre, label,
        musicbrainz_albumid, ...}, description?, rename_folder?}: every track of the
        album retagged (and the fields locked on each), the folder renamed after the
        new album name when asked."""
        d = request.get_json(silent=True) or {}
        rels = _can(album_tracks(d.get("album"), d.get("artist")))
        if not rels:
            return _err("not_found", 404)
        f = d.get("fields") or {}
        tags = {k: _clean(f[k]) for k in ALBUM_TAGS if k in f}
        if "year" in tags:
            tags["year"] = tags["year"][:4]
        raw = {k: _split_ids(f[k]) for k in ALBUM_RAW if k in f}
        errors, written = [], 0
        for rel in rels if "fields" in d else ():      # the description alone touches no track
            cur = _row(rel)
            patch = {k: v for k, v in tags.items() if str(cur.get(k) or "") != v}
            if patch:
                res = host.core.update_file(rel, set=patch)
                if not res.get("success"):
                    errors.append(f"{rel}: {res.get('error')}")
                    continue
            if raw:
                res = _write_raw(rel, raw)
                if not res.get("success"):
                    errors.append(f"{rel}: {res.get('error')}")
            mid.lock(rel, list(tags) + (["label"] if "label" in raw else []))
            written += 1
        folder, _ = section_dirs(rels[0])
        if d.get("description") is not None and folder:
            _write_bio(folder, "album", d["description"])
        moved = 0
        if d.get("rename_folder") and folder and common_dir(rels) == folder and tags.get("album"):
            folder, moved, errs = _rename_dir(folder, tags["album"])
            errors += errs
            if moved:
                for rel in rels:
                    mid.lock(folder + rel[rel.rfind("/"):], ["filename"])
        new_album = tags.get("album") or d.get("album")
        new_artist = tags.get("albumartist") or d.get("artist")
        return jsonify({"success": not errors or written > 0, "written": written, "moved": moved,
                        "errors": errors[:20], "album": new_album, "artist": new_artist,
                        "message": tr("editor.album_saved", n=written)})

    def _write_bio(folder_rel, kind, text):
        """! @brief The folder's description: the plain-text one it has, else <kind>.txt."""
        info = folder_info(folder_rel)
        rel = info.get("description_rel")
        if not rel or os.path.splitext(rel)[1].lower() not in (".txt", ".md", ".nfo"):
            rel = f"{folder_rel}/{BIO_NAME[kind]}"
        ap = host.safe_path(host.media_dir, rel)
        if not ap:
            return
        with open(ap, "w", encoding="utf-8") as fh:
            fh.write(str(text or "").rstrip() + "\n")

    def album_cover():
        """! @brief The album's cover.<ext>: uploaded, picked from the folder or fetched
        from the Cover Art Archive by the album's MusicBrainz id."""
        d = request.get_json(silent=True) or request.form or {}
        rels = _can(album_tracks(d.get("album"), d.get("artist")))
        if not rels:
            return _err("not_found", 404)
        folder, _ = section_dirs(rels[0])
        if not folder:
            return _err("no_folder")
        raws = [_raw(r) for r in rels[:20]]

        def fetch(caa, body):
            """! @brief Fetch the image for this editor from its MusicBrainz id (Cover Art Archive / Wikidata)."""
            mbid = _clean(body.get("mbid")) or _first(x.get("musicbrainz_albumid") for x in raws)
            rg = _first(x.get("musicbrainz_releasegroupid") for x in raws)
            if not mbid and not rg:
                raise RuntimeError("no MusicBrainz release id")
            return caa.front(mbid, rg)
        saved, err = _image_from_request(folder, "cover", fetch)
        if err:
            return _err(err)
        for rel in rels:
            mid.lock(rel, ["cover"])
        return jsonify({"success": True, "art_rel": saved, "message": tr("editor.cover_saved")})

    # -- artist -------------------------------------------------------------------
    def artist_view(name, rels):
        """! @brief The Artist editor's fields, picture choices and folder for the artist's tracks."""
        rows = [_row(r) for r in rels]
        raws = [_raw(r) for r in rels[:50]]
        _, folder = section_dirs(rels[0])
        dirs = {section_dirs(r)[1] for r in rels}
        info = folder_info(folder)
        imgs = []
        ad = host.safe_path(host.media_dir, folder) if folder else None
        if ad and os.path.isdir(ad):
            imgs = [f"{folder}/{n}" for n in sorted(os.listdir(ad))
                    if os.path.splitext(n)[1].lower() in IMAGE_EXTS + (".jxl", ".avif")]
        sort = _first(x.get("albumartistsort") or x.get("artistsort") for x in raws)
        mbid = _first(x.get("musicbrainz_albumartistid") or x.get("musicbrainz_artistid") for x in raws)
        return {"tracks": rels, "albums": len({r.get("album") for r in rows}),
                "fields": {"name": name, "sort_name": sort, "musicbrainz_artistid": mbid},
                "folder": folder, "folder_is_artist": bool(folder and dirs == {folder}),
                "picture_rel": info.get("image"), "images": imgs,
                "description": info.get("description") or "", "description_rel": info.get("description_rel")}

    def artist_get():
        """! @brief GET ?name= -> the Artist editor's view."""
        name = request.args.get("name") or ""
        rels = [r for r in artist_tracks(name) if host.check_path(r, write=False)]
        if not rels:
            return _err("not_found", 404)
        return jsonify({"success": True, **artist_view(name, rels)})

    def artist_save():
        """! @brief POST {name, fields: {name, sort_name, musicbrainz_artistid},
        description?, rename_folder?}: the artist renamed on every track (as album
        artist, and as artist where it was the artist), the sort name and id into the
        tags, the biography into the artist folder, the folder renamed when asked."""
        d = request.get_json(silent=True) or {}
        old = d.get("name") or ""
        rels = _can(artist_tracks(old))
        if not rels:
            return _err("not_found", 404)
        f = d.get("fields") or {}
        new = _clean(f.get("name")) or old
        sort = f.get("sort_name")
        mbid = f.get("musicbrainz_artistid")
        errors, written = [], 0
        for rel in rels if "fields" in d else ():      # the description alone touches no track
            cur = _row(rel)
            patch = {}
            if new != old:
                if (cur.get("albumartist") or "") == old:
                    patch["albumartist"] = new
                if (cur.get("artist") or "") == old:
                    patch["artist"] = new
            if patch:
                res = host.core.update_file(rel, set=patch)
                if not res.get("success"):
                    errors.append(f"{rel}: {res.get('error')}")
                    continue
            raw = {}
            if sort is not None:
                raw["albumartistsort" if cur.get("albumartist") else "artistsort"] = _clean(sort)
            if mbid is not None:
                raw["musicbrainz_albumartistid" if cur.get("albumartist") else "musicbrainz_artistid"] = \
                    _split_ids(mbid)
            if raw:
                res = _write_raw(rel, raw)
                if not res.get("success"):
                    errors.append(f"{rel}: {res.get('error')}")
            mid.lock(rel, list(patch) or (["albumartist"] if cur.get("albumartist") else ["artist"]))
            written += 1
        _, folder = section_dirs(rels[0])
        if d.get("description") is not None and folder:
            _write_bio(folder, "artist", d["description"])
            for rel in rels:
                mid.lock(rel, ["artist_bio"])
        moved = 0
        dirs = {section_dirs(r)[1] for r in rels}
        if d.get("rename_folder") and folder and dirs == {folder} and new != old:
            _new_folder, moved, errs = _rename_dir(folder, new)
            errors += errs
        return jsonify({"success": not errors or written > 0, "written": written, "moved": moved,
                        "errors": errors[:20], "name": new, "message": tr("editor.artist_saved", n=written)})

    def artist_picture():
        """! @brief The artist's picture (artist.<ext> in the artist folder): uploaded, picked
        from the folder or fetched from Wikidata through the artist's MusicBrainz id."""
        d = request.get_json(silent=True) or request.form or {}
        rels = _can(artist_tracks(d.get("name")))
        if not rels:
            return _err("not_found", 404)
        _, folder = section_dirs(rels[0])
        if not folder:
            return _err("no_folder")
        raws = [_raw(r) for r in rels[:20]]

        def fetch(caa, body):
            """! @brief Fetch the image for this editor from its MusicBrainz id (Cover Art Archive / Wikidata)."""
            mbd = host.get_service("musicbrainz_detail")
            mbid = _clean(body.get("mbid")) or _first(
                x.get("musicbrainz_albumartistid") or x.get("musicbrainz_artistid") for x in raws)
            if isinstance(mbid, list):
                mbid = mbid[0]
            if mbd is None or not mbid:
                raise RuntimeError("no MusicBrainz artist id")
            url = (mbd.artist(mbid, wiki=True) or {}).get("image_url")
            blob = caa.fetch(url) if url else None
            return blob, caa.image_ext(blob or b"")
        saved, err = _image_from_request(folder, "artist", fetch)
        if err:
            return _err(err)
        for rel in rels:
            mid.lock(rel, ["artist_picture"])
        return jsonify({"success": True, "picture_rel": saved, "message": tr("editor.picture_saved")})

    R, W = "read", "write"
    for rule, fn, methods, level in (
            ("/api/music/editor/track", track_get, ["GET"], R),
            ("/api/music/editor/track/save", track_save, ["POST"], W),
            ("/api/music/editor/album", album_get, ["GET"], R),
            ("/api/music/editor/album/save", album_save, ["POST"], W),
            ("/api/music/editor/album/cover", album_cover, ["POST"], W),
            ("/api/music/editor/artist", artist_get, ["GET"], R),
            ("/api/music/editor/artist/save", artist_save, ["POST"], W),
            ("/api/music/editor/artist/picture", artist_picture, ["POST"], W)):
        host.add_route(rule, fn, methods=methods, feature="tab.music", level=level)