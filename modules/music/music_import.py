"""! @file
@brief Music import pipeline: what happens to a song after it is uploaded.

Steps (task_pipeline steps of the "music_import" pipeline, edited in Settings ->
Pipeline like the person pipeline; without the task_pipeline module the default steps
run in order):

  music.import_load   read the file's tags (locked)
  music.fill_tags     missing title / artist / album / year / track filled from the
                      metadata sources (metasrc: MusicBrainz, Deezer, iTunes...), only a
                      candidate whose title (and artist, when known) matches; written
                      into the file
  music.lyrics        lyrics from LRCLIB (synced when it has them) saved beside the song
                      as <name>.lrc, unless the file already has lyrics (embedded or a
                      .lrc beside it) or is a video with a subtitle / lyrics stream
  music.organize      moves the song into the music library by its tags (the reorganize
                      module's music template, else <artist>/<album>/), when asked: the
                      upload's "_organize_music" hint (upload.py --organize-music), else
                      the server's "Organize uploaded songs" setting
  music.index         the music library's row and picture (locked)
  music.embed         the audio embedding for similarity, with the model the step
                      names, else the Models tab's pick (Models > Music models)

Uploads queue here (one worker thread); /api/music/import runs it on tracks already in
the library, /api/music/lyrics reads the lyrics the player shows.
"""
import json
import os
import queue
import re
import shutil
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request

from flask import jsonify, request, has_request_context

from . import music_lib as ml

PID = "music_import"
LRCLIB = "https://lrclib.net/api"
USER_AGENT = "customimagemanager/1.0 (+https://github.com/yggdrasil75/customimagemanager)"
_FILL_KEYS = ("title", "artist", "album", "albumartist", "track", "disc", "year", "genre", "composer")
_WANTED = ("title", "artist", "album", "year", "track")

# set by register(): the music module's helpers
CTX = {}
_registered = [False]      # the pipeline is on the task_pipeline service


# -- lyrics -----------------------------------------------------------------------
_STAMP = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")
_TAG = re.compile(r"^\[([a-z]+):(.*)\]$", re.I)


def parse_lrc(text):
    """! @brief LRC (or plain) lyrics -> (lines [{"t": seconds | None, "text"}], synced).
    Several stamps on one line repeat it; [offset:ms] shifts every stamp."""
    lines, offset, synced = [], 0.0, False
    for raw in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        s = raw.strip()
        m = _TAG.match(s)
        if m and not _STAMP.match(s):
            if m.group(1).lower() == "offset":
                try:
                    offset = float(m.group(2).strip()) / 1000.0
                except ValueError:
                    pass
            continue
        stamps = _STAMP.findall(s)
        body = _STAMP.sub("", s).strip()
        if stamps:
            synced = True
            for mm, ss in stamps:
                t = int(mm) * 60 + float(ss.replace(":", "."))
                lines.append({"t": max(0.0, round(t - offset, 3)), "text": body})
        else:
            lines.append({"t": None, "text": body})
    if synced:
        lines = sorted((ln for ln in lines if ln["t"] is not None), key=lambda ln: ln["t"])
    while lines and not lines[-1]["text"]:
        lines.pop()
    while lines and not lines[0]["text"]:
        lines.pop(0)
    return lines, synced


def lrc_path(abs_path):
    return os.path.splitext(abs_path)[0] + ".lrc"


def _amd():
    """! @brief The music_metadata service (audio tags), or None."""
    host = CTX.get("host")
    return host.get_service("music_metadata") if host is not None else None


def embedded_lyrics(abs_path):
    """! @brief Lyrics stored in the file's tags (ID3 USLT/SYLT, Vorbis LYRICS, MP4 ©lyr), or ""."""
    amd = _amd()
    return amd.embedded_lyrics(abs_path) if amd is not None else ""


def has_lyrics_stream(abs_path):
    """! @brief A video with a subtitle stream (a lyric video's own lyrics)."""
    if not shutil.which("ffprobe"):
        return False
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s",
                              "-show_entries", "stream=index", "-of", "csv=p=0", abs_path],
                             capture_output=True, text=True, timeout=30).stdout
    except Exception:
        return False
    return bool(out.strip())


def read_lyrics(abs_path):
    """! @brief The song's lyrics: {"source": "lrc" | "embedded" | "", "lines", "synced", "text"}."""
    text, source = "", ""
    lp = lrc_path(abs_path)
    if os.path.exists(lp):
        try:
            with open(lp, encoding="utf-8", errors="replace") as fh:
                text, source = fh.read(), "lrc"
        except OSError:
            pass
    if not text:
        text = embedded_lyrics(abs_path)
        source = "embedded" if text else ""
    lines, synced = parse_lrc(text)
    return {"source": source, "lines": lines, "synced": synced,
            "text": "\n".join(ln["text"] for ln in lines)}


