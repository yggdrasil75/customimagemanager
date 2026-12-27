"""! @file
@brief People - face/body region scan worker, clustering, person records and the
Faces / Person / mesh APIs. Moved out of manager.py verbatim; the core names
the bodies reference are bound into this module's globals by register()
(see _bind) so the logic is unchanged while manager.py no longer knows
faces, bodies or people exist.

Models come from the faces / bodies modules through their services
(host.get_service("faces") / ("bodies")); region masks and the background
capability sweep come from host.core.
"""
import json
import fnmatch
import os
import re
import threading
import time
from typing import Optional

import numpy as np
from flask import request, jsonify
from modules.model_broker import NoProviderError
import object_grouping as og
from . import personlib, appearances
import common

# core names bound by _bind(host); declared so linters and readers see them
_db = state = MEDIA_DIR = get_safe_path = read_jxl = _to_bgr = read_metadata = None
update_file = access_logger = thread_manager = _background_instances = None
_detect_obb_or_box = None
_faces = _bodies = _body_on = HOST = None
_read_pose_from_xmp = _kpts_in_box = _last_activity = None
# the person_pipeline module, set by register() (it imports this one, so not the other way)
_pipeline = None


def _rows(table, where, params=(), set=None, remove=False, commit=False):
    """! @brief Region-cache rows (face_regions / body_regions / ...) are DB-only: every
    change goes through core update_file with dont_write=True. Returns the
    number of rows touched."""
    return update_file(table=table, where=(where, tuple(params)), set=set, remove=remove,
                       dont_write=True, commit=commit).get("rows", 0)


def _bind(host):
    c = host.core
    globals().update({
        "HOST": host, "_db": host.db, "state": host.config, "MEDIA_DIR": host.media_dir,
        "get_safe_path": host.safe_path, "read_jxl": c.read_image, "_to_bgr": c.to_bgr,
        "read_metadata": c.read_metadata, "update_file": c.update_file,
        "access_logger": host.logger, "thread_manager": host.thread_manager,
        "_background_instances": c.background_instances,
        "_detect_obb_or_box": c.detect_boxes,
        "_read_pose_from_xmp": c.read_pose_from_xmp,
        "_kpts_in_box": og.kpts_in_box, "_last_activity": c.last_activity,
        "_faces": lambda: host.get_service("faces"),
        "_bodies": lambda: host.get_service("bodies"),
        "_body_on": lambda: bool(host.get_service("bodies") and _pipeline and _pipeline.bodies_on()),
    })


# -- Background face / person boxing + clustering -------------------------------
# set whenever new embeddings land; the worker reclusters once the queue drains
_face_dirty = {"v": False}
# A MANUAL "Rescan all" is an explicit instruction, so it must bypass the idle
# gate entirely -- the user is by definition active at the moment they click it,
# so waiting for idle means waiting forever while they watch. `_face_force` runs
# the queue flat out; `_face_wake` lets us start within ms instead of sitting in
# the loop's 15s sleep.
_face_force = {"v": False}
_face_wake = threading.Event()
_face_setup_backoff = {"until": 0.0}

_face_log_last = {"skip": ""}
_face_t = {"decode": 0.0, "detect": 0.0, "meta": 0.0, "embed": 0.0}
def _face_skip(msg):
    if msg == _face_log_last["skip"]:
        return
    _face_log_last["skip"] = msg
    access_logger.info("face: %s", msg)

def _face_log(msg, *args):
    access_logger.info("face: " + (msg % args if args else msg))

def tr(key, **params):
    """! @brief This module's text `key` ("people.<key>" in locales/) in the request's language."""
    return HOST.core.t("people." + key, None, **params)

def _face_err(msg, *args):
    """! @brief Problems, not progress. access_logger carries the shared ERROR handler, so
    anything logged here also lands in logs/error.log - which is where you look
    when the scan misbehaves, instead of grepping it out of access.log."""
    access_logger.error("face: " + (msg % args if args else msg))

def _run_person(img_bgr) -> list:
    """!
    @brief People/character boxes via the picked 'detect.persons' provider
           (Models tab: the Detection model's person class, or dedicated weights).
    @return Center-form boxes; [] lets the pipeline fall back to the LLM.
    """
    try:
        run = HOST.broker.request("detect.persons")
    except NoProviderError:
        return []
    try:
        return run(common.coerce_bgr(img_bgr), conf=HOST.broker.variant("detect.persons")["conf"]) or []
    except Exception as e:
        access_logger.error(f"detect.persons: {e}")
        return []

def _upsert_region_embeddings(table: str, rel: str, boxes: list, vecs: list,
                              mode: str, extra=None) -> None:
    """!
    @brief Update-or-insert embedding rows for one image into a *_regions table.
    @param table Target table ('face_regions' or 'body_regions').
    @param extra Optional list, one entry per box, of {column: value} to also write (e.g. face_id).
    @note Rows are matched on (rel_path, cx, cy) and updated in place so a rescan can
          correct a stale vector without clobbering a confirmed name.
    """
    db = _db()
    for i, (r, v) in enumerate(zip(boxes, vecs)):
        if v is None:
            continue
        cx, cy = round(r["cx"], 5), round(r["cy"], 5)
        w, h   = round(r["w"], 5), round(r["h"], 5)
        blob   = np.asarray(v, np.float32).tobytes()
        cols   = {"w": w, "h": h, "embedding": blob, "embed_mode": mode}
        if extra and extra[i]:
            cols.update(extra[i])
        update_file(rel, table=table, key={"cx": cx, "cy": cy}, set=cols,
                    dont_write=True, commit=False)
    db.commit()

def _drop_tombstoned(rel: str, boxes: list) -> list:
    """! @brief Boxes minus those the user already said are not a face: a re-detection of
    (approximately) the same box must not resurrect it."""
    if not boxes:
        return boxes
    tomb = _db().execute(
        "SELECT cx,cy,w,h FROM face_regions WHERE rel_path=? AND COALESCE(not_face,0)=1",
        (rel,)).fetchall()
    if not tomb:
        return boxes
    def _is_tomb(b):
        for cx, cy, w, h in tomb:
            if (abs(b["cx"] - cx) < 1e-2 and abs(b["cy"] - cy) < 1e-2
                    and abs(b["w"] - w) < 2e-2 and abs(b["h"] - h) < 2e-2):
                return True
        return False
    return [b for b in boxes if not _is_tomb(b)]

def _row_ids(table: str, rel: str, boxes: list) -> list:
    """! @brief The cache row id of each box (matched on its rounded centre), None when
    the box was not stored (no vector)."""
    rows = _db().execute(f"SELECT id,cx,cy FROM {table} WHERE rel_path=?", (rel,)).fetchall()
    out = []
    for b in boxes:
        cx, cy = round(b["cx"], 5), round(b["cy"], 5)
        hit = next((r[0] for r in rows if abs(r[1] - cx) < 1e-5 and abs(r[2] - cy) < 1e-5), None)
        out.append(hit)
    return out

def _store_faces(rel: str, img, fboxes: list, infos: list, mode: str) -> list:
    """! @brief Cache one image's embedded faces: vector, geometry, landmarks, detector
    confidence and gender / age; a vector near a rejected
    cluster is tombstoned on arrival. Confirmed names are untouched.
    @return the face_regions id per box (None where no vector was stored)."""
    fs = _faces() or {}
    rejects = _reject_centroids(mode)
    vecs, extra = [], []
    for i, b in enumerate(fboxes):
        info = infos[i] if i < len(infos) else {}
        v = info.get("vec")
        e = {}
        if info.get("shape") is not None:
            e["shape"] = np.asarray(info["shape"], np.float32).tobytes()
        if b.get("kps"):
            e["kps"] = np.asarray(b["kps"], np.float32).tobytes()
        if b.get("conf") is not None:
            e["det_conf"] = float(b["conf"])
        if info.get("gender") is not None:
            e["gender"] = info["gender"]
        if info.get("p_male") is not None:
            e["p_male"] = float(info["p_male"])
        if info.get("age") is not None:
            e["age"] = float(info["age"])
        if v is not None and rejects is not None and _near_reject(v, rejects):
            e.update({"not_face": 1, "cluster_id": -1})
        vecs.append(v)
        extra.append(e)
    _upsert_region_embeddings("face_regions", rel, fboxes, vecs, mode, extra=extra)
    _sync_names_from_metadata(rel)
    return _row_ids("face_regions", rel, fboxes)

def _user_kept_rows(ids: list) -> set:
    """! @brief Of these face rows, the ones a user decision covers: named / confirmed,
    'unknown', 'not a face', or moved to a person by hand (assign). Automation
    must not re-cluster or re-suggest these."""
    ids = [i for i in ids if i is not None]
    if not ids:
        return set()
    return {r[0] for r in _db().execute(
        f"SELECT id FROM face_regions WHERE id IN ({','.join('?' * len(ids))}) AND "
        "(COALESCE(confirmed,0)=1 OR COALESCE(unknown,0)=1 OR COALESCE(not_face,0)=1 "
        "OR COALESCE(user_set,0)=1)", ids).fetchall()}

def _cache_faces(rel: str, img, regions: list) -> None:
    """! @brief Embed and cache the face boxes for one image (confirmed names untouched)."""
    fboxes = _drop_tombstoned(rel, [r for r in regions if r["class_name"] == "face"])
    fs = _faces()
    if not fboxes or not fs:
        return
    vecs, mode, shapes = fs["embed_faces"](img, fboxes, want_shape=True)
    _store_faces(rel, img, fboxes, [{"vec": v, "shape": sh} for v, sh in zip(vecs, shapes)], mode)

def _reject_eps() -> float:
    return float(state.get("face_cluster_eps") or (_faces() or {}).get("DEFAULT_EPS", 0.4))

def _reject_centroids(mode: str):
    """! @brief (N,d) float32 matrix of rejected-cluster centroids for this embedding
    space, or None when there are none."""
    rows = _db().execute("SELECT centroid FROM face_rejects WHERE mode=?", (mode or "",)).fetchall()
    vecs = [np.frombuffer(r[0], np.float32) for r in rows]
    if not vecs:
        return None
    d = max(set(len(v) for v in vecs), key=[len(v) for v in vecs].count)
    vecs = [v for v in vecs if len(v) == d]
    return np.stack(vecs) if vecs else None

def _near_reject(v, rejects) -> bool:
    v = np.asarray(v, np.float32)
    if len(v) != rejects.shape[1]:
        return False
    v = v / (np.linalg.norm(v) or 1.0)
    return bool((1.0 - rejects @ v).min() < _reject_eps())

## @brief Artwork, not photos of people: Kodi / Plex / Jellyfin names for covers,
# posters and fan art ("poster.jpg", "Movie (2001)-fanart.jpg", "season01-poster.jpg").
_ARTWORK_RE = re.compile(
    r"^(?:cover|covers|folder|front|back|poster|fanart|backdrop|background|banner|clearart|clearlogo|logo|"
    r"landscape|thumb|disc|discart|cdart|albumart\w*|"
    r"season(?:\d+|-all|-specials)?(?:-(?:poster|banner|fanart|landscape))?)$"     # the whole name
    r"|[-_.](?:poster|fanart|banner|cover|backdrop|clearlogo|clearart|landscape|discart)$",  # Title-poster
    re.I)


def _skip_folders():
    return [f.strip().strip("/").replace("\\", "/") for f in
            re.split(r"[,\n]", str(state.get("face_skip_folders") or "")) if f.strip().strip("/")]


def people_excluded(rel: str) -> str:
    """! @brief Why the faces in a picture stay out of the People tab ('' = they don't):
    a folder the user listed, or artwork (anything in a library section - album
    covers, movie posters, book covers - or named like artwork). The picture is
    still scanned: its face boxes, tags and the rest of the AI automation happen
    as usual; its faces just never join a person by themselves."""
    rel = str(rel or "").replace("\\", "/")
    low = rel.lower()
    for f in _skip_folders():
        fl = f.lower()
        if any(c in fl for c in "*?[") and (fnmatch.fnmatch(low, fl) or fnmatch.fnmatch(low, fl + "/*")):
            return "folder:" + f
        if low == fl or low.startswith(fl + "/"):
            return "folder:" + f
    if state.get("face_skip_artwork") is not False:
        sec = HOST.core.library_section(rel)
        if sec and sec[0]:
            return "section:" + sec[0]
        if _ARTWORK_RE.search(os.path.splitext(os.path.basename(rel))[0]):
            return "artwork"
    return ""


def _skip_scan_reason(rel: str) -> str:
    """! @brief Why an image should get no face scan at all ('' = scan it): flagged
    AI-generated, or carrying one of the user's skip tags."""
    skip_ai = bool(state.get("face_skip_ai_generated"))
    skip_tags = {t.strip().lower() for t in str(state.get("face_skip_tags") or "").split(",") if t.strip()}
    if not skip_ai and not skip_tags:
        return ""
    row = _db().execute("SELECT ai_generated FROM files WHERE rel_path=?", (rel,)).fetchone()
    if not row:
        return ""
    if skip_ai and row[0]:
        return "ai_generated"
    if skip_tags:
        hit = _file_tag_names(rel) & skip_tags
        if hit:
            return "tag:" + sorted(hit)[0]
    return ""


def _file_tag_names(rel: str) -> set:
    """! @brief A file's tags (confirmed or suggested), lower-cased, each as its full text
    ("character:reimu") and, for a general tag, also without the namespace ("cat").
    Empty while the tagging module is off (background path: the tagging service)."""
    tg = HOST.get_service("tagging")
    if tg is None:
        return set()
    out = set()
    try:
        for t in tg.get(rel):
            text = str(t.get("tag") or "").strip().lower()
            if text:
                out.add(text)
                if text.startswith("general:"):
                    out.add(text[len("general:"):])
    except Exception as e:
        access_logger.warning(f"people: tags of {rel}: {e}")
    return out


def detach_excluded_faces() -> int:
    """! @brief Take the faces of excluded pictures (people_excluded) out of their
    people: they stay cached, boxes and all, but belong to nobody. Faces someone
    named or moved by hand stay where they are: that was a decision about that face.
    @return faces detached."""
    db = _db()
    rels = [r[0] for r in db.execute(
        "SELECT DISTINCT rel_path FROM face_regions WHERE cluster_id>=0 "
        "AND COALESCE(confirmed,0)=0 AND COALESCE(user_set,0)=0")]
    out = [r for r in rels if people_excluded(r)]
    n = 0
    for i in range(0, len(out), 400):
        part = out[i:i + 400]
        ph = ",".join("?" * len(part))
        n += db.execute(f"UPDATE face_regions SET cluster_id=-1 WHERE rel_path IN ({ph}) AND cluster_id>=0 "
                        "AND COALESCE(confirmed,0)=0 AND COALESCE(user_set,0)=0", part).rowcount
    db.commit()
    if n:
        access_logger.info(f"people: {n} face(s) in {len(out)} cover / excluded picture(s) left the People tab")
    return n

_NOT_A_NAME = {"face", "person", "object", "unknown", "unconfirmed", "confirmed"}

def _region_person(region):
    """! @brief The person a face region of a file names, "" for none. A class label in the
    name slot ("face", "person", legacy writers) is not a person's name."""
    name = (region.get("region_name") or "").strip()
    labels = {str(region.get(k, "")).lower() for k in ("class_name", "region_type")}
    return "" if name.lower() in _NOT_A_NAME | labels else name


## @brief What a file looked like when its faces were last read by a recluster: {rel: stamp}.
_faces_read = {}


def _faces_from_file(rel: str) -> bool:
    """! @brief Make one file's cached face rows say what the file says: its not-a-face and
    unknown decisions, then each face's name. A name the file no longer gives is dropped
    here too. A face without a region in the file is left as it is, and so is a file that
    can't be read.
    @return True when the file was read."""
    abs_p = get_safe_path(MEDIA_DIR, rel)
    if not abs_p or not os.path.exists(abs_p) or HOST.get_service("metadata").sidecar.unreadable(abs_p):
        return False
    pull_face_flags([rel])
    _sync_names_from_metadata(rel)
    faces = [r for r in read_metadata(abs_p).get("regions") or []
             if "face" in (str(r.get("class_name", "")).lower(), str(r.get("region_type", "")).lower())
             and all(isinstance(r.get(k), (int, float)) for k in ("cx", "cy", "w", "h"))]
    for fid, cx, cy, w, h, name, conf, denied in _db().execute(
            "SELECT id, cx, cy, w, h, COALESCE(name,''), COALESCE(confirmed,0), COALESCE(not_name,'') "
            "FROM face_regions WHERE rel_path=? AND COALESCE(unknown,0)=0 AND COALESCE(not_face,0)=0",
            (rel,)).fetchall():
        box = {"cx": cx, "cy": cy, "w": w, "h": h}
        near = [r for r in faces if _same_box(r, box)]
        if not near:
            continue
        said = _region_person(min(near, key=lambda r: abs(r["cx"] - cx) + abs(r["cy"] - cy)))
        if said and (said != name or not conf or said == denied):
            _rows("face_regions", "id=?", (fid,), set={
                "name": said, "confirmed": 1, "not_name": "" if said == denied else denied})
        elif not said and conf:
            _rows("face_regions", "id=?", (fid,), set={"name": "", "confirmed": 0})
    _db().commit()
    return True


