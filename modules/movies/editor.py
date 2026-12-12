"""! @file
@brief The Movie editor: correct a movie by hand when identify got it wrong, or describe
one no source knows (a home video, a fan edit), and the metasrc movie kind.

Routes (feature tab.movies; reads at read, the rest at write):
  GET  /api/movies/editor          ?rel_path= | filename=  -> {movie, files, view}
  POST /api/movies/editor/save     {rel_path, fields, rename?, lock?}: the .nfo written
                                   from the fields (build_nfo), the row read again and,
                                   with rename, the movie filed as Title (Year)
  POST /api/movies/editor/art      {rel_path, kind: poster | fanart, url? | from_rel?} or a
                                   multipart upload (file, rel_path, kind)
  POST /api/movies/editor/search   {rel_path, q?, id?} -> scored candidates to pick from
  POST /api/movies/editor/apply    {rel_path, source, id, fields, rename?}: the pipeline with
                                   that candidate as its match
  POST /api/movies/editor/identify {rel_path}: the pipeline again, a locked movie too

The web page draws the pane itself (templates/movie_editor.html, static/movie_editor.js:
the cast rows, the art pickers); the desktop app draws the declared "movie_editor" panel
(the same routes, the cast and ids as lines of text).
"""
import os
import shutil
import tempfile

from flask import request, jsonify

from modules import ui_kit as ui

from . import identify, identify_pipeline as ip

## @brief The fields that hold lists of names (a comma-separated text is split).
_LISTS = ("genres", "studios", "directors", "writers", "countries")
## @brief Image types the editor accepts for a poster / fanart.
_IMG_EXTS = (".jpg", ".jpeg", ".png", ".webp")

# set by register()
CTX = {}


# -- field cleaning -----------------------------------------------------------------------
def _split(v):
    """! @brief A list field from a list or a comma-separated text."""
    if isinstance(v, str):
        v = v.split(",")
    return [str(x).strip() for x in (v or []) if str(x or "").strip()]


def parse_actors(v):
    """! @brief The cast from rows [{name, role, thumb}] or lines "Name | Role | thumb URL".
    @return [{name, role, order, thumb}] in the given order (rows without a name dropped)."""
    rows = []
    if isinstance(v, str):
        for line in v.splitlines():
            parts = [p.strip() for p in line.split("|")]
            if parts and parts[0]:
                rows.append({"name": parts[0], "role": parts[1] if len(parts) > 1 else "",
                             "thumb": parts[2] if len(parts) > 2 else ""})
    else:
        for a in v or []:
            if isinstance(a, str):
                a = {"name": a}
            if isinstance(a, dict) and str(a.get("name") or "").strip():
                rows.append({"name": str(a["name"]).strip(), "role": str(a.get("role") or "").strip(),
                             "thumb": str(a.get("thumb") or "").strip()})
    for i, a in enumerate(rows):
        a["order"] = i
    return rows


def parse_ids(v):
    """! @brief Ids from a dict or lines "imdb: tt0113277" (keys lower-cased, blanks dropped)."""
    if isinstance(v, str):
        out = {}
        for line in v.splitlines():
            k, sep, val = line.partition(":")
            if sep and k.strip() and val.strip():
                out[k.strip().lower()] = val.strip()
        return out
    return {str(k).strip().lower(): str(x).strip() for k, x in (v or {}).items()
            if str(k or "").strip() and str(x or "").strip()}


def _num(v, kind):
    """! @brief A form value as `kind` (int / float), None when blank or not a number."""
    try:
        return kind(str(v).strip()) if str(v or "").strip() else None
    except ValueError:
        return None


def clean_fields(raw):
    """! @brief The editor's form (JSON or the desktop panel's flat text values) as movie
    fields for build_nfo. Unknown keys are dropped."""
    raw = dict(raw or {})
    out = {}
    for k in ("title", "originaltitle", "sorttitle", "plot", "tagline", "mpaa", "premiered", "edition"):
        out[k] = str(raw.get(k) or "").strip()
    year = _num(raw.get("year"), int)
    out["year"] = year if year and 1800 <= year <= 2200 else None
    out["runtime"] = _num(raw.get("runtime"), int)
    rating = _num(raw.get("rating"), float)
    out["rating"] = rating if rating is not None and 0 <= rating <= 10 else None
    for k in _LISTS:
        out[k] = _split(raw.get(k))
    out["actors"] = parse_actors(raw.get("actors"))
    out["ids"] = parse_ids(raw.get("ids"))
    out["lockdata"] = str(raw.get("lockdata", raw.get("lock", ""))).strip().lower() in ("1", "true", "yes", "on")
    return out


