"""! @file
@brief Tiered storage: library files move between drives by speed and value.

A tiered file is a symlink at its usual rel_path pointing at
<tier>/cim-objects/<aa>/<DocumentID><ext>; everything that opens it follows
the link. Each tier has a path, a share of the library (ratio) and a read
speed; what a tier takes is capped by its share and by the free space on its
disk, and the share a disk can't take goes to the tiers with room. The tiers
fill fastest first; files a module ranks higher go first (its priority hook,
register_priority), then:
  1. files that are looked at (pictures, books, the files beside them), fewest bytes
     per view first: a picture's size, a book's bytes per page (its module's
     media_types.tier_hints) - small pictures and text books on the fastest tier,
     larger pictures and comics on the next;
  2. then streamed files, densest (highest bitrate) first: videos (bitrate from the
     indexed duration) and any kind whose module gives one through
     media_types.tier_hints (songs). A UHD Blu-ray rip lands on a faster tier
     than a DVD rip, a FLAC album ahead of MP3s.
No file takes more than MAX_FILE_SHARE of a tier: one Blu-ray never fills the
NVMe, it goes to a slower tier instead (even one slower than its bitrate wants).
A hysteresis margin stops small imbalances from moving files.
Modules put files of their own under media/ on the tiers too (register_storage): browser
video copies are placed as videos, database backups on the slowest tier.

Which library path an object belongs to is kept in two places: the sidecar's
DocumentID (which names the object) and the tier's manifest, a small SQLite file on
the tier's own disk (<tier>/cim-objects/.manifest.db) that holds every object's
rel_path whatever its kind - music, books, .cue files and files whose sidecar could
not be written included - and survives media/ being lost or full. restore_orphans()
rebuilds lost symlinks from the sidecar, then the manifest, then a sha256 match
against the `files` table. Moves are the job `storage_tiering`, more urgent the fuller
the media/ disk is (priority_for): copy, fsync, verify, swap the symlink, delete the old
copy, throttled to `throttle_mbps` and while the server is idle unless it is urgent. gc_orphans() deletes only objects marked deleted on purpose (a
tombstone in the manifest): an object nothing points at is otherwise a lost file,
kept until it is relinked.
"""

from collections import deque
import os, json, stat, colorsys, time, uuid, shutil, sqlite3, hashlib, threading, logging, tempfile, urllib.parse

try:
    import media_types as mt          # what kind each unindexed file is
except Exception:
    mt = None

from modules.threading import thread_manager

log = logging.getLogger("tiering")
if not log.handlers:
    log.setLevel(logging.INFO)
    try:
        os.makedirs("logs", exist_ok=True)
        _h = logging.FileHandler("logs/tiering.log")
        _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(_h)
    except OSError:
        log.addHandler(logging.StreamHandler())

CFG_FILE   = "tiers_config.json"
OBJECT_DIR = "cim-objects"

DEFAULT_CFG = {
    "enabled": False,
    "tiers": [],  # [{name, path, ratio, speed_mbps}], fastest first
    "video_headroom": 4.0,  # tier MB/s must cover bitrate x headroom
    "hysteresis": 0.05,  # budget deviation tolerated before moving
    "interval_sec": 3600,
    "throttle_mbps": 200,  # copy bandwidth while rebalancing
    "idle_sec": 120,  # seconds of HTTP silence before moving
}

_state = {
    "media_dir": None,
    "db_factory": None,  # fn() -> sqlite3 connection
    "get_last_activity": None,  # fn() -> epoch of the last HTTP request
    "load_stored_cfg": None,  # fn() -> saved config or None
    "store_cfg": None,  # fn(cfg): save config
    "cfg": None,
    "looked": 0.0,
    "files": 0,
    "misplaced": 0,
    "full": False,
    "planned_at": 0.0,
    "at_most": 10,
    "lock": threading.Lock(),
    "run": {  # progress of the current / last rebalance
        "active": False, "phase": "idle", "planned": 0, "done": 0,
        "moved_bytes": 0, "errors": 0, "last_run": None, "cancel": False, "current": None,
    },
}

def _read_legacy_file():
    """! @brief The legacy tiers_config.json, read once to migrate it."""
    try:
        with open(CFG_FILE) as f:
            return json.load(f)
    except Exception:
        return None

def load_cfg():
    """! @brief Tier config from app_config.json; a legacy file is migrated on first read."""
    cfg = dict(DEFAULT_CFG)
    stored = None
    loader = _state.get("load_stored_cfg")
    if loader:
        try:
            stored = loader()
        except Exception:
            stored = None
    migrated_from_legacy = False
    if not stored:
        legacy = _read_legacy_file()
        if legacy:
            stored = legacy
            migrated_from_legacy = True
    if stored:
        cfg.update({k: stored[k] for k in stored if k in DEFAULT_CFG})
    _state["cfg"] = cfg
    if migrated_from_legacy and _state.get("store_cfg"):
        try:
            _state["store_cfg"](cfg)
        except Exception:
            pass
    return cfg

def _sanitize_cfg(cfg):
    """! @brief Coerce a config dict to the known schema."""
    clean = dict(DEFAULT_CFG)
    clean.update({k: cfg[k] for k in cfg if k in DEFAULT_CFG})
    tiers = []
    for t in clean.get("tiers", []):
        try:
            tiers.append({
                "name":       str(t.get("name", "tier")).strip() or "tier",
                "path":       str(t["path"]).strip(),
                "ratio":      max(0.0, float(t.get("ratio", 0))),
                "speed_mbps": max(1.0, float(t.get("speed_mbps", 100))),
            })
        except Exception:
            continue
    clean["tiers"] = [t for t in tiers if t["path"]]
    return clean

def save_cfg(cfg):
    """! @brief Validate and save the tier config (legacy file only when no host store is wired)."""
    clean = _sanitize_cfg(cfg)
    _state["cfg"] = clean
    _status_cache["at"] = 0.0
    storer = _state.get("store_cfg")
    if storer:
        storer(clean)
    else:
        with open(CFG_FILE, "w") as f:
            json.dump(clean, f, indent=2)
    return clean

def _tier_roots(cfg):
    return [os.path.abspath(t["path"]) for t in cfg["tiers"]]

def _object_root(tier_path):
    return os.path.join(os.path.abspath(tier_path), OBJECT_DIR)

def current_tier_of(abs_path, cfg):
    """! @brief Index of the tier holding a library path, or None for an untiered file."""
    if not os.path.islink(abs_path):
        return None
    target = os.path.realpath(abs_path)
    for i, root in enumerate(_tier_roots(cfg)):
        if target.startswith(_object_root(root) + os.sep):
            return i
    return None

def _shared(obj, but=None):
    """! @brief Other library links (from the last scan) that still point at `obj`."""
    media_dir = _state.get("media_dir") or ""
    out = []
    for rel in (_state.get("links") or {}).get(obj, []):
        p = os.path.join(media_dir, rel)
        if p != but and os.path.islink(p) and os.path.realpath(p) == obj:
            out.append(rel)
    return out

def safe_remove(path):
    """! @brief os.remove that also deletes the tier object a symlink points at - unless
    another library link (a copy made with the symlink kept) still uses it; gc_orphans
    removes such an object once nothing points at it."""
    if os.path.islink(path):
        target = os.path.realpath(path)
        try:
            os.remove(path)
        finally:
            cfg = _state["cfg"] or load_cfg()
            for root in _tier_roots(cfg):
                if target.startswith(_object_root(root) + os.sep):
                    if not _shared(target, but=os.path.abspath(path)):
                        try:
                            os.remove(target)
                            forget(target, cfg)
                        except FileNotFoundError:
                            forget(target, cfg)
                        except OSError:
                            discard(target, cfg)   # gc_orphans deletes it later
                    break
        return
    os.remove(path)

_SKIP_DIRS = {OBJECT_DIR, "runs"}  # plus dot dirs and media/branding, as the indexer
_FRESH_SEC = 600  # an unindexed file this new may still be being written


def _unindexed_files(media_dir, cfg, known):
    """! @brief Library files on disk with no `files` row: music, books, comics, PDFs,
    .opf / .cue / covers and anything not indexed yet. Sidecars (.xmp), app data and
    files written in the last _FRESH_SEC are left where they are.
    @return [(rel, kind)]."""
    kind_of = mt.kind if mt is not None else (lambda p: "image")
    tier_roots = {os.path.abspath(_object_root(t["path"])) for t in cfg["tiers"]}
    now = time.time()
    out = []
    for dirpath, dirs, names in os.walk(media_dir):
        if os.path.abspath(dirpath) in tier_roots:
            dirs[:] = []
            continue
        at_root = os.path.abspath(dirpath) == os.path.abspath(media_dir)
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _SKIP_DIRS
                   and not (at_root and d == "branding")]
        reldir = os.path.relpath(dirpath, media_dir).replace(os.sep, "/")
        for n in names:
            low = n.lower()
            if (n.startswith(".") or low.endswith((".xmp", ".part", ".tmp"))
                    or ".tierswap-" in n):
                continue
            rel = n if reldir == "." else reldir + "/" + n
            if rel in known or _media_part(rel) != "library":
                continue
            p = os.path.join(dirpath, n)
            try:
                if os.path.islink(p):
                    if not os.path.exists(p):
                        continue
                elif not os.path.isfile(p) or now - os.stat(p).st_mtime < _FRESH_SEC:
                    continue
            except OSError:
                continue
            try:
                k = kind_of(n)
            except Exception:
                k = "image"
            out.append((rel, k))
    return out


## @brief Placement priority hooks: fn([rel]) -> {rel: number}. Higher goes to a faster
# tier, negative behind the rest; a file a hook leaves out counts 0 from it. The
# priorities of several hooks add up.
_priority_hooks = []


def register_priority(fn):
    """! @brief Let a module rank files for placement (see _priority_hooks). Registering
    the same fn twice is a no-op."""
    if callable(fn) and fn not in _priority_hooks:
        _priority_hooks.append(fn)


## @brief Folders modules keep under media/: {path: {"group", "module", "files"}}.
_STORAGE = {}


def register_storage(path, group, module_id, files=None):
    """! @brief Called through host.register_storage, which see."""
    if group not in ("copies", "originals", "system"):
        raise ValueError(f"unknown storage group {group!r}")
    _STORAGE[path.strip("/")] = {"group": group, "module": module_id, "files": files}


def _storage_of(rel):
    """! @brief The registered folder a path relative to media/ is in, or None."""
    return next((s for path, s in _STORAGE.items() if rel.startswith(path + "/")), None)


def _module_files():
    """! @brief {rel: record} of the files modules let the tiers move; a failing module is
    logged and skipped."""
    out = {}
    for path, s in list(_STORAGE.items()):
        try:
            out.update({r["rel"]: r for r in (s["files"]() if s["files"] else ())})
        except Exception as e:
            log.warning(f"tiering: files of {path}: {e}")
    return out