def _faces_from_files(everything=False):
    """! @brief _faces_from_file for every file with cached faces, before a recluster.
    @param everything  False skips the files that did not change since the last time."""
    for (rel,) in _db().execute("SELECT DISTINCT rel_path FROM face_regions").fetchall():
        abs_p = get_safe_path(MEDIA_DIR, rel)
        if not abs_p:
            continue
        stamp = tuple(common.getmtime_loose(p) for p in (abs_p, os.path.splitext(abs_p)[0] + ".xmp"))
        if not everything and _faces_read.get(rel) == stamp:
            continue
        try:
            if _faces_from_file(rel):
                _faces_read[rel] = stamp
        except Exception as e:
            access_logger.warning(f"people: reading the faces of {rel}: {e}")


def _sync_names_from_metadata(rel: str) -> int:
    """! @brief Copy region names from the file's metadata onto its face_regions rows.
    @return Rows named. Metadata is the source of truth; until now it was only ever
            WRITTEN (api_face_name) and never read back, so a lost/scrambled DB name
            could not be recovered from the file."""
    abs_p = get_safe_path(MEDIA_DIR, rel)
    if not abs_p or not os.path.exists(abs_p):
        return 0
    try:
        regions = read_metadata(abs_p).get("regions") or []
    except Exception:
        return 0
    db, n = _db(), 0
    for r in regions:
        name = _region_person(r)
        if not name or r.get("class_name", "face") != "face":
            continue
        got = _rows("face_regions", "rel_path=? AND abs(cx-?)<1e-3 AND abs(cy-?)<1e-3",
                    (rel, float(r["cx"]), float(r["cy"])), set={"name": name, "confirmed": 1})
        if not got and float(r.get("w") or 0) > 0 and float(r.get("h") or 0) > 0:
            got = _add_hand_face(rel, r, name)      # a face box drawn and named by hand
        n += got
    db.commit()
    return n


## @brief Files the person pipeline is saving right now (its region write comes before
# its face rows): a named box in them is the scan's, not one drawn by hand.
_scan_saving = set()


def _add_hand_face(rel, region, name):
    """! @brief A face box drawn by hand and given a name: cache it as that person's face
    (the person is made when nobody has the name yet) and embed it in the background,
    so it shows in the People tab and helps find their other photos.
    @return 1 when added, else 0."""
    if rel in _scan_saving:
        return 0                    # the scan is writing this file; it caches its own rows
    try:
        cx, cy, w, h = (float(region[k]) for k in ("cx", "cy", "w", "h"))
    except (KeyError, TypeError, ValueError):
        return 0
    # a box over a face the scan already found names that face (no second row)
    for fid, fx, fy, fw, fh in _db().execute(
            "SELECT id, cx, cy, w, h FROM face_regions WHERE rel_path=? AND COALESCE(not_face,0)=0", (rel,)):
        ix = max(0.0, min(cx + w / 2, fx + fw / 2) - max(cx - w / 2, fx - fw / 2))
        iy = max(0.0, min(cy + h / 2, fy + fh / 2) - max(cy - h / 2, fy - fh / 2))
        inter = ix * iy
        if inter and inter / (w * h + fw * fh - inter) >= 0.5:
            return _rows("face_regions", "id=? AND COALESCE(user_set,0)=0", (fid,), set={"name": name, "confirmed": 1})
    row = _face_row(rel, None, region)
    if row is None:
        return 0
    target, nm, _uid = _assign_target({"name": name})
    if target is None:
        return 0
    _rows("face_regions", "id=?", (row[0],), commit=True,
          set={"cluster_id": target, "name": nm or name, "confirmed": 1, "unknown": 0, "not_face": 0,
               "user_set": 1})
    _embed_hand_face_later(row[0])
    return 1


def _embed_hand_face_later(face_id):
    """! @brief Embed one hand-added face (no detector made it, so it has no vector) off
    the request thread; without a vector it can't help clustering or look-alikes."""
    def run():
        try:
            r = _db().execute("SELECT rel_path, cx, cy, w, h, embedding FROM face_regions WHERE id=?",
                              (face_id,)).fetchone()
            fs = _faces()
            if not r or r[5] is not None or not fs:
                return
            fp = get_safe_path(MEDIA_DIR, r[0])
            img = read_jxl(fp) if fp else None
            if img is None:
                return
            box = {"class_name": "face", "cx": r[1], "cy": r[2], "w": r[3], "h": r[4]}
            vecs, mode = fs["embed_faces"](_to_bgr(img), [box], want_shape=False)[:2]
            if vecs and vecs[0] is not None:
                _upsert_region_embeddings("face_regions", r[0], [box], vecs, mode)
        except Exception as e:
            access_logger.warning(f"embedding hand-added face {face_id}: {e}")
    threading.Thread(target=run, daemon=True, name=f"hand-face-{face_id}").start()

def _store_bodies(rel: str, persons: list, vecs: list, faces=None, face_ids=None) -> None:
    """! @brief Cache person boxes with their body vectors, each bound to the face row
    it contains: the detector's own binding when it made one (`_face`, an index
    into `faces`, set by the person pipeline from cheetah's binding), else
    face-in-box geometry. `vecs` is one (vector, mode) or None per person."""
    bs = _bodies()
    face_rows = _db().execute(
        "SELECT id,cx,cy,w,h FROM face_regions WHERE rel_path=?", (rel,)).fetchall()
    faces_geom = [{"id": r[0], "cx": r[1], "cy": r[2], "w": r[3], "h": r[4]} for r in face_rows]
    pairs = bs["associate_faces_bodies"](faces_geom, persons) if bs and faces_geom else []
    body_to_face = {bi: faces_geom[fi]["id"] for fi, bi in pairs}
    for i, p in enumerate(persons):
        fi = p.get("_face")
        if fi is not None and face_ids and fi < len(face_ids) and face_ids[fi] is not None:
            body_to_face[i] = face_ids[fi]
    by_mode = {}
    for i, (p, vm) in enumerate(zip(persons, vecs)):
        if vm is not None and vm[0] is not None:
            by_mode.setdefault(vm[1], []).append(i)
    for mode, idx in by_mode.items():
        _upsert_region_embeddings("body_regions", rel, [persons[i] for i in idx],
                                  [vecs[i][0] for i in idx], mode,
                                  [{"face_id": body_to_face.get(i)} for i in idx])

def _cache_bodies(rel: str, img, regions: list) -> None:
    """! @brief Embed and cache person boxes, binding each to the face row it contains."""
    pboxes = [r for r in regions if r["class_name"] == "person"]
    bs = _bodies()
    if not pboxes or not bs:
        return
    vecs, mode = bs["embed_bodies"](img, pboxes)
    _store_bodies(rel, pboxes, [(v, mode) if v is not None else None for v in vecs])

def _mark_body_done(rel: str) -> None:
    """! @brief Mark a file's body-embedding pass complete."""
    update_file(rel, db={"body_done": 1}, dont_write=True)

def _face_scan_lease_keys():
    """! @brief Registry keys the person pipeline touches per image (see
    person_pipeline.lease_keys)."""
    return _pipeline.lease_keys() if _pipeline else []

FACE_BATCH = 16
def _face_process_one(job) -> None:
    rels = job if isinstance(job, (list, tuple)) else [job]
    t0 = time.time()
    for _k in _face_t: _face_t[_k] = 0.0
    if not _face_log_last.get("dev"):
        _face_log_last["dev"] = True
        _face_log("device: %s", (_faces() or {}).get("device_desc", lambda: "?")())
    _face_log("batch start: %d image(s)", len(rels))
    # resolving the lease keys loads the picked detectors: a setup failure backs
    # off here instead of spinning on the same batch
    try:
        _face_scan_lease_keys()
    except Exception as e:
        _face_setup_backoff["until"] = time.time() + 60
        _face_err("SETUP FAILED (%s) - backing off 60s", e)
        err = (_faces() or {}).get("face_model_error", lambda: "")() or "model/detector unavailable"
        HOST.set_status(f"Face scan: stalled ({err}) - retrying, check Settings.")
        return
    _face_setup_backoff["until"] = 0.0   # setup worked -> clear any prior backoff
    failed = 0
    try:
        failed = _face_detect_batch(rels)
    finally:
        # Did the batch actually advance the queue? If these rows are still
        # face_done=0 the scan will re-serve them forever and the count will sit
        # still - this line is the one that proves it either way.
        try:
            qs = ",".join("?" * len(rels))
            still = _db().execute(
                f"SELECT COUNT(*) FROM files WHERE COALESCE(face_done,0)=0 "
                f"AND rel_path IN ({qs})", tuple(rels)).fetchone()[0]
            dt = time.time() - t0
            # A batch that leaves rows unmarked is the freeze: those same rows get
            # re-served forever and the count never moves. That's an error, not a
            # progress note, so it belongs in error.log.
            emit = _face_err if (still or failed) else _face_log
            emit("batch end: %d img in %.1fs (%.1fs/img), %d failed, %d STILL not done",
                 len(rels), dt, dt / max(1, len(rels)), failed, still)
            _face_log("  phases: decode %.1fs | detect %.1fs | meta %.1fs | embed %.1fs",
                      _face_t["decode"], _face_t["detect"],
                      _face_t["meta"], _face_t["embed"])
        except Exception as e:
            _face_err("batch end check failed: %s", e)

def _face_detect_batch(rels: list, face_run=None, person_run=None,
                       faces=True, bodies=None) -> int:
    """!
    @brief Detect, identify and store faces / people for a batch: the person pipeline
           (Settings > Task pipelines) over these files.
    @param face_run / person_run  detector handles to use instead of the pipeline's picks.
    @return Count of images that failed (they are marked done to keep the queue moving).
    """
    if not _pipeline:
        return len(rels)
    return _pipeline.run_batch(rels, face_run=face_run, person_run=person_run,
                               faces=faces, bodies=bodies)

def _claim_face_job():
    """! @brief One unit of a FORCED face scan ("Scan faces" button) for the
    shared background processor, or None. The unforced background pass is the
    Models tab's business: the detect.faces / detect.persons sweeps below.
    """
    forced = _face_force["v"]
    if not forced:
        return None
    if time.time() < _face_setup_backoff["until"]:
        _face_skip("skip: in setup backoff")
        return None
    if not thread_manager.try_acquire_key("face-scan"):
        _face_skip("skip: batch already in flight (key held)")
        return None
    rows = _db().execute(
        "SELECT rel_path FROM files WHERE COALESCE(face_done,0)=0 LIMIT ?",
        (FACE_BATCH,)).fetchall()
    if not rows:
        thread_manager.release_key("face-scan")
        _face_skip("queue empty (nothing with face_done=0)")
        # queue drained: trailing cluster pass, then settle status
        if _face_dirty["v"]:
            HOST.set_status("Face scan: clustering...")
            n = _recluster()
            _face_dirty["v"] = False
            HOST.set_status(f"Face scan: done ({n} cluster(s)).")
        elif forced:
            HOST.set_status("Face scan: complete.")
        else:
            HOST.set_status("Face scan: all caught up.")
        _face_force["v"] = False
        return None
    left = _db().execute(
        "SELECT COUNT(*) FROM files WHERE COALESCE(face_done,0)=0").fetchone()[0]
    _face_log("claimed %d (%s), %d left", len(rows),
              "forced" if forced else "idle", left)
    HOST.set_status(f"Face scan: {left} image(s) left...")
    return [r[0] for r in rows]

def _register_face_source():
    thread_manager.register_source(
        "face", _claim_face_job, _face_process_one,
        key_of=lambda job: "face-scan")

# The background pass is the Models tab's People pipeline switch (person_pipeline
# registers its sweep); bodies dirty mirrors _face_dirty for the body recluster.
_body_dirty = {"v": False}

def _mark_face_done(rel: str) -> None:
    """! @brief Mark a file's face-boxing pass complete."""
    update_file(rel, db={"face_done": 1}, dont_write=True)

def _recluster_table(table: str, default_mode: str, eps_for) -> int:
    """!
    @brief Cluster every cached embedding in a *_regions table, per embed_mode.
    @param default_mode embed_mode assumed for rows that stored none.
    @param eps_for Callable mode -> eps (clustering radius) for that vector space.
    @return Total number of clusters assigned across all modes.
    @note Modes are clustered separately (identity and appearance vectors occupy
          different spaces); cluster ids are base-offset so they stay unique across modes.
    """
    extra_where = ""
    if table == "face_regions":
        extra_where = " AND COALESCE(unknown,0)=0 AND COALESCE(not_face,0)=0"
    deny_cols = ", COALESCE(not_name,''), COALESCE(not_cluster,-1)" if table == "face_regions" else ", '', -1"
    rows = _db().execute(
        f"SELECT id,embedding,embed_mode,name,confirmed,cluster_id,rel_path{deny_cols} FROM {table} "
        f"WHERE embedding IS NOT NULL{extra_where}").fetchall()
    # "not this person" (api_face_split): never back into that name / cluster
    not_name = {r[0]: r[7] for r in rows if r[7]}
    not_cluster = {r[0]: r[8] for r in rows if r[8] is not None and r[8] >= 0}
    rows = [r[:7] for r in rows]
    if table == "face_regions":
        # faces in covers / excluded folders join nobody (unless someone named them)
        excl = {}
        rows = [r for r in rows if r[4] or not excl.setdefault(r[6], bool(people_excluded(r[6])))]
        detach_excluded_faces()
    rows = [r[:6] for r in rows]
    if not rows:
        return 0
    by_mode = {}
    for rid, blob, m, _n, _c, _o in rows:
        by_mode.setdefault(m or default_mode, []).append(
            (rid, np.frombuffer(blob, dtype=np.float32)))

    name_by_id = {rid: (nm or "") for rid, _b, _m, nm, cf, _o in rows if cf}
    old_by_id = {rid: (o if o is not None else -1) for rid, _b, _m, _n, _c, o in rows}
    db = _db()
    new_members, base = {}, 0            # new (mode-offset) label -> [row ids]
    for mode, items in by_mode.items():
        ids  = [i for i, _ in items]
        vecs = [v for _, v in items]
        fs = _faces()
        if not fs:
            continue
        labels = fs["cluster"](vecs, mode=mode, eps=eps_for(mode))
        labels = _enforce_confirmed_names(ids, labels, name_by_id)
        labels = _drop_denied(ids, labels, name_by_id, not_name)
        for i, lab in zip(ids, labels):
            if int(lab) >= 0:
                new_members.setdefault(int(lab) + base, []).append(i)
        base += len({l for l in labels if l >= 0})
    # Keep cluster ids STABLE across reclusters: .person records and the persons
    # cache are keyed by cluster_id, so renumbering from 0 every time silently
    # re-pointed every person record at whatever cluster now had its old number.
    # Each new cluster inherits the old id its members mostly came from (largest
    # cluster claims first); the rest get ids above anything ever used.
    next_id = max([max(old_by_id.values(), default=-1),
                   db.execute(f"SELECT COALESCE(MAX(cluster_id),-1) FROM {table}").fetchone()[0]]) + 1
    taken, assign = set(), {}
    for lab, members in sorted(new_members.items(), key=lambda kv: -len(kv[1])):
        olds = [old_by_id[i] for i in members if old_by_id[i] >= 0]
        want = max(set(olds), key=olds.count) if olds else -1
        if want < 0 or want in taken:
            want, next_id = next_id, next_id + 1
        taken.add(want); assign[lab] = want
    updates = [(-1, i) for i in old_by_id]
    for lab, members in new_members.items():
        updates += [(-1 if not_cluster.get(i) == assign[lab] else assign[lab], i) for i in members]
    for cid, rid in updates:
        _rows(table, "id=?", (rid,), set={"cluster_id": cid})
    return len(new_members)

def _drop_denied(ids, labels, name_by_id, not_name):
    """! @brief A face a user said is NOT someone leaves any cluster that carries that
    confirmed name (it stays unclustered, for the user to name or leave), unless it is
    confirmed as that person since."""
    if not not_name:
        return labels
    names = {}
    for rid, lab in zip(ids, labels):
        if lab >= 0 and name_by_id.get(rid):
            names.setdefault(lab, set()).add(name_by_id[rid])
    return [-1 if lab >= 0 and not_name.get(rid) and not_name[rid] in names.get(lab, ())
            and name_by_id.get(rid) != not_name[rid] else lab
            for rid, lab in zip(ids, labels)]


