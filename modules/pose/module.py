"""! @file
@brief Pose module (YOLO body pose + RTMPose wholebody).
======================================================================
The pose feature, extracted from manager.py into a pluggable module.
It owns the pose ENDPOINTS, the skeleton overlay provider, the controls-
panel button, and the gallery bulk-select button. Disable the module and
all of that disappears; the app still runs.

Scope: YOLO (COCO-17 body) pose and RTMPose wholebody (133 keypoints).
The COCO topology constants, the RTMPose loader and T-pose aggregation live
in skeleton.py next door (was the core pose.py). Core's person T-pose
estimation reaches aggregation through the "pose.tpose" service, so it
degrades with a message when this module is off.

Estimation goes through the broker's 'pose' capability: YOLO (17-pt body),
Mayaku and the RTMPose whole-body provider registered here all answer the
same contract, and the Models tab picks which one runs. The result is
folded into the sidecar pose dict the rest of the app already stores and draws.

Image decode + metadata read/write still live in manager.py; the module
reaches them the same way pose.py and book_routes always have (import
manager inside the request handlers). That keeps this a feature-move, not
a rewrite of the image/metadata layer.
"""

import os
import time

from flask import request, jsonify

from modules.model_broker import NoProviderError
from . import skeleton as _pose_core   # COCO topology + wholebody/tpose

MANIFEST = {
    "id":          "pose",
    "name":        "Pose (skeleton)",
    "version":     "1.2.2",
    "description": "Body and whole-body pose estimation, drawn on the canvas and runnable in bulk.",
    "core":        False,          # ultralight ships without it
    "requires":    [],             # soft-needs a 'pose' provider; degrades if none
    "after":       ["boxes"],
    "pip":         [],  # hosts the pose sweep; its own RTMPose provider needs rtmlib, other providers ship their deps
    "pip_optional": ["rtmlib"],
    "assets":      [],             # its buttons are declared (host.add_button / add_panel)
}


def _estimate(host, img_bgr, detect=None):
    """! @brief Run the selected pose provider and shape its output for storage.

    Returns the sidecar pose dict {model, kind, names, edges, people}. The
    topology follows the keypoint count the provider returned (17 COCO body,
    33 BlazePose, 133 whole-body, 543 holistic - see skeleton.TOPOLOGIES), so
    the picker's type choice needs no extra plumbing.
    On no provider / failure returns an empty-people dict with a `note`.
    """
    base = {"model": "pose", "kind": "body",
            "names": _pose_core.COCO_KP_NAMES, "edges": _pose_core.COCO_SKELETON,
            "people": []}
    try:
        detect = detect or host.request_model("pose")
    except NoProviderError as e:
        base["note"] = f"No pose model available: {e.reason}"
        return base
    try:
        people = detect(img_bgr)          # canonical: [{keypoints:[{x,y,v}], conf}]
        base["people"] = [{"keypoints": p.get("keypoints", []),
                           **({"conf": round(float(p["conf"]), 4)} if p.get("conf") is not None else {})}
                          for p in people]
        base["provider"] = host.broker.selected_id("pose") or ""
        if base["people"]:
            kind, names, edges = _pose_core.topology(max(len(p["keypoints"]) for p in base["people"]))
            base.update(kind=kind, names=names, edges=edges)
    except Exception as e:
        host.logger.error(f"pose estimate: {e}")
        base["note"] = f"Pose failed: {e}"
    return base


def _found(pose_data):
    """! @brief `pose_data` of a run that worked, people in the picture or not.
    @throws RuntimeError when there was no model or it failed: the file is then neither
            written nor marked as done."""
    if pose_data.get("note") and not pose_data.get("people"):
        raise RuntimeError(pose_data["note"])
    return pose_data