def _is_module_file(rel):
    """! @brief A tiered file that is no library item: it has no DocumentID and no sidecar."""
    s = _storage_of(rel)
    return bool(s and s["files"])


def _priorities(rels):
    """! @brief {rel: summed priority} from every hook; a failing hook is logged and skipped."""
    out = {}
    for fn in list(_priority_hooks):
        try:
            for rel, v in (fn(rels) or {}).items():
                out[rel] = out.get(rel, 0) + float(v or 0)
        except Exception as e:
            log.warning(f"tiering: priority hook {getattr(fn, '__name__', fn)}: {e}")
    return out


def _collect_files(db, media_dir, cfg):
    """! @brief One record per library file (every kind: images, video, music, books,
    comics, and files on disk the index has no row for): size, bitrate, priority."""
    out = []
    rows = [dict(r) for r in db.execute("SELECT rel_path, media_kind, duration FROM files").fetchall()]
    own = _module_files()
    known = {r["rel_path"] for r in rows} | set(own)
    rows += [{"rel_path": rel, "media_kind": k, "duration": None, "unindexed": True}
             for rel, k in _unindexed_files(media_dir, cfg, known)]
    prio = _priorities([r["rel_path"] for r in rows]) if _priority_hooks else {}
    for r in rows:
        rel = r["rel_path"]
        ap  = os.path.join(media_dir, rel)
        try:
            # Bill the logical size: the symlink's own inode is not the file.
            size = os.stat(ap).st_size
        except OSError:
            continue
        kind = (r["media_kind"] or "image")
        dur  = r["duration"]
        bitrate_mbps = None
        if kind == "video" and dur and dur > 0:
            bitrate_mbps = size * 8 / dur / 1e6
        out.append({
            "rel": rel, "abs": ap, "size": size, "kind": kind,
            "bitrate": bitrate_mbps,
            # what the modules' priority hooks say (0: no opinion)
            "priority": prio.get(rel, 0),
            "cur": current_tier_of(ap, cfg),
            "indexed": not r.get("unindexed"),
            "streamed": kind == "video",
            "view": size,       # bytes to show it once: the whole file, or a page of a book
        })
    # the kinds modules own: a song's bitrate, a book's bytes per page (media_types)
    by_kind = {}
    for f in out:
        if f["kind"] != "video":
            by_kind.setdefault(f["kind"], []).append(f)
    for kind, fs in by_kind.items():
        hints = mt.tier_hints(kind, [f["rel"] for f in fs]) if mt is not None else {}
        for f in fs:
            h = hints.get(f["rel"]) or {}
            if h.get("mbps"):
                f["bitrate"], f["streamed"] = h["mbps"], True
            elif h.get("view_bytes"):
                f["view"] = h["view_bytes"]
    for rel, r in own.items():
        ap = os.path.join(media_dir, rel)
        try:
            size = os.stat(ap).st_size
        except OSError:
            continue
        dur, slowest = r.get("duration"), bool(r.get("slowest"))
        out.append({"rel": rel, "abs": ap, "size": size, "kind": "module",
                    "bitrate": size * 8 / dur / 1e6 if dur else None, "priority": 0,
                    "cur": current_tier_of(ap, cfg), "indexed": False,
                    "streamed": not slowest, "slowest": slowest, "view": size})
    return out

## @brief The largest share of a tier's room one file may take.
MAX_FILE_SHARE = 0.25
## @brief Free space left on a tier's disk when its capacity is worked out.
DISK_RESERVE = 0.05

def _tier_capacity(i, cfg, files):
    """! @brief Bytes tier `i` can hold for the library: what library files use there now
    plus the disk's free space, less DISK_RESERVE of the disk. None when unknown."""
    path = cfg["tiers"][i]["path"]
    try:
        du = shutil.disk_usage(path if os.path.exists(path) else os.path.dirname(path) or ".")
    except OSError:
        return None
    here = sum(f["size"] for f in files if f["cur"] == i)
    return max(0.0, here + du.free - du.total * DISK_RESERVE)

def _budgets(total, ratios, caps):
    """! @brief Bytes each tier should hold: `total` split by ratio. The share a disk can't
    take goes to the tiers that still have room, by their ratios.
    @param caps  what each disk can hold; None when unknown.
    @return one budget per tier; they sum to `total` unless every disk is at its cap."""
    out = [0.0] * len(ratios)
    left = float(total)
    open_ = [i for i, r in enumerate(ratios) if r > 0]
    while open_:
        rsum = sum(ratios[i] for i in open_)
        share = {i: left * ratios[i] / rsum for i in open_}
        capped = [i for i in open_ if caps[i] is not None and share[i] > caps[i]]
        for i in capped or open_:
            out[i] = caps[i] if capped else share[i]
        if not capped:
            break
        left -= sum(out[i] for i in capped)
        open_ = [i for i in open_ if i not in capped]
    return out

def _video_floor_tier(bitrate_mbps, cfg):
    """! @brief The slowest tier fast enough to stream this video."""
    tiers = cfg["tiers"]
    need = (bitrate_mbps or 8.0) * cfg["video_headroom"] / 8.0  # MB/s
    # if even the fastest tier is too slow, use it anyway
    for i in range(len(tiers) - 1, -1, -1):
        if tiers[i]["speed_mbps"] >= need:
            return i
    return 0

def _in_order(moves, held, goal, floor=0.0):
    """! @brief Planned moves so that no tier runs low while it waits for its files: the next
    move always leaves the fullest tier for the emptiest one, media/ first.
    @param held   bytes each tier holds now.
    @param goal   bytes each tier holds once every file is where it belongs.
    @param floor  a move that takes its tier under this share of its goal is left for a
                  later run, unless it is marked `must`."""
    held = list(held)

    def full(i):
        return float("inf") if i is None or goal[i] <= 0 else held[i] / goal[i]
    ways = {}
    for m in moves:
        ways.setdefault((m["from"], m["to"], m.pop("must", True)), deque()).append(m)
    out = []
    while ways:
        way = max(ways, key=lambda w: (full(w[0]), -full(w[1])))
        src, dst, must = way
        m = ways[way].popleft()
        if not ways[way]:
            del ways[way]
        if src is not None:
            if not must and held[src] - m["size"] < goal[src] * floor:
                continue
            held[src] -= m["size"]
        held[dst] += m["size"]
        out.append(m)
    return out

def plan(db=None, aggressive=False, pin_tiered=False):
    """! @brief Plan moves.
    @param aggressive  ignore hysteresis: every file off its target tier moves.
    @param pin_tiered  files already in a tier stay where they are and keep their room;
                       only untiered files (still in media/) are placed, in what is left.
                       Used to empty media/ before the tiers themselves are rebalanced.
    @return (moves [{rel, from, to, size}], tier stats).
    """
    cfg = _state["cfg"] or load_cfg()
    tiers = cfg["tiers"]
    if not cfg["enabled"] or not tiers:
        return [], []
    db = db or _state["db_factory"]()
    media_dir = _state["media_dir"]

    files = _collect_files(db, media_dir, cfg)
    total = sum(f["size"] for f in files) or 1
    budget = _budgets(total, [t["ratio"] for t in tiers],
                      [_tier_capacity(i, cfg, files) for i in range(len(tiers))])
    used   = [0.0] * len(tiers)  # bytes planned per tier
    slowest = len(tiers) - 1

    def fits(t, f):
        return used[t] + f["size"] <= budget[t] and f["size"] <= budget[t] * MAX_FILE_SHARE

    def place(f):
        """! @brief The fastest tier with room for f; none: the slowest (budgets are soft)."""
        t = next((c for c in range(len(tiers)) if fits(c, f)), slowest)
        assign[f["rel"]] = t
        used[t] += f["size"]

    assign = {}  # rel -> target tier
    if pin_tiered:
        for f in files:
            if f["cur"] is not None:
                assign[f["rel"]] = f["cur"]
                used[f["cur"]] += f["size"]
    for f in files:
        if f.get("slowest") and f["rel"] not in assign:
            assign[f["rel"]] = slowest
            used[slowest] += f["size"]
    todo = [f for f in files if f["rel"] not in assign]
    # 1) files that are looked at (pictures, books, ...): higher priority first, then
    #    the fewest bytes per view (a picture's size, a book's bytes per page)
    for f in sorted((f for f in todo if not f["streamed"]), key=lambda f: (-f["priority"], f["view"])):
        place(f)
    # 2) streamed files (videos, songs): higher priority first, then densest (no
    #    bitrate known: by size)
    for v in sorted((f for f in todo if f["streamed"]),
                    key=lambda f: (-f["priority"], -(f["bitrate"] or 0), -f["size"])):
        place(v)

    # 3) compare with where files are, with hysteresis
    hyst = cfg["hysteresis"]
    moves = []
    held = [sum(f["size"] for f in files if f["cur"] == i) for i in range(len(tiers))]
    tier_actual = {}  # tier index -> bytes on disk, walked once per plan (not once per file)
    for f in files:
        tgt, cur = assign[f["rel"]], f["cur"]
        if cur == tgt:
            continue
        # An untiered file is always placed; a tiered one moves only when its tier is
        # meaningfully off budget or too slow for it, or the one it belongs on is short.
        must = True
        if cur is not None and not aggressive and not f.get("slowest"):
            too_slow = (f["streamed"] and cur > _video_floor_tier(f["bitrate"], cfg))
            if cur not in tier_actual:
                tier_actual[cur] = _tier_usage_bytes(cur, cfg)
            actual_used = tier_actual[cur]
            off_budget = actual_used > budget[cur] * (1 + hyst)
            short = held[tgt] < used[tgt] * (1 - hyst)
            if not too_slow and not off_budget and not short and abs(cur - tgt) <= 1:
                continue
            must = too_slow
        moves.append({"rel": f["rel"], "from": cur, "to": tgt, "size": f["size"],
                      "indexed": f["indexed"], "must": must})
    moves = _in_order(moves, held, used, 0.0 if aggressive else 1 - hyst)

    _state.update(files=len(files), misplaced=len(moves), planned_at=time.monotonic())

    stats = []
    for i, t in enumerate(tiers):
        files_n, actual = _walk_usage(_object_root(t["path"]))
        stats.append({
            "name": t["name"], "path": t["path"], "ratio": t["ratio"],
            "speed_mbps": t["speed_mbps"],
            "budget_bytes": int(budget[i]),
            "planned_bytes": int(used[i]),
            "actual_bytes": actual,
            "actual_files": files_n,
        })
    return moves, stats

def _tier_usage_bytes(idx, cfg):
    return _walk_usage(_object_root(cfg["tiers"][idx]["path"]))[1]

def _file_part(rel):
    """! @brief What a file under media/ counts as in the usage: the part it lives in, else for a
    library file its section ("section/<id>"), "sidecars", its media kind or "other"."""
    part = _media_part(rel)
    if part != "library" or mt is None:
        return part
    if rel.lower().endswith(".xmp"):
        return "sidecars"
    sid = mt.library_section(rel)[0]
    if sid:
        return "section/" + sid
    return _file_kind(rel)


