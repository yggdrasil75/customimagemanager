"""! @file
@brief Reorganize module: Immich-style storage templates as a library job.

Moves every (or the selected) image / video / audio / book file to a unified
path built from a per-kind template with tokens for the taken date, folder,
owner, albums, people, tags, camera, rating, artist / title / genre / series,
name, extension and hash (see template.py). A preview shows from -> to with
collisions marked; a run moves the files in batches through the same core
helper /api/move uses (host.core.move_file), so sidecars, raws, thumbnails,
the files row, album membership and every module table follow. Every move is
logged per run so the last run can be undone; empty source folders are
removed afterwards. Dot folders and the configured top-level folders are
never touched, and a file in a personal tree (users/<name>/) stays there.

Per library: a library section (music, books, movies, tv; host.register_library_section)
has a template of its own, relative to the section's folder (music/ or
users/<name>/music/), so its files never leave it; an empty template leaves that library
alone. Files outside every section ("Photos and other files") use the per-kind
templates. A run or preview can be scoped to one library ({"library": "music"} or
"photos"), so organizing music never touches photos.
"""
import json
import os
import re
import threading
import time
import uuid
from collections import Counter

from flask import jsonify, request

from modules import ui_kit as ui

from . import template as tpl

MANIFEST = {
    "id":          "reorganize",
    "name":        "Reorganize (storage template)",
    "version":     "1.1.2",
    "description": "Move files to a unified path built from a template (date, album, "
                   "people, camera, artist...) with preview, batches and undo.",
    "core":        False,
    "requires":    [],
    "after":       ["albums", "books", "people", "rating", "tagging"],
    "pip":         [],
    "assets":      ["reorganize.js"],
}

FEATURE = "reorganize"
TAB = "reorganize"
USER_ROOT = "users"
_DATE_ORDER = ("d_original", "d_capture", "d_actual", "d_digitized")
_KINDS = ("image", "video", "audio", "book")
_DEFAULT_TEMPLATES = {
    "image": "{year|default:Undated}/{year}-{month}",
    "video": "{year|default:Undated}/{year}-{month}",
    # loose audio is not music (voice memos, sound effects, later audiobooks): songs are
    # organized by the music library's own template, inside it
    "audio": "Audio/{year|default:Undated}",
    "book":  "Books/{series|default:}/{title|default:}",
}
# per-library templates, relative to the section folder; "" = that library is left alone
_DEFAULT_LIBRARY_TEMPLATES = {
    "music": "{artist|default:Unknown artist}/{album|default:Unknown album}",
    "books": "{series|default:}/{title|default:}",
    "movies": "",
    "tv": "",
}
_OLD_AUDIO_DEFAULT = "Music/{artist|default:Unknown artist}/{album|default:Unknown album}"
## @brief The pseudo-library of every file outside a library section.
PHOTOS = "photos"
BATCH = 50
MAX_PREVIEW = 500
_SPLIT_RE = re.compile(r"[,;]")


def _split_list(text):
    """! @brief 'a, b;c' -> ['a', 'b', 'c']."""
    return [s.strip() for s in _SPLIT_RE.split(str(text or "")) if s.strip()]


def _clean_library_templates(v):
    """! @brief {library id: template} -> cleaned strings ("" leaves a library alone)."""
    if not isinstance(v, dict):
        raise ValueError("expected {library: template}")
    return {str(k).strip(): str(t or "").strip() for k, t in v.items() if str(k).strip()}


