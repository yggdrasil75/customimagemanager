"""! @file
@brief Music identify pipeline: work out what each song in the music library really is,
correct its tags and file name, and gather what is known about it.

Steps (task_pipeline steps of the "music_identify" pipeline, edited in Settings ->
Pipeline; without the task_pipeline module the default steps run in order):

  music.id_load         the file, its tags, what its path says (Artist/Album/NN - Title)
                        and its locked fields (locked)
  music.id_fingerprint  the song's sound looked up on AcoustID (the `acoustid` service,
                        metasrc_acoustid): a MusicBrainz recording and a score
  music.id_lookup       the recording's details by MBID (`musicbrainz_detail`: credits,
                        label, dates, the release it is on); without a fingerprint match,
                        the metadata sources by tags / file name (a text match)
  music.id_correct      tags corrected in the file: a confident fingerprint match (score
                        at least the threshold) replaces wrong title / artist / album /
                        track / year, anything else only fills blanks; MusicBrainz and
                        AcoustID ids into the file's own tags, credits and the rest into
                        the file's cim data (core.set_file_data, key "music_identify")
  music.id_rename       the file moved to <section>/<album artist>/<album>/NN - Title.ext
                        (Plex) when its name or folder is wrong; or only reported
  music.id_extra        album cover from the Cover Art Archive (cover.jpg in the album
                        folder), the artist's picture and Wikipedia summary in the artist
                        folder, when they are missing
  music.genres          genres regrouped on the genre tree (off by default here; the
                        "music_genres" pipeline runs just this over the library): the
                        genre field gets the tree's spellings ("hard-rock" -> Hard Rock),
                        each genre is tagged with its place in the tree
                        (genre:Rock|Hard Rock, through the tagging service) and flat genre
                        tags the tree now covers are dropped
  music.id_index        the music library's row (locked)
  music.id_embed        the audio embedding (similar songs, radio, shuffle-by) with the
                        model the step names, else the Models tab's pick (Models > Music
                        models); vectors a track has in that model's space are kept
  music.id_cluster      the music library clustered again, once at the end of a library
                        run (the background job's last batch, the Music pipeline's
                        background sweep when it runs out of tracks); a run on a few
                        chosen songs leaves the clusters alone

Manual edits win: the fields in the file's cim data "music_identify".locked (the Track,
Album and Artist editors put them there) are never changed, and "lock_all" leaves the
song alone (no correction, no rename).

/api/music/identify runs it on chosen songs (inline for a few, else a background job)
or on the whole music section; /api/music/identify/status is the job's view.
"""
import os
import re
import threading
import time

from flask import jsonify, request

from . import music_import as mi
from . import genres as gnr

PID = "music_identify"
## @brief The pipeline that only regroups genres (read, regroup, index).
GENRES_PID = "music_genres"
## @brief The Music pipeline capability (Settings > Models: the head of the music models,
# its "run in the background" switch runs this pipeline over the library).
CAP = "music.pipeline"
## @brief The audio embedding capability the embed step uses.
EMBED_CAP = "embed.audio"
DATA_KEY = "music_identify"
## @brief Tags a confident fingerprint match may correct (replace when they differ).
CORRECTABLE = ("title", "artist", "album", "albumartist", "year", "track", "disc")
## @brief Tags only ever filled when blank (a folksonomy genre must not replace yours).
FILL_ONLY = ("genre", "composer")
## @brief Every field the editors may lock.
LOCKABLE = CORRECTABLE + FILL_ONLY + ("filename", "cover", "artist_picture", "artist_bio", "label")
## @brief The pipeline's flag for "leave this song alone".
LOCK_ALL = "lock_all"
## @brief Confidence given to a text (tag / file name) match: below any sane threshold,
# so a text match only ever fills blanks.
TEXT_CONFIDENCE = 0.5

## @brief The file's own tag names for the ids, per tag format.
_ID3_IDS = {"musicbrainz_recordingid": "TXXX:MusicBrainz Track Id",
            "musicbrainz_albumid": "TXXX:MusicBrainz Album Id",
            "musicbrainz_artistid": "TXXX:MusicBrainz Artist Id",
            "musicbrainz_albumartistid": "TXXX:MusicBrainz Album Artist Id",
            "musicbrainz_releasegroupid": "TXXX:MusicBrainz Release Group Id",
            "acoustid_id": "TXXX:Acoustid Id", "isrc": "TSRC", "label": "TPUB",
            "artistsort": "TSOP", "albumartistsort": "TSO2"}
_VORBIS_IDS = {"musicbrainz_recordingid": "MUSICBRAINZ_TRACKID",
               "musicbrainz_albumid": "MUSICBRAINZ_ALBUMID",
               "musicbrainz_artistid": "MUSICBRAINZ_ARTISTID",
               "musicbrainz_albumartistid": "MUSICBRAINZ_ALBUMARTISTID",
               "musicbrainz_releasegroupid": "MUSICBRAINZ_RELEASEGROUPID",
               "acoustid_id": "ACOUSTID_ID", "isrc": "ISRC", "label": "LABEL",
               "artistsort": "ARTISTSORT", "albumartistsort": "ALBUMARTISTSORT",
               "tracktotal": "TRACKTOTAL", "disctotal": "DISCTOTAL"}
_MP4_IDS = {k: "----:com.apple.iTunes:" + v for k, v in (
    ("musicbrainz_recordingid", "MusicBrainz Track Id"), ("musicbrainz_albumid", "MusicBrainz Album Id"),
    ("musicbrainz_artistid", "MusicBrainz Artist Id"),
    ("musicbrainz_albumartistid", "MusicBrainz Album Artist Id"),
    ("musicbrainz_releasegroupid", "MusicBrainz Release Group Id"),
    ("acoustid_id", "Acoustid Id"), ("isrc", "ISRC"), ("label", "LABEL"))}