def _http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            return json.loads(r.read().decode("utf-8", "replace") or "null")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def fetch_lyrics(title, artist, album="", duration=0.0):
    """! @brief Lyrics from LRCLIB: {"synced": lrc text | "", "plain": text | ""} or None.
    The exact match first (title, artist, album, duration), else the closest search hit."""
    q = {"track_name": title, "artist_name": artist}
    if album:
        q["album_name"] = album
    if duration:
        q["duration"] = int(round(duration))
    hit = _http_json(f"{LRCLIB}/get?" + urllib.parse.urlencode(q))
    if not hit:
        found = _http_json(f"{LRCLIB}/search?" + urllib.parse.urlencode(
            {"track_name": title, "artist_name": artist})) or []
        if duration:
            found = [h for h in found if abs(float(h.get("duration") or 0) - duration) <= 4]
        hit = found[0] if found else None
    if not hit or hit.get("instrumental"):
        return None
    synced, plain = hit.get("syncedLyrics") or "", hit.get("plainLyrics") or ""
    return {"synced": synced, "plain": plain} if (synced or plain) else None


def save_lyrics(abs_path, got):
    """! @brief Write fetched lyrics beside the song as <name>.lrc (synced, else plain lines)."""
    text = (got or {}).get("synced") or (got or {}).get("plain") or ""
    if not text.strip():
        return False
    with open(lrc_path(abs_path), "w", encoding="utf-8") as fh:
        fh.write(text.rstrip() + "\n")
    return True


def find_lyrics(abs_path, tags, force=False):
    """! @brief Fetch and save lyrics for one song. @return "saved" | the reason it didn't."""
    if not force:
        if os.path.exists(lrc_path(abs_path)) or embedded_lyrics(abs_path):
            return "has lyrics"
        if CTX.get("is_video", lambda p: False)(abs_path) and has_lyrics_stream(abs_path):
            return "video has lyrics"
    title, artist = (tags.get("title") or "").strip(), (tags.get("artist") or tags.get("albumartist") or "").strip()
    if not title or not artist:
        return "no title / artist"
    got = fetch_lyrics(title, artist, tags.get("album") or "", float(tags.get("duration") or 0))
    if not got:
        return "not found"
    return "saved" if save_lyrics(abs_path, got) else "not found"


# -- tags -----------------------------------------------------------------------------
_LEAD_NUM = re.compile(r"^\s*(?:\d{1,3}\s*[-._)]\s*|\d{1,3}\s+)")


def _fold(s):
    return re.sub(r"[^\w]+", " ", ml._fold(ml.clean_title(str(s or "")))).strip()


def guess_from_name(rel):
    """! @brief {title, artist} from a file name: "Artist - Title", "01 - Title", "Title"."""
    stem = _LEAD_NUM.sub("", os.path.splitext(os.path.basename(rel))[0]).strip()
    if " - " in stem:
        a, t = stem.split(" - ", 1)
        return {"artist": a.strip(), "title": t.strip()}
    return {"title": stem, "artist": ""}


def _accept(query, fields):
    """! @brief A candidate is this song: same title, and the same artist when we know it."""
    t, ct = _fold(query.get("title")), _fold(fields.get("title"))
    if not t or not ct or not (t == ct or ct.startswith(t) or t.startswith(ct)):
        return False
    a = _fold(query.get("artist"))
    if a:
        ca = _fold(fields.get("artist") or fields.get("albumartist"))
        return bool(ca) and (a == ca or a in ca or ca in a)
    return True


def _hand_tags(reg, rel, tags):
    """! @brief A lookup's tags (a music source's genres) to the tagging service; skipped
    while tagging is off or the metadata-source hub is too old to hand them over."""
    tg = CTX["host"].get_service("tagging")
    if tg is None or not tags or not hasattr(reg, "apply_tags"):
        return
    try:
        res = reg.apply_tags(tg, rel, tags)
    except Exception as e:
        res = {"success": False, "error": str(e)}
    if res and not res.get("success"):
        CTX["host"].logger.warning(f"music import: tags for {rel}: {res.get('error')}")