def register(host):
    """! @brief Wire the module: settings tab, routes, log table, worker source, asset."""
    def tr(key, **params):
        """! @brief This module's text `key` ("reorganize.<key>" in locales/) in the request's language."""
        return host.core.t("reorganize." + key, None, **params)

    log = host.logger
    core = host.core
    mt = host.media
    clean = getattr(mt, "clean_filename", None)

    # -- settings ---------------------------------------------------------------
    host.add_settings_tab(TAB, "Reorganize", admin_only=True, group="server")
    for kind in _KINDS:
        host.add_config_key(f"reorganize_template_{kind}", default=_DEFAULT_TEMPLATES[kind],
                            validate=lambda v: str(v or "").strip(), tab=TAB)
    def _migrate_audio_default():
        """! @brief The old audio default put loose audio into Music/ (the music library)."""
        if host.config.get("reorganize_template_audio") == _OLD_AUDIO_DEFAULT:
            host.set_config("reorganize_template_audio", _DEFAULT_TEMPLATES["audio"])
    host.on_startup(_migrate_audio_default)
    host.add_config_key("reorganize_library_templates", default=dict(_DEFAULT_LIBRARY_TEMPLATES),
                        validate=_clean_library_templates, tab=TAB)
    host.add_config_key("reorganize_skip_folders", default="imports",
                        validate=lambda v: ", ".join(_split_list(v)), tab=TAB)
    host.add_config_key("reorganize_dry_run_default", default=True,
                        validate=lambda v: bool(v), tab=TAB)
    host.add_config_key("reorganize_keep_owner_tree", default=True,
                        validate=lambda v: bool(v), tab=TAB)
    host.add_config_key("reorganize_date_fallback_mtime", default=True,
                        validate=lambda v: bool(v), tab=TAB)
    host.add_settings_field(key="reorganize_skip_folders", label="Never touch these top-level folders",
                            kind="text", pane=TAB,
                            help="Comma separated. Dot folders (.trash, .archive) are always skipped.")
    host.add_settings_field(key="reorganize_dry_run_default", label="Dry run by default",
                            kind="toggle", pane=TAB)
    host.add_settings_field(key="reorganize_keep_owner_tree", label="Keep personal files in users/<name>/",
                            kind="toggle", pane=TAB,
                            help="A file of a personal tree stays in it even if the template drops the prefix.")
    host.add_settings_field(key="reorganize_date_fallback_mtime", label="Use the file date when nothing was taken",
                            kind="toggle", pane=TAB,
                            help="Off: {year} {month} {day} {date} stay empty without a taken date.")

    host.register_feature(FEATURE, "Reorganize (move files by template)", section="admin",
                          section_label="Admin", default="write",
                          role_defaults={"viewer": "block", "uploader": "block"})

    host.add_table("""
        CREATE TABLE IF NOT EXISTS reorganize_log (
            run_id   TEXT NOT NULL,
            rel_from TEXT NOT NULL,
            rel_to   TEXT NOT NULL,
            ts       REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_reorganize_log_run ON reorganize_log(run_id, ts);
    """, kind="state")  # the undo log of moves

    def _library_of(rel):
        """! @brief (library id, section root) of a path: a section's id and its folder
        ("music" or "users/ann/music"), or (PHOTOS, "") outside every section."""
        sid, user, _inner = core.library_section(rel)
        if not sid:
            return PHOTOS, ""
        parts = rel.replace("\\", "/").strip("/").split("/")
        return sid, "/".join(parts[:3] if user else parts[:1])

    def _library_template(sid, override=None):
        """! @brief A section's template ("" = left alone); a request may override for previews."""
        if isinstance(override, dict) and isinstance(override.get("libraries"), dict) \
                and sid in override["libraries"]:
            return str(override["libraries"][sid] or "")
        saved = host.config.get("reorganize_library_templates")
        saved = saved if isinstance(saved, dict) else {}
        return str(saved.get(sid, _DEFAULT_LIBRARY_TEMPLATES.get(sid, "")) or "")

    def _libraries():
        """! @brief [{id, label}]: every registered library section, then the rest."""
        out = [{"id": sid, "label": host.core.t(f"{(s.get('module_id') + '.') if s.get('module_id') else ''}"
                                                f"library_sections.{sid}", s["label"])}
               for sid, s in sorted(host.library_sections().items())]
        return out + [{"id": PHOTOS, "label": tr("ui.library_photos")}]

    def _template_for(kind, override=None):
        """! @brief The template for a media kind (a request may override for previews)."""
        if override and isinstance(override, dict) and override.get(kind):
            return str(override[kind])
        return str(host.config.get(f"reorganize_template_{kind}")
                   or _DEFAULT_TEMPLATES.get(kind, ""))

    def _skip_tops():
        return {s.strip("/").lower() for s in _split_list(host.config.get("reorganize_skip_folders"))}

    def _skipped(rel):
        """! @brief The reason a file is never touched, or ''."""
        parts = rel.split("/")
        if any(p.startswith(".") for p in parts[:-1]):
            return "dot folder"
        if len(parts) > 1 and parts[0].lower() in _skip_tops():
            return "skipped folder"
        return ""

    # -- token context ------------------------------------------------------------
    def _table_exists(db, name):
        return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                               (name,)).fetchone())

    def _row(db, rel):
        """! @brief The files row as a dict (empty for a file with none)."""
        r = db.execute("SELECT * FROM files WHERE rel_path=?", (rel,)).fetchone()
        return dict(r) if r else {}

    def _taken(db, row, abs_path):
        """! @brief 'YYYY-MM-DD' per the timeline's precedence, else the mtime when allowed."""
        for col in _DATE_ORDER:
            v = row.get(col)
            if v:
                return str(v)[:10]
        if host.config.get("reorganize_date_fallback_mtime", True):
            v = row.get("d_modified")
            if v:
                return str(v)[:10]
            try:
                return time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(abs_path)))
            except OSError:
                return ""
        return ""

    def _albums(db, rel):
        als = host.get_service("albums")
        return sorted(als.names(rel), key=str.casefold) if als is not None else []

    def _stars(rel):
        """! @brief The file's user rating from the rating service as text ('' when unrated
        or the module is off)."""
        rs = host.get_service("rating")
        if rs is None:
            return ""
        try:
            stars = rs.get(rel)["stars"]
        except Exception as e:
            host.logger.warning(f"reorganize: rating of {rel}: {e}")
            return ""
        return "" if stars is None else str(stars)

    def _tags(rel):
        """! @brief The file's confirmed tags from the tagging service ([] while it is off),
        as (template text, canonical text) pairs: a general tag without "general:" (as
        the UI shows it), any other with its namespace ("artist:Bob")."""
        tg = host.get_service("tagging")
        if tg is None:
            return []
        try:
            got = [t["tag"] for t in tg.get(rel) or [] if t.get("confirmed")]
        except Exception as e:
            host.logger.warning(f"reorganize: tags of {rel}: {e}")
            return []
        out = []
        for text in got:
            p = tg.parse(text)
            if p:
                shown = "|".join(p["path"]) if p["ns"] == "general" else p["text"]
                out.append((shown, p["text"]))
        return out

    def _people(db, rel, row):
        people = [p.strip() for p in str(row.get("persons") or "").split(",") if p.strip()]
        if not people and _table_exists(db, "face_regions"):
            people = [r[0] for r in db.execute(
                "SELECT DISTINCT name FROM face_regions WHERE rel_path=? AND name<>'' ORDER BY name", (rel,))]
        return people

    def _exif(db, rel, tag):
        if not _table_exists(db, "metadata_index"):
            return ""
        r = db.execute("SELECT value FROM metadata_index WHERE rel_path=? AND ns='exif' AND tag=? COLLATE NOCASE",
                       (rel, tag)).fetchone()
        return str(r[0]).strip() if r else ""

    def _module_row(db, table, rel):
        if not _table_exists(db, table):
            return {}
        r = db.execute(f"SELECT * FROM {table} WHERE rel_path=?", (rel,)).fetchone()
        return dict(r) if r else {}

    def _owner(rel):
        parts = rel.split("/")
        return parts[1] if len(parts) >= 3 and parts[0].lower() == USER_ROOT and parts[1] else ""

    def context(db, rel, abs_path):
        """! @brief Every token value for one file (lazy where a query is involved)."""
        kind = mt.kind(rel)
        row = _row(db, rel)
        music = _module_row(db, "music", rel) if kind == "audio" else {}
        book = _module_row(db, "books", rel) if kind == "book" else {}
        name, ext = os.path.splitext(os.path.basename(rel))
        folder = os.path.dirname(rel)
        taken = _taken(db, row, abs_path)
        albums_cache, tags_cache = {}, {}

        def albums():
            if "v" not in albums_cache:
                albums_cache["v"] = _albums(db, rel)
            return albums_cache["v"]

        def tags():
            """! @brief The file's (template text, canonical text) tag pairs, read once."""
            if "v" not in tags_cache:
                tags_cache["v"] = _tags(rel)
            return tags_cache["v"]

        def people():
            return _people(db, rel, row)

        def make():
            return _exif(db, rel, "Make")

        def model():
            return _exif(db, rel, "Model")

        def camera():
            mk, md = make(), model()
            if mk and md and md.lower().startswith(mk.lower()):
                return md
            return " ".join(p for p in (mk, md) if p)

        def tag_prefix(prefix):
            """! @brief The rest of the first tag starting with `prefix` ("artist:" ->
            "Bob"), matched on the template text, then on the canonical text."""
            p = str(prefix or "").lower()
            for t in [s for s, _ in tags()] + [c for _, c in tags()]:
                if t.lower().startswith(p):
                    return t[len(p):]
            return ""

        try:
            authors = json.loads(book.get("authors") or "[]") if book else []
        except Exception:
            authors = []
        artist = (music.get("artist") or music.get("albumartist") or row.get("artist")
                  or (authors[0] if authors else ""))
        return {
            "kind": kind,
            "year": taken[:4], "month": taken[5:7], "day": taken[8:10], "date": taken,
            "folder": folder, "top": rel.split("/")[0] if "/" in rel else "",
            "owner": _owner(rel),
            "album": lambda: (music.get("album") if kind == "audio" and music.get("album")
                              else (albums()[0] if albums() else "")),
            "albums": lambda: ", ".join(albums()),
            "person": lambda: (people() or [""])[0],
            "people": lambda: ", ".join(people()),
            "tag": lambda: tags()[0][0] if tags() else "",
            "tag_prefix": tag_prefix,
            "make": make, "model": model, "camera": camera,
            "rating": lambda: _stars(rel),
            "artist": artist or "",
            "title": music.get("title") or book.get("title") or "",
            "genre": music.get("genre") or row.get("genre") or "",
            "series": book.get("series") or "",
            "name": name, "ext": ext,
            "sha8": str(row.get("sha256") or music.get("sha256") or book.get("sha256") or "")[:8],
        }

    def target_for(db, rel, abs_path, override=None):
        """! @brief The template target of one file (before collision handling), or ""."""
        ctx = context(db, rel, abs_path)
        lib, root = _library_of(rel)
        if lib != PHOTOS:
            # a library's own template, inside its folder; empty: the library is left alone
            t = _library_template(lib, override)
            if not t.strip():
                return ""
            inner = tpl.render(t, ctx, clean)
            return f"{root}/{inner}".strip("/") if inner else ""
        out = tpl.render(_template_for(ctx["kind"], override), ctx, clean)
        if out and host.config.get("reorganize_keep_owner_tree", True):
            out = tpl.force_owner_tree(out, rel, USER_ROOT)
        return out

    # -- selection ----------------------------------------------------------------
    def _subtree_clause(column, folder):
        f = str(folder or "").strip("/").replace("\\", "/")
        if not f or f == "/":
            return [], []
        return [f"{column} LIKE ?"], [f + "/%"]

    def _section_rels(sid, folder=""):
        """! @brief Every file of a library section the viewer may write, by path."""
        db = host.db()
        sql, params = core.section_clause(sid, "rel_path")
        w, p = _subtree_clause("rel_path", folder)
        vclauses, vparams = host.files_clause("rel_path")
        rels = []
        for table in ("files", "music", "books"):
            if _table_exists(db, table):
                cl = [sql] + w + vclauses
                rels += [r[0] for r in db.execute(
                    f"SELECT rel_path FROM {table} WHERE " + " AND ".join(cl) + " ORDER BY rel_path",
                    list(params) + p + vparams)]
        return list(dict.fromkeys(rels))

    def select(body, limit=None):
        """! @brief The rel_paths a request names: explicit filenames, or a folder / search
        over the library (files, music and books tables), limited to what the
        viewer may write."""
        names = body.get("filenames")
        if isinstance(names, list) and names:
            rels = [str(n).replace("\\", "/").strip("/") for n in names if str(n).strip()]
            return [r for r in dict.fromkeys(rels) if host.check_path(r, write=True)]
        lib = str(body.get("library") or "").strip()
        if lib and lib != PHOTOS:
            # one library: its section's files (public and personal); the gallery's
            # filters keep them out of the search below, so they're selected here
            rels = _section_rels(lib, str(body.get("folder") or ""))
            return rels[:limit] if limit else rels
        if lib == PHOTOS:
            rels = [r for r in select({k: v for k, v in body.items() if k != "library"})
                    if _library_of(r)[0] == PHOTOS]
            return rels[:limit] if limit else rels
        db = host.db()
        folder = str(body.get("folder") or "")
        q = str(body.get("q") or "")
        where_sql, params, _text, _structured = core.files_where(q, "", "")
        fclauses, fparams = _subtree_clause("rel_path", folder)
        if fclauses:
            where_sql = (where_sql + " AND " if where_sql else " WHERE ") + " AND ".join(fclauses)
            params = list(params) + fparams
        rows = db.execute(f"SELECT rel_path FROM files{where_sql} ORDER BY rel_path", params).fetchall()
        rels = [r[0] for r in rows]
        if not q:
            for table in ("music", "books"):
                if _table_exists(db, table):
                    w, p = _subtree_clause("rel_path", folder)
                    vclauses, vparams = host.files_clause("rel_path")
                    cl = w + vclauses
                    sql = f"SELECT rel_path FROM {table}" + (" WHERE " + " AND ".join(cl) if cl else "")
                    rels += [r[0] for r in db.execute(sql + " ORDER BY rel_path", p + vparams)]
        rels = list(dict.fromkeys(rels))
        if limit:
            rels = rels[:limit]
        return rels

    # -- library sidecars ------------------------------------------------------------
    # A library's template places its items (music: tracks and music videos; movies /
    # TV: videos; books: books). Everything else in a library folder - cover art,
    # folder.jpg, artist pictures, .cue / .log / .nfo / .lrc - is a sidecar: it follows
    # the items beside it instead of being rendered on its own (an image has no artist
    # or album, so the template sent every folder.jpg to "Unknown artist/Unknown album").
    #   song sidecar    the same name as an item ("01 Song.lrc")      -> beside that item
    #   album sidecar   in a folder of items ("folder.jpg", ".cue")   -> where those items go
    #   artist sidecar  items only in its subfolders ("artist.jpg")   -> the items' new parent
    # A file with no items around it stays where it is.
    def _item_kinds(sid):
        """! @brief The media kinds a section's template places; its other files are sidecars."""
        kinds = set((host.library_sections().get(sid) or {}).get("kinds") or ())
        items = kinds - {"image"}
        if len(items) > 1:
            items -= {"book"}             # a booklet / liner notes in music, a script in movies
        return items or kinds

    def _is_item(rel, sid):
        return host.media.kind(rel) in _item_kinds(sid)

    def _dir_items(db, folder, sid, override, cache):
        """! @brief {rel: template target (or rel when left alone)} of the items directly
        in `folder`, read from disk (selected or not: a sidecar follows all of them)."""
        if folder in cache:
            return cache[folder]
        out = {}
        ap = host.safe_path(host.media_dir, folder) if folder else None
        try:
            names = sorted(os.listdir(ap)) if ap else []
        except OSError:
            names = []
        for n in names:
            rel = f"{folder}/{n}"
            p = os.path.join(ap, n)
            if n.startswith(".") or not os.path.isfile(p) or not _is_item(rel, sid):
                continue
            try:
                out[rel] = target_for(db, rel, p, override) or rel
            except Exception:
                out[rel] = rel
        cache[folder] = out
        return out

    def _subfolders(folder):
        ap = host.safe_path(host.media_dir, folder) if folder else None
        try:
            return [n for n in sorted(os.listdir(ap)) if not n.startswith(".") and os.path.isdir(os.path.join(ap, n))]
        except (OSError, TypeError):
            return []

    def _sidecar_target(db, rel, sid, root, override, cache, final):
        """! @brief (target, what) of a library sidecar: what is "song", "album", "artist",
        "with_item" (the core moves it with its item already), or "" (nothing to follow)."""
        folder, name = rel.rsplit("/", 1) if "/" in rel else ("", rel)
        items = _dir_items(db, folder, sid, override, cache)
        for it, t in items.items():
            stem = os.path.splitext(it.rsplit("/", 1)[-1])[0]
            if name.startswith(stem + "."):
                rest = name[len(stem):]
                ap = host.safe_path(host.media_dir, it)
                if ap and rest.lower() in {e.lower() for e in host.media.related_exts(ap)}:
                    return rel, "with_item"
                t = final.get(it, t)
                tdir, tname = t.rsplit("/", 1) if "/" in t else ("", t)
                return f"{tdir}/{os.path.splitext(tname)[0]}{rest}".strip("/"), "song"
        if items:
            dirs = Counter(t.rsplit("/", 1)[0] if "/" in t else "" for t in items.values())
            return f"{dirs.most_common(1)[0][0]}/{name}".strip("/"), "album"
        parents = Counter()
        for sub in _subfolders(folder):
            for t in _dir_items(db, f"{folder}/{sub}", sid, override, cache).values():
                d = t.rsplit("/", 1)[0] if "/" in t else ""
                parent = d.rsplit("/", 1)[0] if "/" in d else ""
                if parent and parent != root and parent.startswith(root + "/"):
                    parents[parent] += 1
        if parents:
            return f"{parents.most_common(1)[0][0]}/{name}", "artist"
        return "", ""

    def _unindexed_sidecars(rels):
        """! @brief Files in the selected library folders that no table lists (.cue, .log,
        .nfo, .lrc...): a selection never names them, so they are added here."""
        known = {r.lower() for r in rels}
        out = []
        for folder in dict.fromkeys(r.rsplit("/", 1)[0] for r in rels if "/" in r):
            sid, _root = _library_of(folder + "/x")
            if sid == PHOTOS:
                continue
            ap = host.safe_path(host.media_dir, folder)
            try:
                names = sorted(os.listdir(ap)) if ap else []
            except OSError:
                continue
            for n in names:
                rel = f"{folder}/{n}"
                if n.startswith(".") or rel.lower() in known or not os.path.isfile(os.path.join(ap, n)):
                    continue
                if _is_item(rel, sid) or host.db().execute(
                        "SELECT 1 FROM files WHERE rel_path=?", (rel,)).fetchone():
                    continue
                out.append(rel)
                known.add(rel.lower())
        return out

    def plan(rels, override=None):
        """! @brief [{from, to, changed, reason?}] for a list of files: targets rendered,
        library sidecars following their items, skips explained, collisions suffixed so
        no two files share a target."""
        db = host.db()
        rels = list(rels) + _unindexed_sidecars(rels)
        out, claimed = [], set()
        cache, final, sidecars = {}, {}, []

        def claim(entry, rel, target):
            if target.lower() == rel.lower():
                entry["reason"] = entry.get("reason") or "already in place"
                claimed.add(target.lower())
                return
            base, n = target, 1
            while (target.lower() in claimed
                   or (target.lower() != rel.lower() and os.path.exists(
                       host.safe_path(host.media_dir, target) or ""))):
                n += 1
                target = tpl.with_suffix(base, n)
            if n > 1:
                entry["reason"] = "collision"
            claimed.add(target.lower())
            entry.update(to=target, changed=True)

        for rel in rels:
            entry = {"from": rel, "to": rel, "changed": False}
            abs_path = host.safe_path(host.media_dir, rel)
            if not abs_path or not os.path.exists(abs_path):
                entry["reason"] = "missing"
                out.append(entry); continue
            why = _skipped(rel)
            if why:
                entry["reason"] = why
                out.append(entry); continue
            lib, _root = _library_of(rel)
            if lib != PHOTOS and not _is_item(rel, lib):
                sidecars.append(entry)              # placed once the items' targets are known
                out.append(entry); continue
            try:
                target = target_for(db, rel, abs_path, override)
            except Exception as e:
                entry["reason"] = f"template error: {e}"
                out.append(entry); continue
            if target and lib == PHOTOS and _library_of(target)[0] != PHOTOS:
                # a per-kind template must not move files into a library (Music/ is the
                # music library, whatever its case): those are the library's own files
                entry["reason"] = f"template points into the {_library_of(target)[0]} library"
                out.append(entry); continue
            if not target:
                entry["reason"] = "library not organized" if lib != PHOTOS else "empty template"
                out.append(entry); continue
            claim(entry, rel, target)
            final[rel] = entry["to"]
            out.append(entry)

        for entry in sidecars:
            rel = entry["from"]
            lib, root = _library_of(rel)
            if not _library_template(lib, override).strip():
                entry["reason"] = "library not organized"
                continue
            target, what = _sidecar_target(db, rel, lib, root, override, cache, final)
            if what == "with_item":
                entry["reason"] = "moves with its item"
            elif not target:
                entry["reason"] = "nothing beside it to follow"
            else:
                entry["sidecar"] = what
                entry["reason"] = {"song": "follows its file", "album": "follows its folder",
                                   "artist": "follows the folders below it"}[what]
                claim(entry, rel, target)
        return out

    # -- the job ---------------------------------------------------------------------
    job = {"running": False, "want": None, "cancel": False, "done": 0, "total": 0,
           "moved": 0, "skipped": 0, "errors": [], "last_run": None, "dry_run": False,
           "run_id": None}
    lock = threading.Lock()

    def _remove_empty_dirs(dirs):
        """! @brief Remove emptied source folders, walking up; never a dot folder, a
        personal root (users, users/<name>) or the media root."""
        root = os.path.abspath(host.media_dir)
        for d in sorted(set(dirs), key=len, reverse=True):
            cur = d
            while cur:
                ap = host.safe_path(host.media_dir, cur)
                if not ap or os.path.abspath(ap) == root:
                    break
                parts = cur.split("/")
                if parts[-1].startswith(".") or (parts[0].lower() == USER_ROOT and len(parts) <= 2):
                    break
                try:
                    if os.path.isdir(ap) and not os.listdir(ap):
                        os.rmdir(ap)
                    else:
                        break
                except OSError:
                    break
                cur = os.path.dirname(cur)

    def execute(rels, dry_run):
        """! @brief Move a list of files per the templates (the worker body)."""
        run_id = uuid.uuid4().hex[:12]
        with lock:
            job.update(running=True, cancel=False, done=0, total=len(rels), moved=0, skipped=0,
                       errors=[], dry_run=bool(dry_run), run_id=run_id)
        host.set_status(f"Reorganize: 0 / {len(rels)}")
        emptied = []
        try:
            # the whole plan first: a library sidecar follows its items from where they
            # are now, so no item may move before every target is known
            entries = plan(rels)
            with lock:
                job["total"] = len(entries)
            for i in range(0, len(entries), BATCH):
                if job["cancel"]:
                    break
                db = host.db()
                for entry in host.thread_manager.paced(entries[i:i + BATCH]):
                    if job["cancel"]:
                        break
                    with lock:
                        job["done"] += 1
                    if not entry["changed"]:
                        with lock:
                            job["skipped"] += 1
                        continue
                    if dry_run:
                        with lock:
                            job["moved"] += 1
                        continue
                    ok, err = core.move_file(entry["from"], entry["to"])
                    if ok:
                        db.execute("INSERT INTO reorganize_log(run_id, rel_from, rel_to, ts) VALUES(?,?,?,?)",
                                   (run_id, entry["from"], entry["to"], time.time()))
                        db.commit()
                        emptied.append(os.path.dirname(entry["from"]))
                        with lock:
                            job["moved"] += 1
                    else:
                        with lock:
                            job["errors"].append({"from": entry["from"], "to": entry["to"], "error": err})
                host.set_status(f"Reorganize: {job['done']} / {job['total']}")
            if not dry_run and emptied:
                _remove_empty_dirs(emptied)
        except Exception as e:
            log.error(f"reorganize run: {e}", exc_info=True)
            with lock:
                job["errors"].append({"from": "", "to": "", "error": str(e)})
        finally:
            with lock:
                job["running"] = False
                job["last_run"] = {"run_id": run_id, "ts": time.time(), "dry_run": bool(dry_run),
                                   "moved": job["moved"], "skipped": job["skipped"],
                                   "errors": len(job["errors"]), "total": job["total"],
                                   "cancelled": bool(job["cancel"])}
            host.set_status(f"Reorganize done: {job['moved']} moved, {job['skipped']} skipped"
                            + (" (dry run)" if dry_run else ""))

    def _claim():
        """! @brief Worker source: a queued run."""
        with lock:
            if job["running"] or not job["want"]:
                return None
            want = job["want"]
            job["want"] = None
            job["running"] = True
        return want

    def _handle(w):
        """! @brief Worker source: run the claimed job."""
        try:
            execute(w["rels"], w["dry_run"])
        finally:
            host.thread_manager.wake()

    host.on_startup(lambda: host.add_worker_source("reorganize", _claim, _handle, priority=4))

    def _status():
        with lock:
            return {k: (list(v) if isinstance(v, list) else v) for k, v in job.items()
                    if k not in ("want", "run_id")}

    def undo_last():
        """! @brief Reverse the last logged run: move each file back unless it moved again
        since or its old place is taken. @return (restored, skipped, run_id)."""
        db = host.db()
        r = db.execute("SELECT run_id FROM reorganize_log ORDER BY ts DESC LIMIT 1").fetchone()
        if not r:
            return 0, 0, None
        run_id = r[0]
        rows = db.execute("SELECT rel_from, rel_to FROM reorganize_log WHERE run_id=? ORDER BY ts DESC",
                          (run_id,)).fetchall()
        restored, skipped, emptied = 0, 0, []
        for rel_from, rel_to in rows:
            src = host.safe_path(host.media_dir, rel_to)
            dst = host.safe_path(host.media_dir, rel_from)
            if not src or not dst or not os.path.exists(src) or os.path.exists(dst):
                skipped += 1
                continue
            ok, _err = core.move_file(rel_to, rel_from)
            if ok:
                restored += 1
                emptied.append(os.path.dirname(rel_to))
            else:
                skipped += 1
        db.execute("DELETE FROM reorganize_log WHERE run_id=?", (run_id,))
        db.commit()
        _remove_empty_dirs(emptied)
        return restored, skipped, run_id

    # -- routes --------------------------------------------------------------------
    @host.route("/api/reorganize/preview", methods=["POST"], feature=FEATURE, level="read",
                admin=True)
    def api_preview():
        """! @brief {filenames? | library? | folder? | q?, limit?, templates?} -> {items: [{from, to, changed, reason?}]}.
        templates: {image, video, audio, book, libraries: {id: template}} (unsaved edits)."""
        body = request.get_json(silent=True) or {}
        try:
            limit = max(1, min(MAX_PREVIEW, int(body.get("limit") or MAX_PREVIEW)))
        except (TypeError, ValueError):
            limit = MAX_PREVIEW
        rels = select(body, limit=limit)
        items = plan(rels, override=body.get("templates"))
        return jsonify({"success": True, "items": items, "total": len(items),
                        "changed": sum(1 for i in items if i["changed"])})

    @host.route("/api/reorganize/run", methods=["POST"], feature=FEATURE, level="write",
                action="reorganize_run", fields=("library", "folder", "q", "dry_run"), admin=True)
    def api_run():
        """! @brief {filenames? | folder? | q?, dry_run} -> queue a run (sync=true runs inline)."""
        body = request.get_json(silent=True) or {}
        with lock:
            if job["running"] or job["want"]:
                return jsonify({"success": False, "error": tr("msg.a_run_is_already_in_progress")}), 409
        dry = body.get("dry_run")
        dry = bool(host.config.get("reorganize_dry_run_default", True)) if dry is None else bool(dry)
        rels = select(body)
        if not rels:
            return jsonify({"success": False, "error": host.core.t("errors.nothing_selected", None)}), 400
        if body.get("sync"):
            execute(rels, dry)
            return jsonify({"success": True, "queued": len(rels), "dry_run": dry, "status": _status()})
        with lock:
            job["want"] = {"rels": rels, "dry_run": dry}
            job.update(done=0, total=len(rels), moved=0, skipped=0, errors=[], dry_run=dry)
        host.thread_manager.wake()
        return jsonify({"success": True, "queued": len(rels), "dry_run": dry})

    @host.route("/api/reorganize/status", methods=["GET"], feature=FEATURE, level="read",
                admin=True)
    def api_status():
        """! @brief {running, done, total, moved, skipped, errors, last_run, dry_run}."""
        return jsonify(dict(_status(), success=True))

    # -- Reorganize selected: the button for every front end, the desktop's dialog ------------
    T = lambda k, **p: host.core.t("reorganize.ui." + k, None, **p)

    def selection_view():
        names = ui.arg_list(request.args, "filenames")
        st = _status()
        if st.get("running"):
            return {"view": {"busy": True, "disabled": ["move"],
                             "progress": {"done": st.get("done") or 0, "total": st.get("total") or 0},
                             "lines": [T("running", done=st.get("done", 0), total=st.get("total", 0),
                                         moved=st.get("moved", 0), skipped=st.get("skipped", 0))]}}
        items = plan(select({"filenames": names}, limit=MAX_PREVIEW))
        moving = [i for i in items if i["changed"]]
        if not moving:
            return {"view": {"lines": [T("in_place")], "disabled": ["move"]}}
        return {"view": {"lines": [T("move_confirm", n=len(moving), total=len(names))],
                         "table": {"head": ["", ""], "rows": [[i["from"], i["to"]] for i in moving[:200]]}}}

    def selection_run(body):
        names = list((body or {}).get("filenames") or [])
        rels = select({"filenames": names})
        with lock:
            if job["running"] or job["want"]:
                return {"success": False, "error": tr("msg.a_run_is_already_in_progress")}
            job["want"] = {"rels": rels, "dry_run": False}
            job.update(done=0, total=len(rels), moved=0, skipped=0, errors=[], dry_run=False)
        host.thread_manager.wake()
        return {"success": True, "relist": True, "message": T("reorganizing", n=len(rels))}
    # the desktop app's preview and run (the page asks with a sample: reorganize.js)
    host.add_panel("reorganize_selection", T("bulk"), place="dialog", feature=FEATURE, level="write",
                   blocks=[ui.status(selection_view, poll=1),
                           ui.form("go", [], actions=[ui.action("move", T("run"), run=selection_run,
                                                                variant="primary")])])
    host.add_button("gallery_bulk", "reorganize_selection", T("bulk"), needs="selection", feature=FEATURE,
                    title=T("bulk_title"), web_call="reorganizeSelected()", desktop="reorganize_selection")

    @host.route("/api/reorganize/cancel", methods=["POST"], feature=FEATURE, level="write",
                admin=True)
    def api_cancel():
        """! @brief Stop the running (or queued) run after the current file."""
        with lock:
            job["cancel"] = True
            job["want"] = None
        return jsonify({"success": True})

    @host.route("/api/reorganize/undo", methods=["POST"], feature=FEATURE, level="write",
                action="reorganize_undo", admin=True)
    def api_undo():
        """! @brief Move the files of the last run back where they came from."""
        with lock:
            if job["running"]:
                return jsonify({"success": False, "error": tr("msg.a_run_is_in_progress")}), 409
        restored, skipped, run_id = undo_last()
        if run_id is None:
            return jsonify({"success": False, "error": tr("msg.nothing_to_undo")}), 404
        return jsonify({"success": True, "run_id": run_id, "restored": restored, "skipped": skipped})

    @host.route("/api/reorganize/tokens", methods=["GET"], feature=FEATURE, level="read")
    def api_tokens():
        """! @brief The tokens / filters the template language knows and the current templates."""
        return jsonify({"success": True, "tokens": list(tpl.TOKENS), "filters": list(tpl.FILTERS),
                        "kinds": list(_KINDS),
                        "templates": {k: _template_for(k) for k in _KINDS},
                        "defaults": dict(_DEFAULT_TEMPLATES),
                        "libraries": _libraries(),
                        "library_templates": {lib["id"]: _library_template(lib["id"])
                                              for lib in _libraries() if lib["id"] != PHOTOS},
                        "library_defaults": dict(_DEFAULT_LIBRARY_TEMPLATES),
                        "dry_run_default": bool(host.config.get("reorganize_dry_run_default", True))})

    # -- Settings -> Reorganize: templates, examples, scope, preview / run / undo ----------------
    #    (declared: every front end draws it; the templates save with the form's Save)
    def scope_body(v):
        """! @brief The run form's scope -> select()'s body."""
        sc = str((v or {}).get("scope") or "all")
        if sc == "folder":
            return {"folder": str(v.get("folder") or "")}
        if sc == "search":
            return {"q": str(v.get("q") or ""), "folder": ""}
        return {"library": sc[4:]} if sc.startswith("lib:") else {}

    def template_fields(values=None, changed=None):
        """! @brief One template field per library (relative to its folder), then per kind of
        "Photos and other files", with the saved values."""
        libs = _libraries()
        fields, vals = [], {}
        for lib in libs:
            if lib["id"] == PHOTOS:
                continue
            fields.append(ui.field("lib_" + lib["id"], T("library_template", library=lib["label"]),
                                   placeholder=T("library_off"), group=T("libraries"),
                                   help=None if vals else T("libraries_help")))
            vals["lib_" + lib["id"]] = _library_template(lib["id"])
        photos = next((lib["label"] for lib in libs if lib["id"] == PHOTOS), T("library_photos"))
        for k in _KINDS:
            fields.append(ui.field("tpl_" + k, T("template", kind=host.core.t(f"reorganize.ui.kind.{k}", k)),
                                   group=photos))
            vals["tpl_" + k] = _template_for(k)
        return {"fields": fields, "values": vals}

    def save_templates(body):
        for k in _KINDS:
            if "tpl_" + k in body:
                host.set_config(f"reorganize_template_{k}", str(body["tpl_" + k] or ""), save=False)
        libs = dict(host.config.get("reorganize_library_templates") or {})
        libs.update({k[4:]: str(v or "") for k, v in body.items() if k.startswith("lib_")})
        host.set_config("reorganize_library_templates", libs)
        return {"success": True, "message": host.core.t("common.saved", "Saved")}

    def default_templates(body):
        vals = {"tpl_" + k: _DEFAULT_TEMPLATES[k] for k in _KINDS}
        vals.update({"lib_" + i: t for i, t in _DEFAULT_LIBRARY_TEMPLATES.items()})
        return {"success": True, "form": {"id": "templates", "values": vals}}

    def pane_view():
        """! @brief The template language, a few example moves, the scopes, the last run."""
        st = _status()
        errs = st.get("errors") or []
        if st.get("running"):
            line = T("running_dry" if st.get("dry_run") else "running", done=st.get("done", 0),
                     total=st.get("total", 0), moved=st.get("moved", 0), skipped=st.get("skipped", 0))
            line += T("n_errors", n=len(errs)) if errs else ""
        else:
            last = st.get("last_run")
            line = (T("last_dry" if last.get("dry_run") else "last", moved=last.get("moved", 0),
                      skipped=last.get("skipped", 0), errors=last.get("errors", 0))
                    + (T("cancelled") if last.get("cancelled") else "")) if last else T("no_run")
            if errs:
                line += " - " + "; ".join(f"{e.get('from')}: {e.get('error')}" for e in errs[:3])
        examples = [{"text": f"{i['from']} -> {i['to']}" + (f" ({i['reason']})" if i.get("reason") else ""),
                     "tone": None if i["changed"] else "muted"} for i in plan(select({}, limit=3))]
        scopes = [[f"lib:{lib['id']}", T("scope_one_library", library=lib["label"])] for lib in _libraries()]
        scopes += [["all", T("scope_library")], ["folder", T("scope_folder")], ["search", T("scope_search")]]
        return {"note": T("help", tokens=" ".join("{%s}" % t for t in tpl.TOKENS),
                          filters=" ".join("|" + f for f in tpl.FILTERS), name="{name}", ext="{ext}"),
                "sections": [{"title": T("example"), "open": True,
                              "view": {"list": examples or [{"text": T("no_files")}]}}],
                "lines": [line], "busy": bool(st.get("running")),
                "progress": {"done": st.get("done") or 0, "total": st.get("total") or 0} if st.get("running") else None,
                "disabled": [] if st.get("running") else ["cancel"],
                "options": {"scopes": scopes},
                "forms": {"run": {"values": {"dry_run": bool(host.config.get("reorganize_dry_run_default", True))}}}}

    def preview_run(body):
        items = plan(select(scope_body(body), limit=MAX_PREVIEW))
        changed = sum(1 for i in items if i["changed"])
        head = T("would_move", n=changed, total=len(items)) + (T("first_500") if len(items) >= MAX_PREVIEW else "")
        return {"success": True, "view": {"lines": [head], "table": {"rows": [
            {"cells": ["!" if i.get("reason") == "collision" else ("*" if i["changed"] else "="), i["from"],
                       i["to"] + (f" ({i['reason']})" if i.get("reason") else "")],
             "tone": None if i["changed"] else "muted"} for i in items]}}}

    def start_run(body):
        rels = select(scope_body(body))
        if not rels:
            return {"success": False, "error": host.core.t("errors.nothing_selected", None)}
        dry = bool(body.get("dry_run"))
        with lock:
            if job["running"] or job["want"]:
                return {"success": False, "error": tr("msg.a_run_is_already_in_progress")}
            job["want"] = {"rels": rels, "dry_run": dry}
            job.update(done=0, total=len(rels), moved=0, skipped=0, errors=[], dry_run=dry)
        host.thread_manager.wake()
        return {"success": True, "relist": not dry}

    def undo_run(body):
        with lock:
            if job["running"]:
                return {"success": False, "error": tr("msg.a_run_is_in_progress")}
        restored, skipped, run_id = undo_last()
        if run_id is None:
            return {"success": False, "error": tr("msg.nothing_to_undo")}
        return {"success": True, "relist": True, "message": T("restored", n=restored, skipped=skipped)}

    host.add_panel("reorganize_pane", T("title"), place="settings:" + TAB, feature=FEATURE, order=-1, blocks=[
        ui.status(pane_view, id="pane", poll=1),
        ui.form("templates", [], fields_url=template_fields,
                actions=[ui.action("save", host.core.t("common.save", "Save"), run=save_templates, variant="primary"),
                         ui.action("defaults", T("reset"), run=default_templates, variant="neutral")]),
        ui.form("run", [ui.field("scope", T("scope"), "select", options_from="scopes", default="all"),
                        ui.field("folder", T("scope_folder"), show=[["scope", ["folder"]]]),
                        ui.field("q", T("scope_search"), show=[["scope", ["search"]]]),
                        ui.field("dry_run", T("dry_run"), "toggle")],
                actions=[ui.action("preview", T("preview"), run=preview_run, level="read"),
                         ui.action("run", T("run"), run=start_run, variant="primary", confirm=T("run_confirm")),
                         ui.action("cancel", host.core.t("common.cancel", "Cancel"), url="/api/reorganize/cancel",
                                   variant="neutral"),
                         ui.action("undo", T("undo"), run=undo_run, variant="warn", confirm=T("undo_confirm"))]),
    ])

    host.provide_service("reorganize", {"plan": plan, "select": select, "render": tpl.render,
                                        "target_for": target_for, "undo_last": undo_last,
                                        "context": context})
    host.add_asset("reorganize.js")
    log.info("reorganize module registered")