_MP4_IDS.update(artistsort="soar", albumartistsort="soaa")
_TAG_FORMATS = ((_ID3_IDS, {".mp3", ".aac", ".aiff", ".aif", ".wav"}),
                (_VORBIS_IDS, {".flac", ".ogg", ".oga", ".opus", ".spx"}),
                (_MP4_IDS, {".m4a", ".m4p", ".mp4", ".m4b"}))
## @brief Every id the identify pipeline keeps (the editors show them).
ID_KEYS = ("musicbrainz_recordingid", "musicbrainz_albumid", "musicbrainz_artistid",
           "musicbrainz_albumartistid", "musicbrainz_releasegroupid", "acoustid_id", "isrc")
## @brief Every raw value the editors read and write (the ids, label, sort names, totals).
RAW_KEYS = tuple(_VORBIS_IDS)

_LEAD_TRACK = re.compile(r"^\s*(?:(?P<disc>\d)[-.])?(?P<track>\d{1,3})\s*(?:[-._)]\s*|\s+)(?=\S)")
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# set by register(): the music module's helpers
CTX = {}
_registered = [False]
_JOB = {"running": False, "total": 0, "done": 0, "started": None, "finished": None,
        "counts": {}, "errors": [], "log": []}
_job_lock = threading.Lock()


# -- pure helpers ---------------------------------------------------------------------
def parse_path(inner):
    """! @brief What a path inside the music section says about the song.
    @param inner  the path relative to the section ("Artist/Album/01 - Title.flac").
    @return {"artist", "album", "title", "track", "disc"} ("" / None where it says nothing)."""
    parts = [p for p in str(inner or "").replace("\\", "/").split("/") if p]
    out = {"artist": "", "album": "", "title": "", "track": None, "disc": None}
    if not parts:
        return out
    stem = os.path.splitext(parts[-1])[0]
    m = _LEAD_TRACK.match(stem)
    if m:
        out["track"] = int(m.group("track"))
        out["disc"] = int(m.group("disc")) if m.group("disc") else None
        stem = stem[m.end():]
    if " - " in stem:
        a, t = stem.split(" - ", 1)
        out["artist"], out["title"] = a.strip(), t.strip()
    else:
        out["title"] = stem.strip()
    if len(parts) >= 3:
        out["artist"] = out["artist"] or parts[-3]
        out["album"] = parts[-2]
    elif len(parts) == 2:
        out["artist"] = out["artist"] or parts[0]
    return out


def _num(v):
    """! @brief The leading number of a tag value ("3/12" -> 3), None for none."""
    m = re.match(r"\s*(\d+)", str(v if v is not None else ""))
    return int(m.group(1)) if m else None


def same_value(key, a, b):
    """! @brief Do two values of a tag mean the same (case, punctuation, "3/12" vs 3)."""
    if key in ("track", "disc"):
        return _num(a) == _num(b)
    if key == "year":
        return str(a or "")[:4] == str(b or "")[:4]
    return mi._fold(a) == mi._fold(b)


def plan_corrections(tags, found, confidence, threshold, mode="overwrite", locked=()):
    """! @brief The tag patch to write: blanks filled from `found`; with a confident match
    (confidence >= threshold) and mode "overwrite", wrong CORRECTABLE tags replaced.
    Locked fields are never in it."""
    patch = {}
    replace = mode == "overwrite" and confidence >= threshold
    for k in CORRECTABLE + FILL_ONLY:
        v = found.get(k)
        if k in locked or v in (None, "", [], {}):
            continue
        cur = tags.get(k)
        if cur in (None, "", 0):
            patch[k] = v
        elif replace and k in CORRECTABLE and not same_value(k, cur, v):
            patch[k] = v
    if "year" in patch:
        patch["year"] = str(patch["year"])[:4]
    return patch


def raw_id_patch(ext, ids):
    """! @brief The file's own tags for the ids ({"musicbrainz_albumid": ..., ...}) in the
    tag format of `ext`, {} for a format without one here."""
    for names, exts in _TAG_FORMATS:
        if ext.lower() in exts:
            out = {}
            for k, v in (ids or {}).items():
                if k in names and v not in (None, "", [], {}):
                    out[names[k]] = [str(x) for x in v] if isinstance(v, (list, tuple)) else str(v)
            return out
    return {}


def read_ids(ext, raw):
    """! @brief The ids a file's raw tags hold (the inverse of raw_id_patch)."""
    for names, exts in _TAG_FORMATS:
        if ext.lower() in exts:
            low = {str(k).lower(): v for k, v in (raw or {}).items()}
            out = {}
            for k, tag in names.items():
                v = low.get(tag.lower())
                if v not in (None, "", []):
                    out[k] = v
            return out
    return {}


def clean_segment(seg, limit=120):
    """! @brief A folder / file name part with no character a file system refuses."""
    return _BAD.sub("_", str(seg or "")).strip(" .")[:limit]


def target_name(tags, ext, disc_count=None):
    """! @brief "NN - Title.ext" ("D-NN - Title.ext" on a multi-disc album), "" without a title."""
    title = clean_segment(tags.get("title"))
    if not title:
        return ""
    track, disc = _num(tags.get("track")), _num(tags.get("disc"))
    multi = (disc_count or 0) > 1 or (disc or 0) > 1
    if track:
        lead = f"{disc}-{track:02d}" if multi and disc else f"{track:02d}"
        return f"{lead} - {title}{ext}"
    return f"{title}{ext}"


