"""! @file
@brief audio_tags.py - audio-format metadata (mutagen): moved out of the music module.
==========================================
Reads and writes the tags of an audio file in its own format: ID3 (MP3, WAV, AIFF,
raw AAC), Vorbis comments (FLAC, Ogg, Opus), MP4 atoms (M4A), ASF (WMA). The easy
field view (title, artist, ... comment, keywords), the raw tag block (the "audio"
metadata container), the keyword slot, embedded cover art and embedded lyrics.
Nothing here touches the app or knows what a library, an album or a tag is.
"""
from __future__ import annotations
import os
import re
import base64
import shutil
import tempfile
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
MP4Tags, _ = optional_import("mutagen.mp4", attr="MP4Tags", quiet=True)
AAC, _ = optional_import("mutagen.aac", attr="AAC", quiet=True)
ID3Frames, _ = optional_import("mutagen.id3", attr="Frames", quiet=True)
TXXX, _ = optional_import("mutagen.id3", attr="TXXX", quiet=True)

## @property MUSIC_EXTS
# Audio containers this module reads and writes. Kept lowercase, with dot.
MUSIC_EXTS = frozenset({".mp3", ".flac", ".m4a", ".m4p", ".mp4", ".aac",
                        ".ogg", ".oga", ".opus", ".wav", ".wma", ".aiff", ".aif"})


def is_audio(path) -> bool:
    """! @brief True when the path has an audio extension this module handles."""
    return os.path.splitext(str(path or ""))[1].lower() in MUSIC_EXTS


# -- small helpers ------------------------------------------------------------------
def _first(d, *keys):
    """! @brief The first non-empty value of `keys` in a tag dict, as text ("" when none)."""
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
## @brief The COMM frames with no description (the plain comment).
def _comm_plain(id3):
    return [f for f in id3.getall("COMM") if not f.desc]


## @brief EasyID3 getter of the "comment" key.
def _comm_get(id3, key):
    return [t for f in _comm_plain(id3) for t in f.text]


## @brief EasyID3 setter of the "comment" key.
def _comm_set(id3, key, value):
    for f in _comm_plain(id3):
        id3.delall(f.HashKey)
    vals = [str(v) for v in (value if isinstance(value, (list, tuple)) else [value]) if str(v)]
    if vals:
        id3.add(COMM(encoding=3, lang="eng", desc="", text=vals))


## @brief EasyID3 deleter of the "comment" key.
def _comm_delete(id3, key):
    for f in _comm_plain(id3):
        id3.delall(f.HashKey)


if EasyID3 is not None and "comment" not in EasyID3.valid_keys:
    EasyID3.RegisterKey("comment", _comm_get, _comm_set, _comm_delete)

# -- keywords: the format's flat keyword slot -----------------------------------------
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
## @property KEYWORDS_FIELD
# The Vorbis / ASF keyword field name (Vorbis comment names are case-insensitive).
KEYWORDS_FIELD = "KEYWORDS"
if EasyID3 is not None and "keywords" not in EasyID3.valid_keys:
    EasyID3.RegisterTextKey("keywords", "TKWD")
if EasyMP4Tags is not None and "keywords" not in EasyMP4Tags.Get:
    EasyMP4Tags.RegisterTextKey("keywords", "keyw")


def _single_value_keywords(tags):
    """! @brief True for containers whose keywords field is one text value (TKWD, keyw)."""
    return (EasyID3 is not None and isinstance(tags, EasyID3)) or \
        (EasyMP4Tags is not None and isinstance(tags, EasyMP4Tags))


def split_genres(values):
    """! @brief A genre value (text or a list of text) as a list: split on ";" and NUL (never
    on "," or "/", which genre names contain), stripped, empty ones dropped, de-duplicated
    case-insensitively, order kept."""
    out, seen = [], set()
    for v in values if isinstance(values, (list, tuple)) else [values]:
        for g in re.split(r"[;\0]", str(v or "")):
            g = g.strip()
            if g and g.lower() not in seen:
                seen.add(g.lower())
                out.append(g)
    return out


def split_keywords(values):
    """! @brief A keyword value (text or a list of text) as a list: split on "," / ";" /
    NUL, stripped, empty ones dropped, de-duplicated case-insensitively, order kept."""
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


# -- the keyword slot -----------------------------------------------------------------
def read_keywords(abs_path) -> list:
    """! @brief The file's own keyword slot (TKWD / keyw / KEYWORDS) as a list ([] when
    it has none or can't be read). Never raises."""
    if not HAVE_MUTAGEN:
        return []
    try:
        _mf, tags, _save = _open_tags(abs_path)
        return split_keywords([str(v) for v in (tags or {}).get("keywords") or []])
    except Exception:
        return []


def keyword_patch(abs_path, keywords) -> dict:
    """! @brief The raw-tag patch ("audio" container keys) that puts `keywords` into the
    file's keyword slot: {"TKWD": "a, b"} for ID3, {"keyw": "a, b"} for MP4, else
    {"keywords": ["a", "b"]} (Vorbis / ASF, one value per keyword). An empty list
    deletes the slot (value None). {} for a file mutagen can't open."""
    if not HAVE_MUTAGEN:
        return {}
    kws = split_keywords(list(keywords or []))
    try:
        tags, _save = _raw_open(abs_path)
    except Exception:
        return {}
    if tags is None:
        return {}
    if ID3 is not None and isinstance(tags, ID3):
        return {"TKWD": ", ".join(kws) if kws else None}
    if MP4Tags is not None and isinstance(tags, MP4Tags):
        return {"keyw": ", ".join(kws) if kws else None}
    try:
        have = [str(k) for k in tags.keys()]
    except Exception:
        have = []
    # an existing field keeps its spelling (ASF names are case-sensitive)
    key = next((k for k in have if k.lower() == "keywords"), "keywords")
    return {key: kws if kws else None}


