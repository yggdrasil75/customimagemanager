"""! @file
@brief music_lib.py - the music module's library.
==========================================
Tables, tag read/write (mutagen), offline audio embeddings (librosa),
k-means clustering and shuffle-by. The routes, indexer and UI wiring are in
module.py; nothing here touches the app.
"""
from __future__ import annotations
import os
import re
import struct
import unicodedata
import base64
import shutil
import tempfile
import numpy as np
from optional_deps import optional_import

MutagenFile, HAVE_MUTAGEN = optional_import("mutagen", attr="File")
# cover art frames (used only on a file mutagen opened)
Picture, _ = optional_import("mutagen.flac", attr="Picture", quiet=True)
MP4Cover, _ = optional_import("mutagen.mp4", attr="MP4Cover", quiet=True)
MP4FreeForm, _ = optional_import("mutagen.mp4", attr="MP4FreeForm", quiet=True)
APIC, _ = optional_import("mutagen.id3", attr="APIC", quiet=True)
ID3, _ = optional_import("mutagen.id3", attr="ID3", quiet=True)
COMM, _ = optional_import("mutagen.id3", attr="COMM", quiet=True)
EasyID3, _ = optional_import("mutagen.easyid3", attr="EasyID3", quiet=True)
EasyMP4Tags, _ = optional_import("mutagen.easymp4", attr="EasyMP4Tags", quiet=True)
AAC, _ = optional_import("mutagen.aac", attr="AAC", quiet=True)
ID3Frames, _ = optional_import("mutagen.id3", attr="Frames", quiet=True)
TXXX, _ = optional_import("mutagen.id3", attr="TXXX", quiet=True)
librosa, HAVE_LIBROSA = optional_import("librosa")
KMeans, HAVE_SKLEARN = optional_import("sklearn.cluster", attr="KMeans", quiet=True)

# Containers we understand. Kept lowercase, with dot.
MUSIC_EXTS = {".mp3", ".flac", ".m4a", ".m4p", ".mp4", ".aac",
              ".ogg", ".oga", ".opus", ".wav", ".wma", ".aiff", ".aif"}

EMB_DIM = 62          # MFCC(20*2) + chroma(12) + contrast(7) + tempo(1) + zcr(1) + rms(1)
EMB_SIG = "librosa-v1"  # bump to invalidate every cached embedding


# -- schema --------------------------------------------------------------------
DDL = """
        CREATE TABLE IF NOT EXISTS music (
            rel_path     TEXT PRIMARY KEY,
            mtime        REAL,
            size         INTEGER,
            duration     REAL,           -- seconds
            bitrate      INTEGER,
            samplerate   INTEGER,
            channels     INTEGER,
            -- editable metadata --
            title        TEXT DEFAULT '',
            artist       TEXT DEFAULT '',
            album        TEXT DEFAULT '',
            albumartist  TEXT DEFAULT '',
            track        INTEGER,
            disc         INTEGER,
            year         TEXT DEFAULT '',
            genre        TEXT DEFAULT '',
            composer     TEXT DEFAULT '',
            comment      TEXT DEFAULT '',
            tags         TEXT DEFAULT '[]',   -- free-form user tags (JSON list)
            -- derived --
            emb          BLOB,
            emb_sig      TEXT,
            cluster      INTEGER DEFAULT -1,
            has_cover    INTEGER,        -- 1 / 0 once checked, NULL until indexed
            created      REAL
        );
        CREATE INDEX IF NOT EXISTS idx_music_artist  ON music(artist);
        CREATE INDEX IF NOT EXISTS idx_music_album   ON music(album);
        CREATE INDEX IF NOT EXISTS idx_music_cluster ON music(cluster);

        -- cached cluster labels (k chosen at run time)
        CREATE TABLE IF NOT EXISTS music_clusters (
            cluster   INTEGER PRIMARY KEY,
            label     TEXT DEFAULT '',
            size      INTEGER DEFAULT 0,
            created   REAL
        );
    """

# -- metadata (mutagen) ---------------------------------------------------------
def _first(d, *keys):
    for k in keys:
        v = d.get(k)
        if v:
            if isinstance(v, (list, tuple)):
                v = v[0]
            return str(v)
    return ""

def _split_num(s):
    """! @brief '3/12' -> 3 ; '7' -> 7 ; '' -> None"""
    if s is None:
        return None
    s = str(s).split('/')[0].strip()
    try:
        return int(s)
    except (ValueError, TypeError):
        return None

# -- ID3 comment / easy view ---------------------------------------------------------
# EasyID3 has no "comment" key, so an MP3's COMM frame (the comment every player
# shows) was never read or written. The key below maps it: the plain comment is the
# COMM frame with an empty description; iTunes' own COMM frames (iTunNORM, iTunSMPB:
# a description set) are left alone.
def _comm_plain(id3):
    return [f for f in id3.getall("COMM") if not f.desc]

def _comm_get(id3, key):
    return [t for f in _comm_plain(id3) for t in f.text]

def _comm_set(id3, key, value):
    for f in _comm_plain(id3):
        id3.delall(f.HashKey)
    vals = [str(v) for v in (value if isinstance(value, (list, tuple)) else [value]) if str(v)]
    if vals:
        id3.add(COMM(encoding=3, lang="eng", desc="", text=vals))

def _comm_delete(id3, key):
    for f in _comm_plain(id3):
        id3.delall(f.HashKey)

if EasyID3 is not None and "comment" not in EasyID3.valid_keys:
    EasyID3.RegisterKey("comment", _comm_get, _comm_set, _comm_delete)