def target_rel(root, tags, ext, disc_count=None):
    """! @brief Where a song belongs: root/<album artist>/<album>/<target_name>, "" when
    its tags can't say (no artist, album or title)."""
    artist = clean_segment(tags.get("albumartist") or tags.get("artist"))
    album = clean_segment(tags.get("album"))
    name = target_name(tags, ext, disc_count)
    if not (artist and album and name):
        return ""
    return "/".join(x for x in (root.strip("/"), artist, album, name) if x)


# -- the app side -----------------------------------------------------------------------
def _host():
    """! @brief The host register() kept."""
    return CTX["host"]


def _amd():
    """! @brief The music_metadata service (tag read / write)."""
    return _host().get_service("music_metadata")


def file_info(rel):
    """! @brief The file's cim data under "music_identify" ({} when none)."""
    try:
        return _host().core.file_data(rel, DATA_KEY) or {}
    except Exception:
        return {}


def locked_fields(rel):
    """! @brief (set of locked field names, lock_all) of a song."""
    info = file_info(rel)
    return set(info.get("locked") or ()), bool(info.get(LOCK_ALL))


def lock(rel, fields=(), lock_all=None):
    """! @brief Mark fields as edited by hand (the pipeline never changes them again);
    lock_all True / False sets or clears the "leave this song alone" flag."""
    have, was_all = locked_fields(rel)
    want = sorted(have | {f for f in fields if f in LOCKABLE})
    if want == sorted(have) and (lock_all is None or bool(lock_all) == was_all):
        return None
    changes = {"locked": want or None}
    if lock_all is not None:
        changes[LOCK_ALL] = True if lock_all else None
    return set_info(rel, **changes)


def set_info(rel, **changes):
    """! @brief Merge keys into the song's cim data "music_identify" (None removes one)."""
    info = dict(file_info(rel))
    for k, v in changes.items():
        if v is None:
            info.pop(k, None)
        else:
            info[k] = v
    return _host().core.set_file_data(rel, DATA_KEY, info or None)


def _section_root(rel):
    """! @brief (root rel of the song's music section, inner path) or ("", "") outside one."""
    sid, _user, inner = _host().core.library_section(rel)
    if sid != "music" or not inner:
        return "", ""
    return rel[:len(rel) - len(inner)].rstrip("/"), inner


# -- steps ------------------------------------------------------------------------------
def step_load(items, o, env):
    """! @brief Resolve the file, read its tags, its path and its locks."""
    host = _host()
    for it in items:
        it.setdefault("log", [])
        ap = host.safe_path(host.media_dir, it["rel"])
        if not ap or not os.path.exists(ap):
            it["_stop"] = "missing"
            continue
        root, inner = _section_root(it["rel"])
        it.update(abs=ap, root=root, tags=_amd().read_tags(ap) or {},
                  path=parse_path(inner or os.path.basename(it["rel"])), found={}, ids={},
                  confidence=0.0, source="")
        it["locked"], it["lock_all"] = locked_fields(it["rel"])


def _acoustid_status(env=None):
    """! @brief Can the fingerprint step run: the AcoustID module is on, has a key and fpcalc."""
    svc = _host().get_service("acoustid")
    if svc is None:
        return {"ok": False, "reason": "the AcoustID module is off"}
    return svc.status()


def step_fingerprint(items, o, env):
    """! @brief Look each song's sound up on AcoustID; keep the best match."""
    svc = _host().get_service("acoustid")
    min_score = float(o.get("min_score") or 0)
    for it in items:
        if it.get("lock_all"):
            continue
        try:
            matches = svc.identify(it["abs"])
        except Exception as e:
            it["log"].append(f"fingerprint: {e}")
            continue
        m = next((x for x in matches if x["score"] >= min_score), None)
        if not m:
            it["log"].append("fingerprint: no match")
            continue
        tags = it["tags"]
        rel = svc.pick_release(m, tags.get("album") or it["path"]["album"], tags.get("year") or "")
        it["match"] = m
        it["found"] = svc.match_fields(m, rel)
        it["confidence"], it["source"] = float(m["score"]), "acoustid"
        it["log"].append(f"fingerprint: {m['title']} - {m['artist']} ({round(m['score'] * 100)}%)")


def _query(it):
    """! @brief The metasrc music query for a song: its tags, else its path."""
    tags, path = it["tags"], it["path"]
    title = tags.get("title") or path["title"]
    artist = tags.get("artist") or tags.get("albumartist") or path["artist"]
    return {"rel_path": it["rel"], "abs_path": it["abs"], "current": dict(tags),
            "title": title, "artist": artist, "album": tags.get("album") or path["album"],
            "q": " ".join(x for x in (artist, title) if x)}


def step_lookup(items, o, env):
    """! @brief A fingerprinted song's details by MBID; others by text from the sources."""
    host = _host()
    mbd, reg = host.get_service("musicbrainz_detail"), host.get_service("metasrc")
    for it in items:
        if it.get("lock_all"):
            continue
        found = it["found"]
        rid = found.get("musicbrainz_recordingid")
        if rid:          # the fingerprint's ids stand even when the details can't be read
            it["ids"] = {k: v for k, v in found.items() if k in ID_KEYS and v}
        if rid and mbd is not None:
            try:
                det = mbd.fields(rid, found.get("musicbrainz_albumid") or "")
            except Exception as e:
                it["log"].append(f"lookup: {e}")
                det = {}
            if det:
                extra = det.pop("extra", {})
                ids = {k: v for k, v in found.items() if k in ID_KEYS and v}
                ids.update({k: v for k, v in (extra.get("ids") or {}).items() if v})
                it["ids"], it["extra"] = ids, extra
                it["found"] = {**found, **{k: v for k, v in det.items() if v not in (None, "", [])}}
                it["log"].append("lookup: musicbrainz")
            continue
        if rid:
            continue
        if reg is None or not hasattr(reg, "best"):
            continue
        q = _query(it)
        if not q["title"]:
            continue
        try:
            sid, fields = reg.best("music", q, accept=mi._accept, log=host.logger.warning)
        except Exception as e:
            it["log"].append(f"lookup: {e}")
            continue
        if fields:
            it["found"], it["confidence"], it["source"] = fields, TEXT_CONFIDENCE, sid or "text"
            it["log"].append(f"lookup: {sid} (by name)")
        else:
            # the path knows more than the tags: fill blanks from it
            it["found"] = {k: v for k, v in it["path"].items() if v not in (None, "")}
            it["confidence"], it["source"] = TEXT_CONFIDENCE, "path"