def fill_tags(rel, abs_path, tags, overwrite=False):
    """! @brief Fill the song's missing tags from the metadata sources, into the file.
    @return the fields written ({} when nothing was missing or nothing matched)."""
    reg = CTX["host"].get_service("metasrc")
    if reg is None or not hasattr(reg, "best"):
        return {}
    if not overwrite and all(tags.get(k) for k in _WANTED):
        return {}
    guess = guess_from_name(rel)
    title = tags.get("title") or guess["title"]
    artist = tags.get("artist") or tags.get("albumartist") or guess["artist"]
    query = {"rel_path": rel, "abs_path": abs_path, "current": {k: tags.get(k) for k in _FILL_KEYS},
             "title": title, "artist": artist, "album": tags.get("album") or "",
             "q": " ".join(x for x in (artist, title) if x)}
    _sid, fields = reg.best("music", query, accept=_accept, log=CTX["host"].logger.warning)
    if not fields:
        return {}
    _hand_tags(reg, rel, fields.get("tags"))
    out = {}
    for k in _FILL_KEYS:
        v = fields.get(k)
        if v in (None, "", [], {}):
            continue
        if overwrite or tags.get(k) in (None, "", 0):
            out[k] = v
    if out and _amd().write_tags(abs_path, out):
        tags.update(out)
        return out
    return {}


# -- organize -------------------------------------------------------------------------
_DEFAULT_TEMPLATE = "{artist|default:Unknown artist}/{album|default:Unknown album}"


def _clean(seg):
    seg = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(seg or "")).strip(" .")
    return seg[:120]


def organize_target(rel, tags):
    """! @brief Where the song goes in the music library ("" when its tags can't say):
    music/<template>/<file name>, or users/<name>/music/... for a personal file."""
    host = CTX["host"]
    artist = tags.get("albumartist") or tags.get("artist") or ""
    album = tags.get("album") or ""
    if not artist and not album:
        return ""
    sid, user, _inner = host.core.library_section(rel)
    parts = rel.split("/")
    if sid == "music":
        root = "/".join(parts[:3] if user else parts[:1])
    else:
        # into the library's folder as it is on disk ("Music" and "music" are one library)
        owner = parts[1] if len(parts) >= 3 and parts[0].lower() == "users" else None
        root = host.media.section_root("music", host.media_dir, owner)
    saved = host.config.get("reorganize_library_templates")
    tpl = (saved or {}).get("music") if isinstance(saved, dict) else None
    tpl = tpl or _DEFAULT_TEMPLATE
    name, ext = os.path.splitext(os.path.basename(rel))
    ctx = {"artist": artist, "album": album, "title": tags.get("title") or "",
           "genre": tags.get("genre") or "", "year": str(tags.get("year") or "")[:4],
           "name": name, "ext": ext, "kind": "audio"}
    svc = host.get_service("reorganize")
    if svc and callable(svc.get("render")):
        inner = svc["render"](tpl, ctx, getattr(host.media, "clean_filename", None))
    else:
        segs = []
        for seg in tpl.split("/"):
            def tok(m):
                key, _, dflt = m.group(1).partition("|default:")
                return ctx.get(key.strip()) or dflt
            segs.append(_clean(re.sub(r"\{([^}]+)\}", tok, seg)))
        inner = "/".join(s for s in segs if s) + "/" + name + ext
    return f"{root}/{inner}".strip("/") if inner else ""


# -- steps ------------------------------------------------------------------------------
def step_load(items, o, env):
    """! @brief Resolve the file and read its tags."""
    host = CTX["host"]
    for it in items:
        ap = host.safe_path(host.media_dir, it["rel"])
        if not ap or not os.path.exists(ap):
            it["_stop"] = "missing"
            continue
        it["abs"] = ap
        it["tags"] = _amd().read_tags(ap)
        it.setdefault("log", [])


def step_fill_tags(items, o, env):
    for it in items:
        try:
            got = fill_tags(it["rel"], it["abs"], it["tags"], overwrite=bool(o.get("overwrite")))
        except Exception as e:
            it["log"].append(f"tags: {e}")
            continue
        if got:
            it["log"].append("tags: " + ", ".join(sorted(got)))


def step_lyrics(items, o, env):
    for it in items:
        try:
            why = find_lyrics(it["abs"], it["tags"], force=bool(it.get("force_lyrics")))
        except Exception as e:
            why = f"error: {e}"
        it["lyrics"] = why
        it["log"].append(f"lyrics: {why}")