# -- keywords (the app's tags) -------------------------------------------------------
# Fields as ExifTool's tag tables name them (exiftool.org/TagNames):
#   ID3v2 (MP3, WAV, AIFF, raw AAC)   'TKWD' PodcastKeywords - the only keywords frame
#                                     in the ID3v2.3 / v2.4 tables (APE / Lyrics3 /
#                                     MPEG have none)
#   MP4 / M4A                         'keyw' Keyword (QuickTime ItemList)
#   Vorbis (FLAC, Ogg, Opus), ASF     no keywords field in their tables: KEYWORDS, which
#                                     ExifTool extracts like any Vorbis comment / ASF
#                                     attribute
# TKWD and keyw hold one text value: a comma-separated list, as iTunes writes them.
# Vorbis and ASF take one value per keyword. Reading splits on "," and ";" either way.
KEYWORDS_FIELD = "KEYWORDS"
if EasyID3 is not None and "keywords" not in EasyID3.valid_keys:
    EasyID3.RegisterTextKey("keywords", "TKWD")
if EasyMP4Tags is not None and "keywords" not in EasyMP4Tags.Get:
    EasyMP4Tags.RegisterTextKey("keywords", "keyw")


def _single_value_keywords(tags):
    """! @brief True for containers whose keywords field is one text value (TKWD, keyw)."""
    return (EasyID3 is not None and isinstance(tags, EasyID3)) or \
        (EasyMP4Tags is not None and isinstance(tags, EasyMP4Tags))


def _split_keywords(values):
    out, seen = [], set()
    for v in values if isinstance(values, (list, tuple)) else [values]:
        for k in re.split(r"[,;\0]", str(v)):
            k = k.strip()
            if k and k.lower() not in seen:
                seen.add(k.lower())
                out.append(k)
    return out


def _open_tags(abs_path, create=False):
    """! @brief (file, easy tag view, save fn) for any container, or (None, None, None).
    A raw ADTS .aac has no tag block of its own: it gets an ID3v2 header (as HLS and
    most players expect), read and written here directly - mutagen's format guess
    would take the tagged file for an MP3."""
    if os.path.splitext(abs_path)[1].lower() == ".aac" and AAC is not None and ID3 is not None:
        mf = AAC(abs_path)
        try:
            id3 = ID3(abs_path)
        except Exception:
            id3 = ID3()
        view = EasyID3()
        view._EasyID3__id3 = id3
        return mf, view, lambda: id3.save(abs_path)
    mf = MutagenFile(abs_path, easy=True)
    if mf is None:
        return None, None, None
    if mf.tags is None and create:
        mf.add_tags()
    return mf, _easy_tags(mf), mf.save


def _easy_tags(mf):
    """! @brief The file's tags behind the easy-key interface. WAV / AIFF (and other
    containers holding an ID3 chunk) come back from mutagen as a raw ID3 even with
    easy=True, so "title" etc. neither read nor write; they get an EasyID3 view over
    that same ID3 object (mf.save() writes it)."""
    tags = mf.tags
    if ID3 is not None and EasyID3 is not None and isinstance(tags, ID3) \
            and not isinstance(tags, EasyID3):
        view = EasyID3()
        view._EasyID3__id3 = tags
        return view
    return tags


def _drop(tags, key):
    """! @brief Remove `key` when present. Vorbis / ASF tag dicts' pop() takes no
    default and raises on a missing key, which used to abort the whole write."""
    try:
        if key in tags:
            del tags[key]
    except KeyError:
        pass


# -- raw tags: the "audio" metadata container -------------------------------------
# Keys are the format's own: ID3 frame keys ("TIT2", "TXXX:mood"), Vorbis comment
# names (FLAC / Ogg / Opus, case-insensitive), MP4 atoms ("\xa9nam",
# "----:com.apple.iTunes:mood"). Values are text or lists of text; binary frames
# (pictures) read as bytes and are not written here.
def _raw_open(abs_path):
    """! @brief (tags, save fn) of a file's own tag block (not the easy view), creating
    an empty block when it has none; (None, None) for a file mutagen can't open."""
    if os.path.splitext(abs_path)[1].lower() == ".aac" and ID3 is not None:
        try:
            id3 = ID3(abs_path)
        except Exception:
            id3 = ID3()
        return id3, lambda: id3.save(abs_path)
    mf = MutagenFile(abs_path)
    if mf is None:
        return None, None
    if mf.tags is None:
        mf.add_tags()
    return mf.tags, mf.save


def _raw_value(v):
    """! @brief A tag value as text / a list of text (an MP4 freeform atom's bytes
    decoded; other bytes, a picture, kept as bytes)."""
    text = getattr(v, "text", None)
    if text is not None:  # an ID3 text frame
        v = list(text)
    if not isinstance(v, (list, tuple)):
        return v
    out = []
    for x in v:
        if MP4FreeForm is not None and isinstance(x, MP4FreeForm):
            out.append(bytes(x).decode("utf-8", "replace"))
        elif isinstance(x, (bytes, bytearray)):
            out.append(bytes(x))
        else:
            out.append(str(x))
    return out[0] if len(out) == 1 else out


def read_raw_tags(abs_path, keys=None):
    """! @brief {key: value} of a file's own tags; only `keys` when given."""
    if not HAVE_MUTAGEN:
        return {}
    tags, _save = _raw_open(abs_path)
    if tags is None:
        return {}
    have = {str(k): k for k in tags.keys()}
    lower = {k.lower(): k for k in have}
    out = {}
    for k in (keys if keys is not None else list(have)):
        real = have.get(k) or lower.get(str(k).lower())
        if real is not None:
            out[k] = _raw_value(tags[have[real]])
    return out


def _raw_set(tags, key, value):
    """! @brief Put one value in a tag block, in the shape its format wants."""
    vals = [str(x) for x in (value if isinstance(value, (list, tuple)) else [value])]
    if ID3 is not None and isinstance(tags, ID3):
        if key.startswith("TXXX:"):
            tags.delall(key)
            tags.add(TXXX(encoding=3, desc=key[5:], text=vals))
            return
        frame = (ID3Frames or {}).get(key)
        if frame is None or not key.startswith("T"):
            raise ValueError(f"only text frames (T***, TXXX:<desc>) can be written, not {key!r}")
        tags.delall(key)
        tags.add(frame(encoding=3, text=vals))
        return
    if key.startswith("----:") and MP4FreeForm is not None:
        tags[key] = [MP4FreeForm(v.encode("utf-8")) for v in vals]
        return
    tags[key] = vals


