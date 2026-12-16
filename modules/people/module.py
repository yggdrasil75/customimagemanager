"""! @file
@brief People module - the People tab: face/body region scan worker, identity
clustering, person records (bio, appearances, relationships), the person
editor and the T-pose / body / face mesh viewer.
======================================================================
Faces and bodies are *models* (modules faces / bodies); this module is
the *product* built on them: it runs the library scan that caches
detections + embeddings, clusters them into people, and owns every
/api/faces, /api/bodies and /api/persons route plus the UI that shows them.

The scan is the "person" task pipeline (person_pipeline.py; Settings > Task
pipelines): load -> detect faces -> detect people -> landmarks -> identity ->
gender / age -> bodies -> save -> name suggestions, run by the Models tab's
People pipeline background switch and by People > Scan faces. With the Task
pipeline module off, the same steps run in that default order.

Core touchpoints are events and one service:
  service "people"      person_for_cluster, store_person_field, BODY_FIELDS,
                        clusters_in_image - used by the LLM body-description action
  event  regions.cached(rel_path) -> cached face/body regions for an image
  event  labels.pool()            -> class names for the trainer's label pool
  event  file.deleted(rel_path)   -> drop cached rows
  event  library.sync(direction, rel_paths) -> push / pull the per-face
                                  "not a face" / "unknown" flags, kept in the
                                  file as Xmp.cim.Data "people":
                                  {"rejects": [{cx,cy,w,h}], "unknown": [...]}
  search "person:<cluster>"       -> photos of that person (face + body bridge)
  search "person:fav"             -> photos of any of the viewer's favourite people

One face can be moved to another person (/api/faces/assign) or taken off its
person (/api/faces/unassign) from the viewer's region list or the People tab.
Single-valued facts about a person live in the .person record: `hidden`
(left out of people lists and pickers, photos stay searchable) and the admins'
`favorites` (usernames); other users' favourites are DB state
(person_favorites).
"""
import threading

from . import people_core as pc
from . import person_pipeline
from . import personlib

MANIFEST = {
    "id":          "people",
    "name":        "People (faces tab, person records, meshes)",
    "version":     "1.1.0",
    "description": "Scans the library for faces/bodies, clusters them into people, "
                   "and provides the People tab, person editor and 3D views.",
    "core":        False,
    "requires":    ["faces"],
    "after":       ["task_pipeline", "boxes", "bodies", "pose", "simple_theme", "tagging", "vlm"],
    "pip":         [],
    "assets":      ["people_pick.js", "faces_pane.js", "person.js", "person_mesh.js", "people_review.js"],
}

_DDL = """
-- Face detections + identity embeddings. This is a CACHE: names and
-- confirmations are written straight to MWG-rs regions in the image, so
-- dropping this table only costs recompute, never data.
CREATE TABLE IF NOT EXISTS face_regions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    rel_path   TEXT NOT NULL,
    cx REAL, cy REAL, w REAL, h REAL,
    embedding  BLOB,          -- float32 L2-normalised
    embed_mode TEXT DEFAULT '',   -- arcface | appearance
    cluster_id INTEGER DEFAULT -1,
    name       TEXT DEFAULT '',   -- mirrors the MWG region name
    confirmed  INTEGER DEFAULT 0,
    UNIQUE(rel_path, cx, cy, w, h)
);
CREATE INDEX IF NOT EXISTS idx_face_cluster ON face_regions(cluster_id);
CREATE INDEX IF NOT EXISTS idx_face_rel     ON face_regions(rel_path);

-- Centroids of clusters the user declared "not a real person" (a drawn
-- character, a statue, a doll). New faces within cluster radius of one are
-- tombstoned at cache time, so the same character never resurfaces.
CREATE TABLE IF NOT EXISTS face_rejects (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    centroid  BLOB NOT NULL,      -- float32 L2-normalised
    mode      TEXT DEFAULT '',
    n         INTEGER DEFAULT 0,
    created   REAL
);

-- Body (person) re-id detections + embeddings. Same CACHE contract as
-- face_regions: names/confirmations mirror MWG-rs 'person' regions in
-- the image, so dropping this table costs only recompute. face_id links
-- a body to the face_regions row that sits inside it (same image,
-- containment >= threshold), NULL when no face co-occurs. This link is
-- how a body cluster inherits/associates with a face identity.
CREATE TABLE IF NOT EXISTS body_regions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    rel_path   TEXT NOT NULL,
    cx REAL, cy REAL, w REAL, h REAL,
    embedding  BLOB,          -- float32 L2-normalised
    embed_mode TEXT DEFAULT '',   -- reid | appearance
    cluster_id INTEGER DEFAULT -1,
    face_id    INTEGER DEFAULT NULL,  -- FK-ish -> face_regions.id (same image)
    name       TEXT DEFAULT '',   -- mirrors the MWG person region name
    confirmed  INTEGER DEFAULT 0,
    UNIQUE(rel_path, cx, cy, w, h)
);
CREATE INDEX IF NOT EXISTS idx_body_cluster ON body_regions(cluster_id);
CREATE INDEX IF NOT EXISTS idx_body_rel     ON body_regions(rel_path);
CREATE INDEX IF NOT EXISTS idx_body_face    ON body_regions(face_id);

-- Disposable cache mapping a face cluster_id to the stable uuid of a
-- person record. The record itself lives in <media>/.persons/<uuid>.person
-- (source of truth: descriptor, t-pose, mesh, off-image bio). This table
-- is rebuilt by scanning that dir, so dropping it costs only recompute.
CREATE TABLE IF NOT EXISTS persons (
    cluster_id  INTEGER PRIMARY KEY,
    uuid        TEXT NOT NULL
);
"""


