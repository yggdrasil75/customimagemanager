"""! @file
@brief Lost and found: tier files nothing in the library links to, sorted out.

A file in a tier store (<tier>/cim-objects) that no library link points at, that was
not deleted on purpose and that tiering's restore could not put back (no sidecar,
manifest or sha256 home, or its old path is taken) is a lost file. A scan:

  1. runs tiering.restore_orphans() first, so everything that can go home does;
  2. hashes each remaining lost file (sha256, cached in the tier's manifest) and looks
     for the same bytes anywhere in the library: the `files` table, then every library
     file of the same size (music, books, .cue files and others have no `files` row);
  3. a lost file whose bytes the library already has is a spare copy: it is marked
     deleted (tiering's gc removes it once deleting is safe), or only reported when
     `lostfound_discard_duplicates` is off;
  4. a lost file whose bytes are nowhere else is moved into the library, under
     "<lostfound_folder>/<tier>/<name>": a library link to it, so the bytes stay on
     their tier (nothing is copied to the main disk), the file shows in the gallery to
     be looked at, gets indexed, and from then on is an ordinary library file.
  A file whose sha256 matches `files` rows that are all missing is left where it is:
  restore could not tell which of them it is, and a guess would be wrong half the time.

Matches count only library files proper: dot folders (the trash bin, backups, caches)
are not "the library has it". Nothing here deletes a file outright.
"""
import os
import threading
import time

from flask import jsonify

MANIFEST = {
    "id":          "lost_found",
    "name":        "Lost and found",
    "version":     "1.0.0",
    "description": "Finds files in the storage tiers that nothing in the library uses, "
                   "and moves the ones the library has no copy of into a Lost and Found "
                   "folder.",
    "core":        False,
    "requires":    [],
    "pip":         [],
}

_DDL = """
CREATE TABLE IF NOT EXISTS lost_found_items (
    object   TEXT PRIMARY KEY,   -- the tier file
    tier     TEXT,
    size     INTEGER,
    sha256   TEXT,
    action   TEXT,               -- moved | duplicate | ambiguous
    rel_path TEXT,               -- moved: its new library path
    match    TEXT,               -- duplicate / ambiguous: the library path(s) with its bytes
    reason   TEXT,               -- why restore could not put it back
    at       REAL
);
CREATE INDEX IF NOT EXISTS idx_lost_found_at ON lost_found_items(at);
"""

## @brief Seconds between checks of the schedule.
TICK = 3600


def _tiering():
    import tiering
    return tiering


def _size_index(media_dir, object_dir):
    """! @brief {size: [abs path]} of every library file (links followed; dot folders,
    tier stores and dangling links left out)."""
    out = {}
    for dirpath, dirs, names in os.walk(media_dir):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != object_dir]
        for n in names:
            if n.startswith("."):
                continue
            p = os.path.join(dirpath, n)
            try:
                out.setdefault(os.stat(p).st_size, []).append(p)
            except OSError:
                pass
    return out


def _sha256_file(path, cache):
    """! @brief sha256 of a library file, cached for one scan."""
    real = os.path.realpath(path)
    if real in cache:
        return cache[real]
    import hashlib
    h = hashlib.sha256()
    try:
        with open(real, "rb") as fh:
            for buf in iter(lambda: fh.read(4 * 1024 * 1024), b""):
                h.update(buf)
        cache[real] = h.hexdigest()
    except OSError:
        cache[real] = None
    return cache[real]


def _free_name(media_dir, rel):
    """! @brief `rel`, or "name (2).ext", "name (3).ext"... when the path is taken."""
    base, ext = os.path.splitext(rel)
    n, cand = 1, rel
    while os.path.lexists(os.path.join(media_dir, cand)):
        n += 1
        cand = f"{base} ({n}){ext}"
    return cand


def _safe_part(s):
    """! @brief A folder / file name part without separators or leading dots."""
    s = "".join("_" if ch in '/\\:*?"<>|' else ch for ch in str(s or "")).strip()
    return s.lstrip(".") or "tier"