def _extra_info(it):
    """! @brief What the cim data keeps beyond the tags: credits, release, ids."""
    ex = it.get("extra") or {}
    rec, rel = ex.get("recording") or {}, ex.get("release") or {}
    out = {"source": it["source"], "score": round(it["confidence"], 3), "identified": int(time.time()),
           "ids": it.get("ids") or {}}
    credits = {k: rec.get(k) for k in ("composers", "lyricists", "writers", "performers", "producers")
               if rec.get(k)}
    if credits:
        out["credits"] = credits
    release = {k: rel.get(k) for k in ("labels", "catalog_numbers", "date", "original_date", "country",
                                       "status", "barcode", "release_type", "secondary_types",
                                       "track_count", "disc_count") if rel.get(k)}
    if release:
        out["release"] = release
    if rec.get("isrcs"):
        out["isrcs"] = rec["isrcs"]
    return out


def step_correct(items, o, env):
    """! @brief Write the corrected tags, the ids and the gathered info."""
    host = _host()
    threshold = float(o.get("threshold") or 0.85)
    mode = o.get("mode") or "overwrite"
    tagger = host.get_service("tagging")
    reg = host.get_service("metasrc")
    for it in items:
        if it.get("lock_all") or not it["found"]:
            continue
        it["confident"] = it["confidence"] >= threshold
        patch = plan_corrections(it["tags"], it["found"], it["confidence"], threshold, mode, it["locked"])
        if patch:
            res = host.core.update_file(it["rel"], set=patch)
            if res.get("success"):
                it["tags"].update(patch)
                it["log"].append("tags: " + ", ".join(f"{k}={patch[k]}" for k in sorted(patch)))
                it["corrected"] = sorted(patch)
            else:
                it["log"].append(f"tags: {res.get('error') or 'write failed'}")
        ids = dict(it.get("ids") or {})
        labels = ((it.get("extra") or {}).get("release") or {}).get("labels") or []
        if labels and "label" not in it["locked"]:
            ids["label"] = labels[0]
        isrcs = (((it.get("extra") or {}).get("recording") or {}).get("isrcs") or [])[:1]
        if isrcs:
            ids["isrc"] = isrcs[0]
        raw = raw_id_patch(os.path.splitext(it["abs"])[1], ids)
        if raw:
            res = host.core.update_file(it["rel"], patch={"audio": raw})
            if not res.get("success"):
                it["log"].append(f"ids: {res.get('error') or 'write failed'}")
        if it["source"] in ("acoustid",) or it.get("extra"):
            try:
                set_info(it["rel"], **_extra_info(it))
            except Exception as e:
                it["log"].append(f"info: {e}")
        tags = it["found"].get("tags")
        if tags and tagger is not None and reg is not None and hasattr(reg, "apply_tags"):
            try:
                reg.apply_tags(tagger, it["rel"], tags)
            except Exception as e:
                it["log"].append(f"genre tags: {e}")


def step_rename(items, o, env):
    """! @brief Move each song to <section>/<album artist>/<album>/NN - Title.ext."""
    host = _host()
    mode = o.get("mode") or "move"
    only = o.get("only") or "tags"
    for it in items:
        if it.get("lock_all") or "filename" in it["locked"] or not it.get("root"):
            continue
        if only == "identified" and not it.get("confident"):
            continue
        ext = os.path.splitext(it["rel"])[1]
        disc_count = ((it.get("extra") or {}).get("release") or {}).get("disc_count")
        target = target_rel(it["root"], it["tags"], ext, disc_count)
        if not target or target == it["rel"]:
            continue
        if target.lower() == it["rel"].lower() and mode == "report":
            continue
        base, n = target[:-len(ext)] if ext else target, 1
        while target.lower() != it["rel"].lower() and os.path.exists(host.safe_path(host.media_dir, target) or ""):
            n += 1
            target = f"{base} ({n}){ext}"
        if mode == "report":
            it["rename_to"] = target
            it["log"].append(f"rename: would move to {target}")
            continue
        ok, err = host.core.move_file(it["rel"], target)
        if ok:
            it["log"].append(f"rename: {it['rel']} -> {target}")
            it["renamed_from"] = it["rel"]
            it["rel"], it["abs"] = target, host.safe_path(host.media_dir, target)
        else:
            it["log"].append(f"rename: {err}")


def _save_image(folder, stem, blob, ext):
    """! @brief Write an image as <folder>/<stem><ext>; the rel path, or "" when it exists."""
    host = _host()
    ap = os.path.join(folder, stem + ext)
    if os.path.exists(ap):
        return ""
    with open(ap, "wb") as fh:
        fh.write(blob)
    rel = os.path.relpath(ap, host.media_dir).replace(os.sep, "/")
    try:
        host.core.index_file(rel, force=True)
    except Exception as e:
        host.logger.warning(f"music identify: index {rel}: {e}")
    return rel