def _migrate(db):
    """! @brief Columns added after the tables' first release (all no-ops when present)."""
    for stmt in ("ALTER TABLE files ADD COLUMN face_done INTEGER DEFAULT 0",
                 "ALTER TABLE files ADD COLUMN body_done INTEGER DEFAULT 0",
                 "ALTER TABLE face_regions ADD COLUMN unknown INTEGER DEFAULT 0",
                 "ALTER TABLE face_regions ADD COLUMN not_face INTEGER DEFAULT 0",
                 "ALTER TABLE face_regions ADD COLUMN shape BLOB",
                 "ALTER TABLE face_regions ADD COLUMN drawn REAL",
                 # person pipeline: landmarks, detector confidence, gender / age, and
                 # a suggested name (metadata / LLM / known-person match) with its source
                 "ALTER TABLE face_regions ADD COLUMN kps BLOB",
                 "ALTER TABLE face_regions ADD COLUMN det_conf REAL",
                 "ALTER TABLE face_regions ADD COLUMN gender TEXT",
                 "ALTER TABLE face_regions ADD COLUMN p_male REAL",
                 # 1 = a user put this face where it is (assign): automation leaves it
                 "ALTER TABLE face_regions ADD COLUMN user_set INTEGER DEFAULT 0",
                 "ALTER TABLE face_regions ADD COLUMN age REAL",
                 "ALTER TABLE face_regions ADD COLUMN name_hint TEXT DEFAULT ''",
                 "ALTER TABLE face_regions ADD COLUMN name_hint_src TEXT DEFAULT ''",
                 # "not this person": the name / cluster a user took this face out of;
                 # a recluster never puts it back there (people_core._recluster_table)
                 "ALTER TABLE face_regions ADD COLUMN not_name TEXT DEFAULT ''",
                 "ALTER TABLE face_regions ADD COLUMN not_cluster INTEGER DEFAULT -1"):
        try:
            db.execute(stmt)
        except Exception:
            pass
    db.commit()


def _migrate_background(host):
    """! @brief The Face detection / Person detection background switches became the one
    People pipeline switch: carry an 'on' over (in the saved picks, before the
    broker reads them). @return True when people detection was off but faces on, so
    the pipeline's people steps start off too."""
    sel = host.config.get("model_selection")
    if not isinstance(sel, dict) or "people.pipeline" in sel:
        return False
    faces_on = bool((sel.get("detect.faces") or {}).get("background"))
    persons_on = bool((sel.get("detect.persons") or {}).get("background"))
    if faces_on or persons_on:
        host.set_config("model_selection",
                        {**sel, "people.pipeline": {"provider": "task", "background": True}}, save=False)
    return faces_on and not persons_on


