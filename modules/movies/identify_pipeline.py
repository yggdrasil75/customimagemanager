"""! @file
@brief The movie identify pipeline: find out which movie each file of the movies
section is, gather what the metadata sources know about it and file it the Plex way.

Steps (task_pipeline steps of the "movie_identify" pipeline, edited in Settings ->
Pipeline; without the task_pipeline module the default steps run in order):

  movies.id_load      the file, its folder, its .nfo and the evidence they give: the
                      .nfo's title / year / ids, the folder and file names as release
                      names (quality, codec and group tags stripped) (locked)
  movies.id_lookup    every movie source (metasrc kind "movie": TMDb, Wikidata...) is
                      asked by id and by each distinct title; the candidate that fits
                      the evidence best wins (identify.score), and only above the
                      step's minimum score
  movies.id_details   the winner's details (cast with roles, crew, genres, plot, rating,
                      runtime, studios, ids, artwork); genres to the tagging module
  movies.id_nfo       a Kodi / Plex .nfo beside the movie (video_metadata.build_nfo)
  movies.id_art       poster and fanart downloaded beside it when missing
  movies.id_organize  the movie renamed to "Title (Year)/Title (Year).ext" with its parts,
                      subtitles, .nfo, art and extras (host.core.move_file for library
                      files), only on a confident match; or only reported
  movies.id_index     the movies row read again (locked)

An item whose .nfo says <lockdata>true</lockdata> (the Movie editor's Lock) is left
alone unless the run forces it (the editor's Re-identify). The editor (editor.py) uses
the same functions for a manual save and a picked candidate.
"""
import os
import tempfile
import urllib.parse

from . import identify, movie_import

PID = "movie_identify"
## @brief Keys of the metasrc movie fields the .nfo and the editor carry.
FIELD_KEYS = ("title", "originaltitle", "sorttitle", "year", "plot", "tagline", "genres", "runtime",
              "rating", "mpaa", "premiered", "studios", "directors", "writers", "countries",
              "actors", "ids", "poster", "fanart", "lockdata")
_ART_EXTS = (".jpg", ".jpeg", ".png", ".webp")

# set by register(): the movies module's helpers
CTX = {}
_registered = [False]      # the pipeline is on the task_pipeline service


def _host():
    """! @brief The host register() kept."""
    return CTX["host"]


def _listdir(abs_dir):
    """! @brief The sorted names in a folder, [] when it cannot be read."""
    try:
        return sorted(os.listdir(abs_dir))
    except OSError:
        return []