def step_extra(items, o, env):
    """! @brief Album cover, artist picture and biography, when the folders lack them."""
    host = _host()
    caa, mbd = host.get_service("coverart"), host.get_service("musicbrainz_detail")
    seen_album, seen_artist = set(), set()
    for it in items:
        if not it.get("root") or not it.get("ids"):
            continue
        album_dir = os.path.dirname(it["abs"])
        ids = it["ids"]
        if o.get("cover", True) and caa is not None and "cover" not in it["locked"] \
                and album_dir not in seen_album and ids.get("musicbrainz_albumid"):
            seen_album.add(album_dir)
            if not CTX["folder_image"](album_dir):
                try:
                    blob, ext = caa.front(ids["musicbrainz_albumid"], ids.get("musicbrainz_releasegroupid", ""))
                except Exception as e:
                    blob, ext = None, ""
                    it["log"].append(f"cover: {e}")
                if blob:
                    if _save_image(album_dir, "cover", blob, ext):
                        it["log"].append("cover: saved")
                    if o.get("embed_cover") and ext == ".jpg":
                        _amd().write_cover(it["abs"], blob)
        _root, inner = _section_root(it["rel"])
        if inner.count("/") < 2 or mbd is None:
            continue                         # no artist folder (Artist/Album/song)
        artist_dir = os.path.dirname(album_dir)
        aid = (ids.get("musicbrainz_albumartistid") or ids.get("musicbrainz_artistid") or [None])
        aid = aid[0] if isinstance(aid, list) else aid
        if not aid or artist_dir in seen_artist:
            continue
        seen_artist.add(artist_dir)
        want_pic = o.get("artist_picture", True) and "artist_picture" not in it["locked"] \
            and not CTX["folder_image"](artist_dir, True)
        want_bio = o.get("artist_bio", True) and "artist_bio" not in it["locked"] \
            and not CTX["folder_description"](artist_dir)
        if not (want_pic or want_bio):
            continue
        try:
            art = mbd.artist(aid, wiki=True)
        except Exception as e:
            it["log"].append(f"artist: {e}")
            continue
        if want_pic and art.get("image_url") and caa is not None:
            try:
                blob = caa.fetch(art["image_url"])
            except Exception as e:
                blob = None
                it["log"].append(f"artist picture: {e}")
            ext = caa.image_ext(blob or b"")
            if blob and ext and _save_image(artist_dir, "artist", blob, ext):
                it["log"].append("artist picture: saved")
        if want_bio and art.get("bio"):
            path = os.path.join(artist_dir, "artist.txt")
            text = art["bio"] + (f"\n\nSource: {art['bio_url']}\n" if art.get("bio_url") else "\n")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            it["log"].append("artist bio: saved")


def _genre_tags(tagger, rel):
    """! @brief The song's tags in the genre namespace, as (flat tag texts, path tag texts)."""
    flat, paths = [], []
    for t in (tagger.get(rel) or []) if tagger is not None else []:
        text = t.get("tag") if isinstance(t, dict) else str(t)
        if str(text or "").lower().startswith("genre:"):
            (paths if "|" in text else flat).append(text)
    return flat, paths


def regroup_plan(gm, field_values, flat_tags, field_mode="names", locked=False):
    """! @brief What regrouping changes for one song (pure: no file, no tagger).
    @param gm            the genre tree (genres.GenreMap).
    @param field_values  the genre field's values.
    @param flat_tags     the song's flat genre tags ("genre:hard rock").
    @param field_mode    "names": the field gets the tree's spellings; "keep": untouched.
    @param locked        the genre field is locked (the editors): never written.
    @return {"field": new value list or None (no change), "add": path tag texts to add,
             "remove": flat tag texts the paths now cover}."""
    flat_names = [t.split(":", 1)[1] for t in flat_tags]
    source = field_values or flat_names          # an empty field is filled from the tags
    r = gm.regroup(source)
    field = None
    if field_mode == "names" and not locked and r["names"] and r["names"] != list(field_values):
        field = r["names"]
    every = gm.regroup(list(field_values) + flat_names)
    add = ["genre:" + "|".join(p) for p in every["paths"]]
    add += ["genre:" + n for n in every["unmapped"]]
    covered = {gnr.key(p[-1]) for p in every["paths"]}
    remove = [t for t, n in zip(flat_tags, flat_names) if gm.resolve(n) and gnr.key(gm.canonical(n)) in covered]
    return {"field": field, "add": add, "remove": remove}


def step_genres(items, o, env):
    """! @brief Regroup each song's genres on the genre tree (see regroup_plan)."""
    host = _host()
    gm = CTX["genre_map"]()
    tagger = host.get_service("tagging") if o.get("tags", True) else None
    for it in items:
        if it.get("lock_all"):
            continue
        tags = it.get("tags") or {}
        values = list(tags.get("genres") or []) or gnr.split_genres(tags.get("genre"))
        flat, _paths = _genre_tags(tagger, it["rel"]) if tagger is not None else ([], [])
        plan = regroup_plan(gm, values, flat, o.get("field") or "names", "genre" in it.get("locked", ()))
        if plan["field"] is not None:
            res = host.core.update_file(it["rel"], set={"genre": plan["field"]})
            if res.get("success"):
                tags["genre"], tags["genres"] = "; ".join(plan["field"]), plan["field"]
                it["log"].append("genre: " + "; ".join(plan["field"]))
                it["regrouped"] = True
            else:
                it["log"].append(f"genre: {res.get('error') or 'write failed'}")
        if tagger is None or not plan["add"]:
            continue
        try:
            tagger.add(it["rel"], plan["add"], confirmed=True)
            if o.get("drop_flat", True) and plan["remove"]:
                tagger.remove(it["rel"], plan["remove"])
            it["log"].append("genre tags: " + ", ".join(plan["add"]))
            it["regrouped"] = True
        except Exception as e:
            it["log"].append(f"genre tags: {e}")