def write_raw_tags(abs_path, patch):
    """! @brief Set / delete (None) raw tags, on a copy that is read back before it
    replaces the file. @return {"success", "written", "deleted", "skipped", "error"?}."""
    result = {"success": False, "written": [], "deleted": [], "skipped": []}
    if not HAVE_MUTAGEN:
        result["error"] = "mutagen not installed"
        return result
    folder = os.path.dirname(os.path.abspath(abs_path))
    fd, tmp = tempfile.mkstemp(suffix=os.path.splitext(abs_path)[1], dir=folder)
    os.close(fd)
    try:
        shutil.copy2(abs_path, tmp)
        tags, save = _raw_open(tmp)
        if tags is None:
            result["error"] = "not a tagged audio file"
            return result
        sets, dels = {}, []
        for key, value in (patch or {}).items():
            try:
                if value is None:
                    if key in tags:
                        del tags[key]
                        dels.append(key)
                else:
                    _raw_set(tags, key, value)
                    sets[key] = value
            except (ValueError, KeyError, TypeError) as e:
                result["skipped"].append({"key": key, "reason": str(e)})
        if not sets and not dels:
            result["success"] = True
            return result
        save()
        back = read_raw_tags(tmp, list(sets) + dels)
        norm = lambda v: [str(x) for x in (v if isinstance(v, list) else [v])]
        if any(norm(back.get(k)) != norm(v) for k, v in sets.items()) or any(k in back for k in dels):
            result["error"] = "verification failed: the tags did not read back"
            return result
        os.replace(tmp, abs_path)
        tmp = None
        result.update(success=True, written=sorted(sets), deleted=sorted(dels))
        return result
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
        return result
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def read_audio_metadata(abs_path: str) -> dict:
    """! @brief Normalise tags from any container into one flat dict. Never raises."""
    out = {
        "title": "", "artist": "", "album": "", "albumartist": "",
        "track": None, "disc": None, "year": "", "genre": "",
        "composer": "", "comment": "", "keywords": [],
        "duration": 0.0, "bitrate": 0, "samplerate": 0, "channels": 0,
    }
    try:
        mf, tags, _save = _open_tags(abs_path)
    except Exception:
        mf, tags = None, None
    if mf is None:
        return out

    info = getattr(mf, "info", None)
    if info is not None:
        out["duration"]   = float(getattr(info, "length", 0) or 0)
        out["bitrate"]    = int(getattr(info, "bitrate", 0) or 0)
        out["samplerate"] = int(getattr(info, "sample_rate", 0) or 0)
        out["channels"]   = int(getattr(info, "channels", 0) or 0)

    try:
        t = dict(tags or {})
    except Exception:
        t = {}
    out["title"]       = _first(t, "title")
    out["artist"]      = _first(t, "artist")
    out["album"]       = _first(t, "album")
    out["albumartist"] = _first(t, "albumartist", "album artist")
    out["genre"]       = _first(t, "genre")
    out["composer"]    = _first(t, "composer")
    out["comment"]     = _first(t, "comment")
    out["keywords"]    = _split_keywords([str(v) for v in t.get("keywords") or []])
    out["year"]        = _first(t, "date", "year", "originaldate")[:10]
    out["track"]       = _split_num(_first(t, "tracknumber", "track"))
    out["disc"]        = _split_num(_first(t, "discnumber", "disc"))
    return out

# mapping from our flat keys to EasyID3/easy-mp4/vorbis key names mutagen accepts
_EASY_KEYS = {
    "title": "title", "artist": "artist", "album": "album",
    "albumartist": "albumartist", "genre": "genre",
    "composer": "composer", "year": "date",
}

def write_audio_metadata(abs_path: str, meta: dict) -> bool:
    """! @brief Write editable fields back into the file. Returns True on success."""
    try:
        mf, tags, save = _open_tags(abs_path, create=True)
        if mf is None:
            return False
        for flat, ezk in _EASY_KEYS.items():
            if flat in meta and meta[flat] is not None:
                val = str(meta[flat])
                if val == "":
                    _drop(tags, ezk)
                else:
                    tags[ezk] = val
        if meta.get("track") not in (None, ""):
            tags["tracknumber"] = str(meta["track"])
        if meta.get("disc") not in (None, ""):
            tags["discnumber"] = str(meta["disc"])
        if meta.get("comment") is not None:
            val = str(meta["comment"])
            if val == "":
                _drop(tags, "comment")
            else:
                tags["comment"] = val
        if meta.get("keywords") is not None:
            kws = _split_keywords(meta["keywords"])
            if kws:
                tags["keywords"] = [", ".join(kws)] if _single_value_keywords(tags) else kws
            else:
                _drop(tags, "keywords")
        save()
        return True
    except Exception:
        return False

# -- cover art -------------------------------------------------------------------
# Folder images a ripper / tagger leaves beside the tracks, best first.
_FOLDER_COVERS = ("cover", "folder", "front", "album", "albumart", "albumartsmall")
_IMG_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".jxl", ".avif")
# description formats whose text is read straight into the API reply
_TEXT_EXTS = (".txt", ".md", ".nfo")


def _sniff_mime(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:3] == b"GIF":
        return "image/gif"
    return "application/octet-stream"


