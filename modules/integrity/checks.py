"""! @file
@brief Pure helpers of the integrity module: the scheduler rule, a throttled
hash, the sidecar parse check, a video probe, the issue severity order and the
rules the media-tree walk sorts stray files by (leftovers, orphan sidecars,
reason codes and what auto purge may touch).
Nothing here touches the app; module.py wires them to the DB and the host.
"""
import hashlib
import os
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET

## @brief Issue kinds, most severe first: a file keeps only its worst open issue.
KINDS = ("missing", "corrupt", "invalid", "sidecar", "decode", "invalid_row")
## @brief Seconds between two cheap-pass ticks of one cycle (the pool stays free for others).
CHEAP_TICK_GAP = 2.0
## @brief Read size of the throttled hash.
CHUNK = 1 << 20


def severity(kind):
    """! @brief Rank of an issue kind: 0 is the worst; unknown kinds rank last."""
    try:
        return KINDS.index(kind)
    except ValueError:
        return len(KINDS)


def plan_tick(now, st, cfg, idle, tier_busy=False, running=False):
    """! @brief What the worker should run now.
    @param st         {"cheap_cursor", "cheap_started", "cheap_tick", "deep_cursor",
                      "deep_started"}: a cursor of None means no cycle is in progress
                      ("" is a cycle at its start); *_started are epochs (0 = never).
    @param cfg        {"enabled", "cheap_minutes", "deep_enabled", "deep_days"}.
    @param idle       the server has been quiet long enough for the deep pass.
    @param tier_busy  a storage-tier rebalance is moving files (the deep pass waits).
    @param running    a pass is already running.
    @return (pass, new_cycle): pass is "cheap", "deep" or None; new_cycle is True
            when the pass starts a fresh cycle (reset its cursor and start time).
    """
    if running or not cfg.get("enabled"):
        return None, False
    if st.get("cheap_cursor") is not None:
        if now - float(st.get("cheap_tick") or 0) >= CHEAP_TICK_GAP:
            return "cheap", False
    elif now - float(st.get("cheap_started") or 0) >= max(1.0, float(cfg.get("cheap_minutes") or 60)) * 60:
        return "cheap", True
    if cfg.get("deep_enabled") and idle and not tier_busy:
        if st.get("deep_cursor") is not None:
            return "deep", False
        if now - float(st.get("deep_started") or 0) >= max(0.01, float(cfg.get("deep_days") or 30)) * 86400:
            return "deep", True
    return None, False


def hash_file(path, mb_per_s=0.0, abort=None, sleep=time.sleep):
    """! @brief SHA-256 of a file, read at most `mb_per_s` MB/s (0 = unthrottled).
    @param abort  fn() -> True to stop early (checked between chunks).
    @return the hex digest, or None when aborted.
    """
    h = hashlib.sha256()
    rate = float(mb_per_s or 0) * 1e6
    t0, done = time.monotonic(), 0
    with open(path, "rb") as f:
        while True:
            buf = f.read(CHUNK)
            if not buf:
                break
            h.update(buf)
            done += len(buf)
            if abort is not None and abort():
                return None
            if rate > 0:
                ahead = done / rate - (time.monotonic() - t0)
                if ahead > 0:
                    sleep(ahead)
    return h.hexdigest()


def sidecar_path(path):
    """! @brief The .xmp sidecar beside a library file."""
    return os.path.splitext(path)[0] + ".xmp"


def sidecar_error(path):
    """! @brief Parse an XMP sidecar as XML.
    @return '' when it parses (or does not exist), else the parser's message.
    """
    if not os.path.exists(path):
        return ""
    try:
        ET.parse(path)
    except ET.ParseError as e:
        return "XML parse error: %s" % e
    except OSError as e:
        return "unreadable: %s" % e
    return ""


def video_error(path, timeout=60):
    """! @brief ffprobe a video's container and first video stream.
    @return '' when it probes cleanly (or ffprobe is not installed), else the error.
    """
    if shutil.which("ffprobe") is None:
        return ""
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0",
           "-show_entries", "stream=codec_name:format=duration", "-of", "csv=p=0", path]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "ffprobe timed out"
    except OSError as e:
        return "ffprobe failed: %s" % e
    if p.returncode != 0:
        return "ffprobe: " + ((p.stderr or "").strip().splitlines() or ["exit %d" % p.returncode])[0][:300]
    if not (p.stdout or "").strip():
        return "ffprobe found no video stream"
    return ""


def missing_detail(path):
    """! @brief Why a library path does not open: a dangling tier link names its target."""
    if os.path.islink(path):
        try:
            return "broken link to %s (storage tier offline?)" % os.readlink(path)
        except OSError:
            return "broken link"
    return "file not found"