def actors_text(actors):
    """! @brief The cast as the desktop panel's lines ("Name | Role | thumb")."""
    return "\n".join(" | ".join(x for x in (a.get("name"), a.get("role"), a.get("thumb")) if x is not None)
                     .rstrip(" |") for a in actors or [])


def ids_text(ids):
    """! @brief Ids as the desktop panel's lines ("imdb: tt...")."""
    return "\n".join(f"{k}: {v}" for k, v in (ids or {}).items())


# -- items -------------------------------------------------------------------------------------
def _item(rel):
    """! @brief A loaded identify item for one movie file (a locked one too), or None."""
    it = ip.load_item({"rel": rel, "force": True})
    return None if it.get("_stop") else it


def kind_current(rel):
    """! @brief metasrc: the movie's current fields."""
    it = _item(rel)
    return ip.current_fields(it) if it else {}


def kind_query(rel, q, base):
    """! @brief metasrc: the query of a movie file (title, year, ids from its evidence)."""
    it = _item(rel) if rel else None
    if not it:
        return {}
    first = (it["hints"] or [{}])[0]
    ids = it.get("ids") or {}
    return {"title": first.get("title") or "", "year": first.get("year"), "ids": ids,
            "imdb": ids.get("imdb") or "", "tmdb": ids.get("tmdb") or "",
            "q": (q or "").strip() or first.get("title") or ""}


def kind_write(rel, fields):
    """! @brief metasrc apply: the looked-up fields into the movie's .nfo, missing art
    downloaded, the row read again (no rename: that is the pipeline's or the editor's)."""
    it = _item(rel)
    if not it:
        return False, "not a movie of the Movies section"
    full = ip.merged(it, fields)
    full["lockdata"] = bool((it.get("nfo") or {}).get("lockdata"))
    try:
        ip.write_nfo(it, full)
        ip.fetch_art(it, full)
    except OSError as e:
        return False, str(e)
    ip.hand_tags(it["rel"], fields)
    ip.reindex(it)
    return True, ""


def read_movie(rel):
    """! @brief What the editor shows for a movie file, or None."""
    it = _item(rel)
    if not it:
        return None
    host = CTX["host"]
    cur = ip.current_fields(it)
    cur["lockdata"] = bool((it.get("nfo") or {}).get("lockdata"))
    folder = it["folder_rel"] if it["info"]["folder"] else os.path.dirname(it["rel"])
    images = [f"{folder}/{n}".strip("/") for n in it["names"]
              if os.path.splitext(n)[1].lower() in CTX["image_exts"]()]
    sc = it["sidecars"]
    art = {k: (f"{it['folder_rel']}/{sc[k]}".strip("/") if sc.get(k) else None) for k in ("poster", "fanart")}
    return {"rel_path": it["rel"], "movie": cur, "nfo_rel": it.get("nfo_rel"), "images": images,
            "poster_rel": art["poster"], "fanart_rel": art["fanart"],
            "plex_name": identify.plex_name(cur.get("title"), cur.get("year"), cur.get("edition")),
            "can_write": host.check_path(it["rel"], write=True)}


def save(rel, raw, rename=False):
    """! @brief Write the editor's fields: the .nfo, then (rename) the Plex name, then the row.
    @return (reply dict, http status)."""
    it = _item(rel)
    if not it:
        return {"success": False, "error": CTX["tr"]("editor.not_a_movie")}, 404
    f = clean_fields(raw)
    if not f["title"]:
        return {"success": False, "error": CTX["tr"]("editor.title_required")}, 400
    edition = f.pop("edition", "")
    # what the editor does not show (art URLs from a lookup) stays as the .nfo had it
    old = it.get("nfo") or {}
    for k in ("thumb", "status"):
        if old.get(k):
            f.setdefault(k, old[k])
    ip.write_nfo(it, f)
    note = ""
    if rename:
        it["info"] = dict(it["info"], edition=edition)
        it["match"] = {"score": 1.0}
        note = ip.organize(it, f, "move", floor=0.0)
    ip.reindex(it)
    CTX["host"].core.audit("movies_editor_save", f"file={it['rel']!r} rename={bool(rename)}")
    out = read_movie(it["rel"]) or {}
    return {"success": True, "message": CTX["tr"]("editor.saved"), "note": note, **out}, 200