def _link_target(link):
    """! @brief The path a link points at, absolute. Windows gives it as \\\\?\\C:\\x or
    \\\\?\\UNC\\server\\x: the prefix is taken off."""
    target = os.readlink(link)
    if target.startswith("\\\\?\\UNC\\"):
        target = "\\\\" + target[8:]
    elif target.startswith("\\\\?\\"):
        target = target[4:]
    return os.path.join(os.path.dirname(link), target)


def _link_key(target, dirs):
    """! @brief A link target or object path in comparable form.
    @param dirs  {folder: its realpath}, filled as it goes: one lookup per folder."""
    d, n = os.path.split(target)
    if d not in dirs:
        dirs[d] = os.path.realpath(d)
    return os.path.normcase(os.path.join(dirs[d], n))


def _manifest_names(root):
    """! @brief {object name: rel_path} of a tier's manifest; {} when it can't be read."""
    try:
        if not os.path.isfile(os.path.join(root, MANIFEST)):
            return {}
        c = _manifest_db(root)
        try:
            return dict(c.execute("SELECT name, rel_path FROM objects WHERE deleted IS NULL"))
        finally:
            c.close()
    except Exception as e:
        log.warning(f"storage usage: manifest of {root}: {e}")
        return {}


def _object_parts(root, links, dirs):
    """! @brief fn(object path) -> its bucket in the usage, for the objects under `root`.
    An object the media/ walk saw no link for may have been moved since: the manifest says
    where its link should be. "unlinked" when that doesn't point at it either."""
    names = _manifest_names(root)
    media_dir = _state["media_dir"] or ""

    def part_of(path):
        n = os.path.basename(path)
        if n.startswith(".") or n.endswith(".part"):
            return "app_other"
        key = _link_key(path, dirs)
        if key in links:
            return links[key]
        rel = names.get(os.path.relpath(path, root).replace(os.sep, "/"))
        if rel:
            link = os.path.join(media_dir, rel)
            try:
                if _link_key(_link_target(link), dirs) == key:
                    return _file_part(rel)
            except OSError:
                pass
        return "unlinked"
    return part_of


def _walk_usage(root, prog=None, part_of=None, parts=None):
    """! @brief (file count, bytes) under root; (0, 0) when missing.
    @param part_of  fn(path) -> bucket, whose totals go to `parts` ({bucket: [files, bytes]}).
    @param prog  a dict whose "files" / "bytes" are kept at the running totals (a
                 measurement in progress, shown while it walks)."""
    count = total = 0
    for dirpath, _, names in os.walk(root):
        for n in names:
            try:
                p = os.path.join(dirpath, n)
                size = os.stat(p).st_size
                total += size
                count += 1
                if part_of is not None:
                    part = parts.setdefault(part_of(p), [0, 0])
                    part[0] += 1
                    part[1] += size
            except OSError:
                pass
        if prog is not None:
            prog["files"], prog["bytes"] = count, total
    return count, total

## @brief The sections the usage is shown in, in order: {id: (English name, color)}. A color is
# a shade of a theme ramp ("role", "shade") with its stock value ("base"), or only a base; a
# palette sets any of them with --cim-storage-<id>.
STORAGE_GROUPS = {
    "files": ("General files", {"base": "#3b82f6"}),
    "library": ("Library", {"role": "danger", "shade": 500, "base": "#ef4444"}),
    "originals": ("Originals", {"role": "ok", "shade": 500, "base": "#22c55e"}),
    "copies": ("Browser copies", {"role": "warn", "shade": 400, "base": "#fbbf24"}),
    "system": ("System", {"role": "gray", "shade": 400, "base": "#9ca3af"}),
    "unknown": ("Uncategorized", {"base": "#a855f7"}),
}

## @brief What the core itself keeps under media/: {id: (English name, group, paths)}.
_CORE_PARTS = {
    "database": ("Database", "system", ("library.db",)),
    "thumbnails": ("Thumbnails", "system", ("thumbs.db", ".thumbs", ".persons", ".profiles")),
    "upload_spool": ("Upload spool", "system", (".upload_spool",)),
    "originals": ("Originals", "originals", (".raws",)),
    "sidecars": ("Sidecars", "system", ()),
    "app_other": ("Other app data", "system", ()),
    "library": ("Library files", "files", ()),
    "other": ("Other files", "unknown", ()),
    "unlinked": ("Not linked", "unknown", ()),
}
_WHITE, _BLACK = "#ffffff", "#000000"
## @brief (color, percent) mixed into a section's color for what is told by its kind.
_KIND_SHADES = {"image": (_WHITE, 25), "video": (_BLACK, 25), "raw": (_BLACK, 50), "library": (_BLACK, 0),
                "other": (_WHITE, 40), "unlinked": (_BLACK, 0), "upload_spool": (_WHITE, 60),
                "sidecars": (_WHITE, 45)}
## @brief The variants the other parts of a section take in turn, by id: ("dark" | "light", percent)
# or ("hue", degrees, lightness, percent), a neighbor of the section's own color.
_VARIANTS = (("dark", 65), ("dark", 35), ("hue", -30, 0.54, 80), ("hue", -25, 0.78, 50), ("light", 30),
             ("hue", 25, 0.55, 60), ("dark", 50), ("light", 50), ("hue", -45, 0.4, 60), ("dark", 18))


def _variant(group, n):
    """! @brief The n-th shade of a section's color, as (color, percent) to mix into it."""
    v = _VARIANTS[n % len(_VARIANTS)]
    if v[0] != "hue":
        return (_BLACK if v[0] == "dark" else _WHITE), v[1]
    base = STORAGE_GROUPS[group][1]["base"]
    h, _l, s = colorsys.rgb_to_hls(*(int(base[i:i + 2], 16) / 255 for i in (1, 3, 5)))
    rgb = colorsys.hls_to_rgb((h + v[1] / 360) % 1, v[2], 1.0 if s > 0.3 else s)
    return "#" + "".join(f"{round(c * 255):02x}" for c in rgb), v[3]


def _shade(pid, group):
    """! @brief A part's shade: its kind's, else its turn among everything the section can hold,
    whether or not a disk holds any, so every disk shows it alike."""
    kind = pid.split("/")[-1]
    if kind in _KIND_SHADES and not pid.startswith(("section/", "module/")):
        return _KIND_SHADES[kind]
    if group == "library":
        peers = ["section/" + s for s in (mt.library_sections() if mt is not None else ())]
    elif group == "system":
        peers = [k for k, p in _CORE_PARTS.items() if p[1] == group] + \
                ["module/" + str(s["module"]) for s in _STORAGE.values() if s["group"] == group]
    else:
        peers = [pid[:-len(kind)] + k for k in (mt._MEDIA_TYPES if mt is not None else ())]
    peers = sorted({p for p in peers if p.split("/")[-1] not in _KIND_SHADES} | {pid})
    return _variant(group, peers.index(pid))


def _part_info(pid):
    """! @brief A part's {group, label, key, shade}. Its id says what it is: "section/<library
    section>", "module/<module>", "copies/<kind>", "originals/<kind>", one of _CORE_PARTS or a
    media kind."""
    head, _, name = pid.partition("/")
    label = (name or head).replace("_", " ").capitalize()
    if head == "section":
        spec = (mt.library_sections() if mt is not None else {}).get(name) or {}
        ns = f"{spec['module_id']}." if spec.get("module_id") else ""
        group, label, key = "library", spec.get("label") or label, f"{ns}library_sections.{name}"
    elif head == "module":
        group, key = "system", f"{name}.module.name"
    elif pid in _CORE_PARTS:
        label, group, _paths = _CORE_PARTS[pid]
        key = f"storage.parts.{pid}"
    elif name:
        group, key = head, f"storage.parts.{name}"
    else:
        known = head in ("image", "video", "raw") or (mt is not None and head in mt._MEDIA_TYPES)
        group, key = "files" if known else "system", f"storage.parts.{head}"
    return {"group": group, "label": label, "key": key, "shade": _shade(pid, group)}


def storage_groups(parts):
    """! @brief A disk's parts by section, as every front end draws them.
    @param parts  [{id, files, bytes}].
    @return [{id, label, key, color, files, bytes, parts: [{id, label, key, shade, files, bytes}]}]:
            sections in STORAGE_GROUPS order, parts biggest first, nothing empty."""
    got = {}
    for p in parts or []:
        if p["bytes"] > 0:
            info = _part_info(p["id"])
            got.setdefault(info["group"], []).append(
                {"id": p["id"], "files": p["files"], "bytes": p["bytes"],
                 **{k: info[k] for k in ("label", "key", "shade")}})
    return [{"id": gid, "label": label, "key": f"storage.groups.{gid}", "color": color,
             "files": sum(p["files"] for p in got[gid]), "bytes": sum(p["bytes"] for p in got[gid]),
             "parts": sorted(got[gid], key=lambda p: -p["bytes"])}
            for gid, (label, color) in STORAGE_GROUPS.items() if gid in got]


def _file_kind(rel):
    """! @brief What a file is by its name: "raw", its media kind, or "other"."""
    if mt is None:
        return "other"
    if mt.is_raw(rel):
        return "raw"
    k = mt.kind(rel)
    if k != "image" or mt.is_library_file(rel):
        return k
    ext = os.path.splitext(rel)[1].lower()
    return next((kind for kind, spec in mt._MEDIA_TYPES.items() if ext in spec["exts"]), "other")


def _media_part(rel):
    """! @brief The part (see _part_info) a path relative to media/ belongs to by where it lives,
    else "library"."""
    s = _storage_of(rel)
    if s:
        return f"module/{s['module']}" if s["group"] == "system" else f"{s['group']}/{_file_kind(rel)}"
    for key, (_label, _group, paths) in _CORE_PARTS.items():
        for pre in paths:
            if rel == pre or rel.startswith(pre + "/") or (not pre.startswith(".") and "/" not in rel
                                                            and rel.startswith(pre)):
                return "originals/" + _file_kind(rel) if key == "originals" else key
    return "app_other" if rel.startswith(".") else "library"


def _is_library_part(pid):
    """! @brief Whether a part is the library's own files (the "library" figure of usage())."""
    return pid in ("sidecars", "other") or _part_info(pid)["group"] in ("files", "library")


def _part_list(parts):
    """! @brief {bucket: [files, bytes]} as [{id, label, files, bytes}], biggest first."""
    return [{"id": k, "label": _part_info(k)["label"], "files": f, "bytes": b}
            for k, (f, b) in sorted(parts.items(), key=lambda kv: -kv[1][1])]


def _drive(path):
    """! @brief {path, total, used, free} of the disk `path` is on (zeros when unknown)."""
    try:
        du = shutil.disk_usage(path)
        return {"path": path, "total": du.total, "used": du.total - du.free, "free": du.free}
    except OSError:
        return {"path": path, "total": 0, "used": 0, "free": 0}


