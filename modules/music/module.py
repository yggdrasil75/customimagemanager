"""! @file
@brief Music module - the Music tab: artists / albums / songs, in-browser player,
tag editing, offline audio embeddings, clustering and shuffle-by.
======================================================================
Audio is stored natively (no lossless shrink), organised and tagged in
place. This module owns:
  - the 'audio' media kind (extensions, mimes) - core stores/serves audio
    without knowing what it is;
  - the `music` library section (<media>/music and users/<name>/music, laid
    out Artist/Album/01 - Track.flac as Plex expects): audio counts as music
    only inside it, and so does a video (a music video: listed and played as a
    track, its frame as the cover); an image in an album folder is the
    album art, one in the artist folder the artist picture, a book-kind file
    (txt / md / pdf / epub ...) in either its description;
  - the `music` / `music_clusters` tables;
  - indexing: on the library walk (`file.index`), after upload
    (`upload.stored`), on delete (`file.deleted`) and on demand;
  - /api/music/* and the Music tab (registerLeftTab + music_pane.html);
  - the 'music' centre-pane media mode (music_player.html: cover, visualizer,
    scrub bar, transport, up-next) and the Track controls tab
    (music_editor.html), the same split books and comics use;
  - gallery search results for tracks (one tile per track, like books);
  - song identity (music_lib.song_key): the versions of one song across albums
    (studio / live / remaster / best-of / accidental copies) count as one song,
    so radio, shuffle-by and auto-similar never play them back to back;
  - music videos: a video beside a track with the same name plays in place of
    the visualizer when the track does; a video track shows itself.
"""
import hashlib
import io
import json
import os
import threading
import time

import random
import tempfile

import numpy as np
from urllib.parse import quote

from flask import g, request, jsonify, send_file, has_request_context, redirect

import common
from modules.model_broker import NoProviderError
import audio_id
from . import music_lib as ml
from . import music_import
from . import music_editors
from . import music_identify
from . import genres as gnr
from . import seasons as seas

MANIFEST = {
    "id":          "music",
    "name":        "Music",
    "version":     "2.1.9",
    "description": "Music library: artists/albums/songs, player, tag editor, audio "
                   "similarity (embeddings, clustering, shuffle-by).",
    "core":        False,
    "requires":    ["music_metadata"],   # audio tags, cover art frames, the audio writer
    "after":       ["embedding", "metasrc", "metasrc_acoustid", "metasrc_coverart",
                    "metasrc_musicbrainz_detail", "rating", "reorganize", "tagging",
                    "task_pipeline"],
    "pip":         ["librosa"],
    "pip_optional": ["scikit-learn:sklearn", "soundfile"],   # soundfile: the radio's segment clips
    "assets":      ["music.js", "music_lyrics.js", "music_editors.js"],
}

_MIME = {".mp3": "audio/mpeg", ".flac": "audio/flac", ".aac": "audio/aac",
         ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/opus",
         ".wav": "audio/wav", ".wma": "audio/x-ms-wma", ".aiff": "audio/aiff",
         ".aif": "audio/aiff", ".m4a": "audio/mp4", ".m4p": "audio/mp4"}
## @brief Non-media files a ripped / downloaded album carries: cue sheets, rip logs,
# AccurateRip / checksum reports, playlists. Stored as sent beside the tracks.
MUSIC_SIDECARS = {".cue", ".lrc", ".log", ".m3u", ".m3u8", ".pls", ".xspf", ".wpl", ".nfo",
                  ".accurip", ".ffp", ".toc", ".md5", ".sfv", ".st5", ".crc", ".sha1", ".sha256"}