def _read_text(abs_path):
    """! @brief A text file's contents, "" when it cannot be read."""
    try:
        with open(abs_path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def write_text(abs_path, text):
    """! @brief Write a text file atomically (a temporary file beside it, then replace)."""
    folder = os.path.dirname(abs_path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".nfo-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, abs_path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _rel_join(*parts):
    """! @brief Join library path parts with "/", skipping empty ones."""
    return "/".join(p.strip("/") for p in parts if p and p.strip("/"))


# -- the item --------------------------------------------------------------------------
def load_item(it):
    """! @brief Fill an item {"rel"} with what the file and its folder say (see the
    movies.id_load step). Sets it["_stop"] for a file that is not a movie."""
    host = _host()
    it.setdefault("log", [])
    rel = it["rel"]
    ap = host.safe_path(host.media_dir, rel)
    if not ap or not os.path.exists(ap):
        it["_stop"] = "missing"
        return it
    info, base = CTX["movie_of"](rel)
    if info is None:
        it["_stop"] = "not a movie of the Movies section"
        return it
    if info["extra"]:
        it["_stop"] = "an extra"
        return it
    base_rel = base.rstrip("/")
    folder_rel = _rel_join(base_rel, info["folder"]) if info["folder"] else base_rel
    folder_abs = host.safe_path(host.media_dir, folder_rel) if folder_rel else host.media_dir
    names = _listdir(folder_abs)
    prefix = movie_import.part_free_stem(info["stem"])
    sc = movie_import.sidecars(names, prefix, in_folder=bool(info["folder"]), image_exts=CTX["image_exts"]())
    vm = CTX["vm"]
    nfo_rel = _rel_join(folder_rel, sc["nfo"]) if sc["nfo"] else None
    nfo = vm.parse_nfo(_read_text(os.path.join(folder_abs, sc["nfo"])), roots=("movie",)) if sc["nfo"] else {}
    hints, ids = [], {}
    if nfo.get("title"):
        hints.append({"title": nfo["title"], "year": nfo.get("year"), "src": "nfo"})
        if nfo.get("originaltitle"):
            hints.append({"title": nfo["originaltitle"], "year": nfo.get("year"), "src": "nfo"})
    for src, name in (("folder", info["folder"]), ("file", prefix)):
        if not name:
            continue
        c = identify.clean_release_name(name)
        ids.update({k: v for k, v in c["ids"].items() if k not in ids})
        if c["title"]:
            hints.append({"title": c["title"], "year": c["year"], "src": src})
    for k, v in (nfo.get("ids") or {}).items():
        if k in ("imdb", "tmdb", "wikidata", "tvdb") and v:
            ids[k] = str(v)
    it.update(abs=ap, info=info, base=base_rel, folder_rel=folder_rel, folder_abs=folder_abs,
              names=names, prefix=prefix, sidecars=sc, nfo=nfo, nfo_rel=nfo_rel, hints=hints, ids=ids)
    if nfo.get("lockdata") and not it.get("force"):
        it["_stop"] = "locked"
        it["log"].append("locked: the .nfo says lockdata, left alone")
    return it


def current_fields(it):
    """! @brief The item's movie fields as its .nfo has them (the file name's otherwise)."""
    nfo = it.get("nfo") or {}
    out = {k: nfo.get(k) for k in FIELD_KEYS if k in nfo}
    out.setdefault("title", "")
    if not out.get("title") and it.get("hints"):
        out["title"] = it["hints"][0]["title"]
        out["year"] = it["hints"][0].get("year")
    out["ids"] = dict(it.get("ids") or {})
    out["edition"] = (it.get("info") or {}).get("edition") or ""
    return out


# -- lookup ------------------------------------------------------------------------------
def _queries(it, q=None, ids=None):
    """! @brief The searches for an item: by id, then one per distinct hint title; a typed
    query (the editor's) replaces the hints."""
    base = {"rel_path": it.get("rel"), "abs_path": it.get("abs"), "current": current_fields(it)}
    out = []
    ids = dict(it.get("ids") or {}) if ids is None else ids
    first = (it.get("hints") or [{}])[0]
    if ids.get("imdb") or ids.get("tmdb") or ids.get("wikidata"):
        out.append({**base, "title": first.get("title") or "", "year": first.get("year"),
                    "imdb": ids.get("imdb") or "", "tmdb": ids.get("tmdb") or "",
                    "wikidata": ids.get("wikidata") or "", "ids": ids, "q": first.get("title") or ""})
    if q:
        c = identify.clean_release_name(q)
        out.append({**base, "title": c["title"] or q, "year": c["year"], "ids": {}, "q": q})
    else:
        for h in identify.distinct_titles(it.get("hints")):
            out.append({**base, "title": h["title"], "year": h.get("year"), "ids": {}, "q": h["title"]})
    return out


def candidates(it, q=None, ids=None, per_source=5, stop_at=None):
    """! @brief Every movie source's candidates for an item, scored against its evidence
    (best first): [{"score", "source", "source_label", "id", "title", "subtitle", "thumb",
    "fields"}]. A typed query or id (the editor's) is evidence too.
    @param stop_at  stop asking once a candidate scores this much (the pipeline: 1.0)."""
    reg = _host().get_service("metasrc")
    if reg is None or not hasattr(reg, "for_kind"):
        return []
    hints = list(it.get("hints") or [])
    if q:
        c = identify.clean_release_name(q)
        hints = [{"title": c["title"] or q, "year": c["year"], "src": "query"}] + hints
    want_ids = dict(it.get("ids") or {}) if ids is None else ids
    out, seen = [], set()
    for s in reg.for_kind("movie"):
        if not reg.available(s):
            continue
        for query in _queries(it, q=q, ids=want_ids):
            try:
                cands = s["search"](dict(query)) or []
            except Exception as e:
                it.setdefault("log", []).append(f"lookup {s['id']}: {e}")
                continue
            for c in cands[:per_source]:
                key = (s["id"], str(c.get("id")))
                if key in seen:
                    continue
                seen.add(key)
                fields = dict(c.get("fields") or {})
                out.append({"score": identify.score(hints, want_ids, fields), "source": s["id"],
                            "source_label": s.get("label") or s["id"], "id": c.get("id"),
                            "title": c.get("title") or fields.get("title") or "",
                            "subtitle": c.get("subtitle") or "", "thumb": c.get("thumb"),
                            "fields": fields})
            if stop_at is not None and out and max(x["score"] for x in out) >= stop_at:
                return sorted(out, key=lambda x: -x["score"])
    return sorted(out, key=lambda x: -x["score"])


def details(source_id, cand_id, fields):
    """! @brief A candidate's fields with its source's detail (cast, crew...)."""
    reg = _host().get_service("metasrc")
    if reg is None:
        return dict(fields or {})
    return reg.with_detail(reg.get(source_id), cand_id, fields)


def merged(it, fields, keep_nfo=False):
    """! @brief The .nfo's fields with the match's on top (keep_nfo: the .nfo's win where set)."""
    base = {k: v for k, v in (it.get("nfo") or {}).items() if k in FIELD_KEYS and v not in (None, "", [], {})}
    new = {k: v for k, v in (fields or {}).items() if k in FIELD_KEYS and v not in (None, "", [], {})}
    out = {**new, **base} if keep_nfo else {**base, **new}
    ids = dict((it.get("nfo") or {}).get("ids") or {})
    ids.update({k: v for k, v in (it.get("ids") or {}).items() if v})
    ids.update({k: v for k, v in ((fields or {}).get("ids") or {}).items() if v})
    out["ids"] = ids
    return out


# -- writing --------------------------------------------------------------------------------
def nfo_target(it):
    """! @brief (rel, abs) of the movie's .nfo: the one it has, else <stem>.nfo beside it."""
    host = _host()
    rel = it.get("nfo_rel") or _rel_join(os.path.dirname(it["rel"]), it["prefix"] + ".nfo")
    return rel, host.safe_path(host.media_dir, rel)


def write_nfo(it, fields):
    """! @brief Write the item's .nfo from movie fields. @return the .nfo's rel."""
    rel, ap = nfo_target(it)
    write_text(ap, CTX["vm"].build_nfo("movie", fields))
    it["nfo_rel"] = rel
    return rel


def _art_ext(url):
    """! @brief The extension to save a downloaded image URL with (.jpg unless it names a known one)."""
    ext = os.path.splitext(urllib.parse.urlparse(str(url or "")).path)[1].lower()
    return ".jpg" if ext in ("", ".jpeg") or ext not in _ART_EXTS else ext


def art_name(it, kind, ext):
    """! @brief The file name a poster / fanart takes: poster.jpg in a movie folder,
    <stem>-poster.jpg beside a loose movie."""
    return f"{kind}{ext}" if it["info"]["folder"] else f"{it['prefix']}-{kind}{ext}"


def index_side(rel):
    """! @brief Let the core index a picture written beside a movie (it is a library file)."""
    try:
        _host().core.index_file(rel, force=True)
    except Exception as e:
        _host().logger.warning(f"movies identify: index {rel}: {e}")


def fetch_art(it, fields, kinds=("poster", "fanart"), overwrite=False):
    """! @brief Download the match's poster / fanart beside the movie when it has none
    (or always with overwrite). @return the names written."""
    host, vm, got = _host(), CTX["vm"], []
    for kind in kinds:
        url = fields.get(kind)
        if not url or (it["sidecars"].get(kind) and not overwrite):
            continue
        name = art_name(it, kind, _art_ext(url))
        rel = _rel_join(os.path.dirname(it["rel"]) if not it["info"]["folder"] else it["folder_rel"], name)
        ap = host.safe_path(host.media_dir, rel)
        if ap and vm.download_image(url, ap):
            index_side(rel)
            it["sidecars"][kind] = name
            got.append(name)
    return got


def plan_moves(it, title, year):
    """! @brief [(src_rel, dst_rel)] that file the movie as Title (Year)/Title (Year).ext:
    the movie, its parts and sidecars, and, for a movie with a folder of its own, all of
    that folder (extras folders keep their names). [] when it is filed so already."""
    info = it["info"]
    new_base = identify.plex_name(title, year, info.get("edition"))
    new_folder = _rel_join(it["base"], new_base)
    own_dir = os.path.dirname(it["rel"])
    old_prefixes = [it["prefix"], info["folder"]] if info["folder"] else [it["prefix"]]
    host = _host()
    moves = []
    if info["folder"]:
        # the folder is the movie's own only when every video at its top level is a part of it
        vids = [n for n in it["names"] if host.media.is_video(n)]
        own = all(identify.renamed(n, old_prefixes, new_base) is not None for n in vids)
        for root, dirs, files in os.walk(it["folder_abs"]):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            sub = os.path.relpath(root, it["folder_abs"]).replace(os.sep, "/")
            for n in files:
                if n.startswith("."):
                    continue
                if sub == ".":
                    nn = identify.renamed(n, old_prefixes, new_base)
                    if nn is None and not own:
                        continue
                    moves.append((_rel_join(it["folder_rel"], n), _rel_join(new_folder, nn or n)))
                elif own:
                    moves.append((_rel_join(it["folder_rel"], sub, n), _rel_join(new_folder, sub, n)))
    else:
        for n in _listdir(host.safe_path(host.media_dir, own_dir) if own_dir else host.media_dir):
            nn = identify.renamed(n, old_prefixes, new_base)
            if nn is not None:
                moves.append((_rel_join(own_dir, n), _rel_join(new_folder, nn)))
    return [(a, b) for a, b in moves if a != b]


def apply_moves(it, moves):
    """! @brief Carry out plan_moves: sidecars first, then pictures, the movie's videos
    last (each move_file re-reads the folder). Library files go through
    host.core.move_file so rows, albums and module tables follow; .nfo / subtitles /
    other files are moved as they are. @return (moved, [errors])."""
    host = _host()
    media = host.media
    for src, dst in moves:
        dp = host.safe_path(host.media_dir, dst)
        if not dp:
            return 0, [f"{dst}: rejected target"]
        if os.path.exists(dp) and os.path.normcase(dp) != os.path.normcase(host.safe_path(host.media_dir, src) or ""):
            return 0, [f"{dst}: target exists"]

    def rank(m):
        """! @brief Move order of a folder's files: videos first, then library files, then the rest."""
        name = m[0]
        return 2 if media.is_video(name) else (1 if media.is_library_file(name) else 0)
    moved, errors, new_rel = 0, [], None
    for src, dst in sorted(moves, key=rank):
        sp, dp = host.safe_path(host.media_dir, src), host.safe_path(host.media_dir, dst)
        if not sp or not os.path.exists(sp):
            if dp and os.path.exists(dp):
                moved += 1                        # it went along with its file (a sidecar)
            continue
        if media.is_library_file(src):
            ok, err = host.core.move_file(src, dst)
        else:
            try:
                os.makedirs(os.path.dirname(dp), exist_ok=True)
                os.replace(sp, dp)
                ok, err = True, ""
            except OSError as e:
                ok, err = False, str(e)
        if ok:
            moved += 1
            if src == it["rel"]:
                new_rel = dst
        else:
            errors.append(f"{src}: {err}")
    if new_rel:
        it["rel"], it["abs"] = new_rel, host.safe_path(host.media_dir, new_rel)
        old_nfo = it.get("nfo_rel")
        it["nfo_rel"] = dict(moves).get(old_nfo, old_nfo)
    if it["info"]["folder"]:
        for root, _dirs, _files in sorted(os.walk(it["folder_abs"]), key=lambda t: -len(t[0])):
            try:
                os.rmdir(root)                    # what the move emptied
            except OSError:
                pass
    return moved, errors


def reindex(it):
    """! @brief The movie's rows read again (its folder's, so parts and extras follow)."""
    host = _host()
    ap = host.safe_path(host.media_dir, it["rel"])
    if ap and os.path.exists(ap):
        CTX["upsert"](it["rel"], ap, force=True)
        folder = os.path.dirname(it["rel"])
        CTX["refresh_folder"](folder)


def hand_tags(rel, fields):
    """! @brief The match's genres to the tagging service (skipped while it is off)."""
    host = _host()
    reg, tg = host.get_service("metasrc"), host.get_service("tagging")
    tags = fields.get("tags") or ({"genre": list(fields["genres"])} if fields.get("genres") else None)
    if reg is None or tg is None or not tags or not hasattr(reg, "apply_tags"):
        return
    try:
        res = reg.apply_tags(tg, rel, tags)
    except Exception as e:
        res = {"success": False, "error": str(e)}
    if res and not res.get("success"):
        host.logger.warning(f"movies identify: tags for {rel}: {res.get('error')}")


# -- steps ------------------------------------------------------------------------------------
def step_load(items, o, env):
    """! @brief Step: read each movie's names, folder and .nfo into the item."""
    for it in items:
        load_item(it)


def step_lookup(items, o, env):
    """! @brief Step: find the best scored match per movie; stop the ones below the minimum score."""
    floor = float(o.get("min_score") or 0.6)
    for it in items:
        forced = it.get("pick")
        if forced:                                # the editor's picked candidate
            it["match"] = dict(forced, score=1.0)
            it["log"].append(f"lookup: picked {forced.get('source')} {forced.get('id')}")
            continue
        found = candidates(it, per_source=int(o.get("per_source") or 5), stop_at=1.0)
        best = found[0] if found else None
        if best is None or best["score"] < floor:
            it["_stop"] = "no confident match"
            it["log"].append("lookup: no confident match" + (
                f" (best {best['title']!r}, {best['score']:.2f})" if best else ""))
            continue
        it["match"] = best
        it["log"].append(f"lookup: {best['title']!r} from {best['source']} ({best['score']:.2f})")


def step_details(items, o, env):
    """! @brief Step: the match's full fields from its source."""
    for it in items:
        m = it["match"]
        try:
            fields = details(m["source"], m.get("id"), m.get("fields"))
        except Exception as e:
            it["log"].append(f"details: {e}")
            fields = dict(m.get("fields") or {})
        it["fields"] = merged(it, fields, keep_nfo=bool(o.get("keep_nfo")))
        hand_tags(it["rel"], fields)
        it["log"].append("details: " + ", ".join(k for k in ("actors", "directors", "genres", "plot")
                                                 if it["fields"].get(k)))


def step_nfo(items, o, env):
    """! @brief Step: write the movie's .nfo from the fields."""
    for it in items:
        try:
            it["log"].append("nfo: " + write_nfo(it, it["fields"]))
        except (OSError, ValueError) as e:
            it["log"].append(f"nfo: {e}")


def step_art(items, o, env):
    """! @brief Step: download the poster / fanart the movie lacks (all of them with overwrite)."""
    kinds = [k for k in ("poster", "fanart") if o.get(k, True)]
    for it in items:
        got = fetch_art(it, it["fields"], kinds, overwrite=bool(o.get("overwrite")))
        if got:
            it["log"].append("art: " + ", ".join(got))


def organize(it, fields, mode="move", floor=0.85):
    """! @brief File a matched movie under its Plex name (mode "move"), or only say where
    it would go ("report"). A match under `floor`, or a year that disagrees with the
    file's, keeps the name. @return the log line."""
    score = (it.get("match") or {}).get("score", 1.0)
    title, year = fields.get("title"), str(fields.get("year") or "")[:4]
    if not title or not year.isdigit():
        return "organize: no title / year"
    if score < floor or (score < 1.0 and not identify.years_agree(it.get("hints"), fields)):
        return f"organize: weak match ({score:.2f}), name kept"
    moves = plan_moves(it, title, int(year))
    if not moves:
        return "organize: in place"
    if mode != "move":
        return "organize (report): " + "; ".join(f"{a} -> {b}" for a, b in moves)
    moved, errors = apply_moves(it, moves)
    return f"organize: {moved} moved" + (" (" + "; ".join(errors) + ")" if errors else "") + f" -> {it['rel']}"


def step_organize(items, o, env):
    """! @brief Step: rename the movie to Title (Year) with its sidecars, or only report it."""
    for it in items:
        mode = it.get("organize") or o.get("mode") or "move"
        if mode == "off":
            continue
        try:
            it["log"].append(organize(it, it["fields"], mode, float(o.get("min_score") or 0.85)))
        except OSError as e:
            it["log"].append(f"organize: {e}")


def step_index(items, o, env):
    """! @brief Step: reindex the movie's row."""
    for it in items:
        try:
            reindex(it)
        except Exception as e:
            it["log"].append(f"index: {e}")


def _metasrc_status(env=None):
    """! @brief Can the lookup step run: the metasrc module is on and has a movie source."""
    reg = _host().get_service("metasrc")
    if reg is None or not hasattr(reg, "for_kind"):
        return {"ok": False, "reason": "the metadata sources module is off"}
    if not any(reg.available(s) for s in reg.for_kind("movie")):
        return {"ok": False, "reason": "no movie metadata source is on"}
    return {"ok": True}


STEPS = [
    {"id": "movies.id_load", "label": "Read the file", "locked": True, "run": step_load,
     "summary": "The file, its folder and its .nfo; release names cleaned of quality, codec and "
                "group tags. A locked .nfo (lockdata) stops here."},
    {"id": "movies.id_lookup", "label": "Identify", "run": step_lookup, "status": _metasrc_status,
     "summary": "Ask the movie sources by id and by title; the candidate that best fits the .nfo, "
                "folder, file name and year wins, only above the minimum score.",
     "options": [{"key": "min_score", "label": "Minimum match score (0-1)", "kind": "number", "default": 0.6},
                 {"key": "per_source", "label": "Candidates per source", "kind": "number", "default": 5}]},
    {"id": "movies.id_details", "label": "Details", "run": step_details,
     "summary": "Cast with roles, crew, genres, plot, rating, runtime, studios, ids and artwork of "
                "the match; genres also as genre tags.",
     "options": [{"key": "keep_nfo", "label": "Keep what the .nfo already says", "kind": "toggle",
                  "default": False}]},
    {"id": "movies.id_nfo", "label": "Write .nfo", "run": step_nfo,
     "summary": "A Kodi / Plex .nfo beside the movie."},
    {"id": "movies.id_art", "label": "Poster and fanart", "run": step_art,
     "summary": "Download the poster and fanart beside the movie when it has none.",
     "options": [{"key": "poster", "label": "Poster", "kind": "toggle", "default": True},
                 {"key": "fanart", "label": "Fanart", "kind": "toggle", "default": True},
                 {"key": "overwrite", "label": "Replace existing art", "kind": "toggle", "default": False}]},
    {"id": "movies.id_organize", "label": "Rename to Title (Year)", "run": step_organize,
     "summary": "Rename the movie, its parts, subtitles, .nfo, art and extras to "
                "Title (Year)/Title (Year).ext on a confident match.",
     "options": [{"key": "mode", "label": "Mode", "kind": "select", "default": "move",
                  "choices": [{"value": "move", "label": "Rename"},
                              {"value": "report", "label": "Only report"},
                              {"value": "off", "label": "Off"}]},
                 {"key": "min_score", "label": "Minimum match score to rename (0-1)", "kind": "number",
                  "default": 0.85}]},
    {"id": "movies.id_index", "label": "Index", "locked": True, "run": step_index,
     "summary": "The Movies tab's row read again."},
]
DEFAULT = [s["id"] for s in STEPS]


def run(items):
    """! @brief Run the pipeline over [{"rel", "organize"?, "force"?, "pick"?}] (changed in
    place: rel follows a rename, log says what happened)."""
    host = _host()
    svc = host.get_service("task_pipeline")
    for it in items:
        it.setdefault("log", [])
    if svc and _registered[0]:
        return svc["run"](PID, items, {})
    for st in STEPS:                       # no task_pipeline module: the default, in order
        stat = st.get("status", lambda env=None: {"ok": True})()
        batch = [it for it in items if not it.get("_stop")]
        if batch and stat.get("ok"):
            opts = {o["key"]: o.get("default") for o in st.get("options") or []}
            try:
                st["run"](batch, opts, {})
            except Exception as e:
                host.logger.error(f"movie identify {st['id']}: {e}")
    return {"pipeline": PID}


def register_pipeline(host):
    """! @brief The steps on the task_pipeline service (its module may load after this one)."""
    def _do():
        """! @brief Put the steps and the pipeline on the task_pipeline service."""
        svc = host.get_service("task_pipeline")
        if not svc:
            return
        for s in STEPS:
            svc["register_step"]({**s, "module_id": "movies"})
        svc["register_pipeline"](PID, label="Movie identify", steps=DEFAULT, module_id="movies",
                                 summary="Which movie each file is: look it up by its .nfo, folder "
                                         "and name, gather cast and details, write the .nfo and art, "
                                         "and rename it to Title (Year).")
        _registered[0] = True
    _do()
    if not _registered[0]:
        host.on_startup(_do)