# -- the easy field view --------------------------------------------------------------
def read_audio_metadata(abs_path: str) -> dict:
    """! @brief Normalise tags from any container into one flat dict. Never raises."""
    out = {
        "title": "", "artist": "", "album": "", "albumartist": "",
        "track": None, "disc": None, "year": "", "genre": "", "genres": [],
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
    out["genres"]      = split_genres([str(v) for v in (t.get("genre") or [])]
                                  if isinstance(t.get("genre"), (list, tuple)) else t.get("genre"))
    out["genre"]       = "; ".join(out["genres"])
    out["composer"]    = _first(t, "composer")
    out["comment"]     = _first(t, "comment")
    out["keywords"]    = split_keywords([str(v) for v in t.get("keywords") or []])
    out["year"]        = _first(t, "date", "year", "originaldate")[:10]
    out["track"]       = _split_num(_first(t, "tracknumber", "track"))
    out["disc"]        = _split_num(_first(t, "discnumber", "disc"))
    return out


## @property _EASY_KEYS
# mapping from our flat keys to EasyID3/easy-mp4/vorbis key names mutagen accepts
_EASY_KEYS = {
    "title": "title", "artist": "artist", "album": "album",
    "albumartist": "albumartist",
    "composer": "composer", "year": "date",
}


def _set_number(tags, key, value):
    """! @brief Set a track or disc number, keeping the total the file has with it: 5 over
    "3/12" gives "5/12". A value with its own total ("5/10") is written as it is."""
    new = str(value).strip()
    try:
        old = str((tags.get(key) or [""])[0])
    except (KeyError, IndexError, TypeError):
        old = ""
    if "/" not in new:
        if _split_num(old) is not None and _split_num(old) == _split_num(new):
            return
        total = old.partition("/")[2].strip()
        if total:
            new = f"{new}/{total}"
    tags[key] = new


def write_audio_metadata(abs_path: str, meta: dict) -> bool:
    """! @brief Write editable fields (title, artist, album, albumartist, genre, composer,
    year, track, disc, comment, keywords) back into the file. Returns True on success.
    `genre` is a list or "; "-separated text: each genre is its own tag value (ID3v2.4,
    Vorbis, MP4 and APE all hold several). A track or disc number keeps its total."""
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
        if meta.get("genre") is not None:
            genres = split_genres(meta["genre"])
            if genres:
                tags["genre"] = genres
            else:
                _drop(tags, "genre")
        if meta.get("track") not in (None, ""):
            _set_number(tags, "tracknumber", meta["track"])
        if meta.get("disc") not in (None, ""):
            _set_number(tags, "discnumber", meta["disc"])
        if meta.get("comment") is not None:
            val = str(meta["comment"])
            if val == "":
                _drop(tags, "comment")
            else:
                tags["comment"] = val
        if meta.get("keywords") is not None:
            kws = split_keywords(meta["keywords"])
            if kws:
                tags["keywords"] = [", ".join(kws)] if _single_value_keywords(tags) else kws
            else:
                _drop(tags, "keywords")
        save()
        return True
    except Exception:
        return False


# -- embedded lyrics ---------------------------------------------------------------
def embedded_lyrics(abs_path):
    """! @brief Lyrics stored in the file's tags (ID3 USLT/SYLT, Vorbis LYRICS, MP4 ©lyr), or ""."""
    if MutagenFile is None:
        return ""
    try:
        f = MutagenFile(abs_path)
    except Exception:
        return ""
    tags = getattr(f, "tags", None)
    if not tags:
        return ""
    try:
        for k in list(tags.keys()):
            ku = str(k).upper()
            if ku.startswith("USLT"):
                return str(getattr(tags[k], "text", "") or "")
            if ku.startswith("SYLT"):
                return "\n".join(f"[{int(ms // 60000):02d}:{(ms % 60000) / 1000:05.2f}]{txt}"
                                 for txt, ms in getattr(tags[k], "text", []) or [])
            if ku in ("LYRICS", "UNSYNCEDLYRICS", "\xa9LYR", "UNSYNCED LYRICS"):
                v = tags[k]
                return str(v[0] if isinstance(v, (list, tuple)) and v else v or "")
    except Exception:
        return ""
    return ""


# -- cover art -------------------------------------------------------------------
def sniff_mime(data: bytes) -> str:
    """! @brief The image MIME type of `data` by its magic bytes (octet-stream when unknown)."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:3] == b"GIF":
        return "image/gif"
    return "application/octet-stream"


def embedded_cover(abs_path: str):
    """! @brief (bytes, mime) of the art embedded in the file, or None. The front
    cover is preferred where the container says which picture is which. Never raises."""
    if not HAVE_MUTAGEN:
        return None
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
    return data, sniff_mime(data)


# -- generated cover art ------------------------------------------------------------
# A song with no art can get a picture written into its own cover slot: the file
# stays the source, and other players show it too. The picture is named
# GEN_COVER_DESC (the MP4 cover atom has no name: GEN_COVER_ATOM beside it says so),
# so a redraw only ever replaces a cover this app made.
## @property GEN_COVER_DESC
GEN_COVER_DESC = "cim-waveform"
## @property GEN_COVER_ATOM
GEN_COVER_ATOM = "----:com.customimagemanager:generated-cover"
## @property COVER_EXTS
# Containers write_cover can put a picture into (others keep it in the caller's cache).
COVER_EXTS = frozenset({".mp3", ".flac", ".m4a", ".m4p", ".ogg", ".oga", ".opus", ".aiff", ".aif", ".wav"})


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
        own = embedded_cover(abs_path)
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