def step_organize(items, o, env):
    host = CTX["host"]
    for it in items:
        want = it.get("organize")
        if want is None:
            want = bool(host.config.get("music_organize_on_upload", False))
        if not want:
            continue
        target = organize_target(it["rel"], it["tags"])
        if not target or target.lower() == it["rel"].lower():
            it["log"].append("organize: " + ("no artist / album" if not target else "in place"))
            continue
        base, ext = os.path.splitext(target)
        n = 1
        while os.path.exists(host.safe_path(host.media_dir, target) or ""):
            n += 1
            target = f"{base} ({n}){ext}"
        ok, err = host.core.move_file(it["rel"], target)
        if ok:
            it["log"].append(f"organize: {it['rel']} -> {target}")
            it["rel"], it["abs"] = target, host.safe_path(host.media_dir, target)
        else:
            it["log"].append(f"organize: {err}")


def step_index(items, o, env):
    for it in items:
        try:
            CTX["file_index"](it["rel"], it["abs"], force=True)
        except Exception as e:
            it["log"].append(f"index: {e}")


def step_embed(items, o, env):
    """! @brief The audio embedding of each uploaded song of the music library, with the
    step's model (else the Models tab's pick)."""
    host = CTX["host"]
    for it in items:
        if not host.db().execute("SELECT 1 FROM music WHERE rel_path=?", (it["rel"],)).fetchone():
            continue                        # not a track of the music library
        try:
            CTX["embed_one"](it["rel"], it["abs"], CTX["embed_provider"](o.get("backend")))
        except Exception as e:
            it["log"].append(f"embed: {e}")


def _metasrc_status(env=None):
    reg = CTX["host"].get_service("metasrc")
    if reg is None or not hasattr(reg, "for_kind"):
        return {"ok": False, "reason": "the metadata sources module is off"}
    if not any(reg.available(s) for s in reg.for_kind("music")):
        return {"ok": False, "reason": "no music metadata source is on"}
    return {"ok": True}


def _embed_status(env=None):
    prov = CTX["host"].broker.provider_for("embed.audio")
    if prov is None or not prov.available():
        return {"ok": False, "reason": "no audio embedding model picked"}
    return {"ok": True}


STEPS = [
    {"id": "music.import_load", "label": "Read tags", "locked": True, "run": step_load,
     "summary": "Read the song's tags."},
    {"id": "music.fill_tags", "label": "Fill missing tags", "run": step_fill_tags, "status": _metasrc_status,
     "summary": "Missing title, artist, album, year or track number from the metadata sources "
                "(only a match on title and artist), written into the file.",
     "options": [{"key": "overwrite", "label": "Overwrite tags the file has", "kind": "toggle", "default": False}]},
    {"id": "music.lyrics", "label": "Lyrics", "run": step_lyrics,
     "summary": "Lyrics from LRCLIB (synced when available) saved beside the song as .lrc, unless "
                "it has lyrics already or is a video with its own."},
    {"id": "music.organize", "label": "Organize into the music library", "run": step_organize,
     "summary": "Move the song to music/<artist>/<album>/ (the reorganize module's music template) "
                "when the upload asks for it or the server's setting is on."},
    {"id": "music.index", "label": "Index", "locked": True, "run": step_index,
     "summary": "The music library's row and the song's picture."},
    {"id": "music.embed", "label": "Audio embedding", "run": step_embed, "status": _embed_status,
     "summary": "The audio embedding for similar songs, radio and shuffle-by.",
     "options": [{"key": "backend", "label": "Model", "kind": "select", "default": "picked",
                  "choices": lambda: CTX["provider_choices"]()}]},
]
DEFAULT = [s["id"] for s in STEPS]


def run(items):
    """! @brief Run the pipeline over [{"rel", "organize"?, "force_lyrics"?}] (changed in
    place: rel follows a move, log says what happened)."""
    host = CTX["host"]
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
                host.logger.error(f"music import {st['id']}: {e}")
    return {"pipeline": PID}


# -- the upload queue -------------------------------------------------------------------
_q = queue.Queue()
_worker = {"thread": None}


def _work():
    while True:
        batch = [_q.get()]
        while len(batch) < 16:
            try:
                batch.append(_q.get_nowait())
            except queue.Empty:
                break
        try:
            run(batch)
            for it in batch:
                CTX["host"].logger.info(f"music import {it['rel']}: " + "; ".join(it.get("log") or []))
        except Exception as e:
            CTX["host"].logger.error(f"music import: {e}")


def enqueue(rel, organize=None):
    """! @brief Queue one uploaded song."""
    if _worker["thread"] is None or not _worker["thread"].is_alive():
        _worker["thread"] = threading.Thread(target=_work, name="music-import", daemon=True)
        _worker["thread"].start()
    _q.put({"rel": rel, "organize": organize})


