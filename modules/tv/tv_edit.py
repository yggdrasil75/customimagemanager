"""! @file
@brief The TV tab's editors (the "TV" controls tab): a show, a season or an episode,
for correcting what identify got wrong and for shows no metadata source knows.

    show     tvshow.nfo (title, original / sort title, year, plot, genres, status,
             premiered, studios, cast, ids), poster / fanart from a URL, renaming the
             show folder to "Title (Year)"
    season   Season NN/season.nfo (name, plot), renumbering (its episodes move to the
             new season), the season poster from a URL
    episode  the episode .nfo (numbers, title, aired, plot, directors, writers, guests),
             the thumb from a URL, renaming the file to the Plex pattern

Each save can lock the item (<lockdata>true</lockdata>), which the identify pipeline
respects. Re-identify runs the pipeline on the show / episode regardless of the lock;
a typed query or id lists candidates and the one picked is applied to every episode.
Routes: /api/tv/edit/{show,season,episode} (GET read, POST save),
/api/tv/identify/{search,pick,again}.
"""
import os
import xml.etree.ElementTree as ET

from flask import request, jsonify

from modules import ui_kit as ui

from . import movie_import
from . import tv_identify as tid

## @brief Show fields the editor reads and saves (the tvshow.nfo keys build_nfo writes).
SHOW_FIELDS = ("title", "originaltitle", "sorttitle", "year", "plot", "genres", "status", "premiered",
               "studios", "actors", "ids", "rating", "runtime", "poster", "fanart")
## @brief Episode fields the editor reads and saves.
EPISODE_FIELDS = ("season", "episode", "episode_title", "aired", "episode_plot", "directors", "writers",
                  "guests", "episode_rating", "thumb")


# -- pure helpers --------------------------------------------------------------------
def as_list(v):
    """! @brief A list field from the editor (a list, or text split on commas / new lines)."""
    if v in (None, ""):
        return []
    if isinstance(v, str):
        v = v.replace("\n", ",").split(",")
    return [str(x).strip() for x in v if str(x or "").strip()]


def as_int(v):
    """! @brief An int from the editor, None for nothing / not a number."""
    try:
        return int(str(v).strip()) if str(v if v is not None else "").strip() else None
    except ValueError:
        return None


def as_people(v):
    """! @brief Cast / guest rows [{name, role, thumb}] in the order given; empty names dropped.
    Text (the desktop panel's textarea) is one person per line: "Name | Role | thumb URL"."""
    if isinstance(v, str):
        v = v.splitlines()
    out = []
    for p in v or []:
        if isinstance(p, str):
            parts = [x.strip() for x in p.split("|")] + ["", ""]
            p = {"name": parts[0], "role": parts[1], "thumb": parts[2]}
        name = str((p or {}).get("name") or "").strip()
        if name:
            out.append({"name": name, "role": str(p.get("role") or "").strip(), "order": len(out),
                        "thumb": str(p.get("thumb") or "").strip()})
    return out


def as_ids(v):
    """! @brief {source: id} with empty values dropped and source names lower-cased."""
    return {str(k).strip().lower(): str(x).strip() for k, x in (v or {}).items()
            if str(k or "").strip() and str(x or "").strip()}


def truthy(v):
    """! @brief A form flag (bool, or "1" / "true" / "on" text) as a bool."""
    return v is True or str(v or "").strip().lower() in ("1", "true", "yes", "on")


def people_text(people):
    """! @brief Cast / guest rows as the desktop panel's lines ("Name | Role")."""
    return "\n".join(" | ".join(x for x in (p.get("name"), p.get("role")) if x) for p in people or [])


def clean_show(fields):
    """! @brief The editor's show fields, typed."""
    f = dict(fields or {})
    out = {k: str(f.get(k) or "").strip() for k in ("title", "originaltitle", "sorttitle", "plot", "status",
                                                     "premiered", "poster", "fanart")}
    out.update(year=as_int(f.get("year")), genres=as_list(f.get("genres")), studios=as_list(f.get("studios")),
               actors=as_people(f.get("actors")), ids=as_ids(f.get("ids")), runtime=as_int(f.get("runtime")))
    try:
        out["rating"] = float(f["rating"]) if str(f.get("rating") or "").strip() else None
    except (TypeError, ValueError):
        out["rating"] = None
    return out