def _art_dest(it, kind, ext):
    """! @brief The library path a poster / fanart of `kind` with extension `ext` is saved at."""
    host = CTX["host"]
    folder = it["folder_rel"] if it["info"]["folder"] else os.path.dirname(it["rel"])
    rel = f"{folder}/{ip.art_name(it, kind, ext)}".strip("/")
    return rel, host.safe_path(host.media_dir, rel)


def _replace_art(it, kind, rel):
    """! @brief A new poster / fanart is in place: drop the old one if it had another name."""
    host = CTX["host"]
    old = it["sidecars"].get(kind)
    folder = it["folder_rel"] if it["info"]["folder"] else os.path.dirname(it["rel"])
    old_rel = f"{folder}/{old}".strip("/") if old else None
    if old_rel and old_rel != rel:
        host.core.delete_file(old_rel)
    ip.index_side(rel)
    ip.reindex(it)


def set_art(it, kind, *, url=None, from_rel=None, upload=None):
    """! @brief A poster / fanart from a URL, another picture of the folder or an upload.
    @return (ok, error)."""
    host, vm = CTX["host"], CTX["vm"]
    if url:
        ext = os.path.splitext(url.split("?", 1)[0])[1].lower()
        rel, ap = _art_dest(it, kind, ext if ext in _IMG_EXTS else ".jpg")
        if not vm.download_image(url, ap):
            return False, CTX["tr"]("editor.art_download_failed")
    elif from_rel:
        src = host.safe_path(host.media_dir, from_rel)
        ext = os.path.splitext(from_rel)[1].lower()
        if (not src or not os.path.isfile(src) or ext not in CTX["image_exts"]()
                or host.core.library_section(from_rel)[0] != "movies" or not host.check_path(from_rel)):
            return False, CTX["tr"]("editor.art_not_found")
        rel, ap = _art_dest(it, kind, ext)
        if os.path.normcase(src) != os.path.normcase(ap or ""):
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(ap), prefix=".art-", suffix=ext)
            os.close(fd)
            shutil.copyfile(src, tmp)
            os.replace(tmp, ap)
    elif upload is not None:
        ext = os.path.splitext(upload.filename or "")[1].lower()
        limit = vm.MAX_IMAGE_BYTES
        data = upload.read(limit + 1)
        if ext not in _IMG_EXTS or len(data) > limit or not vm.looks_like_image(data[:16]):
            return False, CTX["tr"]("editor.art_not_image")
        rel, ap = _art_dest(it, kind, ".jpg" if ext == ".jpeg" else ext)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(ap), prefix=".art-", suffix=ext)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, ap)
    else:
        return False, CTX["tr"]("editor.art_missing")
    _replace_art(it, kind, rel)
    return True, ""


def _cand_out(c):
    """! @brief A candidate for the editor (fields kept: the pick posts them back)."""
    f = c.get("fields") or {}
    return {"source": c["source"], "source_label": c.get("source_label"), "id": c.get("id"),
            "title": c.get("title"), "year": f.get("year"), "subtitle": c.get("subtitle"),
            "thumb": c.get("thumb"), "score": c["score"], "fields": f}


def search(rel, q=None, typed_id=None):
    """! @brief Scored candidates for the editor's manual search (a typed id is evidence:
    tt... IMDb, Q... Wikidata, digits TMDb)."""
    it = _item(rel)
    if not it:
        return None
    ids = None
    tid = str(typed_id or "").strip()
    if tid:
        ids = identify.ids_in(tid) or ({"wikidata": tid.upper()} if tid[:1] in "qQ" and tid[1:].isdigit()
                                       else ({"tmdb": tid} if tid.isdigit() else {}))
    found = ip.candidates(it, q=(q or "").strip() or None, ids=ids, per_source=8)
    return [_cand_out(c) for c in found[:20]]


def _rel_arg(d):
    """! @brief The movie file a request names (rel_path, or the controls panel's filename)."""
    host = CTX["host"]
    rel = str(d.get("rel_path") or d.get("filename") or "").strip("/")
    return rel if rel and host.check_path(rel) else None