def _embedded_cover(abs_path: str):
    """! @brief (bytes, mime) of the art embedded in the file, or None. The front
    cover is preferred where the container says which picture is which."""
    try:
        mf = MutagenFile(abs_path)
    except Exception:
        return None
    if mf is None:
        return None
    pics = []
    for p in getattr(mf, "pictures", None) or []:            # FLAC
        pics.append((getattr(p, "type", 0), p.data))
    tags = getattr(mf, "tags", None)
    if tags is not None:
        try:
            keys = list(tags.keys())
        except Exception:
            keys = []
        for k in keys:
            ks = str(k)
            try:
                v = tags[k]
            except Exception:
                continue
            if ks.startswith("APIC"):                         # ID3
                pics.append((getattr(v, "type", 0), v.data))
            elif ks == "covr":                                # MP4
                for c in (v or []):
                    pics.append((3, bytes(c)))
            elif ks.lower() == "metadata_block_picture":      # Ogg / Opus
                try:
                    for b in (v if isinstance(v, list) else [v]):
                        p = Picture(base64.b64decode(b))
                        pics.append((p.type, p.data))
                except Exception:
                    pass
    pics = [(t, d) for t, d in pics if d]
    if not pics:
        return None
    pics.sort(key=lambda p: 0 if p[0] == 3 else 1)            # 3 = front cover
    data = bytes(pics[0][1])
    return data, _sniff_mime(data)


def folder_image(abs_dir: str, any_image: bool = False):
    """! @brief The image that stands for a folder: cover.jpg / folder.png / front.* ...
    first; with `any_image` (an album or artist folder in a music section, laid out
    like Plex) any image in it, by name. None when there is none."""
    try:
        entries = sorted(os.listdir(abs_dir))
    except OSError:
        return None
    names = {n.lower(): n for n in entries}
    for stem in _FOLDER_COVERS:
        for ext in _IMG_EXTS:
            n = names.get(stem + ext)
            if n:
                return os.path.join(abs_dir, n)
    if any_image:
        for n in entries:
            if not n.startswith(".") and os.path.splitext(n)[1].lower() in _IMG_EXTS:
                return os.path.join(abs_dir, n)
    return None


def folder_cover_path(abs_path: str, any_image: bool = False):
    """! @brief A cover image beside the track (cover.jpg, folder.png, ...), or None."""
    return folder_image(os.path.dirname(abs_path), any_image)


def folder_description(abs_dir: str, book_exts):
    """! @brief The description file of an album / artist folder: the first book-kind
    file in it by name (`book_exts`: lower-case extensions with the dot, the book
    media kind's), or None."""
    try:
        entries = sorted(os.listdir(abs_dir))
    except OSError:
        return None
    exts = set(book_exts or ())
    for n in entries:
        if not n.startswith(".") and os.path.splitext(n)[1].lower() in exts:
            return os.path.join(abs_dir, n)
    return None


def read_description(abs_path: str, limit: int = 4000) -> str | None:
    """! @brief The text of a plain-text description (.txt / .md / .nfo), up to `limit`
    characters; None for any other format (the file is still linked by path)."""
    if os.path.splitext(abs_path)[1].lower() not in _TEXT_EXTS:
        return None
    try:
        with open(abs_path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(limit).strip()
    except OSError:
        return None


def read_cover(abs_path: str, any_image: bool = False):
    """! @brief (bytes, mime) of a track's cover: the embedded art, else the folder's
    cover image (any image in the folder with `any_image`); None when it has
    neither. Never raises."""
    try:
        emb = _embedded_cover(abs_path) if HAVE_MUTAGEN else None
        if emb:
            return emb
        fp = folder_cover_path(abs_path, any_image)
        if fp:
            with open(fp, "rb") as f:
                data = f.read()
            return data, _sniff_mime(data)
    except Exception:
        pass
    return None


# -- generated cover art ------------------------------------------------------------
# A song with no art gets a waveform written into its own cover slot (as books get a
# drawn cover): the file stays the source, and other players show it too. The picture
# is named GEN_COVER_DESC (the MP4 cover atom has no name: GEN_COVER_ATOM beside it
# says so), so a redraw only ever replaces a cover this app made.
GEN_COVER_DESC = "cim-waveform"
GEN_COVER_ATOM = "----:com.customimagemanager:generated-cover"
## @brief Containers write_cover can put a picture into (others keep it in the cache).
COVER_EXTS = {".mp3", ".flac", ".m4a", ".m4p", ".ogg", ".oga", ".opus", ".aiff", ".aif", ".wav"}


def _picture(jpeg: bytes, desc: str):
    """! @brief A FLAC / Vorbis front-cover picture block holding `jpeg`."""
    p = Picture()
    p.type, p.mime, p.desc, p.data = 3, "image/jpeg", desc, jpeg
    return p


def write_cover(abs_path: str, jpeg: bytes, replace_generated: bool = False) -> bool:
    """! @brief Put `jpeg` into the file as its front cover, named GEN_COVER_DESC.
    Only into a file with no art at all, or (replace_generated) one whose art is a
    cover this app made, which is swapped; a song's own art is never touched.
    @return True when the file was written."""
    if not HAVE_MUTAGEN or not jpeg or os.path.splitext(abs_path)[1].lower() not in COVER_EXTS:
        return False
    try:
        mf = MutagenFile(abs_path)
        if mf is None:
            return False
        own = _embedded_cover(abs_path)
        if own and not (replace_generated and generated_cover(abs_path)):
            return False
        if mf.tags is None:
            mf.add_tags()
        tags = mf.tags
        if hasattr(mf, "add_picture"):                                  # FLAC
            if replace_generated:
                keep = [p for p in mf.pictures if p.desc != GEN_COVER_DESC]
                mf.clear_pictures()
                for p in keep:
                    mf.add_picture(p)
            mf.add_picture(_picture(jpeg, GEN_COVER_DESC))
        elif type(tags).__name__ == "MP4Tags":                          # MP4 / M4A
            tags["covr"] = [MP4Cover(jpeg, imageformat=MP4Cover.FORMAT_JPEG)]
            tags[GEN_COVER_ATOM] = [MP4FreeForm(GEN_COVER_DESC.encode())]
        elif hasattr(tags, "getall"):                                   # ID3: MP3 / AIFF / WAV
            if replace_generated:
                for k in [k for k in tags.keys() if k.startswith("APIC")]:
                    if getattr(tags[k], "desc", "") == GEN_COVER_DESC:
                        del tags[k]
            tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc=GEN_COVER_DESC, data=jpeg))
        else:                                                           # Ogg Vorbis / Opus
            key = "metadata_block_picture"
            old = list(tags.get(key, [])) if replace_generated else []
            kept = []
            for b in old:
                try:
                    if Picture(base64.b64decode(b)).desc != GEN_COVER_DESC:
                        kept.append(b)
                except Exception:
                    kept.append(b)
            tags[key] = kept + [base64.b64encode(_picture(jpeg, GEN_COVER_DESC).write()).decode("ascii")]
        mf.save()
        return True
    except Exception:
        return False