def step_index(items, o, env):
    """! @brief The music library's row for each song (after a rename too)."""
    for it in items:
        try:
            CTX["file_index"](it["rel"], it["abs"], force=True)
        except Exception as e:
            it["log"].append(f"index: {e}")


def provider_choices():
    """! @brief The embed step's model choices: the Models tab pick, then every audio
    embedding provider (greyed with its reason when it cannot run here)."""
    try:
        broker = _host().broker
        provs, picked = broker.providers_for(EMBED_CAP, quick=True), broker.selected_id(EMBED_CAP)
    except Exception:
        provs, picked = [], None
    lab = next((p["label"] for p in provs if p["id"] == picked), picked or "none")
    return ([{"value": "picked", "label": f"Models tab pick ({lab})"}] +
            [{"value": p["id"], "label": p["label"], "available": bool(p["available"]),
              "reason": p.get("reason") or ""} for p in provs])


def embed_provider(value):
    """! @brief The provider an embed step option names, None for the Models tab's pick."""
    return None if not value or value == "picked" else str(value)


def _embed_status(env=None):
    """! @brief Can the embed step run: an audio embedding model is there to pick."""
    try:
        provs = _host().broker.providers_for(EMBED_CAP, quick=True)
    except Exception:
        provs = []
    if not any(p.get("available") for p in provs):
        return {"ok": False, "reason": "no audio embedding model can run here"}
    return {"ok": True}


def step_embed(items, o, env):
    """! @brief The audio embedding of each song of the music library."""
    prov = embed_provider(o.get("backend"))
    db = _host().db()
    for it in items:
        if not db.execute("SELECT 1 FROM music WHERE rel_path=?", (it["rel"],)).fetchone():
            continue                        # not a track of the music library
        try:
            it["embedded"] = bool(CTX["embed_one"](it["rel"], it["abs"], prov, force=bool(o.get("force"))))
            if not it["embedded"]:
                it["log"].append("embed: the model gave no vector")
        except Exception as e:
            it["log"].append(f"embed: {e}")


def step_cluster(items, o, env):
    """! @brief Cluster the music library again, at the end of a library run only
    (env["final"]: the job's last batch, the sweep's last track)."""
    if not env.get("final"):
        return
    k, err = CTX["recluster"]()
    note = f"clusters: {k}" if err is None else f"clusters: {err}"
    env["clustered"] = err is None
    for it in items[:1]:
        it.setdefault("log", []).append(note)


def _caa_status(env=None):
    """! @brief Can the art step run: the Cover Art Archive or MusicBrainz details module is on."""
    if _host().get_service("coverart") is None and _host().get_service("musicbrainz_detail") is None:
        return {"ok": False, "reason": "the Cover Art Archive and MusicBrainz details modules are off"}
    return {"ok": True}


STEPS = [
    {"id": "music.id_load", "label": "Read song", "locked": True, "run": step_load,
     "summary": "The song's tags, what its folder and file name say, and the fields you locked."},
    {"id": "music.id_fingerprint", "label": "Fingerprint (AcoustID)", "run": step_fingerprint,
     "status": _acoustid_status,
     "summary": "Identify the song by its sound (Chromaprint fingerprint on acoustid.org), "
                "whatever its tags or file name say.",
     "options": [{"key": "min_score", "label": "Ignore matches scoring below", "kind": "number",
                  "default": 0.5}]},
    {"id": "music.id_lookup", "label": "Look up details", "run": step_lookup,
     "summary": "The identified recording's details from MusicBrainz (credits, label, release, "
                "track number); a song without a fingerprint match is looked up by its tags "
                "or file name."},
    {"id": "music.id_correct", "label": "Correct tags", "run": step_correct,
     "summary": "Write the corrected tags, the MusicBrainz / AcoustID ids and the credits. Only a "
                "fingerprint match scoring at least the threshold replaces tags; anything else "
                "only fills blanks. Locked fields are never changed.",
     "options": [{"key": "threshold", "label": "Replace wrong tags from a match scoring at least",
                  "kind": "number", "default": 0.85},
                 {"key": "mode", "label": "Tags the song has", "kind": "select", "default": "overwrite",
                  "choices": [{"value": "overwrite", "label": "Correct when the match is confident"},
                              {"value": "fill", "label": "Keep, only fill blanks"}]}]},
    {"id": "music.id_rename", "label": "Fix file names", "run": step_rename,
     "summary": "Move the song to <album artist>/<album>/NN - Title in the music library when its "
                "folder or name is wrong.",
     "options": [{"key": "mode", "label": "Wrong names", "kind": "select", "default": "move",
                  "choices": [{"value": "move", "label": "Rename / move"},
                              {"value": "report", "label": "Only report"}]},
                 {"key": "only", "label": "Songs", "kind": "select", "default": "tags",
                  "choices": [{"value": "tags", "label": "Every song with artist, album and title"},
                              {"value": "identified", "label": "Only confidently identified songs"}]}]},
    {"id": "music.id_extra", "label": "Covers and artist info", "run": step_extra, "status": _caa_status,
     "summary": "The album cover (Cover Art Archive), the artist's picture and Wikipedia summary, "
                "saved in the album / artist folder when it has none.",
     "options": [{"key": "cover", "label": "Album cover", "kind": "toggle", "default": True},
                 {"key": "embed_cover", "label": "Also embed the cover in songs without art",
                  "kind": "toggle", "default": False},
                 {"key": "artist_picture", "label": "Artist picture", "kind": "toggle", "default": True},
                 {"key": "artist_bio", "label": "Artist biography", "kind": "toggle", "default": True}]},
    {"id": "music.genres", "label": "Regroup genres", "run": step_genres,
     "off_note": "it rewrites the genre field of every song it sees; the Music genres pipeline "
                 "runs it on its own",
     "summary": "Put each genre in its place in the genre tree (Settings > Media > Genre tree): the "
                "genre field gets the tree's spellings (hard-rock -> Hard Rock, several genres kept), "
                "and each genre is tagged with its path (genre:Rock|Hard Rock) for browsing.",
     "options": [{"key": "field", "label": "Genre field", "kind": "select", "default": "names",
                  "choices": [{"value": "names", "label": "Use the tree's spellings"},
                              {"value": "keep", "label": "Leave as it is"}]},
                 {"key": "tags", "label": "Tag each genre with its place in the tree", "kind": "toggle",
                  "default": True},
                 {"key": "drop_flat", "label": "Drop flat genre tags the tree now covers", "kind": "toggle",
                  "default": True}]},
    {"id": "music.id_index", "label": "Index", "locked": True, "run": step_index,
     "summary": "The music library's row for each song."},
    {"id": "music.id_embed", "label": "Audio embedding", "run": step_embed, "status": _embed_status,
     "summary": "The audio embedding for similar songs, radio and shuffle-by.",
     "options": [{"key": "backend", "label": "Model", "kind": "select", "default": "picked",
                  "choices": provider_choices},
                 {"key": "force", "label": "Embed again tracks that have a vector", "kind": "toggle",
                  "default": False}]},
    {"id": "music.id_cluster", "label": "Cluster", "run": step_cluster, "always": True,
     "summary": "Cluster the music library again at the end of a library run (the whole-library "
                "job, the background sweep), so the Clusters view and shuffle-by follow new songs."},
]
## @brief The identify pipeline's default: every step, genre regrouping off.
DEFAULT = [{"step": s["id"], "enabled": s["id"] != "music.genres"} for s in STEPS]
## @brief The genres pipeline: read, regroup, index.
GENRES_DEFAULT = ["music.id_load", "music.genres", "music.id_index"]