# -- the desktop panel ---------------------------------------------------------------------
def panel_view(rel):
    """! @brief The desktop panel's status view: what the movie is, and its form's values."""
    tr = CTX["tr"]
    got = read_movie(rel) if rel else None
    if not got:
        return {"lines": [tr("editor.empty")], "forms": {"edit": {"hidden": True}}}
    m = got["movie"]
    values = {k: m.get(k) or "" for k in ("title", "originaltitle", "sorttitle", "year", "edition", "plot",
                                           "tagline", "runtime", "rating", "mpaa", "premiered")}
    values.update({k: ", ".join(m.get(k) or []) for k in _LISTS})
    values.update(actors=actors_text(m.get("actors")), ids=ids_text(m.get("ids")),
                  lockdata=bool(m.get("lockdata")), rename=False)
    rows = [{"label": tr("editor.field.path"), "value": got["rel_path"]},
            {"label": tr("editor.field.plex_name"), "value": got["plex_name"]}]
    if m.get("lockdata"):
        rows.append({"label": tr("editor.field.lockdata"), "value": tr("editor.locked"), "tone": "warn"})
    view = {"rows": rows,
            "forms": {"edit": {"values": {k: (str(v) if not isinstance(v, bool) else v) for k, v in values.items()}}}}
    if got["poster_rel"]:
        view["image"] = {"src": "/api/thumb/" + got["poster_rel"], "alt": m.get("title") or ""}
    return view


def search_view(rel, found):
    """! @brief Candidates as a view of row actions (the desktop panel's search reply)."""
    tr = CTX["tr"]
    if not found:
        return {"lines": [tr("editor.no_candidates")]}
    return {"list": [{"text": f"{c['title']} ({c.get('year') or '?'}) - {c.get('source_label')} - "
                              f"{int(c['score'] * 100)}%",
                      "actions": [ui.row_action(tr("editor.pick"), url="/api/movies/editor/apply",
                                                body={"rel_path": rel, "source": c["source"], "id": c["id"],
                                                      "fields": c["fields"], "rename": True})]}
                     for c in found]}