def entry_gone(path, media_dir):
    """! @brief A library path that no longer exists at all (deleted, or its folder moved
    or renamed outside the app), as opposed to one that is only unreachable: a dangling
    tier link (lexists) or a library that is not mounted right now (no media_dir)."""
    return os.path.isdir(media_dir) and not os.path.lexists(path)


def sidecar_needs_index(side_mtime, row_mtime, seen_side_mtime, last_sync):
    """! @brief The sidecar changed outside the app since we last saw it.
    @param seen_side_mtime  the sidecar mtime recorded at the last check or in-app
                            write, or None for a file not seen yet.
    @param last_sync        epoch of the last Sync: a sidecar older than it was read then.
    @note A file seen for the first time only records its baseline: in-app edits
          make most sidecars newer than their row, so "newer than the row" alone
          would re-index nearly the whole library on the first cycle.
    """
    if not side_mtime or seen_side_mtime is None or side_mtime <= float(last_sync or 0):
        return False
    return side_mtime - float(seen_side_mtime) >= 0.01 and side_mtime > float(row_mtime or 0)


## @brief Endings of partial downloads, temp files and editor / torrent leftovers.
TEMP_SUFFIXES = (".part", ".partial", ".crdownload", ".download", ".opdownload", ".filepart",
                 ".tmp", ".temp", ".!qb", ".!ut", ".dtapart", ".swp")
## @brief Starts of Office / editor lock and temp files.
TEMP_PREFIXES = ("~$", "~lock.")
## @brief Extensions the walk ignores: notes, checksums, other tools' sidecars and data
# files that are no media and nothing to report.
BENIGN_EXTS = {".json", ".txt", ".log", ".ini", ".nfo", ".md5", ".sfv", ".sha1", ".sha256",
               ".url", ".lnk", ".xml", ".db", ".db-wal", ".db-shm", ".db-journal",
               ".pp3", ".dop", ".on1", ".aae", ".thm",
               # rips and downloads: cue sheets, rip / AccurateRip logs, checksums, playlists
               ".cue", ".accurip", ".ffp", ".toc", ".st5", ".crc", ".sha512", ".md5sum",
               ".m3u", ".m3u8", ".pls", ".xspf", ".wpl", ".asx",
               ".srr", ".sfk", ".bak"}
## @brief Extensions of module kinds (books) whose content the walk checks against the
# name: their format always opens with its signature, so other bytes there mean another
# format (an EPUB named .pdf). Not .txt / .html (any text), not audio (an ID3 tag can sit
# in front of a FLAC), not comic archives (an EPUB-packed comic is a valid .cbz).
SIGNED_MODULE_EXTS = {".pdf", ".epub"}
## @brief Reason codes auto purge may act on (anything else is report + manual purge).
AUTO_PURGE_CODES = ("temp", "zero_byte")
## @brief Days a file must be untouched before auto purge takes it.
AUTO_PURGE_DAYS = 7
## @brief Human labels of the reason codes (the issue detail starts with the code).
REASONS = {"unsupported": "unsupported extension", "zero_byte": "zero-byte file",
           "mislabeled": "extension contradicts content", "undecodable": "does not decode",
           "temp": "partial / temporary leftover", "orphan_sidecar": "orphan sidecar",
           "no_decoder": "no decoder installed", "not_library": "not a library kind any more",
           "bad_dims": "impossible dimensions", "read_error": "could not be read (drive / I/O)"}

## @brief Error text of a check that failed because of the drive or the moment, not the
# file: an unplugged / sleeping drive, a busy or locked file, a timeout, low memory.
TRANSIENT_MARKS = ("input/output error", "i/o error", "no such file", "no such device",
                   "not connected", "stale file handle", "timed out", "timeout",
                   "temporarily unavailable", "resource busy", "device or resource busy",
                   "being used by another process", "permission denied", "access is denied",
                   "interrupted", "cannot allocate memory", "out of memory", "memoryerror",
                   "was killed", "failed to start", "database is locked", "read error")


def is_transient(text):
    """! @brief The error text points at the drive or the moment (see TRANSIENT_MARKS)."""
    low = str(text or "").lower()
    return any(m in low for m in TRANSIENT_MARKS)