class LostAndFound:
    """! @brief The scan, its state and its records (one per process)."""

    def __init__(self, host):
        self.host = host
        self.state = {"busy": False, "last": None, "last_report": None, "error": None}
        self.lock = threading.Lock()

    # -- settings -----------------------------------------------------------------
    def folder(self):
        return _safe_part(self.host.config.get("lostfound_folder") or "Lost and Found")

    def discard_duplicates(self):
        v = self.host.config.get("lostfound_discard_duplicates")
        return True if v is None else bool(v)

    def interval_hours(self):
        try:
            return max(0.0, float(self.host.config.get("lostfound_interval_hours") or 0))
        except (TypeError, ValueError):
            return 24.0

    # -- the scan ---------------------------------------------------------------
    def _unlinked(self, tr, cfg):
        """! @brief [(object, reason)] for tier files nothing links to that were not
        deleted on purpose (no restore attempted: the dry run)."""
        referenced = tr._referenced_objects(self.host.media_dir)
        out = []
        for obj in tr._store_objects(cfg):
            if os.path.realpath(obj) in referenced:
                continue
            try:
                if os.path.getsize(obj) == 0:
                    continue
            except OSError:
                continue
            rec = tr._manifest_record(obj, cfg)
            if rec and rec[1]:
                continue
            out.append((obj, "not linked from the library"))
        return out

    def _match(self, tr, sha, size, sizes, cache):
        """! @brief ("duplicate", [rel]) / ("ambiguous", [rel]) / (None, [])."""
        media_dir = self.host.media_dir
        rel_of = lambda p: os.path.relpath(p, media_dir).replace("\\", "/")
        missing = []
        try:
            rows = self.host.db().execute("SELECT rel_path FROM files WHERE sha256=?", (sha,)).fetchall()
        except Exception:
            rows = []
        for r in rows:
            rel = r[0]
            if tr.is_object_path(rel) or not tr._is_library_rel(rel):
                continue
            if os.path.exists(os.path.join(media_dir, rel)):
                return "duplicate", [rel]
            missing.append(rel)
        for p in sizes.get(size, ()):
            if _sha256_file(p, cache) == sha:
                return "duplicate", [rel_of(p)]
        if missing:
            return "ambiguous", missing
        return None, []

    def scan(self, apply=True):
        """! @brief Sort the lost tier files. apply=False only reports.
        @return the report {moved, duplicates, ambiguous, kept, bytes_moved, items}."""
        tr = _tiering()
        cfg = tr.load_cfg()
        report = {"moved": 0, "duplicates": 0, "ambiguous": 0, "bytes_moved": 0,
                  "bytes_duplicate": 0, "items": [], "applied": apply, "at": time.time()}
        if not cfg["tiers"]:
            report["note"] = "no storage tiers configured"
            return report
        media_dir = self.host.media_dir
        to_index = []
        with tr.exclusive("lost and found"):
            if apply:
                tr.restore_orphans(cfg)
                lost = list(tr._state.get("lost") or [])
            else:
                lost = self._unlinked(tr, cfg)
            if not lost:
                return report
            sizes = _size_index(media_dir, tr.OBJECT_DIR)
            cache = {}
            names = {os.path.realpath(tr._object_root(t["path"])): t["name"] for t in cfg["tiers"]}
            db = self.host.db()
            for obj, reason in lost:
                try:
                    size = os.path.getsize(obj)
                except OSError:
                    continue
                root, _ = tr._tier_root_of(obj, cfg)
                tier = names.get(root, "tier")
                sha = tr._object_sha256(obj, cfg)
                if not sha:
                    continue
                kind, where = self._match(tr, sha, size, sizes, cache)
                item = {"object": obj, "tier": tier, "size": size, "sha256": sha,
                        "reason": reason, "match": ", ".join(where), "rel_path": ""}
                if kind == "duplicate":
                    item["action"] = "duplicate"
                    report["duplicates"] += 1
                    report["bytes_duplicate"] += size
                    if apply and self.discard_duplicates():
                        tr.discard(obj, cfg)
                        item["action"] = "duplicate_discarded"
                elif kind == "ambiguous":
                    item["action"] = "ambiguous"
                    report["ambiguous"] += 1
                else:
                    item["action"] = "moved" if apply else "would_move"
                    rec = tr._manifest_record(obj, cfg)
                    name = os.path.basename(rec[0]) if rec and rec[0] else os.path.basename(obj)
                    rel = f"{self.folder()}/{_safe_part(tier)}/{_safe_part(name)}"
                    if apply:
                        rel = _free_name(media_dir, rel)
                        link = os.path.join(media_dir, rel)
                        try:
                            os.makedirs(os.path.dirname(link), exist_ok=True)
                            os.symlink(obj, link)
                        except OSError as e:
                            self.host.logger.error(f"lost_found: link {rel} -> {obj}: {e}")
                            item["action"] = "error"
                            item["reason"] = f"{reason}; link failed: {e}"
                        else:
                            tr.remember(obj, rel, cfg)
                            to_index.append(rel)
                            self.host.logger.info(f"lost_found: {obj} -> {rel}")
                    item["rel_path"] = rel
                    if item["action"] in ("moved", "would_move"):
                        report["moved"] += 1
                        report["bytes_moved"] += size
                report["items"].append(item)
                if apply:
                    db.execute(
                        "INSERT OR REPLACE INTO lost_found_items (object, tier, size, sha256, action, "
                        "rel_path, match, reason, at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (obj, tier, size, sha, item["action"], item["rel_path"], item["match"],
                         reason, report["at"]))
            if apply:
                db.commit()
        for rel in to_index:              # after the tier stores are free again
            try:
                self.host.core.index_file(rel, force=True)
            except Exception as e:
                self.host.logger.warning(f"lost_found: index {rel}: {e}")
        return report

    def run(self, apply=True):
        """! @brief scan() once at a time, keeping the last report for the status view.
        @return (report or None, error or None)."""
        if not self.lock.acquire(blocking=False):
            return None, "a scan is already running"
        self.state.update(busy=True, error=None)
        try:
            rep = self.scan(apply=apply)
            self.state.update(last=time.time(), last_report=rep)
            if apply and (rep["moved"] or rep["duplicates"] or rep["ambiguous"]):
                self.host.logger.info(
                    f"lost_found: moved {rep['moved']} to {self.folder()}/, "
                    f"{rep['duplicates']} spare copies, {rep['ambiguous']} left (several homes)")
            return rep, None
        except _tiering().busy as e:
            self.state["error"] = f"storage tiering is busy ({e}); try again when it is idle"
            return None, self.state["error"]
        except Exception as e:
            self.host.logger.error(f"lost_found: scan failed: {e}")
            self.state["error"] = str(e)
            return None, str(e)
        finally:
            self.state["busy"] = False
            self.lock.release()

    def start_run(self, apply=True):
        threading.Thread(target=self.run, kwargs={"apply": apply},
                         name="lost-found", daemon=True).start()

    def loop(self):
        """! @brief The schedule: a scan every `lostfound_interval_hours` (0: by hand only)."""
        while True:
            time.sleep(TICK)
            hours = self.interval_hours()
            if not hours:
                continue
            if self.state["last"] and time.time() - self.state["last"] < hours * 3600:
                continue
            self.run(apply=True)