def _enforce_confirmed_names(ids, labels, name_by_id):
    """! @brief Never let one cluster hold two different confirmed names.

    Post-process the clusterer's labels: for every proposed cluster, look at the
    confirmed names inside it. If it carries more than one, split it by name -
    each confirmed name keeps its own sub-cluster, and unconfirmed members follow
    the confirmed name they sit closest to *by majority* (we have no vectors here,
    so unnamed rows go to the largest confirmed group in that cluster, which is the
    safe default; a wrongly-attached face is one deny click away, a wrong MERGE of
    two named people is not). Clusters with 0 or 1 confirmed name are untouched.
    """
    if not name_by_id:
        return labels
    # Group row-indices by proposed label.
    members = {}
    for pos, (rid, lab) in enumerate(zip(ids, labels)):
        if lab >= 0:
            members.setdefault(lab, []).append(pos)
    out = list(labels)
    next_lab = (max([l for l in labels if l >= 0], default=-1)) + 1
    for lab, poss in members.items():
        names = {name_by_id[ids[p]] for p in poss
                 if ids[p] in name_by_id and name_by_id[ids[p]]}
        if len(names) <= 1:
            continue
        # More than one confirmed name in this cluster: carve one sub-cluster per
        # name. The largest confirmed name keeps the original label; the rest get
        # fresh labels. Unconfirmed rows attach to the majority confirmed name.
        by_name = {}
        for p in poss:
            nm = name_by_id.get(ids[p], "")
            by_name.setdefault(nm, []).append(p)
        # Order named groups by size, largest first; "" (unconfirmed) handled after.
        named = sorted(((nm, ps) for nm, ps in by_name.items() if nm),
                       key=lambda kv: -len(kv[1]))
        majority_name = named[0][0]
        label_for_name = {majority_name: lab}
        for nm, _ps in named[1:]:
            label_for_name[nm] = next_lab
            next_lab += 1
        for p in poss:
            nm = name_by_id.get(ids[p], "")
            out[p] = label_for_name[nm] if nm else label_for_name[majority_name]
    return out

def _recluster(everything=False) -> int:
    """!
    @brief Recluster every cached face embedding; the names in the files seed the clusters,
           whatever the cache said before.
    @param everything  read every file's names again, not only those of files that changed.
    @return Number of face clusters found.
    """
    _faces_from_files(everything)
    _rows("face_regions", "COALESCE(confirmed,0)=0 AND COALESCE(name,'')<>''", set={"name": ""}, commit=True)
    eps = state.get("face_cluster_eps") or None
    total = _recluster_table("face_regions", "arcface", lambda _m: eps)
    db = _db()
    _propagate_cluster_names(db, "face_regions")
    db.commit()
    if _body_on():
        _recluster_bodies()
    return total

def _propagate_cluster_names(db, table: str) -> set:
    """!
    @brief Copy each cluster's confirmed name onto its unconfirmed rows as a suggestion.
    @return Set of cluster_ids that received a name (for callers with extra fallback logic).
    """
    named = set()
    for (lab,) in db.execute(
            f"SELECT DISTINCT cluster_id FROM {table} WHERE cluster_id>=0").fetchall():
        known = db.execute(
            f"SELECT name FROM {table} WHERE cluster_id=? AND confirmed=1 "
            "AND name<>'' LIMIT 1", (lab,)).fetchone()
        if known:
            _rows(table, "cluster_id=? AND confirmed=0", (lab,), set={"name": known[0]})
            named.add(lab)
    return named

def _recluster_bodies() -> int:
    """!
    @brief Cluster cached body re-id embeddings; unnamed clusters borrow their associated face name.
    @return Number of body clusters found.
    """
    bs = _bodies()
    if not bs:
        return 0
    total = _recluster_table("body_regions", "reid", bs["eps_for"])

    db = _db()
    named = _propagate_cluster_names(db, "body_regions")
    for (lab,) in db.execute(
            "SELECT DISTINCT cluster_id FROM body_regions WHERE cluster_id>=0").fetchall():
        if lab in named:
            continue
        # No confirmed body name -> borrow the majority associated face name via face_id.
        face_name = db.execute(
            "SELECT f.name, COUNT(*) c FROM body_regions b "
            "JOIN face_regions f ON f.id=b.face_id "
            "WHERE b.cluster_id=? AND f.name<>'' "
            "GROUP BY f.name ORDER BY c DESC LIMIT 1", (lab,)).fetchone()
        if face_name:
            _rows("body_regions", "cluster_id=? AND confirmed=0", (lab,), set={"name": face_name[0]})
    db.commit()
    return total

# -- Unified person model ------------------------------------------------------
def _build_appearances(cluster_id: int) -> list:
    """! @brief Split a face cluster into time-scoped appearances by embedding drift.
    @return List of appearance dicts, each with era-scoped centroids, membership and date span.
    """
    rows = _db().execute(
        "SELECT fr.id, fr.rel_path, fr.embedding, f.d_original_epoch, f.d_capture_epoch "
        "FROM face_regions fr JOIN files f ON f.rel_path=fr.rel_path "
        "WHERE fr.cluster_id=? AND fr.embedding IS NOT NULL", (cluster_id,)).fetchall()
    if not rows:
        return []
    embs = np.stack([np.frombuffer(r[2], np.float32) for r in rows])
    epochs = [(r[3] if r[3] is not None else r[4]) for r in rows]
    labels = appearances.cluster_eras(embs, eps=float(state.get("appearance_eps", 0.35)))
    rank = appearances.order_eras_by_time(labels, epochs)
    out = []
    for lbl in sorted(set(labels.tolist()), key=lambda l: rank[l]):
        idxs = [i for i in range(len(rows)) if labels[i] == lbl]
        app = personlib.blank_appearance(f"era{rank[lbl]}")
        app["label"] = f"era {rank[lbl]}"
        app["rel_paths"] = sorted({rows[i][1] for i in idxs})
        centroid = np.mean([embs[i] for i in idxs], axis=0)
        norm = np.linalg.norm(centroid)
        app["centroids"]["arcface"] = (centroid / norm).tolist() if norm else centroid.tolist()
        dated = [epochs[i] for i in idxs if epochs[i] is not None]
        if dated:
            app["date_span"] = {"min": min(dated), "max": max(dated)}
        out.append(app)
    return out

def person_for_cluster(cluster_id: int, create: bool = True) -> Optional[str]:
    """! @brief Resolve a face cluster to its person uuid, creating the record on first use.
    @return The person uuid, or None when absent and create is False. The DB row is
            only a cache; the record file under .persons is the source of truth.
    """
    db = _db()
    row = db.execute("SELECT uuid FROM persons WHERE cluster_id=?",
                     (cluster_id,)).fetchone()
    if row and personlib.read(MEDIA_DIR, row[0]) is not None:
        return row[0]
    if not create:
        return None
    name = db.execute(
        "SELECT name FROM face_regions WHERE cluster_id=? AND name<>'' LIMIT 1",
        (cluster_id,)).fetchone()
    desc = personlib.create(MEDIA_DIR, name[0] if name else "")
    desc["clusters"]["face"] = [cluster_id]
    desc["appearances"] = _build_appearances(cluster_id)
    body = db.execute(
        "SELECT DISTINCT b.cluster_id FROM body_regions b "
        "JOIN face_regions f ON f.id=b.face_id "
        "WHERE f.cluster_id=? AND b.cluster_id>=0", (cluster_id,)).fetchall()
    if body:
        desc["clusters"]["body"] = [b[0] for b in body]
    personlib.write(MEDIA_DIR, desc)
    db.execute("INSERT OR REPLACE INTO persons(cluster_id, uuid) VALUES (?,?)",
               (cluster_id, desc["uuid"]))
    db.commit()
    return desc["uuid"]

def _default_appearance_id(person_uuid: str) -> Optional[str]:
    """! @brief The most-populated appearance's id, used when a caller names none."""
    desc = personlib.read(MEDIA_DIR, person_uuid)
    if not desc or not desc["appearances"]:
        return None
    return max(desc["appearances"], key=lambda a: len(a["rel_paths"]))["id"]

def store_person_field(cluster_id: int, section: str, key: str, value,
                       appearance_id: Optional[str] = None) -> bool:
    """! @brief Shared per-field write used by BOTH the pipeline and LLM actions.
    @param section 'bio' (person-level) or 'body' (era-level).
    @param appearance_id Era to write body fields into; defaults to the largest era.
    @return True on success. This is the unification point: an action no longer
            collapses into a description blob, it fills the same slot the pipeline does.
    """
    person_uuid = person_for_cluster(cluster_id, create=True)
    if not person_uuid:
        return False
    if section == "body" and appearance_id is None:
        appearance_id = _default_appearance_id(person_uuid)
    return personlib.set_field(MEDIA_DIR, person_uuid, section, key, value, appearance_id)

def _write_reciprocal_edges(person_uuid: str, line: str, edges: list) -> None:
    """! @brief Write the back-edge on each linked person so both records hold the link.
    @param edges The edges just written on person_uuid; external edges (no uuid) are
           skipped since they have no record to write to. 
    """
    this = personlib.read(MEDIA_DIR, person_uuid)
    this_name = this["name"] if this else ""
    is_female = (this["bio"].get("gender") or "").lower().startswith("f") if this else None
    for e in edges:
        other = e.get("uuid")
        if not other:
            continue
        other_desc = personlib.read(MEDIA_DIR, other)
        if other_desc is None:
            continue
        back = personlib.reciprocal_line(line, is_female)
        if back is None:
            continue
        edge = personlib._edge(person_uuid, this_name)
        if back in personlib.SINGLE_RELATIONS:
            personlib.set_relationship(MEDIA_DIR, other, back, [edge])
            continue
        existing = other_desc["relationships"][back]
        if not any(x.get("uuid") == person_uuid for x in existing):
            existing.append(edge)
            personlib.set_relationship(MEDIA_DIR, other, back, existing)

def rebuild_persons_cache() -> int:
    """! @brief Rebuild the persons DB cache from the .persons source-of-truth files.
    @return Number of cluster->uuid mappings restored.
    """
    db = _db()
    db.execute("DELETE FROM persons")
    n = 0
    for desc in personlib.list_all(MEDIA_DIR):
        for cid in desc.get("clusters", {}).get("face", []):
            db.execute("INSERT OR REPLACE INTO persons(cluster_id, uuid) VALUES (?,?)",
                       (cid, desc["uuid"]))
            n += 1
    db.commit()
    return n

def _person_cluster_skeletons(cluster_id: int, rel_set: set) -> list:
    """! @brief Per-image skeletons for one appearance, matched to that person's body box.
    @param rel_set Only images in this era contribute, so poses never mix across eras.
    @return List of keypoint lists (each a list of {x,y,v}); an image contributes
            only the skeleton whose visible keypoints best fall inside the body box.
    """
    rows = _db().execute(
        "SELECT b.rel_path, b.cx, b.cy, b.w, b.h FROM body_regions b "
        "JOIN face_regions f ON f.id=b.face_id WHERE f.cluster_id=?",
        (cluster_id,)).fetchall()
    out = []
    for rel, cx, cy, w, h in rows:
        if rel not in rel_set:
            continue
        xmp = get_safe_path(MEDIA_DIR, os.path.splitext(rel)[0] + ".xmp")
        pose_data = _read_pose_from_xmp(xmp)
        people = (pose_data or {}).get("people", []) or []
        if not people:
            continue
        box = {"cx": cx, "cy": cy, "w": w, "h": h}
        best = max(people, key=lambda p: _kpts_in_box(p, box))
        if _kpts_in_box(best, box) > 0:
            out.append(best.get("keypoints", []))
    return out

def _resolve_appearance(cluster_id: int, appearance_id: Optional[str]):
    """! @brief Resolve (person_uuid, appearance dict) for a cluster + optional era id.
    @return (uuid, appearance) or (None, None); defaults to the largest era.
    """
    person_uuid = person_for_cluster(cluster_id, create=True)
    if not person_uuid:
        return None, None
    if appearance_id is None:
        appearance_id = _default_appearance_id(person_uuid)
    desc = personlib.read(MEDIA_DIR, person_uuid)
    app = personlib.get_appearance(desc, appearance_id or "") if desc else None
    return person_uuid, app

def estimate_person_tpose(cluster_id: int, appearance_id: Optional[str] = None):
    """! @brief Aggregate one appearance's skeletons into a canonical T-pose in the record.
    @return (True, "") when a T-pose was estimated and written for that era; otherwise
            (False, reason) with a user-facing explanation of what is missing.
    """
    person_uuid, app = _resolve_appearance(cluster_id, appearance_id)
    if app is None:
        return False, "No person/appearance is linked to this cluster yet."
    skeletons = _person_cluster_skeletons(cluster_id, set(app["rel_paths"]))
    if not skeletons:
        return False, ("No pose skeletons found for this appearance. Run the pose "
                       "stage on these images first (Pipeline \u2192 Pose), or check "
                       "that .xmp sidecars with keypoints exist next to the images.")
    aggregate = HOST.get_service("pose.tpose")
    if aggregate is None:
        return False, "The pose module is disabled; enable it to estimate T-poses."
    tpose = aggregate(skeletons)
    if tpose is None:
        return False, (f"Found {len(skeletons)} skeleton(s), but too few have both "
                       "shoulders and hips visible to anchor a T-pose (need at least "
                       "2 full-torso views). Add clearer full-body images of this "
                       "appearance.")
    personlib.put_member(MEDIA_DIR, person_uuid,
                         personlib.tpose_member(app["id"]), json.dumps(tpose).encode())
    app["has_tpose"] = True
    personlib.upsert_appearance(MEDIA_DIR, person_uuid, app)
    return True, ""

def _person_body_crops(cluster_id: int, rel_set: set, min_frac: float = 0.15,
                       cap: int = 400):
    """! @brief Load all reasonably-sized body crops for one appearance's images.
    @param rel_set Only images in this era are loaded, so shapes never mix across eras.
    @param min_frac Skip boxes whose smaller side is under this fraction of the image;
           a truncated or tiny crop yields a bad SMPL fit and would only add noise.
    @param cap Most crops to load, largest first, so a huge era stays bounded.
    @return List of (bgr_image, box); empty when the era has none on disk.
    """
    rows = _db().execute(
        "SELECT b.rel_path, b.cx, b.cy, b.w, b.h FROM body_regions b "
        "JOIN face_regions f ON f.id=b.face_id WHERE f.cluster_id=? "
        "ORDER BY b.w*b.h DESC LIMIT ?", (cluster_id, cap * 4)).fetchall()
    out = []
    for rel, cx, cy, w, h in rows:
        if rel not in rel_set or min(w, h) < min_frac:
            continue
        fp = get_safe_path(MEDIA_DIR, rel)
        if not fp:
            continue
        img = read_jxl(fp)
        if img is None:
            continue
        out.append((_to_bgr(img), {"cx": cx, "cy": cy, "w": w, "h": h}))
        if len(out) >= cap:
            break
    return out

def estimate_person_mesh(cluster_id: int, appearance_id: Optional[str] = None) -> bool:
    """! @brief Estimate a canonical body mesh for one appearance and store it as its mesh.obj.
    @return True when a mesh was produced and written for that era; False if the
            estimator is absent, the person/era is unresolved, or too few usable
            crops exist. Shape is averaged across the era's crops with outliers
            dropped - never mixed across eras, never a single view.
    """
    bs = _bodies()
    if not bs or not bs["have_mesh_estimator"]():
        return False, ("No body-mesh estimator is installed. Install the optional "
                       "SMPL body estimator and its weights to enable this.")
    person_uuid, app = _resolve_appearance(cluster_id, appearance_id)
    if app is None:
        return False, "No person/appearance is linked to this cluster yet."
    crops = _person_body_crops(cluster_id, set(app["rel_paths"]))
    if not crops:
        return False, ("No usable body crops for this appearance (need body regions "
                       "at least 15% of the image). Add clearer full-body images.")
    mesh = bs["estimate_shape"](crops)
    if mesh is None:
        return False, (f"Loaded {len(crops)} body crop(s) but the estimator could "
                       "not fit a stable shape across them.")
    obj = bs["mesh_to_obj"](*mesh)
    personlib.put_member(MEDIA_DIR, person_uuid, personlib.mesh_member(app["id"]), obj)
    app["has_mesh"] = True
    personlib.upsert_appearance(MEDIA_DIR, person_uuid, app)
    return True, ""

