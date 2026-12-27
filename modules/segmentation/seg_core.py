"""! @file
@brief Segmentation - masks from the picked segmenter, stored as compact SVG paths.
======================================================================
Consumes the broker's segmentation models (YOLO-seg, Mayaku, SAM 2/3,
MobileSAM, FastSAM) through the `segment` / `segment.box` capabilities and
owns everything that turns their output into region masks:

  mask_svg.py       bitmask <-> SVG path conversion (the stored form)
  segment_image     fixed-class run over one image (Segment button, bulk)
  segment_regions   prompted run for the "segment" AI-action target
  segment_boxes     box-prompted masks for the pipeline's segment node
  /api/segment, /api/bulk_segment, the Segment buttons

Core touchpoints: pipeline stage "segment_boxes" (the run_pipeline seg_fn),
action target "segment", and the `regions.masks` event that converts the
background sweep's polygons into mask_svg.

Masks become regions through the boxes service; while the boxes module is off they
go to the metadata package's `masks` field instead (save_masks; the boxes module
adopts them into regions once it is on: boxes README, "Masks kept outside the regions").
"""
import os

import numpy as np
from flask import request, jsonify

from modules import overlay_kit as ov
from modules.model_broker import NoProviderError
from optional_deps import optional_import
from . import mask_svg
import common

cv2, _HAVE_CV2 = optional_import("cv2")

HOST = None
_db = MEDIA_DIR = get_safe_path = read_jxl = _to_bgr = _coerce_bgr3 = None
access_logger = None
_iou_center = None


def tr(key, **params):
    """! @brief This module's text `key` ("segmentation.<key>" in locales/) in the request's
    language."""
    return HOST.core.t("segmentation." + key, None, **params)


def _bind(host):
    c = host.core
    globals().update({
        "HOST": host, "_db": host.db, "MEDIA_DIR": host.media_dir,
        "get_safe_path": host.safe_path, "read_jxl": c.read_image, "_to_bgr": c.to_bgr,
        "_coerce_bgr3": common.coerce_bgr,
        "access_logger": host.logger, "_iou_center": common.iou_center,
    })


def _segment_boxes(img, boxes: list) -> list:
    """! @brief Masks for boxes via the picked segmenter (broker 'segment.box'). Returns
    instance dicts {class_name, cx, cy, w, h, mask_svg, polygon}; [] if none/failed."""
    if not boxes:
        return []
    try:
        run = HOST.broker.request("segment.box")
    except NoProviderError:
        return []
    c = _coerce_bgr3(img)
    if c is None:
        return []
    H, W = c.shape[:2]
    out = []
    try:
        hits = run(c, boxes) or []
    except Exception as e:
        access_logger.error(f"segment.box provider: {e}")
        return []
    for h in hits:
        poly = h.get("mask") or []
        if not poly:
            continue
        xs, ys = [p[0] for p in poly], [p[1] for p in poly]
        out.append({"class_name": h.get("class_name", "object"),
                    "cx": (min(xs) + max(xs)) / 2, "cy": (min(ys) + max(ys)) / 2,
                    "w": max(xs) - min(xs), "h": max(ys) - min(ys),
                    "mask_svg": _polygon_mask_svg(poly, W, H),
                    "polygon": [[float(x), float(y)] for x, y in poly]})
    return out

def _attach_masks(img, regions: list) -> None:
    insts = _segment_boxes(img, regions)
    for inst in insts:
        best, best_iou = None, 0.0
        for r in regions:
            iou = _iou_center(r, inst)
            if iou > best_iou:
                best, best_iou = r, iou
        if best is not None and best_iou >= 0.5 and inst.get("mask_svg"):
            best["mask_svg"] = inst["mask_svg"]
            best["polygon"] = inst["polygon"]


def _polygon_mask_svg(poly, W, H):
    """! @brief Normalised polygon -> mask_svg paths dict (what regions store), or None."""
    try:
        pts = np.array([[int(round(x * W)), int(round(y * H))] for x, y in poly], np.int32)
        if len(pts) < 3:
            return None
        m = np.zeros((H, W), np.uint8)
        cv2.fillPoly(m, [pts], 255)
        return mask_svg.mask_to_svg_paths(m > 0, method="all") or None
    except Exception:
        return None


# What a stored mask keeps of a segmenter's region (the `masks` field's entries).
MASK_KEYS = ("class_name", "cx", "cy", "w", "h", "mask_svg", "polygon", "conf", "obb")


def stored_masks(target):
    """! @brief A file's masks kept outside the regions (the metadata `masks` field), [] for none."""
    got = HOST.get_service("metadata").read(target, ["masks"]).get("masks")
    return [m for m in got if isinstance(m, dict)] if isinstance(got, list) else []