def clean_episode(fields):
    """! @brief The editor's episode fields, typed."""
    f = dict(fields or {})
    out = {k: str(f.get(k) or "").strip() for k in ("episode_title", "aired", "episode_plot", "thumb")}
    out.update(season=as_int(f.get("season")), episode=as_int(f.get("episode")),
               episode_end=as_int(f.get("episode_end")), directors=as_list(f.get("directors")),
               writers=as_list(f.get("writers")), guests=as_people(f.get("guests")))
    return out


def build_season_nfo(season, name, plot, locked=False):
    """! @brief A Kodi season.nfo."""
    el = ET.Element("season")
    for tag, val in (("title", name), ("plot", plot), ("seasonnumber", season)):
        if val not in (None, ""):
            ET.SubElement(el, tag).text = str(val)
    if locked:
        ET.SubElement(el, "lockdata").text = "true"
    ET.indent(el, space="  ")
    return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + ET.tostring(el, encoding="unicode") + "\n"


def parse_season_nfo(text):
    """! @brief {name, plot, season, lockdata} of a season.nfo ({} when it does not parse)."""
    try:
        el = ET.fromstring((text or "").strip())
    except ET.ParseError:
        return {}
    if el.tag != "season":
        return {}
    get = lambda t: (el.findtext(t) or "").strip()
    return {"name": get("title"), "plot": get("plot"), "season": as_int(get("seasonnumber")),
            "lockdata": get("lockdata").lower() in ("true", "1", "yes")}


def with_lock(xml, locked):
    """! @brief An .nfo text with <lockdata>true</lockdata> set or removed (whatever the
    writer did with it)."""
    root = ET.fromstring(xml.split("?>", 1)[-1].strip() if xml.lstrip().startswith("<?xml") else xml)
    for el in root.findall("lockdata"):
        root.remove(el)
    if locked:
        ET.SubElement(root, "lockdata").text = "true"
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