def _person_face_crops(cluster_id: int, rel_set: set,
                       min_frac: float = 0.06,
                       cap: int = 300):
    """! @brief Load face crops for one appearance's images, for 3D face fitting.
    @param rel_set Only images in this era contribute, so a face mesh never mixes
           an 18- and a 60-year-old face - same era-isolation as the body path.
    @param min_frac Skip face boxes whose smaller side is under this fraction of the
           image; a tiny or truncated face gives a garbage 3DMM fit.
    @return List of (bgr_image, box), largest first and capped; empty when none.
    @note Reads face_regions (not body_regions): the face box is what the 3DMM /
          deep3d fit is anchored on. Confirmed, unknown-excluded rows only.
    """
    rows = _db().execute(
        "SELECT rel_path, cx, cy, w, h FROM face_regions "
        "WHERE cluster_id=? AND COALESCE(unknown,0)=0 AND COALESCE(not_face,0)=0 "
        "ORDER BY w*h DESC LIMIT ?", (cluster_id, cap * 4)).fetchall()
    out = []
    for rel, cx, cy, w, h in rows:
        if rel not in rel_set or min(w, h) < min_frac:
            continue
        fp = get_safe_path(MEDIA_DIR, rel)
        if not fp:
            continue
        img = read_jxl(fp)
        if img is None:
            continue
        out.append((_to_bgr(img), {"cx": cx, "cy": cy, "w": w, "h": h}))
        if len(out) >= cap:
            break
    return out

def estimate_person_face_mesh(cluster_id: int,
                              appearance_id: Optional[str] = None) -> bool:
    """! @brief Estimate a canonical 3D FACE mesh for one appearance and store it.
    @return True when a face mesh was produced and written for that era; False if no
            face estimator is installed, the person/era is unresolved, or too few
            usable crops exist. Identity shape is averaged across the era's face
            crops (expression/pose dropped), never mixed across eras.
    @note Stored as the appearance's face_mesh member, distinct from the body mesh,
          so the viewer's Face/Body toggle picks which to load.
    """
    fs = _faces()
    if not fs or not fs["have_face_estimator"]():
        return False, ("No face estimator available: the buffalo_l face model isn't "
                       "loadable. Ensure insightface and its models are installed - "
                       "the default landmark-based face mesh needs no extra download.")
    person_uuid, app = _resolve_appearance(cluster_id, appearance_id)
    if app is None:
        return False, "No person/appearance is linked to this cluster yet."
    crops = _person_face_crops(cluster_id, set(app["rel_paths"]))
    if not crops:
        return False, ("No usable face crops for this appearance (need face regions "
                       f"at least 6% of the image, "
                       "confirmed and not marked unknown). Add clearer face images.")
    mesh = fs["estimate_shape"](crops)
    if mesh is None:
        return False, (f"Loaded {len(crops)} face crop(s) but the estimator could "
                       "not fit a stable identity shape across them.")
    obj = fs["mesh_to_obj"](*mesh)
    personlib.put_member(MEDIA_DIR, person_uuid,
                         personlib.face_mesh_member(app["id"]), obj)
    app["has_face_mesh"] = True
    personlib.upsert_appearance(MEDIA_DIR, person_uuid, app)
    return True, ""

# -- Faces API -----------------------------------------------------------------
def _cluster_summary(table, extra_cols, sample_cols, sample_key, row_to_sample,
                     extra_to_fields=None, sample_limit=30, flag_filter=""):
    """! @brief Shared face/body cluster listing. One aggregate query for counts/names and
    one windowed query for up-to-N samples per cluster, instead of a per-cluster
    sample SELECT (N+1 -> 2 queries total).

    `flag_filter` is an extra SQL predicate (e.g. exclude unknown/not_face rows for
    the face table) applied to every row the listing considers."""
    db = _db()
    agg_extra = (", " + extra_cols) if extra_cols else ""
    ff = (" AND " + flag_filter) if flag_filter else ""
    rows = db.execute(
        f"SELECT cluster_id, COUNT(*), COALESCE(MAX(name),''), "
        f"       MAX(confirmed), MAX(embed_mode){agg_extra} "
        f"FROM {table} WHERE cluster_id>=0{ff} "
        "GROUP BY cluster_id ORDER BY COUNT(*) DESC").fetchall()
    # Pull all samples in one pass, ranked within each cluster.
    samples = {}
    for r in db.execute(
            f"SELECT {sample_cols} FROM ("
            f"  SELECT {sample_cols}, ROW_NUMBER() OVER "
            "        (PARTITION BY cluster_id ORDER BY id) rn "
            f"  FROM {table} WHERE cluster_id>=0{ff}) "
            f"WHERE rn<=?", (sample_limit,)).fetchall():
        samples.setdefault(r[-1], []).append(r)
    clusters = []
    for row in rows:
        cid, n, name, conf, mode = row[0], row[1], row[2], row[3], row[4]
        entry = {"id": cid, "count": n, "name": name or "",
                 "confirmed": bool(conf), "mode": mode or "",
                 sample_key: [row_to_sample(r) for r in samples.get(cid, [])]}
        if extra_to_fields:
            entry.update(extra_to_fields(row))
        clusters.append(entry)
    clusters.sort(key=lambda c: (bool(c["name"]), -c["count"]))
    singles = db.execute(
        f"SELECT COUNT(*) FROM {table} WHERE cluster_id<0").fetchone()[0]
    return clusters, singles

def _cluster_outlier_dists(cluster_ids):
    """! @brief For each given face cluster, cosine distance of every member from the
    cluster centroid, keyed by face-region id.

    This is what powers "show the least-certain faces last": a face far from its
    cluster's centroid is the one most likely to have been swept in by mistake, so
    the UI floats those to the bottom of the group where they're easy to deny.
    Unknown / not_face rows are excluded (they aren't part of the identity).
    Returns {face_id: distance in 0..2}; empty when embeddings are missing.
    """
    if not cluster_ids:
        return {}
    db = _db()
    ph = ",".join("?" * len(cluster_ids))
    rows = db.execute(
        f"SELECT id,cluster_id,embedding FROM face_regions "
        f"WHERE cluster_id IN ({ph}) AND embedding IS NOT NULL "
        "AND COALESCE(unknown,0)=0 AND COALESCE(not_face,0)=0",
        [int(c) for c in cluster_ids]).fetchall()
    by_c = {}
    for fid, cid, blob in rows:
        by_c.setdefault(cid, []).append((fid, np.frombuffer(blob, np.float32)))
    dists = {}
    for cid, items in by_c.items():
        vs = [v for _, v in items if v is not None and v.size]
        if len(vs) < 2:
            continue
        # Guard against mixed embedding widths (arcface vs appearance) in one row set.
        w = {}
        for v in vs:
            w[v.size] = w.get(v.size, 0) + 1
        dom = max(w, key=w.get)
        M = np.stack([v for v in vs if v.size == dom]).astype(np.float32)
        n = np.linalg.norm(M, axis=1, keepdims=True); n[n == 0] = 1.0
        M = M / n
        centroid = M.mean(axis=0)
        cn = np.linalg.norm(centroid) or 1.0
        centroid = centroid / cn
        for fid, v in items:
            if v is None or v.size != dom:
                continue
            vv = v.astype(np.float32)
            vn = np.linalg.norm(vv) or 1.0
            dists[fid] = float(1.0 - float(np.dot(vv / vn, centroid)))
    return dists

# -- gender / birth year per person ------------------------------------------------
# A per-face gender call is a guess with a confidence, and a per-face age is only
# meaningful against the date the photo was taken. So a person gets:
#   gender  only when enough faces call it confidently and nearly all agree
#           (a 51/49 split is "unsure", not "male");
#   born    a birth-year range from (photo year - estimated age) over dated photos,
#           never an average age across decades of photos.
_GENDER_SURE = 0.25        # a face votes when its p_male is <= .25 or >= .75
_YEAR_S = 365.25 * 86400.0
# capture dates only: d_digitized is the scan date of an old print, d_modified a file time
_PHOTO_EPOCH = "COALESCE(files.d_original_epoch, files.d_capture_epoch, files.d_actual_epoch)"

def _gender_of(rows, min_faces: int, min_share: float) -> dict:
    """! @brief {gender: 'M'|'F'|'?', gender_share, gender_faces} from per-face (p_male,
    gender) rows; {} when no face has a call. '?' = too few confident faces, or
    they don't agree by min_share."""
    votes = []
    for p_male, g in rows:
        if p_male is not None:
            if abs(float(p_male) - 0.5) >= _GENDER_SURE:
                votes.append(float(p_male) >= 0.5)
        elif g in ("M", "F"):                     # rows from before p_male was kept
            votes.append(g == "M")
    if not votes:
        return {}
    n, m = len(votes), sum(votes)
    share = max(m, n - m) / float(n)
    sure = n >= min_faces and share >= min_share
    return {"gender": ("M" if m > n - m else "F") if sure else "?",
            "gender_lean": "M" if m > n - m else "F" if m < n - m else "",
            "gender_share": round(share, 2), "gender_faces": n}

def _wquantile(vals, weights, q: float) -> float:
    """! @brief Weighted quantile (q in 0..1) of vals."""
    order = np.argsort(vals)
    v, w = np.asarray(vals, np.float64)[order], np.asarray(weights, np.float64)[order]
    c = np.cumsum(w) - 0.5 * w
    return float(np.interp(q * w.sum(), c, v))

def _birth_of(rows) -> dict:
    """! @brief {born, born_lo, born_hi, born_faces} from per-face (age, photo epoch) rows.
    Each dated face says born = photo year - age. Young faces weigh more (an age
    model is off by a year or two on a child, by five or more on an adult); faces
    more than 15 years from the first median are dropped as a wrong date or a
    stranger in the cluster. One dated face gives a wide range, none gives {}."""
    pts = [(1970.0 + float(ep) / _YEAR_S - float(a), 1.0 / (4.0 + float(a)))
           for a, ep in rows if a is not None and ep is not None and float(ep) > 0]
    if not pts:
        return {}
    b, w = [p[0] for p in pts], [p[1] for p in pts]
    if len(pts) == 1:
        age = 1.0 / w[0] - 4.0
        pad = max(2.0, 0.25 * age)
        return {"born": int(round(b[0])), "born_lo": int(round(b[0] - pad)),
                "born_hi": int(round(b[0] + pad)), "born_faces": 1}
    med = _wquantile(b, w, 0.5)
    keep = [(x, y) for x, y in zip(b, w) if abs(x - med) <= 15.0] or list(zip(b, w))
    b, w = [k[0] for k in keep], [k[1] for k in keep]
    return {"born": int(round(_wquantile(b, w, 0.5))), "born_lo": int(np.floor(_wquantile(b, w, 0.25))),
            "born_hi": int(np.ceil(_wquantile(b, w, 0.75))), "born_faces": len(b)}

def _attach_attributes(clusters: list) -> None:
    """! @brief Gender (with how sure) and birth-year range on each face cluster. A gender
    or birthday the user set on the person record is shown instead of the estimate
    (`*_src` = "user"); nothing here writes to the record."""
    ids = [c["id"] for c in clusters]
    if not ids:
        return
    by = {}
    for i in range(0, len(ids), 900):
        part = ids[i:i + 900]
        for cid, p_male, g, age, ep in _db().execute(
                f"SELECT f.cluster_id, f.p_male, f.gender, f.age, {_PHOTO_EPOCH} "
                "FROM face_regions f LEFT JOIN files ON files.rel_path=f.rel_path "
                f"WHERE f.cluster_id IN ({','.join('?' * len(part))}) "
                "AND COALESCE(f.unknown,0)=0 AND COALESCE(f.not_face,0)=0", part).fetchall():
            by.setdefault(cid, []).append((p_male, g, age, ep))
    min_faces = int(state.get("person_gender_min_faces") or 3)
    min_share = float(state.get("person_gender_min_share") or 0.8)
    descs, by_cluster = _person_meta()
    for c in clusters:
        rows = by.get(c["id"]) or []
        g = _gender_of([(r[0], r[1]) for r in rows], min_faces, min_share)
        b = _birth_of([(r[2], r[3]) for r in rows])
        c.update(g)
        c.update(b)
        c["gender_src"] = "faces" if g else ""
        c["born_src"] = "faces" if b else ""
        # What the user set on the person record wins; the estimate is only kept
        # beside it (gender_est / born_est) when it disagrees, as a hint, never a write.
        bio = (descs.get(by_cluster.get(c["id"]), {}) or {}).get("bio") or {}
        ug = {"male": "M", "female": "F"}.get(str(bio.get("gender") or "").lower())
        if ug:
            if g.get("gender") in ("M", "F") and g["gender"] != ug:
                c["gender_est"] = g["gender"]
            c.update(gender=ug, gender_src="user")
        m = re.match(r"\s*(\d{4})", str(bio.get("birthday") or ""))
        if m:
            y = int(m.group(1))
            if b and not (b["born_lo"] <= y <= b["born_hi"]):
                c["born_est"] = f"{b['born_lo']}-{b['born_hi']}"
            c.update(born=y, born_lo=y, born_hi=y, born_src="user")

def _attach_name_hints(clusters: list) -> None:
    """! @brief An unnamed cluster's most suggested name (metadata / LLM / known-person
    match), with how many of its faces carry it, as `name_hint` / `name_hint_n`."""
    ids = [c["id"] for c in clusters if not c.get("name")]
    if not ids:
        return
    ph = ",".join("?" * len(ids))
    best = {}
    for cid, hint, n in _db().execute(
            f"SELECT cluster_id, name_hint, COUNT(*) FROM face_regions WHERE cluster_id IN ({ph}) "
            "AND COALESCE(name_hint,'')<>'' AND COALESCE(confirmed,0)=0 "
            "GROUP BY cluster_id, name_hint", ids).fetchall():
        if n > best.get(cid, ("", 0))[1]:
            best[cid] = (hint, n)
    for c in clusters:
        if c["id"] in best:
            c["name_hint"], c["name_hint_n"] = best[c["id"]]

def api_face_clusters():
    """! @brief Clusters for the Faces tab, biggest first. Unnamed clusters lead.

    Unknown and not_face rows are excluded from the listing. Each face sample
    carries `dist` (cosine distance from its cluster centroid) so the UI can sort
    the least-certain / most-distinct faces to the bottom of each group, making the
    one or two wrongly-merged faces easy to spot and deny."""
    clusters, singles = _cluster_summary(
        "face_regions", "",
        "id,rel_path,cx,cy,w,h,cluster_id", "faces",
        lambda r: {"id": r[0], "rel": r[1], "cx": r[2], "cy": r[3],
                   "w": r[4], "h": r[5]},
        flag_filter="COALESCE(unknown,0)=0 AND COALESCE(not_face,0)=0",
        sample_limit=60)
    _attach_name_hints(clusters)
    _attach_attributes(clusters)
    dists = _cluster_outlier_dists([c["id"] for c in clusters])
    if dists:
        for c in clusters:
            for f in c["faces"]:
                if f["id"] in dists:
                    f["dist"] = round(dists[f["id"]], 4)
            # Sort each cluster's shown faces by ascending certainty distance so
            # the most-distinct (likely-wrong) faces land last.
            c["faces"].sort(key=lambda f: f.get("dist", 0.0))
            c["max_dist"] = round(max((f.get("dist", 0.0) for f in c["faces"]),
                                      default=0.0), 4)
    # Bodies: the person boxes bound to this face cluster (a face inside the
    # box), and the extra images its body cluster reaches where NO face of this
    # person was usable. That bridge is the whole point of body embedding, so
    # the card shows both the body chips and the "+N via body" count.
    if _body_on() and clusters:
        _attach_body_info(clusters)
    # How many faces are parked as "unknown", for the tab to show a count.
    unknown_n = _db().execute(
        "SELECT COUNT(*) FROM face_regions WHERE COALESCE(unknown,0)=1").fetchone()[0]
    # Per-viewer favourites lead; hidden people only with ?show_hidden=1.
    clusters, hidden_n = _people_filter_sort(_annotate(clusters, cluster_key="id"))
    return jsonify({"clusters": clusters, "unclustered": singles,
                    "unknown": unknown_n,
                    "hidden_people": hidden_n,
                    "bodies": _body_on(),
                    # a probe: answering it must not download / load the recognition pack
                    "identity": bool(_faces() and _faces()["identity_available"]())})

