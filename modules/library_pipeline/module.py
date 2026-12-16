"""! @file
@brief Library pipeline: organise the whole library - automatic albums from trips,
events, places, people and look-alikes, judged and named by the LLM, then tags,
folders and a per-photo pipeline run that knows what the group is.

The per-photo pipeline (modules/pipeline) looks at one image at a time. This
one runs over the library and uses what only the library knows - taken dates
and GPS across files, the map module's place names, the people module's named
faces, the embedding module's vectors, the albums that already exist - to:

  * group the files (engine.py nodes over clustering.py),
  * keep the groups that fit a rule and name them (the `llm` service, with a
    contact sheet of each group; without an LLM the groups are named from a
    template of their place and dates),
  * plan actions: create or update albums, tag the members, move them into
    folders, and run the per-photo pipeline on them with the group as context
    ("part of 'Lisbon, June 2024', with Ana and Rui").

A run only plans. The plan is a preview the admin applies entry by entry (or
all at once); in automatic mode the library is re-planned on an interval while
the server is idle and, with "apply", the plan is applied straight away (moves
only when Settings allow them). Albums the pipeline made are remembered in
`library_pipeline_albums`, so a re-run updates them instead of making copies,
and a group that is already mostly one of the user's albums is left alone.

It is a task pipeline ("library", steps.py): its steps are edited in Settings ->
Pipeline with the other task pipelines, on the same node editor as the per-photo
pipeline. The library/1 graph it used to have (the `library_pipeline_graph`
setting) becomes that pipeline's step list once; engine.py keeps the node
implementations the steps run.
"""

import io
import json
import os
import threading
import time

import numpy as np
from flask import jsonify, request
from PIL import Image

from . import clustering as cl
from . import engine
from . import steps as lsteps
from .library import Library

MANIFEST = {
    "id":          "library_pipeline",
    "name":        "Library pipeline (automatic albums)",
    "version":     "1.1.0",
    "description": "Groups trips, events, places and people, names them with the LLM, and creates "
                   "albums, tags and folders from them.",
    "core":        False,
    "requires":    ["pipeline", "task_pipeline"],
    "after":       ["albums", "embedding", "map", "ownership", "people", "pipeline_graph",
                    "rating", "tagging", "vlm"],
    "pip":         [],
    "assets":      ["library_pipeline.js", "library_pipeline.css"],
}

FEATURE = "settings.pipeline"
AUTO_MODES = [{"value": "off", "label": "Off"},
              {"value": "preview", "label": "Plan only (review and apply by hand)"},
              {"value": "apply", "label": "Plan and apply"}]
IDLE_SECONDS = 300
TICK_SECONDS = 60
CELL = 256
MAX_LLM_FAILS = 2
UPDATE_SHARE = 0.5        # an auto album holding this share of a group is that group's album

DDL = """
CREATE TABLE IF NOT EXISTS library_pipeline_albums (
    album    TEXT PRIMARY KEY,
    group_id TEXT NOT NULL DEFAULT '',
    created  REAL,
    updated  REAL
);
CREATE TABLE IF NOT EXISTS library_pipeline_runs (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    started  REAL NOT NULL,
    finished REAL,
    mode     TEXT NOT NULL DEFAULT 'preview',
    status   TEXT NOT NULL DEFAULT 'running',
    plan     TEXT NOT NULL DEFAULT '[]',
    log      TEXT NOT NULL DEFAULT '[]',
    applied  TEXT NOT NULL DEFAULT '{}'
);
"""


def _clean_graph(v):
    if isinstance(v, str):
        v = json.loads(v)
    if not engine.is_graph(v):
        raise ValueError("not a library/1 graph")
    return v


def _clean_mode(v):
    v = str(v or "off")
    if v not in {m["value"] for m in AUTO_MODES}:
        raise ValueError("unknown mode %r" % v)
    return v