# -- the routes ------------------------------------------------------------------------
def register(host, *, vm, upsert, tr):
    """! @brief The editor routes. Called by the tv module."""
    db = host.db

    def err(key, status=400, **p):
        """! @brief A JSON error reply with the message `key`."""
        return jsonify({"success": False, "error": tr("msg." + key, **p)}), status

    def _abs(rel):
        """! @brief The absolute path of a library path, None without one."""
        return host.safe_path(host.media_dir, rel) if rel else None

    def _in_tv(rel, write=False):
        """! @brief True when `rel` is inside a tv section and the requester may read (or write) it."""
        return bool(rel) and host.core.library_section(rel)[0] == "tv" and host.check_path(rel, write=write)

    def _can_write_nfo():
        """! @brief True when the video_metadata service can build .nfo files."""
        return vm is not None and callable(getattr(vm, "build_nfo", None))

    def _write_nfo(path, root, fields, locked):
        """! @brief Write an .nfo for `root` from `fields`, with the lock flag set as asked."""
        text = vm.build_nfo(root, dict(fields, lockdata=bool(locked)))
        if ("<lockdata>" in text) != bool(locked):
            text = with_lock(text, locked)
        tid._write_text(path, text)

    def _show_rels(show_rel):
        """! @brief The episode videos under a show folder."""
        ap = _abs(show_rel)
        out = []
        for root, dirs, files in os.walk(ap) if ap and os.path.isdir(ap) else []:
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            out += [host.core.rel(os.path.join(root, f)) for f in files
                    if host.media.is_video(f) and not f.startswith(".")]
        return sorted(out)

    def _reindex(rels):
        """! @brief Reindex the episodes at `rels` that still exist."""
        for rel in rels:
            ap = _abs(rel)
            if ap and os.path.exists(ap):
                try:
                    upsert(rel, ap, force=True)
                except Exception as e:
                    host.logger.error(f"tv edit index {rel}: {e}")

    def _fetch_art(url, folder_abs, stem, old_name):
        """! @brief Download an image to <folder>/<stem><ext>, replacing the old one.
        @return False when there is an address but no picture came of it."""
        if not url:
            return True
        name = stem + tid.image_ext(url)
        if not callable(getattr(vm, "download_image", None)) \
                or not vm.download_image(url, os.path.join(folder_abs, name)):
            return False
        if old_name and old_name != name:
            old_rel = host.core.rel(os.path.join(folder_abs, old_name))
            try:
                os.remove(os.path.join(folder_abs, old_name))
                host.core.delete_file_row(old_rel)
            except OSError:
                pass
        host.core.index_file(host.core.rel(os.path.join(folder_abs, name)), force=True)
        return True

    def _saved(missing):
        """! @brief The end of a save's reply: the message, and the pictures it could not get.
        @param missing  the art fields whose address gave no picture."""
        if not missing:
            return {"message": tr("msg.edit_saved")}
        return {"message": tr("msg.edit_saved_no_art", what=", ".join(tr("ui.edit.art_" + k) for k in missing)),
                "art_failed": missing}

    def _image_exts():
        """! @brief The image extensions a poster / fanart may have."""
        return set(host.media.IMAGE_EXTS) | set(movie_import.IMAGE_EXTS)

    # -- show ----------------------------------------------------------------------
    def _show_nfo(show_rel):
        """! @brief (show folder path, its sidecar names, its parsed tvshow.nfo or {})."""
        ap = _abs(show_rel)
        names = os.listdir(ap) if ap and os.path.isdir(ap) else []
        sc = movie_import.show_sidecars(names, _image_exts())
        nfo = tid._parse_nfo(os.path.join(ap, sc["nfo"]), "tvshow") if sc["nfo"] else {}
        return ap, sc, nfo

    def _show_fields(show_rel, nfo):
        """! @brief The Show editor's fields: the tvshow.nfo's, else what the folder's name says."""
        folder = os.path.basename(show_rel)
        guess_title, guess_year, _rest = movie_import.parse_title_year(tid._ID_TAG.sub("", folder))
        f = {k: nfo.get(k) for k in SHOW_FIELDS if nfo.get(k) not in (None, "", [], {})}
        f.setdefault("title", guess_title)
        f.setdefault("year", guess_year)
        f.setdefault("ids", tid.ids_in(folder))
        return f

    def show_get():
        """! @brief GET ?show= -> the Show editor's fields, art and lock flag."""
        show_rel = request.args.get("show", "").strip("/")
        if not _in_tv(show_rel) or not os.path.isdir(_abs(show_rel) or ""):
            return err("edit_not_found", 404)
        ap, sc, nfo = _show_nfo(show_rel)
        f = _show_fields(show_rel, nfo)
        return jsonify({"success": True, "show": show_rel, "fields": f, "locked": bool(nfo.get("lockdata")),
                        "has_nfo": bool(sc["nfo"]), "poster_rel": f"{show_rel}/{sc['poster']}" if sc["poster"] else None,
                        "fanart_rel": f"{show_rel}/{sc['fanart']}" if sc["fanart"] else None,
                        "folder": os.path.basename(show_rel),
                        "plex_folder": tid.show_folder_name(f["title"], f.get("year"))})

    def show_save():
        """! @brief POST {show, fields, lock, rename, patch}: write tvshow.nfo and art, optionally rename the folder.
        With `patch`, `fields` holds only what changes: the others and the lock stay as they are."""
        d = request.get_json(silent=True) or {}
        show_rel = str(d.get("show") or "").strip("/")
        if not _in_tv(show_rel, write=True) or not os.path.isdir(_abs(show_rel) or ""):
            return err("edit_not_found", 404)
        if not _can_write_nfo():
            return err("edit_no_writer", 503)
        ap, sc, nfo = _show_nfo(show_rel)
        patch, fields, lock = bool(d.get("patch")), d.get("fields") or {}, d.get("lock")
        kept = ("tagline", "mpaa", "countries")
        if patch:
            kept, lock = kept + ("poster", "fanart"), nfo.get("lockdata")      # the art is not fetched again
            fields = {**{k: v for k, v in _show_fields(show_rel, nfo).items() if k not in kept}, **fields}
        f = clean_show(fields)
        if not f["title"]:
            return err("edit_title_required")
        poster_url, fanart_url = f.pop("poster"), f.pop("fanart")
        keep = {k: v for k, v in nfo.items() if k in kept}
        fields = dict(keep, **{k: v for k, v in f.items() if v not in (None, "", [], {})})
        if poster_url:
            fields["poster"] = poster_url
        if fanart_url:
            fields["fanart"] = fanart_url
        missing = []
        try:
            _write_nfo(os.path.join(ap, "tvshow.nfo"), "tvshow", fields, lock)
            if sc["nfo"] and sc["nfo"] != "tvshow.nfo":
                os.remove(os.path.join(ap, sc["nfo"]))
            for kind, url in (("poster", poster_url), ("fanart", fanart_url)):
                if not _fetch_art(url, ap, kind, sc[kind]):
                    missing.append(kind)
        except Exception as e:
            return err("edit_save_failed", 500, error=str(e))
        log, new_rel = [], show_rel
        if d.get("rename"):
            target = os.path.dirname(show_rel) + "/" + tid.show_folder_name(f["title"], f["year"])
            if target != show_rel:
                if os.path.exists(_abs(target) or ""):
                    return err("edit_target_exists", 409, name=os.path.basename(target))
                left = tid.move_tree(show_rel, target, log)
                new_rel = target
                if left:
                    log.append(tr("msg.edit_left_behind", n=len(left)))
        host.update_file(show_rel, table="tv_shows", remove=True, dont_write=True)   # re-read below
        _reindex(_show_rels(new_rel))
        host.core.audit("tv_edit_show", f"show={new_rel!r} rename={bool(d.get('rename'))} lock={bool(lock)}")
        return jsonify({"success": True, "show": new_rel, "log": log, **_saved(missing)})

    # -- season ----------------------------------------------------------------------
    def _season_eps(show_rel, season):
        """! @brief The episode paths of one season of a show, in episode order."""
        return [r["rel_path"] for r in db().execute(
            "SELECT rel_path FROM tv_episodes WHERE show_rel=? AND season=? AND extra IS NULL ORDER BY episode",
            (show_rel, season))]

    def _season_dir(show_rel, season):
        """! @brief The folder of a season: where its episodes are (a "Season NN" folder
        under the show), else None when they lie in the show folder itself."""
        eps = _season_eps(show_rel, season)
        dirs = {os.path.dirname(r) for r in eps}
        d = sorted(dirs)[0] if dirs else f"{show_rel}/{tid.season_folder_name(season)}"
        return None if d == show_rel else d

    def _season_args(src):
        """! @brief (show path, season number) from a request's arguments."""
        show_rel = str(src.get("show") or "").strip("/")
        return show_rel, as_int(src.get("season"))

    def season_get():
        """! @brief GET ?show=&season= -> the Season editor's fields."""
        show_rel, season = _season_args(request.args)
        if not _in_tv(show_rel) or season is None:
            return err("edit_not_found", 404)
        sdir = _season_dir(show_rel, season)
        nfo = parse_season_nfo(tid._read_text(os.path.join(_abs(sdir), "season.nfo"))) if sdir else {}
        names = os.listdir(_abs(show_rel)) if os.path.isdir(_abs(show_rel) or "") else []
        poster = movie_import.season_poster(names, season, _image_exts())
        return jsonify({"success": True, "show": show_rel, "season": season, "folder": sdir,
                        "fields": {"season": season, "name": nfo.get("name", ""), "plot": nfo.get("plot", "")},
                        "locked": bool(nfo.get("lockdata")), "episodes": len(_season_eps(show_rel, season)),
                        "poster_rel": f"{show_rel}/{poster}" if poster else None})

    def season_save():
        """! @brief POST {show, season, fields}: write season.nfo; a new number moves the episodes and poster."""
        d = request.get_json(silent=True) or {}
        show_rel, season = _season_args(d)
        f = d.get("fields") or {}
        new_season = as_int(f.get("season"))
        if not _in_tv(show_rel, write=True) or season is None:
            return err("edit_not_found", 404)
        if new_season is None or new_season < 0:
            return err("edit_bad_season")
        show_abs = _abs(show_rel)
        log = []
        eps = _season_eps(show_rel, season)
        if new_season != season and _season_eps(show_rel, new_season):
            return err("edit_season_taken", 409, n=new_season)
        if new_season != season:
            show_title, show_year = _show_title(show_rel)
            for rel in eps:
                _renumber_episode(rel, show_rel, show_title, show_year, new_season, log)
            names = os.listdir(show_abs)
            old_poster = movie_import.season_poster(names, season, _image_exts())
            if old_poster:
                tid._move(f"{show_rel}/{old_poster}", f"{show_rel}/"
                          + tid.season_poster_name(new_season, os.path.splitext(old_poster)[1]), log)
        sdir, missing = _season_dir(show_rel, new_season), []
        try:
            if sdir:
                os.makedirs(_abs(sdir), exist_ok=True)
                tid._write_text(os.path.join(_abs(sdir), "season.nfo"),
                                build_season_nfo(new_season, str(f.get("name") or "").strip(),
                                                 str(f.get("plot") or "").strip(), bool(d.get("lock"))))
            url = str(f.get("poster") or "").strip()
            if url:
                names = os.listdir(show_abs)
                old = movie_import.season_poster(names, new_season, _image_exts())
                stem = os.path.splitext(tid.season_poster_name(new_season, ".jpg"))[0]
                if not _fetch_art(url, show_abs, stem, old):
                    missing.append("poster")
        except Exception as e:
            return err("edit_save_failed", 500, error=str(e))
        _reindex(_show_rels(show_rel))
        return jsonify({"success": True, "show": show_rel, "season": new_season, "log": log,
                        **_saved(missing)})

    # -- episode ---------------------------------------------------------------------
    def _show_title(show_rel):
        """! @brief (title, year) of a show: its row, else its folder name."""
        row = db().execute("SELECT title, year FROM tv_shows WHERE rel_path=?", (show_rel,)).fetchone()
        if row and row["title"]:
            return row["title"], row["year"]
        t, y, _r = movie_import.parse_title_year(os.path.basename(show_rel))
        return t, y

    def _plex_rel(rel, show_rel, show_title, show_year, ef):
        """! @brief The Plex path an episode file gets from the show and its episode fields."""
        ext = os.path.splitext(rel)[1]
        folder = tid.show_folder_name(show_title, show_year)
        name = tid.episode_file_name(folder, ef["season"], ef["episode"], ef.get("episode_end"),
                                     ef.get("episode_title"), ext)
        return f"{show_rel}/{tid.season_folder_name(ef['season'])}/{name}"

    def _episode_nfo(rel):
        """! @brief An episode's .nfo path and its parsed fields."""
        ap = _abs(rel)
        path = os.path.splitext(ap)[0] + ".nfo"
        nfo = tid._parse_nfo(path, "episodedetails")
        return path, nfo

    def _renumber_episode(rel, show_rel, show_title, show_year, season, log):
        """! @brief Move one episode to another season: its .nfo and its name follow."""
        path, nfo = _episode_nfo(rel)
        _s, _u, inner = host.core.library_section(rel)
        g = tid.guess(inner) or {}
        ef = {"season": season, "episode": nfo.get("episode") or g.get("episode"),
              "episode_end": g.get("episode_end"), "episode_title": nfo.get("title") or g.get("episode_title")}
        if ef["episode"] is None:
            return
        if os.path.exists(path) and _can_write_nfo():
            fields = _nfo_episode_fields(nfo)
            fields["season"] = season
            _write_nfo(path, "episodedetails", fields, nfo.get("lockdata"))
        new_rel = _plex_rel(rel, show_rel, show_title, show_year, ef)
        if new_rel != rel:
            tid.move_episode(rel, new_rel, log)

    def _nfo_episode_fields(nfo):
        """! @brief A parsed episode .nfo as the metasrc episode field names."""
        return {"season": nfo.get("season"), "episode": nfo.get("episode"), "episode_title": nfo.get("title"),
                "aired": nfo.get("aired"), "episode_plot": nfo.get("plot"), "directors": nfo.get("directors"),
                "writers": nfo.get("writers"), "guests": nfo.get("actors"), "thumb": nfo.get("thumb"),
                "episode_rating": nfo.get("rating"), "ids": nfo.get("ids")}

    def _episode_data(rel):
        """! @brief The Episode editor's data for `rel` (fields, lock flag, show, Plex name),
        None when it is not a readable episode of the tv section."""
        ap = _abs(rel)
        if not _in_tv(rel) or not ap or not os.path.exists(ap):
            return None
        _s, _u, inner = host.core.library_section(rel)
        g = tid.guess(inner) or {}
        path, nfo = _episode_nfo(rel)
        f = {k: v for k, v in _nfo_episode_fields(nfo).items() if v not in (None, "", [], {})}
        for k, gk in (("season", "season"), ("episode", "episode"), ("episode_title", "episode_title")):
            if f.get(k) in (None, ""):
                f[k] = g.get(gk)
        f["episode_end"] = g.get("episode_end")
        row = db().execute("SELECT show_rel, thumb_rel FROM tv_episodes WHERE rel_path=?", (rel,)).fetchone()
        show_rel = row["show_rel"] if row else ""
        plex = None
        if show_rel and f.get("season") is not None and f.get("episode") is not None:
            t, y = _show_title(show_rel)
            plex = _plex_rel(rel, show_rel, t, y, f)
        return {"rel_path": rel, "show": show_rel, "fields": f,
                "locked": bool(nfo.get("lockdata")), "has_nfo": os.path.exists(path),
                "thumb_rel": row["thumb_rel"] if row else None, "plex_rel": plex}

    def episode_get():
        """! @brief GET ?rel_path= -> the Episode editor's fields and lock flag."""
        got = _episode_data(request.args.get("rel_path", "").strip("/"))
        if got is None:
            return err("edit_not_found", 404)
        return jsonify({"success": True, **got})

    def episode_save():
        """! @brief POST {rel_path, fields, lock, rename}: write the episode .nfo, optionally rename the file.
        The desktop panel posts its form flat instead: {filename, season, ..., lockdata, rename}."""
        d = request.get_json(silent=True) or {}
        rel = str(d.get("rel_path") or d.get("filename") or "").strip("/")
        lock = truthy(d.get("lock", d.get("lockdata")))
        ap = _abs(rel)
        if not _in_tv(rel, write=True) or not ap or not os.path.exists(ap):
            return err("edit_not_found", 404)
        if not _can_write_nfo():
            return err("edit_no_writer", 503)
        ef = clean_episode(d["fields"] if isinstance(d.get("fields"), dict) else d)
        if ef["season"] is None or ef["episode"] is None:
            return err("edit_numbers_required")
        path, nfo = _episode_nfo(rel)
        thumb_url = ef["thumb"]
        fields = {k: v for k, v in ef.items() if v not in (None, "", [], {}) and k != "episode_end"}
        if nfo.get("ids"):
            fields["ids"] = nfo["ids"]
        log, missing = [], []
        try:
            _write_nfo(path, "episodedetails", fields, lock)
            if thumb_url:
                stem = os.path.splitext(os.path.basename(ap))[0]
                own = movie_import.episode_sidecars(os.listdir(os.path.dirname(ap)), stem, _image_exts())
                if not _fetch_art(thumb_url, os.path.dirname(ap), stem + "-thumb", own["thumb"]):
                    missing.append("thumb")
        except Exception as e:
            return err("edit_save_failed", 500, error=str(e))
        new_rel = rel
        row = db().execute("SELECT show_rel FROM tv_episodes WHERE rel_path=?", (rel,)).fetchone()
        if truthy(d.get("rename")) and row and row["show_rel"]:
            t, y = _show_title(row["show_rel"])
            target = _plex_rel(rel, row["show_rel"], t, y, ef)
            if target != rel:
                if os.path.exists(_abs(target) or ""):
                    return err("edit_target_exists", 409, name=os.path.basename(target))
                if tid.move_episode(rel, target, log):
                    new_rel = target
        _reindex([new_rel])
        host.core.audit("tv_edit_episode", f"file={new_rel!r} rename={truthy(d.get('rename'))} lock={lock}")
        return jsonify({"success": True, "rel_path": new_rel, "log": log, **_saved(missing)})

    # -- re-identify -----------------------------------------------------------------
    def _target_rels(d):
        """! @brief The episodes a re-identify covers: a show folder's, or one file."""
        show_rel = str(d.get("show") or "").strip("/")
        rel = str(d.get("rel_path") or d.get("filename") or "").strip("/")
        if show_rel and _in_tv(show_rel, write=True):
            return show_rel, [r for r in _show_rels(show_rel) if host.check_path(r, write=True)]
        if rel and _in_tv(rel, write=True) and host.media.is_video(rel):
            row = db().execute("SELECT show_rel FROM tv_episodes WHERE rel_path=?", (rel,)).fetchone()
            return (row["show_rel"] if row else ""), [rel]
        return "", []

    def _search(d):
        """! @brief Show candidates for {show | rel_path | filename, q?, ids?} from every TV
        source, scored against the folder's name (or the query typed).
        @return (reply dict, None) or (None, (error key, status))."""
        _show_rel, rels = _target_rels(d)
        if not rels:
            return None, ("edit_not_found", 404)
        reg, sources = tid._tv_sources()
        if not sources:
            return None, ("identify_no_source", 503)
        _s, _u, inner = host.core.library_section(rels[0])
        g = tid.guess(inner) or {"title": "", "year": None, "ids": {}, "alt_titles": []}
        q = str(d.get("q") or "").strip()
        title, year = tid.clean_release(q) if q else (g["title"], g["year"])
        ids = as_ids(d.get("ids")) or g["ids"]
        query = {"title": title or g["title"], "year": year or g["year"], "ids": ids, "alt_titles": []}
        notes = []
        ranked = tid._candidates(reg, sources, query, notes.append)
        out = [{"source": s["id"], "source_label": s["label"], "id": str(c["id"]).split("|")[0],
                "title": c.get("title"), "subtitle": c.get("subtitle"), "thumb": c.get("thumb"),
                "year": (c.get("fields") or {}).get("year"), "score": sc,
                "plot": ((c.get("fields") or {}).get("plot") or "")[:300]}
               for sc, s, c in ranked[:20]]
        return {"query": query, "candidates": out, "errors": notes}, None

    def search():
        """! @brief POST {show | rel_path, q?, ids?}: show candidates (see _search)."""
        got, bad = _search(request.get_json(silent=True) or {})
        if bad:
            return err(*bad)
        return jsonify({"success": True, **got})

    def pick():
        """! @brief POST {show | rel_path, source, id, report?}: apply that show to every
        episode of the show (or the one file), in the background."""
        d = request.get_json(silent=True) or {}
        _show_rel, rels = _target_rels(d)
        reg = host.get_service("metasrc")
        if not rels:
            return err("edit_not_found", 404)
        if reg is None or reg.get(str(d.get("source") or "")) is None or not str(d.get("id") or "").strip():
            return err("identify_no_source", 400)
        env = {"force": True, "force_show": {"source": d["source"], "id": str(d["id"]).strip()}}
        if not tid.start_job(rels, report=bool(d.get("report")), env=env):
            return jsonify({"success": True, "message": tr("msg.identify_busy")})
        return jsonify({"success": True, "message": tr("msg.identify_started", n=len(rels)), "job": True})

    def again():
        """! @brief POST {show | rel_path, report?}: re-run identify on them, locked or not."""
        d = request.get_json(silent=True) or {}
        _show_rel, rels = _target_rels(d)
        if not rels:
            return err("edit_not_found", 404)
        if not tid.start_job(rels, report=bool(d.get("report")), env={"force": True}):
            return jsonify({"success": True, "message": tr("msg.identify_busy")})
        return jsonify({"success": True, "message": tr("msg.identify_started", n=len(rels)), "job": True})

    # -- the desktop panel: the open file's episode, its show's re-identify ------------------
    def panel_status():
        """! @brief The desktop panel's view of the episode in ?filename=: what it is, and the
        edit form's values."""
        rel = str(request.args.get("filename") or "").strip("/")
        got = _episode_data(rel) if rel and host.media.is_video(rel) else None
        if got is None:
            return {"lines": [tr("ui.edit.empty")], "forms": {"edit": {"hidden": True}}}
        f = got["fields"]
        values = {k: "" if f.get(k) is None else str(f.get(k))
                  for k in ("season", "episode", "episode_end", "episode_title", "aired", "episode_plot")}
        values.update(directors=", ".join(f.get("directors") or []), writers=", ".join(f.get("writers") or []),
                      guests=people_text(f.get("guests")), thumb="", lockdata=got["locked"], rename=False)
        rows = [{"label": tr("ui.edit.kind_show"), "value": got["show"] or "-"},
                {"label": tr("ui.edit.kind_episode"), "value": got["rel_path"]}]
        if got["plex_rel"] and got["plex_rel"] != got["rel_path"]:
            rows.append({"label": tr("ui.edit.plex_name"), "value": os.path.basename(got["plex_rel"]),
                         "tone": "warn"})
        view = {"rows": rows, "forms": {"edit": {"values": values}}}
        if got["thumb_rel"]:
            view["image"] = {"src": "/api/thumb/" + got["thumb_rel"], "alt": f.get("episode_title") or ""}
        return view

    def panel_search(body):
        """! @brief The desktop panel's search action: the typed show's candidates as rows,
        each with a button that applies it to every episode of the show."""
        body = dict(body or {})
        got, bad = _search(body)
        if bad:
            return {"view": {"lines": [tr("msg." + bad[0])]}}
        if not got["candidates"]:
            return {"view": {"lines": [tr("ui.edit.none_found")]}}
        rel = str(body.get("filename") or "").strip("/")
        return {"view": {"lines": [tr("ui.edit.pick")], "list": [
            {"text": f"{c['title']} ({c.get('year') or '?'}) - {c['source_label']} - "
                     + tr("ui.edit.score", s=f"{int(c['score'] * 100)}%"),
             "actions": [ui.row_action(tr("ui.edit.use"), url="/api/tv/identify/pick",
                                       body={"rel_path": rel, "source": c["source"], "id": c["id"]})]}
            for c in got["candidates"]]}}

    host.add_panel("tv_editor", "Episode", place="controls", feature="tab.tv", blocks=[
        ui.status(panel_status),
        ui.form("edit", [
            ui.field("season", "Season", "number", min=0), ui.field("episode", "Episode", "number", min=0),
            ui.field("episode_end", "Last episode (multi-episode file)", "number", min=0),
            ui.field("episode_title", "Episode title"), ui.field("aired", "Aired", placeholder="YYYY-MM-DD"),
            ui.field("episode_plot", "Plot", "textarea", rows=4),
            ui.field("directors", "Directors"), ui.field("writers", "Writers"),
            ui.field("guests", "Guest stars", "textarea", rows=5, help="One per line: Name | Role"),
            ui.field("thumb", "New thumb (image URL)"),
            ui.field("lockdata", "Lock: identify leaves this episode alone", "toggle"),
            ui.field("rename", "Rename the file to the Plex pattern", "toggle"),
        ], actions=[
            ui.action("save", "Save", url="/api/tv/edit/episode/save", variant="primary"),
            ui.action("again", "Re-identify the show", url="/api/tv/identify/again"),
            ui.action("search", "Find the show...", run=panel_search, ask={"label": "Show title, or an id", "field": "q"}),
        ]),
    ])

    R, W = "read", "write"
    for rule, fn, methods, level in (
        ("/api/tv/edit/show", show_get, ["GET"], R), ("/api/tv/edit/show/save", show_save, ["POST"], W),
        ("/api/tv/edit/season", season_get, ["GET"], R), ("/api/tv/edit/season/save", season_save, ["POST"], W),
        ("/api/tv/edit/episode", episode_get, ["GET"], R),
        ("/api/tv/edit/episode/save", episode_save, ["POST"], W),
        ("/api/tv/identify/search", search, ["POST"], W), ("/api/tv/identify/pick", pick, ["POST"], W),
        ("/api/tv/identify/again", again, ["POST"], W),
    ):
        host.add_route(rule, fn, methods=methods, feature="tab.tv", level=level)