def _body_cluster_ids_for_face_cluster(db, face_cid: int) -> list:
    """! @brief Body clusters bound to a face cluster: any body row holding one of its
    faces votes for its body cluster; keep clusters where that binding is the
    majority so one mis-binding can't hijack a stranger's body cluster."""
    rows = db.execute(
        "SELECT b.cluster_id, COUNT(*) FROM body_regions b "
        "JOIN face_regions f ON f.id=b.face_id "
        "WHERE f.cluster_id=? AND b.cluster_id>=0 GROUP BY b.cluster_id",
        (face_cid,)).fetchall()
    out = []
    for bcid, n in rows:
        total = db.execute("SELECT COUNT(*) FROM body_regions WHERE cluster_id=? "
                           "AND face_id IS NOT NULL", (bcid,)).fetchone()[0]
        if total and n * 2 >= total:
            out.append(int(bcid))
    return out

def _attach_body_info(clusters: list, sample: int = 12) -> None:
    db = _db()
    for c in clusters:
        bcids = _body_cluster_ids_for_face_cluster(db, c["id"])
        c["body_clusters"] = bcids
        c["bodies"] = []
        c["body_only"] = 0
        if not bcids:
            continue
        ph = ",".join("?" * len(bcids))
        face_rels = {r[0] for r in db.execute(
            "SELECT rel_path FROM face_regions WHERE cluster_id=?", (c["id"],))}
        rows = db.execute(
            f"SELECT id, rel_path, cx, cy, w, h, face_id FROM body_regions "
            f"WHERE cluster_id IN ({ph}) ORDER BY (face_id IS NULL) DESC, id", bcids).fetchall()
        body_only_rels = {r[1] for r in rows if r[1] not in face_rels}
        c["body_only"] = len(body_only_rels)
        # sample: face-less bodies first (they're the new information), then bound ones
        c["bodies"] = [{"id": r[0], "rel": r[1], "cx": r[2], "cy": r[3], "w": r[4],
                        "h": r[5], "bridged": r[1] not in face_rels}
                       for r in rows[:sample]]

def api_body_clusters():
    """! @brief Body (re-id) clusters for the Faces tab, biggest first. Each cluster
    reports how many of its members are linked to a face (associated) so the UI
    can show the face<->body binding strength."""
    clusters, singles = _cluster_summary(
        "body_regions",
        "SUM(CASE WHEN face_id IS NOT NULL THEN 1 ELSE 0 END)",
        "id,rel_path,cx,cy,w,h,face_id,cluster_id", "bodies",
        lambda r: {"id": r[0], "rel": r[1], "cx": r[2], "cy": r[3],
                   "w": r[4], "h": r[5], "face_id": r[6]},
        extra_to_fields=lambda row: {"linked_faces": int(row[5] or 0)})
    return jsonify({"clusters": clusters, "unclustered": singles,
                    "enabled": bool(_body_on()),
                    "identity": bool(_bodies() and _bodies()["have_body_embedder"]())})

def api_body_deny():
    """! @brief A body chip on a person card is wrong: unbind it from its face and push it
    out of its cluster (-1) so the person no longer reaches that photo through
    the body bridge. Confirmed rows are left alone."""
    d = request.json or {}
    bid = int(d.get("id", -1))
    if bid < 0:
        return jsonify({"success": False, "error": tr("msg.id_required")})
    db = _db()
    _rows("body_regions", "id=? AND COALESCE(confirmed,0)=0", (bid,),
          set={"cluster_id": -1, "face_id": None, "name": ""}, commit=True)
    return jsonify({"success": True})

def api_body_name():
    """! @brief Bulk-name a body cluster. Writes the name into every MWG 'person' region
    it covers (metadata is the source of truth), same contract as face naming."""
    d = request.json or {}
    cid  = int(d.get("cluster_id", -1))
    name = (d.get("name") or "").strip()
    if cid < 0 or not name:
        return jsonify({"success": False, "error": tr("msg.cluster_and_name")})
    rows = _db().execute(
        "SELECT id,rel_path,cx,cy,w,h FROM body_regions WHERE cluster_id=?",
        (cid,)).fetchall()
    touched, failed = 0, 0
    for bid, rel, cx, cy, w, h in rows:
        abs_p = get_safe_path(MEDIA_DIR, rel)
        if not abs_p or not os.path.exists(abs_p):
            continue
        meta = read_metadata(abs_p)
        hit = False
        for r in meta["regions"]:
            if (r.get("class_name") == "person"
                    and abs(r["cx"] - cx) < 1e-3 and abs(r["cy"] - cy) < 1e-3):
                r["region_name"] = name
                r["confirmed"]   = True
                hit = True
        if hit and not update_file(abs_p, set={"regions": meta["regions"]}).get("success"):
            failed += 1
            continue
        touched += hit
        _rows("body_regions", "id=?", (bid,), set={"name": name, "confirmed": 1})
    _db().commit()
    if failed:
        return jsonify({"success": False, "named": touched, "error": tr("msg.write_failed", n=failed)})
    return jsonify({"success": True, "named": touched})

def _person_date_flags(cluster_id: int) -> list:
    """! @brief Faces whose stored date disagrees with their embedding era.
    @return One entry per suspect face, with the era's median date as an advisory proposed correction.
    """
    rows = _db().execute(
        "SELECT fr.rel_path, fr.embedding, f.d_original_epoch, f.d_capture_epoch "
        "FROM face_regions fr JOIN files f ON f.rel_path=fr.rel_path "
        "WHERE fr.cluster_id=? AND fr.embedding IS NOT NULL", (cluster_id,)).fetchall()
    if not rows:
        return []
    embs = np.stack([np.frombuffer(r[1], np.float32) for r in rows])
    epochs = [(r[2] if r[2] is not None else r[3]) for r in rows]
    labels = appearances.cluster_eras(embs, eps=float(state.get("appearance_eps", 0.35)))
    flags = appearances.flag_date_disagreements(labels, epochs)
    for fl in flags:
        fl["rel_path"] = rows[fl["index"]][0]
        fl["has_stored_date"] = rows[fl["index"]][2] is not None
    return flags

def _person_rel_paths(cluster_id: int) -> list:
    """! @brief Every image rel_path that contains this person's face cluster."""
    rows = _db().execute(
        "SELECT DISTINCT rel_path FROM face_regions WHERE cluster_id=?",
        (cluster_id,)).fetchall()
    return [r[0] for r in rows]

def _person_tag_frequency(cluster_id: int) -> tuple:
    """! @brief Count image tags across every photo this person appears in.
    @return (counts, image_total) where counts is a list of {tag, count} sorted by
            count desc then name, and image_total is how many of the person's images
            carried any tags. Confirmed tags and suggestions both count; a general tag
            is named without its "general:" prefix. Nothing while the tagging module
            is off or the requester may not read tags.
    """
    rels = _person_rel_paths(cluster_id)
    api = HOST.feature_api("tagging")
    if not rels or api is None:
        return [], 0
    counts: dict = {}
    image_total = 0
    for rel in rels:
        try:
            tags = [t.get("tag") for t in api.get(rel)]
        except PermissionError:
            return [], 0
        except Exception as e:
            access_logger.warning(f"people: tags of {rel}: {e}")
            tags = []
        seen = set()
        for t in tags:
            name = str(t or "").strip()
            if name.lower().startswith("general:"):
                name = name[len("general:"):].strip()
            if not name:
                continue
            key = name.lower()
            if key in seen:
                continue          # count a tag once per image
            seen.add(key)
            counts.setdefault(name, {"tag": name, "count": 0})["count"] += 1
        if seen:
            image_total += 1
    ordered = sorted(counts.values(),
                     key=lambda c: (-c["count"], c["tag"].lower()))
    return ordered, image_total

def api_person_tag_suggestions(cluster_id):
    """! @brief Suggested person tags derived from the tags on this person's images.
    Returns every tag with its occurrence count so the client can apply a threshold
    (absolute count or fraction of the person's tagged images) locally without a
    round-trip per slider move. Already-set person tags/aliases are marked so the UI
    can grey them out."""
    person_uuid = person_for_cluster(cluster_id, create=True)
    if not person_uuid:
        return jsonify({"success": False, "error": tr("msg.no_such_cluster")})
    desc = personlib.read(MEDIA_DIR, person_uuid) or {}
    have = set()
    for k in personlib.LIST_FIELDS:
        for v in desc.get("lists", {}).get(k, []):
            have.add(str(v).strip().lower())
    counts, image_total = _person_tag_frequency(cluster_id)
    for c in counts:
        c["present"] = c["tag"].lower() in have
    return jsonify({"success": True, "suggestions": counts,
                    "image_total": image_total})

def api_person_get(cluster_id):
    """! @brief The unified person record for a face cluster (created on first view).
    Each appearance reports whether its T-pose and mesh exist, plus any faces whose
    stored date disagrees with their embedding era (advisory, never auto-applied)."""
    person_uuid = person_for_cluster(cluster_id, create=True)
    if not person_uuid:
        return jsonify({"success": False, "error": tr("msg.no_such_cluster")})
    desc = personlib.read(MEDIA_DIR, person_uuid)
    for app in desc["appearances"]:
        app["has_tpose"] = personlib.read_member(
            MEDIA_DIR, person_uuid, personlib.tpose_member(app["id"])) is not None
        app["has_mesh"] = personlib.read_member(
            MEDIA_DIR, person_uuid, personlib.mesh_member(app["id"])) is not None
        app["has_face_mesh"] = personlib.read_member(
            MEDIA_DIR, person_uuid, personlib.face_mesh_member(app["id"])) is not None
    # who else starred this person is not the viewer's business: only their own flag
    desc["favorite"] = person_uuid in _user_favs({person_uuid: desc})
    desc.pop("favorites", None)
    return jsonify({"success": True, "person": desc,
                    "body_fields": list(personlib.BODY_FIELDS),
                    "bio_fields": list(personlib.BIO_FIELDS),
                    "list_fields": list(personlib.LIST_FIELDS),
                    "relation_lines": list(personlib.RELATION_LINES),
                    "single_relations": list(personlib.SINGLE_RELATIONS),
                    "date_flags": _person_date_flags(cluster_id),
                    "mesh_estimator": bool(_bodies() and _bodies()["have_mesh_estimator"]()),
                    "face_estimator": bool(_faces() and _faces()["have_face_estimator"]()),
                    "face_estimator_name": (_faces() or {}).get("face_estimator_name", lambda: "")()})

def api_person_field(cluster_id):
    """! @brief Set one body/bio/list field, through the same store the pipeline uses.
    Body fields target an appearance (defaults to the largest era)."""
    d = request.json or {}
    ok = store_person_field(cluster_id, d.get("section", ""), d.get("key", ""),
                            d.get("value", ""), d.get("appearance_id"))
    return jsonify({"success": ok})

def api_person_relationship(cluster_id):
    """! @brief Replace one relationship line and write the reciprocal edge on each linked
    person, so both records hold the link. External edges (name only) write one side."""
    d = request.json or {}
    line = d.get("line", "")
    edges = d.get("edges", []) or []
    person_uuid = person_for_cluster(cluster_id, create=True)
    if not person_uuid or line not in personlib.RELATION_LINES:
        return jsonify({"success": False})
    ok = personlib.set_relationship(MEDIA_DIR, person_uuid, line, edges)
    if ok:
        _write_reciprocal_edges(person_uuid, line, edges)
    return jsonify({"success": ok})

def api_persons_directory():
    """! @brief Typeahead source: every KNOWN (named) person as {uuid, name, cluster_id}.

    A person is anyone with a name - either a written .person record or a named
    face cluster that has no record yet. Unnamed records are excluded: you can't
    link a relationship to a person you can't identify. Named clusters without a
    record are included so typeahead finds every named person in the library, not
    just the few whose editor happens to have been opened (which is what wrote the
    record). uuid is null for those; addRelation stores them as external names.
    """
    db = _db()
    by_uuid = {}          # uuid -> {uuid, name, cluster_id}, named records only
    for desc in personlib.list_all(MEDIA_DIR):
        name = (desc.get("name") or "").strip()
        if not name:
            continue      # can't identify - never offered as a relationship target
        row = db.execute("SELECT cluster_id FROM persons WHERE uuid=? LIMIT 1",
                         (desc["uuid"],)).fetchone()
        by_uuid[desc["uuid"]] = {"uuid": desc["uuid"], "name": name,
                                 "cluster_id": row[0] if row else None}
    linked_clusters = {p["cluster_id"] for p in by_uuid.values()
                       if p["cluster_id"] is not None}
    seen_names = {p["name"].lower() for p in by_uuid.values()}
    out = list(by_uuid.values())
    # Named face clusters with no .person record yet: still real, named people.
    for cid, name in db.execute(
            "SELECT cluster_id, name FROM face_regions "
            "WHERE cluster_id>=0 AND name<>'' GROUP BY cluster_id"):
        name = (name or "").strip()
        if not name or cid in linked_clusters or name.lower() in seen_names:
            continue
        seen_names.add(name.lower())
        out.append({"uuid": None, "name": name, "cluster_id": cid})
    out = _annotate(sorted(out, key=lambda p: p["name"].lower()), uuid_key="uuid")
    # Per-viewer favourites first; hidden people only with ?show_hidden=1.
    out, hidden_n = _people_filter_sort(out)
    return jsonify({"success": True, "people": out, "hidden": hidden_n})

def api_persons_review():
    """! @brief One-sided relationship edges for the review tab (never auto-repaired)."""
    return jsonify({"success": True, "problems": personlib.check_reciprocity(MEDIA_DIR)})

def _run_estimator(fn, cluster_id, appearance_id):
    """! @brief Run an estimator and turn any unexpected error into a clean (False, reason)
    JSON response. Normal 'can't do it' cases already return (False, reason); this
    only catches genuine faults (e.g. a corrupt insightface install raising on the
    canonical mean shape) so the UI shows why instead of an opaque 500."""
    try:
        ok, reason = fn(cluster_id, appearance_id)
    except Exception as e:
        access_logger.error(f"{fn.__name__}: {e}")
        ok, reason = False, f"{type(e).__name__}: {e}"
    return jsonify({"success": ok, "reason": reason})

def api_person_tpose(cluster_id):
    """! @brief Estimate and store the canonical T-pose for one appearance."""
    d = request.json or {}
    return _run_estimator(estimate_person_tpose, cluster_id, d.get("appearance_id"))

def api_person_mesh(cluster_id):
    """! @brief Estimate and store the body mesh for one appearance (no-op if estimator absent)."""
    d = request.json or {}
    return _run_estimator(estimate_person_mesh, cluster_id, d.get("appearance_id"))

def api_person_face_mesh(cluster_id):
    """! @brief Estimate and store the 3D FACE mesh for one appearance (no-op if no face
    estimator is installed)."""
    d = request.json or {}
    return _run_estimator(estimate_person_face_mesh, cluster_id, d.get("appearance_id"))

def api_person_face_mesh_data(cluster_id, appearance_id):
    """! @brief Serve one appearance's canonical FACE mesh as a raw .obj, for the 3D viewer's
    Face mode. 404 when the person, appearance, or face-mesh member is absent so the
    front-end falls back to the placeholder."""
    person_uuid = person_for_cluster(cluster_id, create=False)
    if not person_uuid:
        return "", 404
    data = personlib.read_member(
        MEDIA_DIR, person_uuid, personlib.face_mesh_member(appearance_id))
    if data is None:
        return "", 404
    return data, 200, {"Content-Type": "text/plain; charset=utf-8"}

def api_person_mesh_data(cluster_id, appearance_id):
    """! @brief Serve one appearance's canonical body mesh as a raw .obj, for the 3D viewer.

    Returns 404 when the person, appearance, or mesh member is absent so the
    front-end can fall back to a placeholder rather than erroring."""
    person_uuid = person_for_cluster(cluster_id, create=False)
    if not person_uuid:
        return "", 404
    data = personlib.read_member(
        MEDIA_DIR, person_uuid, personlib.mesh_member(appearance_id))
    if data is None:
        return "", 404
    return data, 200, {"Content-Type": "text/plain; charset=utf-8"}

def api_person_tpose_data(cluster_id, appearance_id):
    """! @brief Serve one appearance's canonical T-pose keypoints as JSON, for the 3D
    viewer's skeleton fallback when no mesh has been estimated yet."""
    person_uuid = person_for_cluster(cluster_id, create=False)
    if not person_uuid:
        return "", 404
    data = personlib.read_member(
        MEDIA_DIR, person_uuid, personlib.tpose_member(appearance_id))
    if data is None:
        return "", 404
    return data, 200, {"Content-Type": "application/json"}