def upload_hint():
    """! @brief The upload's "_organize_music" hint (True / False), None when it gave none."""
    if not has_request_context():
        return None
    try:
        meta = json.loads(request.form.get("metadata") or "{}")
    except (TypeError, ValueError):
        return None
    v = meta.get("_organize_music") if isinstance(meta, dict) else None
    return None if v is None else bool(v)


def register(host, *, file_index, embed_one, is_video, tr, provider_choices, embed_provider):
    """! @brief Settings, pipeline steps, routes. Called by the music module.
    @param provider_choices  fn() -> the embed step's model choices (music_identify's).
    @param embed_provider    fn(option value) -> provider id, None for the Models tab pick."""
    CTX.update(host=host, file_index=file_index, embed_one=embed_one, is_video=is_video,
               provider_choices=provider_choices, embed_provider=embed_provider)
    truthy = lambda v: str(v).strip().lower() not in ("0", "false", "no", "off", "")
    host.add_config_key("music_import_on_upload", default=True, validate=truthy)
    host.add_config_key("music_organize_on_upload", default=False, validate=truthy)
    host.add_settings_field(key="music_import_on_upload", label="Run the music import pipeline on uploaded songs",
                            kind="toggle", pane="media", section="audio",
                            help="Fill missing tags, find lyrics, index and embed (Settings > Pipeline: Music import).")
    host.add_settings_field(key="music_organize_on_upload", label="Organize uploaded songs into the music library",
                            kind="toggle", pane="media", section="audio",
                            help="Move each song to music/<artist>/<album>/ by its tags. "
                                 "upload.py --organize-music / --no-organize-music decide per upload.")
    def _register_pipeline():
        """! @brief The steps on the task_pipeline service (its module may load after this one)."""
        svc = host.get_service("task_pipeline")
        if not svc:
            return
        for s in STEPS:
            svc["register_step"]({**s, "module_id": "music"})
        svc["register_pipeline"](PID, label="Music import", steps=DEFAULT, module_id="music",
                                 summary="What happens to an uploaded song: missing tags, lyrics, "
                                         "organizing into the library, index and audio embedding.")
        _registered[0] = True
    _register_pipeline()
    if not _registered[0]:
        host.on_startup(_register_pipeline)

    def _rel_arg(d):
        rel = str(d.get("rel_path") or "").strip("/")
        if not rel or not host.check_path(rel, write=False):
            return None, None
        ap = host.safe_path(host.media_dir, rel)
        return (rel, ap) if ap and os.path.exists(ap) else (None, None)

    def api_lyrics():
        """! @brief GET ?rel_path= -> {source, synced, lines: [{t, text}], text}."""
        rel, ap = _rel_arg(request.args)
        if not rel:
            return jsonify({"success": False, "error": host.core.t("errors.file_not_found", None)}), 404
        return jsonify({"success": True, "rel_path": rel, **read_lyrics(ap)})

    def api_lyrics_fetch():
        """! @brief POST {rel_path, force?}: look the lyrics up now; -> the lyrics, and why not."""
        d = request.get_json(silent=True) or {}
        rel, ap = _rel_arg(d)
        if not rel:
            return jsonify({"success": False, "error": host.core.t("errors.file_not_found", None)}), 404
        try:
            why = find_lyrics(ap, _amd().read_tags(ap), force=bool(d.get("force")))
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 502
        return jsonify({"success": True, "result": why, "rel_path": rel, **read_lyrics(ap)})

    def api_import():
        """! @brief POST {rel_paths: [...], organize?}: run the import pipeline on songs
        already in the library (in the request: a handful at a time)."""
        d = request.get_json(silent=True) or {}
        rels = [str(r).strip("/") for r in (d.get("rel_paths") or []) if str(r).strip()][:200]
        rels = [r for r in rels if host.check_path(r, write=True)]
        if not rels:
            return jsonify({"success": False, "error": host.core.t("errors.nothing_selected", None)}), 400
        org = d.get("organize")
        items = [{"rel": r, "organize": None if org is None else bool(org)} for r in rels]
        report = run(items)
        return jsonify({"success": True, "items": [{"rel_path": it["rel"], "log": it.get("log", []),
                                                    "stopped": it.get("_stop")} for it in items],
                        "report": report})

    host.add_route("/api/music/lyrics", api_lyrics, feature="tab.music")
    host.add_route("/api/music/lyrics/fetch", api_lyrics_fetch, methods=["POST"], feature="tab.music",
                   level="write")
    host.add_route("/api/music/import", api_import, methods=["POST"], feature="tab.music", level="write")