def generated_cover(abs_path: str) -> bool:
    """! @brief True when the file's cover art is one this app made (GEN_COVER_DESC)."""
    if not HAVE_MUTAGEN:
        return False
    try:
        mf = MutagenFile(abs_path)
        if mf is None:
            return False
        for p in getattr(mf, "pictures", None) or []:                   # FLAC
            if p.desc == GEN_COVER_DESC:
                return True
        tags = getattr(mf, "tags", None)
        if tags is None:
            return False
        if type(tags).__name__ == "MP4Tags":
            return GEN_COVER_ATOM in tags
        if hasattr(tags, "getall"):
            return any(getattr(p, "desc", "") == GEN_COVER_DESC for p in tags.getall("APIC"))
        for b in tags.get("metadata_block_picture", []) or []:
            try:
                if Picture(base64.b64decode(b)).desc == GEN_COVER_DESC:
                    return True
            except Exception:
                pass
    except Exception:
        pass
    return False

# -- song identity: one song across albums, versions and copies -------------------
# A song a band put on 15 albums (studio, live, remaster, best-of) is 15 rows with
# near-identical embeddings, so a walk through embedding space plays them back to
# back. song_key() names the song itself: artist + title with the version noise
# (remaster / live / edit / feat. / "Official Video" ...) taken off, so every
# version of it, and its music video, share one key.
_VERSION_RX = re.compile(
    r"\b(re-?master\w*|live|version|ver|edit|mix|remix|mono|stereo|demo|single|radio|acoustic|"
    r"extended|instrumental|feat|ft|featuring|bonus|deluxe|anniversary|take|session|unplugged|"
    r"explicit|clean|re-?recorded|re-?record|original|official|video|music\s+video|lyrics?|"
    r"audio|visuali[sz]er|hd|hq|4k|1080p|720p|mv|clip|\d{4})\b", re.I)
_BRACKET_RX = re.compile(r"[\(\[\{]([^\(\)\[\]\{\}]*)[\)\]\}]")
_YT_ID_RX = re.compile(r"^[A-Za-z0-9_-]{11}$")
_DASH_RX = re.compile(r"\s+[-–—]\s+")
_TRACKNO_RX = re.compile(r"^\s*\d{1,3}\s*(?:[-._)]\s*|\s+-\s+)(?=\S)")
_FEAT_RX = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+.*$", re.I)


def _fold(s: str) -> str:
    """! @brief Lower-case, accents off, '&' as 'and', punctuation as spaces."""
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = s.replace("&", " and ").replace("'", "").replace("’", "").replace("`", "")
    return " ".join(re.sub(r"[\W_]+", " ", s).split())


def clean_title(title: str) -> str:
    """! @brief A title with its version / release noise taken off (still readable):
    'Saturday in the Park (2002 Remaster)' -> 'Saturday in the Park';
    'Chicago - 25 or 6 to 4 (Official Video) [dQw4w9WgXcQ]' keeps '25 or 6 to 4'
    once the artist part is split off by the caller."""
    t = str(title or "").strip()

    def br(m):
        inner = m.group(1).strip()
        if not inner or _YT_ID_RX.match(inner) or _VERSION_RX.search(inner):
            return " "
        return " " + inner + " "
    prev = None
    while prev != t:                     # nested / repeated brackets
        prev, t = t, _BRACKET_RX.sub(br, t)
    parts = _DASH_RX.split(t)
    if len(parts) > 1:                   # "Title - 2002 Remaster", "Title - Live at ..."
        keep = [parts[0]]
        for p in parts[1:]:
            if _VERSION_RX.search(p):
                break
            keep.append(p)
        t = " - ".join(keep)
    t = _TRACKNO_RX.sub("", t)
    t = _FEAT_RX.sub("", t)
    return " ".join(t.split())


def clean_artist(artist: str) -> str:
    a = _FEAT_RX.sub("", str(artist or "").strip())
    a = _fold(a)
    return a[4:] if a.startswith("the ") else a


def song_key(title: str, artist: str = "", albumartist: str = "") -> str:
    """! @brief The song's identity across albums and versions: '<artist>\\x1f<title>',
    both folded; "" when the title folds to nothing (the caller then treats the
    track as its own song). The track artist wins over the album artist, so a
    track on a 'Various Artists' compilation still matches the band's albums."""
    t = _fold(clean_title(title))
    if not t:
        return ""
    return clean_artist(artist or albumartist) + "\x1f" + t


def spread_versions(order, key_of, window=1):
    """! @brief Reorder as little as possible so no two tracks of the same song sit
    within `window` places of each other: a clashing track swaps with the nearest
    later track that does not clash. `key_of(item)` gives the song key ("" = unique)."""
    out = list(order)
    n = len(out)
    for i in range(1, n):
        k = key_of(out[i])
        if not k or not any(key_of(out[j]) == k for j in range(max(0, i - window), i)):
            continue
        for j in range(i + 1, n):
            kj = key_of(out[j])
            if not kj or not any(key_of(out[m]) == kj for m in range(max(0, i - window), i)):
                out[i], out[j] = out[j], out[i]
                break
    return out


