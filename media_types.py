"""! @file
@brief What kinds of media the library holds, and the primitives to read them.

The media-kind / extension registry, content sniffing and extension
correction, mime types, sidecars, filename cleanup, tool probes and the
decoders used to show and index files (JXL frames, video poster / sample
frames, raw and HEIF develop). What an upload is stored as and every encoder
run (Settings > Media) live in the encoding module (modules/encoding/convert.py,
the `encoding` service), which builds on this file; this file never imports it.
A video's poster frame goes through the same path as a decoded image, so
indexing, dedup, embeddings and thumbnails work on videos unchanged.
"""
from __future__ import annotations

from collections import namedtuple
import io
import json
import os
import re
import shutil
import struct
import subprocess
import threading
import time
import unicodedata
import zlib

import numpy as np
import audio_id

from optional_deps import optional_import

cv2, _HAVE_CV2 = optional_import("cv2")
Image, _HAVE_PIL = optional_import("PIL.Image")
ImageSequence, _ = optional_import("PIL.ImageSequence")
imagecodecs, _HAVE_IMAGECODECS = optional_import("imagecodecs")
rawpy, _HAVE_RAWPY = optional_import("rawpy", quiet=True)
pillow_heif, _HAVE_PILLOW_HEIF = optional_import("pillow_heif", quiet=True)
resvg_py, _HAVE_RESVG = optional_import("resvg_py", quiet=True)
if _HAVE_PILLOW_HEIF:  # lets Pillow open .heic
    pillow_heif.register_heif_opener()

# Stills cjxl turns into a single-frame .jxl.
STILL_INPUT_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.bmp', '.avif'}

# Animated inputs cjxl turns into an animated .jxl.
ANIMATED_INPUT_EXTS = {'.gif', '.apng'}

# Everything stored as .jxl (.jxl itself is accepted as is).
JXL_INPUT_EXTS = STILL_INPUT_EXTS | ANIMATED_INPUT_EXTS | {'.jxl'}

# Camera raws: developed into a stored image; the raw is kept in a hidden
# store that the image's RawDataUniqueID points at. Never a library asset.
RAW_INPUT_EXTS = {
    '.dng', '.cr2', '.cr3', '.crw', '.nef', '.nrw', '.arw', '.srf', '.sr2',
    '.raf', '.rw2', '.orf', '.pef', '.ptx', '.raw', '.rwl', '.iiq', '.3fr',
    '.fff', '.mef', '.mos', '.mrw', '.x3f', '.erf', '.kdc', '.dcr',
}

def is_raw(path: str) -> bool:
    return _ext(path) in RAW_INPUT_EXTS

# HEIF stills: decoded with pillow-heif to a 16-bit PNG (profile kept), then cjxl.
HEIF_INPUT_EXTS = {'.heic', '.heif', '.hif'}
HEIF_BRANDS = {b'heic', b'heix', b'hevc', b'hevx', b'heim', b'heis', b'hevm', b'hevs', b'mif1', b'msf1'}
# AV1 still / sequence brands; checked before the generic mif1 / msf1 HEIF brands
AVIF_BRANDS = {b'avif', b'avis'}


def _ftyp_brands(head: bytes) -> list:
    """! @brief The major and compatible brands of a leading ISO-BMFF 'ftyp' box."""
    if len(head) < 16 or head[4:8] != b'ftyp':
        return []
    size = min(int.from_bytes(head[:4], 'big'), len(head))
    return [head[8:12]] + [head[i:i + 4] for i in range(16, size - 3, 4)]

def is_heif(path: str) -> bool:
    return _ext(path) in HEIF_INPUT_EXTS

# Vector stills (band / label logos, icons): stored and served as the .svg itself (the
# viewer and the gallery tile show the vector; browsers draw it in an <img>). Pixels
# are made only for what needs them - indexing (hashes, embeddings, detectors) and
# the raster thumbnail other modules ask for - with resvg (pip: resvg-py, a
# self-contained wheel), or librsvg's rsvg-convert when that is installed instead.
SVG_EXTS = {'.svg'}
## @brief Longest side an SVG is rasterized to for indexing (it has no pixels of its own).
SVG_RASTER_SIZE = 1024
## @brief [checked_at, tool]: library_image_exts() asks per file, a PATH search is not free.
_SVG_TOOL = [0.0, None]


def _svg_rasterizer():
    """! @brief "resvg" | "rsvg" | None: what turns an SVG into pixels here
    (looked up once a minute, so installing one is picked up without a restart)."""
    now = time.monotonic()
    if _SVG_TOOL[0] and now - _SVG_TOOL[0] < 60.0:
        return _SVG_TOOL[1]
    if _HAVE_RESVG:
        tool = "resvg"
    elif shutil.which("rsvg-convert"):
        tool = "rsvg"
    else:
        tool = None
    _SVG_TOOL[0], _SVG_TOOL[1] = now, tool
    return tool


def is_svg(path: str) -> bool:
    return _ext(path) in SVG_EXTS


def decode_svg(path: str, size: int = SVG_RASTER_SIZE):
    """! @brief Rasterize an SVG: its longest side scaled to `size`, aspect kept. The
    markup is read as a string, so references to other files or URLs are not followed.
    @return uint8 (h, w, 4) RGBA, or None (no rasterizer, or a broken file)."""
    tool = _svg_rasterizer()
    png = None
    try:
        if tool == "resvg":
            with open(path, "rb") as f:
                text = f.read().decode("utf-8", "replace")
            png = bytes(resvg_py.svg_to_bytes(svg_string=text, width=size))
            with Image.open(io.BytesIO(png)) as im:
                tall = im.height > size
            if tall:  # width alone keeps the aspect: refit a tall logo to `size` high
                png = bytes(resvg_py.svg_to_bytes(svg_string=text, height=size))
        elif tool == "rsvg":
            r = subprocess.run(["rsvg-convert", "-f", "png", "-a", "-w", str(size), "-h", str(size), path],
                               capture_output=True, timeout=60)
            if r.returncode == 0:
                png = r.stdout
    except Exception:
        png = None
    if not png:
        return None
    try:
        with Image.open(io.BytesIO(png)) as im:
            return np.asarray(im.convert("RGBA"))
    except Exception:
        return None

# stored with their own extension
VIDEO_EXTS = {'.mp4', '.webm', '.mkv', '.mov', '.avi', '.m4v', '.mpg',
              '.mpeg', '.wmv', '.flv', '.ts', '.ogv',
              # raw video streams: a video stored as separate streams (encoding module,
              # "Store as separate streams") is indexed by its picture stream
              '.avc', '.hevc', '.ivf', '.obu', '.m2v'}

# -- videos stored as separate streams ------------------------------------------
# Movie.avc (the picture, the library item) beside Movie.m3u8 (the manifest, HLS
# syntax) and the parts it lists: "Movie - english.aac", "Movie - english.srt",
# "Movie.timestamps.txt", ... The parts move and delete with the item and are
# never indexed on their own; the encoding module writes and reads the manifest.
STREAM_EXTS = ('.avc', '.hevc', '.ivf', '.obu', '.m2v')
STREAM_MANIFEST_EXT = '.m3u8'
# the manifest's mark: its EXT-X-SESSION-DATA DATA-ID (or the first format's tag)
STREAM_MANIFEST_TAGS = ('DATA-ID="com.github.yggdrasil75.cim.streams"', '#EXT-X-CIM-STREAMS')
_STREAM_URI = re.compile(r'(?<![A-Z0-9-])(?:URI|X-URI|X-TIMESTAMPS|CIM-TIMESTAMPS)="([^"]*)"')

# Kinds registered by modules (audio, book). Book extensions are only
# candidates: .txt, .html and .pdb are ambiguous, so the books module classifies
# by content before treating a file as a book.
# {kind: {exts, unambiguous_exts, uploadable_exts, mime_map, classify}}
_MEDIA_TYPES = {}