def collage(host, rels, cols=3):
    """! @brief A contact sheet (BGR array) of the files' thumbnails, None when none decode."""
    tiles = []
    for rel in rels:
        abs_p = host.safe_path(host.media_dir, rel)
        if not abs_p or not os.path.exists(abs_p):
            continue
        im = None
        try:
            got = host.core.thumb_bytes(rel, abs_p)
            if got:
                im = Image.open(io.BytesIO(got[0])).convert("RGB")
        except Exception:
            im = None
        if im is None:
            try:
                arr = host.core.read_image(abs_p)
                if arr is not None:
                    im = Image.fromarray(np.asarray(arr)[..., :3].astype(np.uint8)).convert("RGB")
            except Exception:
                im = None
        if im is not None:
            im.thumbnail((CELL, CELL))
            tiles.append(im)
    if not tiles:
        return None
    cols = min(cols, len(tiles))
    rows = (len(tiles) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * CELL, rows * CELL), (0, 0, 0))
    for i, im in enumerate(tiles):
        x, y = (i % cols) * CELL, (i // cols) * CELL
        sheet.paste(im, (x + (CELL - im.width) // 2, y + (CELL - im.height) // 2))
    return np.asarray(sheet)[:, :, ::-1].copy()


class Runner:
    """! @brief One run at a time (plan, then optionally apply), in a background thread."""

    def __init__(self, host):
        self.host = host
        self.lock = threading.Lock()
        self.state = {"running": False, "run_id": None, "phase": "", "progress": "", "cancel": False}

    # -- helpers -----------------------------------------------------------------
    def busy(self):
        return self.state["running"]

    def _llm(self):
        """! @brief The LLM call for a run, or None when none is configured. After
        MAX_LLM_FAILS failures in a row it stops trying for the rest of the run
        (an unreachable endpoint shouldn't cost a timeout per group)."""
        svc = self.host.get_service("llm")
        cfg = self.host.config
        if not svc or not (cfg.get("oai_endpoint") and cfg.get("oai_model")):
            return None
        fails = {"n": 0}

        def call(prompt, img, want, verify=None):
            if fails["n"] >= MAX_LLM_FAILS:
                raise RuntimeError("LLM unreachable, skipped")
            try:
                out = (svc["call"](prompt, img, want, verify_mode=verify) if verify
                       else svc["call"](prompt, img, want))
            except Exception:
                fails["n"] += 1
                raise
            fails["n"] = 0
            return out
        return call

    def _llm_workers(self):
        """! @brief Groups judged / named at once: the requests the endpoint takes together."""
        try:
            return max(1, int(self.host.config.get("oai_concurrency") or 1))
        except (TypeError, ValueError):
            return 1

    def _progress(self, msg):
        if self.state["cancel"]:
            raise engine.Cancelled("cancelled")
        self.state["progress"] = msg
        self.host.set_status("Library pipeline: %s" % msg)

    def auto_albums(self, db):
        return {r["group_id"]: r["album"] for r in db.execute(
            "SELECT album, group_id FROM library_pipeline_albums").fetchall()}

    # -- start -------------------------------------------------------------------------
    def start(self, mode="preview", graph=None, only=None):
        """! @brief Plan (and with mode "apply", apply) in the background. @return run id or None if busy.
        @param only  limit the run to these rel_paths (the gallery selection)."""
        with self.lock:
            if self.state["running"]:
                return None
            db = self.host.db()
            cur = db.execute("INSERT INTO library_pipeline_runs(started, mode, status) VALUES (?,?,'running')",
                             (time.time(), mode))
            db.commit()
            rid = cur.lastrowid
            self.state.update(running=True, run_id=rid, phase="planning", progress="", cancel=False)
        threading.Thread(target=self._run, args=(rid, mode, graph, only), daemon=True,
                         name="library-pipeline").start()
        return rid

    def apply_async(self, rid, ids):
        with self.lock:
            if self.state["running"]:
                return False
            self.state.update(running=True, run_id=rid, phase="applying", progress="", cancel=False)
        threading.Thread(target=self._apply_thread, args=(rid, ids), daemon=True,
                         name="library-pipeline-apply").start()
        return True

    def _run(self, rid, mode, graph, only=None):
        db = self.host.db()
        log, plan, status = [], [], "planned"
        try:
            def report(msg):
                log.append(msg)
                self._progress(msg)
            ctx = engine.Context(Library(self.host, only=only), llm=self._llm(),
                                 collage=lambda rels: collage(self.host, rels),
                                 report=report, auto_albums=self.auto_albums(db),
                                 workers=self._llm_workers())
            rules = dict(self.host.config.get("library_pipeline_rules") or {})
            env = {"ctx": ctx, "rules": rules}
            run_item = {"files": [], "groups": [], "plan": [], "only": only}
            svc = self.host.get_service("task_pipeline")
            if graph is not None:
                # a graph handed in: the editor's unsaved one (task/1), or an older library/1 one
                g = lsteps.graph_to_steps(graph) if engine.is_graph(graph) else graph
                rep = svc["run_with"](lsteps.PID, [run_item], g, env)
            else:
                rep = svc["run"](lsteps.PID, [run_item], env)
            # the task pipeline logs a failing step and carries on (a Cancel too): say so here
            if self.state["cancel"]:
                raise engine.Cancelled("cancelled")
            for row in (rep or {}).get("steps", []):
                if row.get("error"):
                    log.append("%s failed: %s" % (row["step"], row["error"]))
                elif row.get("skipped"):
                    log.append("%s skipped: %s" % (row["step"], row["skipped"]))
            plan = run_item["plan"]
            for i, entry in enumerate(plan):
                entry["id"] = i
            if env.get("rules_changed"):
                self.host.set_config("library_pipeline_rules", env["rules"])
            if not self.host.config.get("library_pipeline_allow_moves"):
                for e in plan:
                    if e["op"] == "move":
                        e["blocked"] = "moving files is off in Settings -> Modules (Library pipeline)"
            self._save(db, rid, status="planned", plan=plan, log=log)
            if mode == "apply":
                self.state["phase"] = "applying"
                self._apply(rid, [e["id"] for e in plan if not e.get("blocked")])
            status = "done" if mode == "apply" else "planned"
        except Exception as e:
            status = "cancelled" if isinstance(e, engine.Cancelled) else "failed"
            log.append("%s: %s" % (status, e))
            self.host.logger.error("library pipeline run %s %s: %s" % (rid, status, e))
        finally:
            self._save(db, rid, status=status, log=log, finished=time.time())
            self.state.update(running=False, phase="", progress="")
            self.host.set_status("Ready.")

    def _save(self, db, rid, **cols):
        sets, args = [], []
        for k, v in cols.items():
            sets.append("%s=?" % k)
            args.append(json.dumps(v) if isinstance(v, (list, dict)) else v)
        db.execute("UPDATE library_pipeline_runs SET %s WHERE id=?" % ", ".join(sets), args + [rid])
        db.commit()

    def run_row(self, rid=None):
        db = self.host.db()
        r = (db.execute("SELECT * FROM library_pipeline_runs WHERE id=?", (rid,)).fetchone() if rid
             else db.execute("SELECT * FROM library_pipeline_runs ORDER BY id DESC LIMIT 1").fetchone())
        if not r:
            return None
        out = dict(r)
        for k in ("plan", "log", "applied"):
            try:
                out[k] = json.loads(out[k] or ("{}" if k == "applied" else "[]"))
            except ValueError:
                out[k] = {} if k == "applied" else []
        return out

    # -- apply -------------------------------------------------------------------------
    def _apply_thread(self, rid, ids):
        try:
            self._apply(rid, ids)
        except Exception as e:
            self.host.logger.error("library pipeline apply %s: %s" % (rid, e))
        finally:
            self.state.update(running=False, phase="", progress="")
            self.host.set_status("Ready.")

    def _apply(self, rid, ids):
        row = self.run_row(rid)
        if not row:
            return
        db = self.host.db()
        applied = row["applied"]
        want = set(int(i) for i in ids)
        for e in row["plan"]:
            if e["id"] not in want or str(e["id"]) in applied or e.get("blocked"):
                continue
            self._progress("%s %s" % (e["op"], e["name"]))
            try:
                res = APPLY[e["op"]](self, e)
            except engine.Cancelled:
                raise
            except Exception as ex:
                res = {"ok": False, "error": str(ex)}
            applied[str(e["id"])] = res
            self._save(db, rid, applied=applied)

    def apply_album(self, e):
        db, als = self.host.db(), self.host.get_service("albums")
        if als is None:
            return {"ok": False, "error": self.host.core.t("library_pipeline.msg.albums_off", None)}
        files = [f for f in e["files"] if db.execute("SELECT 1 FROM files WHERE rel_path=?", (f,)).fetchone()]
        if not files:
            return {"ok": False, "error": self.host.core.t("library_pipeline.msg.no_files_left", None)}
        auto = {r["album"]: r["group_id"] for r in db.execute("SELECT album, group_id FROM library_pipeline_albums")}
        members = Library(self.host).album_members()
        target = None
        if e.get("update_existing", True):
            best, share = cl.album_overlap(files, {a: m for a, m in members.items() if a in auto})
            if best and share >= UPDATE_SHARE:
                target = best
        created = False
        if target is None:
            name, k = e["album"], 2
            existing = Library(self.host).album_names()
            while name in existing and name not in auto:
                name = "%s (%d)" % (e["album"], k)
                k += 1
            target = name
            created = als.create(target, e.get("description", "") if e.get("set_description") else "",
                                 owner_hint=files[0])
        added = als.add(files, target)
        if e.get("set_description") and e.get("description"):
            row = als.get(target)
            if row is not None and (not row["description"] or target in auto):
                als.set_description(target, e["description"])
        if created and e.get("cover") in files:
            als.set_cover(target, e["cover"])
        now = time.time()
        db.execute("INSERT INTO library_pipeline_albums(album, group_id, created, updated) VALUES (?,?,?,?) "
                   "ON CONFLICT(album) DO UPDATE SET group_id=excluded.group_id, updated=excluded.updated",
                   (target, e["group"], now, now))
        db.commit()
        return {"ok": True, "album": target, "created": bool(created), "added": added}

    def apply_tag(self, e):
        """! @brief Add the group's tag to its files as a suggestion (confirmed=False)
        through the tagging service; nothing while the tagging module is off."""
        tg = self.host.get_service("tagging")
        if tg is None:
            return {"ok": True, "tagged": 0}
        n = 0
        for rel in e["files"]:
            try:
                res = tg.add(rel, [e["tag"]], confirmed=False)
                if res.get("success"):
                    n += 1
                else:
                    self.host.logger.warning("library pipeline tag %s: %s" % (rel, res.get("error")))
            except Exception as ex:
                self.host.logger.warning("library pipeline tag %s: %s" % (rel, ex))
        return {"ok": True, "tagged": n}

    def apply_move(self, e):
        if not self.host.config.get("library_pipeline_allow_moves"):
            return {"ok": False, "error": self.host.core.t("library_pipeline.msg.moves_off", None)}
        own = self.host.get_service("ownership")
        folder = engine.safe_folder(e["folder"])
        moved, errors = 0, []
        for rel in e["files"]:
            owner = own["owner_of"](rel) if own else None
            base = own["personal_folder"](owner, folder) if (own and owner) else folder
            new_rel = "%s/%s" % (base.strip("/"), rel.rsplit("/", 1)[-1])
            if new_rel == rel:
                continue
            ok, err = self.host.core.move_file(rel, new_rel)
            if ok:
                moved += 1
            else:
                errors.append("%s: %s" % (rel, err))
        return {"ok": not errors, "moved": moved, "errors": errors[:20]}

    def apply_photo(self, e):
        svc = self.host.get_service("pipeline")
        if not svc:
            return {"ok": False, "error": self.host.core.t("library_pipeline.msg.pipeline_off", None)}
        core, db = self.host.core, self.host.db()
        lib = Library(self.host)
        n = {"done": 0, "skipped": 0, "errors": 0, "started": 0}
        lock = threading.Lock()
        todo = []
        ds = self.host.get_service("metadata").description
        described = ds.get_many(e["files"]) if e.get("only_undescribed") else {}
        for rel in e["files"]:
            row = db.execute("SELECT media_kind FROM files WHERE rel_path=?", (rel,)).fetchone()
            if not row or (row["media_kind"] or "image") != "image" or described.get(rel, "").strip():
                n["skipped"] += 1
                continue
            todo.append((rel, lib.item(rel) or {}))

        # Photos run side by side (one per request the LLM endpoints take), so a
        # server with parallel slots batches them instead of idling.
        def one(job):
            rel, it = job
            if self.state["cancel"]:
                return
            abs_p = self.host.safe_path(self.host.media_dir, rel)
            try:
                img = core.read_image(abs_p)
                if img is None:
                    with lock: n["errors"] += 1
                    return
                with lock:
                    n["started"] += 1
                    k = n["started"]
                self._progress("photo pipeline %d/%d (%s)" % (k, len(todo), e["name"]))
                analysis = svc["run"](core.to_bgr(img), abs_p, None, None,
                                      known_extra={"context": e.get("context", ""), "people": it.get("people")},
                                      pipeline_id=e.get("pipeline") or None)
                svc["apply"](abs_p, analysis)
                with lock: n["done"] += 1
            except engine.Cancelled:
                raise
            except Exception as ex:
                with lock: n["errors"] += 1
                self.host.logger.warning("library pipeline photo %s: %s" % (rel, ex))

        fan = svc.get("fan_out")
        if fan:
            fan(one, todo)
        else:
            for job in todo:
                one(job)
        if self.state["cancel"]:
            raise engine.Cancelled("cancelled")
        return {"ok": n["errors"] == 0, "done": n["done"], "skipped": n["skipped"], "errors": n["errors"]}


APPLY = {"album": Runner.apply_album, "tag": Runner.apply_tag, "move": Runner.apply_move,
         "photo": Runner.apply_photo}


def register(host):
    """! @brief Settings, tables, routes, the automatic schedule and the `library_pipeline` service."""

    def tr(key, **params):
        """! @brief This module's text `key` ("library_pipeline.<key>" in locales/)."""
        return host.core.t("library_pipeline." + key, None, **params)

    host.add_table(DDL, kind="state")   # albums it made (so re-runs update them) and its runs
    # the library/1 graph from before the task pipeline: read once, into task_pipelines
    host.add_config_key("library_pipeline_graph", default=engine.DEFAULT_GRAPH, validate=_clean_graph,
                        tab="pipeline")
    # {rule text: compiled rule} for the "Group: AI rule" step (the LLM compiles a rule once)
    host.add_config_key("library_pipeline_rules", default={},
                        validate=lambda v: {str(k): str(x) for k, x in (v or {}).items()} if isinstance(v, dict) else {})
    tsvc = host.get_service("task_pipeline")
    lsteps.register(tsvc)

    def _migrate_graph():
        """! @brief A library graph someone edited becomes the "library" task pipeline's
        step list (once: a pipeline already saved there wins)."""
        saved = host.config.get("library_pipeline_graph")
        tasks = dict(host.config.get("task_pipelines") or {})
        if (not saved or saved == engine.DEFAULT_GRAPH or lsteps.PID in tasks
                or host.config.get("library_pipeline_migrated")):
            return
        try:
            tasks[lsteps.PID] = lsteps.graph_to_steps(saved)
            host.set_config("task_pipelines", tasks)
            host.set_config("library_pipeline_migrated", True)
            host.logger.info("library pipeline: the saved graph is now the 'library' task pipeline")
        except Exception as e:
            host.logger.warning(f"library pipeline: could not convert the saved graph: {e}")
    host.add_config_key("library_pipeline_migrated", default=False, validate=bool)
    host.on_startup(_migrate_graph)
    host.add_config_key("library_pipeline_auto", default="off", validate=_clean_mode)
    host.add_config_key("library_pipeline_interval_h", default=24,
                        validate=lambda v: max(1, min(24 * 30, int(float(v)))))
    host.add_config_key("library_pipeline_allow_moves", default=False, validate=bool)
    host.add_settings_field(key="library_pipeline_auto", label="Run automatically", kind="select",
                            options=AUTO_MODES, pane="module",
                            help="Re-plans the library on the interval while the server is idle.")
    host.add_settings_field(key="library_pipeline_interval_h", label="Every (hours)", kind="number",
                            pane="module")
    host.add_settings_field(key="library_pipeline_allow_moves", label="Allow moving files into folders",
                            kind="toggle", pane="module",
                            help="Off: 'Move into folders' entries are planned but never applied.")
    runner = Runner(host)

    def api_graph():
        """! @brief The pipeline's graph: the "library" task pipeline's (task/1)."""
        return jsonify({"success": True, "pipeline": lsteps.PID, "graph": tsvc["graph"](lsteps.PID)})

    def api_run():
        d = request.get_json(silent=True) or {}
        mode = "apply" if d.get("mode") == "apply" else "preview"
        graph = d.get("graph")
        if graph is not None and not (engine.is_graph(graph) or (isinstance(graph, dict) and
                                                                  graph.get("schema") == "task/1")):
            return jsonify({"success": False, "error": tr("msg.not_graph")}), 400
        only = d.get("files")
        if only is not None and not (isinstance(only, list) and all(isinstance(f, str) for f in only)):
            return jsonify({"success": False, "error": tr("msg.files_list")}), 400
        rid = runner.start(mode, graph, only or None)
        if rid is None:
            return jsonify({"success": False, "error": tr("msg.running")}), 409
        return jsonify({"success": True, "run_id": rid})

    # the bulk bar's and the Review pane's buttons, declared for every front end (the plan
    # itself is reviewed in the page's Review pane: library_pipeline.js)
    def plan_run(body):
        files = (body or {}).get("filenames")
        rid = runner.start("preview", None, list(files) if files else None)
        if rid is None:
            return {"success": False, "error": tr("msg.running")}
        return {"success": True, "run_id": rid,
                "message": host.core.t("library_pipeline.ui.planning_files", None, n=len(files)) if files
                else host.core.t("library_pipeline.ui.planning_library", None)}
    LT = lambda k: host.core.t("library_pipeline.ui." + k, None)
    host.add_button("review_actions", "lp_review", LT("title"), run=plan_run, needs=None, feature="settings.pipeline",
                    title=LT("run_library_tip"), web_call="CIMLibraryPipeline.runLibrary()")
    host.add_button("gallery_bulk", "lp_bulk", LT("auto_albums"), run=plan_run, needs="selection",
                    feature="settings.pipeline", title=LT("auto_albums_tip"),
                    web_call="CIMLibraryPipeline.runSelection()")

    def api_apply():
        d = request.get_json(silent=True) or {}
        row = runner.run_row(d.get("run_id"))
        if not row or row["status"] not in ("planned", "done"):
            return jsonify({"success": False, "error": tr("msg.no_plan")}), 400
        ids = d.get("ids")
        if ids is None:
            ids = [e["id"] for e in row["plan"]]
        if not runner.apply_async(row["id"], ids):
            return jsonify({"success": False, "error": tr("msg.running")}), 409
        return jsonify({"success": True, "run_id": row["id"]})

    def api_cancel():
        runner.state["cancel"] = True
        return jsonify({"success": True})

    def api_status():
        rid = request.args.get("run_id")
        row = runner.run_row(int(rid) if rid and rid.isdigit() else None)
        st = {k: runner.state[k] for k in ("running", "run_id", "phase", "progress")}
        return jsonify({"success": True, "state": st, "run": row,
                        "auto": host.config.get("library_pipeline_auto", "off"),
                        "allow_moves": bool(host.config.get("library_pipeline_allow_moves")),
                        "llm": runner._llm() is not None})

    host.add_route("/api/library_pipeline/graph", api_graph, feature=FEATURE)
    host.add_route("/api/library_pipeline/status", api_status, feature=FEATURE)
    host.add_route("/api/library_pipeline/run", api_run, methods=["POST"], feature=FEATURE, level="write")
    host.add_route("/api/library_pipeline/apply", api_apply, methods=["POST"], feature=FEATURE, level="write")
    host.add_route("/api/library_pipeline/cancel", api_cancel, methods=["POST"], feature=FEATURE, level="write")

    # -- automatic runs -----------------------------------------------------------------
    def due():
        mode = host.config.get("library_pipeline_auto", "off")
        if mode == "off" or runner.busy():
            return None
        if time.time() - (host.core.last_activity() or 0) < IDLE_SECONDS:
            return None
        last = runner.run_row()
        every = float(host.config.get("library_pipeline_interval_h", 24)) * 3600
        if last and time.time() - (last.get("finished") or last["started"]) < every:
            return None
        return mode

    def loop():
        while True:
            time.sleep(TICK_SECONDS)
            try:
                mode = due()
                if mode:
                    runner.start(mode)
            except Exception as e:
                host.logger.error("library pipeline schedule: %s" % e)

    host.on_startup(lambda: threading.Thread(target=loop, daemon=True, name="library-pipeline-auto").start())
    host.add_asset("library_pipeline.js")
    host.add_asset("library_pipeline.css", kind="css")
    host.provide_service("library_pipeline", {"run": runner.start, "status": lambda: dict(runner.state),
                                               "last_run": runner.run_row})
    host.logger.info("library pipeline registered")