def store_masks(target, regions):
    """! @brief Keep masked regions in the file's `masks` field (no region is written): a
    class this run found replaces that class's stored masks, other classes stay.
    @return the number of masks stored."""
    new = [{k: r[k] for k in MASK_KEYS if r.get(k) is not None} for r in regions or [] if r.get("mask_svg")]
    if not new:
        return 0
    classes = {m["class_name"] for m in new}
    kept = [m for m in stored_masks(target) if m.get("class_name") not in classes]
    res = HOST.get_service("metadata").write(target, {"masks": kept + new})
    if not res.get("success"):
        raise RuntimeError(res.get("error") or "writing the masks failed")
    return len(new)


def save_masks(fp, regions):
    """! @brief A run's masked regions into the file: added to its regions through the boxes
    service (new class names joining its list), or, while the boxes module is off, kept in
    the `masks` field (store_masks; the boxes module adopts them once it is on).
    @return "regions" or "masks": where they went."""
    bx = HOST.get_service("boxes")
    if bx is None:
        store_masks(fp, regions)
        return "masks"
    if regions:
        bx.add_classes([r["class_name"] for r in regions])
        res = bx.add(fp, regions)
        if not res.get("success"):
            raise RuntimeError(res.get("error") or "writing the boxes failed")
    return "regions"


def mask_path(m):
    """! @brief The outline path of a mask_svg (a path, or its centerline, overscan or
    underscan variant, in that preference), "" for none."""
    if isinstance(m, str):
        return m
    if isinstance(m, dict):
        return next((m[k] for k in ("centerline", "overscan", "underscan") if isinstance(m.get(k), str) and m[k]), "")
    return ""


def overlay(rel, context):
    """! @brief The `masks` overlay provider, registered while the boxes module is off: the
    file's stored masks as paths (group "mask": the viewers' Masks toggle), hovering their
    class. With the boxes module on, masks are regions and the boxes overlay draws them."""
    fp = get_safe_path(MEDIA_DIR, rel) if rel else None
    if not fp or not os.path.isfile(fp):
        return []
    out = []
    for i, m in enumerate(stored_masks(fp)):
        d = mask_path(m.get("mask_svg"))
        if d:
            out.append(ov.path(d, tone="accent2", fill=0.22, fill_rule="evenodd", group="mask",
                               hover=str(m.get("class_name") or ""), hit=i))
    return out


def _segment_image(img_bgr, classes=None) -> list:
    """! @brief Run the picked fixed-class segmenter (broker 'segment', foreground pick)
    and return region dicts {class_name, cx, cy, w, h, confirmed, mask_svg,
    conf, polygon}. classes: whitelist (None = the capability's picker whitelist;
    [] = keep all). Raises NoProviderError when nothing serves it."""
    run = HOST.broker.request("segment")
    v = HOST.broker.variant("segment")
    want = set(v.get("classes") or []) if classes is None else set(classes)
    c = _coerce_bgr3(img_bgr)
    if c is None:
        return []
    H, W = c.shape[:2]
    out = []
    for h in run(c, conf=v["conf"], verbose=False) or []:
        name = h.get("class_name", "object")
        poly = h.get("mask") or []
        if not poly or (want and name not in want):
            continue
        svg = _polygon_mask_svg(poly, W, H)
        if not svg:
            continue
        xs, ys = [p[0] for p in poly], [p[1] for p in poly]
        out.append({"class_name": name, "cx": (min(xs) + max(xs)) / 2,
                    "cy": (min(ys) + max(ys)) / 2, "w": max(xs) - min(xs),
                    "h": max(ys) - min(ys), "confirmed": False, "mask_svg": svg,
                    "conf": h.get("conf"), "polygon": [[float(x), float(y)] for x, y in poly]})
    return out