def register(host):

    # Pose owns its auth feature (was hard-coded in core features.py). read =
    # see the pose controls; write = run/store/remove a skeleton. Viewer gets
    # read so they can view stored skeletons but not run or clear them.
    host.register_feature("ai.pose", "Pose (read=view, write=run/remove)",
                          section="ai_tooling", section_label="AI Tooling",
                          default="write", role_defaults={"viewer": "read"})

    ## @brief RTMPose whole-body (133 pts) as its own pose provider. Size maps onto
    # rtmlib's mode; the picker's type select shows the single whole-body type.
    # Learner tokens for a stored pose dict: [{kind, norm, raw, bones}] per person.
    # Shim only: the conversion lives with whoever made the skeleton. A provider
    # registers "pose.tokens.<provider id>" (fn(keypoints) -> that dict or None)
    # and this routes to it by the dict's "provider"; COCO-17/133 output needs
    # nothing and gets skeleton.tokens. Nothing here knows any other topology.
    def _tokens(pose):
        fn = host.get_service(f"pose.tokens.{(pose or {}).get('provider', '')}") or _pose_core.tokens
        out = []
        for p in (pose or {}).get("people") or []:
            t = fn(p.get("keypoints") or [])
            if t:
                out.append(t)
        return out
    host.provide_service("pose.tokens", _tokens)
    # a COCO-17 / 133 skeleton's learner tokens, for providers that convert to COCO first
    host.provide_service("pose.coco_tokens", _pose_core.tokens)

    # T-pose aggregation for core's person estimator (fn(skeletons) -> dict|None).
    host.provide_service("pose.tpose", lambda skeletons: _pose_core.aggregate_tpose(
        skeletons, _pose_core.COCO_KP_NAMES, _pose_core.COCO_SKELETON))

    ## @brief RTMPose family with the official checkpoint sizes: 17-pt body (t/s/m/l/x)
    # and RTMW whole-body 133 pts (m/l/x) as separate providers because the
    # size ladders differ. Person boxes come from the app's Person detection
    # pick (Models tab: YOLO on torch), the same detector the people module
    # uses; rtmlib's bundled YOLOX ONNX is only used when there is none.
    def _persons():
        try:
            det = host.request_model("detect.persons")
        except NoProviderError:
            return None
        return lambda img: det(img, conf=0.25)

    for pid, label, kind, sizes, types, note in (
        ("rtmpose", "RTMPose", "body", ["t", "s", "m", "l", "x"],
         [{"value": "body", "label": "Body | 17 pts"}],
         "OpenMMLab SimCC top-down body pose; strong accuracy per FLOP, official t..x sizes."),
        ("rtmw", "RTMW (whole-body)", "wholebody", ["m", "l", "x"],
         [{"value": "wholebody", "label": "Whole-body | 133 (hands+face)"}],
         "RTMPose whole-body: adds feet, hands and face keypoints. Official m/l/x."),
    ):
        host.provide_model(
            "pose", pid, label=label, family="RTMPose", sizes=sizes, types=types,
            note=note, speed="balanced",
            loader=(lambda k=kind: (lambda sz: (lambda img, *a, **kw: _pose_core.rtm_people(img, k, sz, _persons())))(
                host.model_variant("pose")["size"] or ("l" if k == "wholebody" else "m"))),
            transform=None, available=_pose_core.has_wholebody,
            reason="pip install rtmlib onnxruntime", cost_mb=1000)

    ## @brief Contribute the "pose" pipeline stage. The pipeline calls this with an
    # image (whole image or a cropped region) and expects a pose dict; when this
    # module is disabled the stage isn't registered and the pipeline no-ops it.
    def _pipeline_pose(img_bgr):
        return _estimate(host, img_bgr)
    host.register_pipeline_stage("pose", _pipeline_pose, label="Pose (skeleton)")

    core = host.core        # image decode + metadata IO handed over by the app

    # The file's stored skeletons over the picture in every front end; the viewers'
    # Skeleton layer toggle shows or hides them.
    def _overlay(rel, context):
        fp = host.safe_path(host.media_dir, rel) if rel else None
        if not fp or not os.path.exists(fp):
            return []
        return _pose_core.overlay_items(core.read_metadata(fp).get("pose"))
    host.register_overlay("pose", _overlay, feature="ai.pose", layer=10, label="Skeleton")

    def tr(key, **params):
        """! @brief This module's text `key` ("pose.<key>" in locales/) in the request's
        language."""
        return core.t("pose." + key, None, **params)

    # Pose itself lives in the sidecar (update_file set pose); this marker is
    # what lets the background sweep find images not yet posed by a model
    # without opening every XMP.
    host.add_table("CREATE TABLE IF NOT EXISTS pose_runs("
                   "rel_path TEXT PRIMARY KEY, model TEXT, people INTEGER, updated REAL)", kind="cache")  # progress marker; the pose itself is in the sidecar

    def _store(fp, pose_data):
        """! @brief Write a pose run: the image-level skeletons, and each one on the
        body region it belongs to (region pose, cim:Pose in the sidecar)."""
        if not pose_data.get("people"):
            # nothing found: the stored skeletons stay, as they always have
            core.update_file(fp, set={"pose": pose_data})
            return
        meta = core.read_metadata(fp)
        regions, _ = _pose_core.link_regions(meta.get("regions") or [], pose_data)
        new = {"pose": pose_data}
        if any(a.get("pose") != b.get("pose") for a, b in zip(meta.get("regions") or [], regions)):
            new["regions"] = regions
        core.update_file(fp, set=new, meta=meta)

    host.on("file.deleted", lambda rel_path: host.update_file(rel_path, table="pose_runs", remove=True, dont_write=True))

    def _mark(rel, pose_data, model=None):
        model = model or host.broker.selected_id("pose") or ""
        host.update_file(rel, table="pose_runs", dont_write=True,
                         set={"model": model, "people": len((pose_data or {}).get("people") or []),
                              "updated": time.time()})

    ## @brief Pose for an image another scan already decoded (the person pipeline's Body
    # pose step): estimate with the picked provider, store it linked to the body regions,
    # and mark the file so the background sweep below does not estimate it again.
    def _run_image(rel, fp, img_bgr):
        pose_data = _found(_estimate(host, img_bgr))
        _store(fp, pose_data)
        _mark(rel, pose_data)
        return len(pose_data.get("people") or [])
    host.provide_service("pose.run_image", _run_image)

    ## @brief Background sweep (Models -> Pose -> "Run in background").
    def _bg_pending(db, n, after=""):
        model = host.broker.selected_id("pose", "bg") or ""
        return [r["rel_path"] for r in db.execute(
            "SELECT f.rel_path FROM files f LEFT JOIN pose_runs p ON p.rel_path=f.rel_path AND p.model=? "
            "WHERE f.media_kind='image' AND (f.comic_folder IS NULL OR f.comic_folder='') "
            "AND p.rel_path IS NULL AND f.rel_path > ? ORDER BY f.rel_path LIMIT ?",
            (model, after, n)).fetchall()]

    def _bg_run(rel, fp, handle):
        img = core.read_image(fp)
        if img is None:
            raise RuntimeError("decode failed")
        pose_data = _found(_estimate(host, core.to_bgr(img), detect=handle))
        _store(fp, pose_data)
        _mark(rel, pose_data, host.broker.selected_id("pose", "bg"))
    def _bg_progress(db):
        model = host.broker.selected_id("pose", "bg") or ""
        total = db.execute("SELECT COUNT(*) FROM files WHERE media_kind='image' "
                           "AND (comic_folder IS NULL OR comic_folder='')").fetchone()[0]
        done = db.execute(
            "SELECT COUNT(DISTINCT f.rel_path) FROM files f JOIN pose_runs p ON p.rel_path=f.rel_path AND p.model=? "
            "WHERE f.media_kind='image' AND (f.comic_folder IS NULL OR f.comic_folder='')", (model,)).fetchone()[0]
        return {"done": done, "total": total}
    host.add_background_sweep("pose", _bg_pending, _bg_run, progress=_bg_progress)

    # -- POST /api/pose ---------------------------------------------------
    def api_pose():
        fn = (request.json or {}).get("filename", "")
        fp = host.safe_path(host.media_dir, fn)
        if not fp or not os.path.exists(fp):
            return jsonify({"success": False, "error": core.t("errors.file_not_found", None)})
        img = core.read_image(fp)
        if img is None:
            return jsonify({"success": False, "error": core.t("errors.decode_failed", None)})
        host.set_status("Estimating pose...")
        try:
            pose_data = _found(_estimate(host, core.to_bgr(img)))
        except RuntimeError as e:
            return jsonify({"success": False, "error": str(e)})
        finally:
            host.set_status("Ready.")
        _store(fp, pose_data)
        _mark(fn, pose_data)
        if not pose_data.get("people"):
            return jsonify({"success": True, "pose": pose_data, "note": tr("msg.no_people")})
        return jsonify({"success": True, "pose": pose_data, "show_layer": "pose",
                        "message": core.t("pose.ui.detected", None, n=len(pose_data["people"]))})

    # -- POST /api/bulk_pose ----------------------------------------------
    def bulk_pose():
        filenames = (request.json or {}).get("filenames", [])
        done, posed, errors = 0, 0, []
        total = len(filenames)
        try:
            detect = host.request_model("pose")
        except NoProviderError as e:
            return jsonify({"success": False, "error": tr("msg.no_model", reason=e.reason)})
        for fn in filenames:
            fp = host.safe_path(host.media_dir, fn)
            if not fp or not os.path.exists(fp):
                errors.append(fn); continue
            try:
                img = core.read_image(fp)
                if img is None:
                    errors.append(fn); continue
                pose_data = _found(_estimate(host, core.to_bgr(img), detect=detect))
                _store(fp, pose_data)
                _mark(fn, pose_data)
                if pose_data.get("people"):
                    posed += 1
                done += 1
                host.set_status(f"Pose: {done}/{total} ({posed} with people)...")
            except Exception as e:
                errors.append(fn)
                host.logger.error(f"bulk_pose {fn}: {e}")
        host.set_status("Ready.")
        return jsonify({"success": True, "done": done, "posed": posed, "errors": errors,
                        "message": core.t("pose.ui.bulk_done", None, posed=posed, done=done,
                                          errors=core.t("pose.ui.bulk_errors", None, n=len(errors))
                                          if errors else "")})

    # -- POST /api/pose_remove --------------------------------------------
    def api_pose_remove():
        d = request.json or {}
        fn = d.get("filename", "")
        fp = host.safe_path(host.media_dir, fn)
        if not fp or not os.path.exists(fp):
            return jsonify({"success": False, "error": core.t("errors.file_not_found", None)})
        meta = core.read_metadata(fp)
        ri = d.get("region_index", None)
        if ri is None:
            regions = []
            for r in meta["regions"]:
                r = dict(r); r.pop("pose", None); regions.append(r)
            res = core.update_file(fp, set={"regions": regions}, remove={"pose": True}, meta=meta)
            if not res.get("success"):
                return jsonify({"success": False, "error": res.get("error") or core.t("errors.save_failed", None)})
            return jsonify({"success": True, "cleared": "image", "message": core.t("pose.ui.removed", None)})
        try:
            ri = int(ri)
        except Exception:
            return jsonify({"success": False, "error": "Bad region_index."})
        regions = [dict(r) for r in meta["regions"]]
        if ri < 0 or ri >= len(regions):
            return jsonify({"success": False, "error": "region_index out of range."})
        gone = regions[ri].pop("pose", None)
        new_pose = _pose_core.drop_person(meta.get("pose"), (gone or {}).get("keypoints") or []) \
            if gone else (meta.get("pose") or {"clear": True})
        res = core.update_file(fp, set={"regions": regions, "pose": new_pose}, meta=meta)
        if not res.get("success"):
            return jsonify({"success": False, "error": res.get("error") or core.t("errors.save_failed", None)})
        return jsonify({"success": True, "cleared": ri,
                        "remaining_people": len(new_pose.get("people") or [])})

    # All three run/store/remove skeletons, so they require WRITE on ai.pose.
    # (ai.pose_remove no longer exists as a separate key - it collapsed into
    # ai.pose's write level.)
    host.add_route("/api/pose", api_pose, methods=["POST"], feature="ai.pose", level="write")
    host.add_route("/api/bulk_pose", bulk_pose, methods=["POST"], feature="ai.pose", level="write")
    host.add_route("/api/pose_remove", api_pose_remove, methods=["POST"], feature="ai.pose",
                   level="write", action="pose_remove", fields=("filename",))

    # -- the buttons, declared for every front end ------------------------------
    T = lambda k: core.t("pose.ui." + k, None)
    # an action (the actions module's picker and favorites; its handlers read the request's
    # filename / filenames, which the actions route carries)
    host.register_action("pose", T("pose"), group="pose", run=lambda body: api_pose(),
                         bulk=lambda body: bulk_pose(), feature="ai.pose", on_done="refile",
                         bulk_on_done="reload", busy=T("posing"), title=T("bulk_tip"), favorite=True)

    # a quick tool on the open file: in the editor's Edit tab
    host.add_button("edit_tools", "pose_remove", "\U0001F5D1 " + T("remove"), url="/api/pose_remove", needs="file",
                    feature="ai.pose", variant="danger", when="pose", confirm=T("remove_confirm"),
                    title=T("remove_tip"), on_done="refile")

    host.logger.info("pose module: registered /api/pose, /api/bulk_pose, "
                     "/api/pose_remove")