def api_face_scan():
    """! @brief Force a rescan (clears face_done) or just recluster what's cached.

    A rescan used to be a no-op in practice: it reset face_done and returned,
    but nothing consumed the queue (the worker thread was never started) and
    _cache_faces' INSERT OR IGNORE meant even a working rescan could not correct
    a stale embedding. Both are fixed; here we additionally drop unconfirmed
    cached rows so a rescan genuinely re-derives them.
    """
    d = request.json or {}
    reset = bool(d.get("reset") or d.get("rescan"))
    if reset or "reset" in d or "rescan" in d:
        db = _db()
        if reset:
            update_file(where=("1=1", ()), db={"face_done": 0, "body_done": 0},
                        dont_write=True, commit=False)
            _rows("face_regions", "COALESCE(confirmed,0)=0 AND COALESCE(not_face,0)=0 "
                                  "AND COALESCE(unknown,0)=0", remove=True)
            _rows("body_regions", "COALESCE(confirmed,0)=0", remove=True)
            db.commit()
        _face_dirty["v"] = True
        _face_force["v"] = True
        _face_wake.set()
        thread_manager.set_foreground("face")
        thread_manager.wake()
        pending = db.execute(
            "SELECT COUNT(*) FROM files WHERE COALESCE(face_done,0)=0").fetchone()[0]
        verb = "starting" if reset else "resuming"
        HOST.set_status(f"Face scan: {verb} ({pending} image(s))...")
        return jsonify({"success": True, "status": "rescanning", "pending": pending,
                        "reset": reset, "forced": True})
    n = _recluster(everything=True)
    _face_dirty["v"] = False
    return jsonify({"success": True, "clusters": n})

def api_face_recover():
    """! @brief Rebuild names + person links after a broken recluster: pull every confirmed
    name back out of file metadata, drop stale unconfirmed name suggestions,
    recluster (confirmed names never share a cluster), then re-point each .person
    record at the cluster(s) carrying its name."""
    db = _db()
    named = 0
    for (rel,) in db.execute("SELECT DISTINCT rel_path FROM face_regions").fetchall():
        named += _sync_names_from_metadata(rel)
    _rows("face_regions", "COALESCE(confirmed,0)=0", set={"name": ""}, commit=True)
    clusters = _recluster()
    relinked = 0
    for desc in personlib.list_all(MEDIA_DIR):
        name = (desc.get("name") or "").strip()
        if not name:
            continue
        cids = [r[0] for r in db.execute(
            "SELECT DISTINCT cluster_id FROM face_regions WHERE confirmed=1 "
            "AND name=? AND cluster_id>=0", (name,)).fetchall()]
        if cids and sorted(cids) != sorted(desc.get("clusters", {}).get("face", [])):
            desc.setdefault("clusters", {})["face"] = cids
            personlib.write(MEDIA_DIR, desc)
            relinked += 1
    rebuild_persons_cache()
    return jsonify({"success": True, "named": named, "clusters": clusters,
                    "persons_relinked": relinked})

def api_face_progress():
    """! @brief Poll target for the Faces tab: how much of the library is still queued."""
    db = _db()
    fs = _faces()
    pending = db.execute(
        "SELECT COUNT(*) FROM files WHERE COALESCE(face_done,0)=0").fetchone()[0]
    total = db.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    cached = db.execute("SELECT COUNT(*) FROM face_regions").fetchone()[0]
    forced = bool(_face_force["v"])
    # Something works the queue only when the People pipeline's background switch is
    # on (its sweep) or a "Scan faces" run was forced; otherwise unscanned images just
    # wait, and the pane must not say a scan is in progress.
    enabled = "people.pipeline" in HOST.broker.background_capabilities()
    running = forced or enabled
    # idle_wait is only meaningful for the opportunistic scanner; a forced run
    # never waits, so report 0 rather than a countdown the UI would show as a
    # delay that isn't happening.
    idle_wait = 0 if (forced or not enabled) else max(0, int(60 - (time.time() - _last_activity())))
    return jsonify({"success": True, "pending": pending, "total": total,
                    "faces": cached, "done": total - pending,
                    "enabled": enabled, "running": running,
                    "forced": forced, "idle_wait": idle_wait,
                    # a probe: polling it must not download / load the recognition pack
                    "identity": bool(fs and fs["identity_available"]()),
                    # '' when healthy. Non-empty means the detector never loaded,
                    # so every image will scan clean with zero faces -- the pane
                    # must say so rather than report a cheerful "all caught up".
                    "model_error": fs["face_model_error"]() if fs else "faces module disabled",
                    "face_detector": (_pipeline.face_backend() if _pipeline
                                      else HOST.broker.selected_id("detect.faces")),
                    "face_recognition": fs["recognition_model"]() if fs else "",
                    "status": state.get("status_text", "")})

def api_face_name():
    """! @brief Bulk-name a cluster. Writes the name into every MWG region it covers -
    metadata is the source of truth, the DB is only the cache."""
    d = request.json or {}
    cid  = int(d.get("cluster_id", -1))
    name = (d.get("name") or "").strip()
    if cid < 0 or not name:
        return jsonify({"success": False, "error": tr("msg.cluster_and_name")})

    rows = _db().execute(
        "SELECT id,rel_path,cx,cy,w,h FROM face_regions WHERE cluster_id=?",
        (cid,)).fetchall()
    touched, failed = 0, 0
    for fid, rel, cx, cy, w, h in rows:
        wrote = _write_region_name(rel, cx, cy, w, h, name, True)
        if wrote is False:
            failed += 1
            continue
        touched += bool(wrote)
        _rows("face_regions", "id=?", (fid,), set={"name": name, "confirmed": 1})
    _db().commit()
    if failed:
        return jsonify({"success": False, "named": touched, "error": tr("msg.write_failed", n=failed)})
    return jsonify({"success": True, "named": touched})

def api_face_split():
    """! @brief Kick a wrong face out of its cluster (back to unclustered)."""
    d = request.json or {}
    ids = d.get("ids")
    if ids is None:
        one = int(d.get("id", -1))
        ids = [one] if one >= 0 else []
    ids = [int(i) for i in ids if int(i) >= 0]
    if not ids:
        return jsonify({"success": False, "error": tr("msg.no_face_ids")})

    db = _db()
    ph = ",".join("?" * len(ids))
    if d.get("mode") == "new":
        # Allocate a fresh cluster_id above the current max so it can't collide.
        top = db.execute(
            "SELECT COALESCE(MAX(cluster_id), -1) FROM face_regions").fetchone()[0]
        new_id = int(top) + 1
        # A carved-off group is a user decision, not the clusterer's guess, so
        # clear name/confirmed - they'll name it themselves in the new row.
        ids = _unname_in_files(ids)
        if not ids:
            return jsonify({"success": False, "error": tr("msg.write_failed", n=1)})
        ph = ",".join("?" * len(ids))
        _rows("face_regions", f"id IN ({ph})", ids,
              set={"cluster_id": new_id, "name": "", "confirmed": 0}, commit=True)
        return jsonify({"success": True, "cluster_id": new_id, "moved": len(ids)})

    # "Not this person": out of the cluster, and no longer named as that person, in the
    # index and in the file - a face that kept its confirmed name was put straight
    # back by the next recluster (confirmed names seed it). not_name / not_cluster
    # remember who it is NOT, so clustering never files it there again.
    rows = db.execute(f"SELECT id, rel_path, cx, cy, w, h, cluster_id, COALESCE(name,''), "
                      f"COALESCE(confirmed,0), COALESCE(not_name,'') FROM face_regions WHERE id IN ({ph})",
                      ids).fetchall()
    touched, failed = set(), 0
    for fid, rel, cx, cy, w, h, cid, name, conf, not_name in rows:
        if name and conf and HOST.check_path(rel, True):
            if _write_region_name(rel, cx, cy, w, h, "", False) is False:
                failed += 1
                continue
            touched.add(rel)
        _rows("face_regions", "id=?", (fid,),
              set={"cluster_id": -1, "name": "", "confirmed": 0, "user_set": 1,
                   "not_name": name or not_name, "not_cluster": cid if cid is not None and cid >= 0 else -1})
    db.commit()
    if touched:
        push_face_flags(sorted(touched))
    if failed:
        return jsonify({"success": False, "moved": len(rows) - failed, "error": tr("msg.write_failed", n=failed)})
    return jsonify({"success": True, "moved": len(rows)})

# -- per-region user decisions in the file (Xmp.cim.Data, key "people") -------
## @brief Key of this module's per-file data in Xmp.cim.Data.
DATA_KEY = "people"
## @brief file data list -> face_regions flag column.
_FLAG_LISTS = (("rejects", "not_face"), ("unknown", "unknown"))


def _same_box(a, b) -> bool:
    """! @brief Two boxes are the same detection (the tolerance a rescan's tombstone check uses)."""
    return (abs(a["cx"] - b["cx"]) < 1e-2 and abs(a["cy"] - b["cy"]) < 1e-2
            and abs(a["w"] - b["w"]) < 2e-2 and abs(a["h"] - b["h"]) < 2e-2)


def _flag_data(rel: str):
    """! @brief The file data a file should carry for its flagged face rows, or None.
    @return {"rejects": [box], "unknown": [box]} (empty lists left out); a box is
            {cx, cy, w, h} in the region's normalised coordinates."""
    out = {}
    for key, col in _FLAG_LISTS:
        rows = _db().execute(
            f"SELECT cx, cy, w, h FROM face_regions WHERE rel_path=? AND COALESCE({col},0)=1 "
            "ORDER BY cx, cy, w, h", (rel,)).fetchall()
        if rows:
            out[key] = [{k: round(float(v), 5) for k, v in zip(("cx", "cy", "w", "h"), r)} for r in rows]
    return out or None


def push_face_flags(rels) -> int:
    """! @brief Write the not-a-face / unknown decisions of these files into the files
    where a file's copy is missing or differs. @return files written."""
    n = 0
    for rel in dict.fromkeys(r for r in rels if r):
        abs_p = get_safe_path(MEDIA_DIR, rel)
        if not abs_p or not os.path.exists(abs_p):
            continue
        try:
            want = _flag_data(rel)
            if HOST.core.file_data(rel, DATA_KEY) == want:
                continue
            res = HOST.core.set_file_data(rel, DATA_KEY, want)
            if res.get("success"):
                n += 1
            else:
                access_logger.warning(f"people: writing file data of {rel} failed: {res.get('error')}")
        except Exception as e:
            access_logger.warning(f"people: file data {rel}: {e}")
    return n


def push_all_face_flags() -> int:
    """! @brief library.sync push: every file with a flagged face row."""
    rels = [r[0] for r in _db().execute(
        "SELECT DISTINCT rel_path FROM face_regions "
        "WHERE COALESCE(not_face,0)=1 OR COALESCE(unknown,0)=1").fetchall()]
    return push_face_flags(rels)


def pull_face_flags(rel_paths=None) -> int:
    """! @brief library.sync pull: set the face rows' flags from the files' data.
    @param rel_paths  files to read (None = every file). A file without people data
                      keeps its rows; one with data gets exactly the flags it lists. A
                      listed box with no cached row gets a tombstone row (no embedding),
                      so a rescan that finds the same box honours it.
    @return files whose data was applied."""
    db = _db()
    if rel_paths is None:
        rel_paths = [r[0] for r in db.execute("SELECT rel_path FROM files").fetchall()]
    n = 0
    for rel in dict.fromkeys(rel_paths):
        d = HOST.core.file_data(rel, DATA_KEY)
        if not isinstance(d, dict):
            continue
        rows = [dict(zip(("id", "cx", "cy", "w", "h"), r)) for r in db.execute(
            "SELECT id, cx, cy, w, h FROM face_regions WHERE rel_path=?", (rel,)).fetchall()]
        want = {}
        for key, col in _FLAG_LISTS:
            for b in d.get(key) or []:
                try:
                    box = {k: round(float(b[k]), 5) for k in ("cx", "cy", "w", "h")}
                except (KeyError, TypeError, ValueError):
                    continue
                hit = next((r for r in rows if _same_box(r, box)), None)
                if hit is None:
                    update_file(rel, table="face_regions", key={"cx": box["cx"], "cy": box["cy"]},
                                set={"w": box["w"], "h": box["h"], "cluster_id": -1},
                                dont_write=True, commit=False)
                    hit = dict(box, id=db.execute(
                        "SELECT id FROM face_regions WHERE rel_path=? AND cx=? AND cy=?",
                        (rel, box["cx"], box["cy"])).fetchone()[0])
                    rows.append(hit)
                want[hit["id"]] = col
        for r in rows:
            col = want.get(r["id"])
            if col:
                _rows("face_regions", "id=?", (r["id"],),
                      set={"not_face": int(col == "not_face"), "unknown": int(col == "unknown"),
                           "cluster_id": -1, "name": "", "confirmed": 0})
            else:
                _rows("face_regions", "id=? AND (COALESCE(not_face,0)=1 OR COALESCE(unknown,0)=1)",
                      (r["id"],), set={"not_face": 0, "unknown": 0})
        n += 1
    db.commit()
    return n


def on_library_sync(direction, rel_paths=None):
    """! @brief library.sync: push the face flags into the files, or pull them back."""
    if direction == "push":
        n = push_all_face_flags()
        if n:
            access_logger.info(f"people: wrote face flags into {n} file(s)")
    elif direction == "pull":
        pull_face_flags(rel_paths)


def _rels_of_face_ids(ids) -> list:
    """! @brief The files the given face rows belong to."""
    if not ids:
        return []
    ph = ",".join("?" * len(ids))
    return [r[0] for r in _db().execute(
        f"SELECT DISTINCT rel_path FROM face_regions WHERE id IN ({ph})", [int(i) for i in ids]).fetchall()]


def _rels_of_cluster(cluster_id) -> list:
    """! @brief The files a face cluster's rows belong to."""
    return [r[0] for r in _db().execute(
        "SELECT DISTINCT rel_path FROM face_regions WHERE cluster_id=?", (int(cluster_id),)).fetchall()]


def _face_rows_by_ids(ids):
    ph = ",".join("?" * len(ids))
    return _db().execute(
        f"SELECT id,rel_path,cx,cy,w,h,name FROM face_regions WHERE id IN ({ph})",
        [int(i) for i in ids]).fetchall()

def _unname_in_files(ids) -> list:
    """! @brief Take the confirmed names of these faces out of their files.
    @return the ids of the faces whose files no longer name them."""
    if not ids:
        return []
    ph = ",".join("?" * len(ids))
    done = []
    for fid, rel, cx, cy, w, h, name, conf in _db().execute(
            f"SELECT id, rel_path, cx, cy, w, h, COALESCE(name,''), COALESCE(confirmed,0) FROM face_regions "
            f"WHERE id IN ({ph})", [int(i) for i in ids]).fetchall():
        if name and conf and HOST.check_path(rel, True) and _write_region_name(rel, cx, cy, w, h, "", False) is False:
            continue
        done.append(fid)
    return done


def _strip_mwg_region(rel, cx, cy):
    """! @brief Remove the matching MWG face region from an image's metadata (source of
    truth), used when a detection is declared 'not a face'."""
    abs_p = get_safe_path(MEDIA_DIR, rel)
    if not abs_p or not os.path.exists(abs_p):
        return
    meta = read_metadata(abs_p)
    kept = [r for r in meta["regions"]
            if not (r.get("class_name") == "face"
                    and abs(r["cx"] - cx) < 1e-3 and abs(r["cy"] - cy) < 1e-3)]
    if len(kept) != len(meta["regions"]):
        update_file(abs_p, set={"regions": kept}, meta=meta)

def api_face_not_face():
    """! @brief Declare one or more detections to be NOT a face.

    Tombstones the row (not_face=1, cluster_id=-1) so it leaves every cluster, is
    excluded from reclustering, and - because a rescan re-detecting the same box
    checks these tombstones - stays dropped instead of reappearing each scan. Also
    removes the matching MWG face region from the image so the box vanishes from the
    editor too. Undo with /api/faces/unmark."""
    d = request.json or {}
    ids = d.get("ids")
    if ids is None:
        one = int(d.get("id", -1)); ids = [one] if one >= 0 else []
    ids = [int(i) for i in ids if int(i) >= 0]
    if not ids:
        return jsonify({"success": False, "error": tr("msg.no_face_ids")})
    rows = _face_rows_by_ids(ids)
    for _id, rel, cx, cy, _w, _h, _n in rows:
        _strip_mwg_region(rel, cx, cy)
    db = _db()
    ph = ",".join("?" * len(ids))
    _rows("face_regions", f"id IN ({ph})", [int(i) for i in ids], commit=True,
          set={"not_face": 1, "unknown": 0, "cluster_id": -1, "name": "", "confirmed": 0})
    push_face_flags([r[1] for r in rows])
    return jsonify({"success": True, "marked": len(ids)})

