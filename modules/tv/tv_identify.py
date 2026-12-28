"""! @file
@brief TV identify pipeline: which show and episode a file of the tv section is, the
metadata that goes with it, and the file name Plex expects.

Steps (task_pipeline steps of the "tv_identify" pipeline, edited in Settings ->
Pipeline; without the task_pipeline module the default steps run in order):

  tv.id_load      parse the path: show folder, season folder, episode marker, release
                  names ("Dark.Matter.2015.S01E03.1080p.WEB-DL-GRP.mkv"), ids in the
                  folder name ("{tvdb-123}"), the tvshow.nfo / episode .nfo (locked)
  tv.id_show      find the show on the metadata sources ("tv" kind of metasrc), once
                  per show folder: candidates are scored on the normalised title (and
                  alternative titles), the year and the external ids; a near tie is
                  broken by how many of the folder's episode titles each candidate's
                  episode list has. Below the minimum score the files are left alone.
  tv.id_episode   the episode's title, air date, plot, guests, directors, writers, still
  tv.id_rename    move into <Show (Year)>/Season NN/<Show (Year)> - sNNeMM - Title.ext
                  with the episode's sidecars (host.core.move_file); a show folder left
                  without videos has its own files moved after it
  tv.id_nfo       write tvshow.nfo and the episode .nfo (video_metadata build_nfo)
  tv.id_art       poster, fanart, season posters and episode thumbs that are missing
  tv.id_index     the tv tables' rows (locked, runs for every file)

With env {"report": True} nothing is written: each file's log says what would be done.
A show or episode whose .nfo has <lockdata>true</lockdata> is left alone unless env
{"force": True} (a Re-identify the user asked for); env {"force_show": {"source", "id"}}
takes that show without a search (the user picked it from the candidates).
An existing tvshow.nfo is trusted for ids only when its title agrees with the show the
names give, and when the file names and their folder name different shows the file names
lead: a wrong earlier match ("Twilight of the Dark Matter" for "Dark Matter") is not
carried on.

/api/tv/identify runs it in the background on the selected files or the whole section;
/api/tv/identify/status is its progress and report. The tv kind of metasrc (the Lookup
dialog) reads and writes through the same helpers (register_kind).
"""
import os
import re
import threading
import time
import unicodedata
from difflib import SequenceMatcher

from flask import request, jsonify

from . import movie_import

PID = "tv_identify"
## @brief The minimum score (0..1, an id match scores above 1) a show match needs by default.
MIN_SCORE = 0.85
## @brief How far ahead of the runner-up the best candidate must be to need no tie break.
MARGIN = 0.08

## @brief Show-level and episode-level keys of the metasrc "tv" kind.
SHOW_KEYS = ("title", "originaltitle", "year", "plot", "genres", "premiered", "status", "studios",
             "actors", "ids", "rating", "runtime", "poster", "fanart")
EPISODE_KEYS = ("season", "episode", "episode_title", "aired", "episode_plot", "directors",
                "writers", "guests", "thumb", "episode_rating")

_RELEASE = re.compile(
    r"(?:^|[\s.\-_\[(])(?:2160p|1080[pi]|720p|576p|480p|4k|uhd|hdr10\+?|hdr|dv|web[\s.\-]?dl|webrip|web|"
    r"blu[\s.\-]?ray|bdrip|brrip|dvdrip|dvd|hdtv|pdtv|x264|x265|h[\s.]?26[45]|hevc|avc|xvid|aac(?:2[\s.]0)?|"
    r"ac3|eac3|dts|ddp?(?:5[\s.]1|2[\s.]0)?|atmos|truehd|proper|repack|internal|extended|multi|subbed|"
    r"dubbed|10bit|amzn|nf|hulu|dsnp|hmax|atvp|complete)(?=$|[\s.\-_\])])", re.I)
_SEASON_MARK = re.compile(r"(?:^|[\s._\-])(?:s\d{1,4}(?:e\d{1,4})?|season[\s._]?\d{1,4}|\d{1,2}x\d{1,4})"
                          r"(?=$|[\s._\-])", re.I)
_YEAR = re.compile(r"(?:^|[\s.(\[_-])((?:19|20)\d{2})(?=$|[\s.)\]_-])")
_ID_TAG = re.compile(r"[\[{](tvdb|tmdb|imdb|tvmaze)(?:id)?[-=]([^\]}]+)[\]}]", re.I)
_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_ARTICLE = re.compile(r"^(the|a|an)\s+")

# set by register(): host, video_metadata service, tv service helpers
CTX = {}
_registered = [False]


# -- names and titles (pure) ------------------------------------------------------------
def ids_in(name):
    """! @brief Ids a Plex-style folder or file name carries: "Show (2015) {tvdb-280619}"."""
    return {m.group(1).lower(): m.group(2).strip() for m in _ID_TAG.finditer(name or "")}


def is_release_name(name):
    """! @brief True for a scene / release style name (dots for spaces, quality tags)."""
    name = name or ""
    return bool(_RELEASE.search(name)) or (" " not in name and name.count(".") >= 2)


def clean_release(name):
    """! @brief A release-style show name -> (title, year).
    "Dark.Matter.2015.S01E03.1080p.WEB-DL-GRP" -> ("Dark Matter", 2015); a plain name
    keeps its words; a year in brackets or after the title is split off."""
    text = _ID_TAG.sub(" ", name or "")
    text = re.sub(r"[\[{][^\]}]*[\]}]", " ", text)
    if " " not in text.strip() or text.count(".") >= 2 or "_" in text:
        text = text.replace(".", " ").replace("_", " ")
    cut = [m.start() for m in (_RELEASE.search(text), _SEASON_MARK.search(text)) if m]
    if cut:
        text = text[:min(cut)]
    year = None
    years = list(_YEAR.finditer(text))
    if years:
        m = years[-1]
        if text[:m.start()].strip(" -.([_"):        # a title remains: the year is the show's
            year = int(m.group(1))
            text = text[:m.start()]
    text = re.sub(r"\s+", " ", text).strip(" -._([")
    return text, year


