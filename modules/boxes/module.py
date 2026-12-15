"""! @file
@brief Boxes module: what a file's regions (boxes) are and how they are kept, the way
the tagging module keeps tags. The metadata package is still the only thing that
serializes them (mwg-rs in the sidecar); this module decides what is written and hands
it over through core update_file.

Owns: the `boxes` service (service.py) and the region algorithm (regions.py: overlap,
merging, oriented-box settling, orders), the sidecar writer's regions policy (merger,
legacy converter, settle_obb and the YOLO label files with the class list; labels.py),
the boxes overlay provider (what the core viewers draw for the regions) and the box
management routes /api/review_boxes, /api/confirm_all and /api/box_labels. See
README.md.
"""
import os
import threading

from flask import jsonify, request

from . import regions as R
from . import service

MANIFEST = {
    "id":          "boxes",
    "name":        "Boxes",
    "version":     "1.0.0",
    "description": "Region boxes: duplicate merging, oriented boxes, ordering, YOLO label "
                   "files, the box overlay and the box review routes.",
    "core":        False,
    "requires":    ["metadata"],
    "pip":         [],
}


def register(host):
    core = host.core
    svc = service.Boxes(host)

    # With this module off the package folds exact duplicates only, keeps legacy region
    # homes as they are and stores an oriented box's angle unsettled (metadata README).
    sc = host.get_service("metadata").sidecar
    sc.set_regions_merger(R.merge_regions)
    sc.set_legacy_converter(svc.represented)
    sc.register_regions_normalizer("settle_obb", svc.settle)
    sc.register_regions_normalizer("yolo_labels", svc.sync_labels)

    svc.load_classes()
    host.provide_service("boxes", svc)
    host.register_overlay("boxes", svc.provider, feature="annot.boxes", label="Boxes")

    # masks kept outside the regions while this module was off (the metadata package's
    # `masks` field) become regions: every file that has some, after startup and after a
    # sync's pull
    def _adopt_masks():
        threading.Thread(target=svc.adopt_all_masks, daemon=True, name="boxes_adopt_masks").start()
    host.on_startup(_adopt_masks)
    host.on("library.sync", lambda direction, rel_paths=None: _adopt_masks() if direction == "pull" else None)

    def _check(rel, write):
        if not host.check_path(core.rel(rel) if os.path.isabs(str(rel)) else rel, write=write):
            raise PermissionError(core.t("boxes.errors.no_write_access" if write else "boxes.errors.no_read_access",
                                         None, rel=rel))

    def guarded(fn):
        def act(rel, *a, **kw):
            _check(rel, True)
            return fn(rel, *a, **kw)
        act.__name__ = fn.__name__
        return act

    def _get_action(rel):
        _check(rel, False)
        return svc.get(rel)

    file_param = {"type": "string", "description": "the file's rel path"}
    regions_param = {"type": "array", "items": {"type": "object"},
                     "description": "regions in centre form (class_name, cx, cy, w, h, confirmed, ...)"}
    idx_param = {"type": "array", "items": {"type": "integer"}, "description": "canonical region indices"}
    host.add_feature_actions("annot.boxes", {
        "get": {"fn": _get_action, "level": "read", "description": "A file's regions, in canonical order.",
                "params": {"type": "object", "properties": {"rel": file_param}, "required": ["rel"]}},
        "set": {"fn": guarded(svc.set), "description": "Replace a file's regions.",
                "params": {"type": "object", "properties": {"rel": file_param, "regions": regions_param},
                           "required": ["rel", "regions"]}},
        "add": {"fn": guarded(svc.add), "description": "Add regions (overlapping ones fill the existing).",
                "params": {"type": "object", "properties": {"rel": file_param, "regions": regions_param,
                                                            "merge": {"type": "boolean"}},
                           "required": ["rel", "regions"]}},
        "remove": {"fn": guarded(svc.remove), "description": "Remove regions by canonical index.",
                   "params": {"type": "object", "properties": {"rel": file_param, "which": idx_param},
                              "required": ["rel", "which"]}},
        "confirm": {"fn": guarded(svc.confirm), "description": "Confirm regions (all when indices is omitted).",
                    "params": {"type": "object", "properties": {"rel": file_param, "indices": idx_param},
                               "required": ["rel"]}},
    })

    def _file(fn):
        fp = host.safe_path(host.media_dir, fn or "")
        return fp if fp and os.path.exists(fp) else None

    def api_review_boxes():
        """! @brief Review boxes of one file: {filename, decisions: [{index, action, name?}]};
        action "accept" (confirm, optionally rename), "deny" (remove), "rename".
        Indices refer to the regions of /api/metadata.
        @return {success, accepted, denied, remaining_unconfirmed}.
        """
        d = request.json or {}
        fp = _file(d.get("filename", ""))
        if not fp:
            return jsonify({"success": False, "error": core.t("errors.file_not_found", None)})
        res = svc.review(fp, d.get("decisions", []) or [])
        res.pop("error", None)
        res["success"] = True
        return jsonify(res)

    def api_confirm_all():
        """! @brief Confirm every box of a file.
        @return {success, confirmed}.
        """
        d = request.json or {}
        fp = _file(d.get("filename", ""))
        if not fp:
            return jsonify({"success": False, "error": core.t("errors.file_not_found", None)})
        res = svc.confirm(fp)
        return jsonify({"success": True, "confirmed": res.get("confirmed", 0)})

    def api_box_labels():
        """! @brief The box label pool: known classes plus every module's labels.pool answer.
        @return {success, labels}.
        """
        return jsonify({"success": True, "labels": svc.labels()})

    host.add_route("/api/review_boxes", api_review_boxes, methods=["POST"], feature="tab.review",
                   level="write", action="review_boxes", fields=("filename",))
    host.add_route("/api/confirm_all", api_confirm_all, methods=["POST"], feature="annot.boxes",
                   level="write", action="confirm_all_boxes", fields=("filename",))
    host.add_route("/api/box_labels", api_box_labels, feature="annot.boxes")
    # front ends know the name, never the module: the web page's Review dialog posts box
    # decisions to `url` and the region name list reads `labels`
    host.offer_client_service("region_review", feature="annot.boxes", url="/api/review_boxes",
                              labels="/api/box_labels")
    host.logger.info("boxes module: service, regions policy, overlay provider and box routes registered")