## @brief Sound files and their types while no module owns them (the music module registers
## "audio" itself): plain recordings, listed and played like a video without a picture.
AUDIO_MIME = {'.mp3': 'audio/mpeg', '.flac': 'audio/flac', '.aac': 'audio/aac', '.ogg': 'audio/ogg',
              '.oga': 'audio/ogg', '.opus': 'audio/opus', '.wav': 'audio/wav', '.wma': 'audio/x-ms-wma',
              '.aiff': 'audio/aiff', '.aif': 'audio/aiff', '.m4a': 'audio/mp4', '.m4p': 'audio/mp4'}


def register_media_type(kind, *, exts=(), unambiguous_exts=None,
                        uploadable_exts=None, mime_map=None, classify=None, identify=None,
                        tier_hint=None):
    """! @brief Register a media kind (called through host.register_media_type).
    @param identify      fn(path, declared_ext) -> (fmt, ext, exts) or None: the format a
                         file's bytes positively are, among those this kind knows, with every
                         extension that rightly names it (see identify()).
    @param tier_hint     fn([rel]) -> {rel: hint}: how the storage tiers should weigh this
                         kind's files, see tier_hints()."""
    ue = set(unambiguous_exts if unambiguous_exts is not None else exts)
    _MEDIA_TYPES[kind] = {
        "exts": set(exts) | ue,
        "unambiguous_exts": ue,
        "uploadable_exts": set(uploadable_exts if uploadable_exts is not None else ue),
        "mime_map": dict(mime_map or {}),
        "classify": classify,
        "identify": [identify] if identify else [],
        "tier_hint": [tier_hint] if tier_hint else [],
    }
    return kind


register_media_type("audio", exts=AUDIO_MIME, mime_map=AUDIO_MIME, identify=audio_id.identify)
_MEDIA_TYPES["audio"]["core"] = True


def tier_hints(kind, rels):
    """! @brief {rel: hint} from the module that owns `kind`, for the storage tiers:
    {"mbps": x} for a file that is streamed (a song's bitrate: placed with the videos,
    densest first) or {"view_bytes": n} for one read a page at a time (a book: size over
    pages, so a text book goes ahead of a comic). A file with no hint is placed by its
    size. Every module with a hook on the kind answers for the files it owns (books for
    books, comics for comic archives). {} when none does, or a hook fails."""
    out = {}
    if not rels:
        return out
    for fn in (_MEDIA_TYPES.get(kind) or {}).get("tier_hint") or ():
        try:
            out.update(fn(list(rels)) or {})
        except Exception:
            pass
    return out


def extend_media_type(kind, *, exts=(), unambiguous_exts=None, uploadable_exts=None,
                      mime_map=None, group=None, identify=None, tier_hint=None):
    """! @brief Add extensions to a kind another module registered (no-op when absent).
    @param group      names this set within the kind, see media_group().
    @param identify   an identify hook for the formats this adds (see register_media_type).
    @param tier_hint  a tier_hint hook for the files this module owns (see tier_hints()).
    """
    spec = _MEDIA_TYPES.get(kind)
    if spec is None:
        return None
    ue = set(unambiguous_exts if unambiguous_exts is not None else exts)
    spec["exts"] |= set(exts) | ue
    spec["unambiguous_exts"] |= ue
    spec["uploadable_exts"] |= set(uploadable_exts if uploadable_exts is not None else ue)
    spec["mime_map"].update(mime_map or {})
    if group:
        spec.setdefault("groups", {}).setdefault(group, set()).update(set(exts) | ue)
    if identify:
        spec.setdefault("identify", []).append(identify)
    if tier_hint:
        spec.setdefault("tier_hint", []).append(tier_hint)
    return kind


def without_kinds_clause(column="rel_path", kinds=("audio", "book")):
    """! @brief A parameter-free SQL condition false for rows whose extension belongs to one
    of `kinds` for sure (their unambiguous extensions): e.g. a photo app's grid, which
    shows pictures and videos, not songs or books. "" when none of the kinds is registered."""
    exts = sorted({e.lower() for k in kinds for e in (_MEDIA_TYPES.get(k) or {}).get("unambiguous_exts", ())
                   if e and "'" not in e})
    if not exts:
        return ""
    return "NOT (" + " OR ".join(f"lower({column}) LIKE '%{e}'" for e in exts) + ")"


def media_group(kind, group):
    """! @brief Extensions registered under `group` within `kind`."""
    return _MEDIA_TYPES.get(kind, {}).get("groups", {}).get(group, set())


# -- library sections -----------------------------------------------------------
# A library section is a top-level folder with a fixed meaning (music, movies,
# tv): public at <media>/<id>, and per user at <media>/users/<name>/<id> (the
# ownership module's personal folders). Files inside a section belong to the
# module that registered it and stay out of the plain gallery.
# {id: {"label", "kinds", "per_user"}}
_LIBRARY_SECTIONS = {}
## @brief The personal-folder root (modules/ownership USER_ROOT).
SECTION_USER_ROOT = "users"
_SECTION_ID = re.compile(r"^[a-z][a-z0-9_]*$")


def register_library_section(section_id, *, label, kinds, per_user=True, sidecars=(),
                             gallery="files", gallery_default=False):
    """! @brief Register a library section (called through host.register_library_section).
    @param section_id  the folder name, lower-case letters / digits / underscore.
    @param kinds       media kinds the section's module indexes as its items (input_kind
                       names: audio, image, video, book); other kinds are stored and
                       indexed by the core as usual, nothing is refused.
    @param per_user    the section also exists under users/<name>/<section_id>.
    @param sidecars    non-media extensions stored as sent beside the items (".nfo",
                       ".srt", ".cue"...); any unknown file type inside a section is
                       stored as sent too, so an export of another app imports whole.
    @param gallery     how the section shows in the gallery when a user shows it there:
                       "files" (its files, like any folder) or "module" (the module's own
                       tiles from its search provider, e.g. one tile per track; the files
                       themselves stay out).
    @param gallery_default  shown in the gallery unless the admin / user says otherwise.
    @return the section's record.
    """
    sid = str(section_id or "").strip().lower()
    if not _SECTION_ID.match(sid) or sid == SECTION_USER_ROOT:
        raise ValueError(f"bad section id {section_id!r}")
    _LIBRARY_SECTIONS[sid] = {"id": sid, "label": str(label or sid), "kinds": set(kinds or ()),
                              "per_user": bool(per_user),
                              "sidecars": {str(e).lower() for e in sidecars or ()},
                              "gallery": "module" if gallery == "module" else "files",
                              "gallery_default": bool(gallery_default)}
    return _LIBRARY_SECTIONS[sid]


def unregister_library_section(section_id):
    _LIBRARY_SECTIONS.pop(str(section_id or "").lower(), None)


def library_sections():
    """! @brief {id: {"id", "label", "kinds", "per_user"}} of every registered section (a copy)."""
    return {k: dict(v, kinds=set(v["kinds"]), sidecars=set(v["sidecars"])) for k, v in _LIBRARY_SECTIONS.items()}