def register(host):
    db = host.db
    # the audio-format layer (mutagen): tags, keywords, cover art frames, lyrics
    amd = host.get_service("music_metadata")
    # .mp4 overlaps with video and stays video so a real video is never misfiled as
    # a track; .m4a / .m4p (iTunes AAC, FairPlay) are audio-only by definition.
    AUDIO_EXTS = sorted(amd.MUSIC_EXTS - {".mp4"})

    def tr(key, **params):
        """! @brief This module's text `key` ("music.<key>" in locales/) in the request's language."""
        return host.core.t("music." + key, None, **params)

    log = host.logger
    def _tier_hint(rels):
        """! @brief {rel: {"mbps": x}} of the indexed tracks among `rels`: the bitrate their
        tags give, else size over duration (storage tiers place songs by it, as videos)."""
        out = {}
        for i in range(0, len(rels), 500):
            part = rels[i:i + 500]
            for r in host.db().execute(
                    "SELECT rel_path, bitrate, size, duration FROM music WHERE rel_path IN (%s)"
                    % ",".join("?" * len(part)), part):
                bps = r["bitrate"] or ((r["size"] or 0) * 8 / r["duration"] if r["duration"] else 0)
                if bps:
                    out[r["rel_path"]] = {"mbps": bps / 1e6}
        return out

    # identify: what a file's bytes are, for checking its name against its content;
    # tier_hint: how dense each track is, for the storage tiers
    host.register_media_type("audio", exts=AUDIO_EXTS, mime_map=_MIME, identify=audio_id.identify,
                             tier_hint=_tier_hint)
    # the folders that hold music: tracks, their art and descriptions
    host.register_library_section("music", label="Music", kinds={"audio", "video", "image", "book"},
                                  sidecars=MUSIC_SIDECARS, gallery="module", gallery_default=True)
    def _migrate(conn):
        # has_cover: 1 / 0 once known, NULL until the track is (re)indexed
        try:
            conn.execute("ALTER TABLE music ADD COLUMN has_cover INTEGER")
            conn.commit()
        except Exception:
            pass
    host.add_table(ml.DDL, kind="mirrored", check=_migrate)  # audio tags mirror the file; emb / cluster recompute
    # How each track starts, sounds and ends (music_lib segments): the radio joins tracks
    # outro -> intro. Vectors in the audio model's space `sig`; start_s / end_s are where
    # the sound is, the silence at either end cut away. A row with NULL vectors is a track
    # that had no sound to embed (not retried until the model changes).
    host.add_table("""
        CREATE TABLE IF NOT EXISTS music_segments (
            rel_path TEXT PRIMARY KEY,
            sig      TEXT NOT NULL,
            start_s  REAL,
            end_s    REAL,
            intro    BLOB,
            middle   BLOB,
            outro    BLOB,
            created  REAL
        )""", kind="cache")
    host.register_feature("tab.music", "Music tab (read=listen, write=edit tags)",
                          section="gallery_tabs", section_label="Gallery tabs", default="read")
    host.add_asset("music.js")
    host.add_asset("music_lyrics.js")
    host.add_asset("music_editors.js")
    host.register_left_pane("music_pane.html", tab_id="music", label="Music", feature="tab.music")
    # Same layout as books / comics: the browser on the left, the player in the
    # centre (swapped in by the media-mode registry), the tag editor as a
    # controls tab.
    host.register_centre_pane("music_player.html")
    host.register_controls_pane("music", "music_editor.html", label="Track", kinds=("audio",))

    # progress shared with the UI
    state = {"indexing": False, "indexed": 0, "total": 0,
             "embedding": False, "emb_done": 0, "emb_total": 0,
             "clustering": False, "status": "idle"}

    def _is_audio(path):
        return os.path.splitext(path)[1].lower() in AUDIO_EXTS

    def _in_section(rel_path):
        """! @brief True inside a music section (public or a user's)."""
        return host.core.library_section(rel_path)[0] == "music"

    def _is_video(path):
        return bool(host.media.is_video(path))

    def _is_track_file(path):
        """! @brief Audio, or a video: what a music section lists as a track."""
        return _is_audio(path) or _is_video(path)

    def _is_music(rel_path):
        """! @brief A track: an audio file or a music video inside a music section. Audio
        elsewhere is not music, nor is a video outside the sections."""
        return _is_track_file(rel_path) and _in_section(rel_path)

    def _book_exts():
        """! @brief The book kind's extensions (empty without the books module)."""
        return set(host.media.BOOK_EXTS)

    # -- the audio embedding pick (Models -> Audio embedding) ---------------
    ## @brief The librosa fingerprint is registered as the no-download fallback; the
    # CLAP / MuQ modules register real models. A model with a joint text space
    # exposes .embed_text on its handle, which is what "sem:" over music needs.
    def _librosa_loader():
        def run(abs_path, *a, **k):
            return ml.compute_embedding(abs_path)
        run.space = ml.EMB_SIG
        return run
    host.provide_model("embed.audio", "librosa", label="librosa fingerprint", family="Offline",
        loader=_librosa_loader, transform=None,
        available=lambda: bool(ml.HAVE_LIBROSA), reason="pip install librosa",
        cost_mb=0, gpu=False, speed="fast", supports_conf=False,
        note="Hand-crafted timbre/harmony/tempo statistics: no weights, no text "
             "search. Similar-sounding tracks only.")

    def _audio_handle(provider=None):
        """! @brief (embed_fn, space, embed_text_or_None) for the picked audio model (or
        `provider`, a pipeline step's own pick); raises RuntimeError with the broker's
        reason when unusable."""
        try:
            h = host.request_model("embed.audio", provider=provider)
        except NoProviderError as e:
            raise RuntimeError(str(e))
        m = getattr(h, "model", None)
        space = str(getattr(m, "space", None) or provider or host.broker.selected_id("embed.audio") or "")
        et = getattr(m, "embed_text", None)
        note = (host.get_service("embedding") or {}).get("note_loaded")
        if note:
            note("embed.audio", h)        # so status can answer later without loading it
        return h, space, (et if callable(et) else None)

    def _quick_audio():
        """! @brief (space, text_search) of the audio pick without loading a model: the
        loaded one's own answer, else what it said when last loaded, else its name (text
        search then reads as on: the search loads the model when it runs)."""
        svc = host.get_service("embedding") or {}
        space = svc["peek_space"]("embed.audio") if svc.get("peek_space") else ""
        text = bool(svc["peek_text"]("embed.audio")) if svc.get("peek_text") else False
        prov = host.broker.provider_for("embed.audio")
        ok = prov is not None and prov.available()
        return (space or (host.broker.selected_id("embed.audio") or "") if ok else ""), (text and ok)

    def _try_audio_handle():
        try:
            return _audio_handle()
        except RuntimeError:
            return None, "", None

    def _audio_space():
        return _try_audio_handle()[1]

    def _zscore(space=None):
        # z-score only the librosa fingerprint; model spaces stay as stored
        return ml.is_fingerprint_space(space or _audio_space())

    # -- indexing ----------------------------------------------------------
    def upsert(rel_path, abs_path, force=False):
        """! @brief Index one track if new or changed. Returns True if (re)indexed."""
        try:
            st = os.stat(abs_path)
        except OSError:
            return False
        mtime, size = st.st_mtime, st.st_size
        if not force:
            row = db().execute("SELECT mtime FROM music WHERE rel_path=?", (rel_path,)).fetchone()
            if row and abs(row["mtime"] - mtime) < 1e-6:
                return False
        m = amd.read_tags(abs_path)
        # a music video always has a picture: its own frame when nothing else
        has_cover = 1 if _is_video(abs_path) or ml.read_cover(amd, abs_path, any_image=_in_section(rel_path)) else 0
        # Index row read from the file: DB only. A track's tags are the tagging module's
        # (read from the file's keywords there), never mirrored into this table.
        host.update_file(rel_path, table="music", dont_write=True, commit=False,
                         defaults={"created": time.time()},
                         set={"mtime": mtime, "size": size, "duration": m["duration"],
                              "bitrate": m["bitrate"], "samplerate": m["samplerate"],
                              "channels": m["channels"],
                              "title": m["title"] or os.path.splitext(os.path.basename(rel_path))[0],
                              "artist": m["artist"], "album": m["album"],
                              "albumartist": m["albumartist"], "track": m["track"],
                              "disc": m["disc"], "year": m["year"], "genre": m["genre"],
                              "composer": m["composer"], "comment": m["comment"],
                              "has_cover": has_cover})
        db().commit()
        adopt = host.get_service("metadata_adopt")
        if adopt is not None:          # the metadata module pulls the song's fields into its sidecar
            try:
                adopt(rel_path, abs_path)
            except Exception as e:
                host.logger.warning(f"music: adopting the metadata of {rel_path}: {e}")
        return True

    # -- song pictures -----------------------------------------------------
    # Like book covers: made once, when a song is indexed, and kept. A song shows its
    # cover art; one with none gets a waveform (the encoding module draws it) written
    # into its own cover slot, so the file stays the source and other players show it
    # too. The gallery picture - the art at the thumbnail settings - is kept in
    # <media>/.musiccache and recorded in music_art; /api/music/art only sends it.
    # Every song has one: tracks in a music section and audio elsewhere alike.
    host.add_table("""
        CREATE TABLE IF NOT EXISTS music_art (
            rel_path TEXT PRIMARY KEY,
            mtime    REAL,               -- the file's, when its picture was made
            art      TEXT DEFAULT '',    -- file name under .musiccache/ ('' = no picture)
            width    INTEGER,
            height   INTEGER,
            ours     INTEGER DEFAULT 0,  -- the art is a waveform this app made
            style    INTEGER DEFAULT 0   -- ART_STYLE it was made in
        )""", kind="cache")
    ## @brief Bumped when the waveform drawing changes: ours made in an older style are redrawn.
    ART_STYLE = 1
    _art_lock = threading.Lock()

    def _gen_covers():
        return str(host.config.get("music_generate_covers", True)).strip().lower() \
            not in ("0", "false", "no", "off", "")
    def _covers_turned_on(new, old):
        """! @brief Turned on: songs already in the library without art get a waveform now."""
        if new and not old:
            host.thread_manager.start("music_covers", backfill_art, priority=9)
    host.add_config_key("music_generate_covers", default=True, on_change=_covers_turned_on,
                        validate=lambda v: str(v).strip().lower() not in ("0", "false", "no", "off", ""))
    host.add_settings_field(key="music_generate_covers", label="Make a waveform cover for songs without art",
                            kind="toggle", pane="media", section="audio",
                            help="Written into the file. Existing art is kept.")

    # -- genres: the tree the regrouping and the genre browser use -------------------------
    _genre_base = gnr.load_tree()
    _genre_cache = {"rows": None, "map": None}
    host.add_config_key("music_genre_overrides", default=[], validate=gnr.clean_overrides)
    host.add_settings_field(key="music_genre_overrides", label="Genre tree: your own rules", kind="rows",
                            pane="media", section="audio",
                            columns=[{"key": "name", "label": "Genre", "placeholder": "Shoegazing"},
                                     {"key": "path", "label": "Goes under", "placeholder": "Rock|Alternative Rock|Shoegaze"}],
                            help="Where a genre sits in the genre tree, levels separated by |. A rule can "
                                 "add a genre, move one (with its subgenres) or map another spelling onto "
                                 "one. The built-in tree covers the common genres.")

    def genre_map():
        """! @brief The genre tree: the bundled one with the Settings rules applied (rebuilt
        when the rules change)."""
        rows = host.config.get("music_genre_overrides") or []
        if _genre_cache["map"] is None or _genre_cache["rows"] != rows:
            _genre_cache.update(rows=[dict(r) for r in rows],
                                map=gnr.GenreMap(_genre_base[0], _genre_base[1], rows))
        return _genre_cache["map"]

    def _enc():
        return host.get_service("encoding")

    def _art_dir():
        d = os.path.join(host.media_dir, ".musiccache")
        os.makedirs(d, exist_ok=True)
        return d

    def _art_name(rel_path, mime):
        h = hashlib.sha1(rel_path.encode("utf-8")).hexdigest()
        return h + (".webp" if mime == "image/webp" else ".jpg")

    def _drop_art(rel_path):
        r = db().execute("SELECT art FROM music_art WHERE rel_path=?", (rel_path,)).fetchone()
        if r and r["art"]:
            try:
                os.remove(os.path.join(_art_dir(), r["art"]))
            except OSError:
                pass
        db().execute("DELETE FROM music_art WHERE rel_path=?", (rel_path,))
        db().commit()

    def make_art(rel_path, abs_path, force=False, redraw=True):
        """! @brief A song's picture, made if new, changed or (force) asked for: its cover
        art, else a waveform written into the file (music_generate_covers); kept at the
        thumbnail settings. @param redraw  False keeps a waveform already in the file
        (only its thumbnail is redone). @return True when it was (re)made."""
        enc = _enc()
        if enc is None or not hasattr(enc, "song_thumbnail"):
            return False
        try:
            mtime = os.path.getmtime(abs_path)
        except OSError:
            return False
        with _art_lock:
            row = db().execute("SELECT mtime, ours, style FROM music_art WHERE rel_path=?",
                               (rel_path,)).fetchone()
            stale = bool(row and row["ours"] and (row["style"] or 0) < ART_STYLE)
            if not force and not stale and row and row["mtime"] is not None \
                    and abs(row["mtime"] - mtime) < 1e-6:
                return False
            got = ml.read_cover(amd, abs_path, any_image=_in_section(rel_path))
            ours = bool(got) and amd.generated_cover(abs_path)
            data = got[0] if got else None
            if _gen_covers() and (not got or (ours and stale and redraw)):
                wave = enc.song_waveform(abs_path)
                if wave:
                    if amd.write_cover(abs_path, wave, replace_generated=ours):
                        mtime = os.path.getmtime(abs_path)     # we changed it: not "changed" again
                    data, ours = wave, True
            name, w, h = "", None, None
            t = enc.song_thumbnail(data) if data else None
            if t:
                pic, mime, w, h = t
                name = _art_name(rel_path, mime)
                try:
                    with open(os.path.join(_art_dir(), name), "wb") as f:
                        f.write(pic)
                except OSError as e:
                    log.warning(f"music: picture of {rel_path}: {e}")
                    name, w, h = "", None, None
            old = db().execute("SELECT art FROM music_art WHERE rel_path=?", (rel_path,)).fetchone()
            if old and old["art"] and old["art"] != name:
                try:
                    os.remove(os.path.join(_art_dir(), old["art"]))
                except OSError:
                    pass
            db().execute("INSERT OR REPLACE INTO music_art (rel_path, mtime, art, width, height, ours, style) "
                         "VALUES (?,?,?,?,?,?,?)", (rel_path, mtime, name, w, h, 1 if ours else 0, ART_STYLE))
            db().commit()
            return True

    def _art_safe(rel_path, abs_path, **kw):
        try:
            return make_art(rel_path, abs_path, **kw)
        except Exception as e:
            log.warning(f"music: picture of {rel_path}: {e}")
            return False

    def art_dims(paths):
        """! @brief {rel_path: {"w", "h"}} of the songs among `paths` that have a picture."""
        out = {}
        paths = [p for p in paths if p and _is_track_file(p) and not _is_video(p)]
        for i in range(0, len(paths), 500):
            chunk = paths[i:i + 500]
            q = ",".join("?" * len(chunk))
            for r in db().execute(f"SELECT rel_path, width, height FROM music_art WHERE art<>'' "
                                  f"AND rel_path IN ({q})", chunk).fetchall():
                out[r["rel_path"]] = {"w": r["width"], "h": r["height"]}
        return out

    def tile_picture(rel, dims):
        """! @brief The listing fields of a song's picture: its route and, once known, its shape
        (a music video keeps the core's thumbnail).
        @param dims  art_dims of the listing."""
        out = {} if _is_video(rel) else {"thumb_url": f"/api/music/art/{quote(rel)}"}
        d = dims.get(rel)
        if d and d["w"] and d["h"]:
            out.update(width=d["w"], height=d["h"])
        return out

    def song_tiles(_db, paths):
        """! @brief The picture of the audio the gallery lists as files (outside the sections)."""
        songs = [p for p in paths if p and _is_audio(p) and not _is_video(p)]
        dims = art_dims(songs)
        return {p: {**tile_picture(p, dims), **({"song_art": dims[p]} if p in dims else {})} for p in songs}
    host.register_file_enricher(song_tiles)

    _backfill_busy = threading.Event()

    def backfill_art():
        """! @brief Pictures for songs indexed before they were made (or that changed
        while nothing indexed them), ours drawn in an older style, and - with waveform
        covers on - songs recorded without any picture (indexed while it was off): the
        music sections' tracks and the audio the core indexes elsewhere."""
        if _backfill_busy.is_set():
            return
        _backfill_busy.set()
        try:
            rels = [r["rel_path"] for r in db().execute("SELECT rel_path FROM music").fetchall()
                    if not _is_video(r["rel_path"])]
            try:
                rels += [r["rel_path"] for r in db().execute(
                    "SELECT rel_path FROM files WHERE media_kind='audio'").fetchall()]
            except Exception:
                pass
            have = {r["rel_path"]: r for r in db().execute(
                "SELECT rel_path, mtime, art, ours, style FROM music_art").fetchall()}
            gen = _gen_covers()
            for rp in host.thread_manager.paced(dict.fromkeys(rels)):
                h = have.get(rp)
                bare = h is not None and gen and not h["art"]
                if h is not None and not bare and not (h["ours"] and (h["style"] or 0) < ART_STYLE):
                    continue       # changed files reach make_art through file.index
                ap = host.safe_path(host.media_dir, rp)
                if ap and os.path.exists(ap):
                    # a song with no picture yet is looked at again even though unchanged
                    _art_safe(rp, ap, force=bare)
            # pictures of songs that are gone
            known = set(rels)
            for rp in [r for r in have if r not in known]:
                _drop_art(rp)
        finally:
            _backfill_busy.clear()
    host.on("library.reconcile", lambda: host.thread_manager.start("music_covers", backfill_art, priority=9))

    def song_thumbs():
        """! @brief Songs with a picture (the encoding module's Regenerate thumbnails)."""
        return [r["rel_path"] for r in db().execute(
            "SELECT rel_path FROM music_art WHERE art<>''").fetchall()]

    def rebuild_thumb(rel_path):
        """! @brief A song's picture again at the current thumbnail settings."""
        ap = host.safe_path(host.media_dir, rel_path)
        return bool(ap and os.path.exists(ap) and make_art(rel_path, ap, force=True, redraw=False))

    def _drop_outside():
        """! @brief Forget rows of files that are not in a music section any more
        (moved out, or indexed before sections existed)."""
        sql, p = host.core.section_clause("music", "rel_path")
        db().execute(f"DELETE FROM music WHERE NOT {sql}", p)
        db().commit()

    def index_all(force=False):
        """! @brief Walk the music sections for tracks. Resumable and self-guarding."""
        if state["indexing"]:
            return
        state.update(indexing=True, status="scanning")
        try:
            paths = []
            for folder in host.core.section_folders("music"):
                for root, dirs, files in os.walk(os.path.join(host.media_dir, folder)):
                    dirs[:] = [d for d in dirs if not d.startswith('.')]
                    for f in files:
                        if _is_track_file(f):
                            ap = os.path.join(root, f)
                            paths.append((host.core.rel(ap), ap))
            _drop_outside()
            state.update(total=len(paths), indexed=0)
            for rp, ap in host.thread_manager.paced(paths):
                if not _is_video(ap):
                    _art_safe(rp, ap)       # first: writing a waveform cover changes the file
                try:
                    upsert(rp, ap, force=force)
                except Exception as e:
                    log.error(f"music index {rp}: {e}")
                state["indexed"] += 1
            state["status"] = "idle"
        finally:
            state["indexing"] = False
            _videos_dirty()

    def _embed_segments(rel_path, abs_path, embed, sig):
        """! @brief The track's intro / middle / outro vectors (each SEGMENT_SECONDS of sound,
        silence at the ends cut away), through the picked model: each segment is cut to
        a WAV and handed to the model like any track. Stored in music_segments."""
        bounds = ml.audio_bounds(abs_path)
        vecs = {}
        if bounds is not None:
            spans = ml.segment_spans(bounds)
            with tempfile.TemporaryDirectory(prefix="cim_seg_") as d:
                done = {}
                for name in ml.SEGMENT_NAMES:
                    off, dur = spans[name]
                    key = (round(off, 2), round(dur, 2))
                    if key in done:                  # a short track: the same audio again
                        vecs[name] = done[key]; continue
                    clip = os.path.join(d, name + ".wav")
                    v = embed(clip) if ml.write_clip(abs_path, off, dur, clip) else None
                    vecs[name] = done[key] = v
        pack = lambda v: ml._pack_emb(np.asarray(v, np.float32)) if v is not None else None
        db().execute("INSERT OR REPLACE INTO music_segments(rel_path, sig, start_s, end_s, intro, middle, "
                     "outro, created) VALUES(?,?,?,?,?,?,?,?)",
                     (rel_path, sig, bounds[0] if bounds else None, bounds[1] if bounds else None,
                      pack(vecs.get("intro")), pack(vecs.get("middle")), pack(vecs.get("outro")), time.time()))
        db().commit()

    def _needs(rel_path, sig):
        """! @brief (track vector missing, segment vectors missing) in space `sig`."""
        r = db().execute("SELECT (m.emb IS NULL OR m.emb_sig IS NULL OR m.emb_sig!=?) AS e, "
                         "(s.rel_path IS NULL) AS g FROM music m LEFT JOIN music_segments s "
                         "ON s.rel_path=m.rel_path AND s.sig=? WHERE m.rel_path=?",
                         (sig, sig, rel_path)).fetchone()
        return (True, True) if r is None else (bool(r["e"]), bool(r["g"]))

    def _embed_track(rel_path, abs_path, embed, sig, force=False):
        """! @brief Whatever the track lacks in space `sig`: its overall vector (similar,
        search, shuffle) and its segment vectors (the radio's joins).
        @return False when the model gave no overall vector."""
        need_emb, need_seg = (True, True) if force else _needs(rel_path, sig)
        ok = True
        if need_emb:
            vec = embed(abs_path)
            if vec is None:
                ok = False
            else:
                host.update_file(rel_path, table="music", dont_write=True,
                                 set={"emb": ml._pack_emb(vec), "emb_sig": sig})
        if need_seg:
            try:
                _embed_segments(rel_path, abs_path, embed, sig)
            except Exception as e:
                log.error(f"music segments {rel_path}: {e}")
        return ok

    _PENDING_SQL = ("SELECT m.rel_path FROM music m LEFT JOIN music_segments s "
                    "ON s.rel_path=m.rel_path AND s.sig=? "
                    "WHERE (m.emb IS NULL OR m.emb_sig IS NULL OR m.emb_sig!=? OR s.rel_path IS NULL)")

    def embed_all(force=False):
        if state["embedding"]:
            return
        state.update(embedding=True, status="embedding")
        try:
            embed, sig, _ = _audio_handle()
            rows = db().execute(
                "SELECT rel_path FROM music" if force else _PENDING_SQL,
                () if force else (sig, sig)).fetchall()
            state.update(emb_total=len(rows), emb_done=0)
            for r in host.thread_manager.paced(rows):
                rp = r["rel_path"]
                ap = host.safe_path(host.media_dir, rp)
                if ap and os.path.exists(ap):
                    try:
                        _embed_track(rp, ap, embed, sig, force=force)
                    except Exception as e:
                        log.error(f"music embed {rp}: {e}")
                state["emb_done"] += 1
            state["status"] = "idle"
        except RuntimeError as e:
            state["status"] = f"error: {e}"
            log.error(f"music embed: {e}")
        finally:
            state["embedding"] = False

    # -- Settings > Models > Music models > Music pipeline > "Run in the background" ----
    # The music pipeline (music_identify: identify, tags, names, art, index, embedding,
    # clusters) one track at a time on the host's background worker, with its progress
    # bar: the tracks whose vector is missing or from another model than the embed step's.
    _sweep_spaces = {}

    def _sweep_sig():
        """! @brief The vector space the pipeline's embed step fills: the Models tab pick's,
        or (the step names its own model) that model's, learned once by loading it."""
        svc = host.get_service("task_pipeline")
        opt = svc["step_option"](music_identify.PID, "music.id_embed", "backend") \
            if svc and svc.get("step_option") else None
        prov = music_identify.embed_provider(opt)
        if prov is None:
            return _quick_audio()[0]
        if prov not in _sweep_spaces:
            try:
                _sweep_spaces[prov] = _audio_handle(prov)[1]
            except RuntimeError:
                return ""
        return _sweep_spaces[prov]

    def _sweep_pending(_db, n, after=""):
        sig = _sweep_sig()
        if not sig:
            return []
        return [r[0] for r in db().execute(
            _PENDING_SQL + " AND m.rel_path > ? ORDER BY m.rel_path LIMIT ?",
            (sig, sig, after or "", n)).fetchall()]

    def _sweep_run(rel_path, abs_path, _handle):
        """! @brief The music pipeline on one track; the last pending track's run is the
        library run's end (the cluster step runs)."""
        last = not [r for r in _sweep_pending(None, 2) if r != rel_path]
        items = [{"rel": rel_path}]
        music_identify.run(items, env={"final": last})
        sig = _sweep_sig()
        rel = items[0]["rel"]
        if sig and db().execute(_PENDING_SQL + " AND m.rel_path=?", (sig, sig, rel)).fetchone():
            raise RuntimeError("; ".join(items[0].get("log") or []) or "no embedding for this track")

    def _sweep_progress(_db):
        sig = _sweep_sig()
        total = db().execute("SELECT COUNT(*) FROM music").fetchone()[0]
        done = total - db().execute(f"SELECT COUNT(*) FROM ({_PENDING_SQL})",
                                    (sig, sig)).fetchone()[0] if sig else 0
        return {"done": done, "total": total}

    host.declare_capability(
        music_identify.CAP, label="Music pipeline", background=True, group="music", kind="pipeline",
        media="audio",
        summary="The music pipeline as one pass per track: identify, tags, file names, covers, the "
                "audio embedding and, at the end, the clusters (steps and the embedding model: the "
                "Music identify graph in Settings > Pipeline).",
        input="rel_paths (the background sweep)", output="music rows, tags, embeddings, clusters")
    host.provide_model(
        music_identify.CAP, "task", label="Music identify pipeline", family="Task pipeline",
        speed="balanced", supports_conf=False,
        note="Runs the Music identify graph (Settings > Pipeline; without the Task pipeline module, "
             "its steps in the default order). Its embedding model is the one picked on its "
             "Audio embedding step (or here in the Models tab).",
        loader=lambda: (lambda *a, **k: None), transform=None,
        available=lambda: True, reason="", cost_mb=0)
    host.add_background_sweep(music_identify.CAP, _sweep_pending, _sweep_run, progress=_sweep_progress)

    def where(clauses=(), params=(), column="rel_path"):
        """! @brief " WHERE ..." of the clauses plus the access policies' (another account's
        users/<name>/ tree is hidden from a signed-in user; admins and workers see all)."""
        vc, vp = host.files_clause(column)
        allc = list(clauses) + vc
        return ((" WHERE " + " AND ".join(allc)) if allc else ""), list(params) + vp

    def load_embeddings(space=None, everyone=False):
        """! @brief Every stored vector in the current audio space the requester may see
        (rows in another model's space are kept but not comparable).
        @param everyone  all tracks, whoever asks (clustering is library-wide)."""
        space = space or _audio_space()
        w, wp = (" WHERE emb IS NOT NULL AND emb_sig=?", [space]) if everyone else \
            where(["emb IS NOT NULL", "emb_sig=?"], [space])
        rows = db().execute(f"SELECT rel_path, emb FROM music{w}", wp).fetchall()
        paths, embs, dim = [], [], None
        for r in rows:
            v = ml.unpack_emb(r["emb"])
            if v is None or v.size == 0:
                continue
            dim = dim or v.size
            if v.size == dim:
                paths.append(r["rel_path"]); embs.append(v)
        return paths, embs

    def rank_by_vector(qv, exclude=None, limit=500):
        """! @brief [(rel_path, cosine)] best first against every track in the current
        space; `exclude` drops one rel_path (the seed itself)."""
        paths, embs = load_embeddings()
        if not paths:
            return []
        M = ml.normalize_matrix(np.vstack(embs), zscore=_zscore())
        q = np.asarray(qv, np.float32).ravel()
        if q.shape[0] != M.shape[1]:
            return []
        q = q / (np.linalg.norm(q) + 1e-9)
        sims = M @ q
        order = np.argsort(-sims)
        return [(paths[i], float(sims[i])) for i in order
                if paths[i] != exclude][:limit]

    def songs_for(order):
        by_path = {}
        if order:
            qm = ",".join("?" * len(order))
            w, wp = where([f"rel_path IN ({qm})"], order)
            for r in db().execute(f"SELECT * FROM music{w}", wp):
                by_path[r["rel_path"]] = row_dict(r)
        return [by_path[p] for p in order if p in by_path]

    # -- core events -------------------------------------------------------
    def _file_index(rel_path, abs_path, force=False):
        if _is_video(abs_path):
            # a music video: a track inside a section, and still a video for the core
            # (its poster, playback); outside a section only a stale row goes
            if _in_section(rel_path):
                try:
                    upsert(rel_path, abs_path, force=force)
                except Exception as e:
                    log.error(f"music index {rel_path}: {e}")
                _videos_dirty()
            elif host.db().execute("SELECT 1 FROM music WHERE rel_path=?", (rel_path,)).fetchone():
                host.update_file(rel_path, table="music", remove=True, dont_write=True)
            return None
        if not _is_audio(abs_path):
            return None
        # its picture first: writing a waveform cover changes the file
        _art_safe(rel_path, abs_path, force=force)
        if not _in_section(rel_path):
            # audio outside a music section is not a track: a stale row goes and the
            # core indexes the file like any other (a stub row, so it is still a
            # library file: in the gallery, playable, taggable)
            if host.db().execute("SELECT 1 FROM music WHERE rel_path=?", (rel_path,)).fetchone():
                host.update_file(rel_path, table="music", remove=True, dont_write=True)
            return None
        try:
            upsert(rel_path, abs_path, force=force)
        except Exception as e:
            log.error(f"music index {rel_path}: {e}")
        return True                      # handled: core skips the image path
    host.on("file.index", _file_index)
    def _embed_one(rel_path, abs_path, provider=None, force=True):
        """! @brief One track's audio embeddings (the music pipelines' embed steps), with
        the Models tab's pick or a step's own `provider`; force=False keeps vectors the
        track already has in that model's space.
        @return False when the model gave no vector."""
        embed, sig, _ = _audio_handle(provider)
        return _embed_track(rel_path, abs_path, embed, sig, force=force)

    music_import.register(host, file_index=_file_index, embed_one=_embed_one, is_video=_is_video, tr=tr,
                          provider_choices=music_identify.provider_choices,
                          embed_provider=music_identify.embed_provider)
    music_identify.register(host, file_index=_file_index, tr=tr, folder_image=ml.folder_image,
                            genre_map=genre_map, embed_one=_embed_one, recluster=lambda: recluster(),
                            folder_description=lambda d: ml.folder_description(d, _book_exts()))

    def _upload_stored(rel_path, filename):
        """! @brief A song arrived: the import pipeline (tags, lyrics, organize, index,
        embedding), or just the index when the pipeline is off. Audio outside the music
        library only goes through it when it may be organized into it."""
        if not _is_track_file(rel_path):
            return None
        hint = music_import.upload_hint()
        organize = hint if hint is not None else bool(host.config.get("music_organize_on_upload", False))
        if host.config.get("music_import_on_upload", True) and (_is_music(rel_path) or
                                                                (organize and _is_audio(rel_path))):
            music_import.enqueue(rel_path, organize=hint)
        elif _is_music(rel_path):
            host.thread_manager.start("music_index", index_all)
        return None
    host.on("upload.stored", _upload_stored)

    def _file_renamed(old_rel, new_rel):
        """! @brief A track keeps its row inside the sections; moved out it stops being
        music, moved in it becomes one."""
        if _is_video(old_rel) or _is_video(new_rel):
            _videos_dirty()
        if not _is_track_file(old_rel) and not _is_track_file(new_rel):
            return None
        _rename_art(old_rel, new_rel)
        if _is_music(new_rel):
            if _is_music(old_rel):
                host.update_file(table="music", where=("rel_path=?", (old_rel,)),
                                 set={"rel_path": new_rel}, dont_write=True)
                db().execute("DELETE FROM music_segments WHERE rel_path=?", (new_rel,))
                db().execute("UPDATE music_segments SET rel_path=? WHERE rel_path=?", (new_rel, old_rel))
                db().commit()
            else:
                ap = host.safe_path(host.media_dir, new_rel)
                if ap and os.path.exists(ap):
                    upsert(new_rel, ap, force=True)
        else:
            host.update_file(old_rel, table="music", remove=True, dont_write=True)
        return None
    host.on("file.renamed", _file_renamed)

    def _rename_art(old_rel, new_rel):
        """! @brief A song's picture follows it (its cache file is named after the path)."""
        r = db().execute("SELECT art FROM music_art WHERE rel_path=?", (old_rel,)).fetchone()
        if r is None:
            return
        art = r["art"]
        if art:
            new_art = _art_name(new_rel, "image/webp" if art.endswith(".webp") else "image/jpeg")
            try:
                os.replace(os.path.join(_art_dir(), art), os.path.join(_art_dir(), new_art))
                art = new_art
            except OSError:
                art = ""
        db().execute("DELETE FROM music_art WHERE rel_path=?", (new_rel,))
        db().execute("UPDATE music_art SET rel_path=?, art=? WHERE rel_path=?", (new_rel, art, old_rel))
        db().commit()

    def _file_deleted(rel_path):
        if _is_video(rel_path):
            _videos_dirty()
        _drop_art(rel_path)
        host.update_file(rel_path, table="music", remove=True, dont_write=True)
        db().execute("DELETE FROM music_segments WHERE rel_path=?", (rel_path,))
        db().commit()
    host.on("file.deleted", _file_deleted)

    def _library_sync(direction, rel_paths=None):
        """! @brief A full pull rebuilds the index from the sections (the core's
        re-index reaches every track through file.index; this drops what is left
        outside a section)."""
        if direction == "pull" and rel_paths is None:
            _drop_outside()
    host.on("library.sync", _library_sync)

    # -- routes ------------------------------------------------------------
    def row_dict(r):
        return {"rel_path": r["rel_path"], "title": r["title"], "artist": r["artist"],
                "album": r["album"], "albumartist": r["albumartist"], "track": r["track"],
                "disc": r["disc"], "year": r["year"], "genre": r["genre"],
                "composer": r["composer"], "comment": r["comment"],
                # the cross-media name for the same field (images, books: description)
                "description": r["comment"],
                "duration": r["duration"], "bitrate": r["bitrate"],
                "samplerate": r["samplerate"], "channels": r["channels"],
                "cluster": r["cluster"],
                "has_emb": r["emb"] is not None,
                "has_cover": _has_cover(r), "size": r["size"], "created": r["created"],
                "song_key": _row_key(r), "video": _video_for(r["rel_path"])}

    def _row_key(r):
        """! @brief The track's song key (music_lib.song_key), "" when its title folds to
        nothing (then it is a song of its own)."""
        try:
            if _is_video(r["rel_path"]):     # a track's own video: the same song as the track
                k = _video_pairs()["key_of_video"].get(r["rel_path"])
                if k is not None:
                    return k
            return ml.song_key(r["title"], r["artist"], r["albumartist"])
        except (IndexError, KeyError):
            return ""

    def _has_cover(r):
        try:
            v = r["has_cover"]
        except (IndexError, KeyError):
            v = None
        return None if v is None else bool(v)

    _NAME = "COALESCE(NULLIF(albumartist,''),NULLIF(artist,''),'(unknown)')"
    _ALB = "COALESCE(NULLIF(album,''),'(unknown)')"
    _GEN = "COALESCE(NULLIF(genre,''),'(none)')"
    # a representative track for a group's cover: one known to have art, else one
    # not yet checked; NULL when every track is known to have none
    _COVER = ("COALESCE(MIN(CASE WHEN has_cover=1 THEN rel_path END), "
              "MIN(CASE WHEN has_cover IS NULL THEN rel_path END))")
    # track order inside an album
    _IN_ALBUM = "COALESCE(disc,0), COALESCE(track,0), title COLLATE NOCASE"

    # sort keys: (primary expression - takes the direction, tie-breakers - always ascending)
    _SONG_SORTS = {
        "default":  (f"{_NAME} COLLATE NOCASE", f"{_ALB} COLLATE NOCASE, {_IN_ALBUM}"),
        "artist":   (f"{_NAME} COLLATE NOCASE", f"{_ALB} COLLATE NOCASE, {_IN_ALBUM}"),
        "album":    (f"{_ALB} COLLATE NOCASE", f"{_NAME} COLLATE NOCASE, {_IN_ALBUM}"),
        "title":    ("title COLLATE NOCASE", f"{_NAME} COLLATE NOCASE"),
        "track":    ("COALESCE(disc,0), COALESCE(track,0)", "title COLLATE NOCASE"),
        "year":     ("(year IS NULL OR year=''), year",
                     f"{_NAME} COLLATE NOCASE, {_ALB} COLLATE NOCASE, {_IN_ALBUM}"),
        "genre":    (f"{_GEN} COLLATE NOCASE", f"{_NAME} COLLATE NOCASE, {_ALB} COLLATE NOCASE, {_IN_ALBUM}"),
        "duration": ("COALESCE(duration,0)", "title COLLATE NOCASE"),
        "added":    ("COALESCE(created,0)", f"{_ALB} COLLATE NOCASE, {_IN_ALBUM}"),
        "bitrate":  ("COALESCE(bitrate,0)", "title COLLATE NOCASE"),
        "size":     ("COALESCE(size,0)", "title COLLATE NOCASE"),
        "path":     ("rel_path", ""),
    }
    _ALBUM_SORTS = {
        "default": (f"{_NAME} COLLATE NOCASE", "year, album COLLATE NOCASE"),
        "artist":  (f"{_NAME} COLLATE NOCASE", "year, album COLLATE NOCASE"),
        "album":   ("album COLLATE NOCASE", "artist COLLATE NOCASE"),
        "title":   ("album COLLATE NOCASE", "artist COLLATE NOCASE"),
        "year":    ("(year IS NULL OR year=''), year", "artist COLLATE NOCASE, album COLLATE NOCASE"),
        "tracks":  ("tracks", "album COLLATE NOCASE"),
        "duration": ("duration", "album COLLATE NOCASE"),
        "added":   ("added", "album COLLATE NOCASE"),
        "genre":   ("genre COLLATE NOCASE", "artist COLLATE NOCASE, album COLLATE NOCASE"),
    }
    _GROUP_SORTS = {     # artists / genres
        "default": ("name COLLATE NOCASE", ""),
        "artist":  ("name COLLATE NOCASE", ""),
        "title":   ("name COLLATE NOCASE", ""),
        "genre":   ("name COLLATE NOCASE", ""),
        "tracks":  ("tracks", "name COLLATE NOCASE"),
        "albums":  ("albums", "name COLLATE NOCASE"),
        "duration": ("duration", "name COLLATE NOCASE"),
        "added":   ("added", "name COLLATE NOCASE"),
    }

    def _order(table, key, desc):
        prim, tie = table.get((key or "default").lower(), table["default"])
        d = " DESC" if desc else ""
        # a leading "(x IS NULL ...)" flag keeps blanks last whichever way it runs
        prim = ", ".join(p.strip() + ("" if p.strip().startswith("(") else d) for p in prim.split(", "))
        return prim + (", " + tie if tie else "")

    def _desc():
        return request.args.get("dir", "").lower() in ("desc", "-", "1", "true")

    def _genre_values():
        """! @brief Every single genre value in the music library, each spelling once
        (case aside): "Hard Rock" and "hard-rock" are both listed, for SQL to match."""
        vals = {}
        for r in db().execute("SELECT DISTINCT genre FROM music WHERE COALESCE(genre,'')<>''"):
            for v in gnr.split_genres(r[0]):
                vals.setdefault(v.lower(), v)
        return list(vals.values())

    def _genres_under(path, exact=False):
        """! @brief The library's genre values that sit at `path` in the genre tree, or
        anywhere under it (exact=False)."""
        gm, want = genre_map(), [gnr.key(x) for x in path]
        out = []
        for v in _genre_values():
            got = [gnr.key(x) for x in gm.node_path(v)]
            if (got == want) if exact else (got[:len(want)] == want):
                out.append(v)
        return out

    def _filters(a, skip=()):
        """! @brief The shared browse filters (text, artist, album, genre, year, cluster)
        as (clauses, params), so every view narrows the same way."""
        clauses, params = [], []
        if "artist" not in skip and a.get("artist", "").strip():
            clauses.append(_NAME + "=?"); params.append(a["artist"].strip())
        if "album" not in skip and a.get("album", "").strip():
            clauses.append(_ALB + "=?"); params.append(a["album"].strip())
        if "genre" not in skip and a.get("genre", "").strip():
            if a["genre"].strip() == "(none)":
                clauses.append("COALESCE(genre,'')=''")
            else:                   # one of the song's genres
                c, p = gnr.like_any([a["genre"].strip()])
                clauses.append(c); params += p
        if "genre" not in skip and a.get("genre_path", "").strip():
            c, p = gnr.like_any(_genres_under(gnr.parse_path(a["genre_path"]),
                                              exact=a.get("genre_exact", "") in ("1", "true")))
            clauses.append(c); params += p
        if a.get("year", "").strip():
            clauses.append("substr(year,1,4)=?"); params.append(a["year"].strip()[:4])
        if a.get("cluster", "").strip() != "":
            try:
                clauses.append("cluster=?"); params.append(int(a["cluster"]))
            except ValueError:
                pass
        q = a.get("q", "").strip()
        if q and not (q.lower().startswith("sem:") or q.startswith("~")):
            for term in q.split():
                like = f"%{term}%"
                clauses.append("(title LIKE ? OR artist LIKE ? OR albumartist LIKE ? OR album LIKE ? "
                               "OR genre LIKE ? OR composer LIKE ? OR year LIKE ? OR rel_path LIKE ?)")
                params += [like] * 8
        return clauses, params

    def status():
        space, text_ok = _quick_audio()          # a status poll never loads a model
        w, wp = where()
        c = db().execute(f"SELECT COUNT(*) tot, COUNT(DISTINCT {_NAME}) artists, "
                         f"COUNT(DISTINCT {_ALB} || char(0) || {_NAME}) albums, "
                         f"COUNT(DISTINCT {_GEN}) genres, SUM(duration) secs FROM music{w}",
                         wp).fetchone()
        w, wp = where(["emb IS NOT NULL", "emb_sig=?"], [space])
        emb = db().execute(f"SELECT COUNT(*) n FROM music{w}", wp).fetchone()["n"] if space else 0
        w, wp = where(["cluster>=0"])
        n = db().execute(f"SELECT COUNT(DISTINCT cluster) c FROM music{w}", wp).fetchone()["c"]
        return jsonify({"success": True, "state": state, "tracks": c["tot"] or 0,
                        "embedded": emb, "artists": c["artists"] or 0,
                        "albums": c["albums"] or 0, "genres": c["genres"] or 0,
                        "hours": round((c["secs"] or 0) / 3600.0, 1), "clusters": n,
                        "provider": host.broker.selected_id("embed.audio"), "space": space,
                        "can_embed": bool(space), "text_search": text_ok,
                        "can_cluster": bool(ml.HAVE_SKLEARN)})

    def reindex():
        host.thread_manager.start("music_index", index_all, bool((request.json or {}).get("force")))
        return jsonify({"success": True})

    def embed():
        try:
            _audio_handle()
        except RuntimeError as e:
            return jsonify({"success": False, "error": str(e)})
        host.thread_manager.start("music_embed", embed_all, bool((request.json or {}).get("force")))
        return jsonify({"success": True})

    def recluster(k=None):
        """! @brief Cluster every embedded track again (the Cluster button and the music
        pipeline's last step) and name each cluster after its top artist.
        @return (number of clusters, None) or (None, error message key)."""
        if state["clustering"]:
            return None, "msg.already_clustering"
        paths, embs = load_embeddings(everyone=True)
        if len(paths) < 2:
            return None, "msg.need_two_embedded"
        state["clustering"] = True
        try:
            labels, kk = ml.cluster_embeddings(paths, embs, k=int(k) if k else None, zscore=_zscore())
            for rp, c in labels.items():
                host.update_file(rp, table="music", set={"cluster": c}, dont_write=True, commit=False)
            db().execute("DELETE FROM music_clusters")
            for c in range(kk):
                members = [p for p, cc in labels.items() if cc == c]
                top = db().execute("SELECT artist, COUNT(*) n FROM music WHERE cluster=? AND artist!='' "
                                   "GROUP BY artist ORDER BY n DESC LIMIT 1", (c,)).fetchone()
                db().execute("INSERT INTO music_clusters(cluster,label,size,created) VALUES(?,?,?,?)",
                             (c, (top["artist"] if top else "") or f"cluster {c}", len(members), time.time()))
            db().commit()
            return kk, None
        finally:
            state["clustering"] = False

    def cluster():
        """! @brief POST {k?}: cluster the embedded tracks (see recluster)."""
        kk, err = recluster((request.json or {}).get("k"))
        if err:
            return jsonify({"success": False, "error": tr(err)})
        return jsonify({"success": True, "k": kk})

    def clusterlist():
        """! @brief The clusters with the tracks the requester may see: their count, and the
        label named after the top artist among them (another account's artist never shows)."""
        labels = {r["cluster"]: r["label"] for r in db().execute("SELECT cluster, label FROM music_clusters")}
        w, wp = where(["cluster>=0"])
        sizes = db().execute(f"SELECT cluster, COUNT(*) n FROM music{w} GROUP BY cluster", wp).fetchall()
        out = []
        for r in sizes:
            w, wp = where(["cluster=?", "artist!=''"], [r["cluster"]])
            top = db().execute(f"SELECT artist, COUNT(*) n FROM music{w} GROUP BY artist "
                               "ORDER BY n DESC LIMIT 1", wp).fetchone()
            label = labels.get(r["cluster"]) if top is None or not host.files_clause()[0] else top["artist"]
            out.append({"cluster": r["cluster"], "label": label or f"cluster {r['cluster']}", "size": r["n"]})
        out.sort(key=lambda c: -c["size"])
        return jsonify({"success": True, "clusters": out})

    # -- folder art and descriptions (the Plex layout inside a music section) -----
    # Artist/Album/01 - Track.flac: an image in the album folder is the album art,
    # one in the artist folder the artist picture, a book-kind file in either its
    # description. Looked up per folder, cached by the folder's mtime.
    _FOLDER_INFO = {}    # rel folder -> (dir mtime, {"image", "description_rel", "description"})

    def _section_dirs(rel_path):
        """! @brief (album folder, artist folder) of a track, as rel paths, by depth inside
        the section: Artist/Album/x -> both; Artist/x -> the artist folder serves as
        both; x -> neither. None where there is none."""
        sid, user, inner = host.core.library_section(rel_path)
        if sid != "music" or not inner:
            return None, None
        base = rel_path[:len(rel_path) - len(inner)].rstrip("/")
        parts = inner.split("/")
        if len(parts) < 2:
            return None, None
        album = f"{base}/{'/'.join(parts[:-1])}"
        artist = f"{base}/{parts[0]}"
        return album, artist

    def _folder_info(rel_dir):
        """! @brief {"image", "description_rel", "description"} of a section folder
        (rel paths, the description's text for plain-text formats), from disk."""
        empty = {"image": None, "description_rel": None, "description": None}
        if not rel_dir:
            return empty
        ad = host.safe_path(host.media_dir, rel_dir)
        try:
            mtime = os.path.getmtime(ad) if ad else None
        except OSError:
            mtime = None
        if mtime is None:
            return empty
        hit = _FOLDER_INFO.get(rel_dir)
        if hit and hit[0] == mtime:
            return hit[1]
        img = ml.folder_image(ad, any_image=True)
        desc = ml.folder_description(ad, _book_exts())
        info = {"image": host.core.rel(img) if img else None,
                "description_rel": host.core.rel(desc) if desc else None,
                "description": ml.read_description(desc) if desc else None}
        _FOLDER_INFO[rel_dir] = (mtime, info)
        return info

    def _album_extras(any_rel):
        """! @brief The fields a folder adds to an album row."""
        album_dir, _ = _section_dirs(any_rel or "")
        info = _folder_info(album_dir)
        return {"folder": album_dir, "art_rel": info["image"],
                "description_rel": info["description_rel"], "description": info["description"]}

    def _artist_extras(any_rel):
        """! @brief The fields a folder adds to an artist row."""
        _, artist_dir = _section_dirs(any_rel or "")
        info = _folder_info(artist_dir)
        return {"folder": artist_dir, "picture_rel": info["image"],
                "description_rel": info["description_rel"], "description": info["description"]}

    music_editors.register(host, tr=tr, name_sql=_NAME, album_sql=_ALB, section_dirs=_section_dirs,
                           folder_info=_folder_info)

    # -- music videos ------------------------------------------------------------
    # A video beside a track with the same name (Artist/Album/Song.flac +
    # Artist/Album/Song.mp4) is that track's music video: the track plays it in
    # place of the visualizer, and the video's own row counts as the same song.
    # Any other video in the section (Artist/Singles/Song.mp4) is a track of its
    # own and nothing else. The pairs come from the music table's rows, again
    # whenever a video is indexed, moved or deleted, and at most every _VIDEO_TTL s.
    _VIDEO_TTL = 600.0
    _VIDEOS = {"built": 0.0, "dirty": True, "video_of": {}, "key_of_video": {}}
    _video_lock = threading.Lock()

    def _videos_dirty():
        _VIDEOS["dirty"] = True

    def _video_pairs():
        """! @brief {"video_of": {audio rel: video rel}, "key_of_video": {video rel: the
        audio track's song key}}, rebuilt when stale."""
        now = time.time()
        if not _VIDEOS["dirty"] and now - _VIDEOS["built"] < _VIDEO_TTL:
            return _VIDEOS
        with _video_lock:
            if not _VIDEOS["dirty"] and now - _VIDEOS["built"] < _VIDEO_TTL:
                return _VIDEOS
            _VIDEOS["dirty"] = False
            exts = sorted(getattr(host.media, "VIDEO_EXTS", ()) or ())
            video_of, key_of_video = {}, {}
            if exts:
                like = " OR ".join("lower(rel_path) LIKE ?" for _ in exts)
                videos = [r["rel_path"] for r in db().execute(
                    f"SELECT rel_path FROM music WHERE {like}", [f"%{e}" for e in exts])]
                for v in videos:
                    stem = os.path.splitext(v)[0]
                    pat = stem.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"
                    for r in db().execute("SELECT rel_path, title, artist, albumartist FROM music "
                                          "WHERE rel_path LIKE ? ESCAPE '\\'", (pat,)):
                        a = r["rel_path"]
                        if _is_audio(a) and os.path.splitext(a)[0] == stem:
                            video_of[a] = v
                            key_of_video[v] = ml.song_key(r["title"], r["artist"], r["albumartist"])
                            break
            _VIDEOS.update(video_of=video_of, key_of_video=key_of_video, built=time.time())
        return _VIDEOS

    def _video_for(rel_path):
        """! @brief The video a track plays (rel path), or None: a video track is its own;
        an audio track has the one beside it with the same name, if any."""
        if _is_video(rel_path):
            return rel_path
        try:
            return _video_pairs()["video_of"].get(rel_path)
        except Exception as e:
            log.error(f"music videos: {e}")
            return None

    def artists():
        a = request.args
        cl, cp = _filters(a, skip=("artist",))
        w, wp = where(cl, cp)
        rows = db().execute(
            f"SELECT {_NAME} AS name, COUNT(*) AS tracks, COUNT(DISTINCT {_ALB}) AS albums, "
            f"SUM(COALESCE(duration,0)) AS duration, MAX(COALESCE(created,0)) AS added, "
            f"{_COVER} AS cover_rel, MIN(rel_path) AS any_rel FROM music{w} GROUP BY {_NAME} "
            f"ORDER BY {_order(_GROUP_SORTS, a.get('sort'), _desc())}", wp).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d.update(_artist_extras(d.pop("any_rel")))
            out.append(d)
        return jsonify({"success": True, "artists": out})

    def albums():
        a = request.args
        cl, cp = _filters(a, skip=("album",))
        w, wp = where(cl, cp)
        rows = db().execute(
            f"SELECT {_ALB} AS album, {_NAME} AS artist, COUNT(*) AS tracks, "
            f"MIN(NULLIF(substr(year,1,4),'')) AS year, MIN(NULLIF(genre,'')) AS genre, "
            f"SUM(COALESCE(duration,0)) AS duration, MAX(COALESCE(created,0)) AS added, "
            f"{_COVER} AS cover_rel, MIN(rel_path) AS any_rel FROM music{w} GROUP BY {_ALB}, {_NAME} "
            f"ORDER BY {_order(_ALBUM_SORTS, a.get('sort'), _desc())}", wp).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d.update(_album_extras(d.pop("any_rel")))
            out.append(d)
        return jsonify({"success": True, "albums": out})

    def _genre_groups(rows, tree, parent):
        """! @brief Music rows grouped by genre: one group per genre value (a song with
        several counts in each), or with `tree` one per child of `parent` in the genre tree
        (a song counts in a child when one of its genres is in that subtree; one whose genre
        is `parent` itself goes in the "self" group)."""
        gm, pk, depth = genre_map(), [gnr.key(x) for x in parent], len(parent)
        groups = {}
        for r in rows:
            for v in gnr.split_genres(r["genre"]) or [None]:
                if v is None:
                    if tree and depth:
                        continue
                    gk, name, path, deeper, own = "\0none", "(none)", "", False, False
                elif tree:
                    p = gm.node_path(v)
                    keys = [gnr.key(x) for x in p]
                    if keys[:depth] != pk or (depth and len(p) < depth):
                        continue
                    if len(p) == depth:
                        gk, name, path, deeper, own = "\0self", parent[-1], gnr.PATH_SEP.join(p), False, True
                    else:
                        gk, name = keys[depth], p[depth]
                        path, deeper, own = gnr.PATH_SEP.join(p[:depth + 1]), len(p) > depth + 1, False
                else:
                    gk, name, path, deeper, own = gnr.key(v), v, "", False, False
                g = groups.setdefault(gk, {"name": name, "path": path, "self": own, "children": False,
                                           "rels": set(), "albums": set(), "artists": set(),
                                           "duration": 0.0, "added": 0.0, "cover": None, "maybe": None})
                g["children"] = g["children"] or deeper
                rel = r["rel_path"]
                if rel in g["rels"]:
                    continue
                g["rels"].add(rel)
                g["albums"].add(r["album"].lower())
                g["artists"].add(r["artist"].lower())
                g["duration"] += r["duration"] or 0
                g["added"] = max(g["added"], r["created"] or 0)
                slot = "cover" if r["has_cover"] == 1 else ("maybe" if r["has_cover"] is None else None)
                if slot and (g[slot] is None or rel < g[slot]):
                    g[slot] = rel
        return [{"name": g["name"], "path": g["path"], "self": g["self"], "has_children": g["children"],
                 "tracks": len(g["rels"]), "albums": len(g["albums"]), "artists": len(g["artists"]),
                 "duration": g["duration"], "added": g["added"], "cover_rel": g["cover"] or g["maybe"]}
                for g in groups.values()]

    def genres():
        """! @brief GET -> {"genres": [...]}: the genres of the songs the browse filters
        leave, each with its track / album / artist counts and a cover. ?tree=1 lists one
        level of the genre tree (?parent=Rock|Hard Rock for its children; "path" and
        "has_children" on each, "self" on the parent's own songs)."""
        a = request.args
        cl, cp = _filters(a, skip=("genre",))
        w, wp = where(cl, cp)
        rows = db().execute(
            f"SELECT rel_path, genre, {_NAME} AS artist, {_ALB} AS album, COALESCE(duration,0) AS duration, "
            f"COALESCE(created,0) AS created, has_cover FROM music{w}", wp).fetchall()
        tree = a.get("tree", "") in ("1", "true")
        parent = gnr.parse_path(a.get("parent")) if tree else []
        out = _genre_groups(rows, tree, parent)
        sort = (a.get("sort") or "").lower()
        num = sort if sort in ("tracks", "albums", "duration", "added") else None
        out.sort(key=lambda g: g["name"].lower())
        if num:
            out.sort(key=lambda g: g[num], reverse=_desc())
        elif _desc():
            out.reverse()
        out.sort(key=lambda g: (not g["self"], g["name"] == "(none)"))   # the parent's own first, none last
        return jsonify({"success": True, "genres": out, "tree": tree, "parent": parent})

    def semantic_songs(query, limit=200):
        """! @brief Text -> tracks through the audio model's text tower ("sem:christmas").
        Returns (songs, error)."""
        _, space, embed_text = _try_audio_handle()
        if not space:
            return [], tr("msg.no_model")
        if embed_text is None:
            return [], ("The picked audio model has no text space; pick CLAP or "
                        "MuQ-MuLan for text search over music.")
        pos, neg = [], []
        for w in query.split():
            (neg if w.startswith("-") and len(w) > 1 else pos).append(w.lstrip("-"))
        if not pos:
            return [], tr("msg.sem_needs_term")
        qv = embed_text(" ".join(pos))
        if qv is None:
            return [], tr("msg.embed_query_failed")
        hits = rank_by_vector(qv, limit=limit)
        if not hits:
            return [], f"No tracks embedded in '{space}' - press Embed first."
        negs = [v for v in (embed_text(t) for t in neg) if v is not None]
        if negs:
            paths, embs = load_embeddings()
            M = ml.normalize_matrix(np.vstack(embs), zscore=_zscore()); idx = {p: i for i, p in enumerate(paths)}
            w = float(host.config.get("semantic_negative_weight") or 0.7)
            pen = np.max(np.stack([M @ (v / (np.linalg.norm(v) + 1e-9)) for v in negs]), axis=0)
            hits = sorted(((p, sc - w * pen[idx[p]]) for p, sc in hits), key=lambda h: -h[1])
        top = hits[0][1]
        ratio = float(host.config.get("semantic_relative_cutoff") or 0)
        hits = [h for h in hits if h[1] >= top * ratio] if top > 0 else hits
        out = songs_for([p for p, _ in hits])
        score = dict(hits)
        for s_ in out:
            s_["score"] = round(score.get(s_["rel_path"], 0.0), 4)
        return out, None

    def songs():
        a = request.args
        q = a.get("q", "").strip()
        if q.lower().startswith("sem:") or q.startswith("~"):
            out, err = semantic_songs(q[4:].strip() if q.lower().startswith("sem:") else q[1:].strip())
            if err:
                return jsonify({"success": False, "error": err})
            # the other filters still narrow a semantic result
            cl, cp = _filters(a)
            if cl and out:
                w, wp = where(cl + [f"rel_path IN ({','.join('?' * len(out))})"],
                              cp + [s_["rel_path"] for s_ in out])
                keep = {r["rel_path"] for r in db().execute(f"SELECT rel_path FROM music{w}", wp)}
                out = [s_ for s_ in out if s_["rel_path"] in keep]
            return jsonify({"success": True, "total": len(out), "page": 0, "page_size": len(out),
                            "songs": out, "mode": "semantic"})
        cl, cp = _filters(a)
        w, params = where(cl, cp)
        try:
            per = max(1, min(2000, int(a.get("per", 200))))
            page = max(0, int(a.get("page", 0)))
        except ValueError:
            per, page = 200, 0
        total = db().execute(f"SELECT COUNT(*) FROM music{w}", params).fetchone()[0]
        secs = db().execute(f"SELECT SUM(duration) FROM music{w}", params).fetchone()[0] or 0
        key = a.get("sort", "default")
        if (key or "default") == "default" and a.get("album", "").strip():
            key = "track"          # an album plays in track order
        rows = db().execute(f"SELECT * FROM music{w} ORDER BY {_order(_SONG_SORTS, key, _desc())} "
                            "LIMIT ? OFFSET ?", (*params, per, page * per)).fetchall()
        return jsonify({"success": True, "total": total, "page": page, "page_size": per,
                        "duration": secs, "songs": [row_dict(r) for r in rows]})

    def track():
        rp = request.args.get("rel_path", "")
        if not rp or not host.check_path(rp):
            return jsonify({"success": False, "error": "not found"}), 404
        w, wp = where(["rel_path=?"], [rp])
        r = db().execute(f"SELECT * FROM music{w}", wp).fetchone()
        ap = None
        if r is None:
            ap = host.safe_path(host.media_dir, rp)
            if ap and os.path.exists(ap) and _is_music(rp):
                upsert(rp, ap)
                r = db().execute(f"SELECT * FROM music{w}", wp).fetchone()
        if r is None:
            if ap and os.path.exists(ap) and _is_audio(ap):
                # a song outside the sections: playable from the gallery, but not a
                # track of the library (no row, no embedding, not in the Music tab)
                return jsonify({"success": True, "song": _loose_song(rp, ap)})
            return jsonify({"success": False, "error": "not found"}), 404
        return jsonify({"success": True, "song": row_dict(r)})

    def _loose_song(rp, ap):
        """! @brief row_dict's shape for an audio file outside the music sections, read
        from the file itself, its tags included."""
        m = amd.read_tags(ap)
        try:
            size, created = os.path.getsize(ap), os.path.getmtime(ap)
        except OSError:
            size, created = 0, None
        return {"rel_path": rp,
                "title": m["title"] or os.path.splitext(os.path.basename(rp))[0],
                **{k: m[k] for k in ("artist", "album", "albumartist", "track", "disc", "year",
                                     "genre", "composer", "comment", "duration", "bitrate",
                                     "samplerate", "channels")},
                "description": m["comment"],
                "cluster": None,
                "has_emb": False, "has_cover": bool(ml.read_cover(amd, ap)),
                "size": size, "created": created, "song_key": "", "video": None}

    def art(filename):
        """! @brief A song's gallery picture (make_art). Made here when the song has none
        yet - already in the library before pictures, or its picture went missing - as
        image thumbnails are made when first shown. 404 when it can have none (no art,
        covers off): the tile shows a note instead."""
        if not host.check_path(filename):
            return jsonify({"success": False, "error": "not found"}), 404

        def _pic():
            r = db().execute("SELECT art FROM music_art WHERE rel_path=?", (filename,)).fetchone()
            p = os.path.join(_art_dir(), r["art"]) if r and r["art"] else None
            return r, (p if p and os.path.exists(p) else None)

        r, p = _pic()
        if p is None:
            ap = host.safe_path(host.media_dir, filename)
            if ap and os.path.exists(ap) and _is_audio(ap) and not _is_video(ap):
                # no row: never made; a row naming a missing file: made again. A row with
                # no picture for this version of the file is not retried on every view
                # (make_art skips it; the backfill retries those).
                _art_safe(filename, ap, force=bool(r and r["art"]))
                r, p = _pic()
        if p is None:
            return jsonify({"success": False, "error": "no picture"}), 404
        return send_file(os.path.abspath(p), conditional=True, max_age=3600,
                         mimetype="image/webp" if p.endswith(".webp") else "image/jpeg")

    _NO_COVER = {}     # rel_path -> mtime known to have no art (spares re-reading the file)

    def cover(filename):
        fp = host.safe_path(host.media_dir, filename)
        if not fp or not os.path.exists(fp):
            return jsonify({"success": False, "error": "not found"}), 404
        mt = os.path.getmtime(fp)
        if _NO_COVER.get(filename) == mt:
            return jsonify({"success": False, "error": "no cover"}), 404
        got = ml.read_cover(amd, fp, any_image=_in_section(filename))
        has = 1 if got or _is_video(fp) else 0
        known = db().execute("SELECT has_cover FROM music WHERE rel_path=?", (filename,)).fetchone()
        if known is not None and known["has_cover"] != has:
            host.update_file(filename, table="music", dont_write=True, set={"has_cover": has})
        if not got and _is_video(fp):
            return redirect(f"/api/thumb/{quote(filename)}")    # a music video's own frame
        if not got:
            _NO_COVER[filename] = mt
            return jsonify({"success": False, "error": "no cover"}), 404
        data, mime = got
        resp = send_file(io.BytesIO(data), mimetype=mime, conditional=False, max_age=3600)
        resp.headers["Last-Modified"] = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(mt))
        return resp

    # -- gallery: one tile per track, beside books and comics ---------------
    def query_music(text, folder, structured=None):
        """! @brief Tracks for the gallery search (kind 'audio'). Structured tokens are
        image properties (person:, width:, is:, ...) no track can satisfy, so any
        of them leaves music out, as books do."""
        if structured:
            return []
        recursive = False
        try:
            if has_request_context():
                recursive = request.args.get("recursive", "").strip().lower() in ("1", "true", "yes", "on")
        except Exception:
            pass
        clauses, params = host.core.folder_scope_clause("rel_path", folder, recursive)
        if text:
            if text.lower().startswith("sem:") or text.startswith("~"):
                return []
            for term in text.split():
                like = f"%{term}%"
                clauses.append("(title LIKE ? OR artist LIKE ? OR albumartist LIKE ? OR album LIKE ? "
                               "OR genre LIKE ? OR rel_path LIKE ?)")
                params += [like] * 6
        w, wp = where(clauses, params)
        try:
            rows = db().execute(f"SELECT rel_path, title, artist, albumartist, album, duration, "
                                f"has_cover FROM music{w} ORDER BY rel_path", wp).fetchall()
        except Exception:
            return []
        dims = art_dims([r["rel_path"] for r in rows])
        return [{"kind": "audio", "filename": r["rel_path"], "rel_path": r["rel_path"],
                 "art": dims.get(r["rel_path"]),
                 "title": r["title"] or r["rel_path"].rsplit("/", 1)[-1],
                 "artist": r["albumartist"] or r["artist"] or "", "album": r["album"] or "",
                 "duration": r["duration"] or 0, "has_cover": r["has_cover"] != 0,
                 "width": 1, "height": 1, **tile_picture(r["rel_path"], dims)} for r in rows]
    host.register_search_provider(query_music, feature="tab.music")

    ## @brief Fields /api/music/meta and the service's write_meta take: the audio writer's
    # (music_metadata: title ... comment, plus description = the comment), all stored in
    # the song file itself. A track's tags are the tagging module's (see _set_song_tags).
    _META_KEYS = tuple(amd.WRITER_FIELDS)

    def _mirror_written(rp, ap, fields, written):
        """! @brief music_metadata wrote (or, DB-only, accepted) format fields for a file:
        mirror them into the index row of a track, with the file's new stamp so no
        re-index follows, and audit the edit. A keyword-slot write (dc:subject followed into
        the song by the metadata module) only moves the stamp: keywords are not indexed here."""
        row = {k: v for k, v in fields.items() if k != "keywords"}
        if isinstance(row.get("genre"), (list, tuple)):     # several genres: one text in the row
            row["genre"] = gnr.join_genres(row["genre"])
        audited = sorted(row)
        if written:
            # the song file changed under us: its new stamp, so no re-index follows
            try:
                row["mtime"], row["size"] = os.path.getmtime(ap), os.path.getsize(ap)
            except OSError:
                pass
        # audio outside the music sections is not a track: an edit must not make it one
        # (the gallery would list it twice, as a file and as a track)
        if row and (db().execute("SELECT 1 FROM music WHERE rel_path=?", (rp,)).fetchone()
                    or (audited and _in_section(rp))):
            host.update_file(rp, table="music", set=row, dont_write=True)
        if audited:
            host.core.audit("music_meta", f"file={rp!r} fields={audited}")
    amd.on_written(_mirror_written)

    def _set_song_tags(rel, wanted):
        """! @brief The track editor's tag list, through the tagging feature (as the
        requester): tags no longer listed are removed, new ones added, and a suggestion
        still listed stays a suggestion. Nothing happens while tagging is off.
        @param wanted  the tags the editor shows: a list of tag texts or a comma-separated str.
        @return None, or the error text."""
        api, tg = host.feature_api("tagging"), host.get_service("tagging")
        if api is None or tg is None:
            return None
        if isinstance(wanted, str):
            wanted = wanted.split(",")
        want = {}
        for t in wanted or []:
            p = tg.parse(str(t))
            if p:
                want.setdefault(p["text"].casefold(), p["text"])
        try:
            have = {x["tag"].casefold(): x["tag"] for x in api.get(rel)}
            for fn, tags in ((api.remove, [t for k, t in have.items() if k not in want]),
                             (api.add, [t for k, t in want.items() if k not in have])):
                if tags:
                    res = fn(rel, tags) or {}
                    if not res.get("success"):
                        return res.get("error") or tr("msg.tags_failed")
        except PermissionError as e:
            return str(e) or tr("msg.tags_failed")
        return None

    def meta():
        """! @brief Save the track editor: the format fields into the file (the audio
        writer), the tags through the tagging module."""
        d = request.json or {}
        rel = d.get("rel_path", "")
        if not host.check_path(rel, write=True):
            return jsonify({"success": False, "error": "file not found"}), 404
        fields = {k: d[k] for k in _META_KEYS if k in d}
        before = db().execute("SELECT * FROM music WHERE rel_path=?", (rel,)).fetchone()
        res = host.update_file(rel, set=fields)
        if not res.get("success"):
            return jsonify({"success": False, "error": res.get("error") or "file not found"}), 404
        # a hand edit: the identify pipeline must not change these fields back
        edited = [k for k, v in fields.items()
                  if before is None or k not in before.keys() or str(before[k] or "") != str(v or "")]
        if edited:
            try:
                music_identify.lock(rel, edited)
            except Exception as e:
                log.warning(f"music meta: lock {rel}: {e}")
        out = {"success": True, "file_written": res.get("file_written", False)}
        err = _set_song_tags(rel, d["tags"]) if "tags" in d else None
        if err:
            out["tags_error"] = err
        return jsonify(out)

    def stream(filename):
        fp = host.safe_path(host.media_dir, filename)
        if not fp or not os.path.exists(fp):
            return jsonify({"success": False, "error": "not found"}), 404
        # abspath: send_file resolves relative paths against the app root,
        # not the working directory.
        return common.guard_inline(send_file(os.path.abspath(fp), conditional=True))

    def shuffle():
        d = request.json or {}
        seed, seed_type = d.get("seed", ""), d.get("seed_type", "song")
        temp = float(d.get("temperature", 0.25))
        w, wp = where(["emb IS NOT NULL", f"{_NAME}=?" if seed_type == "artist" else "rel_path=?"], [seed])
        seed_vecs = [v for v in (ml.unpack_emb(r["emb"]) for r in db().execute(
            f"SELECT emb FROM music{w}", wp).fetchall()) if v is not None]
        if not seed_vecs:
            return jsonify({"success": False, "error": tr("msg.seed_no_embedding")})
        paths, embs = load_embeddings()
        order = ml.shuffle_by(seed_vecs, paths, embs, temperature=temp, zscore=_zscore(), limit=len(paths))
        # versions of one song sit side by side in embedding space: keep the first
        # (best-scored) of each, so the list is songs, not 15 takes of one
        out = one_per_song(songs_for(order))[:500]
        return jsonify({"success": True, "songs": out})

    def one_per_song(songs, skip_keys=()):
        """! @brief The first of each song (by song_key) in a list of song dicts,
        leaving out the songs in `skip_keys`."""
        seen, out = set(skip_keys), []
        for s_ in songs:
            k = s_.get("song_key") or ("path:" + s_["rel_path"])
            if k in seen:
                continue
            seen.add(k)
            out.append(s_)
        return out

    def similar_tracks(rel_path, top_k=60, distinct=True):
        """! @brief (hits, songs, error): the tracks nearest to one track in the current
        space - the editor's Similar button and the player's next-track pick.
        @param distinct  other versions of the same song (and repeats of a song among
                         the hits) are left out: the nearest neighbours of a song are
                         otherwise its own live / remaster / compilation copies."""
        if not host.check_path(rel_path):
            return [], [], "not found"
        row = db().execute("SELECT rel_path, emb, emb_sig, title, artist, albumartist FROM music WHERE rel_path=?",
                           (rel_path,)).fetchone()
        space = _audio_space()
        if not space:
            return [], [], tr("msg.no_model")
        v = ml.unpack_emb(row["emb"]) if row and row["emb_sig"] == space else None
        if v is None:
            embed, _, _ = _try_audio_handle()
            ap = host.safe_path(host.media_dir, rel_path)
            if embed is None or not ap or not os.path.exists(ap):
                return [], [], tr("msg.track_no_embedding")
            v = embed(ap)
            if v is None:
                return [], [], tr("msg.embed_track_failed")
            host.update_file(rel_path, table="music", dont_write=True,
                             set={"emb": ml._pack_emb(v), "emb_sig": space})
        hits = rank_by_vector(v, exclude=rel_path, limit=top_k * 6 if distinct else top_k)
        if not hits:
            return [], [], f"No other tracks embedded in '{space}' - press Embed first."
        out = songs_for([p for p, _ in hits])
        if distinct:
            seed_key = _row_key(row) if row else ""
            out = one_per_song(out, skip_keys=(seed_key,) if seed_key else ())[:top_k]
            keep = {s_["rel_path"] for s_ in out}
            hits = [h for h in hits if h[0] in keep]
        score = dict(hits)
        for s_ in out:
            s_["score"] = round(score.get(s_["rel_path"], 0.0), 4)
        return hits, out, None

    # -- radio: a route through the whole library, round after round -------
    # One round = every eligible track once, ordered as a smooth walk through
    # embedding space (music_lib.route_playlist). Seasonal tracks play only in their
    # season (seasons.py), or in their season's own radio;
    # low-rated tracks sit some rounds out; loved tracks may come round twice,
    # never within `music_radio_min_gap_hours` of playback. Each round starts
    # where the last one ended, so the walk keeps going instead of jumping.
    host.add_config_key("music_radio_min_gap_hours", default=4.0,
                        validate=lambda v: max(0.0, min(72.0, float(v if v not in (None, "") else 4.0))))
    # the one list of seasonal terms from before seasons: read once, into a season
    host.add_config_key("music_radio_seasonal_terms", default=seas.OLD_TERMS_DEFAULT,
                        validate=lambda v: str(v or ""))
    host.add_config_key("music_radio_seasons", default=[dict(x) for x in seas.DEFAULT_SEASONS],
                        validate=seas.clean)
    host.add_config_key("music_radio_seasonal_cutoff", default=0.0,
                        validate=lambda v: max(0.0, min(1.0, float(v if v not in (None, "") else 0.0))))
    host.add_config_key("music_radio_keep_playlists", default=10,
                        validate=lambda v: max(0, min(500, int(v if v not in (None, "") else 10))))
    host.add_settings_field(key="music_radio_keep_playlists", label="Radio: save the last rounds as playlists",
                            kind="number", pane="module",
                            help="Each new radio round is saved as a playlist; older saved rounds past this "
                                 "many are removed (one you renamed or edited is kept). 0 = don't save.")
    host.add_config_key("music_radio_min_stars", default=0,
                        validate=lambda v: max(0, min(5, int(v or 0))))
    host.add_settings_field(key="music_radio_min_gap_hours", label="Radio: hours of playback before a track may repeat",
                            kind="number", pane="module", help="Applies to repeats within and across rounds.")
    host.add_settings_field(key="music_radio_seasons", label="Radio: seasons", kind="rows", pane="module",
                            columns=[{"key": "name", "label": "Season", "placeholder": "Winter"},
                                     {"key": "terms", "label": "Songs with these words", "placeholder": "snow, winter"},
                                     {"key": "start", "label": "From (MM-DD)", "placeholder": "12-01", "optional": True},
                                     {"key": "end", "label": "To (MM-DD)", "placeholder": "02-28", "optional": True}],
                            help="A season's songs play in the radio only between its dates (and in its own "
                                 "radio any time). Words match the title, album, genre, tags or comment. Seasons "
                                 "may overlap: a song in several plays only while all of them are on. No dates = "
                                 "only in its own radio.")

    def _migrate_seasonal_terms():
        """! @brief A changed "seasonal terms" list (before seasons) becomes a season of its
        own without dates: those songs stayed out of the radio, and still do."""
        old = (host.config.get("music_radio_seasonal_terms") or "").strip()
        cur = list(host.config.get("music_radio_seasons") or [])
        if not old or old == seas.OLD_TERMS_DEFAULT or any(x.get("id") == "legacy" for x in cur):
            return
        cur.append({"id": "legacy", "name": "Seasonal (the old list)", "terms": old, "start": "", "end": ""})
        host.set_config("music_radio_seasons", cur)
        host.set_config("music_radio_seasonal_terms", seas.OLD_TERMS_DEFAULT)
    host.on_startup(_migrate_seasonal_terms)
    host.add_settings_field(key="music_radio_seasonal_cutoff", label="Radio: semantic seasonal cutoff",
                            kind="number", pane="module",
                            help="0 = off (try 0.3).")
    host.add_settings_field(key="music_radio_min_stars", label="Radio: never play tracks rated below",
                            kind="number", pane="module", help="0 = play everything (unrated tracks always play).")
    host.add_table("""
        CREATE TABLE IF NOT EXISTS music_plays (
            rel_path  TEXT NOT NULL,
            played_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_music_plays_path ON music_plays(rel_path, played_at);
        CREATE INDEX IF NOT EXISTS idx_music_plays_time ON music_plays(played_at);
        CREATE TABLE IF NOT EXISTS music_radio (
            k TEXT PRIMARY KEY, v TEXT
        );
    """, kind="state")  # play history and radio state
    # inclusion odds per user star rating; None (unrated) always plays;
    # a second copy in the round for the ones people keep rating up
    _KEEP = {0: 0.15, 1: 0.25, 2: 0.5, 3: 0.8, 4: 1.0, 5: 1.0}
    _TWICE = {4: 0.35, 5: 0.75}

    def _radio_get(k, default=None):
        r = db().execute("SELECT v FROM music_radio WHERE k=?", (k,)).fetchone()
        return json.loads(r["v"]) if r else default

    def _radio_set(k, v):
        db().execute("INSERT OR REPLACE INTO music_radio(k,v) VALUES(?,?)", (k, json.dumps(v))); db().commit()

    def _stars():
        """! @brief {rel_path: user stars} from the rating module ({} while it is off)."""
        rs = host.get_service("rating")
        try:
            return rs.user_stars() if rs is not None else {}
        except Exception:
            return {}

    def _seasons():
        return list(host.config.get("music_radio_seasons") or [])

    def _with_tags(rows):
        """! @brief `rows` as dicts, each with "tags": its tags' words (namespace dropped,
        levels joined by spaces) from the tagging module's file enricher ("" while
        tagging is off), so the seasons' word match sees them.
        @param rows  dicts or rows with rel_path."""
        rows = [dict(r) for r in rows]
        stubs = [{"rel_path": r["rel_path"]} for r in rows]
        host.enrich_file_rows(db(), stubs, path_key="rel_path")
        for r, st in zip(rows, stubs):
            r["tags"] = " ".join(str(t).split(":", 1)[-1].replace("|", " ")
                                 for t in st.get("tags") or [])
        return rows

    def _seasonal(rows, embs_by_path, embed_text):
        """! @brief {rel_path: {season id}}: word match on the title / album / genre / tags /
        comment, plus (opt-in) the audio model's own text tower."""
        semantic_fn = None
        cutoff = float(host.config.get("music_radio_seasonal_cutoff") or 0)
        if cutoff > 0 and embed_text is not None and embs_by_path:
            paths = list(embs_by_path)
            M = ml.normalize_matrix(np.vstack([embs_by_path[p] for p in paths]), zscore=_zscore())

            def semantic(t):
                q = embed_text(t)
                if q is None or q.shape[0] != M.shape[1]:
                    return ()
                q = q / (np.linalg.norm(q) + 1e-9)
                return [paths[int(i)] for i in np.flatnonzero(M @ q >= cutoff)]
            semantic_fn = semantic
        return seas.classify(_with_tags(rows), _seasons(), semantic_fn)

    def _place_after_gap(order, dur, item, min_gap, after_idx, embs_by_path):
        """! @brief Insert `item` into `order` at the smoothest spot at least `min_gap`
        seconds of playback after position `after_idx`; returns the index used
        or None when the round isn't long enough."""
        cum = np.cumsum([dur.get(p, 240.0) for p in order])
        base = cum[after_idx] if after_idx >= 0 else 0.0
        cand = np.flatnonzero(cum - base >= min_gap)
        if cand.size == 0:
            return None
        v = embs_by_path.get(item)
        if v is None:
            j = int(cand[0])
        else:
            v = v / (np.linalg.norm(v) + 1e-9)
            best, j = -2.0, int(cand[0])
            for c in cand[:2000]:
                w = embs_by_path.get(order[c])
                if w is None:
                    continue
                sc = float((w / (np.linalg.norm(w) + 1e-9)) @ v)
                if sc > best:
                    best, j = sc, int(c)
        order.insert(j + 1, item)
        return j + 1

    def _segments(paths, space, embs_by_path):
        """! @brief {rel_path: {intro, middle, outro, has}} in `space`: the stored segment
        vectors, each missing one standing in with the track's overall vector."""
        got = {}
        for i in range(0, len(paths), 500):
            chunk = paths[i:i + 500]
            q = ",".join("?" * len(chunk))
            for r in db().execute(f"SELECT rel_path, intro, middle, outro FROM music_segments "
                                  f"WHERE sig=? AND rel_path IN ({q})", [space] + chunk):
                got[r["rel_path"]] = r
        out = {}
        for p in paths:
            base = embs_by_path[p]
            r = got.get(p)
            vec = {}
            for name in ml.SEGMENT_NAMES:
                v = ml.unpack_emb(r[name]) if r is not None and r[name] is not None else None
                vec[name] = v if v is not None and v.size == base.size else base
            vec["has"] = r is not None and all(vec[n_] is not base for n_ in ("intro", "outro"))
            out[p] = vec
        return out

    def radio_round(seed=None, season=None):
        """! @brief Build the next round: the normal radio (a seasonal song only in its
        season), or `season`'s own radio (only its songs). Returns (songs, info, error)."""
        _, space, embed_text = _try_audio_handle()
        if not space:
            return [], {}, tr("msg.no_model")
        paths, embs = load_embeddings()
        if len(paths) < 2:
            return [], {}, f"Fewer than 2 tracks embedded in '{space}' - press Embed first."
        w, wp = where(["emb_sig=?"], [space])
        rows = {r["rel_path"]: r for r in db().execute(
            f"SELECT rel_path, title, artist, albumartist, album, genre, comment, duration "
            f"FROM music{w}", wp)}
        embs_by_path = dict(zip(paths, embs))
        dur = {p: float(rows[p]["duration"] or 240.0) for p in paths if p in rows}
        rng = random.Random(seed)
        stars = _stars()
        min_stars = int(host.config.get("music_radio_min_stars") or 0)
        tagged = _seasonal(list(rows.values()), embs_by_path, embed_text)
        if season:
            if not any(x["id"] == season for x in _seasons()):
                return [], {}, tr("msg.no_season")
            skip = {p for p in paths if season not in tagged.get(p, ())}
        else:
            on = {x["id"] for x in _seasons() if seas.active(x)}
            skip = {p for p, ids in tagged.items() if not seas.in_normal_radio(ids, on)}
        keep, twice = [], []
        for p in paths:
            if p in skip:
                continue
            st = stars.get(p)
            if st is None:
                keep.append(p); continue
            if st < min_stars:
                continue
            if rng.random() < _KEEP.get(int(st), 1.0):
                keep.append(p)
                if rng.random() < _TWICE.get(int(st), 0.0):
                    twice.append(p)
        if len(keep) < 2:
            return [], {}, tr("msg.nothing_left")
        gap = float(host.config.get("music_radio_min_gap_hours") or 0) * 3600.0
        now = time.time()
        recent = {r["rel_path"]: r["t"] for r in db().execute(
            "SELECT rel_path, MAX(played_at) t FROM music_plays WHERE played_at>? GROUP BY rel_path",
            (now - gap,))} if gap > 0 else {}
        # one version of each song per round: the versions of a song (live, remaster,
        # best-of, a stray copy) sit next to each other in embedding space, so the
        # walk would otherwise play them back to back. A version not played lately
        # is picked first; the others get their turn in later rounds.
        def skey(p):
            r = rows.get(p)
            k = _row_key(r) if r is not None else ""
            return k or ("path:" + p)
        groups = {}
        for p in keep:
            groups.setdefault(skey(p), []).append(p)
        chosen = set()
        for grp in groups.values():
            fresh = [p for p in grp if p not in recent] or grp
            chosen.add(fresh[rng.randrange(len(fresh))] if len(fresh) > 1 else fresh[0])
        n_rated = len(keep)
        versions_skipped = n_rated - len(chosen)
        keep = [p for p in keep if p in chosen]
        twice = [p for p in twice if p in chosen]
        # a song counts as recently played whichever version played
        recent_song = {}
        for p, t in recent.items():
            k = skey(p)
            recent_song[k] = max(t, recent_song.get(k, 0.0))
        if len(keep) < 2:
            return [], {}, tr("msg.nothing_left")
        last = _radio_get("last_vec")
        segs = _segments(keep, space, embs_by_path)
        order = ml.route_transitions(keep, [segs[p]["middle"] for p in keep],
                                     [segs[p]["intro"] for p in keep], [segs[p]["outro"] for p in keep],
                                     start_vec=np.asarray(last, np.float32) if last else None,
                                     zscore=_zscore(space), seed=rng.randrange(1 << 30))
        n_joined = sum(1 for p in keep if segs[p]["has"])
        # recently played songs: not before `gap` of playback has gone by
        if recent_song:
            cum, moved = 0.0, []
            for p in list(order):
                t = recent_song.get(skey(p))
                if t is not None and cum < gap - (now - t):
                    moved.append(p); order.remove(p)
                else:
                    cum += dur.get(p, 240.0)
            for p in moved:
                need = gap - (now - recent_song[skey(p)])
                if _place_after_gap(order, dur, p, need, -1, embs_by_path) is None:
                    order.append(p)
        # loved tracks a second time, a gap of playback later
        repeats = 0
        for p in twice:
            try:
                i = order.index(p)
            except ValueError:
                continue
            if _place_after_gap(order, dur, p, gap, i, embs_by_path) is not None:
                repeats += 1
        n_round = int(_radio_get("round", 0)) + 1
        _radio_set("round", n_round)
        # the next round starts with the track whose opening best follows this ending
        _radio_set("last_vec", [float(x) for x in segs[order[-1]]["outro"]]
                   if order[-1] in segs else [float(x) for x in embs_by_path[order[-1]]])
        _radio_set("current", order)
        _radio_set("position", None)          # a new round starts at its first track
        total = sum(dur.get(p, 240.0) for p in order)
        info = {"round": n_round, "tracks": len(order), "hours": round(total / 3600.0, 1),
                "season": next((x["name"] for x in _seasons() if x["id"] == season), "") if season else "",
                "seasonal_skipped": 0 if season else len(skip & set(paths)),
                "rating_skipped": len(paths) - len(skip & set(paths)) - n_rated,
                "repeats": repeats, "versions_skipped": versions_skipped, "space": space,
                # tracks routed by their own intro / outro (the rest by their overall sound
                # until the background embedding reaches them)
                "joined": n_joined}
        return songs_for_ordered(order), info, None

    def songs_for_ordered(order):
        """! @brief Like songs_for but keeps duplicates (a repeated track is a second
        entry in the queue)."""
        by = {s_["rel_path"]: s_ for s_ in songs_for(list(dict.fromkeys(order)))}
        return [dict(by[p]) for p in order if p in by]

    def radio_seasons():
        """! @brief The seasons for the radio picker: {id, name, start, end, on (today), songs}
        (songs counted by their words only: no model is loaded for this)."""
        w, wp = where()
        rows = _with_tags(db().execute(
            f"SELECT rel_path, title, album, genre, comment FROM music{w}", wp))
        tagged = seas.classify(rows, _seasons())
        out = []
        for x in _seasons():
            out.append({**x, "on": seas.active(x), "songs": sum(1 for ids in tagged.values() if x["id"] in ids)})
        return jsonify({"success": True, "seasons": out})

    def radio_autosave(songs, info):
        """! @brief Save a new radio round as one of the listener's playlists ("Radio
        <date time>", with its season), keeping the newest music_radio_keep_playlists saved
        rounds (one the listener edited or renamed is theirs and stays).
        @return {"id", "name"} of the playlist, or None (off, or an empty round)."""
        keep = int(host.config.get("music_radio_keep_playlists") or 0)
        paths = [s_["rel_path"] for s_ in songs or []][:_PL_MAX_ITEMS]
        if keep <= 0 or not paths:
            return None
        owner, now = _owner(), time.time()
        name = tr("radio.playlist_name", when=time.strftime("%Y-%m-%d %H:%M", time.localtime(now)))
        if info.get("season"):
            name = tr("radio.playlist_name_season", name=name, season=info["season"])
        conn = db()
        pid = conn.execute("INSERT INTO music_playlists(owner, name, created, updated_at, source) "
                           "VALUES(?,?,?,?,'radio')", (owner, name, now, now)).lastrowid
        conn.executemany("INSERT INTO music_playlist_items(playlist_id, pos, rel_path) VALUES(?,?,?)",
                         [(pid, i, p) for i, p in enumerate(paths)])
        old = [r["id"] for r in conn.execute(
            "SELECT id FROM music_playlists WHERE owner=? AND source='radio' "
            "ORDER BY created DESC, id DESC LIMIT -1 OFFSET ?", (owner, keep))]
        for oid in old:
            conn.execute("DELETE FROM music_playlist_items WHERE playlist_id=?", (oid,))
            conn.execute("DELETE FROM music_playlists WHERE id=?", (oid,))
        conn.commit()
        return {"id": pid, "name": name}

    def radio_next():
        """! @brief POST {season?, seed?}: the next radio round, saved as one of the
        listener's playlists (see radio_autosave) -> {songs, info: {..., playlist}}."""
        d = request.json or {}
        songs, info, err = radio_round(seed=d.get("seed"), season=(d.get("season") or None))
        if err:
            return jsonify({"success": False, "error": err})
        try:
            info["playlist"] = radio_autosave(songs, info)
        except Exception as e:                 # the round plays whether or not it was saved
            log.error(f"music radio: saving the round as a playlist: {e}")
        return jsonify({"success": True, "songs": songs, "info": info})

    def radio_played():
        rp = (request.json or {}).get("rel_path", "")
        if not rp:
            return jsonify({"success": False, "error": "rel_path required"})
        if not host.check_path(rp):
            return jsonify({"success": False, "error": "not found"}), 404
        db().execute("INSERT INTO music_plays(rel_path, played_at) VALUES(?,?)", (rp, time.time()))
        db().execute("DELETE FROM music_plays WHERE played_at<?", (time.time() - 30 * 86400,))
        db().commit()
        return jsonify({"success": True})

    def radio_position():
        """! @brief POST {rel_path, position_ms}: where the listener is in the current
        round, so a resume (any device) continues there instead of restarting it."""
        d = request.json or {}
        rp = d.get("rel_path", "")
        if not rp:
            return jsonify({"success": False, "error": "rel_path required"})
        if not host.check_path(rp):
            return jsonify({"success": False, "error": "not found"}), 404
        cur = _radio_get("current", []) or []
        if rp not in cur:
            return jsonify({"success": False, "error": "not in the current round"})
        try:
            ms = max(0, int(d.get("position_ms") or 0))
        except (TypeError, ValueError):
            ms = 0
        try:
            i = int(d.get("index"))            # the queue index, for a track in the round twice
        except (TypeError, ValueError):
            i = -1
        if not (0 <= i < len(cur) and cur[i] == rp):
            i = cur.index(rp)
        _radio_set("position", {"rel_path": rp, "index": i, "ms": ms, "at": time.time()})
        return jsonify({"success": True})

    def radio_status():
        cur = _radio_get("current", []) or []
        songs = songs_for_ordered(cur) if cur else []
        pos = _radio_get("position") or None
        resume = {"index": 0, "ms": 0}
        if pos and pos.get("rel_path") in cur:
            # the stored index is into the round; songs drops tracks gone since
            have = {s_["rel_path"] for s_ in songs}
            i = int(pos.get("index", 0))
            if not (0 <= i < len(cur) and cur[i] == pos["rel_path"]):
                i = cur.index(pos["rel_path"])
            resume = {"index": sum(1 for p_ in cur[:i] if p_ in have),
                      "ms": int(pos.get("ms") or 0), "rel_path": pos["rel_path"]}
        return jsonify({"success": True, "round": int(_radio_get("round", 0)),
                        "tracks": len(cur), "songs": songs,
                        # where to resume: index into songs and the offset in that track
                        "position": resume})

    def similar():
        d = request.json or {}
        hits, out, err = similar_tracks(d.get("rel_path", ""), min(200, int(d.get("top_k", 60))),
                                        distinct=d.get("distinct", True) not in (False, 0, "0", "false"))
        if err:
            return jsonify({"success": False, "error": err})
        return jsonify({"success": True, "songs": out})

    # -- playlists: per account, ordered, duplicates allowed ------------------
    def _pl_migrate(conn):
        """! @brief An older playlists table gets its `source` column ("radio": a radio round
        saved on its own, pruned to the newest few; "": the listener's own)."""
        cols = {r[1] for r in conn.execute("PRAGMA table_info(music_playlists)")}
        if "source" not in cols:
            conn.execute("ALTER TABLE music_playlists ADD COLUMN source TEXT NOT NULL DEFAULT ''")
            conn.commit()

    host.add_table("""
        CREATE TABLE IF NOT EXISTS music_playlists (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            owner      TEXT NOT NULL DEFAULT '',
            name       TEXT NOT NULL,
            created    REAL,
            updated_at REAL,
            source     TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_music_playlists_owner ON music_playlists(owner);
        CREATE TABLE IF NOT EXISTS music_playlist_items (
            playlist_id INTEGER NOT NULL,
            pos         INTEGER NOT NULL,
            rel_path    TEXT NOT NULL,
            PRIMARY KEY (playlist_id, pos)
        );
        CREATE INDEX IF NOT EXISTS idx_music_playlist_items_path ON music_playlist_items(rel_path);
    """, kind="state", check=_pl_migrate)  # user-made lists and saved radio rounds, nowhere else
    _PL_MAX_ITEMS = 20000

    def _owner():
        """! @brief Whose playlists: the signed-in username, '' with sign-in off."""
        u = (getattr(g, "user", None) or {}) if has_request_context() else {}
        return "" if u.get("source") == "disabled" else (u.get("username") or "")

    def _pl_row(pid):
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return None
        return db().execute("SELECT * FROM music_playlists WHERE id=? AND owner=?", (pid, _owner())).fetchone()

    def _pl_paths(pid):
        return [r["rel_path"] for r in db().execute(
            "SELECT rel_path FROM music_playlist_items WHERE playlist_id=? ORDER BY pos", (pid,))]

    def playlists():
        rows = db().execute("SELECT * FROM music_playlists WHERE owner=? ORDER BY name COLLATE NOCASE, id",
                            (_owner(),)).fetchall()
        out = []
        for r in rows:
            # count / seconds over what /api/music/playlist would list for this account
            songs_ = songs_for_ordered(_pl_paths(r["id"]))
            out.append({"id": r["id"], "name": r["name"], "count": len(songs_),
                        "seconds": round(sum(s_["duration"] or 0 for s_ in songs_), 1),
                        "updated_at": r["updated_at"], "radio": r["source"] == "radio"})
        return jsonify({"success": True, "playlists": out})

    def playlist():
        r = _pl_row(request.args.get("id"))
        if r is None:
            return jsonify({"success": False, "error": tr("msg.no_playlist")}), 404
        return jsonify({"success": True, "playlist": {"id": r["id"], "name": r["name"], "updated_at": r["updated_at"]},
                        "songs": songs_for_ordered(_pl_paths(r["id"]))})

    def playlist_save():
        d = request.get_json(silent=True) or {}
        name = str(d.get("name") or "").strip()[:200]
        items = d.get("items")
        if not name:
            return jsonify({"success": False, "error": tr("msg.name_required")}), 400
        if items is not None and not isinstance(items, list):
            return jsonify({"success": False, "error": tr("msg.items_list")}), 400
        if items is not None and len(items) > _PL_MAX_ITEMS:
            return jsonify({"success": False, "error": tr("msg.too_many_items", n=_PL_MAX_ITEMS)}), 400
        now = time.time()
        conn = db()
        if d.get("id") not in (None, ""):
            r = _pl_row(d.get("id"))
            if r is None:
                return jsonify({"success": False, "error": tr("msg.no_playlist")}), 404
            pid = r["id"]
            # an edited radio round is the listener's own from now on: never pruned
            conn.execute("UPDATE music_playlists SET name=?, updated_at=?, source='' WHERE id=?", (name, now, pid))
        else:
            pid = conn.execute("INSERT INTO music_playlists(owner, name, created, updated_at) VALUES(?,?,?,?)",
                               (_owner(), name, now, now)).lastrowid
        if items is not None:
            # a path this account can't see is dropped, not stored
            paths = [p for p in (str(x or "").strip() for x in items) if p and host.check_path(p)]
            conn.execute("DELETE FROM music_playlist_items WHERE playlist_id=?", (pid,))
            conn.executemany("INSERT INTO music_playlist_items(playlist_id, pos, rel_path) VALUES(?,?,?)",
                             [(pid, i, p) for i, p in enumerate(paths)])
        conn.commit()
        return jsonify({"success": True, "id": pid})

    def playlist_delete():
        r = _pl_row((request.get_json(silent=True) or {}).get("id"))
        if r is None:
            return jsonify({"success": False, "error": tr("msg.no_playlist")}), 404
        db().execute("DELETE FROM music_playlist_items WHERE playlist_id=?", (r["id"],))
        db().execute("DELETE FROM music_playlists WHERE id=?", (r["id"],))
        db().commit()
        return jsonify({"success": True})

    def _pl_renamed(old_rel, new_rel):
        try:
            db().execute("UPDATE music_playlist_items SET rel_path=? WHERE rel_path=?", (new_rel, old_rel))
            db().commit()
        except Exception as e:
            log.error(f"music playlists: rename {old_rel}: {e}")
    host.on("file.renamed", _pl_renamed)

    def _pl_deleted(rel_path):
        try:
            db().execute("DELETE FROM music_playlist_items WHERE rel_path=?", (rel_path,))
            db().commit()
        except Exception as e:
            log.error(f"music playlists: delete {rel_path}: {e}")
    host.on("file.deleted", _pl_deleted)

    R, W = "read", "write"
    for rule, fn, methods, level in (
        # playlists are the account's own lists, like radio plays: read on tab.music
        # (write on it means editing the library's tags)
        ("/api/music/playlists", playlists, ["GET"], R), ("/api/music/playlist", playlist, ["GET"], R),
        ("/api/music/playlists/save", playlist_save, ["POST"], R),
        ("/api/music/playlists/delete", playlist_delete, ["POST"], R),
        ("/api/music/status", status, ["GET"], R), ("/api/music/reindex", reindex, ["POST"], W),
        ("/api/music/embed", embed, ["POST"], W), ("/api/music/cluster", cluster, ["POST"], W),
        ("/api/music/clusterlist", clusterlist, ["GET"], R), ("/api/music/artists", artists, ["GET"], R),
        ("/api/music/albums", albums, ["GET"], R), ("/api/music/songs", songs, ["GET"], R),
        ("/api/music/genres", genres, ["GET"], R), ("/api/music/track", track, ["GET"], R),
        ("/api/music/cover/<path:filename>", cover, ["GET"], R),
        ("/api/music/art/<path:filename>", art, ["GET"], R),
        ("/api/music/meta", meta, ["POST"], W), ("/api/music/stream/<path:filename>", stream, ["GET"], R),
        ("/api/music/shuffle", shuffle, ["POST"], R), ("/api/music/similar", similar, ["POST"], R),
        ("/api/music/radio/next", radio_next, ["POST"], R), ("/api/music/radio/played", radio_played, ["POST"], R),
        ("/api/music/radio/status", radio_status, ["GET"], R),
        ("/api/music/radio/position", radio_position, ["POST"], R),
        ("/api/music/radio/seasons", radio_seasons, ["GET"], R),
    ):
        host.add_route(rule, fn, methods=methods, feature="tab.music", level=level)

    host.provide_service("music", {"index_all": index_all, "upsert": upsert, "state": state,
                                   "write_meta": lambda rp, d: host.update_file(
                                       rp, set={k: d[k] for k in _META_KEYS if k in d}
                                   ).get("success", False),
                                   "similar_tracks": similar_tracks, "semantic_songs": semantic_songs,
                                   "radio_round": radio_round,
                                   # song pictures (the encoding module's Regenerate thumbnails)
                                   "song_thumbs": song_thumbs, "rebuild_thumb": rebuild_thumb})

    ## @brief The editor's Similar button routes audio here (embedding module hosts
    # it). The embedding module may load after us, so register lazily.
    def _hook_similar(tries=0):
        svc = host.get_service("embedding")
        if svc and svc.get("register_similar_finder"):
            def finder(rel_path, top_k):
                hits, out, err = similar_tracks(rel_path, top_k)
                return hits, out, err
            svc["register_similar_finder"]("audio", finder)
        elif tries < 20:
            host.thread_manager.later("music_similar_hook", 1.0, _hook_similar, tries + 1)
    _hook_similar()
    log.info("music module: audio kind, tables, /api/music/*, Music tab registered")