def _gb(n):
    return f"{(n or 0) / 1e9:.2f} GB"


def register(host):
    """! @brief Settings, the Storage-pane block (status and buttons), the schedule."""
    core = host.core

    def tr(key, **params):
        return core.t("lost_found." + key, None, **params)

    host.add_table(_DDL, kind="state")
    lf = LostAndFound(host)

    def _hours(v):
        return max(0.0, float(v or 0))

    def _folder(v):
        v = _safe_part(v or "Lost and Found")
        if "/" in v or "\\" in v:
            raise ValueError("one folder name, no slashes")
        return v

    host.add_config_key("lostfound_folder", default="Lost and Found", validate=_folder)
    host.add_config_key("lostfound_interval_hours", default=24, validate=_hours)
    def _bool(v):
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "on")
        return bool(v)

    host.add_config_key("lostfound_discard_duplicates", default=True, validate=_bool)
    host.add_settings_field(key="lostfound_folder", label=tr("fields.folder"), pane="module",
                            help=tr("fields.folder_help"))
    host.add_settings_field(key="lostfound_interval_hours", label=tr("fields.interval"),
                            kind="number", pane="module", help=tr("fields.interval_help"))
    host.add_settings_field(key="lostfound_discard_duplicates", label=tr("fields.discard"),
                            kind="toggle", pane="module", help=tr("fields.discard_help"))

    def view():
        st = lf.state
        rep = st["last_report"]
        rows = [{"label": tr("ui.last_scan"),
                 "value": time.strftime("%Y-%m-%d %H:%M", time.localtime(st["last"])) if st["last"]
                 else tr("ui.never")}]
        if rep:
            pre = "" if rep.get("applied") else tr("ui.dry_run") + " "
            rows += [
                {"label": pre + tr("ui.moved"), "value": f"{rep['moved']} ({_gb(rep['bytes_moved'])})",
                 "tone": "warn" if rep["moved"] else "ok"},
                {"label": pre + tr("ui.duplicates"),
                 "value": f"{rep['duplicates']} ({_gb(rep['bytes_duplicate'])})"},
                {"label": pre + tr("ui.ambiguous"), "value": str(rep["ambiguous"]),
                 "tone": "warn" if rep["ambiguous"] else "ok"},
            ]
        if st["error"]:
            rows.append({"label": tr("ui.error"), "value": st["error"], "tone": "danger"})
        recent = host.db().execute(
            "SELECT action, tier, size, rel_path, match, object FROM lost_found_items "
            "ORDER BY at DESC LIMIT 50").fetchall()
        table = None
        src = recent if recent else []
        if not recent and rep and not rep.get("applied"):
            src = [(i["action"], i["tier"], i["size"], i["rel_path"], i["match"], i["object"])
                   for i in rep["items"][:50]]
        if src:
            table = {"head": [tr("ui.col_action"), tr("ui.col_tier"), tr("ui.col_size"),
                              tr("ui.col_where"), tr("ui.col_file")],
                     "rows": [[tr("action." + r[0]), r[1], _gb(r[2]), r[3] or r[4] or "", r[5]]
                              for r in src]}
        return {"success": True, "view": {"busy": st["busy"], "rows": rows, "table": table,
                                          "note": tr("ui.note", folder=lf.folder())}}

    def act_check(_body=None):
        if lf.state["busy"]:
            return {"success": False, "error": tr("ui.running")}
        lf.start_run(apply=False)
        return {"success": True, "message": tr("ui.started_check")}

    def act_scan(_body=None):
        if lf.state["busy"]:
            return {"success": False, "error": tr("ui.running")}
        lf.start_run(apply=True)
        return {"success": True, "message": tr("ui.started_scan", folder=lf.folder())}

    host.add_route("/api/lost_found/status", lambda: jsonify(view()), feature="settings.storage")
    host.add_settings_section(
        "storage", "lost_found", title=tr("ui.title"), text=tr("ui.text"),
        status_url="/api/lost_found/status", poll=2, feature="settings.storage",
        actions=[{"id": "check", "label": tr("ui.check"), "run": act_check},
                 {"id": "scan", "label": tr("ui.scan"), "run": act_scan, "variant": "primary",
                  "confirm": tr("ui.scan_confirm", folder=lf.folder())}])

    host.on_startup(lambda: threading.Thread(target=lf.loop, name="lost-found-schedule",
                                             daemon=True).start())
    host.provide_service("lost_found", {"scan": lf.scan, "run": lf.run})
    host.logger.info("lost_found module registered")