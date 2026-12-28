"""! @file
@brief Server stats and jobs: a dashboard of what the background processor is
running (and what is slow) plus server statistics.
======================================================================
The thread manager counts every job it dispatches per worker source (started,
done, failed, durations, the last error) and keeps the last 200 finished jobs;
this module shows them in Settings -> Stats & jobs (Admin group) with a Pause /
Resume switch and a priority (0-10, Raise / Lower) per source, the jobs running
right now with their elapsed time, the loaded models with an Unload button, the
upload queue by status, and the memory / VRAM / DB connection budgets as bars. A second
panel shows the server: library counts per media kind and bytes, disk free /
total under the media folder, the DB and thumbnail cache sizes, users (with
per-user usage when the quotas module is on), loaded models, enabled modules,
uptime, version and platform.

The library size is measured in a background thread at startup and every six
hours (sum of the file sizes of every `files` row) and cached in the module's
`stats_cache` table so a request never walks a big library; until the first
measurement finishes the `quota_files` table (quotas module) or the tiering
status serve as a fallback. Nothing here requires another module: ownership,
quotas, tiering and an `about` service are used only when present.

Routes: GET /api/stats/jobs, POST /api/stats/jobs/pause|resume {source},
POST /api/stats/jobs/priority {source, priority | delta | reset},
POST /api/stats/models/unload {key},
GET /api/stats/server, GET /api/stats/slow?n=20 (feature "stats"; the POST
routes and the per-user table are admin only). An Info section "Server"
(files, uptime, version) is added through the info.sections event.
"""
import json
import os
import platform
import shutil
import sys
import threading
import time

from flask import jsonify, request

from modules import ui_kit as ui

import model_registry

MANIFEST = {
    "id":          "stats",
    "name":        "Server stats & jobs",
    "version":     "1.1.0",
    "description": "Jobs dashboard and server statistics.",
    "core":        False,
    "requires":    [],
    "after":       ["quotas", "version"],
    "pip":         [],
    "assets":      [],
}

FEATURE = "stats"
TAB = "stats"
PROCESS_START = time.time()
MEASURE_EVERY = 6 * 3600.0
CACHE_KEY_LIBRARY = "library_bytes"
MEDIA_KINDS = ("image", "video", "audio", "book")


def _table_exists(db, name):
    """! @brief True when a table of that name exists in the DB."""
    r = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    return r is not None


def _column_exists(db, table, column):
    """! @brief True when `table` has `column`."""
    try:
        return any(r[1] == column for r in db.execute("PRAGMA table_info(%s)" % table))
    except Exception:
        return False


def _file_size(path):
    """! @brief Size of a file in bytes, 0 when unreadable."""
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _disk(path):
    """! @brief {free, total, used} for the disk holding `path` (zeros when unknown)."""
    q = path or "."
    while q and not os.path.exists(q):
        parent = os.path.dirname(q)
        if not parent or parent == q:
            q = "."
            break
        q = parent
    try:
        u = shutil.disk_usage(q)
        return {"free": u.free, "total": u.total, "used": u.total - u.free}
    except OSError:
        return {"free": 0, "total": 0, "used": 0}


def slowest(history, n=20):
    """! @brief The `n` slowest finished jobs of a history list, longest first."""
    return sorted(history, key=lambda h: -(h.get("seconds") or 0))[:max(0, int(n))]


def source_averages(stats):
    """! @brief [{source, avg_seconds, max_seconds, finished, failed}] slowest average first."""
    rows = []
    for name, s in stats.items():
        finished = (s.get("done") or 0) + (s.get("failed") or 0)
        rows.append({"source": name, "avg_seconds": s.get("avg_seconds"),
                     "max_seconds": s.get("max_seconds"), "finished": finished,
                     "failed": s.get("failed") or 0, "running": s.get("running") or 0,
                     "paused": bool(s.get("paused"))})
    rows.sort(key=lambda r: -(r["avg_seconds"] or 0))
    return rows