def _media_usage(cfg, parts=None, prog=None, links=None, folders=None):
    """! @brief Files and bytes stored directly in media/ (tier roots inside it excluded).
    @param parts  a dict filled with {bucket: [files, bytes]} (see _file_part).
    @param prog   a dict whose "files" / "bytes" follow the running totals.
    @param links  a dict filled with {object: bucket} for every link met (`folders`: _link_key's cache)."""
    media_dir = _state["media_dir"]
    if not media_dir:
        return 0, 0
    tier_roots = {os.path.abspath(_object_root(t["path"])) for t in cfg["tiers"]}
    count = total = 0
    for dirpath, dirs, names in os.walk(media_dir):
        if os.path.abspath(dirpath) in tier_roots:
            dirs[:] = []
            continue
        reldir = os.path.relpath(dirpath, media_dir).replace(os.sep, "/")
        for n in names:
            p = os.path.join(dirpath, n)
            try:
                # symlinks into tiers cost nothing here
                st = os.lstat(p)
                if stat.S_ISLNK(st.st_mode):
                    if links is not None:
                        links[_link_key(_link_target(p), folders)] = \
                            _file_part(n if reldir == "." else reldir + "/" + n)
                else:
                    total += st.st_size
                    count += 1
                    if parts is not None:
                        part = parts.setdefault(_file_part(n if reldir == "." else reldir + "/" + n), [0, 0])
                        part[0] += 1
                        part[1] += st.st_size
            except OSError:
                pass
        if prog is not None:
            prog["files"], prog["bytes"] = count, total
    return count, total


_usage_cache = {"at": 0.0, "value": None}
_usage_lock = threading.Lock()


## @brief A full measurement walks media/ and every tier's objects (hours on big pools):
# never more often than this, unless space was used / freed (usage_stale).
USAGE_MIN_INTERVAL = 600.0
## @brief How long a measurement waits for live jobs: a rebalance can be one for hours.
MEASURE_WAIT_SECONDS = 60.0
_usage_bg = {"running": False}
## @brief The walk under way, as far as it has got: {"media": {files, bytes}, "parts": {bucket:
# [files, bytes]}, "tiers": [{name, path, files, bytes}]}, or None. Settings -> Storage shows
# it while the first measurement runs instead of a blank pane.
_usage_progress = {"value": None}


def _usage_file():
    """! @brief Where the last measurement is kept across restarts (media/.cim)."""
    return os.path.join(_state.get("media_dir") or ".", ".cim", "storage_usage.json")


def _load_usage_file():
    try:
        with open(_usage_file()) as f:
            v = json.load(f)
        if isinstance(v, dict) and "total" in v:
            _usage_cache.update(at=float(v.get("at") or 0.0), value=v)
    except (OSError, ValueError):
        pass


def _measure_usage():
    """! @brief Walk everything and store the result (cache + file). The slow part."""
    cfg = _state["cfg"] or load_cfg()
    parts = {}
    prog = {"media": {"files": 0, "bytes": 0}, "parts": parts, "tiers": []}
    _usage_progress["value"] = prog
    try:
        return _measure_usage_into(cfg, parts, prog)
    finally:
        _usage_progress["value"] = None


def _measure_usage_into(cfg, parts, prog):
    links, dirs = {}, {}
    m_files, m_bytes = _media_usage(cfg, parts, prog["media"], links, dirs)
    media_dir = _state["media_dir"] or "."
    try:
        media_dev = os.stat(media_dir).st_dev
    except OSError:
        media_dev = None
    tiers, on_media_drive = [], m_bytes
    for t in cfg["tiers"]:
        root = _object_root(t["path"])
        tp = {"name": t["name"], "path": t["path"], "files": 0, "bytes": 0}
        prog["tiers"].append(tp)
        tier_parts = {}
        n, b = _walk_usage(root, tp, _object_parts(root, links, dirs), tier_parts)
        tiers.append({"name": t["name"], "path": t["path"], "files": n, "bytes": b,
                      "parts": _part_list(tier_parts), "drive": _drive(t["path"])})
        try:
            if os.path.exists(root) and os.stat(root).st_dev == media_dev:
                on_media_drive += b
        except OSError:
            pass
    drive = _drive(media_dir)
    tier_bytes = sum(t["bytes"] for t in tiers)
    held = [(k, b) for k, (_f, b) in parts.items()] + [(p["id"], p["bytes"]) for t in tiers for p in t["parts"]]
    v = {"at": time.time(), "total": m_bytes + tier_bytes, "files": m_files + sum(t["files"] for t in tiers),
         "library": sum(b for k, b in held if _is_library_part(k)),
         "parts": _part_list(parts),
         "tiers": tiers, "drive": drive,
         "outside": max(0, drive["used"] - on_media_drive)}
    _usage_cache.update(at=v["at"], value=v)
    try:
        os.makedirs(os.path.dirname(_usage_file()), exist_ok=True)
        tmp = _usage_file() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(v, f)
        os.replace(tmp, _usage_file())
    except OSError:
        pass
    return v


def _refresh_usage_bg():
    """! @brief Measure again in a daemon thread (one at a time)."""
    with _usage_lock:
        if _usage_bg["running"]:
            return
        _usage_bg["running"] = True

    def run():
        try:
            _measure_usage()
        except Exception as e:
            log.error(f"storage usage: {e}")
        finally:
            _usage_bg["running"] = False
    thread_manager.start("storage_usage", run, priority=5, at_most=MEASURE_WAIT_SECONDS)


def _partial_usage():
    """! @brief usage()'s shape from the walk under way (what it has counted so far),
    or all zeros before it starts. "partial": True."""
    prog = _usage_progress["value"] or {"media": {"files": 0, "bytes": 0}, "parts": {}, "tiers": []}
    m = dict(prog["media"])
    parts = {k: list(v) for k, v in prog["parts"].copy().items()}
    tiers = [dict(t) for t in list(prog["tiers"])]
    media_dir = _state.get("media_dir") or "."
    drive = _drive(media_dir)
    tier_bytes = sum(t["bytes"] for t in tiers)
    return {"at": 0.0, "total": m["bytes"] + tier_bytes, "files": m["files"] + sum(t["files"] for t in tiers),
            "library": sum(b for k, (_f, b) in parts.items() if _is_library_part(k)) + tier_bytes,
            "parts": _part_list(parts),
            "tiers": tiers, "drive": drive,
            "outside": max(0, drive["used"] - m["bytes"] - tier_bytes),
            "partial": True, "refreshing": True}


def usage(max_age=USAGE_MIN_INTERVAL, wait=True):
    """! @brief Everything this app stores, measured by walking media/ and every tier's
    objects. The limits use it (Settings -> Storage: max total size) instead of the
    drive's free space, which counts whatever else lives on the drive.
    Never waits for a walk once one has been made (this run or a previous one: it is
    kept in media/.cim/storage_usage.json): an older value is returned at once and a
    background walk brings it up to date (at most every USAGE_MIN_INTERVAL seconds).
    @return {"at", "total": bytes the app stores, "library": library files (media/ + tiers),
             "parts": [{id, label, files, bytes}], "tiers": [{name, path, files, bytes, parts, drive}],
             "drive": {path, total, used, free}, "outside": bytes on media's drive that aren't
             this app's, "refreshing": a walk is under way}.
    @param wait  False: before the very first measurement has finished, return what the
                 walk has counted so far ("partial": True) instead of waiting for it
                 (Settings -> Storage); the limits keep the default and wait."""
    if _usage_cache["value"] is None:
        _load_usage_file()
    v = _usage_cache["value"]
    if v is None and not wait:
        _refresh_usage_bg()
        return _partial_usage()
    if v is None:
        while _usage_bg["running"] and _usage_cache["value"] is None:
            time.sleep(0.2)  # a background walk is already on it: no second walk
        with _usage_lock:  # the very first measurement: nothing to show yet
            v = _usage_cache["value"] or _measure_usage()
    elif time.time() - _usage_cache["at"] >= max(float(max_age), USAGE_MIN_INTERVAL) or _usage_cache.get("stale"):
        _usage_cache["stale"] = False
        _refresh_usage_bg()
    return dict(v, refreshing=_usage_bg["running"])


def usage_reset():
    """! @brief Forget the measurement (another media folder: tests, a changed setting)."""
    with _usage_lock:
        _usage_cache.update(at=0.0, value=None, stale=False)


def usage_stale():
    """! @brief Measure again (in the background) on the next usage() call: space was freed or used."""
    _usage_cache["stale"] = True

def _key(doc_id):
    """! @brief A DocumentID in comparable form: alphanumerics, lower case ("xmp.did:AB-12" == "ab12")."""
    return "".join(ch for ch in str(doc_id or "") if ch.isalnum()).lower()

def _dest_object_path(tier_path, rel, create_id=True):
    """! @brief The object path for a library file, named by its DocumentID.
    @param create_id  write a DocumentID when the file has none; False (files the index
                      has no row for: .cue, .opf, covers) only reads one, so no sidecar
                      is created beside them."""
    ext = os.path.splitext(rel)[1].lower()
    ensure = _state.get("ensure_document_id") if create_id else _state.get("read_document_id")
    name = ""
    if ensure and not _is_module_file(rel):
        try:
            name = _key(ensure(os.path.join(_state["media_dir"], rel)))
        except Exception as e:
            # no DocumentID (sidecar not writable): the move still goes ahead under a uuid
            log.warning(f"no DocumentID for {rel}, using a uuid object name: {e}")
    # The name is claimed with an exclusive create, so a move never writes over an object
    # that is already there: two library files can share a DocumentID (a copy with its
    # sidecar, an edit that kept the embedded id), and replacing the first one's object
    # would lose its bytes while its link still resolves. A taken name falls back to a
    # uuid; adopt_ids leaves such an object under the uuid while the id's name is in use.
    return _claim(_object_root(tier_path), name, ext, rel)

def _claim(root, name, ext, rel):
    """! @brief Create <root>/<aa>/<name><ext> exclusively (a uuid name when it is taken)
    and return its path: an empty placeholder the caller replaces."""
    while True:
        name = name or uuid.uuid4().hex
        d = os.path.join(root, name[:2])
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, name + ext)
        try:
            with open(path, "xb"):
                return path               # an empty placeholder: the move replaces it
        except FileExistsError:
            log.warning(f"{rel}: tier object {name + ext} already exists (a shared "
                        "DocumentID), storing this file under a new name")
            name = ""

def retarget_ext(link_path):
    """! @brief After a library link was renamed to another extension (a mislabeled file
    put right), give its tier object the same extension: restore_orphans rebuilds a lost
    link from the object's name. @return True when the object was renamed."""
    if not os.path.islink(link_path):
        return False
    obj = os.path.realpath(link_path)
    cfg = _state["cfg"] or load_cfg()
    root = next((_object_root(r) for r in _tier_roots(cfg)
                 if obj.startswith(_object_root(r) + os.sep)), None)
    want = os.path.splitext(link_path)[1].lower()
    stem, have = os.path.splitext(os.path.basename(obj))
    if root is None or have.lower() == want or not os.path.isfile(obj):
        return False
    new = _claim(root, stem, want, os.path.relpath(link_path, _state.get("media_dir") or "/"))
    os.replace(obj, new)
    _renamed(obj, new, cfg)
    _relink(link_path, new)
    _repoint(obj, new, skip=link_path)      # other copies of the link follow
    remember(new, os.path.relpath(link_path, _state["media_dir"]).replace("\\", "/"), cfg)
    return True