def run(items, pid=PID, env=None):
    """! @brief Run a pipeline (identify, or GENRES_PID) over [{"rel"}] (changed in place:
    rel follows a rename, log says what happened).
    @param env  the run's shared dict: {"final": True} on a library run's last batch (the
                cluster step runs only then)."""
    host = _host()
    svc = host.get_service("task_pipeline")
    env = env if env is not None else {}
    for it in items:
        it.setdefault("log", [])
    if svc and _registered[0]:
        return svc["run"](pid, items, env)
    on = {d["step"] for d in DEFAULT if d["enabled"]} if pid == PID else set(GENRES_DEFAULT)
    for st in STEPS:                       # no task_pipeline module: the default, in order
        if st["id"] not in on:
            continue
        stat = st.get("status", lambda env=None: {"ok": True})()
        batch = list(items) if st.get("always") else [it for it in items if not it.get("_stop")]
        if batch and stat.get("ok"):
            opts = {o["key"]: o.get("default") for o in st.get("options") or []}
            try:
                st["run"](batch, opts, env)
            except Exception as e:
                host.logger.error(f"music identify {st['id']}: {e}")
    return {"pipeline": pid}


# -- the job ----------------------------------------------------------------------------
def _count(it):
    """! @brief Bump the job's counts for one finished song."""
    c = _JOB["counts"]
    c["identified"] = c.get("identified", 0) + (1 if it.get("source") == "acoustid" else 0)
    c["corrected"] = c.get("corrected", 0) + (1 if it.get("corrected") else 0)
    c["renamed"] = c.get("renamed", 0) + (1 if it.get("renamed_from") else 0)
    c["regrouped"] = c.get("regrouped", 0) + (1 if it.get("regrouped") else 0)


def _work(rels, batch=8, pid=PID):
    """! @brief Background job: run a pipeline over `rels` in batches, keeping the status view current."""
    try:
        for i in range(0, len(rels), batch):
            items = [{"rel": r} for r in rels[i:i + batch]]
            try:
                run(items, pid, {"final": i + batch >= len(rels)})
            except Exception as e:
                _JOB["errors"].append(str(e))
            for it in items:
                _count(it)
                if it.get("log"):
                    _JOB["log"].append({"at": time.time(), "text": f"{it['rel']}: " + "; ".join(it["log"])})
            del _JOB["log"][:-200]
            _JOB["done"] += len(items)
    finally:
        _JOB["running"], _JOB["finished"] = False, time.time()


def start_job(rels, pid=PID):
    """! @brief Run a pipeline (identify, or GENRES_PID) over `rels` on a background thread.
    @return False when a job is already running."""
    with _job_lock:
        if _JOB["running"]:
            return False
        _JOB.update(running=True, total=len(rels), done=0, started=time.time(), finished=None,
                    counts={}, errors=[], log=[])
    _JOB["pipeline"] = pid
    threading.Thread(target=_work, args=(list(rels),), kwargs={"pid": pid}, name="music-identify",
                     daemon=True).start()
    return True


def status_view(tr):
    """! @brief The settings block's view of the job."""
    c = _JOB["counts"]
    rows = [{"label": tr("identify.status.progress"), "value": f"{_JOB['done']} / {_JOB['total']}",
             "tone": "warn" if _JOB["running"] else "ok"}]
    if _JOB["started"]:
        rows += [{"label": tr("identify.status.identified"), "value": c.get("identified", 0)},
                 {"label": tr("identify.status.corrected"), "value": c.get("corrected", 0)},
                 {"label": tr("identify.status.renamed"), "value": c.get("renamed", 0)},
                 {"label": tr("identify.status.regrouped"), "value": c.get("regrouped", 0)}]
    for name, status in (("acoustid", _acoustid_status()), ("coverart", _caa_status())):
        if not status.get("ok"):
            rows.append({"label": tr(f"identify.status.{name}"), "value": status.get("reason", ""),
                         "tone": "muted"})
    return {"busy": _JOB["running"], "rows": rows,
            "log": list(_JOB["log"][-30:]) + [{"at": time.time(), "text": e} for e in _JOB["errors"][-5:]]}