def read_error(path, limit=4096):
    """! @brief Can the file's bytes be read at all? Reads its first and last `limit` bytes
    (one 4 KiB block each: enough to hit an unplugged / failing drive).
    @return '' when they read, else the OS error (drive unplugged, I/O error, locked).
    A file that reads but does not decode is damaged; one that does not read is not
    known to be anything yet."""
    try:
        with open(path, "rb") as f:
            f.read(limit)
            size = os.fstat(f.fileno()).st_size
            if size > limit:
                f.seek(max(limit, size - limit))
                f.read(limit)
    except OSError as e:
        return "%s: %s" % (type(e).__name__, e)
    return ""


## @brief How the Review tab groups open issues, in display order: key, color, the bulk
# actions it offers ("fix" = it has a Fix). Labels and texts are in locales/<lang>.json
# under "integrity.category.<key>.". Purge is only offered where nothing worth keeping
# is lost by it.
CATEGORIES = (
    {"key": "damaged",     "cls": "text-red-300",   "actions": ("recheck", "dismiss")},
    {"key": "changed",     "cls": "text-red-300",   "actions": ("fix", "recheck")},
    {"key": "sidecar",     "cls": "text-red-300",   "actions": ("fix", "recheck", "dismiss")},
    {"key": "read_error",  "cls": "text-sky-300",   "actions": ("recheck", "dismiss")},
    {"key": "missing",     "cls": "text-amber-300", "actions": ("recheck", "purge")},
    {"key": "empty",       "cls": "text-gray-300",  "actions": ("purge", "recheck", "dismiss")},
    {"key": "bad_row",     "cls": "text-amber-300", "actions": ("fix", "recheck", "dismiss")},
    {"key": "mislabeled",  "cls": "text-amber-300", "actions": ("fix", "recheck", "dismiss")},
    {"key": "leftover",    "cls": "text-gray-300",  "actions": ("fix", "recheck", "dismiss")},
    {"key": "unsupported", "cls": "text-gray-300",  "actions": ("fix", "dismiss", "purge")},
    {"key": "other",       "cls": "text-gray-300",  "actions": ("recheck", "dismiss")},
)
CATEGORY_KEYS = tuple(c["key"] for c in CATEGORIES)


def category(kind, text):
    """! @brief The settings-tab group of an issue (a key of CATEGORIES)."""
    code = reason_code(text)
    if kind == "missing":
        return "missing"
    if kind == "corrupt":
        return "changed"
    if code == "read_error":
        return "read_error"
    if kind == "sidecar":
        # sidecar_error says "unreadable: <OSError>" when the .xmp could not be opened
        return "read_error" if str(text or "").startswith("unreadable:") else "sidecar"
    if code == "zero_byte":
        return "empty"
    if code == "temp":
        return "leftover"
    if code == "undecodable" or kind == "decode":
        # recorded before read errors had their own code: a timeout or I/O error is no damage
        return "read_error" if is_transient(text) else "damaged"
    if code == "bad_dims":
        return "bad_row"
    if code == "mislabeled":
        return code
    if code in ("unsupported", "no_decoder", "not_library"):
        return "unsupported"
    return "other"


def category_actions(cat):
    """! @brief The bulk actions a category offers."""
    for c in CATEGORIES:
        if c["key"] == cat:
            return c["actions"]
    return ()


def temp_reason(name):
    """! @brief Why a file name looks like a partial download / temp leftover, or ''."""
    low = name.lower()
    for p in TEMP_PREFIXES:
        if low.startswith(p):
            return "temporary file (%s...)" % p
    for s in TEMP_SUFFIXES:
        if low.endswith(s):
            return "partial / temporary file (%s)" % s
    return ""


def is_orphan_sidecar(name, siblings, sidecar_exts=(".xmp", ".txt", ".tracks.json")):
    """! @brief An .xmp no file in its folder belongs to.
    @param siblings  every name in the same folder.
    @note Owners are matched by stem (IMG_1.xmp -> IMG_1.jpg) and by full name
          (IMG_1.jpg.xmp -> IMG_1.jpg); another sidecar never counts as an owner.
    """
    stem = os.path.splitext(name)[0]
    for other in siblings:
        if other == name or other.lower().endswith(tuple(sidecar_exts)):
            continue
        if other == stem or os.path.splitext(other)[0] == stem:
            return False
    return True


def detail(code, text):
    """! @brief An issue detail carrying its reason code: "code: text"."""
    return "%s: %s" % (code, text)


def reason_code(text):
    """! @brief The reason code an issue detail starts with ('' when none)."""
    head = str(text or "").split(":", 1)[0].strip()
    return head if head in REASONS else ""


def auto_purge_ok(code, mtime, now, days=AUTO_PURGE_DAYS):
    """! @brief Auto purge may take this: a leftover kind nobody wants, untouched for `days`."""
    return code in AUTO_PURGE_CODES and now - float(mtime or 0) >= days * 86400