# -- embedding ------------------------------------------------------------------
def _pack_emb(vec: np.ndarray) -> bytes:
    v = np.asarray(vec, dtype=np.float32).ravel()
    return struct.pack("<I", v.size) + v.tobytes()

def unpack_emb(blob) -> np.ndarray | None:
    if not blob:
        return None
    try:
        n = struct.unpack("<I", blob[:4])[0]
        return np.frombuffer(blob[4:4 + n * 4], dtype=np.float32).copy()
    except Exception:
        return None

def compute_embedding(abs_path: str, max_seconds: float = 90.0) -> np.ndarray | None:
    """! @brief Deterministic offline audio fingerprint suitable for similarity/clustering.

    Loads up to `max_seconds` (mono, 22.05 kHz), takes summary statistics of
    timbral + harmonic + rhythmic features, and concatenates them into a single
    fixed-length vector. No network, no model weights.
    """
    if not HAVE_LIBROSA:
        return None
    try:
        y, sr = librosa.load(abs_path, sr=22050, mono=True, duration=max_seconds)
        if y is None or y.size < sr:          # < 1s of audio -> skip
            return None

        mfcc      = librosa.feature.mfcc(y=y, sr=sr, n_mfcc=20)
        chroma    = librosa.feature.chroma_stft(y=y, sr=sr)
        contrast  = librosa.feature.spectral_contrast(y=y, sr=sr)
        zcr       = librosa.feature.zero_crossing_rate(y)
        rms       = librosa.feature.rms(y=y)
        tempo, _  = librosa.beat.beat_track(y=y, sr=sr)

        parts = [
            mfcc.mean(axis=1), mfcc.std(axis=1),   # 40
            chroma.mean(axis=1),                   # 12
            contrast.mean(axis=1),                 # 7
            np.array([float(np.atleast_1d(tempo)[0]) / 250.0]),  # 1 (normalised)
            np.array([float(zcr.mean())]),         # 1
            np.array([float(rms.mean())]),         # 1
        ]
        vec = np.concatenate(parts).astype(np.float32)
        # guard against NaN/inf from silent or corrupt files
        vec = np.nan_to_num(vec, nan=0.0, posinf=0.0, neginf=0.0)
        return vec
    except Exception:
        return None

# -- segments: how a track starts, sounds, and ends -------------------------------
# The radio joins tracks end to start, so a track is described three ways: its first,
# middle and last SEGMENT_SECONDS of sound, after the silence at either end (a quiet
# lead-in, a fade to nothing, a hidden-track gap) is cut away.
SEGMENT_SECONDS = 20.0
SEGMENT_NAMES = ("intro", "middle", "outro")
_EDGE_SECONDS = 90.0       # how much of each end is searched for where the sound starts / stops
_EDGE_SR = 11025
_SILENCE_DB = 50.0         # quieter than the loudest part by this much counts as silence


def audio_bounds(abs_path: str, top_db: float = _SILENCE_DB):
    """! @brief (start_s, end_s, total_s): where the sound starts and stops, the silence at
    either end left out. Only the first and last _EDGE_SECONDS are decoded.
    None when the file can't be read or holds no sound."""
    if not HAVE_LIBROSA:
        return None
    try:
        total = float(librosa.get_duration(path=abs_path))
    except Exception:
        return None
    if total <= 0:
        return None
    try:
        head, sr = librosa.load(abs_path, sr=_EDGE_SR, mono=True, duration=min(total, _EDGE_SECONDS))
        tail_off = max(0.0, total - _EDGE_SECONDS)
        tail, _ = librosa.load(abs_path, sr=_EDGE_SR, mono=True, offset=tail_off)
    except Exception:
        return None
    if head.size == 0 or tail.size == 0:
        return None
    hop = 512
    rh = librosa.feature.rms(y=head, frame_length=2048, hop_length=hop)[0]
    rt = librosa.feature.rms(y=tail, frame_length=2048, hop_length=hop)[0]
    # one loudness reference for both ends: the loudest frame of either
    ref = max(float(rh.max(initial=0.0)), float(rt.max(initial=0.0)))
    if ref <= 1e-6:
        return None                                      # all silence
    floor = ref * (10.0 ** (-top_db / 20.0))
    loud_h = np.flatnonzero(rh > floor)
    loud_t = np.flatnonzero(rt > floor)
    if loud_h.size == 0 and loud_t.size == 0:
        return None
    # the first loud frame of the head (else of the tail), the last loud one of the tail
    # (else of the head); rms frames are centred, so half a frame either side is kept
    half = 1024 / sr
    start = (loud_h[0] * hop / sr) if loud_h.size else (tail_off + loud_t[0] * hop / sr)
    end = (tail_off + loud_t[-1] * hop / sr) if loud_t.size else (loud_h[-1] * hop / sr)
    start, end = max(0.0, float(start) - half), float(end) + half
    if end - start < 1.0:
        return None
    return round(start, 3), round(min(end, total), 3), round(total, 3)


def segment_spans(bounds, seconds: float = SEGMENT_SECONDS):
    """! @brief {name: (offset_s, duration_s)} for intro / middle / outro inside the sound
    (start_s, end_s, _). A track shorter than `seconds` gives its whole sound to each;
    the segments overlap when it is shorter than three of them."""
    start, end = float(bounds[0]), float(bounds[1])
    length = end - start
    d = min(seconds, length)
    mid = start + (length - d) / 2.0
    return {"intro": (start, d), "middle": (mid, d), "outro": (end - d, d)}