def register(host, *, tr):
    """! @brief The editor's routes, its web pane and the desktop panel. Called by the movies module.
    @param tr  the movies module's text lookup (keys under "movies.")."""
    etr = tr
    CTX.update(host=host, tr=tr, vm=host.get_service("video_metadata"),
               image_exts=lambda: set(host.media.IMAGE_EXTS))

    def get_editor():
        """! @brief GET ?rel_path= -> the movie's editor fields, art and lock flag."""
        rel = _rel_arg(request.args)
        got = read_movie(rel) if rel else None
        if not got:
            return jsonify({"success": False, "error": etr("editor.not_a_movie"),
                            "view": panel_view(None)}), 404
        return jsonify({"success": True, **got, "view": panel_view(rel)})

    def post_save():
        """! @brief POST {rel_path, fields, locked, rename}: write the .nfo, reindex, optionally rename to Title (Year)."""
        d = request.get_json(silent=True) or {}
        rel = _rel_arg(d)
        if not rel or not host.check_path(rel, write=True):
            return jsonify({"success": False, "error": etr("editor.not_a_movie")}), 404
        raw = d.get("fields") if isinstance(d.get("fields"), dict) else d
        if "lock" in d and isinstance(d.get("fields"), dict):
            raw = dict(raw, lockdata=d["lock"])
        try:
            body, status = save(rel, raw, rename=str(d.get("rename", "")).lower() in ("1", "true", "yes", "on"))
        except (OSError, ValueError) as e:
            body, status = {"success": False, "error": str(e)}, 500
        return jsonify(body), status

    def post_art():
        """! @brief POST a poster / fanart from an upload, a URL or a picture already in the folder."""
        if request.files:
            d, upload = request.form, request.files.get("file")
        else:
            d, upload = (request.get_json(silent=True) or {}), None
        rel = _rel_arg(d)
        kind = d.get("kind")
        if not rel or kind not in ("poster", "fanart") or not host.check_path(rel, write=True):
            return jsonify({"success": False, "error": etr("editor.not_a_movie")}), 400
        it = _item(rel)
        if not it:
            return jsonify({"success": False, "error": etr("editor.not_a_movie")}), 404
        try:
            ok, err = set_art(it, kind, url=d.get("url"), from_rel=d.get("from_rel"), upload=upload)
        except OSError as e:
            ok, err = False, str(e)
        if not ok:
            return jsonify({"success": False, "error": err}), 400
        return jsonify({"success": True, "message": etr("editor.art_saved"), **(read_movie(it["rel"]) or {})})

    def post_search():
        """! @brief POST {rel_path, q?, id?}: scored candidates for a manual re-identify."""
        d = request.get_json(silent=True) or {}
        rel = _rel_arg(d)
        found = search(rel, d.get("q"), d.get("id")) if rel else None
        if found is None:
            return jsonify({"success": False, "error": etr("editor.not_a_movie")}), 404
        return jsonify({"success": True, "candidates": found, "view": search_view(rel, found)})

    def _run(rel, pick=None, rename=True):
        """! @brief Run the identify pipeline on one movie, forced past its lock, with an optional picked candidate."""
        it = {"rel": rel, "force": True, "organize": "move" if rename else "off", "pick": pick}
        ip.run([it])
        host.core.audit("movies_editor_identify", f"file={rel!r} pick={bool(pick)}")
        ok = not it.get("_stop")
        return jsonify({"success": ok, "log": it.get("log", []), "rel_path": it["rel"],
                        "message": etr("editor.identified") if ok else etr("editor.not_identified"),
                        "error": None if ok else "; ".join(it.get("log", [])) or it.get("_stop"),
                        **(read_movie(it["rel"]) or {})}), 200 if ok else 422

    def post_apply():
        """! @brief POST {rel_path, source, id}: identify the movie as the picked candidate."""
        d = request.get_json(silent=True) or {}
        rel = _rel_arg(d)
        if not rel or not host.check_path(rel, write=True) or not d.get("source"):
            return jsonify({"success": False, "error": etr("editor.not_a_movie")}), 400
        pick = {"source": str(d["source"]), "id": d.get("id"), "fields": d.get("fields") or {},
                "title": (d.get("fields") or {}).get("title")}
        return _run(rel, pick, rename=str(d.get("rename", True)).lower() not in ("0", "false", "no", "off"))

    def post_identify():
        """! @brief POST {rel_path, rename?}: re-run identify on the movie."""
        d = request.get_json(silent=True) or {}
        rel = _rel_arg(d)
        if not rel or not host.check_path(rel, write=True):
            return jsonify({"success": False, "error": etr("editor.not_a_movie")}), 400
        return _run(rel, rename=str(d.get("rename", True)).lower() not in ("0", "false", "no", "off"))

    for rule, fn, methods, level in (
        ("/api/movies/editor", get_editor, ["GET"], "read"),
        ("/api/movies/editor/save", post_save, ["POST"], "write"),
        ("/api/movies/editor/art", post_art, ["POST"], "write"),
        ("/api/movies/editor/search", post_search, ["POST"], "write"),
        ("/api/movies/editor/apply", post_apply, ["POST"], "write"),
        ("/api/movies/editor/identify", post_identify, ["POST"], "write"),
    ):
        host.add_route(rule, fn, methods=methods, feature="tab.movies", level=level)

    def _desktop_status():
        """! @brief The desktop panel's status view for the movie in ?rel_path=."""
        return panel_view(_rel_arg(request.args))

    def _desktop_search(body):
        """! @brief The desktop panel's search action: candidates for the typed query."""
        rel = _rel_arg(body or {})
        if not rel:
            return {"view": {"lines": [etr("editor.empty")]}}
        return {"view": search_view(rel, search(rel, (body or {}).get("q")) or [])}

    host.add_panel("movie_editor", "Movie", place="controls", feature="tab.movies", web=False, blocks=[
        ui.status(_desktop_status),
        ui.form("edit", [
            ui.field("title", "Title"), ui.field("originaltitle", "Original title"),
            ui.field("year", "Year", "number", min=1800, max=2200), ui.field("sorttitle", "Sort title"),
            ui.field("edition", "Edition"), ui.field("plot", "Plot", "textarea", rows=4),
            ui.field("tagline", "Tagline"), ui.field("genres", "Genres", help="Comma separated"),
            ui.field("runtime", "Runtime (minutes)", "number", min=0), ui.field("rating", "Rating (0-10)", "number",
                                                                               min=0, max=10, step=0.1),
            ui.field("mpaa", "Certification"), ui.field("premiered", "Premiered", placeholder="YYYY-MM-DD"),
            ui.field("studios", "Studios"), ui.field("directors", "Directors"), ui.field("writers", "Writers"),
            ui.field("countries", "Countries"),
            ui.field("actors", "Cast", "textarea", rows=6, help="One per line: Name | Role | photo URL"),
            ui.field("ids", "Ids", "textarea", rows=3, help="One per line: imdb: tt0113277"),
            ui.field("lockdata", "Lock: identify leaves this movie alone", "toggle"),
            ui.field("rename", "Rename to Title (Year)", "toggle"),
        ], actions=[
            ui.action("save", "Save", url="/api/movies/editor/save", variant="primary"),
            ui.action("identify", "Re-identify", url="/api/movies/editor/identify"),
            ui.action("search", "Search...", run=_desktop_search, ask={"label": "Title or id", "field": "q"}),
        ]),
    ])
    host.register_controls_pane("movie_edit", "movie_editor.html", label="Movie", mode_tab=True,
                                feature="tab.movies", desktop="movie_editor")
    host.add_asset("movie_editor.js")