def library_section(rel_path):
    """! @brief Which section a library path is in.
    @return (section_id, username, inner_rel): the section, the owner for a
            users/<name>/<section> path (None for the public section) and the path
            relative to the section folder ("" for the folder itself); (None, None, None)
            outside every section.
    """
    parts = [p for p in str(rel_path or "").replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts:
        return None, None, None
    head = parts[0].lower()
    spec = _LIBRARY_SECTIONS.get(head)
    if spec is not None:
        return head, None, "/".join(parts[1:])
    if head == SECTION_USER_ROOT and len(parts) >= 3:
        sid = parts[2].lower()
        spec = _LIBRARY_SECTIONS.get(sid)
        if spec is not None and spec["per_user"]:
            return sid, parts[1], "/".join(parts[3:])
    return None, None, None


def _dir_named(parent, name):
    """! @brief The folder in `parent` whose name is `name` in any case ("Music" for
    "music"), or None. A section is one folder whatever its case, as on Windows.
    The name comes from the listing, not from isdir(name): on a case-insensitive disk
    (Windows, macOS) isdir("music") is true for "Music" and would give back the
    wrong case."""
    try:
        names = os.listdir(parent)
    except OSError:
        return None
    if name in names and os.path.isdir(os.path.join(parent, name)):
        return name
    for n in names:
        if n.lower() == name.lower() and os.path.isdir(os.path.join(parent, n)):
            return n
    return None


def section_root(section_id, media_dir, user=None):
    """! @brief The section's folder, relative to media_dir, as it is on disk ("Music" when
    that is how it was made), else its id: where a file going into it goes.
    @param user  the account of a personal section (users/<user>/<section>)."""
    sid = str(section_id or "").lower()
    if user:
        base = os.path.join(media_dir, SECTION_USER_ROOT, user)
        return f"{SECTION_USER_ROOT}/{user}/{_dir_named(base, sid) or sid}"
    return _dir_named(media_dir, sid) or sid


def section_folders(section_id, media_dir):
    """! @brief The section's folders that exist on disk, relative to media_dir:
    ["music", "users/ann/music", ...] (the public one first), in their on-disk case."""
    sid = str(section_id or "").lower()
    spec = _LIBRARY_SECTIONS.get(sid)
    if spec is None:
        return []
    out = []
    pub = _dir_named(media_dir, sid)
    if pub:
        out.append(pub)
    if spec["per_user"]:
        root = os.path.join(media_dir, SECTION_USER_ROOT)
        try:
            names = sorted(os.listdir(root))
        except OSError:
            names = []
        for name in names:
            if name.startswith("."):
                continue
            sub = _dir_named(os.path.join(root, name), sid)
            if sub:
                out.append(f"{SECTION_USER_ROOT}/{name}/{sub}")
    return out


def _like_prefix(s):
    """! @brief A LIKE pattern matching strings that start with `s` (ESCAPE '\\')."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _section_sql(sid, column, per_user, literal):
    """! @brief The SQL matching rows inside one section, exact on path segments
    (`_` / `%` escaped). A prefix LIKE (case-insensitive on ASCII, like lower(), and
    run in C) does the per-row work: it is ~5x cheaper than lower(substr()) on every
    row of the gallery's COUNT. Per-user: only rows under users/ compare the segment
    after users/<name>/ with substr/instr."""
    pub = f"{sid}/"
    n = len(pub)
    ur = f"{SECTION_USER_ROOT}/"
    un = len(ur)
    params = []

    def val(v):
        # ids are [a-z0-9_] and the user root a plain word: safe to inline
        if literal:
            return "'" + v.replace("'", "''") + "'" if isinstance(v, str) else str(v)
        params.append(v)
        return "?"

    sql = f"{column} LIKE {val(_like_prefix(pub))} ESCAPE '\\'"
    if per_user:
        rest = f"substr({column}, {un + 1})"
        sql += (f" OR ({column} LIKE {val(_like_prefix(ur))} ESCAPE '\\' AND instr({rest}, '/') > 0"
                f" AND lower(substr({column}, instr({rest}, '/') + {val(un + 1)}, {val(n)})) = {val(pub)})")
    return f"({sql})", params


def section_clause(section_id, column="rel_path"):
    """! @brief (sql, params): the rows of `column` inside a section (public and per-user).
    An unknown section matches nothing."""
    sid = str(section_id or "").lower()
    spec = _LIBRARY_SECTIONS.get(sid)
    if spec is None:
        return "0", []
    return _section_sql(sid, column, spec["per_user"], literal=False)


def section_hide_clause(column="rel_path", shown=()):
    """! @brief A parameter-free SQL condition true for rows outside every registered
    section (the core's gallery filter); "" when no section is hidden.
    @param shown  section ids whose rows are let through (a user showing them)."""
    shown = set(shown or ())
    parts = [_section_sql(sid, column, spec["per_user"], literal=True)[0]
             for sid, spec in _LIBRARY_SECTIONS.items() if sid not in shown]
    if not parts:
        return ""
    return "NOT (" + " OR ".join(parts) + ")"


def unregister_media_type(kind):
    _MEDIA_TYPES.pop(kind, None)


def _kind_for_ext(ext):
    """! @brief The kind whose unambiguous extensions include `ext`, or None."""
    for k, spec in _MEDIA_TYPES.items():
        if ext in spec["unambiguous_exts"]:
            return k
    return None


def registered_exts(field="exts"):
    """! @brief Union of one field across all registered kinds."""
    out = set()
    for spec in _MEDIA_TYPES.values():
        out |= spec.get(field, set())
    return out


def registered_kinds():
    """! @brief The media kinds modules registered (and the core's recordings), by name."""
    return sorted(_MEDIA_TYPES)


def registered_exts_of(kind):
    """! @brief The extensions of one registered kind, the files kept beside its items left out."""
    return _MEDIA_TYPES.get(kind, {}).get("exts", set()) - media_group(kind, "sidecar")


def is_book_candidate(path: str) -> bool:
    """! @brief True when the extension makes the file a possible book."""
    return _ext(path) in _MEDIA_TYPES.get("book", {}).get("exts", set())


def is_book(path: str) -> bool:
    """! @brief True for extensions that are always a book (False without the books module)."""
    return _ext(path) in _MEDIA_TYPES.get("book", {}).get("unambiguous_exts", set())


def is_uploadable_book(path: str) -> bool:
    """! @brief True for book extensions accepted on upload."""
    return _ext(path) in _MEDIA_TYPES.get("book", {}).get("uploadable_exts", set())

def UPLOAD_EXTS_now():
    """! @brief Extensions accepted on upload (core kinds plus module kinds)."""
    return (JXL_INPUT_EXTS | VIDEO_EXTS | RAW_INPUT_EXTS | HEIF_INPUT_EXTS
            | registered_exts("uploadable_exts"))


def LIBRARY_EXTS_now():
    """! @brief Extensions the library indexes (core kinds plus module kinds): every
    readable kind found on disk, not only what an upload is stored as."""
    return (library_image_exts() | VIDEO_EXTS
            | registered_exts("unambiguous_exts"))


def library_image_exts():
    """! @brief Image extensions the library indexes in place, whatever the storage
    policy turns uploads into: every still and animation the app decodes, HEIF with
    pillow-heif, camera raws with rawpy, plus the policy's own stored_image_exts()."""
    out = stored_image_exts() | STILL_INPUT_EXTS | ANIMATED_INPUT_EXTS | {'.jxl'}
    if _svg_rasterizer():
        out |= SVG_EXTS
    if _HAVE_PILLOW_HEIF:
        out |= HEIF_INPUT_EXTS
    if _HAVE_RAWPY:
        out |= RAW_INPUT_EXTS
    return out


def missing_decoder(path: str):
    """! @brief Why a known image file cannot be decoded on this install, or None.
    @return "rawpy not installed" for a camera raw, "pillow-heif not installed" for
            HEIF, None when its decoder is present (or it is not one of those).
    """
    if is_raw(path) and not _HAVE_RAWPY:
        return "rawpy not installed"
    if is_heif(path) and not _HAVE_PILLOW_HEIF:
        return "pillow-heif not installed"
    if is_svg(path) and not _svg_rasterizer():
        return "resvg-py not installed (pip install resvg-py)"
    return None


# Live names, recomputed through __getattr__ as modules register kinds.

# Subtitle files: kept as sent beside their video (a fetcher's downloads, a section's
# items) and moved / deleted with it when they share its name.
SUBTITLE_EXTS = ('.srt', '.vtt', '.ass', '.ssa', '.lrc')

# Sidecars that move with every asset (.tracks.json: video boxes).
SIDECAR_EXTS = ('.txt', '.xmp', '.tracks.json') + SUBTITLE_EXTS

_VIDEO_MIME = {
    '.mp4': 'video/mp4', '.m4v': 'video/mp4', '.webm': 'video/webm',
    '.mkv': 'video/x-matroska', '.mov': 'video/quicktime',
    '.avi': 'video/x-msvideo', '.mpg': 'video/mpeg', '.mpeg': 'video/mpeg',
    '.wmv': 'video/x-ms-wmv', '.flv': 'video/x-flv', '.ts': 'video/mp2t',
    '.ogv': 'video/ogg',
}

_IMAGE_MIME = {
    '.jxl': 'image/jxl', '.png': 'image/png', '.apng': 'image/apng',
    '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif',
    '.webp': 'image/webp', '.avif': 'image/avif', '.bmp': 'image/bmp',
    '.heic': 'image/heic', '.heif': 'image/heif', '.hif': 'image/heif',
    '.svg': 'image/svg+xml',
}

def _ext(path: str) -> str:
    return os.path.splitext(path)[1].lower()

def is_video(path: str) -> bool:
    return _ext(path) in VIDEO_EXTS

def is_audio(path: str) -> bool:
    """! @brief True for an audio extension."""
    return _ext(path) in _MEDIA_TYPES.get("audio", {}).get("exts", set())

def audio_owned() -> bool:
    """! @brief Does a module index sound files (music)? Else they are the core's recordings."""
    return not _MEDIA_TYPES.get("audio", {}).get("core")

IMAGE_EXTS = STILL_INPUT_EXTS | ANIMATED_INPUT_EXTS | HEIF_INPUT_EXTS | SVG_EXTS | {'.jxl', '.avif'}

def is_image(path: str) -> bool:
    """! @brief True for any image format the app reads."""
    return _ext(path) in IMAGE_EXTS

def is_jxl(path: str) -> bool:
    return _ext(path) == '.jxl'

def is_library_file(path: str) -> bool:
    """! @brief True for a file the library indexes (see LIBRARY_EXTS_now)."""
    return _ext(path) in LIBRARY_EXTS_now()

def is_animated_input(path: str) -> bool:
    return _ext(path) in ANIMATED_INPUT_EXTS

# -- JXL without decoding: the codestream header, and threaded decodes --------

# libjxl worker threads per decode. imagecodecs decodes on ONE thread unless
# told otherwise; a 12 MP photo takes ~0.4 s that way and ~0.1 s with four.
# Several requests may decode at once, so this stays well under the core count.
JXL_DECODE_THREADS = max(2, min(4, (os.cpu_count() or 4) // 2))


def jxl_decode(data, index=None):
    """! @brief imagecodecs.jpegxl_decode with the app's thread count.
    @param index  the frame to decode; None decodes EVERY frame of an animation into
                  one array (frames x h x w x c - a long 1080p animation is tens of
                  GB), so callers that want a picture pass 0 and callers that want
                  frames go through jxl_decode_frames, which bounds the memory."""
    return imagecodecs.jpegxl_decode(data, index, numthreads=JXL_DECODE_THREADS)


## @brief Frames decoded in one call at most this many bytes; beyond it, frame by frame.
JXL_FRAMES_BUDGET = 512 * 1024 * 1024


## @brief Without jxlinfo, an animation is decoded whole to count its frames only up
# to this compressed size (the decoded frames can be 50x bigger); past it the count
# stays unknown rather than risk the machine's memory.
JXL_COUNT_DECODE_MAX = 32 * 1024 * 1024


def jxl_count_frames(path: str, data: bytes | None = None) -> int | None:
    """! @brief The number of frames of a JXL without decoding pixels: `jxlinfo -v`
    (libjxl-tools; the installers put it in) lists each frame header. Without it a
    small file is decoded whole (JXL_COUNT_DECODE_MAX); a big one stays uncounted
    (libjxl hands back the last frame for any index past the end, so frames cannot
    be probed one by one).
    @return the count, or None when it cannot be told."""
    if shutil.which("jxlinfo"):
        try:
            r = subprocess.run(["jxlinfo", "-v", path], capture_output=True, text=True, timeout=60)
            if r.returncode == 0:
                n = sum(1 for line in r.stdout.splitlines() if line.startswith("frame:"))
                if n:
                    return n
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        size = len(data) if data is not None else os.path.getsize(path)
        if size > JXL_COUNT_DECODE_MAX:
            return None
        if data is None:
            with open(path, 'rb') as f:
                data = f.read()
        arr = jxl_decode(data)
    except Exception:
        return None
    if arr.ndim == 4 or (arr.ndim == 3 and arr.shape[2] > 16):
        return int(arr.shape[0])
    return 1


class _JxlBits:
    """! @brief LSB-first bit reader over a JXL codestream (ISO/IEC 18181-1 A.2)."""
    def __init__(self, data):
        self.d = data
        self.pos = 0

    def u(self, n):
        v = 0
        for i in range(n):
            v |= ((self.d[self.pos >> 3] >> (self.pos & 7)) & 1) << i
            self.pos += 1
        return v

    def u32(self, *sel):   # U32(d0..d3): an int is a constant, a tuple is (bits, offset)
        s = sel[self.u(2)]
        if isinstance(s, int):
            return s
        return s[1] + self.u(s[0])

    def bool(self):
        return self.u(1) == 1


def _jxl_codestream(data):
    """! @brief The codestream bytes of a bare or container JXL (jxlc / jxlp boxes), or None."""
    if data[:2] == b"\xff\x0a":
        return data
    if data[4:8] != b"JXL ":
        return None
    pos, parts = 0, []
    while pos + 8 <= len(data):
        size, typ = struct.unpack(">I4s", data[pos:pos + 8])
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
            hdr = 16
        if size == 0:
            size = len(data) - pos
        body = data[pos + hdr:pos + size]
        if typ == b"jxlc":
            return body
        if typ == b"jxlp":
            parts.append(body[4:])   # 4-byte part index first
        pos += size
    return b"".join(parts) if parts else None


_JXL_RATIOS = ((1, 1), (12, 10), (4, 3), (3, 2), (16, 9), (5, 4), (2, 1))


def _jxl_size_header(b):
    if b.bool():   # small: multiples of 8 up to 256
        ysize = (b.u(5) + 1) * 8
        ratio = b.u(3)
        xsize = (b.u(5) + 1) * 8 if ratio == 0 else None
    else:
        ysize = b.u32((9, 1), (13, 1), (18, 1), (30, 1))
        ratio = b.u(3)
        xsize = b.u32((9, 1), (13, 1), (18, 1), (30, 1)) if ratio == 0 else None
    if ratio:
        num, den = _JXL_RATIOS[ratio - 1]
        xsize = ysize * num // den
    return xsize, ysize


def _jxl_preview_header(b):
    div8 = b.bool()
    if div8:
        dim = lambda: b.u32(16, 32, (5, 1), (9, 33))
    else:
        dim = lambda: b.u32((6, 1), (8, 65), (10, 321), (12, 1345))
    dim()               # ysize
    if b.u(3) == 0:     # ratio
        dim()           # xsize


def jxl_header(data) -> dict | None:
    """! @brief A JXL's SizeHeader + the first ImageMetadata fields, read from its
    first bytes without touching a pixel (microseconds; a decode is hundreds of ms).
    @param data  the file's first few KB (bare codestream or container).
    @return {"xsize", "ysize", "animated", "orientation"} or None when it is not a JXL.
    """
    cs = _jxl_codestream(data)
    if not cs or cs[:2] != b"\xff\x0a":
        return None
    try:
        b = _JxlBits(cs)
        b.u(16)
        xsize, ysize = _jxl_size_header(b)
        out = {"xsize": xsize, "ysize": ysize, "animated": False, "orientation": 1}
        if b.bool():              # ImageMetadata.all_default
            return out
        if b.bool():              # extra_fields
            out["orientation"] = b.u(3) + 1
            if b.bool():          # have_intrinsic_size
                _jxl_size_header(b)
            if b.bool():          # have_preview
                _jxl_preview_header(b)
            out["animated"] = b.bool()
        return out
    except (IndexError, ValueError):
        return None


def jxl_header_of(path: str) -> dict | None:
    """! @brief jxl_header() of a file (reads its first 64 KB), or None."""
    try:
        with open(path, "rb") as f:
            return jxl_header(f.read(65536))
    except OSError:
        return None


# Animation info read from the JXL header (decoding every frame was a stall),
# cached on (path, mtime).
_anim_cache: dict = {}
_anim_cache_lock = threading.Lock()

# Animated JXLs longer than this are handled like videos.
JXL_VIDEO_CUTOFF_S = 30.0

def jxl_anim_info(path: str) -> dict:
    """! @brief Animation info of a stored image: {"animated", "duration", "n_frames"}.
    @param duration_hint  seconds from the file's own metadata (the frame delays
                          saved at upload); libjxl here has no timing API.
    @return a still ({"animated": False}) on any error.
    """
    default = {'animated': False, 'duration': None, 'n_frames': None}
    if _ext(path) not in library_image_exts() - RAW_INPUT_EXTS - HEIF_INPUT_EXTS - SVG_EXTS:
        return dict(default)
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return dict(default)
    with _anim_cache_lock:
        hit = _anim_cache.get(key)
    if hit is not None:
        return dict(hit)

    result = dict(default)
    try:
        if _ext(path) != '.jxl':  # gif / webp / png stored natively
            with Image.open(path) as im:
                n = int(getattr(im, 'n_frames', 1) or 1)
        else:
            with open(path, 'rb') as f:
                data = f.read()
            hdr = jxl_header(data[:65536])
            n = None
            if hdr is not None and not hdr["animated"]:
                n = 1                      # a still: settled from the header alone
            else:
                # animated (or an unreadable header): count the frame headers
                # (jxlinfo), or decode a small file whole - never a big one
                n = jxl_count_frames(path, data)
                if n is None and hdr is not None and hdr["animated"]:
                    result['animated'] = True      # uncounted, but animated for sure
        if n is not None:
            result['n_frames'] = n
            result['animated'] = n > 1
    except Exception:
        result = dict(default)

    with _anim_cache_lock:
        if len(_anim_cache) > 4096:
            _anim_cache.clear()
        _anim_cache[key] = dict(result)
    return dict(result)

def jxl_keyframe_indices(n_frames: int) -> list[int]:
    """! @brief Frames offered as boxable keyframes: every 4th, first and last always,
    at most 30 (the step widens past ~112 frames). 30 frames -> 9, 112 -> 30.
    """
    if n_frames <= 1:
        return [0] if n_frames == 1 else []
    last = n_frames - 1
    stride4 = (last // 4) + 1  # count of 0, 4, ... <= last
    count = stride4 + 1  # plus the last frame
    k = min(30, count)
    if k <= 2:
        return [0, last]
    # k evenly spaced indices; k never exceeds the distinct positions available
    k = min(k, last + 1)
    idxs = sorted({round(i * last / (k - 1)) for i in range(k)})
    # fill rounding collisions from the nearest unused positions
    if len(idxs) < k:
        have = set(idxs)
        for cand in range(last + 1):
            if len(idxs) >= k:
                break
            if cand not in have:
                idxs.append(cand)
                have.add(cand)
        idxs = sorted(idxs)
    return idxs

def jxl_decode_frames(path: str, indices=None, rgba=False):
    """! @brief Decode frames of an animated image (JXL, or gif / webp / apng).
    @param indices  frames to decode (None = all).
    @return RGB (or RGBA) uint8 arrays; [] on failure.
    """
    mapping = None
    try:
        if _ext(path) != '.jxl':
            with Image.open(path) as im:
                arr = np.stack([np.asarray(f.convert('RGBA' if rgba else 'RGB'))
                                for f in ImageSequence.Iterator(im)])
        else:
            with open(path, 'rb') as f:
                data = f.read()
            arr, mapping = _jxl_frames_bounded(data, path, indices)
            if arr is None:
                return []
    except Exception:
        return []
    # normalise to (frames, h, w, c) RGB uint8
    if arr.ndim == 2:
        arr = np.stack([arr])
        arr = np.repeat(arr[..., None], 3, axis=-1)
    elif arr.ndim == 3 and arr.shape[2] <= 16:
        arr = arr[None, ...]
    elif arr.ndim == 3:  # grayscale animation
        arr = np.repeat(arr[..., None], 3, axis=-1)
    if arr.dtype != np.uint8:
        if np.issubdtype(arr.dtype, np.floating):
            arr = np.clip(arr * 255.0, 0, 255).astype(np.uint8)
        elif arr.dtype == np.uint16:
            arr = (arr >> 8).astype(np.uint8)
        else:
            arr = arr.astype(np.uint8)
    if arr.shape[-1] == 1:
        arr = np.repeat(arr, 3, axis=-1)
    elif arr.shape[-1] == 2:
        arr = np.concatenate([np.repeat(arr[..., :1], 3, axis=-1), arr[..., 1:]], axis=-1)
    if arr.shape[-1] == 4 and not rgba:
        arr = arr[..., :3]
    elif arr.shape[-1] == 3 and rgba:
        arr = np.concatenate([arr, np.full(arr.shape[:-1] + (1,), 255, np.uint8)], axis=-1)
    total = arr.shape[0]
    if mapping is not None:
        # rows hold the frames `mapping` names; hand back the ones asked for, in order
        pos = {orig: row for row, orig in enumerate(mapping)}
        return [arr[pos[i]] for i in (mapping if indices is None else indices) if i in pos]
    if indices is None:
        indices = list(range(total))
    out = []
    for i in indices:
        if 0 <= i < total:
            out.append(arr[i])
    return out

def _jxl_frames_bounded(data, path, indices):
    """! @brief The frames of a JXL as one (frames, h, w, c) array, within JXL_FRAMES_BUDGET.
    @return (array, mapping): mapping is None when every frame was decoded in one go
            (rows = frame numbers); else the frame number of each row - only the
            wanted frames were decoded, one at a time, thinned to the budget."""
    hdr = jxl_header(data[:65536]) or {}
    if not hdr.get("animated"):
        return jxl_decode(data), None
    n = jxl_count_frames(path, data)
    per_frame = int(hdr.get("xsize") or 0) * int(hdr.get("ysize") or 0) * 4
    if n is None:
        # uncounted (no jxlinfo, a big file): the first frames only, one at a time
        n = max(1, JXL_FRAMES_BUDGET // max(1, per_frame))
    elif per_frame * n <= JXL_FRAMES_BUDGET:
        return jxl_decode(data), None
    want = list(range(n)) if indices is None else sorted({i for i in indices if 0 <= i < n})
    keep = max(1, JXL_FRAMES_BUDGET // max(1, per_frame))
    if len(want) > keep:
        want = want[::-(-len(want) // keep)]
    if not want:
        return None, None
    return np.stack([jxl_decode(data, index=i) for i in want]), want


def is_animated_jxl(path: str) -> bool:
    """! @brief True for a JXL with more than one frame."""
    return bool(jxl_anim_info(path).get('animated'))

def kind(path: str) -> str:
    """! @brief "video" | "audio" | "book" | "image": the stored media_kind, which picks
    the centre-pane viewer. Ambiguous book extensions report "image".
    """
    if is_video(path):
        return 'video'
    k = _kind_for_ext(_ext(path))
    if k:
        return k
    return 'image'

def mime_for(path: str) -> str | None:
    e = _ext(path)
    if e in _IMAGE_MIME:
        return _IMAGE_MIME[e]
    v = _VIDEO_MIME.get(e)
    if v:
        return v
    for spec in _MEDIA_TYPES.values():
        if e in spec["mime_map"]:
            return spec["mime_map"][e]
    return None

# what most browsers show natively
SAFE_EXTS = {
    'image': {'.jpg', '.jpeg', '.png', '.apng', '.gif', '.webp', '.avif', '.bmp', '.svg'},
    'video': {'.mp4', '.m4v', '.webm', '.ogv', '.mov'},
    'audio': {'.mp3', '.wav', '.ogg', '.oga', '.opus', '.flac', '.aac', '.m4a'},
    'book':  {'.pdf', '.txt', '.htm', '.html'},
}

def input_kind(path: str):
    """! @brief "image" | "video" | "audio" | "book" for an uploadable input, else None."""
    e = _ext(path)
    if e in JXL_INPUT_EXTS or e in RAW_INPUT_EXTS or e in HEIF_INPUT_EXTS:
        return 'image'
    if e in VIDEO_EXTS:
        return 'video'
    if is_audio(path):
        return 'audio'
    if is_uploadable_book(path):
        return 'book'
    return None


# Stored image extensions depend on the storage settings, which the encoding
# module owns: it installs its policy here (set_stored_image_exts). Until then
# the default policy applies: every still and animation is stored as .jxl.
_STORED_IMAGE_EXTS = [lambda: {'.jxl'}]


def set_stored_image_exts(fn):
    """! @brief Install the policy answering stored_image_exts().
    @param fn  fn() -> set of extensions a stored image may have.
    """
    _STORED_IMAGE_EXTS[0] = fn


def stored_image_exts():
    """! @brief Image extensions a library file may have under the current settings."""
    return set(_STORED_IMAGE_EXTS[0]())


# Filename cleanup:
#   bad      control / invisible characters, runs of whitespace, a leading '-'
#   web      characters needing URL escaping -> '_'
#   storage  "windows", "linux" (255 bytes) or "off"
# Basename only and no leading dot are always enforced.
DEFAULT_FILENAME_PREFS = {'bad': True, 'web': True, 'storage': 'windows'}
_FILENAME_PREFS = dict(DEFAULT_FILENAME_PREFS)
_WEB_UNSAFE = set(' "#%&+,;=?@[]^`{|}<>\\\'!$()*:')
_WIN_UNSAFE = set('<>:"/\\|?*')
_WIN_RESERVED = ({'CON', 'PRN', 'AUX', 'NUL'} | {f'COM{i}' for i in range(10)}
                 | {f'LPT{i}' for i in range(10)})


def clean_filename_prefs(v):
    if not isinstance(v, dict):
        raise ValueError("filename_cleanup must be an object")
    st = v.get('storage', DEFAULT_FILENAME_PREFS['storage'])
    return {'bad': bool(v.get('bad', True)), 'web': bool(v.get('web', True)),
            'storage': st if st in ('off', 'windows', 'linux') else 'windows'}


def set_filename_prefs(v):
    _FILENAME_PREFS.update(clean_filename_prefs(v or {}))


def _trim_name(name, fits):
    stem, ext = os.path.splitext(name)
    while stem and not fits(stem + ext):
        stem = stem[:-1]
    return stem + ext


def clean_filename(name: str, prefs=None, folder: str = "") -> str:
    """! @brief Clean an uploaded filename per the filename_cleanup setting.
    @param folder  the destination folder: inside a library section the name keeps
                   its spaces and brackets (the Plex layout, "Title (2020).mkv", is
                   the name), so only bad characters and the storage rules apply."""
    p = prefs or _FILENAME_PREFS
    if folder and library_section(folder)[0]:
        p = dict(p, web=False)
    name = unicodedata.normalize('NFC', str(name or '')).replace('\x00', '')
    name = name.replace('\\', '/').rsplit('/', 1)[-1]
    if p.get('bad'):
        name = ''.join(c for c in name if unicodedata.category(c)[0] != 'C'
                       and c != '\ufffd')
        name = re.sub(r'\s+', ' ', name).strip().lstrip('-')
    if p.get('web'):
        name = re.sub(r'_+', '_', ''.join('_' if c in _WEB_UNSAFE else c for c in name))
    st = p.get('storage')
    if st == 'windows':
        name = ''.join('_' if c in _WIN_UNSAFE or ord(c) < 32 else c for c in name)
        name = name.rstrip(' .')
        if name.split('.')[0].strip().upper() in _WIN_RESERVED:
            name = '_' + name
        name = _trim_name(name, lambda n: len(n) <= 255)
    elif st == 'linux':
        name = _trim_name(name, lambda n: len(n.encode('utf-8')) <= 255)
    return name.strip().lstrip('.').strip()


## @brief A positive content match: `fmt` names it, `ext` is the extension to give it
# (None when no single one fits), `exts` every extension that rightly names it.
Ident = namedtuple("Ident", "fmt ext exts")

def _core_identify(path: str):
    """! @brief The core's own kinds (pictures, video) by the signatures sniff_ext knows;
    `exts` is the alias group the extension is in (a .jpeg is a .jpg)."""
    ext = _sniff_signature(path)
    if ext is None or not (ext in IMAGE_EXTS or ext in VIDEO_EXTS):
        return None                                  # audio / PDF signatures: modules say
    if ext == '.bmp':                                # "BM" alone is two letters of text
        try:
            with open(path, 'rb') as f:
                head = f.read(10)
            if struct.unpack('<I', head[2:6])[0] != os.path.getsize(path) or head[6:10] != bytes(4):
                return None
        except (OSError, struct.error):
            return None
    group = next((g for g in _EXT_ALIASES if ext in g), {ext})
    return Ident(ext[1:], ext, frozenset(group))


def identify(path: str, declared_ext: str = '') -> list:
    """! @brief Every positive match for the file's bytes: the core's (pictures, video) and
    each registered kind's identify hook (audio, books, ...). [] when none is sure: an
    unknown, damaged or truncated file has no verdict. @param declared_ext lets a kind
    pick the right name (a RAR in a comic's name is a .cbr)."""
    out = []
    found = _core_identify(path)
    if found:
        out.append(found)
    for fn in _identify_hooks():
        try:
            r = fn(path, declared_ext)
        except Exception:
            r = None                                 # one module's bug is no verdict
        if r:
            out.append(Ident(r[0], r[1], frozenset(r[2]) | ({r[1]} if r[1] else set())))
    return out


def _identify_hooks():
    return [fn for spec in list(_MEDIA_TYPES.values()) for fn in spec.get('identify') or ()]


def mislabeled(path: str, declared_ext: str):
    """! @brief The content's Ident when its extension contradicts it, else None (the name
    fits a match, or nothing could tell)."""
    found = identify(path, declared_ext)
    d = (declared_ext or '').lower()
    if not found or any(d in f.exts for f in found):
        return None
    return found[0]


def sniff_ext(path: str) -> str | None:
    """! @brief The supported extension the file's first bytes say it is, or None.
    Used when an upload's extension is unknown or wrong.
    """
    ext = _sniff_signature(path)
    if ext == '.mp3' and _starts_with(path, b'ID3'):
        # an ID3 tag sits in front of the sound: a FLAC or an AAC stream can carry one
        return next((f.ext for f in identify(path) if f.ext), ext)
    return ext


def _starts_with(path, magic):
    try:
        with open(path, 'rb') as f:
            return f.read(len(magic)) == magic
    except OSError:
        return False


def _sniff_signature(path: str) -> str | None:
    """! @brief The extension the first bytes' signature names (sniff_ext's table)."""
    try:
        with open(path, 'rb') as f:
            head = f.read(64)
    except Exception:
        return None
    if len(head) < 4:
        return None

    if head[:3] == b'\xff\xd8\xff':                      return '.jpg'
    if head[:8] == b'\x89PNG\r\n\x1a\n':                 return '.png'
    if head[:6] in (b'GIF87a', b'GIF89a'):               return '.gif'
    if head[:2] == b'BM':                                return '.bmp'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':    return '.webp'
    if head[:2] == b'\xff\x0a' or head[:12] == \
       b'\x00\x00\x00\x0cJXL \x0d\x0a\x87\x0a':          return '.jxl'
    # AVIF and HEIF share MP4's 'ftyp' box; the brands tell them apart (an AVIF may
    # carry the generic mif1 major brand with avif among its compatible brands)
    brands = _ftyp_brands(head)
    if AVIF_BRANDS & set(brands):                        return '.avif'
    if head[4:8] == b'ftyp' and head[8:12] in HEIF_BRANDS: return '.heic'
    if head[4:8] == b'ftyp':                             return '.mp4'
    if head[:4] == b'\x1a\x45\xdf\xa3':                  return '.mkv'  # also .webm
    if head[:4] == b'RIFF' and head[8:12] == b'AVI ':    return '.avi'
    if head[:3] == b'FLV':                               return '.flv'
    if head[:3] == b'ID3' or head[:2] in (b'\xff\xfb', b'\xff\xf3',
                                          b'\xff\xf2'):  return '.mp3'
    if head[:4] == b'fLaC':                              return '.flac'
    if head[:4] == b'OggS':                              return '.ogg'
    if head[:4] == b'RIFF' and head[8:12] == b'WAVE':    return '.wav'
    if head[:4] == b'FORM':                              return '.aiff'
    if head[:5] == b'%PDF-':                             return '.pdf'
    return None

# Extensions the magic bytes can't tell apart: never 'corrected'.
_EXT_ALIASES = [
    {'.jpg', '.jpeg'},
    {'.aiff', '.aif'},
    {'.mkv', '.webm'},  # Matroska
    {'.mp4', '.m4v', '.mov', '.m4a', '.m4p'},  # ISO-BMFF
    {'.ogg', '.oga', '.opus', '.ogv'},  # Ogg
    {'.png', '.apng'},  # APNG is a PNG
    {'.heic', '.heif', '.hif'},  # HEIF
]

def ext_matches(declared: str, sniffed: str) -> bool:
    """! @brief True when two extensions describe the same format (aliases count)."""
    d, s = (declared or '').lower(), (sniffed or '').lower()
    if d == s:
        return True
    return any(d in grp and s in grp for grp in _EXT_ALIASES)

def reconcile_ext(path: str, filename: str):
    """! @brief Check a filename's extension against the file's content.
    @return (filename, sniffed_ext, status): "ok" (unchanged), "corrected" (the
            filename carries the real extension) or "unknown" (no signature
            matched; the caller decides). Never renames, never raises.
    """
    declared = _ext(filename)
    sniffed = sniff_ext(path)
    if sniffed is None:
        return filename, None, 'unknown'
    if declared and ext_matches(declared, sniffed):
        return filename, sniffed, 'ok'
    base = os.path.splitext(filename)[0] if declared else filename
    return (base or 'upload') + sniffed, sniffed, 'corrected'

def stream_manifest_files(manifest_path: str) -> list[str]:
    """! @brief The file names a separate-streams manifest lists (the picture stream and
    every part), or [] when the file is not such a manifest."""
    try:
        with open(manifest_path, encoding="utf-8") as f:
            text = f.read(1 << 20)
    except (OSError, UnicodeDecodeError):
        return []
    if not any(t in text for t in STREAM_MANIFEST_TAGS):
        return []
    names = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith('#'):
            if line.startswith('#EXT-X-SESSION-DATA') and 'com.github.yggdrasil75.cim.' not in line:
                continue                      # someone else's data
            names += _STREAM_URI.findall(line)
        else:
            names.append(line)
    return [n for n in names if n and '/' not in n and '\\' not in n]


def stream_part_suffixes(primary_path: str) -> list[str]:
    """! @brief For a video stored as separate streams, what follows its stem in the names
    of its manifest and parts (".m3u8", " - english.aac", ".timestamps.txt"); [] otherwise."""
    if _ext(primary_path) not in STREAM_EXTS:
        return []
    base = os.path.splitext(primary_path)[0]
    stem = os.path.basename(base)
    own = os.path.basename(primary_path)
    out = [STREAM_MANIFEST_EXT] if os.path.exists(base + STREAM_MANIFEST_EXT) else []
    for n in stream_manifest_files(base + STREAM_MANIFEST_EXT):
        if n != own and n.startswith(stem) and len(n) > len(stem):
            out.append(n[len(stem):])
    return out


def is_stream_part(path: str) -> bool:
    """! @brief True for a file that is a part of a video stored as separate streams (an
    audio or subtitle track beside Movie.avc): never a library item of its own."""
    d, name = os.path.split(path)
    for m in re.finditer(r' - |\.', name):
        stem = name[:m.start()]
        if not stem:
            continue
        man = os.path.join(d, stem + STREAM_MANIFEST_EXT)
        if os.path.exists(man) and name in stream_manifest_files(man) \
                and not any(name == stem + e for e in STREAM_EXTS):
            return True
    return False


def related_exts(primary_path: str) -> list[str]:
    """! @brief Extensions that move and delete with an asset: its own plus the sidecars,
    and for a video stored as separate streams its manifest and parts (as the suffixes
    after its stem)."""
    exts = {_ext(primary_path)} | set(SIDECAR_EXTS) | {'.jxl'} | set(stream_part_suffixes(primary_path))
    return [e for e in exts if e]

def _have(tool: str) -> bool:
    return shutil.which(tool) is not None


# -- calibre ----------------------------------------------------------------------
_CALIBRE_RUNNER = (
    "import runpy, sys\n"
    "script, own_local = sys.argv[1], sys.argv[2] == '1'\n"
    "sys.path[:] = [p for p in sys.path if 'site-packages' not in p and"
    " (own_local or not (p.startswith('/usr/local/') and 'dist-packages' in p))]\n"
    "sys.argv = [script] + sys.argv[3:]\n"
    "runpy.run_path(script, run_name='__main__')\n")
_PY_ENV_DROP = ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'PYTHONUSERBASE', 'VIRTUAL_ENV',
                'PYTHONSAFEPATH')


def _script_python(path: str) -> str | None:
    """! @brief The interpreter a Python script's #! line names (resolved on the system
    PATH, never a venv's), or None for anything that isn't a Python script."""
    try:
        with open(path, 'rb') as f:
            first = f.readline(200).decode('utf-8', 'replace').strip()
    except OSError:
        return None
    if not first.startswith('#!') or 'python' not in first:
        return None
    parts = first[2:].split()
    if not parts:
        return None
    if os.path.basename(parts[0]) == 'env' and len(parts) > 1:
        return shutil.which(parts[1], path=os.defpath)
    return parts[0] if os.path.exists(parts[0]) else None


def calibre_command(tool: str, *args: str) -> tuple[list[str], dict]:
    """! @brief (argv, env) that run a calibre tool (ebook-convert, ebook-meta) isolated
    from the app's own Python packages. @throws FileNotFoundError when it isn't installed."""
    exe = shutil.which(tool)
    if not exe:
        raise FileNotFoundError(f"{tool} not installed")
    env = {k: v for k, v in os.environ.items() if k not in _PY_ENV_DROP}
    env['PYTHONNOUSERSITE'] = '1'
    venv = os.environ.get('VIRTUAL_ENV')
    if venv:                                   # the venv's bin dir off PATH too
        env['PATH'] = os.pathsep.join(p for p in env.get('PATH', '').split(os.pathsep)
                                      if not p.startswith(venv))
    real = os.path.realpath(exe)
    py = _script_python(real)
    if py is None:
        return [exe, *args], env
    own_local = '1' if real.startswith('/usr/local/') else '0'
    return [py, '-I', '-c', _CALIBRE_RUNNER, real, own_local, *args], env

def video_poster_frame(path: str, seek: float = 1.0) -> np.ndarray | None:
    """! @brief One representative frame of a video as RGB uint8 (like read_jxl).
    @param seek  seconds in, to skip a black lead-in (first frame if past the end).
    @return the frame, or None when ffmpeg is missing or decoding fails.
    """
    if cv2 is None or not _have('ffmpeg'):
        return None

    def _grab(ss: float) -> np.ndarray | None:
        cmd = ['ffmpeg', '-loglevel', 'error']
        if ss > 0:
            cmd += ['-ss', f'{ss:.3f}']
        cmd += ['-i', path, '-frames:v', '1', '-f', 'image2pipe',
                '-vcodec', 'png', '-']
        try:
            out = subprocess.run(cmd, capture_output=True, timeout=60).stdout
        except Exception:
            return None
        if not out:
            return None
        arr = np.frombuffer(out, np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is None:
            return None
        return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)

    frame = _grab(seek)
    if frame is None:
        frame = _grab(0.0)
    return frame

def video_frame_at(path: str, ts: float, max_dim: int = 512) -> np.ndarray | None:
    """! @brief One RGB frame at `ts` seconds, long edge at most `max_dim`; None on failure."""
    if cv2 is None or not _have('ffmpeg'):
        return None
    cmd = ['ffmpeg', '-loglevel', 'error']
    if ts > 0:
        cmd += ['-ss', f'{ts:.3f}']
    cmd += ['-i', path, '-frames:v', '1',
            '-vf', f'scale=w={max_dim}:h={max_dim}:force_original_aspect_ratio=decrease',
            '-f', 'image2pipe', '-vcodec', 'png', '-']
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=60).stdout
    except Exception:
        return None
    if not out:
        return None
    bgr = cv2.imdecode(np.frombuffer(out, np.uint8), cv2.IMREAD_COLOR)
    if bgr is None:
        return None
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)

def video_probe(path: str) -> dict | None:
    """! @brief ffprobe a video.
    @return {duration, width, height, fps, nb_frames, codec} (nb_frames may be None),
            or None on failure.
    """
    if not _have('ffprobe'):
        return None
    cmd = ['ffprobe', '-v', 'error', '-select_streams', 'v:0',
           '-show_entries',
           'stream=width,height,avg_frame_rate,nb_frames,codec_name:format=duration',
           '-of', 'json', path]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=30, text=True).stdout
        j = json.loads(out or '{}')
    except Exception:
        return None
    st = (j.get('streams') or [{}])[0]
    fmt = j.get('format') or {}
    def _num(v):
        try: return float(v)
        except Exception: return None
    fps = None
    afr = st.get('avg_frame_rate') or '0/0'
    try:
        n, d = afr.split('/')
        fps = (float(n) / float(d)) if float(d) else None
    except Exception:
        fps = None
    return {
        'duration': _num(fmt.get('duration')),
        'width': st.get('width'),
        'height': st.get('height'),
        'fps': fps,
        'nb_frames': int(st['nb_frames']) if str(st.get('nb_frames','')).isdigit() else None,
        'codec': st.get('codec_name'),
    }

def video_spherical(path: str) -> dict | None:
    """! @brief The Spherical Video metadata of a file (Google's V1 `uuid` RDF box or the
    V2 `sv3d` box; what cameras, YouTube and the spatialmedia tool write), read
    through ffprobe's "Spherical Mapping" side data.
    @return {"projection": "equirectangular" | "cubemap" | "equirectangular tile" | ...,
             "yaw", "pitch", "roll"} or None when the file carries none (or no ffprobe)."""
    if not _have('ffprobe'):
        return None
    cmd = ['ffprobe', '-v', 'error', '-select_streams', 'v:0',
           '-show_entries', 'stream_side_data_list', '-of', 'json', path]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=30, text=True).stdout
        j = json.loads(out or '{}')
    except Exception:
        return None
    for st in j.get('streams') or []:
        for sd in st.get('side_data_list') or []:
            if str(sd.get('side_data_type') or '').lower() == 'spherical mapping':
                def _f(k):
                    try:
                        return float(sd.get(k) or 0)
                    except (TypeError, ValueError):
                        return 0.0
                return {"projection": str(sd.get('projection') or 'equirectangular').lower(),
                        "yaw": _f('yaw'), "pitch": _f('pitch'), "roll": _f('roll')}
    return None

def video_sample_frames(path: str, n: int = 8, max_dim: int = 256) -> "list[np.ndarray]":
    """! @brief Up to `n` evenly spaced RGB frames (ends skipped); [] on failure."""
    n = max(2, min(int(n), 32))
    meta = video_probe(path)
    dur = (meta or {}).get('duration') or 0
    frames = []
    if dur <= 0:
        f = video_poster_frame(path)
        return [f] if f is not None else []
    for k in range(n):
        ts = dur * (k + 0.5) / n
        f = video_frame_at(path, ts, max_dim=max_dim)
        if f is not None:
            frames.append(f)
    return frames

## @brief rawpy postprocess() options used when none are given: camera white
# balance, 16 bits, no auto brightness.
RAW_DEFAULT_OPTIONS = {'use_camera_wb': True, 'output_bps': 16, 'no_auto_bright': True}


def develop_raw(raw_path: str, out_png_path: str, options=None) -> bool:
    """! @brief Develop a raw with rawpy into a PNG (16-bit RGB unless `options` say
    otherwise), Rec.709-like curve.
    @param options  rawpy postprocess() options (the encoding module passes the
                    Settings > Media ones); None = RAW_DEFAULT_OPTIONS.
    @return True on success. Never raises.
    """
    if not _HAVE_RAWPY or cv2 is None:
        return False
    try:
        with rawpy.imread(raw_path) as raw:
            rgb = raw.postprocess(gamma=(2.222, 4.5),
                                  **(RAW_DEFAULT_OPTIONS if options is None else options))
        # cv2 writes 16-bit RGB PNGs (Pillow can't); it wants BGR.
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        return bool(cv2.imwrite(out_png_path, bgr))
    except Exception:
        return False

def raw_error(path: str) -> str:
    """! @brief Why rawpy can't read a camera raw ("" when it can)."""
    if not _HAVE_RAWPY:
        return "rawpy not installed"
    try:
        with rawpy.imread(path) as raw:
            raw.postprocess(half_size=True)
        return ""
    except Exception as e:
        why = e.args[0] if e.args else e
        return "%s: %s" % (type(e).__name__, why.decode("utf-8", "replace") if isinstance(why, bytes) else why)

def decode_raw(path: str):
    """! @brief A camera raw as 8-bit RGB for display and indexing (rawpy half-size
    develop, camera white balance): a raw found on disk is shown in place.
    @return the (h, w, 3) uint8 array, or None without rawpy or on failure. Never raises.
    """
    if not _HAVE_RAWPY:
        return None
    try:
        with rawpy.imread(path) as raw:
            return raw.postprocess(use_camera_wb=True, half_size=True, output_bps=8)
    except Exception:
        return None

def png_insert_chunks(png_path: str, chunks) -> None:
    """! @brief Insert (type, data) chunks right after a PNG's IHDR."""
    with open(png_path, 'rb') as f:
        data = f.read()
    if data[:8] != b'\x89PNG\r\n\x1a\n' or data[12:16] != b'IHDR':
        return
    ihdr_end = 8 + 8 + struct.unpack('>I', data[8:12])[0] + 4
    extra = b''.join(struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
                     for t, d in chunks)
    with open(png_path, 'wb') as f:
        f.write(data[:ihdr_end] + extra + data[ihdr_end:])

def develop_heif(heif_path: str, out_png_path: str) -> bool:
    """! @brief Decode a HEIF still to PNG: 16-bit for HDR sources, ICC profile kept.
    @return False when pillow-heif is missing or decoding fails. Never raises.
    """
    if not _HAVE_PILLOW_HEIF or cv2 is None:
        return False
    try:
        hf = pillow_heif.open_heif(heif_path, convert_hdr_to_8bit=False)
        arr = np.asarray(hf)
        if arr.ndim == 3 and arr.shape[2] == 4:
            bgr = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGRA)
        elif arr.ndim == 3:
            bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        else:
            bgr = arr
        if not cv2.imwrite(out_png_path, bgr):
            return False
        icc = (hf.info or {}).get("icc_profile")
        if icc:
            png_insert_chunks(out_png_path, [(b'iCCP', b'ICC profile\x00\x00' + zlib.compress(icc))])
        return True
    except Exception:
        return False

def video_duration(path: str) -> float | None:
    """! @brief Duration in seconds via ffprobe, or None."""
    if not _have('ffprobe'):
        return None
    try:
        out = subprocess.run(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=nw=1:nk=1', path],
            capture_output=True, text=True, timeout=30).stdout.strip()
        return float(out) if out else None
    except Exception:
        return None

def __getattr__(name):
    """! @brief Module-level names that change as modules register media kinds."""
    if name in ("UPLOAD_EXTS",):
        return UPLOAD_EXTS_now()
    if name in ("LIBRARY_EXTS",):
        return LIBRARY_EXTS_now()
    if name == "BOOK_EXTS":
        return _MEDIA_TYPES.get("book", {}).get("exts", set())
    if name == "UNAMBIGUOUS_BOOK_EXTS":
        return _MEDIA_TYPES.get("book", {}).get("unambiguous_exts", set())
    if name == "UPLOADABLE_BOOK_EXTS":
        return _MEDIA_TYPES.get("book", {}).get("uploadable_exts", set())
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")