def write_clip(abs_path: str, offset: float, duration: float, out_path: str) -> bool:
    """! @brief Decode [offset, offset + duration) of the track to a 16-bit WAV at
    out_path (mono, its own sample rate), for embedding models that take a file."""
    if not HAVE_LIBROSA:
        return False
    try:
        import soundfile
        y, sr = librosa.load(abs_path, sr=None, mono=True, offset=max(0.0, offset), duration=duration)
        if y is None or y.size < sr // 2:
            return False
        soundfile.write(out_path, y, sr, subtype="PCM_16")
        return True
    except Exception:
        return False


def normalize_matrix(M: np.ndarray, zscore: bool = True) -> np.ndarray:
    """! @brief Rows L2-normalised -> cosine == dot product. zscore=True first z-scores
    each column: right for the hand-crafted librosa fingerprint (features on
    wildly different scales), wrong for a model space (CLAP, MuQ) where text
    queries must stay comparable to the stored vectors."""
    M = np.asarray(M, dtype=np.float32)
    if zscore:
        mu = M.mean(axis=0, keepdims=True)
        sd = M.std(axis=0, keepdims=True) + 1e-6
        M = (M - mu) / sd
    n = np.linalg.norm(M, axis=1, keepdims=True) + 1e-9
    return M / n

def is_fingerprint_space(space) -> bool:
    return str(space or "") == EMB_SIG

# -- clustering ------------------------------------------------------------------
def _kmeans_np(X, k, iters=25, seed=0):
    """! @brief Plain numpy k-means (cosine rows): the no-sklearn fallback."""
    rng = np.random.default_rng(seed)
    C = X[rng.choice(len(X), size=k, replace=False)].copy()
    labels = np.zeros(len(X), dtype=int)
    for _ in range(iters):
        new = np.argmax(X @ C.T, axis=1)
        if np.array_equal(new, labels) and _:
            break
        labels = new
        for c in range(k):
            m = labels == c
            if m.any():
                v = X[m].mean(axis=0); C[c] = v / (np.linalg.norm(v) + 1e-9)
    return labels

def kmeans_labels(X, k, seed=0):
    if HAVE_SKLEARN:
        return KMeans(n_clusters=k, n_init=4, random_state=seed).fit(X).labels_
    return _kmeans_np(X, k, seed=seed)

def cluster_embeddings(paths, embs, k=None, zscore=True):
    """! @brief KMeans over a list of embeddings. Returns {rel_path: cluster_id} and k."""
    X = normalize_matrix(np.vstack(embs), zscore=zscore)
    n = len(paths)
    if k is None:
        k = max(2, min(40, int(round(np.sqrt(n / 2)))))
    k = min(k, n)
    labels = kmeans_labels(X, k)
    return {p: int(c) for p, c in zip(paths, labels)}, k

# -- similarity / shuffle --------------------------------------------------------
def shuffle_by(seed_vecs, all_paths, all_embs, temperature=0.25, limit=500, zscore=True):
    """! @brief Order tracks by similarity to the seed centroid, with controlled noise.

    seed_vecs : list of embeddings defining the seed (one song, or every song by
                an artist). Their mean is the centroid.
    Returns rel_paths ordered most->least similar, jittered so repeated presses
    give a fresh-but-coherent playlist.
    """
    if not all_embs:
        return []
    M = normalize_matrix(np.vstack(all_embs), zscore=zscore)
    centroid = normalize_matrix(np.vstack(seed_vecs), zscore=zscore).mean(axis=0)
    centroid = centroid / (np.linalg.norm(centroid) + 1e-9)
    sims = M @ centroid                      # cosine, already row-normalised
    # add gaussian jitter scaled by temperature so the order is a playlist
    noise = np.random.normal(0, temperature, size=sims.shape)
    score = sims + noise
    order = np.argsort(-score)
    return [all_paths[i] for i in order[:limit]]
# -- radio: one route through the whole library ---------------------------------
def _nn_tour(X, start=0):
    """! @brief Greedy nearest-unvisited tour over rows of X (cosine). O(n^2) time, O(n)
    memory. Returns index order."""
    n = len(X)
    visited = np.zeros(n, dtype=bool)
    order = [start]; visited[start] = True
    cur = start
    for _ in range(n - 1):
        sims = X @ X[cur]
        sims[visited] = -np.inf
        cur = int(np.argmax(sims)); visited[cur] = True
        order.append(cur)
    return order

def _two_opt(X, order, rounds=3):
    """! @brief Cheap 2-opt on a short tour (cluster centroids): uncross edges."""
    D = 1.0 - X @ X.T
    o = list(order); n = len(o)
    if n < 4:
        return o
    for _ in range(rounds):
        improved = False
        for i in range(1, n - 2):
            for j in range(i + 1, n - 1):
                a, b, c, d = o[i - 1], o[i], o[j], o[j + 1]
                if D[a, c] + D[b, d] < D[a, b] + D[c, d] - 1e-9:
                    o[i:j + 1] = o[i:j + 1][::-1]; improved = True
        if not improved:
            break
    return o