def is_object_path(rel):
    """! @brief True when a library rel_path is inside an object store (a misplaced tier dir)."""
    return str(rel or "").replace("\\", "/").lstrip("/").startswith(OBJECT_DIR + "/")

def _store_objects(cfg):
    """! @brief Every object file in every tier store (temp files excluded)."""
    for t in cfg["tiers"]:
        root = _object_root(t["path"])
        for dirpath, _, names in os.walk(root):
            for n in names:
                if n.endswith(".part") or n.startswith("."):
                    continue
                yield os.path.join(dirpath, n)


# -- manifest: object -> rel_path, on each tier's own disk ---------------------------
MANIFEST = ".manifest.db"          # dot name: _store_objects never takes it for an object

def _tier_root_of(obj, cfg=None):
    """! @brief (object root, name relative to it) of a tier object, or (None, None)."""
    cfg = cfg or _state["cfg"] or load_cfg()
    real = os.path.realpath(obj)
    for t in cfg["tiers"]:
        root = os.path.realpath(_object_root(t["path"]))
        if real.startswith(root + os.sep):
            return root, os.path.relpath(real, root).replace("\\", "/")
    return None, None

## @brief How long one manifest statement waits for a lock held by another connection.
# Only this app writes a manifest, in short transactions: a longer wait is a lock
# that never comes (a share whose byte-range locks don't work), and the old 60 s wait
# was paid on every move - about a minute per file whatever its size.
MANIFEST_BUSY_SEC = 5.0
## @brief Seconds before a manifest that could not be opened at all is tried again.
MANIFEST_RETRY_SEC = 600
_manifest_modes = {}        # root -> (uri | None, why, at)
_manifest_modes_lock = threading.Lock()


def _fcntl_locks_ok(dirpath, timeout=5.0):
    """! @brief Whether byte-range (fcntl) locks work promptly in `dirpath`, tried on a
    scratch file nobody else holds, in a thread with a time limit (on some NFS mounts
    a lock call hangs instead of failing). Always True where SQLite doesn't use fcntl."""
    try:
        import fcntl
    except ImportError:
        return True
    res = {}
    def probe():
        fd, tmp = None, None
        try:
            fd, tmp = tempfile.mkstemp(prefix=".tier-lockprobe-", dir=dirpath)
            os.write(fd, b"\0" * 16)
            fcntl.lockf(fd, fcntl.LOCK_SH | fcntl.LOCK_NB, 1, 0)
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0)
            fcntl.lockf(fd, fcntl.LOCK_UN, 1, 0)
            res["ok"] = True
        except Exception as e:
            res["err"] = e
        finally:
            if fd is not None:
                os.close(fd)
            if tmp:
                try: os.remove(tmp)
                except OSError: pass
    th = thread_manager.service("tier_lock_probe", probe)
    th.join(timeout)
    return bool(res.get("ok"))


def _manifest_probe(uri, timeout):
    """! @brief Can `uri` take a write lock within `timeout`? (in a thread: a lock call
    may hang). @return None when it can, else why not."""
    res = {}
    def probe():
        try:
            c = sqlite3.connect(uri, uri=True, timeout=timeout)
            try:
                c.execute("BEGIN IMMEDIATE")
                c.execute("ROLLBACK")
                res["ok"] = True
            finally:
                c.close()
        except Exception as e:
            res["err"] = f"{type(e).__name__}: {e}"
    th = thread_manager.service("tier_manifest_probe", probe)
    th.join(timeout + 5)
    if res.get("ok"):
        return None
    return res.get("err") or f"a lock call didn't return within {timeout + 5:.0f}s"


def _manifest_uri(root):
    """! @brief The URI to open `root`'s manifest with, chosen once per root: plain
    SQLite locking where it works, dot-file locking on a share whose byte-range locks
    don't (as the library DB does). None when neither works (retried after
    MANIFEST_RETRY_SEC): the manifest is skipped instead of every call waiting."""
    with _manifest_modes_lock:
        got = _manifest_modes.get(root)
        if got and (got[0] or time.time() - got[2] < MANIFEST_RETRY_SEC):
            return got[0]
        path = os.path.join(root, MANIFEST)
        plain = "file:" + urllib.parse.quote(path)
        ways = [plain]
        if os.name != "nt":
            ways.append(plain + "?vfs=unix-dotfile")
            if not _fcntl_locks_ok(root):
                ways = ways[1:]
        tried = []
        for uri in ways:
            if uri.endswith("unix-dotfile"):
                stale = path + ".lock"       # left behind by a crash: blocks every write
                try:
                    if time.time() - os.lstat(stale).st_mtime > 60:
                        if os.path.isdir(stale):
                            shutil.rmtree(stale, ignore_errors=True)
                        else:
                            os.remove(stale)
                except OSError:
                    pass
            why = _manifest_probe(uri, 3.0)
            if why is None:
                if tried or uri != plain:
                    log.warning(f"manifest {path}: file locks don't work on this disk "
                                f"({'; '.join(tried) or 'lock probe failed'}): using dot-file locking")
                _manifest_modes[root] = (uri, "", time.time())
                return uri
            tried.append(why)
        log.error(f"manifest {path}: can't be written ({'; '.join(tried)}); moves go on "
                  f"without it, tried again in {MANIFEST_RETRY_SEC // 60} min")
        _manifest_modes[root] = (None, "; ".join(tried), time.time())
        return None