def register(host):
    pc._bind(host)
    pc._pipeline = person_pipeline
    person_pipeline.register(host)
    person_pipeline.register_sweep(host, pc.FACE_BATCH)
    _no_people = _migrate_background(host)

    def _pipeline_defaults():
        """! @brief Faces were scanned but people were off: start the pipeline's people steps off too."""
        if not _no_people or "person" in (host.config.get("task_pipelines") or {}):
            return
        svc = host.get_service("task_pipeline")
        d = svc and svc["definition"]("person")
        if d:
            steps = [dict(s, enabled=s["enabled"] and s["step"] not in
                          ("people.detect_persons", "people.embed_bodies")) for s in d["steps"]]
            host.set_config("task_pipelines", {**(host.config.get("task_pipelines") or {}),
                                               "person": {"steps": steps}})
    host.on_startup(_pipeline_defaults)
    # face / body regions and persons are caches (names live in the MWG regions, the
    # not-a-face / unknown flags in Xmp.cim.Data "people"); face_rejects is DB-only
    host.add_table(_DDL, kind="state", check=_migrate)
    # non-admin users' favourite people (admins' are in the .person record)
    host.add_table(pc.FAV_TABLE_DDL, kind="state")
    host.add_config_key("face_cluster_eps", default=0.0,
                        validate=lambda v: max(0.0, min(1.0, float(v or 0))))
    host.add_config_key("appearance_eps", default=0.35,
                        validate=lambda v: max(0.0, min(1.0, float(v or 0.35))))
    host.add_settings_field(key="appearance_eps", label="Life-era grouping distance",
                            kind="number", pane="module",
                            help="A person's photos split into eras (childhood, teens, adult...) where their face changes about this much. Lower = more, shorter eras.")
    host.add_settings_field(key="face_cluster_eps", label="Face grouping distance (0 = automatic)",
                            kind="number", pane="module",
                            help="How different two faces may look and still be grouped as one person. Lower keeps look-alikes apart; higher pulls in more photos of the same person. 0 works it out from your library.")
    host.add_config_key("person_gender_min_share", default=0.8,
                        validate=lambda v: max(0.5, min(1.0, float(v if v not in (None, "") else 0.8))))
    host.add_settings_field(key="person_gender_min_share", label="Auto-tag gender: agreement (0.5-1)",
                            kind="number", pane="module",
                            help="A person gets a gender when at least this share of their faces agree (0.8 = 80%).")
    host.add_config_key("person_gender_min_faces", default=3,
                        validate=lambda v: max(1, int(float(v or 3))))
    host.add_settings_field(key="person_gender_min_faces", label="Auto-tag gender: minimum faces",
                            kind="number", pane="module",
                            help="...and at least this many of their faces were read confidently.")
    def _detach_later(new=None, old=None):
        threading.Thread(target=pc.detach_excluded_faces, daemon=True, name="people-exclude").start()
    host.add_config_key("face_skip_artwork", default=True, validate=bool, on_change=_detach_later)
    host.on_startup(_detach_later)      # covers clustered before the switch existed
    host.add_settings_field(key="face_skip_artwork", label="Keep covers and posters out of People",
                            kind="toggle", pane="module",
                            help="Music, Movies, TV and Books folders, and files like cover.jpg or poster.jpg.")
    host.add_config_key("face_skip_folders", default="", on_change=_detach_later,
                        validate=lambda v: "\n".join(f.strip() for f in str(v or "").replace(",", "\n").split("\n")
                                                     if f.strip()))
    host.add_settings_field(key="face_skip_folders", label="Keep these folders out of People",
                            kind="textarea", pane="module",
                            help="One folder per line; * matches anything (Screenshots, */wallpapers).")
    host.add_config_key("face_skip_ai_generated", default=False, validate=bool)
    host.add_settings_field(key="face_skip_ai_generated", label="Skip the face scan on AI-generated images",
                            kind="toggle", pane="module",
                            help="Images whose metadata marks them AI-generated get no face/body scan.")
    host.add_config_key("face_skip_tags", default="",
                        validate=lambda v: ", ".join(t.strip() for t in str(v or "").split(",") if t.strip()))
    host.add_settings_field(key="face_skip_tags", label="Skip the face scan on images tagged",
                            kind="text", pane="module",
                            help="A comma list, e.g. anime, illustration, statue, doll, render.")
    host.register_feature("tab.faces", "People tab (read=view, write=edit clusters)",
                          section="gallery_tabs", section_label="Gallery tabs", default="read")

    host.add_route("/api/faces/clusters", pc.api_face_clusters, feature="tab.faces")
    host.add_route("/api/bodies/clusters", pc.api_body_clusters, feature="tab.faces")
    host.add_route("/api/bodies/deny", pc.api_body_deny, methods=["POST"], feature="tab.faces", level="write")
    host.add_route("/api/bodies/name", pc.api_body_name, methods=["POST"], feature="tab.faces", level="write")
    host.add_route("/api/persons/<int:cluster_id>/tag_suggestions", pc.api_person_tag_suggestions, feature="tab.faces")
    host.add_route("/api/persons/<int:cluster_id>", pc.api_person_get, feature="tab.faces")
    host.add_route("/api/persons/<int:cluster_id>/field", pc.api_person_field, methods=["POST"], feature="tab.faces", level="write")
    host.add_route("/api/persons/<int:cluster_id>/relationship", pc.api_person_relationship, methods=["POST"], feature="tab.faces", level="write")
    host.add_route("/api/persons/directory", pc.api_persons_directory, feature="tab.faces")
    host.add_route("/api/persons/review", pc.api_persons_review, feature="tab.faces")
    host.add_route("/api/persons/<int:cluster_id>/tpose", pc.api_person_tpose, methods=["POST"], feature="tab.faces", level="write")
    host.add_route("/api/persons/<int:cluster_id>/mesh", pc.api_person_mesh, methods=["POST"], feature="tab.faces", level="write")
    host.add_route("/api/persons/<int:cluster_id>/face_mesh", pc.api_person_face_mesh, methods=["POST"], feature="tab.faces", level="write")
    host.add_route("/api/persons/<int:cluster_id>/face_mesh_data/<appearance_id>", pc.api_person_face_mesh_data, feature="tab.faces")
    host.add_route("/api/persons/<int:cluster_id>/mesh_data/<appearance_id>", pc.api_person_mesh_data, feature="tab.faces")
    host.add_route("/api/persons/<int:cluster_id>/tpose_data/<appearance_id>", pc.api_person_tpose_data, feature="tab.faces")
    host.add_route("/api/faces/scan", pc.api_face_scan, methods=["POST"], feature="tab.faces", level="write")
    host.add_route("/api/faces/recover", pc.api_face_recover, methods=["POST"], feature="tab.faces", level="write")
    host.add_route("/api/faces/progress", pc.api_face_progress, feature="tab.faces", poll=True)
    host.add_route("/api/faces/name", pc.api_face_name, methods=["POST"], feature="tab.faces", level="write", action='face_name', fields=('cluster_id', 'name'))
    host.add_route("/api/faces/split", pc.api_face_split, methods=["POST"], feature="tab.faces", level="write", action='face_split', fields=('cluster_id',))
    host.add_route("/api/faces/not_face", pc.api_face_not_face, methods=["POST"], feature="tab.faces", level="write", action='face_not_face', fields=('ids',))
    host.add_route("/api/faces/unknown", pc.api_face_unknown, methods=["POST"], feature="tab.faces", level="write", action='face_unknown', fields=('ids',))
    host.add_route("/api/faces/unknown_cluster", pc.api_face_unknown_cluster, methods=["POST"], feature="tab.faces", level="write", action='face_unknown_cluster', fields=('cluster_id',))
    host.add_route("/api/faces/not_real_cluster", pc.api_face_not_real_cluster, methods=["POST"], feature="tab.faces", level="write", action='face_not_real_cluster', fields=('cluster_id',))
    host.add_route("/api/faces/unmark", pc.api_face_unmark, methods=["POST"], feature="tab.faces", level="write", action='face_unmark', fields=('ids',))
    host.add_route("/api/faces/cluster_faces", pc.api_face_cluster_faces, feature="tab.faces")
    host.add_route("/api/faces/merge_candidates", pc.api_face_merge_candidates, feature="tab.faces")
    host.add_route("/api/faces/regroup", pc.api_face_regroup, methods=["POST"], feature="tab.faces", level="write", action='face_regroup', fields=('cluster_id', 'keep'))
    host.add_route("/api/faces/merge", pc.api_face_merge, methods=["POST"], feature="tab.faces", level="write", action='face_merge', fields=('src', 'dst'))
    host.add_route("/api/bodies/split", pc.api_body_split, methods=["POST"], feature="tab.faces", level="write")
    host.add_route("/api/faces/assign", pc.api_face_assign, methods=["POST"], feature="tab.faces", level="write", action='face_assign', fields=('filename', 'face_id', 'person_id', 'cluster_id', 'name'))
    host.add_route("/api/faces/unassign", pc.api_face_unassign, methods=["POST"], feature="tab.faces", level="write", action='face_unassign', fields=('filename', 'face_id'))
    host.add_route("/api/faces/in_file", pc.api_faces_in_file, feature="tab.faces")
    # a favourite is the viewer's own preference: read access to the tab is enough
    host.add_route("/api/persons/favorite", pc.api_person_favorite, methods=["POST"], feature="tab.faces")
    host.add_route("/api/persons/hide", pc.api_person_hide, methods=["POST"], feature="tab.faces", level="write", action='person_hide', fields=('uuid', 'cluster_id', 'hidden'))

    # -- UI: People tab (left pane) + Person editor (controls pane) + mesh --
    for a in MANIFEST["assets"]:
        host.add_asset(a)
    host.register_left_pane("faces_pane.html", tab_id="faces", label="People", feature="tab.faces",
                            controls_tab="person")
    host.register_controls_pane("person", "person_editor.html", feature="tab.faces", label="Person", mode_tab=True)
    host.register_centre_pane("person_mesh.html")

    # -- background scan worker + persons cache ----------------------------
    ## @brief Legacy: the People module used to own "detect faces on every scan"; that
    # is the People pipeline's background switch now.
    def _migrate_settings():
        cfg = host.config
        if cfg.pop("face_bg_enabled", None):
            host.broker.select("people.pipeline", "task", None, None, True)
            host.persist_model_selection(save=False)
        if "face_bg_custom" in cfg:
            host.set_config("our_model_bg", bool(cfg.pop("face_bg_custom")), save=False)  # personal_box migrates it on
    host.on_startup(_migrate_settings)
    host.on_startup(pc._register_face_source)      # the forced "Scan faces" button
    host.on_startup(lambda: pc.rebuild_persons_cache())

    # -- core integration --------------------------------------------------
    def _regions_cached(rel_path):
        out = []
        db = host.db()
        for tbl, kind in (("face_regions", "face"), ("body_regions", "person")):
            try:
                for rr in db.execute(f"SELECT cx, cy, w, h, name, confirmed FROM {tbl} "
                                     "WHERE rel_path=?", (rel_path,)).fetchall():
                    out.append({"cx": rr["cx"], "cy": rr["cy"], "w": rr["w"], "h": rr["h"],
                                "class_name": rr["name"] or kind, "name": rr["name"] or "",
                                "confirmed": bool(rr["confirmed"])})
            except Exception:
                pass
        return out
    host.on("regions.cached", _regions_cached)
    # Metadata is the source of truth: every (re)index pulls the file's region
    # names back onto the cached rows, so a name is never "written once, read never".
    host.on("file.indexed", lambda rel_path, abs_path=None: pc._sync_names_from_metadata(rel_path))
    # an edited region list (a face box drawn and named by hand) reaches the people list too
    host.on("file.metadata_changed", lambda rel_path, abs_path=None, fields=(), **_:
            pc._sync_names_from_metadata(rel_path) if "regions" in (fields or ()) else None)

    def _labels_pool():
        try:
            return [r["class_name"] for r in host.db().execute(
                "SELECT DISTINCT class_name FROM body_regions "
                "WHERE class_name IS NOT NULL AND class_name<>''").fetchall()]
        except Exception:
            return []
    host.on("labels.pool", _labels_pool)

    def _file_deleted(rel_path):
        for tbl in ("face_regions", "body_regions"):
            host.update_file(rel_path, table=tbl, remove=True, dont_write=True)
    host.on("file.deleted", _file_deleted)
    # the not-a-face / unknown decisions per face live in the file: push writes them, pull reads them back
    host.on("library.sync", pc.on_library_sync)

    def _person_search(tok, value):
        if value.lower() in ("fav", "favorite", "favourite"):
            return pc.person_fav_clause()
        if not value.lstrip("-").isdigit():
            return "", []
        cid = int(value)
        clause = "rel_path IN (SELECT rel_path FROM face_regions WHERE cluster_id=?)"
        params = [cid]
        bcids = pc._body_cluster_ids_for_face_cluster(host.db(), cid) if pc._body_on() else []
        if bcids:
            clause = (f"({clause} OR rel_path IN (SELECT rel_path FROM body_regions "
                      f"WHERE cluster_id IN ({','.join('?' * len(bcids))})))")
            params += bcids
        return clause, params
    host.register_search_type("person:", _person_search,
        help="person:<id> - photos of a person (face cluster id, plus body-bridged photos when bodies are on); "
             "person:fav - photos of any of your favorite people")

    host.provide_service("people", {
        "person_for_cluster": pc.person_for_cluster,
        "store_person_field": pc.store_person_field,
        "BODY_FIELDS": personlib.BODY_FIELDS,
        "clusters_in_image": lambda rel: [r[0] for r in host.db().execute(
            "SELECT DISTINCT cluster_id FROM face_regions WHERE rel_path=? AND cluster_id>=0",
            (rel,)).fetchall()],
        "recluster": pc._recluster,
        "run_person": pc._run_person,
        # for person pipeline steps of other modules (public_figures):
        # unnamed_faces(item) -> ([(face index, row id)] with no name, suggestion or user
        # decision yet, {names the file's faces already carry}); people_excluded(rel)
        "unnamed_faces": person_pipeline._unnamed,
        "people_excluded": pc.people_excluded,
    })
    host.logger.info("people module: registered People tab, person records, scan worker")