def route_playlist(paths, embs, start_vec=None, zscore=True, seed=None):
    """! @brief Every track once, ordered as one smooth walk through embedding space:
    rock -> blues -> jazz -> classical, each step to a near neighbour.

    Cluster (k ~ sqrt(n/2)), tour the centroids (greedy + 2-opt), then walk each
    cluster greedily from the member nearest the previous cluster's last
    track. `start_vec` picks the first track (the one nearest it), so a new
    round can begin where the previous one ended; otherwise a random track.
    """
    n = len(paths)
    if n == 0:
        return []
    if n <= 3:
        return list(paths)
    X = normalize_matrix(np.vstack(embs), zscore=zscore)
    rng = np.random.default_rng(seed)
    if start_vec is not None and np.asarray(start_vec).size == X.shape[1]:
        q = np.asarray(start_vec, np.float32); q = q / (np.linalg.norm(q) + 1e-9)
        first = int(np.argmax(X @ q))
    else:
        first = int(rng.integers(n))
    k = max(2, min(60, int(round(np.sqrt(n / 2)))))
    labels = kmeans_labels(X, min(k, n), seed=int(rng.integers(1 << 30)))
    members = {c: np.flatnonzero(labels == c) for c in np.unique(labels)}
    cids = sorted(members)
    C = np.vstack([X[members[c]].mean(axis=0) for c in cids])
    C = C / (np.linalg.norm(C, axis=1, keepdims=True) + 1e-9)
    c_start = cids.index(int(labels[first]))
    c_order = _two_opt(C, _nn_tour(C, start=c_start))
    # rotate so the tour starts at the cluster holding `first`
    c_order = c_order[c_order.index(c_start):] + c_order[:c_order.index(c_start)]
    out = []
    prev = X[first]; entry = first
    for ci in c_order:
        idx = members[cids[ci]]
        Xi = X[idx]
        if entry is not None and entry in set(idx.tolist()):
            s0 = int(np.flatnonzero(idx == entry)[0])
        else:
            s0 = int(np.argmax(Xi @ prev))
        local = _nn_tour(Xi, start=s0) if len(idx) > 1 else [0]
        out.extend(int(idx[i]) for i in local)
        prev = X[out[-1]]; entry = None
    return [paths[i] for i in out]

# -- radio: one round as a chain of good joins --------------------------------------
## @brief Tracks per cluster of the broad tour: large enough that the joins (chosen inside
## a cluster) have real choice, small enough that a round still moves across the library.
ROUTE_CLUSTER_SIZE = 250

## @brief How much a step weighs the join (this track's outro -> the next one's intro)
## against the two tracks' overall sound (middles): the join is what is heard.
JOIN_WEIGHT = 0.7


def route_transitions(paths, middles, intros=None, outros=None, start_vec=None, zscore=True,
                      seed=None, join_weight=JOIN_WEIGHT):
    """! @brief Every track once, ordered so each one leads into the next: the cost of
    playing B after A is mostly how far A's ending (outro) is from B's opening (intro),
    and partly how far apart the two sound overall (middles), so the round still moves
    through the library in broad strokes rather than hopping between styles.

    Clusters of the middles (~ROUTE_CLUSTER_SIZE tracks each) are toured as in
    route_playlist (the broad strokes); inside a cluster the next track is the cheapest
    join from the current one (greedy: O(size^2) per cluster), and each cluster is
    entered at the cheapest join from the track before it. `start_vec` (the last round's
    final outro) picks the first track by its intro. A track without segment vectors
    stands in with its middle for both ends.
    """
    n = len(paths)
    if n == 0:
        return []
    if n <= 2:
        return list(paths)
    intros = [m if v is None else v for v, m in zip(intros or [None] * n, middles)]
    outros = [m if v is None else v for v, m in zip(outros or [None] * n, middles)]
    # one normalisation for all three, so they are comparable to one another
    X = normalize_matrix(np.vstack(list(middles) + intros + outros), zscore=zscore)
    M, I, O = X[:n], X[n:2 * n], X[2 * n:]
    rng = np.random.default_rng(seed)
    w = float(join_weight)

    def cost_from(a, cand):
        """Step costs from track a to each of `cand` (indices)."""
        return w * (1.0 - I[cand] @ O[a]) + (1.0 - w) * (1.0 - M[cand] @ M[a])

    if start_vec is not None and np.asarray(start_vec).size == X.shape[1]:
        q = np.asarray(start_vec, np.float32)
        q = q / (np.linalg.norm(q) + 1e-9)
        first = int(np.argmax(I @ q))
    else:
        first = int(rng.integers(n))
    k = max(1, min(400, int(round(n / ROUTE_CLUSTER_SIZE))))
    # rough clusters are enough for the broad strokes: one quick numpy pass (sklearn's
    # several restarts cost ~10 s at 20k tracks for no audible gain)
    labels = _kmeans_np(M, k, iters=12, seed=int(rng.integers(1 << 30))) if k > 1 else np.zeros(n, int)
    members = {c: np.flatnonzero(labels == c) for c in np.unique(labels)}
    cids = sorted(members)
    c_start = cids.index(int(labels[first]))
    if len(cids) > 1:
        C = np.vstack([M[members[c]].mean(axis=0) for c in cids])
        C = C / (np.linalg.norm(C, axis=1, keepdims=True) + 1e-9)
        c_order = _two_opt(C, _nn_tour(C, start=c_start))
        c_order = c_order[c_order.index(c_start):] + c_order[:c_order.index(c_start)]
    else:
        c_order = [0]
    out, cur = [], None
    for ci in c_order:
        idx = members[cids[ci]]
        # every join inside the cluster at once (m x m), then a greedy walk over it
        Cm = w * (1.0 - O[idx] @ I[idx].T) + (1.0 - w) * (1.0 - M[idx] @ M[idx].T)
        np.fill_diagonal(Cm, np.inf)
        if cur is None:
            j = int(np.flatnonzero(idx == first)[0])
        else:
            j = int(np.argmin(cost_from(cur, idx)))
        used = np.zeros(len(idx), bool)
        while True:
            out.append(int(idx[j]))
            used[j] = True
            Cm[:, j] = np.inf                  # nothing joins into a played track again
            if used.all():
                break
            j = int(np.argmin(Cm[j]))
        cur = out[-1]
    return [paths[i] for i in out]


def join_costs(order_idx, middles, intros, outros, zscore=True, join_weight=JOIN_WEIGHT):
    """! @brief The step cost of each join in an order (for tests and the round's info)."""
    n = len(middles)
    X = normalize_matrix(np.vstack(list(middles) + list(intros) + list(outros)), zscore=zscore)
    M, I, O = X[:n], X[n:2 * n], X[2 * n:]
    w = float(join_weight)
    return [float(w * (1 - I[b] @ O[a]) + (1 - w) * (1 - M[b] @ M[a]))
            for a, b in zip(order_idx, order_idx[1:])]