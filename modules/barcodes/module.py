"""! @file
@brief Barcodes module (detect + decode, mark as MWG BarCode regions).
======================================================================
Owns the /api/barcodes endpoint, the 'detect.barcodes' model providers,
the ai.barcodes auth feature and the "Scan barcodes" control button. The
detect/decode engine lives next door in scan.py (was the core barcodes.py).

YOLO detection and image decode come from host.core so this stays a
feature move.
"""
import glob
import os

import model_registry

from flask import request, jsonify

from . import scan as _scan

MANIFEST = {
    "id":          "barcodes",
    "name":        "Barcodes (scan + decode)",
    "version":     "1.1.0",
    "description": "Detect and decode barcodes and QR codes and save each as a BarCode region.",
    "core":        False,
    "requires":    [],
    "after":       ["boxes"],
    "pip":         [],  # zxing-cpp decodes more formats; the OpenCV path always works
    "pip_optional": ["zxing-cpp:zxingcpp"],
    "default_enabled": False,
}


def register(host):

    host.register_feature("ai.barcodes", "Scan barcodes",
                          section="ai_tooling", section_label="AI Tooling",
                          default="write")

    core = host.core

    def tr(key, **params):
        """! @brief This module's text `key` ("barcodes.<key>" in locales/) in the request's language."""
        return core.t("barcodes." + key, None, **params)

    # Two 'detect.barcodes' providers (picked in the Models tab): a YOLO model
    # trained on barcodes/QR (weights in models/barcodes/detectbarcodes/ or a
    # *barcode*/*qr*.pt discovered in models/), and the built-in OpenCV
    # gradient detector that needs no model.
    host.add_config_key("barcode_weights", default="")

    def _yolo_weights():
        w = (host.config.get("barcode_weights") or "").strip()
        if w:
            return w
        found = model_registry.list_weights("barcodes", "detect.barcodes", exts=(".pt",))
        if found:
            return found[0]
        try:
            for q in sorted(glob.glob(os.path.join(model_registry.MODELS_DIR, "*.pt"))):
                base = os.path.basename(q).lower()
                if "barcode" in base or "qr" in base:
                    return q
        except Exception:
            pass
        return ""

    def _weights_opts():
        paths = model_registry.list_weights("barcodes", "detect.barcodes", exts=(".pt",))
        return [{"value": "", "label": "Auto-discover"}] + \
               [{"value": q, "label": os.path.basename(q)} for q in paths]

    host.provide_model(
        "detect.barcodes", "yolo-barcode", label="YOLO barcode model", family="YOLO",
        speed="balanced",
        note="A YOLO detector trained on barcodes/QR. Far better recall on cluttered "
             "photos than the built-in detector; needs weights.",
        settings=[{"key": "barcode_weights", "label": "Weights", "kind": "select",
                   "options": _weights_opts}],
        loader=lambda: (lambda mp: (lambda img, *a, conf=0.25, **k:
                                    core.detect_boxes(img, mp, conf=conf)))(_yolo_weights()),
        transform=None,
        available=lambda: bool(_yolo_weights()) and os.path.exists(_yolo_weights()),
        reason="no barcode YOLO weights found", cost_mb=250)
    host.provide_model(
        "detect.barcodes", "builtin", label="Built-in gradient detector", family="OpenCV",
        speed="fast", supports_conf=False,
        note="No model: morphological gradient search. Fine for flat scans and "
             "labels, misses small or skewed codes.",
        loader=lambda: (lambda img, *a, **k: []),   # scan.py runs its own CV search
        transform=None, available=lambda: True, reason="")

    def _conf():
        return float(host.model_variant("detect.barcodes")["conf"])

    def _detect_fn():
        """! @brief The picked detector; None = the built-in (scan's own fallback)."""
        if host.broker.selected_id("detect.barcodes") == "builtin":
            return None
        try:
            fn = host.request_model("detect.barcodes")
        except Exception as e:
            host.logger.warning(f"barcode detector unavailable, using built-in: {e}")
            return None
        conf = _conf()
        return lambda bgr: fn(bgr, conf=conf)

    def run(img_bgr, deep=True):
        try:
            return _scan.scan(img_bgr, _detect_fn(), deep=deep, min_conf=_conf())
        except Exception as e:
            host.logger.error(f"barcode scan: {e}")
            return {"engine": None, "codes": [], "detected": 0, "decoded": 0,
                    "note": tr("msg.scan_failed", error=e)}

    host.provide_service("barcodes", run)

    def scan_fields(bgr, deep=True):
        """! @brief A scan as the editor's fields: regions, the description's paragraph and
        a message (plus the raw scan)."""
        res = run(bgr, deep=deep)
        summary = _scan.summary_text(res)
        undec = res["detected"] - res["decoded"]
        return {"regions": _scan.to_regions(res), "summary": summary, **res,
                "description": ("Barcodes:\n" + summary) if summary else None,
                "message": (tr("msg.found", found=res['detected'], decoded=res['decoded'])
                            + (tr("msg.not_readable", n=undec) if undec else "")
                            + (f" | {res['detector']}" if res.get("detector") else "") + ".")
                           if res["detected"] else None}

    def api_barcodes():
        d = request.json or {}
        fp = host.safe_path(host.media_dir, d.get("filename", ""))
        if not fp or not os.path.exists(fp):
            return jsonify({"success": False, "error": core.t("errors.file_not_found", None)})
        img = core.read_image(fp)
        if img is None:
            return jsonify({"success": False, "error": core.t("errors.decode_failed", None)})
        host.set_status("Scanning for barcodes...")
        out = scan_fields(core.to_bgr(img), deep=bool(d.get("deep", True)))
        host.set_status("Ready.")
        return jsonify({"success": True, **out})

    host.add_route("/api/barcodes", api_barcodes, methods=["POST"], feature="ai.barcodes", level="write")
    # an action (the actions module's picker and favorites): on the open file the codes go to
    # the editor, on a selection into each file
    host.register_action("scan", "Scan barcodes", group="analysis", favorite=True, busy="Scanning...",
                         file_fn=lambda fp, bgr, meta, params: scan_fields(bgr), feature="ai.barcodes",
                         title="Detect barcodes and QR codes with the configured YOLO model, then decode "
                               "each one. Codes that can't be read are still marked.")

    host.logger.info("barcodes module: registered /api/barcodes")