def norm_title(title):
    """! @brief A title for comparing: accents, case, punctuation and a leading
    article removed, "&" as "and"."""
    t = unicodedata.normalize("NFKD", str(title or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    t = t.replace("&", " and ").replace("'", "").replace("’", "")
    t = re.sub(r"[^0-9a-z]+", " ", t).strip()
    t = re.sub(r"\s+(19|20)\d{2}$", "", t) if len(t.split()) > 1 else t
    return _ARTICLE.sub("", t)


def title_score(want, titles):
    """! @brief How well a candidate's titles match the wanted title, 0..1. Equal
    normalised titles score 1; otherwise the similarity, less 0.12 for each word one
    has that the other lacks (so "Twilight of the Dark Matter" is far from "Dark Matter")."""
    w = norm_title(want)
    if not w:
        return 0.0
    best = 0.0
    for t in titles:
        c = norm_title(t)
        if not c:
            continue
        if c == w:
            return 1.0
        if c.replace(" ", "") == w.replace(" ", ""):
            best = max(best, 0.97)
            continue
        ws, cs = set(w.split()), set(c.split())
        odd = len(ws ^ cs)
        best = max(best, SequenceMatcher(None, w, c).ratio() - 0.12 * odd)
    return max(0.0, min(1.0, best))


def score_candidate(query, fields):
    """! @brief A show candidate's score against the query {title, alt_titles, year, ids}.
    A shared external id scores 1.5 (it is the show); a conflicting one takes 0.6 off.
    The year adds 0.1 when equal, 0.03 one year off, and takes 0.25 off otherwise."""
    qids, cids = query.get("ids") or {}, fields.get("ids") or {}
    shared = [k for k in qids if k in cids and str(qids[k]).lower() == str(cids[k]).lower()]
    if shared:
        return 1.5
    titles = [fields.get("title"), fields.get("originaltitle")] + list(fields.get("aka") or [])
    s = max([title_score(query.get("title"), titles)] +
            [title_score(a, titles) - 0.05 for a in query.get("alt_titles") or []])
    if any(k in cids and str(qids[k]).lower() != str(cids[k]).lower() for k in qids):
        s -= 0.6
    qy, cy = query.get("year"), fields.get("year")
    if qy and cy:
        d = abs(int(qy) - int(cy))
        s += 0.1 if d == 0 else (0.03 if d == 1 else -0.25)
    return round(s, 4)


def episode_agreement(known, episodes):
    """! @brief The share of the folder's known episode titles {(season, episode): title}
    that a candidate's episode list confirms (0..1; 0 with nothing to compare)."""
    if not known:
        return 0.0
    have = {(e.get("season"), e.get("episode")): e.get("episode_title") or "" for e in episodes or []}
    hits = sum(1 for k, t in known.items() if have.get(k) and title_score(t, [have[k]]) >= 0.85)
    return hits / len(known)


def safe_name(text, limit=150):
    """! @brief Text usable as a file or folder name on every OS."""
    t = _UNSAFE.sub(" ", str(text or "")).replace("  ", " ")
    t = re.sub(r"\s+", " ", t).strip().rstrip(". ")
    return t[:limit].rstrip(". ")


def show_folder_name(title, year):
    """! @brief "Show (Year)" (or "Show" without a year)."""
    t = safe_name(title, 120)
    return f"{t} ({year})" if year else t


def episode_file_name(show_folder, season, episode, episode_end, title, ext):
    """! @brief "Show (Year) - s01e02[-e03][ - Title].ext"."""
    mark = f"s{int(season):02d}e{int(episode):02d}"
    if episode_end and int(episode_end) > int(episode):
        mark += f"-e{int(episode_end):02d}"
    t = safe_name(title, 100)
    return f"{show_folder} - {mark}" + (f" - {t}" if t else "") + ext


def season_folder_name(season):
    """! @brief "Season 01", "Specials" for season 0."""
    return "Specials" if int(season) == 0 else f"Season {int(season):02d}"


def season_poster_name(season, ext):
    """! @brief "season01-poster.jpg", "season-specials-poster.jpg"."""
    return ("season-specials-poster" if int(season) == 0 else f"season{int(season):02d}-poster") + ext


def image_ext(url):
    """! @brief The extension of an image URL (".jpg" when it has none we know)."""
    ext = os.path.splitext(str(url or "").split("?")[0])[1].lower()
    return ext if ext in movie_import.IMAGE_EXTS else ".jpg"


def guess(inner_rel):
    """! @brief What a path inside a tv section says about its show and episode.
    @return {"title", "year", "ids", "alt_titles", "show_folder" (top folder name, "" for
             a loose file), "season", "episode", "episode_end", "episode_title", "stem",
             "ext"}, or None when no season / episode number can be read."""
    parts = [p for p in str(inner_rel or "").replace("\\", "/").split("/") if p]
    if not parts:
        return None
    name = parts[-1]
    stem, ext = os.path.splitext(name)
    info = movie_import.parse_episode(inner_rel) if len(parts) >= 2 else None
    if info is not None and info.get("extra"):
        return None
    if info is None:
        s, e, e2, prefix, title = movie_import.parse_episode_name(stem)
        if s is None:
            return None
        folder_season = movie_import.parse_season_folder(parts[-2]) if len(parts) >= 3 else None
        info = {"show": prefix, "show_year": None, "show_folder": parts[0] if len(parts) >= 2 else "",
                "season": s if folder_season is None else s, "episode": e, "episode_end": e2,
                "title": title}
    folder = info["show_folder"] if len(parts) >= 2 else ""
    ids = ids_in(folder)
    ids.update({k: v for k, v in ids_in(name).items() if k not in ids})
    alt = []
    if folder:
        if is_release_name(folder):
            title, year = clean_release(folder)
        else:
            title, year, _rest = movie_import.parse_title_year(_ID_TAG.sub("", folder))
        file_show, file_year = movie_import.parse_episode_name(stem)[3], None
        if file_show and is_release_name(stem):
            file_show, file_year = clean_release(stem)
        fw, tw = set(norm_title(file_show).split()), set(norm_title(title).split())
        # the text before the marker names the show when it is (part of) the folder's
        # name or the other way round; else it may be an episode title ("Pilot - s01e01")
        names_show = bool(fw) and (fw <= tw or tw <= fw or title_score(file_show, [title]) >= 0.6)
        if file_show and norm_title(file_show) != norm_title(title) and \
                (names_show or is_release_name(stem)):
            # the files and their folder disagree: the folder is often named by an earlier
            # (possibly wrong) match, the files by their source, so the files lead
            alt.append(title)
            title = file_show
        year = year or file_year
    else:
        title, year = clean_release(stem)
    ep_title = info.get("title") or ""
    if ep_title and is_release_name(stem):
        ep_title = clean_release(ep_title)[0]
    if ep_title and norm_title(ep_title) in {norm_title(title)} | {norm_title(a) for a in alt}:
        ep_title = ""                     # "Show - s01e01": the text before the marker was the show
    return {"title": title, "year": year, "ids": ids, "alt_titles": alt, "show_folder": folder,
            "season": info["season"], "episode": info["episode"], "episode_end": info.get("episode_end"),
            "episode_title": ep_title, "stem": stem, "ext": ext}


# -- the steps ---------------------------------------------------------------------------
def _host():
    """! @brief The host register() kept."""
    return CTX["host"]


def _read_text(path):
    """! @brief A text file's contents, "" when it cannot be read."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _write_text(path, text):
    """! @brief Write a text sidecar atomically (a copy beside it, then replace)."""
    tmp = path + ".cim-tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _parse_nfo(path, root):
    """! @brief An .nfo's fields for `root` through the video_metadata service, {} when absent."""
    vm = CTX.get("vm")
    if vm is None or not path or not os.path.exists(path):
        return {}
    try:
        return vm.parse_nfo(_read_text(path), roots=(root,)) or {}
    except Exception:
        return {}


def step_load(items, o, env):
    """! @brief Step: parse each episode's show, season and episode from its names and .nfo files."""
    host = _host()
    for it in items:
        it.setdefault("log", [])
        rel = it["rel"]
        sid, _user, inner = host.core.library_section(rel)
        ap = host.safe_path(host.media_dir, rel)
        if sid != "tv" or not inner:
            it["_stop"] = "not in the tv section"
            continue
        if not ap or not os.path.exists(ap) or not host.media.is_video(ap):
            it["_stop"] = "not a video file"
            continue
        g = guess(inner)
        if g is None:
            it["_stop"] = "no season / episode number in the name"
            continue
        base = rel[:len(rel) - len(inner)].rstrip("/")
        show_rel = f"{base}/{g['show_folder']}" if g["show_folder"] else ""
        it.update(abs=ap, base=base, guess=g, show_rel=show_rel)
        nfo_abs = None
        if show_rel:
            show_abs = host.safe_path(host.media_dir, show_rel)
            names = os.listdir(show_abs) if show_abs and os.path.isdir(show_abs) else []
            nfo = movie_import.show_sidecars(names)["nfo"]
            nfo_abs = os.path.join(show_abs, nfo) if nfo else None
        nfo = _parse_nfo(nfo_abs, "tvshow")
        ep_nfo = _parse_nfo(os.path.join(os.path.dirname(ap), g["stem"] + ".nfo"), "episodedetails")
        if not env.get("force") and (nfo.get("lockdata") or ep_nfo.get("lockdata")):
            it["_stop"] = "locked (lockdata in the .nfo): not corrected automatically"
            continue
        if nfo.get("title"):
            if title_score(g["title"], [nfo["title"], nfo.get("originaltitle")]) >= MIN_SCORE:
                for k, v in (nfo.get("ids") or {}).items():
                    g["ids"].setdefault(k, str(v))
                g["year"] = g["year"] or nfo.get("year")
            else:
                it["log"].append(f"tvshow.nfo names {nfo['title']!r}, the folder {g['title']!r}: "
                                 "the .nfo is not trusted")
        if ep_nfo.get("title") and not g["episode_title"]:
            g["episode_title"] = ep_nfo["title"]


def _tv_sources():
    """! @brief (the metasrc registry, its available tv sources); (None, []) when it is off."""
    reg = _host().get_service("metasrc")
    if reg is None or not hasattr(reg, "for_kind"):
        return None, []
    return reg, [s for s in reg.for_kind("tv") if reg.available(s)]


def _candidates(reg, sources, query, log):
    """! @brief [(score, source, candidate)] from every source, best first."""
    out = []
    for s in sources:
        cands = []
        if query.get("ids") and callable(s.get("by_ids")):
            try:
                cands += s["by_ids"](dict(query["ids"])) or []
            except Exception as e:
                log(f"{s['id']} id lookup: {e}")
        for text in [query["title"]] + list(query.get("alt_titles") or []):
            try:
                found = s["search"]({"q": text, "title": text, "year": query.get("year")}) or []
            except Exception as e:
                log(f"{s['id']}: {e}")
                continue
            cands += [c for c in found if all(str(c.get("id")) != str(x.get("id")) for x in cands)]
        for c in cands:
            out.append((score_candidate(query, c.get("fields") or {}), s, c))
    out.sort(key=lambda t: -t[0])
    return out


def _episodes_of(source, show_id, season, cache):
    """! @brief A season's episodes from a source (cached per run)."""
    key = (source["id"], str(show_id), season)
    if key not in cache:
        try:
            cache[key] = source["episodes"](str(show_id).split("|")[0], season) or [] \
                if callable(source.get("episodes")) else []
        except Exception:
            cache[key] = []
    return cache[key]


def step_show(items, o, env):
    """! @brief Step: look each show up once per batch and score the candidates; stop weak matches."""
    reg, sources = _tv_sources()
    if not sources:
        for it in items:
            it["_stop"] = "no TV metadata source is on"
        return
    min_score = float(o.get("min_score") or MIN_SCORE)
    cache = env.setdefault("_tv_episode_cache", {})
    groups = {}
    for it in items:
        g = it["guess"]
        key = it["show_rel"] or f"{it['base']}|{norm_title(g['title'])}|{g['year'] or ''}"
        groups.setdefault(key, []).append(it)
    for key, group in groups.items():
        g0 = group[0]["guess"]
        ids, alt = {}, []
        for it in group:
            for k, v in it["guess"]["ids"].items():
                ids.setdefault(k, v)
            alt += [a for a in it["guess"]["alt_titles"] if a not in alt]
        query = {"title": g0["title"], "year": next((it["guess"]["year"] for it in group if it["guess"]["year"]), None),
                 "ids": ids, "alt_titles": alt[:3]}
        known = {(it["guess"]["season"], it["guess"]["episode"]): it["guess"]["episode_title"]
                 for it in group if it["guess"]["episode_title"]}
        notes = []
        forced = env.get("force_show")
        if forced:
            src = reg.get(forced.get("source") or "")
            ranked = [(1.5, src, {"id": str(forced.get("id")), "title": "", "fields": {}})] if src else []
        else:
            ranked = _candidates(reg, sources, query, notes.append)
        if len(ranked) > 1 and ranked[0][0] < 1.5 and ranked[0][0] - ranked[1][0] < MARGIN and known:
            # a near tie: the candidate whose episode list has the folder's episode titles
            rescored = []
            for sc, s, c in ranked[:4]:
                seasons = {k[0] for k in known}
                eps = [e for n in seasons for e in _episodes_of(s, c["id"], n, cache)]
                rescored.append((round(sc + 0.2 * episode_agreement(known, eps), 4), s, c))
            ranked = sorted(rescored, key=lambda t: -t[0]) + ranked[4:]
        if not ranked:
            for it in group:
                it["log"] += notes
                it["_stop"] = f"no show found for {query['title']!r}"
            continue
        score, src, cand = ranked[0]
        if forced:
            try:
                cand["fields"] = reg.with_detail(src, cand["id"], {})
            except Exception as e:
                for it in group:
                    it["_stop"] = f"{src['id']} {cand['id']}: {e}"
                continue
            cand["title"] = cand["fields"].get("title", "")
        label = f"{cand.get('title')!r} ({(cand.get('fields') or {}).get('year') or '?'}, {src['id']}, {score:.2f})"
        if score < min_score:
            for it in group:
                it["log"] += notes
                it["match"] = {"title": cand.get("title"), "score": score, "source": src["id"], "strong": False}
                it["_stop"] = f"weak match {label}: left as it is"
            continue
        try:
            fields = dict(cand["fields"]) if forced else \
                reg.with_detail(src, str(cand["id"]).split("|")[0], cand.get("fields"))
        except Exception as e:
            notes.append(f"{src['id']} detail: {e}")
            fields = dict(cand.get("fields") or {})
        # the same show on the other sources: episodes come from them when the first lacks one
        alternates = [(s, c) for sc, s, c in ranked[1:] if s is not src and sc >= min_score
                      and (sc >= 1.5 or title_score(fields.get("title"), [c.get("title")]) >= 0.97)]
        show = {"source": src, "id": str(cand["id"]).split("|")[0], "fields": fields, "score": score,
                "alternates": alternates}
        for it in group:
            it["log"] += notes + [f"show: {label}"]
            it["show"] = show
            it["match"] = {"title": fields.get("title"), "year": fields.get("year"), "score": score,
                           "source": src["id"], "strong": True}


def step_episode(items, o, env):
    """! @brief Step: each episode's details from the matched show's source (cached per season)."""
    cache = env.setdefault("_tv_episode_cache", {})
    for it in items:
        show, g = it.get("show"), it["guess"]
        found = None
        for src, sid in [(show["source"], show["id"])] + [(s, c["id"]) for s, c in show["alternates"]]:
            eps = _episodes_of(src, sid, g["season"], cache)
            found = next((dict(e) for e in eps if e.get("episode") == g["episode"]), None)
            if found:
                if o.get("credits", True) and not found.get("guests") and found.get("_id") is not None \
                        and callable(src.get("episode_credits")):
                    try:
                        found.update(src["episode_credits"](found["_id"]) or {})
                    except Exception as e:
                        it["log"].append(f"{src['id']} credits: {e}")
                break
        if found and g.get("episode_end"):
            for n in range(g["episode"] + 1, g["episode_end"] + 1):
                nxt = next((e for e in _episodes_of(src, sid, g["season"], cache) if e.get("episode") == n), None)
                if nxt and nxt.get("episode_title"):
                    found["episode_title"] = f"{found.get('episode_title', '')} / {nxt['episode_title']}".strip(" /")
        if not found:
            it["log"].append(f"episode s{g['season']:02d}e{g['episode']:02d} not found: the file's own title is kept")
            found = {"season": g["season"], "episode": g["episode"], "episode_title": g["episode_title"]}
        found.pop("_id", None)
        it["episode_fields"] = found


def _target(it):
    """! @brief The rel path the episode belongs at."""
    f, g, ef = it["show"]["fields"], it["guess"], it["episode_fields"]
    folder = show_folder_name(f.get("title") or g["title"], f.get("year") or g["year"])
    name = episode_file_name(folder, g["season"], g["episode"], g.get("episode_end"),
                             ef.get("episode_title") or g["episode_title"], g["ext"])
    return f"{it['base']}/{folder}/{season_folder_name(g['season'])}/{name}", f"{it['base']}/{folder}"


def _move(rel, new_rel, log):
    """! @brief Move a library file with move_file, logging a failure; True when it moved."""
    ok, err = _host().core.move_file(rel, new_rel)
    if not ok:
        log.append(f"move {rel} -> {new_rel}: {err}")
    return ok


def move_episode(rel, new_rel, log):
    """! @brief Move an episode file with its own sidecars ("<stem>.en.srt", "<stem>.nfo",
    "<stem>-thumb.jpg") to `new_rel`. @return True when the video moved."""
    host = _host()
    old_abs, new_abs = host.safe_path(host.media_dir, rel), host.safe_path(host.media_dir, new_rel)
    if not old_abs or not new_abs or os.path.exists(new_abs):
        log.append(f"not moved: {new_rel} exists")
        return False
    stem = os.path.splitext(os.path.basename(rel))[0]
    if not _move(rel, new_rel, log):
        return False
    new_stem = os.path.splitext(os.path.basename(new_rel))[0]
    old_dir, old_dir_rel = os.path.dirname(old_abs), os.path.dirname(rel)
    for name in sorted(os.listdir(old_dir)) if os.path.isdir(old_dir) else []:
        if name.startswith(stem + ".") or name.startswith(stem + "-"):
            _move(f"{old_dir_rel}/{name}", f"{os.path.dirname(new_rel)}/{new_stem}{name[len(stem):]}", log)
    remove_empty_dirs(old_dir)
    log.append(f"moved to {new_rel}")
    return True


def remove_empty_dirs(path):
    """! @brief Remove `path` and its sub-folders when they hold no file."""
    if not path or not os.path.isdir(path):
        return
    for root, _dirs, files in os.walk(path, topdown=False):
        if not files and not os.listdir(root):
            os.rmdir(root)


def move_tree(old_rel, new_rel, log):
    """! @brief Move every file under a folder to another folder (videos first, so their
    sidecars go with them), then drop the emptied folders. @return the files left behind."""
    host = _host()
    old_abs = host.safe_path(host.media_dir, old_rel)
    files = []
    for root, _dirs, names in os.walk(old_abs):
        files += [host.core.rel(os.path.join(root, n)) for n in names]
    files.sort(key=lambda r: not host.media.is_video(r))
    left = []
    for rel in files:
        ap = host.safe_path(host.media_dir, rel)
        if ap and os.path.exists(ap) and not _move(rel, new_rel + rel[len(old_rel):], log):
            left.append(rel)
    remove_empty_dirs(old_abs)
    return left


def _drain_old_show(old_show_rel, new_show_rel, log):
    """! @brief A show folder with no video left: its files go to the new folder (where
    the new one has none of that name) and empty folders are removed."""
    host = _host()
    old_abs = host.safe_path(host.media_dir, old_show_rel)
    if not old_abs or not os.path.isdir(old_abs) or old_show_rel == new_show_rel:
        return
    for root, _dirs, files in os.walk(old_abs):
        if any(host.media.is_video(f) for f in files):
            return
    new_abs = host.safe_path(host.media_dir, new_show_rel)
    for name in sorted(os.listdir(old_abs)):
        if os.path.isfile(os.path.join(old_abs, name)) and not os.path.exists(os.path.join(new_abs, name)):
            _move(f"{old_show_rel}/{name}", f"{new_show_rel}/{name}", log)
    remove_empty_dirs(old_abs)


def step_rename(items, o, env):
    """! @brief Step: rename episodes to the Plex layout with their sidecars, or only report it."""
    host = _host()
    report = bool(env.get("report")) or o.get("mode") == "report"
    emptied = {}
    for it in items:
        new_rel, new_show_rel = _target(it)
        if new_rel == it["rel"]:
            continue
        if report:
            it["log"].append(f"would move to {new_rel}")
            it["plan"] = new_rel
            continue
        if not move_episode(it["rel"], new_rel, it["log"]):
            continue
        new_abs = host.safe_path(host.media_dir, new_rel)
        new_stem = os.path.splitext(os.path.basename(new_rel))[0]
        if it["show_rel"] and it["show_rel"] != new_show_rel:
            emptied[it["show_rel"]] = new_show_rel
        it.update(rel=new_rel, abs=new_abs, show_rel=new_show_rel)
        it["guess"]["stem"] = new_stem
    for old, new in emptied.items():
        _drain_old_show(old, new, items[0]["log"] if items else [])


def _nfo_status(env=None):
    """! @brief Can the .nfo step run: the video_metadata service builds .nfo files."""
    if CTX.get("vm") is None or not callable(getattr(CTX["vm"], "build_nfo", None)):
        return {"ok": False, "reason": "the video metadata module cannot write .nfo files"}
    return {"ok": True}


def _art_status(env=None):
    """! @brief Can the art step run: the video_metadata service downloads images."""
    if CTX.get("vm") is None or not callable(getattr(CTX["vm"], "download_image", None)):
        return {"ok": False, "reason": "the video metadata module cannot download images"}
    return {"ok": True}


def show_nfo_fields(fields):
    """! @brief The show keys of a "tv" fields dict (what tvshow.nfo holds)."""
    return {k: fields[k] for k in SHOW_KEYS if fields.get(k) not in (None, "", [], {})}


def episode_nfo_fields(fields):
    """! @brief The episode keys of a "tv" fields dict (what an episode .nfo holds)."""
    return {k: fields[k] for k in EPISODE_KEYS if fields.get(k) not in (None, "", [], {})}


def step_nfo(items, o, env):
    """! @brief Step: write tvshow.nfo once per show and each episode's .nfo."""
    host, vm = _host(), CTX["vm"]
    report, overwrite = bool(env.get("report")), bool(o.get("overwrite", True))
    done = set()
    for it in items:
        if it.get("plan") or not it["show_rel"]:
            continue
        show_abs = host.safe_path(host.media_dir, it["show_rel"])
        targets = []
        if it["show_rel"] not in done:
            done.add(it["show_rel"])
            targets.append((os.path.join(show_abs, "tvshow.nfo"), "tvshow", show_nfo_fields(it["show"]["fields"])))
        ep = dict(episode_nfo_fields(it["episode_fields"]), showtitle=it["show"]["fields"].get("title"))
        targets.append((os.path.splitext(it["abs"])[0] + ".nfo", "episodedetails", ep))
        for path, root, fields in targets:
            if os.path.exists(path) and not overwrite:
                continue
            if report:
                it["log"].append(f"would write {os.path.basename(path)}")
                continue
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                _write_text(path, vm.build_nfo(root, fields))
                it["log"].append(f"wrote {os.path.basename(path)}")
            except Exception as e:
                it["log"].append(f"{os.path.basename(path)}: {e}")


def step_art(items, o, env):
    """! @brief Step: download the show's poster / fanart and each episode's thumb when missing."""
    host, vm = _host(), CTX["vm"]
    report = bool(env.get("report"))
    image_exts = set(host.media.IMAGE_EXTS) | set(movie_import.IMAGE_EXTS)
    done = set()

    def fetch(it, url, path):
        """! @brief Download `url` to `path` for the item, or only log it in a report run."""
        if report:
            it["log"].append(f"would download {os.path.basename(path)}")
            return
        try:
            if vm.download_image(url, path):
                it["log"].append(f"downloaded {os.path.basename(path)}")
                rel = host.core.rel(path)
                host.core.index_file(rel, force=True)
        except Exception as e:
            it["log"].append(f"{os.path.basename(path)}: {e}")

    for it in items:
        if it.get("plan") or not it["show_rel"]:
            continue
        f, g = it["show"]["fields"], it["guess"]
        show_abs = host.safe_path(host.media_dir, it["show_rel"])
        names = os.listdir(show_abs) if os.path.isdir(show_abs) else []
        sc = movie_import.show_sidecars(names, image_exts)
        if it["show_rel"] not in done:
            done.add(it["show_rel"])
            for key, opt in (("poster", "posters"), ("fanart", "fanart")):
                if o.get(opt, True) and f.get(key) and not sc[key]:
                    fetch(it, f[key], os.path.join(show_abs, key + image_ext(f[key])))
        sp = (f.get("season_posters") or {})
        url = sp.get(g["season"]) or sp.get(str(g["season"]))
        if o.get("season_posters", True) and url and (it["show_rel"], g["season"]) not in done \
                and not movie_import.season_poster(names, g["season"], image_exts):
            done.add((it["show_rel"], g["season"]))
            fetch(it, url, os.path.join(show_abs, season_poster_name(g["season"], image_ext(url))))
        thumb = it["episode_fields"].get("thumb")
        if o.get("thumbs", True) and thumb:
            own = os.listdir(os.path.dirname(it["abs"]))
            if not movie_import.episode_sidecars(own, g["stem"], image_exts)["thumb"]:
                fetch(it, thumb, os.path.join(os.path.dirname(it["abs"]), g["stem"] + "-thumb" + image_ext(thumb)))


def step_index(items, o, env):
    """! @brief Step: reindex each episode's row."""
    upsert = CTX.get("upsert")
    for it in items:
        ap = it.get("abs")
        if upsert and ap and os.path.exists(ap):
            try:
                upsert(it["rel"], ap, force=True)
            except Exception as e:
                it.setdefault("log", []).append(f"index: {e}")


def _metasrc_status(env=None):
    """! @brief Can the lookup steps run: the metasrc module is on and has a tv source."""
    reg, sources = _tv_sources()
    if reg is None:
        return {"ok": False, "reason": "the metadata sources module is off"}
    if not sources:
        return {"ok": False, "reason": "no TV metadata source is on"}
    return {"ok": True}


STEPS = [
    {"id": "tv.id_load", "label": "Read the names", "locked": True, "run": step_load,
     "summary": "Show, season and episode from the folders and the file name (release names "
                "included), ids in the folder name, the .nfo files that agree with the folder."},
    {"id": "tv.id_show", "label": "Find the show", "locked": True, "run": step_show, "status": _metasrc_status,
     "summary": "The show on the TV metadata sources, once per show folder: scored on title, year "
                "and ids, ties broken by the folder's episode titles. A weak match leaves the files alone.",
     "options": [{"key": "min_score", "label": "Minimum match score", "kind": "number", "default": MIN_SCORE,
                  "help": "0 to 1; a shared IMDb / TVDB id always counts as a match."}]},
    {"id": "tv.id_episode", "label": "Episode details", "run": step_episode,
     "summary": "Episode title, air date, plot, guests, directors, writers and still.",
     "options": [{"key": "credits", "label": "Guests and crew", "kind": "toggle", "default": True,
                  "help": "One more request per episode on sources that list them separately."}]},
    {"id": "tv.id_rename", "label": "Rename and organize", "run": step_rename,
     "summary": "Move to Show (Year)/Season NN/Show (Year) - sNNeMM - Title with the episode's sidecars.",
     "options": [{"key": "mode", "label": "Files", "kind": "select", "default": "rename",
                  "choices": [{"value": "rename", "label": "Rename and move"},
                              {"value": "report", "label": "Only report the new names"}]}]},
    {"id": "tv.id_nfo", "label": "Write .nfo files", "run": step_nfo, "status": _nfo_status,
     "summary": "tvshow.nfo and the episode .nfo with what was found (cast, ids, plot...).",
     "options": [{"key": "overwrite", "label": "Rewrite existing .nfo files", "kind": "toggle", "default": True}]},
    {"id": "tv.id_art", "label": "Download artwork", "run": step_art, "status": _art_status,
     "summary": "Poster, fanart, season posters and episode thumbs the folders lack.",
     "options": [{"key": "posters", "label": "Show poster", "kind": "toggle", "default": True},
                 {"key": "fanart", "label": "Fanart", "kind": "toggle", "default": True},
                 {"key": "season_posters", "label": "Season posters", "kind": "toggle", "default": True},
                 {"key": "thumbs", "label": "Episode thumbs", "kind": "toggle", "default": True}]},
    {"id": "tv.id_index", "label": "Index", "locked": True, "always": True, "run": step_index,
     "summary": "The TV tab's rows from the files as they now are."},
]
DEFAULT = [s["id"] for s in STEPS]


def run(items, env=None):
    """! @brief Run the pipeline over [{"rel"}] (changed in place: rel follows a move, log
    says what happened, match the show found). env {"report": True}: write nothing."""
    host = _host()
    env = dict(env or {})
    for it in items:
        it.setdefault("log", [])
    svc = host.get_service("task_pipeline")
    if svc and _registered[0]:
        return svc["run"](PID, items, env)
    for st in STEPS:                      # no task_pipeline module: the default, in order
        stat = st.get("status", lambda env=None: {"ok": True})()
        batch = [it for it in items if st.get("always") or not it.get("_stop")]
        if batch and stat.get("ok"):
            opts = {o["key"]: o.get("default") for o in st.get("options") or []}
            try:
                st["run"](batch, opts, env)
            except Exception as e:
                host.logger.error(f"tv identify {st['id']}: {e}")
    return {"pipeline": PID}


# -- the background job --------------------------------------------------------------------
JOB = {"running": False, "done": 0, "total": 0, "started": None, "finished": None, "report": [],
       "mode": "apply"}
_job_lock = threading.Lock()


def section_videos():
    """! @brief Every video rel path in the tv sections (dot folders skipped)."""
    host = _host()
    out = []
    for folder in host.core.section_folders("tv"):
        for root, dirs, files in os.walk(os.path.join(host.media_dir, folder)):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            out += [host.core.rel(os.path.join(root, f)) for f in files
                    if not f.startswith(".") and host.media.is_video(f)]
    return sorted(out)


def group_by_show(rels):
    """! @brief Rel paths batched by show folder (a loose file is its own batch), so each
    show is looked up once."""
    host = _host()
    groups = {}
    for rel in rels:
        _sid, _user, inner = host.core.library_section(rel)
        top = (inner or "").split("/")[0] if "/" in (inner or "") else rel
        groups.setdefault(rel[:len(rel) - len(inner or "")] + top, []).append(rel)
    return list(groups.values())


def run_job(rels, report=False, env=None):
    """! @brief Identify `rels` show by show, recording progress and each file's outcome.
    @param env  more pipeline env ({"force": True}, {"force_show": {...}})."""
    JOB.update(running=True, done=0, total=len(rels), started=time.time(), finished=None, report=[],
               mode="report" if report else "apply")
    try:
        for batch in _host().thread_manager.paced(group_by_show(rels)):
            items = [{"rel": r} for r in batch]
            try:
                run(items, dict(env or {}, report=report))
            except Exception as e:
                _host().logger.error(f"tv identify: {e}")
            for it, rel in zip(items, batch):
                JOB["report"].append({"rel": rel, "now": it["rel"], "stopped": it.get("_stop"),
                                      "match": it.get("match"), "log": it.get("log", [])})
            JOB["done"] += len(batch)
    finally:
        JOB.update(running=False, finished=time.time())


def start_job(rels, report=False, env=None):
    """! @brief Start the job on a thread; False while one runs."""
    with _job_lock:
        if JOB["running"]:
            return False
        JOB["running"] = True
    _host().thread_manager.start("tv_identify", run_job, rels, report, env)
    return True


# -- the metasrc "tv" kind ----------------------------------------------------------------
def _episode_row(rel):
    """! @brief (episode row, show row) of an indexed episode, None where absent."""
    db = _host().db()
    ep = db.execute("SELECT * FROM tv_episodes WHERE rel_path=?", (rel,)).fetchone()
    show = db.execute("SELECT * FROM tv_shows WHERE rel_path=?", (ep["show_rel"],)).fetchone() if ep else None
    return ep, show


def kind_current(rel):
    """! @brief What the tv tables know of an episode, as "tv" fields."""
    ep, show = _episode_row(rel)
    out = {}
    if show is not None:
        out.update(title=show["title"], year=show["year"], plot=show["plot"],
                   genres=movie_import.loads(show["genres"]))
        for k in ("originaltitle", "premiered", "status", "rating"):
            out[k] = show[k] if k in show.keys() else ""
        for k in ("studios", "actors"):
            out[k] = movie_import.loads(show[k]) if k in show.keys() else []
        out["ids"] = movie_import.loads(show["ids"], {}) if "ids" in show.keys() else {}
    if ep is not None:
        out.update(season=ep["season"], episode=ep["episode"], episode_title=ep["title"],
                   aired=ep["aired"], episode_plot=ep["plot"])
        for k in ("directors", "writers", "guests"):
            out[k] = movie_import.loads(ep[k]) if k in ep.keys() else []
    return out


def kind_query(rel, q, base):
    """! @brief The Lookup dialog's query for an episode: show title, year, ids, numbers."""
    _sid, _user, inner = _host().core.library_section(rel)
    g = guess(inner) if inner else None
    if g is None:
        return {}
    return {"title": g["title"], "year": g["year"], "ids": g["ids"], "season": g["season"],
            "episode": g["episode"], "q": (q or "").strip() or g["title"]}


def kind_write(rel, fields):
    """! @brief Apply a Lookup result: the show keys into tvshow.nfo, the episode keys into
    the episode's .nfo (each merged into what the file has), then re-index."""
    host, vm = _host(), CTX.get("vm")
    if vm is None or not callable(getattr(vm, "build_nfo", None)):
        return False, "the video metadata module cannot write .nfo files"
    ap = host.safe_path(host.media_dir, rel)
    ep, _show = _episode_row(rel)
    if not ap or not os.path.exists(ap) or ep is None:
        return False, "not an episode of the tv section"
    show_abs = host.safe_path(host.media_dir, ep["show_rel"])
    cur = kind_current(rel)
    try:
        sf = show_nfo_fields(fields)
        if sf:
            path = os.path.join(show_abs, "tvshow.nfo")
            _write_text(path, vm.build_nfo("tvshow", dict(show_nfo_fields(cur), **sf)))
        ef = episode_nfo_fields(fields)
        if ef:
            path = os.path.splitext(ap)[0] + ".nfo"
            merged = dict(episode_nfo_fields(cur), **ef)
            merged["showtitle"] = fields.get("title") or cur.get("title")
            _write_text(path, vm.build_nfo("episodedetails", merged))
    except Exception as e:
        return False, str(e)
    if CTX.get("upsert"):
        CTX["upsert"](rel, ap, force=True)
    return True, ""


# -- register -----------------------------------------------------------------------------
def register(host, *, vm, upsert, tr):
    """! @brief Pipeline steps, the metasrc "tv" kind, routes and buttons. Called by the tv
    module with its video_metadata service and its episode upsert."""
    CTX.update(host=host, vm=vm, upsert=upsert)

    def _register_pipeline():
        """! @brief Put the steps and the pipeline on the task_pipeline service once (it may load after this module)."""
        svc = host.get_service("task_pipeline")
        if svc and not _registered[0]:
            for s in STEPS:
                svc["register_step"]({**s, "module_id": "tv"})
            svc["register_pipeline"](PID, label="TV identify", steps=DEFAULT, module_id="tv",
                                     summary="Which show and episode each file of the tv section is: "
                                             "names fixed, .nfo files, cast and artwork.")
            _registered[0] = True
        reg = host.get_service("metasrc")
        if reg is not None and hasattr(reg, "register_kind") and not reg.kind_handler("tv"):
            reg.register_kind("tv", current=kind_current, query=kind_query, write=kind_write)
    _register_pipeline()
    host.on_startup(_register_pipeline)

    def api_identify():
        """! @brief POST {filenames?, option?: "apply" | "report"}: identify the selected
        files of the tv section (or every video in it) in the background."""
        d = request.get_json(silent=True) or {}
        report = (d.get("option") or d.get("mode")) == "report"
        names = d.get("filenames") or ([d["filename"]] if d.get("filename") else None)
        if names:
            rels = [str(r).strip("/") for r in names if str(r or "").strip()]
            rels = [r for r in rels if host.core.library_section(r)[0] == "tv"
                    and host.media.is_video(r) and host.check_path(r, write=True)]
            if not rels:
                return jsonify({"success": False, "error": host.core.t("errors.nothing_selected", None)}), 400
        else:
            rels = [r for r in section_videos() if host.check_path(r, write=True)]
        if not start_job(rels, report=report):
            return jsonify({"success": True, "message": tr("msg.identify_busy")})
        return jsonify({"success": True, "message": tr("msg.identify_started", n=len(rels))})

    def api_identify_status():
        """! @brief GET: the job's progress and its report, as a settings status view."""
        rows = [{"label": tr("msg.row_identify"), "value": f"{JOB['done']}/{JOB['total']}"}]
        moved = sum(1 for r in JOB["report"] if r["now"] != r["rel"])
        weak = [r for r in JOB["report"] if r["match"] and not r["match"].get("strong")]
        rows += [{"label": tr("msg.row_moved"), "value": moved},
                 {"label": tr("msg.row_weak"), "value": len(weak), "tone": "warn" if weak else "ok"}]
        table = {"head": [tr("msg.col_file"), tr("msg.col_show"), tr("msg.col_result")],
                 "rows": [{"cells": [r["rel"], (r["match"] or {}).get("title") or "",
                                     r["stopped"] or "; ".join(r["log"][-2:])],
                           "tone": "warn" if r["stopped"] else "ok"} for r in JOB["report"][-200:]]}
        return jsonify({"success": True, "job": {k: v for k, v in JOB.items() if k != "report"},
                        "report": JOB["report"][-500:],
                        "view": {"rows": rows, "table": table, "busy": JOB["running"]}})

    host.add_route("/api/tv/identify", api_identify, methods=["POST"], feature="tab.tv", level="write")
    host.add_route("/api/tv/identify/status", api_identify_status, feature="tab.tv", poll=True)
    modes = [{"value": "apply", "label": "Identify and fix"}, {"value": "report", "label": "Only report"}]
    host.add_button("tv_tools", "identify", "Identify", url="/api/tv/identify", needs=None,
                    feature="tab.tv", options=modes, busy="Identifying...",
                    title="Find each show and episode of the tv section on the metadata sources, "
                          "fix the names and fetch .nfo files and artwork")
    host.add_button("gallery_bulk", "tv_identify", "Identify TV episodes", url="/api/tv/identify",
                    needs="selection", feature="tab.tv", options=modes, busy="Identifying...",
                    title="Identify the selected episodes of the tv section")
    host.add_settings_section("media", "tv_identify", title="TV identify",
                              text="The last run of the TV identify pipeline (TV tab: Identify).",
                              status_url="/api/tv/identify/status", poll=3, feature="tab.tv")