def register(host):
    """! @brief Feature, settings tab, cache table, the measurement thread, routes and the Info section."""
    core = host.core
    log = host.logger
    tm = host.thread_manager
    db = host.db

    host.register_feature(FEATURE, "Server stats & jobs", section="admin", section_label="Admin",
                          default="read", role_defaults={"viewer": "block", "uploader": "block"})
    host.add_settings_tab(TAB, "Stats & jobs", icon="", admin_only=True, group="admin")
    host.add_table("""
        CREATE TABLE IF NOT EXISTS stats_cache (
            key     TEXT PRIMARY KEY,
            value   TEXT NOT NULL DEFAULT '{}',
            updated REAL NOT NULL DEFAULT 0
        );""", kind="cache")

    measure_lock = threading.Lock()
    measuring = {"on": False}

    # -- helpers ---------------------------------------------------------------------
    def cache_get(key):
        """! @brief (value, updated) from stats_cache, or (None, 0)."""
        try:
            r = db().execute("SELECT value, updated FROM stats_cache WHERE key=?", (key,)).fetchone()
        except Exception:
            return None, 0.0
        if r is None:
            return None, 0.0
        try:
            return json.loads(r["value"]), float(r["updated"] or 0)
        except (TypeError, ValueError):
            return None, 0.0

    def cache_set(key, value):
        d = db()
        d.execute("INSERT INTO stats_cache(key, value, updated) VALUES(?,?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated=excluded.updated",
                  (key, json.dumps(value), time.time()))
        d.commit()

    def measure_library():
        """! @brief Walk every `files` row and sum the sizes on disk; stored in stats_cache."""
        with measure_lock:
            measuring["on"] = True
            t0 = time.time()
            total = files = missing = 0
            try:
                rels = [r[0] for r in db().execute("SELECT rel_path FROM files")]
                for rel in tm.paced(rels):
                    fp = host.safe_path(host.media_dir, rel)
                    n = _file_size(fp) if fp else 0
                    if n:
                        total += n
                        files += 1
                    else:
                        missing += 1
                val = {"bytes": total, "files": files, "missing": missing,
                       "seconds": round(time.time() - t0, 3), "source": "walk"}
                cache_set(CACHE_KEY_LIBRARY, val)
                return val
            finally:
                measuring["on"] = False

    def _measure_quiet():
        try:
            v = measure_library()
            log.info("stats: library measured: %d files, %d bytes in %.1fs" % (v["files"], v["bytes"], v["seconds"]))
        except Exception as e:
            log.error("stats: library measurement failed: %s" % e)

    host.on_startup(lambda: tm.every("stats_measure", MEASURE_EVERY, _measure_quiet, priority=10, first=0))

    def library_bytes():
        """! @brief {bytes, source, updated, measuring}: the cached walk, else quota_files,
        else the tiering media total, else None."""
        val, updated = cache_get(CACHE_KEY_LIBRARY)
        if val is not None:
            return {"bytes": int(val.get("bytes") or 0), "source": "walk", "updated": updated,
                    "measured_files": int(val.get("files") or 0), "measuring": measuring["on"]}
        d = db()
        if _table_exists(d, "quota_files"):
            r = d.execute("SELECT COALESCE(SUM(bytes), 0) AS b, COUNT(*) AS n FROM quota_files").fetchone()
            if r and int(r["n"] or 0) > 0:
                return {"bytes": int(r["b"] or 0), "source": "quota_files", "updated": None,
                        "measured_files": int(r["n"]), "measuring": measuring["on"]}
        tiering = getattr(core, "tiering", None)
        try:
            if tiering is not None and (tiering.load_cfg() or {}).get("enabled"):
                media = (tiering.status() or {}).get("media") or {}
                if media.get("bytes") is not None:
                    return {"bytes": int(media["bytes"]), "source": "tiering", "updated": None,
                            "measured_files": int(media.get("files") or 0), "measuring": measuring["on"]}
        except Exception as e:
            log.error("stats: tiering status failed: %s" % e)
        return {"bytes": None, "source": "pending", "updated": None, "measured_files": 0,
                "measuring": measuring["on"]}

    def library_counts():
        """! @brief {files, images, videos, audio, books} from the files table."""
        d = db()
        out = {"files": 0, "images": 0, "videos": 0, "audio": 0, "books": 0}
        if _column_exists(d, "files", "media_kind"):
            for r in d.execute("SELECT COALESCE(media_kind, 'image') AS k, COUNT(*) AS n FROM files GROUP BY k"):
                k, n = r["k"], int(r["n"])
                out["files"] += n
                if k == "video":
                    out["videos"] += n
                elif k == "audio":
                    out["audio"] += n
                elif k == "book":
                    out["books"] += n
                else:
                    out["images"] += n
        else:
            out["files"] = out["images"] = int(d.execute("SELECT COUNT(*) FROM files").fetchone()[0])
        return out

    def upload_queue_counts():
        """! @brief {status: n} of the upload queue (empty when the table is absent)."""
        d = db()
        if not _table_exists(d, "upload_queue"):
            return {}
        return {r["status"]: int(r["n"]) for r in
                d.execute("SELECT status, COUNT(*) AS n FROM upload_queue GROUP BY status")}

    def db_sizes():
        """! @brief {path, bytes, thumbs_db, thumbs_bytes}: the library DB and the thumbnail cache."""
        path = ""
        try:
            for r in db().execute("PRAGMA database_list"):
                if r[1] == "main":
                    path = r[2] or ""
        except Exception:
            path = ""
        if not path:
            path = os.path.join(host.media_dir, "library.db")
        thumbs = os.path.join(os.path.dirname(path) or host.media_dir, "thumbs.db")
        return {"path": path, "bytes": _file_size(path) + _file_size(path + "-wal"),
                "thumbs_db": thumbs, "thumbs_bytes": _file_size(thumbs) + _file_size(thumbs + "-wal")}

    def users_block():
        """! @brief {count, usage?}: accounts and, with the quotas service, each one's usage."""
        out = {"count": None}
        authmgr = getattr(core, "authmgr", None)
        accounts = []
        try:
            accounts = list(authmgr.list_users()) if authmgr is not None else []
            out["count"] = len(accounts)
        except Exception:
            out["count"] = None
        quotas = host.get_service("quotas")
        if quotas is not None and host.is_admin():
            rows = []
            d = db()
            used = {}
            if _table_exists(d, "quota_usage"):
                used = {r["username"]: r for r in d.execute("SELECT username, bytes, files FROM quota_usage")}
            for a in accounts:
                name = a["username"]
                r = used.pop(name, None)
                try:
                    limit = None if a.get("is_admin") else quotas["limit_bytes"](name)
                except Exception:
                    limit = None
                b = int(r["bytes"]) if r else 0
                rows.append({"username": name, "is_admin": bool(a.get("is_admin")), "bytes": b,
                             "files": int(r["files"]) if r else 0, "limit_bytes": limit,
                             "percent": round(100.0 * b / limit, 1) if limit else None})
            for name, r in used.items():
                rows.append({"username": name, "is_admin": False, "bytes": int(r["bytes"]),
                             "files": int(r["files"]), "limit_bytes": None, "percent": None, "orphan": True})
            rows.sort(key=lambda x: -x["bytes"])
            out["usage"] = rows
        return out

    def models_block():
        """! @brief Loaded models from the model registry: [{key, loaded, cost_mb, gpu}] and totals."""
        try:
            rows = [{"key": k, "loaded": bool(l), "cost_mb": float(c or 0), "gpu": bool(gp)}
                    for k, l, c, gp in model_registry.status()]
        except Exception:
            rows = []
        loaded = [r for r in rows if r["loaded"]]
        return {"registered": len(rows), "loaded": len(loaded),
                "loaded_mb": round(sum(r["cost_mb"] for r in loaded), 1), "items": loaded}

    def version_block():
        """! @brief The `about` service's version when a module provides one, else None."""
        about = host.get_service("about")
        if about is None:
            return None
        try:
            if isinstance(about, dict):
                v = about.get("version")
                return v() if callable(v) else v
            v = getattr(about, "version", None)
            return v() if callable(v) else v
        except Exception:
            return None

    def tiering_block():
        """! @brief The tiers' used / budget bytes when tiering is enabled, else None (cheap read)."""
        tiering = getattr(core, "tiering", None)
        try:
            cfg = tiering.load_cfg() if tiering is not None else None
        except Exception:
            cfg = None
        if not cfg or not cfg.get("enabled"):
            return None
        return {"enabled": True, "tiers": [{"name": t.get("name"), "path": t.get("path")}
                                           for t in cfg.get("tiers") or []]}

    def app_usage():
        """! @brief What this app stores in total and what else is on its drive (the shared,
        cached walk the storage limit uses), or None."""
        tiering = getattr(core, "tiering", None)
        try:
            u = tiering.usage(max_age=300.0) if tiering is not None else None
        except Exception as e:
            log.error("stats: storage usage failed: %s" % e)
            return None
        return {k: u[k] for k in ("total", "library", "outside", "at")} if u else None

    def server_stats():
        """! @brief The /api/stats/server payload."""
        counts = library_counts()
        lib = library_bytes()
        lib.update(counts)
        mods = host.config.get("modules") or {}
        out = {
            "library": lib,
            "disk": {"media_dir": host.media_dir, **_disk(host.media_dir)},
            "db": db_sizes(),
            "users": users_block(),
            "models": models_block(),
            "modules": {"enabled": sum(1 for v in mods.values() if v), "total": len(mods)},
            "uptime_seconds": round(time.time() - PROCESS_START, 1),
            "started": PROCESS_START,
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "tiering": tiering_block(),
            "app": app_usage(),
        }
        v = version_block()
        if v is not None:
            out["version"] = v
        return out

    # -- routes ----------------------------------------------------------------------
    def api_jobs():
        """! @brief Thread manager status, per-source counters, recent history, queue, pressure."""
        return jsonify({"success": True, "status": tm.status(), "sources": tm.source_stats(),
                        "history": tm.history(50), "upload_queue": upload_queue_counts(),
                        "pressure": tm.ingest_pressure(), "paused": tm.paused_sources(),
                        "models": model_registry.details(), "db": core.db_stats(), "now": time.time()})

    def _pause_or_resume(resume):
        body = request.get_json(silent=True) or {}
        name = str(body.get("source") or "").strip()
        if not name:
            return jsonify({"success": False, "error": "source required"}), 400
        if resume:
            tm.resume_source(name)
            ok = True
        else:
            ok = tm.pause_source(name)
        if not ok:
            return jsonify({"success": False, "error": "unknown source '%s'" % name}), 404
        return jsonify({"success": True, "source": name, "paused": tm.paused_sources(),
                        "message": core.t("stats.ui." + ("resumed" if resume else "paused_src"), None, name=name)})

    def api_priority():
        """! @brief Set, raise or lower a source's or task's priority (admin); saved.
        @param source    its name.
        @param priority  0 foreground, 1-4 live (pauses what is below), 5-9 background, 10 only when idle.
        @param delta     change it by this instead.
        @param reset     true: back to its own default."""
        body = request.get_json(silent=True) or {}
        name = str(body.get("source") or "").strip()
        if not tm.known(name):
            return jsonify({"success": False, "error": "unknown source '%s'" % name}), 404
        chosen = tm.priorities()
        now = chosen.pop(name, tm.default_priority(name))
        try:
            if body.get("reset"):
                now = tm.default_priority(name)
            elif body.get("delta") is not None:
                now = max(tm.FOREGROUND, min(tm.IDLE_ONLY, now + int(body.get("delta"))))
            else:
                now = tm.clean_priority(body.get("priority"))
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "priority must be 0-10"}), 400
        if now != tm.default_priority(name):
            chosen[name] = now
        host.set_config("job_priorities", chosen)
        return jsonify({"success": True, "source": name, "priority": now,
                        "message": core.t("stats.ui.priority_set", None, name=name, n=now)})

    def api_unload():
        """! @brief Unload one model that is not in use (admin).
        @param key  its registry key."""
        key = str((request.get_json(silent=True) or {}).get("key") or "")
        if not any(m["key"] == key for m in model_registry.details()):
            return jsonify({"success": False, "error": core.t("stats.ui.not_loaded", None)}), 404
        if model_registry.in_use(key):
            return jsonify({"success": False, "error": core.t("stats.ui.model_busy", None)}), 409
        model_registry.unload(key)
        return jsonify({"success": True, "message": core.t("stats.ui.unloaded", None, name=key)})

    def api_pause():
        """! @brief Pause a worker source (admin)."""
        return _pause_or_resume(False)

    def api_resume():
        """! @brief Resume a paused worker source (admin)."""
        return _pause_or_resume(True)

    def api_server():
        """! @brief Server statistics (library, disk, DB, users, models, uptime, version)."""
        return jsonify({"success": True, **server_stats()})

    def api_slow():
        """! @brief The slowest finished jobs (?n=20) and the per-source averages, slowest first."""
        try:
            n = max(1, min(200, int(request.args.get("n", 20))))
        except (TypeError, ValueError):
            n = 20
        return jsonify({"success": True, "jobs": slowest(tm.history(), n),
                        "sources": source_averages(tm.source_stats())})

    def api_measure():
        """! @brief Re-measure the library size now, in the background (admin)."""
        if measuring["on"]:
            return jsonify({"success": True, "measuring": True})
        tm.start("stats_measure", _measure_quiet)
        return jsonify({"success": True, "measuring": True})

    host.add_route("/api/stats/jobs", api_jobs, feature=FEATURE)
    host.add_route("/api/stats/jobs/pause", api_pause, methods=["POST"], feature=FEATURE, level="write",
                   admin=True)
    host.add_route("/api/stats/jobs/resume", api_resume, methods=["POST"], feature=FEATURE, level="write",
                   admin=True)
    host.add_route("/api/stats/jobs/priority", api_priority, methods=["POST"], feature=FEATURE, level="write",
                   admin=True)
    host.add_route("/api/stats/models/unload", api_unload, methods=["POST"], feature=FEATURE, level="write",
                   admin=True)
    host.add_route("/api/stats/server", api_server, feature=FEATURE)
    host.add_route("/api/stats/slow", api_slow, feature=FEATURE)
    host.add_route("/api/stats/measure", api_measure, methods=["POST"], feature=FEATURE, level="write",
                   admin=True)

    _declare_ui(host, api_jobs, api_server)

    # -- Settings -> Info ------------------------------------------------------------
    def _info_section():
        counts = library_counts()
        up = int(time.time() - PROCESS_START)
        rows = [{"label": "Files", "value": "%d (%d images, %d videos, %d audio, %d books)"
                 % (counts["files"], counts["images"], counts["videos"], counts["audio"], counts["books"])},
                {"label": "Uptime", "value": "%dd %02dh %02dm" % (up // 86400, (up % 86400) // 3600, (up % 3600) // 60)}]
        v = version_block()
        if v is not None:
            rows.append({"label": "Version", "value": str(v)})
        rows.append({"label": "Python", "value": sys.version.split()[0]})
        return {"id": "server", "title": "Server",
                "description": "More in Settings -> Stats & jobs.", "rows": rows, "feature": FEATURE}
    host.on("info.sections", _info_section)

    host.provide_service("stats", {"server_stats": server_stats, "measure_library": measure_library,
                                   "library_bytes": library_bytes})
    log.info("stats module registered")


def _fmt_bytes(b):
    """! @brief 1536 -> "1.5 KB"."""
    b, i, units = float(b or 0), 0, ("B", "KB", "MB", "GB", "TB")
    while b >= 1024 and i < len(units) - 1:
        b, i = b / 1024, i + 1
    return "{:.1f} {}".format(b, units[i]) if i else "{} B".format(int(b))


def _fmt_secs(s):
    """! @brief Seconds as "1.23 s"; "-" when unknown."""
    return "-" if s is None else ("{} s".format(round(s)) if s >= 100 else "{:.2f} s".format(s))


def _fmt_uptime(s):
    """! @brief Seconds as "2d 03h 04m"."""
    s = max(0, int(s or 0))
    d, h, m = s // 86400, (s % 86400) // 3600, (s % 3600) // 60
    return ("{}d ".format(d) if d else "") + "{:02d}h {:02d}m".format(h, m)


def R(x):
    """! @brief round() for display: an unbounded figure (inf headroom) stays as it is."""
    try:
        return round(x)
    except (OverflowError, ValueError, TypeError):
        return x


def _declare_ui(host, jobs_route, server_route):
    """! @brief Settings > Stats & jobs, declared (no script), as the tab was: two panels side
    by side - Jobs (memory / VRAM / pool bars, a one-line summary, then a box of fixed
    height with four tabs - Sources with Pause / Resume and the priority, Running, Recent,
    Models with Unload - scrolling inside it; re-read every 3 s) and Server (counts, storage bars, DB, users, models)."""
    def T(key, **p):
        """! @brief A translated UI string."""
        return host.core.t("stats.ui." + key, None, **p)

    def C(key):
        """! @brief A translated column header."""
        return T("col." + key)

    def bar(label, used, total, text):
        """! @brief A usage bar item."""
        return {"title": label, "lines": [text], "progress": {"done": used, "total": total} if total else None,
                "tone": "danger" if total and used / total > 0.9 else None}

    def when(t):
        """! @brief A clock time for a timestamp, or "-"."""
        return time.strftime("%H:%M:%S", time.localtime(t)) if t else "-"

    def jobs():
        """! @brief The jobs view."""
        d = jobs_route().get_json()
        st, p = d["status"], d.get("pressure") or {}
        items = [bar(T("memory"), st["rss_mb"] + st["committed_mb"], st["mem_budget_mb"],
                     T("mem_text", used=R(st["rss_mb"]), committed=R(st["committed_mb"]),
                       budget=st["mem_budget_mb"], headroom=R(st["mem_headroom_mb"])))
                 if st.get("mem_budget_mb", 0) > 0 else
                 bar(T("memory"), 0, 0, T("mem_no_budget", used=R(st.get("rss_mb") or 0)))]
        if st.get("vram_budget_mb", 0) > 0:
            items.append(bar(T("vram"), st["committed_vram_mb"], st["vram_budget_mb"],
                             T("vram_text", used=R(st["committed_vram_mb"]), budget=st["vram_budget_mb"],
                               headroom=R(st["vram_headroom_mb"]))))
        items.append(bar(T("pool"), p.get("busy") or 0, p.get("spare") or 0,
                         T("pool_text", busy=p.get("busy") or 0, spare=p.get("spare") or 0,
                           total=st.get("max_slots") or 0, reserved=st.get("reserved") or 0)
                         + (T("saturated") if p.get("saturated") else "")))
        db = d.get("db") or {}
        items.append(bar(T("db_conns"), db.get("open") or 0, db.get("limit") or 0,
                         T("db_conns_text", open=db.get("open") or 0, limit=db.get("limit") or 0,
                           peak=db.get("peak") or 0, waiting=db.get("waiting") or 0)))
        w = db.get("write") or {}
        items.append(bar(T("db_writes"), w.get("waited") or 0, w.get("writes") or 0,
                         T("db_writes_text", writes=w.get("writes") or 0, waited=w.get("waited") or 0,
                           now=w.get("waiting") or 0, wait=_fmt_secs(w.get("longest_wait") or 0),
                           hold=_fmt_secs(w.get("longest_hold") or 0))
                         + (T("db_slowest", what=w["slowest"]) if w.get("slow") else "")))
        sources = d.get("sources") or {}
        names = sorted(sources)
        rows = []
        for n in names:
            s = sources[n]
            yielding = any(j.get("yielding") for j in s.get("running_jobs") or [])
            state = T("paused") if s.get("paused") else T("yielding") if yielding else \
                T("waiting") if s.get("waiting") else T("error") if s.get("last_error") else ""
            p = s["priority"]
            acts = [ui.row_action(T("resume" if s.get("paused") else "pause"),
                                  url="/api/stats/jobs/" + ("resume" if s.get("paused") else "pause"),
                                  body={"source": n}, variant="ok" if s.get("paused") else "warn")]
            if p > 0:
                acts.append(ui.row_action(T("raise"), url="/api/stats/jobs/priority",
                                          body={"source": n, "delta": -1}, title=T("raise_help")))
            if p < 10:
                acts.append(ui.row_action(T("lower"), url="/api/stats/jobs/priority",
                                          body={"source": n, "delta": 1}, title=T("lower_help")))
            if s.get("overridden"):
                acts.append(ui.row_action(T("reset"), url="/api/stats/jobs/priority",
                                          body={"source": n, "reset": True},
                                          title=T("reset_help", n=s["default_priority"])))
            rows.append({"cells": [n, p, s.get("running") or "", s["done"], s["failed"], _fmt_secs(s.get("avg_seconds")),
                                   _fmt_secs(s.get("last_seconds")), _fmt_secs(s.get("max_seconds")), state],
                         "tone": "warn" if s.get("paused") or yielding else (None if s.get("running") else "muted"),
                         "actions": acts})
        running = [(n, j) for n in names for j in sources[n].get("running_jobs") or []]
        running.sort(key=lambda x: -(x[1].get("seconds") or 0))
        by_source = {}
        for n, _j in running:
            by_source[n] = by_source.get(n, 0) + 1
        q = d.get("upload_queue") or {}
        paused_n = sum(1 for n in names if sources[n].get("paused"))
        summary = T("sum_running", n=len(running)) + \
            (" ({})".format(", ".join("{} {}".format(k, by_source[k]) for k in sorted(by_source))) if running else "") + \
            " \u00b7 " + T("sum_busy", n=sum(1 for n in names if sources[n].get("running")), total=len(names)) + \
            (", " + T("n_paused", n=paused_n) if paused_n else "") + \
            " \u00b7 " + T("sum_queue") + " " + (", ".join("{} {}".format(k, v) for k, v in q.items()) or T("empty"))
        hist = d.get("history") or []
        models = d.get("models") or []
        tabs = [
            {"id": "sources", "label": "{} ({})".format(T("tab_sources"), len(names)), "view": {
                "table": {"head": [C("source"), C("priority"), C("running"), C("done"), C("failed"), C("avg"), C("last"), C("max"),
                                   C("state")], "rows": rows} if rows else None,
                "note": T("priority_note") if names else T("no_sources")}},
            {"id": "running", "label": "{} ({})".format(T("tab_running"), len(running)), "view": {
                "table": {"head": [C("source"), C("key"), C("elapsed")], "rows": [
                    [n + (" ({})".format(T("yielding")) if j.get("yielding") else ""), j.get("key") or "",
                     _fmt_secs(j.get("seconds"))] for n, j in running]} if running else None,
                "note": None if running else T("nothing_running")}},
            {"id": "history", "label": "{} ({})".format(T("tab_recent"), len(hist)), "view": {
                "table": {"head": [C("started"), C("source"), C("key"), C("time"), C("result")], "rows": [
                    {"cells": [when(j.get("started")), j["source"], j.get("key") or "", _fmt_secs(j.get("seconds")),
                               T("ok") if j.get("ok") else (j.get("error") or "")[:60]],
                     "tone": None if j.get("ok") else "danger"} for j in hist]} if hist else None,
                "note": None if hist else T("nothing_finished")}},
            {"id": "models", "label": "{} ({})".format(T("tab_models"), len(models)), "view": {
                "table": {"head": [C("model"), C("size"), C("device"), C("idle"), C("state")], "rows": [
                    {"cells": [m["key"], "{} MB".format(R(m["cost_mb"])), "GPU" if m["gpu"] else "CPU",
                               _fmt_uptime(m["idle_seconds"]), T("in_use") if m["in_use"] else ""],
                     "actions": [] if m["in_use"] else [
                         ui.row_action(T("unload"), url="/api/stats/models/unload", body={"key": m["key"]})]}
                    for m in models]} if models else None,
                "note": None if models else T("no_models")}},
        ]
        return {"live": True, "items": items,
                "lines": [T("gpu_line", gpu=st.get("gpu_kind") or T("none"), state=T("idle" if st.get("idle") else "active"),
                            s=R(st.get("seconds_since_activity") or 0)), summary],
                "tabs": tabs}

    def server():
        """! @brief The server stats view."""
        d = server_route().get_json()
        lib, disk, dbi = d.get("library") or {}, d.get("disk") or {}, d.get("db") or {}
        users, models = d.get("users") or {}, d.get("models") or {}
        items = [bar(T("drive"), disk.get("used") or 0, disk.get("total") or 0,
                     T("drive_text", used=_fmt_bytes(disk.get("used")), free=_fmt_bytes(disk.get("free")),
                       total=_fmt_bytes(disk.get("total"))))]
        if d.get("app"):
            items.append(bar(T("app"), d["app"].get("total") or 0, disk.get("total") or 0,
                             T("app_text", total=_fmt_bytes(d["app"].get("total")),
                               outside=_fmt_bytes(d["app"].get("outside")))))
        items.append(bar(T("library"), lib.get("bytes") or 0, disk.get("total") or 0,
                         T("measuring") if lib.get("bytes") is None else
                         "{} ({})".format(_fmt_bytes(lib["bytes"]), lib.get("source") or "")))
        mods = d.get("modules") or {}
        lines = [T("files", n=lib.get("files") or 0, images=lib.get("images") or 0, videos=lib.get("videos") or 0,
                   audio=lib.get("audio") or 0, books=lib.get("books") or 0),
                 T("db_line", size=_fmt_bytes(dbi.get("bytes")), path=dbi.get("path") or "",
                   thumbs=_fmt_bytes(dbi.get("thumbs_bytes"))),
                 T("users_line", users="-" if users.get("count") is None else users["count"],
                   mods=mods.get("enabled") or 0, mods_total=mods.get("total") or 0, models=models.get("loaded") or 0,
                   models_total=models.get("registered") or 0, mb=models.get("loaded_mb") or 0)]
        lines += ["  {} - {} MB{}".format(m["key"], R(m["cost_mb"]), " (gpu)" if m.get("gpu") else "")
                  for m in models.get("items") or []]
        lines.append(T("uptime", t=_fmt_uptime(d.get("uptime_seconds")))
                     + (T("version", v=d["version"]) if d.get("version") is not None else "")
                     + "; Python {}; {}".format(d.get("python"), d.get("platform")))
        usage = users.get("usage") or []
        return {"lines": lines, "items": items,
                "table": {"head": [T("per_user"), C("files"), C("size"), C("limit")], "rows": [
                    [u["username"] + (T("is_admin") if u.get("is_admin") else "") + (T("orphan") if u.get("orphan") else ""),
                     u["files"], _fmt_bytes(u["bytes"]),
                     T("of_limit", limit=_fmt_bytes(u["limit_bytes"]), pct=u["percent"])
                     if u.get("limit_bytes") is not None else T("no_limit")] for u in usage]} if usage else None}

    host.add_panel("stats_panel", "Stats & jobs", place="settings:" + TAB, feature=FEATURE, columns=2, blocks=[
        ui.text(T("jobs"), id="jobs_h", tone="ok"),
        ui.status(jobs, id="jobs", poll=3),
        ui.text(T("server"), id="server_h", tone="ok"),
        ui.status(server, id="server"),
    ])