def all_tracks():
    """! @brief Every song of the music library (the music table's rows)."""
    return [r["rel_path"] for r in _host().db().execute("SELECT rel_path FROM music ORDER BY rel_path")]


def register(host, *, file_index, tr, folder_image, folder_description, genre_map, embed_one, recluster):
    """! @brief Pipeline steps, routes and the settings block. Called by the music module.
    @param genre_map  fn() -> the genre tree (genres.GenreMap, the Settings rules applied).
    @param embed_one  fn(rel, abs, provider=None, force=True) -> False when no vector.
    @param recluster  fn() -> (number of clusters, None) | (None, error key)."""
    CTX.update(host=host, file_index=file_index, folder_image=folder_image,
               folder_description=folder_description, genre_map=genre_map,
               embed_one=embed_one, recluster=recluster)

    def _register_pipeline():
        """! @brief Put the steps and the pipeline on the task_pipeline service (it may load after this module)."""
        svc = host.get_service("task_pipeline")
        if not svc:
            return
        for s in STEPS:
            svc["register_step"]({**s, "module_id": "music"})
        svc["register_pipeline"](PID, label="Music identify", steps=DEFAULT, module_id="music",
                                 summary="Work out what each song really is (AcoustID fingerprint, "
                                         "MusicBrainz), correct its tags and file name, and fetch "
                                         "covers, credits and artist info.")
        svc["register_pipeline"](GENRES_PID, label="Music genres", steps=GENRES_DEFAULT, module_id="music",
                                 summary="Regroup the genres of songs on the genre tree: tidy "
                                         "spellings in the genre field and genre:Rock|Hard Rock tags.")
        _registered[0] = True
    _register_pipeline()
    if not _registered[0]:
        host.on_startup(_register_pipeline)

    inline_max = 3

    def identify(d):
        """! @brief {rel_paths: [...]} | {filename} | {filenames} | {all: true}: identify those
        songs (a few inline, with their log) or start the background job; with
        {pipeline: "genres"} only regroup their genres.
        @return (reply dict, HTTP status)."""
        pid = GENRES_PID if d.get("pipeline") == "genres" else PID
        if d.get("all"):
            rels = all_tracks()
        else:
            rels = d.get("rel_paths") or d.get("filenames") or ([d["filename"]] if d.get("filename") else [])
            rels = [str(r).strip("/") for r in rels if str(r or "").strip()]
        rels = [r for r in rels if host.check_path(r, write=True)]
        if not rels:
            return {"success": False, "error": tr("identify.nothing")}, 400
        if len(rels) <= inline_max and not d.get("all"):
            items = [{"rel": r} for r in rels]
            run(items, pid)
            changed = [it for it in items if it.get("corrected") or it.get("renamed_from") or it.get("regrouped")]
            return {"success": True, "message": tr("identify.done", n=len(items), changed=len(changed)),
                    "items": [{"rel_path": it["rel"], "renamed_from": it.get("renamed_from"),
                               "rename_to": it.get("rename_to"), "source": it.get("source"),
                               "score": it.get("confidence"), "log": it.get("log", [])}
                              for it in items]}, 200
        if not start_job(rels, pid):
            return {"success": False, "error": tr("identify.busy")}, 409
        return {"success": True, "background": True, "message": tr("identify.started", n=len(rels))}, 200

    def api_identify():
        """! @brief POST: see identify()."""
        body, code = identify(request.get_json(silent=True) or {})
        return jsonify(body), code

    def api_status():
        """! @brief GET -> {"view": the job's status view}."""
        return jsonify({"success": True, "running": _JOB["running"], "view": status_view(tr)})

    def api_info():
        """! @brief GET ?rel_path= -> what the pipeline knows about a song: its cim data
        "music_identify" (credits, release, ids, locked fields) and the ids in its tags."""
        rel = str(request.args.get("rel_path") or "").strip("/")
        if not rel or not host.check_path(rel, write=False):
            return jsonify({"success": False, "error": tr("identify.nothing")}), 404
        ap = host.safe_path(host.media_dir, rel)
        if not ap or not os.path.exists(ap):
            return jsonify({"success": False, "error": tr("identify.nothing")}), 404
        ids = read_ids(os.path.splitext(ap)[1], _amd().read_raw(ap))
        return jsonify({"success": True, "rel_path": rel, "info": file_info(rel), "ids": ids})

    host.add_route("/api/music/identify", api_identify, methods=["POST"], feature="tab.music", level="write")
    host.add_route("/api/music/identify/status", api_status, feature="tab.music", poll=True)
    host.add_route("/api/music/identify/info", api_info, feature="tab.music")
    host.add_settings_section("media", "music_identify", title=tr("identify.title"),
                              text=tr("identify.text"), status_url="/api/music/identify/status", poll=3,
                              feature="tab.music",
                              actions=[{"id": "music_identify_all", "label": tr("identify.run_all"),
                                        "run": lambda body: identify({"all": True})[0],
                                        "confirm": tr("identify.run_all_confirm"), "level": "write"},
                                       {"id": "music_genres_all", "label": tr("identify.genres_all"),
                                        "run": lambda body: identify({"all": True, "pipeline": "genres"})[0],
                                        "confirm": tr("identify.genres_all_confirm"), "level": "write"}])