def api_face_unknown():
    """! @brief Mark faces as 'unknown': a real face that is deliberately NOT a person you
    want to identify (a photobomber, a stranger in the background).

    The face stays valid (it's still a face, unlike not_face) but is pulled out of
    its cluster and excluded from clustering and the unnamed queue, so it never gets
    merged into a named person and never nags for a name. Undo with
    /api/faces/unmark."""
    d = request.json or {}
    ids = d.get("ids")
    if ids is None:
        one = int(d.get("id", -1)); ids = [one] if one >= 0 else []
    ids = [int(i) for i in ids if int(i) >= 0]
    if not ids:
        return jsonify({"success": False, "error": tr("msg.no_face_ids")})
    marked = _unname_in_files(ids)
    if not marked:
        return jsonify({"success": False, "error": tr("msg.write_failed", n=len(ids))})
    ids = marked
    ph = ",".join("?" * len(ids))
    _rows("face_regions", f"id IN ({ph})", [int(i) for i in ids], commit=True,
          set={"unknown": 1, "not_face": 0, "cluster_id": -1, "name": "", "confirmed": 0})
    push_face_flags(_rels_of_face_ids(ids))
    return jsonify({"success": True, "marked": len(ids)})

def api_face_unknown_cluster():
    """! @brief Mark an ENTIRE person (face cluster) as 'unknown' in one shot.

    Same semantics as /api/faces/unknown, applied to every face in the cluster:
    a convention dump can leave you with 30+ shots of one stranger, and marking the
    whole person is saner than clicking each face. All faces stay valid but are
    pulled out of the cluster, excluded from clustering and the unnamed queue, and
    the name/confirmed flags are cleared. Undo per-face with /api/faces/unmark."""
    d = request.json or {}
    try:
        cluster_id = int(d.get("cluster_id", -1))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": tr("msg.cluster_required")})
    if cluster_id < 0:
        return jsonify({"success": False, "error": tr("msg.cluster_required")})
    db = _db()
    rels = _rels_of_cluster(cluster_id)
    _unname_in_files([r[0] for r in db.execute("SELECT id FROM face_regions WHERE cluster_id=?", (cluster_id,))])
    n = _rows("face_regions", "cluster_id=?", (cluster_id,), commit=True,
              set={"unknown": 1, "not_face": 0, "cluster_id": -1, "name": "", "confirmed": 0})
    push_face_flags(rels)
    return jsonify({"success": True, "marked": n})

def api_face_not_real_cluster():
    """! @brief Declare a whole cluster NOT a real person (a drawn character, a statue,
    a doll). Every face is tombstoned like not_face and its MWG region removed,
    and the cluster centroid is remembered in face_rejects so any future face
    within cluster radius of it is tombstoned at cache time - one click per
    character instead of one per scan."""
    d = request.json or {}
    try:
        cluster_id = int(d.get("cluster_id", -1))
    except (TypeError, ValueError):
        cluster_id = -1
    if cluster_id < 0:
        return jsonify({"success": False, "error": tr("msg.cluster_required")})
    db = _db()
    rows = db.execute(
        "SELECT id, rel_path, cx, cy, embedding, embed_mode FROM face_regions WHERE cluster_id=?",
        (cluster_id,)).fetchall()
    if not rows:
        return jsonify({"success": False, "error": tr("msg.no_such_cluster")})
    vecs = [np.frombuffer(r[4], np.float32) for r in rows if r[4]]
    remembered = False
    if vecs:
        d_ = max(set(len(v) for v in vecs), key=[len(v) for v in vecs].count)
        X = np.stack([v for v in vecs if len(v) == d_])
        X = X / np.maximum(np.linalg.norm(X, axis=1, keepdims=True), 1e-6)
        c = X.mean(axis=0); c = c / (np.linalg.norm(c) or 1.0)
        db.execute("INSERT INTO face_rejects(centroid, mode, n, created) VALUES (?,?,?,?)",
                   (c.astype(np.float32).tobytes(), rows[0][5] or "", len(X), time.time()))
        remembered = True
    for _id, rel, cx, cy, _e, _m in rows:
        try:
            _strip_mwg_region(rel, cx, cy)
        except Exception as e:
            access_logger.warning(f"not_real strip {rel}: {e}")
    n = _rows("face_regions", "cluster_id=?", (cluster_id,), commit=True,
              set={"not_face": 1, "unknown": 0, "cluster_id": -1, "name": "", "confirmed": 0})
    push_face_flags([r[1] for r in rows])
    return jsonify({"success": True, "marked": n, "remembered": remembered})

def api_face_unmark():
    """! @brief Clear an unknown / not_face flag, returning the face to the unclustered pool.
    A recluster then folds it back into a group."""
    d = request.json or {}
    ids = d.get("ids")
    if ids is None:
        one = int(d.get("id", -1)); ids = [one] if one >= 0 else []
    ids = [int(i) for i in ids if int(i) >= 0]
    if not ids:
        return jsonify({"success": False, "error": tr("msg.no_face_ids")})
    db = _db()
    ph = ",".join("?" * len(ids))
    _rows("face_regions", f"id IN ({ph})", [int(i) for i in ids],
          set={"unknown": 0, "not_face": 0}, commit=True)
    push_face_flags(_rels_of_face_ids(ids))
    return jsonify({"success": True, "unmarked": len(ids)})

def api_face_cluster_faces():
    """! @brief Every face of one person, a page at a time, for working through a
    big person in the People tab (the cluster listing carries only a sample).
    Query: cluster_id, offset (0), limit (200, max 500), order: 'uncertain'
    (farthest from the person's average face first: the likely mistakes),
    'newest' or 'oldest' (by photo date).
    @return {"success", "faces": [{id, rel, cx, cy, w, h, dist}], "total", "offset"}."""
    try:
        cid = int(request.args.get("cluster_id", -1))
        offset = max(0, int(request.args.get("offset", 0)))
        limit = max(1, min(500, int(request.args.get("limit", 200))))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": tr("msg.bad_paging")}), 400
    if cid < 0:
        return jsonify({"success": False, "error": tr("msg.cluster_required")}), 400
    order = request.args.get("order", "uncertain")
    rows = _db().execute(
        "SELECT r.id, r.rel_path, r.cx, r.cy, r.w, r.h, f.d_original_epoch FROM face_regions r "
        "LEFT JOIN files f ON f.rel_path=r.rel_path "
        "WHERE r.cluster_id=? AND COALESCE(r.unknown,0)=0 AND COALESCE(r.not_face,0)=0",
        (cid,)).fetchall()
    rows = [r for r in rows if HOST.check_path(r[1])]
    dists = _cluster_outlier_dists([cid])
    if order == "newest":
        rows.sort(key=lambda r: (r[6] is None, -(r[6] or 0), r[0]))
    elif order == "oldest":
        rows.sort(key=lambda r: (r[6] is None, r[6] or 0, r[0]))
    else:
        rows.sort(key=lambda r: (-dists.get(r[0], 0.0), r[0]))
    page = rows[offset:offset + limit]
    faces = [{"id": r[0], "rel": r[1], "cx": r[2], "cy": r[3], "w": r[4], "h": r[5],
              **({"dist": round(dists[r[0]], 4)} if r[0] in dists else {})} for r in page]
    return jsonify({"success": True, "faces": faces, "total": len(rows), "offset": offset})

def api_face_merge_candidates():
    """! @brief How alike every other face cluster looks to `cluster_id`: cosine
    similarity of the cluster centroids (same embedding only), for the merge picker
    to rank look-alikes. Ranking only: nothing is merged here.
    @return {"success", "similar": {cluster_id: similarity -1..1}}."""
    try:
        target = int(request.args.get("cluster_id", -1))
    except (TypeError, ValueError):
        target = -1
    if target < 0:
        return jsonify({"success": False, "error": tr("msg.cluster_required")})
    rows = _db().execute(
        "SELECT cluster_id, embed_mode, embedding FROM face_regions WHERE cluster_id>=0 "
        "AND embedding IS NOT NULL AND COALESCE(unknown,0)=0 AND COALESCE(not_face,0)=0").fetchall()
    sums = {}
    for cid, mode, blob in rows:
        v = np.frombuffer(blob, np.float32)
        if not v.size:
            continue
        n = float(np.linalg.norm(v)) or 1.0
        key = (cid, mode or "", v.size)
        if key in sums:
            sums[key] += v / n
        else:
            sums[key] = (v / n).astype(np.float32)
    cents = {}
    for (cid, mode, size), acc in sums.items():
        n = float(np.linalg.norm(acc)) or 1.0
        cents.setdefault(cid, {})[(mode, size)] = acc / n
    mine = cents.get(target) or {}
    similar = {}
    for cid, by in cents.items():
        if cid == target:
            continue
        shared = [k for k in by if k in mine]
        if shared:
            similar[cid] = round(max(float(np.dot(mine[k], by[k])) for k in shared), 3)
    return jsonify({"success": True, "similar": similar})

def api_face_merge():
    """! @brief Merge face cluster `src` into `dst` (both become one).

    Deliberately a distinct, explicit action - the UI must confirm it before
    calling, because merging two ids is easy to do by accident and (with confirmed
    names on both sides) exactly the mistake that fuses two real people. The
    endpoint itself requires `confirm: true` as a server-side backstop so a stray
    call can't merge silently.

    The destination's name wins if it has one; otherwise the source's name carries
    over. Everything in `src` is repointed to `dst`."""
    d = request.json or {}
    if not d.get("confirm"):
        return jsonify({"success": False, "error": tr("msg.merge_unconfirmed")})
    try:
        src = int(d.get("src", -1)); dst = int(d.get("dst", -1))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": tr("msg.src_dst")})
    if src < 0 or dst < 0 or src == dst:
        return jsonify({"success": False, "error": tr("msg.two_clusters")})
    db = _db()
    dname = db.execute(
        "SELECT name FROM face_regions WHERE cluster_id=? AND name<>'' LIMIT 1",
        (dst,)).fetchone()
    sname = db.execute(
        "SELECT name FROM face_regions WHERE cluster_id=? AND name<>'' LIMIT 1",
        (src,)).fetchone()
    keep_name = (dname[0] if dname else (sname[0] if sname else ""))
    moved = db.execute("SELECT COUNT(*) FROM face_regions WHERE cluster_id=?",
                       (src,)).fetchone()[0]
    _rows("face_regions", "cluster_id=?", (src,), set={"cluster_id": dst})
    if keep_name:
        # Propagate the surviving name across the merged cluster as a suggestion;
        # confirmed rows keep their own name (already equal to keep_name).
        _rows("face_regions", "cluster_id=? AND confirmed=0", (dst,), set={"name": keep_name})
    db.commit()
    return jsonify({"success": True, "cluster_id": dst, "moved": moved,
                    "name": keep_name})

def _kmeans_cos(X, k, iters=30):
    """! @brief Spherical k-means on unit rows (deterministic k-means++ start).
    @return a label per row."""
    rng = np.random.default_rng(0)
    cent = [X[int(rng.integers(len(X)))]]
    for _ in range(1, k):
        d = 1.0 - np.max(X @ np.asarray(cent).T, axis=1)
        d = np.clip(d, 0, None) ** 2
        cent.append(X[int(np.argmax(d))] if d.sum() <= 0 else X[int(rng.choice(len(X), p=d / d.sum()))])
    C = np.asarray(cent, dtype=np.float32)
    lab = np.zeros(len(X), dtype=int)
    for it in range(iters):
        new = np.argmax(X @ C.T, axis=1)
        if it and np.array_equal(new, lab):
            break
        lab = new
        for j in range(k):
            m = X[lab == j]
            if len(m):
                c = m.sum(axis=0); C[j] = c / (np.linalg.norm(c) or 1.0)
    return lab.tolist()


def _split_groups(cid: int, k: int = 0):
    """! @brief Split one face cluster into look-alike groups by its embeddings.
    @param k  number of groups; 0 = what the clusterer finds at the library's radius
              (two people merged by mistake come apart again), else spherical k-means.
    @return [[face row id, ...], ...], biggest first ([] when there is nothing to split)."""
    rows = _db().execute(
        "SELECT id, embedding FROM face_regions WHERE cluster_id=? AND embedding IS NOT NULL "
        "AND COALESCE(unknown,0)=0 AND COALESCE(not_face,0)=0", (cid,)).fetchall()
    vecs = [(r[0], np.frombuffer(r[1], np.float32)) for r in rows]
    if not vecs:
        return []
    width = max({len(v) for _i, v in vecs}, key=[len(v) for _i, v in vecs].count)
    vecs = [(i, v) for i, v in vecs if len(v) == width]
    ids = [i for i, _v in vecs]
    X = np.asarray([v for _i, v in vecs], dtype=np.float32)
    X /= np.maximum(np.linalg.norm(X, axis=1, keepdims=True), 1e-9)
    if len(ids) < 2:
        return [ids]
    labels = None
    if not k:
        fs = _faces()
        if fs:
            labels = fs["cluster"](list(X), eps=state.get("face_cluster_eps") or None)
            if len({l for l in labels if l >= 0}) < 2:
                labels = None               # one tight group: fall back to two halves
        k = 2
    if labels is None:
        labels = _kmeans_cos(X, max(2, min(int(k), len(ids))))
    groups = {}
    for i, lab in zip(range(len(ids)), labels):
        if lab >= 0:
            groups.setdefault(int(lab), []).append(i)
    # faces the clusterer left alone join the group whose centre they're nearest
    loose = [i for i, lab in enumerate(labels) if lab < 0]
    if loose and groups:
        keys = list(groups)
        C = np.asarray([X[groups[g]].sum(axis=0) for g in keys])
        C /= np.maximum(np.linalg.norm(C, axis=1, keepdims=True), 1e-9)
        for i, g in zip(loose, np.argmax(X[loose] @ C.T, axis=1)):
            groups[keys[int(g)]].append(i)
    return sorted(([ids[i] for i in g] for g in groups.values()), key=len, reverse=True)