def _segment_regions(bgr, query):
    """! @brief Segment whatever `query` describes with the picked foreground segmenter
    (broker 'segment': SAM 3 natively, SAM 2 via VLM seed boxes; a fixed-class
    model ignores the prompt) and return unconfirmed region dicts (box +
    mask_svg), or []. Never raises."""
    query = (query or "").strip()
    insts = []
    try:
        run = HOST.broker.request("segment")
        c = _coerce_bgr3(bgr)
        if c is not None:
            H, W = c.shape[:2]
            for h in run(c, query, conf=HOST.broker.variant("segment")["conf"]) or []:
                poly = h.get("mask") or []
                if not poly:
                    continue
                xs, ys = [p[0] for p in poly], [p[1] for p in poly]
                insts.append({"class_name": h.get("class_name") or query,
                              "cx": (min(xs) + max(xs)) / 2, "cy": (min(ys) + max(ys)) / 2,
                              "w": max(xs) - min(xs), "h": max(ys) - min(ys),
                              "mask_svg": _polygon_mask_svg(poly, W, H), "conf": h.get("conf"),
                              "polygon": [[float(x), float(y)] for x, y in poly]})
    except NoProviderError as e:
        access_logger.warning(f"segment: {e}")
    except Exception as e:
        access_logger.error(f"segment provider: {e}")
    new = []
    for inst in insts:
        if not inst.get("mask_svg"):
            continue
        new.append({"class_name": inst.get("class_name") or query or "object",
                    "cx": inst["cx"], "cy": inst["cy"],
                    "w": inst["w"], "h": inst["h"],
                    "confirmed": False, "region_tags": [],
                    "region_description": "", "mask_svg": inst["mask_svg"],
                    **{k: inst[k] for k in ("conf", "polygon", "obb") if inst.get(k) is not None}})
    bx = HOST.get_service("boxes")
    if new and bx is not None:
        bx.add_classes([n["class_name"] for n in new])
    return new


def bulk_segment():
    """! @brief Run the picked segmenter (Models tab -> Segmentation) over many files,
    writing masked regions (mask_svg in each region's Extensions) UNCONFIRMED.
    Body: {filenames, classes?} - classes overrides the saved whitelist."""
    sel = request.json.get("classes")
    try:
        HOST.broker.request("segment")
    except NoProviderError as e:
        return jsonify({"success": False, "error": tr("msg.unavailable", error=e)})
    items, errors = HOST.core.resolve_bulk(request.json.get("filenames", []))

    def work(item, job):
        fn, fp = item
        img = read_jxl(fp)
        if img is None:
            raise RuntimeError("decode failed")
        new = [{k: r[k] for k in ("class_name", "cx", "cy", "w", "h", "confirmed", "mask_svg")}
               for r in _segment_image(_to_bgr(img), sel)]
        if new:
            save_masks(fp, new)
            job["counts"]["segmented"] = job["counts"].get("segmented", 0) + 1
        return True

    # past a few files this runs on a job thread and the page follows it (run_bulk)
    res = HOST.core.run_bulk("Segment", items, work, audit_action="bulk_segment", errors=errors)
    if res.get("background"):
        return jsonify(res)
    seg = res["counts"].get("segmented", 0)
    return jsonify({"success": True, "done": res["done"], "segmented": seg, "errors": res["errors"],
                    "message": tr("msg.segmented", n=seg, done=res['done'],
                                  errors=tr("msg.errors", n=len(res['errors'])) if res["errors"] else "")})

def api_segment():
    """! @brief Run the selected YOLO-seg (background) model on one image on demand and
    return masked regions, so the user can trigger class-aware segmentation
    manually from the AI Tools panel instead of waiting for the idle worker.

    Body: {filename, classes?}. `classes` (optional list of class names) overrides
    the saved whitelist for this run; omitted -> the segment capability's whitelist (Models tab)
    ([] = every class the model knows). Returns regions with mask_svg attached;
    the client adds them to the canvas and autosaves (same flow as OCR/pose). While the
    boxes module is off the masks are stored here (store_masks) and no region is returned.
    """
    fn = request.json.get("filename", "")
    fp = get_safe_path(MEDIA_DIR, fn)
    if not fp or not os.path.exists(fp):
        return jsonify({"success": False, "error": HOST.core.t("errors.file_not_found", None)})
    img = read_jxl(fp)
    if img is None:
        return jsonify({"success": False, "error": HOST.core.t("errors.decode_failed", None)})
    HOST.set_status("Segmenting...")
    try:
        regions = _segment_image(_to_bgr(img), request.json.get("classes"))
    except NoProviderError as e:
        HOST.set_status("Ready.")
        return jsonify({"success": False, "error": tr("msg.unavailable", error=e)})
    except Exception as e:
        HOST.set_status("Ready.")
        return jsonify({"success": False, "error": tr("msg.failed", error=e)})
    HOST.set_status("Ready.")
    if HOST.get_service("boxes") is None:
        try:
            n = store_masks(fp, regions)
        except RuntimeError as e:
            return jsonify({"success": False, "error": tr("msg.failed", error=e)})
        return jsonify({"success": True, "regions": [], "masks": n, "count": n,
                        "model": HOST.broker.selected_id("segment"),
                        "note": tr("msg.stored." + ("one" if n == 1 else "other"), n=n) if n else tr("msg.none")})
    return jsonify({"success": True, "regions": [{**r, "confirmed": False} for r in regions],
                    "model": HOST.broker.selected_id("segment"), "count": len(regions),
                    "note": tr("msg.added." + ("one" if len(regions) == 1 else "other"), n=len(regions)) if regions else tr("msg.none")})