def _manifest_db(root):
    """! @brief The manifest of one object root (created on first use).
    @throws sqlite3.OperationalError when it can't be written (see _manifest_uri)."""
    os.makedirs(root, exist_ok=True)
    uri = _manifest_uri(root)
    if uri is None:
        raise sqlite3.OperationalError(
            f"manifest unavailable: {_manifest_modes.get(root, (None, '?'))[1]}")
    c = sqlite3.connect(uri, uri=True, timeout=MANIFEST_BUSY_SEC)
    c.execute("""CREATE TABLE IF NOT EXISTS objects(
                     name     TEXT PRIMARY KEY,   -- path under the object root
                     rel_path TEXT NOT NULL,      -- its library path when last linked
                     size     INTEGER,
                     deleted  REAL,               -- set: deleted on purpose (a tombstone)
                     at       REAL)""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_objects_rel ON objects(rel_path)")
    c.execute("""CREATE TABLE IF NOT EXISTS hashes(
                     name TEXT PRIMARY KEY, size INTEGER, mtime REAL, sha256 TEXT)""")
    return c

def _manifest_do(obj, fn, cfg=None):
    """! @brief Run fn(conn, name) on the manifest holding `obj`; errors are logged, never
    raised (a manifest that can't be written must not stop a move)."""
    root, name = _tier_root_of(obj, cfg)
    if root is None or _manifest_uri(root) is None:
        return None                     # unavailable: logged once by _manifest_uri
    try:
        c = _manifest_db(root)
        try:
            out = fn(c, name)
            c.commit()
            return out
        finally:
            c.close()
    except Exception as e:
        log.error(f"manifest {obj}: {e}")
        return None

def _is_library_rel(rel):
    """! @brief A rel_path in the library proper (not a dot folder such as the trash), or a
    module's tiered file: what a manifest records and a lost object is relinked to."""
    return _is_module_file(rel) or not any(part.startswith(".") for part in rel.split("/")[:-1])

def remember(obj, rel, cfg=None):
    """! @brief Record that tier object `obj` is library file `rel` (clears a tombstone)."""
    if not _is_library_rel(rel):
        return
    try:
        size = os.path.getsize(obj)
    except OSError:
        size = None
    _manifest_do(obj, lambda c, n: c.execute(
        "INSERT INTO objects(name, rel_path, size, deleted, at) VALUES(?,?,?,NULL,?) "
        "ON CONFLICT(name) DO UPDATE SET rel_path=excluded.rel_path, size=excluded.size, "
        "deleted=NULL, at=excluded.at", (n, rel, size, time.time())), cfg)

def forget(obj, cfg=None):
    """! @brief Drop an object's record (the object itself is gone)."""
    _manifest_do(obj, lambda c, n: (c.execute("DELETE FROM objects WHERE name=?", (n,)),
                                    c.execute("DELETE FROM hashes WHERE name=?", (n,))), cfg)

def discard(obj, cfg=None):
    """! @brief Mark an object deleted on purpose: gc_orphans may delete it once nothing
    links to it. Only this (or deleting it outright) lets an object go."""
    _manifest_do(obj, lambda c, n: c.execute(
        "INSERT INTO objects(name, rel_path, size, deleted, at) VALUES(?, '', NULL, ?, ?) "
        "ON CONFLICT(name) DO UPDATE SET deleted=excluded.deleted",
        (n, time.time(), time.time())), cfg)

def _renamed(old, new, cfg=None):
    """! @brief An object was renamed within its tier: its record follows."""
    root_o, name_o = _tier_root_of(old, cfg)
    root_n, name_n = _tier_root_of(new, cfg)
    if root_o is None or root_o != root_n:
        return
    def fn(c, _n):
        c.execute("DELETE FROM objects WHERE name=?", (name_n,))
        c.execute("UPDATE objects SET name=? WHERE name=?", (name_n, name_o))
        c.execute("DELETE FROM hashes WHERE name=?", (name_o,))
    _manifest_do(new, fn, cfg)

def _manifest_record(obj, cfg=None):
    """! @brief (rel_path, deleted) recorded for an object, or None."""
    return _manifest_do(obj, lambda c, n: c.execute(
        "SELECT rel_path, deleted FROM objects WHERE name=?", (n,)).fetchone(), cfg)

def sync_manifest(cfg=None, links=None):
    """! @brief Record every live library link in its tier's manifest: objects stored
    before the manifest existed get their record, renamed / moved library files their
    new rel_path. Records of objects nothing links to are kept (lost files).
    @return how many records were written."""
    cfg = cfg or _state["cfg"] or load_cfg()
    links = links if links is not None else _links_by_object(_state["media_dir"])
    roots = {os.path.realpath(_object_root(t["path"])): [] for t in cfg["tiers"]}
    now = time.time()
    for obj, rels in links.items():
        rel = next((r for r in rels if _is_library_rel(r)), None)
        if rel is None:
            continue
        for root, rows in roots.items():
            if obj.startswith(root + os.sep):
                try:
                    size = os.path.getsize(obj)
                except OSError:
                    break                      # dangling: keep whatever was recorded
                rows.append((os.path.relpath(obj, root).replace("\\", "/"), rel, size, now))
                break
    n = 0
    for root, rows in roots.items():
        if not rows or not os.path.isdir(root):
            continue
        try:
            c = _manifest_db(root)
            try:
                c.executemany(
                    "INSERT INTO objects(name, rel_path, size, deleted, at) VALUES(?,?,?,NULL,?) "
                    "ON CONFLICT(name) DO UPDATE SET rel_path=excluded.rel_path, "
                    "size=excluded.size, deleted=NULL, at=excluded.at", rows)
                c.commit()
                n += len(rows)
            finally:
                c.close()
        except Exception as e:
            log.error(f"manifest sync {root}: {e}")
    if n:
        log.info(f"manifest: recorded {n} tier objects")
    return n

def _object_sha256(obj, cfg=None):
    """! @brief sha256 of an object, cached in its manifest by size and mtime."""
    try:
        st = os.stat(obj)
    except OSError:
        return None
    got = _manifest_do(obj, lambda c, n: c.execute(
        "SELECT sha256 FROM hashes WHERE name=? AND size=? AND mtime=?",
        (n, st.st_size, st.st_mtime)).fetchone(), cfg)
    if got:
        return got[0]
    h = hashlib.sha256()
    try:
        with open(obj, "rb") as fh:
            for buf in iter(lambda: fh.read(4 * 1024 * 1024), b""):
                h.update(buf)
    except OSError:
        return None
    sha = h.hexdigest()
    _manifest_do(obj, lambda c, n: c.execute(
        "INSERT OR REPLACE INTO hashes(name, size, mtime, sha256) VALUES(?,?,?,?)",
        (n, st.st_size, st.st_mtime, sha)), cfg)
    return sha

def write_target(path):
    """! @brief Where to write new bytes for library file `path`: its tier object when it
    is a tier link, else the path itself. Writers put their temporary file beside this
    and replace it, so an edit changes the object in place: replacing the link with a
    real file would pull the whole file back into media/ and strand the object."""
    if os.path.islink(path):
        root, _ = _tier_root_of(path)
        if root is not None:
            return os.path.realpath(path)
    return path

def replace_content(src, path):
    """! @brief Put file `src` in place of library file `path` (same name), moving it.
    A tier link keeps pointing at its object, whose bytes are swapped atomically."""
    dest = write_target(path)
    if dest == path:
        shutil.move(src, path)
        return
    tmp = os.path.join(os.path.dirname(dest), "." + os.path.basename(dest) + ".part")
    shutil.copyfile(src, tmp)
    with open(tmp, "rb+") as fh:
        os.fsync(fh.fileno())
    try:
        shutil.copymode(dest, tmp)
    except OSError:
        pass
    os.replace(tmp, dest)
    os.remove(src)
    remember(dest, os.path.relpath(path, _state["media_dir"]).replace("\\", "/"))

def _links_by_object(media_dir):
    """! @brief {realpath(object): [rel_path, ...]} for every symlink in the library - more
    than one when a file was copied with its symlink kept (cp -a, rsync -l): every one of
    them must follow when the object is renamed or moved. Also remembered in
    _state["links"] for safe_remove.

    Dot folders count too: the trash bin moves a library link into media/.trash, and
    the object must outlive it while the item can still be restored."""
    out = {}
    for dirpath, dirs, names in os.walk(media_dir):
        dirs[:] = [d for d in dirs if d != OBJECT_DIR]
        for n in names:
            p = os.path.join(dirpath, n)
            if os.path.islink(p):
                out.setdefault(os.path.realpath(p), []).append(
                    os.path.relpath(p, media_dir).replace("\\", "/"))
    _state["links"] = out
    return out

def _referenced_objects(media_dir):
    """! @brief {realpath(object): rel_path} for every symlink in the library (the first
    link of an object several share)."""
    return {obj: rels[0] for obj, rels in _links_by_object(media_dir).items()}

def _relink(link, target):
    """! @brief Point a library symlink at `target`, atomically."""
    ltmp = link + f".tierswap-{uuid.uuid4().hex[:8]}"
    os.symlink(target, ltmp)
    os.replace(ltmp, link)

def _repoint(old_obj, new_obj, links=None, skip=None):
    """! @brief Every library link still pointing at old_obj now points at new_obj.
    @return how many were repointed."""
    media_dir = _state["media_dir"]
    links = links if links is not None else (_state.get("links") or {})
    n = 0
    for rel in links.get(old_obj, []):
        p = os.path.join(media_dir, rel)
        if p == skip or not os.path.islink(p) or os.path.realpath(p) != old_obj:
            continue
        _relink(p, new_obj)
        n += 1
    if old_obj in links:
        links.setdefault(new_obj, []).extend(r for r in links.pop(old_obj) if r not in links.get(new_obj, []))
    return n

def repair_dangling(cfg=None):
    """! @brief Relink library symlinks whose tier object is gone from where they point but
    exists elsewhere: under the name their sidecar's DocumentID gives (renamed by
    adopt_ids while another copy of the link pointed at it), or under the same name on
    another tier (moved while another copy pointed at it).
    @return (repaired rel_paths, [(rel, reason)] still broken)."""
    cfg = cfg or _state["cfg"] or load_cfg()
    media_dir = _state["media_dir"]
    read_id = _state.get("read_document_id")
    roots = [_object_root(r) for r in _tier_roots(cfg)]
    fixed, broken = [], []
    for dirpath, dirs, names in os.walk(media_dir):
        dirs[:] = [d for d in dirs if d != OBJECT_DIR and not d.startswith(".")]
        for n in names:
            p = os.path.join(dirpath, n)
            if not os.path.islink(p) or os.path.exists(p):
                continue
            target = os.path.realpath(p)
            if not any(target.startswith(r + os.sep) for r in roots):
                continue                      # not a tier link: not ours to touch
            rel = os.path.relpath(p, media_dir).replace("\\", "/")
            ext = os.path.splitext(n)[1].lower()
            # The name it pointed at first: under the DocumentID's name there may be
            # another file's object (a shared id).
            names_to_try = [os.path.basename(target)]
            k = _key(read_id(p)) if read_id else ""
            if k and k + ext not in names_to_try:
                names_to_try.append(k + ext)
            hit = None
            for root in roots:
                for name in names_to_try:
                    cand = os.path.join(root, name[:2], name)
                    # an empty object is a move's placeholder left by a crash, not a file
                    if os.path.isfile(cand) and os.path.getsize(cand) > 0:
                        hit = cand
                        break
                if hit:
                    break
            if hit:
                try:
                    _relink(p, hit)
                    remember(hit, rel, cfg)
                    fixed.append(rel)
                except OSError as e:
                    broken.append((rel, str(e)))
            else:
                broken.append((rel, f"its tier object {target} is missing"))
    if fixed:
        log.info(f"repair: relinked {len(fixed)} library links to their moved / renamed tier objects")
    if broken:
        log.warning(f"repair: {len(broken)} library links point at missing tier objects "
                    f"(first: {broken[0][0]}: {broken[0][1]}); a tier that isn't mounted, or "
                    "objects lost outside the app")
    return fixed, broken

def _homeless_sidecars(media_dir):
    """! @brief {DocumentID key: sidecar stem} for sidecars whose media is missing.

    DocumentIDs are random (uuid4) when the app makes them, but they do repeat: a file
    copied with its sidecar, or a "Save As" / export that kept the embedded id. Two
    homeless sidecars with one id can't say which of them an object belongs to, so
    such a key maps to None (ambiguous): restore falls back to the manifest / sha256
    instead of guessing, and gc_orphans still sees the key as claimed."""
    read_id = _state.get("read_document_id")
    if not read_id:
        return {}
    out = {}
    for stem in homeless_media(media_dir):
        k = _key(read_id(os.path.join(media_dir, stem + ".xmp")))
        if k:
            if k in out and out[k] != stem:
                log.warning(f"restore: DocumentID {k} is in more than one homeless sidecar "
                            f"({out[k] or '...'}, {stem}): not used to place an object")
                out[k] = None
            else:
                out[k] = stem
    return out

def adopt_ids(cfg=None):
    """! @brief Make object names and DocumentIDs agree for objects stored before ids:
    the sidecar takes the object's uuid, or the object is renamed to the id.
    @return how many were fixed.
    """
    cfg = cfg or _state["cfg"] or load_cfg()
    read_id, ensure = _state.get("read_document_id"), _state.get("ensure_document_id")
    if not (read_id and ensure):
        return 0
    media_dir = _state["media_dir"]
    n = 0
    links = _links_by_object(media_dir)
    for obj, rels in list(links.items()):
        if not any(obj.startswith(_object_root(r) + os.sep) for r in _tier_roots(cfg)):
            continue
        if not os.path.exists(obj):
            continue                          # a dangling link: repair_dangling's job
        rel = rels[0]
        if rel.startswith("."):
            continue
        stem, ext = os.path.splitext(os.path.basename(obj))
        link = os.path.join(media_dir, rel)
        have = _key(read_id(link))
        try:
            if not have:
                ensure(link, stem)
                n += 1
            elif have != stem:
                new = os.path.join(os.path.dirname(os.path.dirname(obj)), have[:2], have + ext)
                os.makedirs(os.path.dirname(new), exist_ok=True)
                if os.path.exists(new):
                    # another object already has this id (a copy of the file): keep both
                    # as they are rather than overwrite it
                    continue
                os.rename(obj, new)
                _renamed(obj, new, cfg)
                # every link to the object follows, not just the first (copies of a link)
                _repoint(obj, new, links)
                n += 1
        except Exception as e:
            # one bad file (a sidecar exiv2 can't parse, a read-only dir) must not stop
            # the rebalance: the object keeps its uuid name and still resolves
            log.warning(f"adopt id for {rel}: {e}")
    if n:
        log.info(f"adopt: aligned {n} tier objects with their sidecar DocumentID")
    return n

def unidentified_objects(cfg=None):
    """! @brief Objects no symlink and no sidecar claim. @return [(path, ext)]."""
    cfg = cfg or _state["cfg"] or load_cfg()
    media_dir = _state["media_dir"]
    referenced = _referenced_objects(media_dir)
    homes = _homeless_sidecars(media_dir)
    return [p for p in _store_objects(cfg)
            if os.path.realpath(p) not in referenced
            and _key(os.path.splitext(os.path.basename(p))[0]) not in homes]

def homeless_media(media_dir=None):
    """! @brief Stems of sidecars whose media is missing (where lost objects belong)."""
    media_dir = media_dir or _state["media_dir"]
    out = []
    for dirpath, dirs, names in os.walk(media_dir):
        dirs[:] = [d for d in dirs if d != OBJECT_DIR and not d.startswith(".")]
        # One pass per directory: comparing every sidecar with every name was
        # O(n^2) and stalled the restore phase for hours on a large folder.
        by_stem = {}
        for m in names:
            by_stem.setdefault(os.path.splitext(m)[0], []).append(m)
        for n in names:
            if n.lower().endswith(".xmp") and not any(
                    os.path.exists(os.path.join(dirpath, m)) for m in by_stem.get(n[:-4], ())
                    if m != n):
                out.append(os.path.relpath(os.path.join(dirpath, n[:-4]), media_dir).replace("\\", "/"))
    return out

def _free_link_spot(link):
    """! @brief True when a library link may be made at `link` (nothing there, or a
    dangling link, which is removed)."""
    if not os.path.lexists(link):
        return True
    if os.path.islink(link) and not os.path.exists(link):
        os.remove(link)
        return True
    return False

def _sha_homes(sha):
    """! @brief rel_paths of `files` rows with this sha256 whose file is missing."""
    factory = _state.get("db_factory")
    if not (factory and sha):
        return []
    media_dir = _state["media_dir"]
    try:
        db = factory()
        rows = db.execute("SELECT rel_path FROM files WHERE sha256=?", (sha,)).fetchall()
    except Exception as e:
        log.warning(f"restore: sha256 lookup failed: {e}")
        return []
    out = []
    for r in rows:
        rel = r[0]
        p = os.path.join(media_dir, rel)
        if not os.path.exists(p) and not is_object_path(rel):
            out.append(rel)
    return out

def restore_orphans(cfg=None):
    """! @brief Relink every unreferenced object at its library path, found from (1) its
    sidecar's DocumentID, (2) its tier manifest, (3) a `files` row with the same sha256
    whose file is missing (a unique one). An object whose path is taken by another
    file, or that matches nothing, is kept and reported, never deleted.
    @return the restored rel_paths.
    """
    cfg = cfg or _state["cfg"] or load_cfg()
    media_dir = _state["media_dir"]
    links = _links_by_object(media_dir)
    referenced = {obj: rels[0] for obj, rels in links.items()}
    homes = None
    restored, kept = [], []
    _state["restore_failed"] = 0
    for obj in _store_objects(cfg):
        real = os.path.realpath(obj)
        if real in referenced:
            continue
        try:
            if os.path.getsize(obj) == 0:
                continue                      # a move's placeholder left by a crash
        except OSError:
            continue
        rec = _manifest_record(obj, cfg)
        if rec and rec[1]:
            continue                          # deleted on purpose: gc_orphans' job
        if homes is None:
            homes = _homeless_sidecars(media_dir)
        stem, ext = os.path.splitext(os.path.basename(obj))
        rel, how = None, ""
        if homes.get(_key(stem)):            # None: a DocumentID several sidecars share
            rel, how = homes[_key(stem)] + ext, "sidecar"
        elif rec and rec[0]:
            rel, how = rec[0], "manifest"
        else:
            cands = _sha_homes(_object_sha256(obj, cfg))
            if len(cands) == 1:
                rel, how = cands[0], "sha256"
            elif cands:
                kept.append((obj, f"{len(cands)} library files with its sha256 are missing"))
                continue
        if not rel:
            kept.append((obj, "nothing names its library path"))
            continue
        link = os.path.join(media_dir, rel)
        try:
            if not _free_link_spot(link):
                kept.append((obj, f"{rel} is taken by another file"))
                continue
            os.makedirs(os.path.dirname(link), exist_ok=True)
            os.symlink(obj, link)
            referenced[real] = rel
            remember(obj, rel, cfg)
            restored.append(rel)
            log.info(f"restore: {rel} -> {obj} (by {how})")
        except OSError as e:
            log.error(f"restore {rel} -> {obj}: {e}")
            _state["restore_failed"] = _state.get("restore_failed", 0) + 1
    _state["lost"] = kept
    if restored:
        log.info(f"restore: relinked {len(restored)} tier objects at their library paths")
    if kept:
        log.warning(f"restore: kept {len(kept)} tier objects that could not be relinked "
                    f"(first: {kept[0][0]}: {kept[0][1]}); none is deleted")
    return restored

def _throttled_copy(src, dst, mbps):
    chunk = 4 * 1024 * 1024
    budget_per_sec = max(1.0, mbps) * 1e6 if mbps else float("inf")
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        t0, sent = time.time(), 0
        while True:
            buf = fi.read(chunk)
            if not buf:
                break
            fo.write(buf)
            sent += len(buf)
            expected = sent / budget_per_sec
            elapsed  = time.time() - t0
            if expected > elapsed:
                time.sleep(expected - elapsed)
        fo.flush(); os.fsync(fo.fileno())
    shutil.copystat(src, dst, follow_symlinks=True)

def _execute_move(mv, cfg, mbps=None):
    media_dir = _state["media_dir"]
    link_path = os.path.join(media_dir, mv["rel"])
    if not os.path.exists(link_path):
        return False
    src_real = os.path.realpath(link_path)
    # A plain file is replaced by the link itself. Never compare realpath with the
    # link path to tell: on Windows realpath expands 8.3 names (RUNNER~1), so the
    # two differ for the same file and the new link would be deleted.
    was_link = os.path.islink(link_path)
    dst = tmp = None
    swapped = False
    try:
        dst = _dest_object_path(cfg["tiers"][mv["to"]]["path"], mv["rel"],
                                create_id=mv.get("indexed", True))
        tmp = dst + ".part"
        _throttled_copy(src_real, tmp, cfg["throttle_mbps"] if mbps is None else mbps)
        if os.stat(tmp).st_size != os.stat(src_real).st_size:
            raise IOError("size mismatch after copy")
        os.replace(tmp, dst)
        # atomic swap: build the new link beside the old one
        _relink(link_path, dst)
        swapped = True
        remember(dst, mv["rel"], cfg)
        if was_link and src_real != dst:
            # other copies of the link (cp -a) follow the object before the old copy goes
            _repoint(src_real, dst, skip=link_path)
            try:
                os.remove(src_real)
                forget(src_real, cfg)
            except OSError:
                discard(src_real, cfg)   # its bytes are safe at dst: gc may delete it
        return True
    except Exception as e:
        # one bad file must not end the whole rebalance
        log.error(f"move {mv['rel']} -> tier {mv['to']}: {e}")
        # Once the link points at the new copy it is kept (the old one too, for any
        # link not repointed yet; gc_orphans removes it once nothing uses it).
        for p in (tmp, None if swapped else dst):
            if not p or p == src_real:
                continue
            try: os.remove(p)
            except OSError: pass
        return False

def _gc_unsafe(cfg):
    """! @brief Why deleting unreferenced tier objects is not safe right now, or None.

    An object nothing links to is only garbage when its link was removed on purpose. When
    media/ is (nearly) full a link can fail to be created (restore, a move's relink, a
    rename), and an object whose sidecar could not be written has no DocumentID to tie
    it back to its library path - so it looks exactly like garbage while it is the only
    copy of the file. Never delete then."""
    media_dir = _state["media_dir"]
    try:
        du = shutil.disk_usage(media_dir)
        if du.free < du.total * DISK_RESERVE:
            return (f"media/ disk has {du.free / 1e9:.1f} GB free "
                    f"(under {DISK_RESERVE:.0%}): links may have failed to be made")
    except OSError as e:
        return f"cannot measure the media/ disk: {e}"
    if _state.get("restore_failed"):
        return f"{_state['restore_failed']} lost objects could not be relinked"
    if _state.get("dangling"):
        return f"{_state['dangling']} library links point at missing objects"
    return None

def gc_orphans():
    """! @brief Delete tier objects nothing links to that were deleted on purpose (a
    manifest tombstone) or are a crashed move's empty placeholder, older than an hour -
    and nothing at all while _gc_unsafe(). Any other unreferenced object is a lost file:
    it is kept for restore_orphans or the recovery tool."""
    cfg = _state["cfg"] or load_cfg()
    why = _gc_unsafe(cfg)
    if why:
        log.warning(f"gc: skipped, kept every unreferenced tier object ({why})")
        return 0
    media_dir = _state["media_dir"]
    referenced = _referenced_objects(media_dir)
    removed = 0
    cutoff = time.time() - 3600
    for p in _store_objects(cfg):
        try:
            if os.path.realpath(p) in referenced:
                continue
            st = os.stat(p)
            if st.st_mtime >= cutoff:
                continue
            if st.st_size > 0:
                rec = _manifest_record(p, cfg)
                if not (rec and rec[1]):
                    continue                  # not deleted on purpose: a lost file
            os.remove(p); removed += 1
            forget(p, cfg)
        except OSError:
            pass
    if removed:
        log.info(f"gc: removed {removed} deleted tier objects")
    return removed

def _idle():
    cfg = _state["cfg"]
    ga = _state["get_last_activity"]
    return (time.time() - ga()) >= cfg.get("idle_sec", 120) if ga else True

## @brief A share under this counts as none: of the media/ disk used or free, of files misplaced.
MARGIN = 0.01
## @brief Seconds until a full media/ disk is looked at again when nothing could leave it.
FULL_RETRY_SECONDS = 600

def _disk_used():
    """! @brief The share of the media/ disk that is used, 0-1 (0 when unknown)."""
    try:
        du = shutil.disk_usage(_state["media_dir"])
        return du.used / ((du.used + du.free) or 1)
    except OSError:
        return 0.0

def _disk_full():
    return _disk_used() > 1 - MARGIN

def priority_for(used, misplaced):
    """! @brief The priority of moving files, the more urgent of two scales.
    @param used       share of the media/ disk used: 10 under 1%, then 9 to 2 as it fills, 1
                      with under 1% free.
    @param misplaced  share of files not on their tier: 10 under 1%, then 9 to 5: files on
                      the wrong tier alone never pause other work."""
    if used > 1 - MARGIN:
        return 1
    disk = 10 if used < MARGIN else 9 - int(8 * (used - MARGIN) / (1 - 2 * MARGIN))
    files = 10 if misplaced < MARGIN else max(5, 9 - int(5 * misplaced))
    return max(2, min(disk, files))

def priority():
    """! @brief The priority of `storage_tiering` now; counts the misplaced files again (in the
    background) when that is longer ago than the rebalance interval."""
    cfg = _state["cfg"] or load_cfg()
    if not cfg["enabled"] or not cfg["tiers"]:
        return _state["at_most"]
    if time.monotonic() - _state["planned_at"] > max(60, cfg["interval_sec"]):
        _state["planned_at"] = time.monotonic()
        _status_stats(0)
    share = _state["misplaced"] / _state["files"] if _state["files"] else 0.0
    return min(_state["at_most"], priority_for(_disk_used(), share))

def _leaving(moves, cfg):
    """! @brief The moves that free space on the media/ disk, the biggest files first."""
    def disk(path):
        try:
            return os.stat(path).st_dev
        except OSError:
            return None
    here = disk(_state["media_dir"])
    tiers = [disk(t["path"]) for t in cfg["tiers"]]
    return sorted((m for m in moves if (here if m["from"] is None else tiers[m["from"]]) == here
                   and tiers[m["to"]] not in (here, None)), key=lambda m: -m["size"])

def _has_room(mv, cfg):
    """! @brief Whether the disk a move goes to can take the file now (True when unknown)."""
    try:
        return shutil.disk_usage(_object_root(cfg["tiers"][mv["to"]]["path"])).free > mv["size"]
    except OSError:
        return True

def _run_moves(moves, cfg, run, aggressive, evacuating=False):
    """! @brief Execute planned moves. One whose disk has no room is put off until others
    have made some, and left for the next run when none do.
    @return False when the run was cancelled."""
    while moves:
        later = []
        if not _move_batch(moves, cfg, run, aggressive, evacuating, later):
            return False
        if len(later) == len(moves):
            run["planned"] = max(0, run.get("planned", 0) - len(later))
            log.warning(f"{len(later)} move(s) left for the next run: no room on their tier's disk")
            break
        moves = later
    return True

def _move_batch(moves, cfg, run, aggressive, evacuating, later):
    """! @brief One pass over planned moves. Below the live priorities they wait until the server is
    idle; a full media/ disk also lifts the throttle, and ends a run not planned for it.
    @param later  a list filled with the moves whose disk has no room now.
    @return False when the run was cancelled."""
    for mv in moves:
        thread_manager.checkpoint()
        if run["cancel"]:
            run["phase"] = "cancelled"; return False
        def wait():
            return not (aggressive or run.get("force") or run["cancel"] or _idle()
                        or priority() <= thread_manager.LIVE_MAX)
        if wait():
            run["phase"] = "waiting for idle"
            while wait():
                thread_manager.rest(5)
            if run["cancel"]:
                run["phase"] = "cancelled"; return False
            run["phase"] = "moving"
        full = _disk_full()
        if full and not evacuating:
            later.clear()
            return True
        if not _has_room(mv, cfg):
            later.append(mv)
            continue
        run["current"] = mv["rel"]
        try:
            moved = _execute_move(mv, cfg, mbps=0 if aggressive or full else None)
        finally:
            run["current"] = None
        if moved:
            run["done"] += 1
            run["moved_bytes"] += mv["size"]
            _state["misplaced"] = max(0, _state["misplaced"] - 1)
        else:
            run["errors"] += 1
    return True

class busy(Exception):
    """! @brief A rebalance (or another exclusive job) is running."""


class exclusive:
    """! @brief Run a job on the tier stores while no rebalance runs, and keep one from
    starting meanwhile (it sees the run active and returns): `with exclusive("lost and
    found"):`. Raises tiering.busy when a run is active already."""
    def __init__(self, phase):
        self.phase = phase

    def __enter__(self):
        run = _state["run"]
        with _state["lock"]:
            if run["active"]:
                raise busy(run.get("phase") or "busy")
            run.update(active=True, phase=self.phase, current=None)
        return self

    def __exit__(self, *exc):
        run = _state["run"]
        run["active"] = False
        run["phase"] = "idle"
        _status_cache["at"] = 0.0
        return False


def _rebalance(run, aggressive):
    """! @brief The body of a rebalance: relink lost objects (even with tiering off), empty
    media/ into the room the tiers have, then plan again and balance the tiers, so a full
    media/ disk never waits behind moves between tiers. A cancelled run deletes nothing."""
    try:
        cfg = load_cfg()
        if cfg["tiers"]:
            run["phase"] = "restore"
            sync_manifest(cfg)
            _state["dangling"] = len(repair_dangling(cfg)[1])
            adopt_ids(cfg)
            restore_orphans(cfg)
        if not cfg["enabled"] or not cfg["tiers"]:
            run["phase"] = "disabled"; return
        for t in cfg["tiers"]:
            os.makedirs(_object_root(t["path"]), exist_ok=True)
        probe = os.path.join(_object_root(cfg["tiers"][0]["path"]),
                             ".linktest-" + uuid.uuid4().hex[:8])
        try:
            os.symlink(__file__, probe); os.remove(probe)
        except OSError as e:
            run["phase"] = f"error: symlinks unavailable ({e})"; return
        for pin in (True, False):
            full = _disk_full()
            moves, _ = plan(aggressive=aggressive or full, pin_tiered=pin)
            if full:
                moves = _leaving(moves, cfg)
                log.warning(f"media/ disk has under {MARGIN:.0%} free: {len(moves)} file(s) can leave it")
            run["planned"] = run["done"] + run["errors"] + len(moves)
            run["phase"] = "moving"
            if aggressive or pin:
                log.info(f"{'media/ -> tiers' if pin else 'tier rebalance'}: {len(moves)} moves"
                         + (", unthrottled" if aggressive else ""))
            if not _run_moves(moves, cfg, run, aggressive, full):
                break
        if run["phase"] == "cancelled":
            return
        run["phase"] = "gc"
        gc_orphans()
        run["phase"] = "idle"
    except Exception as e:
        log.error(f"rebalance failed: {e}")
        run["phase"] = f"error: {e}"
    finally:
        run["active"] = False
        _state["at_most"] = 10
        run["last_run"] = time.time()
        _status_cache["at"] = 0.0


def rebalance(block=False, aggressive=False, manual=False):
    """! @brief Start a rebalance.
    @param block       wait for it to finish.
    @param aggressive  no hysteresis, idle wait or throttle (used at boot, whose jobs wait
                       for it: priority 9 at most).
    @param manual      "Rebalance now": a live job (3), no idle wait (throttle still applies). A run already
                       waiting for idle is told to stop waiting.
    """
    run = _state["run"]
    if manual:
        with _state["lock"]:
            if run["active"]:
                run["force"] = True
                return
    def work():
        with _state["lock"]:
            if run["active"]:
                if manual:
                    run["force"] = True
                return
            run.update(active=True, phase="planning", planned=0, done=0,
                       moved_bytes=0, errors=0, cancel=False, force=manual)
        _rebalance(run, aggressive)
    if manual or not run["active"]:
        _state["at_most"] = thread_manager.LIVE if manual else 9 if aggressive else 10
    if block:
        with thread_manager.task("storage_tiering", priority=priority()):
            work()
    else:
        thread_manager.start("storage_tiering", work, priority=priority())

def _due():
    """! @brief True when the scheduled rebalance should run: every interval_sec while the server
    is idle; busy or not when the media/ disk makes it a live job, at once when it is full."""
    cfg = _state["cfg"] or load_cfg()
    full = bool(cfg["enabled"] and cfg["tiers"]) and _disk_full()
    wait = max(60, cfg.get("interval_sec", 3600))
    if full:
        wait = 60 if _state["run"]["done"] or not _state["full"] else min(wait, FULL_RETRY_SECONDS)
    if time.monotonic() - _state["looked"] < wait:
        return False
    _state.update(looked=time.monotonic(), full=full)
    cfg = load_cfg()
    return bool(cfg["enabled"] and cfg["tiers"] and (_idle() or priority() <= thread_manager.LIVE_MAX))

def start(media_dir, db_factory, get_last_activity,
          load_stored_cfg=None, store_cfg=None,
          read_document_id=None, ensure_document_id=None):
    """! @brief Start the tiering thread.
    @param read_document_id    fn(path) -> the file's DocumentID or None.
    @param ensure_document_id  fn(abs_path, id=None) -> its DocumentID, created if missing.
    """
    _state["looked"] = time.monotonic()
    _state["read_document_id"] = read_document_id
    _state["ensure_document_id"] = ensure_document_id
    _state["media_dir"] = os.path.abspath(media_dir)
    _state["db_factory"] = db_factory
    _state["get_last_activity"] = get_last_activity
    _state["load_stored_cfg"] = load_stored_cfg
    _state["store_cfg"] = store_cfg
    load_cfg()
    thread_manager.every("storage_tiering", 60, lambda: rebalance(block=True), priority=priority, due=_due)

def moving():
    """! @brief What a rebalance is doing right now, cheaply (no disk walk).
    @return {"active": bool, "rel": the library rel_path being copied / relinked, or None}.
    """
    run = _state["run"]
    return {"active": bool(run.get("active")) and run.get("phase") == "moving",
            "rel": run.get("current")}

_status_cache = {"at": 0.0, "stats": []}
_status_lock = threading.Lock()


def _status_stats(max_age=30.0):
    """! @brief Per-tier stats for status(), cached and computed by one caller at a time.
    plan() loads every file row and walks the library; the Storage tab polls every few
    seconds, so an uncached plan per poll piled up concurrent plans (each holding the
    whole file list) whenever one took longer than the poll interval."""
    if time.time() - _status_cache["at"] < max_age:
        return _status_cache["stats"]
    if not _status_lock.acquire(blocking=False):
        return _status_cache["stats"]  # another poll is computing it: serve the last one

    def run():
        try:
            _, stats = plan()
            _status_cache.update(at=time.time(), stats=stats)
        except Exception as e:
            log.error(f"status plan failed: {e}")
            _status_cache["at"] = time.time()
        finally:
            _status_lock.release()
    # the plan loads every file row and walks the tiers: never in the request
    thread_manager.start("storage_plan", run, priority=5, at_most=MEASURE_WAIT_SECONDS)
    return _status_cache["stats"]


def _disks(cfg, stats, u, media):
    """! @brief media/ and every tier as Settings -> Storage draws them, on every front end:
    [{name, path, files, bytes, drive, target, over, groups}]. Sizes and contents are the
    usage walk's, targets the plan's; `over` is how far past its target a tier is once it is
    past the margin a rebalance tolerates, else None."""
    out = [dict(name="media/", path=media["path"] or "", files=media["files"], bytes=media["bytes"],
                drive=u["drive"], target=None, over=None, groups=storage_groups(media["parts"]))]
    planned = {t["path"]: t for t in stats}
    measured = {t["path"]: t for t in u["tiers"]}
    for t in cfg["tiers"]:
        p, m = planned.get(t["path"]) or {}, measured.get(t["path"]) or {}
        size = m.get("bytes", p.get("actual_bytes", 0))
        target = p.get("budget_bytes")
        past = target is not None and size > target * (1 + cfg.get("hysteresis", 0))
        out.append(dict(name=t["name"], path=t["path"], files=m.get("files", p.get("actual_files", 0)),
                        bytes=size, drive=m.get("drive"), target=target, over=size - target if past else None,
                        groups=storage_groups(m.get("parts"))))
    return out


def status():
    cfg = _state["cfg"] or load_cfg()
    stats = _status_stats(max_age=USAGE_MIN_INTERVAL)
    # the Storage tab polls this every few seconds: it gets the last measurement at once
    u = usage(wait=False)
    media_bytes = u["total"] - sum(t["bytes"] for t in u["tiers"])
    media = {"path": _state.get("media_dir"), "files": u["files"] - sum(t["files"] for t in u["tiers"]),
             "bytes": media_bytes, "parts": u["parts"]}
    return {"config": cfg, "tiers": stats, "media": media, "disks": _disks(cfg, stats, u, media), "run": dict(_state["run"]),
            "usage": dict({k: u[k] for k in ("total", "library", "drive", "outside", "at", "refreshing")},
                          partial=bool(u.get("partial"))),
            # each tier's bytes from the usage walk: shown while the per-tier plan is still running
            "usage_tiers": u["tiers"],
            "tiers_measuring": _status_lock.locked()}