def api_face_regroup():
    """! @brief Split a person who is really several (two people merged by mistake).
    POST {cluster_id, k?: 0 = find the groups, n = that many} -> a preview:
      {groups: [{ids: [face id], count, names: {name: n}, faces: [sample]}]}
    POST {cluster_id, groups: [[face id]], keep: i, names?: {i: name}} applies it: group
    `keep` stays the person; every other group becomes a person of its own, unnamed
    (its faces lose the person's name, in the files too) or named from `names`."""
    d = request.json or {}
    try:
        cid = int(d.get("cluster_id", -1))
    except (TypeError, ValueError):
        cid = -1
    if cid < 0:
        return jsonify({"success": False, "error": tr("msg.cluster_required")})
    db = _db()
    if "groups" not in d:
        try:
            k = max(0, min(12, int(d.get("k") or 0)))
        except (TypeError, ValueError):
            k = 0
        out = []
        for ids in _split_groups(cid, k):
            ph = ",".join("?" * len(ids))
            rows = db.execute(f"SELECT id, rel_path, cx, cy, w, h, name, confirmed FROM face_regions "
                              f"WHERE id IN ({ph})", ids).fetchall() if ids else []
            names = {}
            for r in rows:
                if r[7] and r[6]:
                    names[r[6]] = names.get(r[6], 0) + 1
            step = max(1, len(rows) // 12)
            out.append({"ids": ids, "count": len(ids), "names": names,
                        "faces": [{"id": r[0], "rel": r[1], "cx": r[2], "cy": r[3], "w": r[4], "h": r[5]}
                                  for r in rows[::step][:12]]})
        return jsonify({"success": True, "cluster_id": cid, "groups": out})
    groups = d.get("groups")
    if not isinstance(groups, list) or len(groups) < 2:
        return jsonify({"success": False, "error": tr("msg.regroup_two_groups")})
    try:
        groups = [[int(i) for i in g] for g in groups]
        keep = int(d.get("keep", 0))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": tr("msg.regroup_two_groups")})
    names = {int(k): str(v).strip() for k, v in (d.get("names") or {}).items() if str(v).strip()}
    member = {r[0] for r in db.execute("SELECT id FROM face_regions WHERE cluster_id=?", (cid,))}
    top = db.execute("SELECT COALESCE(MAX(cluster_id), -1) FROM face_regions").fetchone()[0]
    made, files = [], 0
    for gi, ids in enumerate(groups):
        ids = [i for i in ids if i in member]       # only this person's faces
        if not ids:
            continue
        name = names.get(gi)
        ph = ",".join("?" * len(ids))
        if gi == keep:
            for r in db.execute(f"SELECT id, rel_path, cx, cy, w, h FROM face_regions WHERE id IN ({ph})",
                                ids).fetchall() if name else []:
                wrote = _write_region_name(*r[1:6], name, True)
                files += bool(wrote)
                if wrote is not False:
                    _rows("face_regions", "id=?", (r[0],), set={"name": name, "confirmed": 1})
            continue
        top += 1
        rows = db.execute(f"SELECT id, rel_path, cx, cy, w, h, name, confirmed FROM face_regions "
                          f"WHERE id IN ({ph})", ids).fetchall()
        # the files hold the names: a face that leaves the person loses (or changes) it there
        for r in rows:
            if (r[7] and r[6]) or name:
                files += bool(_write_region_name(r[1], r[2], r[3], r[4], r[5], name or "", bool(name)))
        _rows("face_regions", f"id IN ({ph})", ids,
              set={"cluster_id": top, "name": name or "", "confirmed": 1 if name else 0})
        made.append({"cluster_id": top, "count": len(ids), "name": name or ""})
    db.commit()
    return jsonify({"success": True, "cluster_id": cid, "made": made, "files_written": files})


def api_body_split():
    """! @brief Kick a wrong body out of its cluster (back to unclustered), or carve a
    selection into a new cluster. Same contract as /api/faces/split."""
    d = request.json or {}
    ids = d.get("ids")
    if ids is None:
        one = int(d.get("id", -1))
        ids = [one] if one >= 0 else []
    ids = [int(i) for i in ids if int(i) >= 0]
    if not ids:
        return jsonify({"success": False, "error": tr("msg.no_body_ids")})

    db = _db()
    ph = ",".join("?" * len(ids))
    if d.get("mode") == "new":
        top = db.execute(
            "SELECT COALESCE(MAX(cluster_id), -1) FROM body_regions").fetchone()[0]
        new_id = int(top) + 1
        _rows("body_regions", f"id IN ({ph})", ids,
              set={"cluster_id": new_id, "name": "", "confirmed": 0}, commit=True)
        return jsonify({"success": True, "cluster_id": new_id, "moved": len(ids)})

    _rows("body_regions", f"id IN ({ph})", ids, set={"cluster_id": -1}, commit=True)
    return jsonify({"success": True, "moved": len(ids)})

# -- one face: reassign / unassign; per-user favourite people; hidden people ---
## @brief Non-admin users' favourite people (admins' live in the .person file).
FAV_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS person_favorites (
    username   TEXT NOT NULL,
    person_id  TEXT NOT NULL,      -- the person record's uuid
    PRIMARY KEY (username, person_id)
);
"""


def _viewer() -> str:
    """! @brief The current username as stored in favourites ('anonymous' with auth off)."""
    return HOST.current_user() or "anonymous"


def _person_meta():
    """! @brief Every person record and the face clusters that point at them.
    @return ({uuid: descriptor}, {cluster_id: uuid}); the persons cache first, then
            each record's own cluster list for clusters the cache lacks.
    """
    descs = {d["uuid"]: d for d in personlib.list_all(MEDIA_DIR)}
    by_cluster = {}
    for cid, uid in _db().execute("SELECT cluster_id, uuid FROM persons").fetchall():
        if uid in descs:
            by_cluster[int(cid)] = uid
    for uid, d in descs.items():
        for cid in d["clusters"].get("face", []):
            by_cluster.setdefault(int(cid), uid)
    return descs, by_cluster


def _user_favs(descs) -> set:
    """! @brief uuids of the people the current viewer marked favourite (record list + DB rows)."""
    user = _viewer()
    out = {u for u, d in descs.items() if user in d.get("favorites", [])}
    out |= {r[0] for r in _db().execute(
        "SELECT person_id FROM person_favorites WHERE username=?", (user,)).fetchall()}
    return out


def _person_uuid_from(d, create=True):
    """! @brief A request's person: `uuid` / `person_id` (a record uuid) or `cluster_id`
    (a face cluster, whose record is created on first use). @return uuid or None."""
    pid = d.get("uuid") or d.get("person_id")
    if pid not in (None, "") and not str(pid).lstrip("-").isdigit():
        return str(pid) if personlib.read(MEDIA_DIR, str(pid)) is not None else None
    try:
        cid = int(d.get("cluster_id", pid))
    except (TypeError, ValueError):
        return None
    return person_for_cluster(cid, create=create) if cid >= 0 else None


def set_favorite(person_uuid: str, on: bool) -> None:
    """! @brief Favourite / unfavourite a person for the current viewer: an admin's choice
    goes into the .person record, anyone else's into person_favorites. Turning it off
    clears both, so a role change never strands a favourite."""
    user = _viewer()
    db = _db()
    if on and HOST.is_admin():
        personlib.set_favorite(MEDIA_DIR, person_uuid, user, True)
    elif on:
        db.execute("INSERT OR IGNORE INTO person_favorites(username, person_id) VALUES (?,?)",
                   (user, person_uuid))
    else:
        personlib.set_favorite(MEDIA_DIR, person_uuid, user, False)
        db.execute("DELETE FROM person_favorites WHERE username=? AND person_id=?",
                   (user, person_uuid))
    db.commit()


def api_person_favorite():
    """! @brief POST {uuid | person_id | cluster_id, on}: star / unstar a person for this user."""
    d = request.json or {}
    uid = _person_uuid_from(d)
    if not uid:
        return jsonify({"success": False, "error": tr("msg.no_such_person")})
    on = bool(d.get("on", True))
    set_favorite(uid, on)
    return jsonify({"success": True, "uuid": uid, "favorite": on})


def api_person_hide():
    """! @brief POST {uuid | person_id | cluster_id, hidden}: hide a person from people lists
    and pickers (stored in the .person record; their photos stay searchable)."""
    d = request.json or {}
    uid = _person_uuid_from(d)
    if not uid:
        return jsonify({"success": False, "error": tr("msg.no_such_person")})
    hidden = bool(d.get("hidden", True))
    personlib.set_hidden(MEDIA_DIR, uid, hidden)
    return jsonify({"success": True, "uuid": uid, "hidden": hidden})


def person_fav_clause():
    """! @brief `person:fav`: files showing any of the viewer's favourite people.
    @return (sql, params); a never-true clause when the viewer has none."""
    descs, by_cluster = _person_meta()
    favs = _user_favs(descs)
    cids = sorted(c for c, u in by_cluster.items() if u in favs)
    if not cids:
        return "0", []
    return (f"rel_path IN (SELECT rel_path FROM face_regions WHERE cluster_id IN "
            f"({','.join('?' * len(cids))}))", cids)


def _annotate(items, cluster_key="cluster_id", uuid_key=None):
    """! @brief Add uuid / favorite / hidden to people-list entries (in place).
    @param cluster_key  the entry key holding its face cluster id.
    @param uuid_key     the entry key holding a record uuid, when it has one.
    """
    descs, by_cluster = _person_meta()
    favs = _user_favs(descs)
    for it in items:
        uid = (it.get(uuid_key) if uuid_key else None) or by_cluster.get(it.get(cluster_key))
        it["uuid"] = uid
        it["favorite"] = bool(uid and uid in favs)
        it["hidden"] = bool(uid and descs.get(uid, {}).get("hidden"))
    return items


def _show_hidden() -> bool:
    return request.args.get("show_hidden", "") in ("1", "true")


def _people_filter_sort(items, name_key="name"):
    """! @brief Drop hidden people unless ?show_hidden=1, then put favourites first
    (stable, so each list keeps its own order otherwise). @return (items, hidden count)."""
    keep = items if _show_hidden() else [i for i in items if not i.get("hidden")]
    keep.sort(key=lambda i: not i.get("favorite"))
    return keep, sum(1 for i in items if i.get("hidden"))


def _face_row(rel, face_id=None, region=None):
    """! @brief The face_regions row for one face: by id, else by the box in `rel`
    (a box with no cached row, e.g. one drawn by hand, gets a row first).
    @return (id, rel_path, cx, cy, w, h, cluster_id) or None."""
    db = _db()
    cols = "id, rel_path, cx, cy, w, h, cluster_id"
    if face_id not in (None, ""):
        row = db.execute(f"SELECT {cols} FROM face_regions WHERE id=?", (int(face_id),)).fetchone()
        return row if row and (not rel or row[1] == rel) else None
    if not rel or not isinstance(region, dict):
        return None
    try:
        cx, cy = float(region["cx"]), float(region["cy"])
        w, h = float(region.get("w") or 0), float(region.get("h") or 0)
    except (KeyError, TypeError, ValueError):
        return None
    q = (f"SELECT {cols} FROM face_regions WHERE rel_path=? AND abs(cx-?)<1e-3 AND abs(cy-?)<1e-3 "
         "ORDER BY abs(cx-?)+abs(cy-?) LIMIT 1")
    row = db.execute(q, (rel, cx, cy, cx, cy)).fetchone()
    if row or w <= 0 or h <= 0:
        return row
    update_file(rel, table="face_regions", key={"cx": round(cx, 5), "cy": round(cy, 5)},
                set={"w": round(w, 5), "h": round(h, 5), "cluster_id": -1}, dont_write=True)
    return db.execute(q, (rel, cx, cy, cx, cy)).fetchone()


def _write_region_name(rel, cx, cy, w, h, name, confirm):
    """! @brief Put a person's name on the face region at (cx, cy) in the file's metadata
    (the source of truth), adding the face region when the file lacks it; while the boxes
    module is off no region is added (the name stays in the face cache and the records).
    @return True when the file was written, False when that failed, None when there was
            nothing to write to."""
    abs_p = get_safe_path(MEDIA_DIR, rel)
    if not abs_p or not os.path.exists(abs_p):
        return None
    meta = read_metadata(abs_p)
    regions = meta.get("regions") or []
    near = [r for r in regions if abs(float(r.get("cx", -9)) - cx) < 1e-3
            and abs(float(r.get("cy", -9)) - cy) < 1e-3]
    faces = [r for r in near if "face" in (str(r.get("class_name", "")).lower(),
                                           str(r.get("region_type", "")).lower())]
    hit = (faces or near or [None])[0]
    if hit is None:
        if HOST.get_service("boxes") is None:
            return None
        hit = {"class_name": "face", "region_type": "face", "cx": cx, "cy": cy, "w": w, "h": h,
               "confirmed": True, "region_tags": [], "region_description": ""}
        regions.append(hit)
    hit["region_name"] = name
    if confirm:
        hit["confirmed"] = True
    return bool(update_file(abs_p, set={"regions": regions}, meta=meta).get("success"))


def _new_cluster_id(descs) -> int:
    """! @brief A face cluster id nothing uses yet (rows, the persons cache, any record)."""
    db = _db()
    top = max(db.execute("SELECT COALESCE(MAX(cluster_id),-1) FROM face_regions").fetchone()[0],
              db.execute("SELECT COALESCE(MAX(cluster_id),-1) FROM persons").fetchone()[0],
              max((c for d in descs.values() for c in d["clusters"].get("face", [])), default=-1))
    return int(top) + 1


def _link_cluster(desc, cid):
    """! @brief Point a person record (and the persons cache) at one more face cluster."""
    if cid not in desc["clusters"]["face"]:
        desc["clusters"]["face"].append(cid)
        personlib.write(MEDIA_DIR, desc)
    db = _db()
    db.execute("INSERT OR REPLACE INTO persons(cluster_id, uuid) VALUES (?,?)", (cid, desc["uuid"]))
    db.commit()


def _assign_target(d):
    """! @brief Where a face goes: {person_id|uuid} a record, {cluster_id} a cluster, or
    {name} the person of that name (a new person when nobody has it).
    @return (cluster_id, name, uuid) - cluster_id freshly allocated when the person
            has none yet - or (None, error, None)."""
    descs, by_cluster = _person_meta()
    db = _db()
    pid = d.get("person_id", d.get("uuid"))
    cid = d.get("cluster_id")
    name = (d.get("name") or "").strip()
    if pid not in (None, "") and str(pid).lstrip("-").isdigit():
        cid, pid = int(pid), None
    if not pid and cid in (None, "") and name:
        low = name.lower()
        pid = next((u for u, x in descs.items() if (x.get("name") or "").strip().lower() == low), None)
        if not pid:
            row = db.execute("SELECT cluster_id FROM face_regions WHERE cluster_id>=0 AND "
                             "lower(name)=? ORDER BY confirmed DESC LIMIT 1", (low,)).fetchone()
            if row:
                cid = row[0]
    if pid:
        desc = descs.get(str(pid))
        if desc is None:
            return None, tr("msg.no_such_person"), None
        cids = desc["clusters"].get("face") or sorted(c for c, u in by_cluster.items() if u == desc["uuid"])
        target = cids[0] if cids else _new_cluster_id(descs)
        _link_cluster(desc, target)
        return target, (desc.get("name") or "").strip(), desc["uuid"]
    if cid not in (None, ""):
        try:
            cid = int(cid)
        except (TypeError, ValueError):
            return None, tr("msg.bad_cluster"), None
        if cid < 0:
            return None, tr("msg.bad_cluster"), None
        uid = by_cluster.get(cid)
        nm = (descs[uid].get("name") or "").strip() if uid else ""
        if not nm:
            row = db.execute("SELECT name FROM face_regions WHERE cluster_id=? AND name<>'' "
                             "ORDER BY confirmed DESC LIMIT 1", (cid,)).fetchone()
            nm = row[0] if row else ""
        return cid, nm, uid
    if not name:
        return None, "person_id, cluster_id or name required", None
    desc = personlib.create(MEDIA_DIR, name)       # nobody has this name: a new person
    target = _new_cluster_id(descs)
    _link_cluster(desc, target)
    return target, name, desc["uuid"]


def _face_request():
    """! @brief The face a POST names: {filename, face_id} or {filename, region: {cx, cy, w, h}}.
    @return (row, None) or (None, error response)."""
    d = request.json or {}
    rel = (d.get("filename") or "").strip()
    if rel and not HOST.check_path(rel, True):
        return None, (jsonify({"success": False, "error": tr("msg.forbidden")}), 403)
    row = _face_row(rel, d.get("face_id", d.get("id")), d.get("region"))
    if row is None:
        return None, jsonify({"success": False, "error": tr("msg.face_not_found")})
    if not HOST.check_path(row[1], True):
        return None, (jsonify({"success": False, "error": tr("msg.forbidden")}), 403)
    return row, None


def api_face_assign():
    """! @brief Move ONE face to a person: the region's name in the file, its cached row
    (cluster, name, confirmed) and so its cluster membership - it leaves its old cluster.
    POST {filename, face_id | region, person_id | cluster_id | name}."""
    row, err = _face_request()
    if err is not None:
        return err
    fid, rel, cx, cy, w, h, old = row
    target, name, uid = _assign_target(request.json or {})
    if target is None:
        return jsonify({"success": False, "error": name})
    if _write_region_name(rel, cx, cy, w, h, name, bool(name)) is False:
        return jsonify({"success": False, "error": tr("msg.write_failed", n=1)})
    _rows("face_regions", "id=?", (fid,), commit=True,
          set={"cluster_id": target, "name": name, "confirmed": 1 if name else 0,
               "unknown": 0, "not_face": 0, "user_set": 1, "not_name": "", "not_cluster": -1})
    push_face_flags([rel])
    _embed_hand_face_later(fid)                 # a box drawn by hand has no vector yet
    return jsonify({"success": True, "face_id": fid, "cluster_id": target, "old_cluster_id": old,
                    "name": name, "uuid": uid})


def api_face_unassign():
    """! @brief "Remove from person": the face loses its name and cluster and becomes an
    unknown face (kept out of clustering, so it does not drift back).
    POST {filename, face_id | region}."""
    row, err = _face_request()
    if err is not None:
        return err
    fid, rel, cx, cy, w, h, old = row
    if _write_region_name(rel, cx, cy, w, h, "", False) is False:
        return jsonify({"success": False, "error": tr("msg.write_failed", n=1)})
    _rows("face_regions", "id=?", (fid,), commit=True,
          set={"cluster_id": -1, "name": "", "confirmed": 0, "unknown": 1, "not_face": 0})
    push_face_flags([rel])
    return jsonify({"success": True, "face_id": fid, "old_cluster_id": old})


def api_faces_in_file():
    """! @brief The faces of one picture with their person: GET ?filename=.
    @return {faces: [{id, cx, cy, w, h, cluster_id, name, unknown, uuid, favorite, hidden}]}."""
    rel = request.args.get("filename", "")
    if not rel or not HOST.check_path(rel, False):
        return jsonify({"success": False, "error": tr("msg.filename_required")})
    faces = [{"id": r[0], "cx": r[1], "cy": r[2], "w": r[3], "h": r[4],
              "cluster_id": r[5], "name": r[6] or "", "unknown": bool(r[7])}
             for r in _db().execute(
                 "SELECT id, cx, cy, w, h, cluster_id, name, COALESCE(unknown,0) FROM face_regions "
                 "WHERE rel_path=? AND COALESCE(not_face,0)=0 ORDER BY cx", (rel,)).fetchall()]
    return jsonify({"success": True, "faces": _annotate(faces)})