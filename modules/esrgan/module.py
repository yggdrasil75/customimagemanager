"""! @file
@brief Upscale: AI super-resolution of library pictures with ESRGAN-family models.

Adds the `upscale` capability (Settings -> Models) with one provider, ESRGAN:

  stock     Real-ESRGAN x4plus / x2plus / general x4v3 / x4plus anime 6B /
            anime video v3, picked as the provider's type and downloaded from
            the Real-ESRGAN releases into models/esrgan/stock/ on first use;
  custom    any ESRGAN (old "model.N" layout, any factor), BasicSR / Real-ESRGAN
            RRDBNet (x1 / x2 unshuffle variants included) or compact SRVGG
            checkpoint (.pth .pt .ckpt .safetensors) dropped in
            models/esrgan/upscale/ (like every other model's own weights), picked
            as "Custom weights" on the Upscale card in Settings -> Models; with
            spandrel installed, every architecture it knows (SwinIR, HAT, DAT,
            OmniSR, ...) loads too.

An "Upscale" button in the viewer's AI tools and the gallery bulk bar runs the
picked model on the open file or the selection: a new file next to the original
(default) or, with the "Replace originals" permission, the original replaced in
place (kept under .cim/upscale_originals/ unless turned off). See jobs.py.

Settings -> Models -> Upscale: the model, custom weights, tile size, half precision
and the largest result. Settings -> Upscale: default factor and output, keeping
replaced originals, and the recent jobs. A result is stored like any other picture:
in Settings -> Media's image format and quality (a replaced original too).
Permissions: "Upscale pictures" and "Upscale: replace originals".
"""
import os
import threading

import requests
from flask import g, jsonify, request

import model_registry
from modules import ui_kit as ui
from modules.model_broker import NoProviderError
from optional_deps import optional_import

from . import jobs as jobs_mod

torch, HAVE_TORCH = optional_import("torch")
AVAILABLE = HAVE_TORCH
UNAVAILABLE_REASON = "torch not installed"
if HAVE_TORCH:
    from . import esrgan_arch, upscaler

MANIFEST = {
    "id":          "upscale",
    "name":        "Upscale (ESRGAN)",
    "version":     "1.1.0",
    "description": "AI upscaling with ESRGAN / Real-ESRGAN models, from the viewer and the bulk "
                   "bar.",
    "core":        False,
    "requires":    [],
    "pip":         ["torch"],
    "pip_optional": ["safetensors", "spandrel"],
    "assets":      ["upscale.js", "upscale.css"],
}

CAP = "upscale"
TAB = "upscale"
FEATURE = "ai.upscale"
FEATURE_REPLACE = "ai.upscale.replace"
WEIGHT_EXTS = (".pth", ".pt", ".ckpt", ".safetensors")
_REL = "https://github.com/xinntao/Real-ESRGAN/releases/download/"
## @brief Stock weights: type id -> (label, url, file, factor, note).
STOCK = {
    "x4plus": ("Real-ESRGAN x4plus (photos)", _REL + "v0.1.0/RealESRGAN_x4plus.pth",
               "RealESRGAN_x4plus.pth", 4, "The general photo model; slow on CPU."),
    "x2plus": ("Real-ESRGAN x2plus (photos)", _REL + "v0.2.1/RealESRGAN_x2plus.pth",
               "RealESRGAN_x2plus.pth", 2, "Photos at x2."),
    "general_x4v3": ("Real-ESRGAN general x4v3 (fast)", _REL + "v0.2.5.0/realesr-general-x4v3.pth",
                     "realesr-general-x4v3.pth", 4, "Small and quick; softer than x4plus."),
    "anime_6b": ("Real-ESRGAN x4plus anime 6B (drawings)", _REL + "v0.2.2.4/RealESRGAN_x4plus_anime_6B.pth",
                 "RealESRGAN_x4plus_anime_6B.pth", 4, "Illustrations, anime and line art."),
    "animevideo_v3": ("Real-ESRGAN anime video v3 (fast drawings)", _REL + "v0.2.5.0/realesr-animevideov3.pth",
                      "realesr-animevideov3.pth", 4, "Tiny model for drawings and cartoons."),
}
FACTORS = [{"value": "0", "label": "The model's own"}, {"value": "2", "label": "x2"},
           {"value": "3", "label": "x3"}, {"value": "4", "label": "x4"}, {"value": "8", "label": "x8"}]
MODES = [{"value": "copy", "label": "A new file next to the original"},
         {"value": "replace", "label": "Replace the original"}]

DEFAULTS = {
    "upscale_factor": "0",
    "upscale_mode": "copy",
    "upscale_keep_originals": True,
    "upscale_tile": 512,
    "upscale_half": True,
    "upscale_max_mp": 200,
}
## @brief Settings of the model run itself: on the Upscale card in Settings -> Models
# (provider settings), not on the Upscale tab.
MODEL_KEYS = ("upscale_tile", "upscale_half", "upscale_max_mp")


def _int(lo, hi):
    def check(v):
        try:
            n = int(float(v if v not in (None, "") else 0))
        except (TypeError, ValueError):
            raise ValueError("must be a number")
        return max(lo, min(hi, n))
    return check


def _one_of(options):
    allowed = {o["value"] for o in options}

    def check(v):
        v = str(v if v is not None else "")
        if v not in allowed:
            raise ValueError("unknown value %r" % v)
        return v
    return check


def parse_factor(v, default=0.0):
    """! @brief A requested factor: 0 / "" = the model's own, else 1..16."""
    try:
        f = float(v if v not in (None, "") else default)
    except (TypeError, ValueError):
        raise ValueError("factor must be a number")
    if f and not 1.0 < f <= 16.0:
        raise ValueError("factor must be above 1 and at most 16")
    return f


def stock_dir():
    return model_registry.model_dir("esrgan", "stock")


def custom_dir():
    return model_registry.model_dir("esrgan", CAP)


def custom_weights():
    return model_registry.list_weights("esrgan", CAP, exts=WEIGHT_EXTS)


_DL_LOCK = threading.Lock()


def stock_path(type_id, log=None):
    """! @brief The stock checkpoint for a type, downloaded on first use."""
    label, url, fname, _, _ = STOCK.get(type_id) or STOCK["x4plus"]
    dest = os.path.join(stock_dir(), fname)
    with _DL_LOCK:
        if os.path.exists(dest):
            return dest
        if log:
            log.info(f"upscale: downloading {label} from {url}")
        tmp = dest + ".part"
        try:
            with requests.get(url, stream=True, timeout=60) as r:
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
            if os.path.getsize(tmp) < 1 << 20:
                raise RuntimeError("download of %s is too small" % fname)
            os.replace(tmp, dest)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    return dest


def register(host):
    """! @brief Capability + provider, settings tab, permissions, routes and the job runner."""
    def tr(key, **params):
        """! @brief This module's text `key` ("esrgan.<key>" in locales/) in the request's language."""
        return host.core.t("esrgan." + key, None, **params)

    core, log = host.core, host.logger

    # -- permissions ------------------------------------------------------
    host.register_feature(FEATURE, "Upscale pictures (AI super-resolution)", section="ai_tooling",
                          section_label="AI Tooling", default="write",
                          role_defaults={"viewer": "block", "uploader": "block"})
    host.register_feature(FEATURE_REPLACE, "Upscale: replace originals in place", section="ai_tooling",
                          section_label="AI Tooling", default="block")

    # -- settings ---------------------------------------------------------
    host.add_settings_tab(TAB, "Upscale", icon="", admin_only=True, group="modules")
    validators = {
        "upscale_factor": _one_of(FACTORS),
        "upscale_mode": _one_of(MODES),
        "upscale_keep_originals": bool,
        "upscale_tile": _int(0, 4096),
        "upscale_half": bool,
        "upscale_max_mp": _int(1, 2000),
    }
    for key, dflt in DEFAULTS.items():
        # the model-run keys belong to the Models tab (their widgets are on its Upscale card)
        host.add_config_key(key, default=dflt, validate=validators[key],
                            tab=None if key in MODEL_KEYS else TAB)
    fields = [
        ("upscale_factor", "Default factor", "select", {"options": FACTORS,
         "help": "Above the model's own the model runs again; the result is then resized to the exact factor."}),
        ("upscale_mode", "Default output", "select", {"options": MODES,
         "help": "Replacing needs the \"Upscale: replace originals\" permission."}),
        ("upscale_keep_originals", "Keep replaced originals in .cim/upscale_originals", "toggle", {}),
    ]
    for key, label, kind, extra in fields:
        host.add_settings_field(key=key, label=label, kind=kind, pane=TAB, **extra)
    host.add_config_key("upscale_esrgan_weights", default="", validate=lambda v: str(v or ""))

    def cfg():
        return {k: host.config.get(k, d) for k, d in DEFAULTS.items()}

    # -- capability + provider --------------------------------------------
    host.declare_capability(
        CAP, label="Upscale (super-resolution)",
        summary="Make a picture larger with detail a model fills in.",
        input="uint8 picture HxW, HxWx3 (RGB) or HxWx4; kwargs tile=, progress=(done, total)",
        output="the picture scaled by the model's factor (handle.model.scale), same channels")

    def _weights_options():
        return [{"value": "", "label": "Stock (the type above)"}] + \
               [{"value": p, "label": os.path.basename(p)} for p in custom_weights()]

    def _load():
        """! @brief The picked weights as a cached Upscaler."""
        custom = str(host.config.get("upscale_esrgan_weights") or "")
        if custom and os.path.isfile(custom):
            path = custom
        else:
            path = stock_path(host.model_variant(CAP).get("type") or "x4plus", log)
        dev = model_registry.device()
        half = bool(host.config.get("upscale_half", True)) and dev == "cuda"
        key = f"esrgan:{path}:{'fp16' if half else 'fp32'}"
        model_registry.register(key, lambda: upscaler.load_model(path, dev, half=half),
                                cost_mb=300, gpu=dev == "cuda", model_path=path)
        model = model_registry.acquire(key)
        if model is None:
            err = model_registry.error(key)
            model_registry.unload(key)     # let a fixed file load next time
            raise RuntimeError(f"could not load {os.path.basename(path)}: {err}")
        return model

    host.provide_model(
        CAP, "esrgan", label="ESRGAN / Real-ESRGAN", family="ESRGAN", speed="balanced",
        types=[{"value": k, "label": v[0]} for k, v in STOCK.items()],
        settings=[{"key": "upscale_esrgan_weights", "label": "Custom weights", "kind": "select",
                   "options": _weights_options,
                   "help": "ESRGAN-family .pth / .safetensors placed in models/esrgan/upscale. "
                           "Blank = the stock type."},
                  {"key": "upscale_tile", "label": "Tile size (px, 0 = whole)", "kind": "number",
                   "help": "Smaller tiles use less memory; a tile that runs out of GPU memory is retried smaller."},
                  {"key": "upscale_half", "label": "Half precision on the GPU", "kind": "toggle",
                   "help": "Faster and lighter; off if results look broken."},
                  {"key": "upscale_max_mp", "label": "Largest result (MP)", "kind": "number"}],
        note="Stock weights download on first use; your own ESRGAN checkpoints work too.",
        loader=_load, available=lambda: HAVE_TORCH, reason=UNAVAILABLE_REASON,
        cost_mb=300, gpu=model_registry.on_gpu())

    def _drop_models(new=None, old=None):
        model_registry.clear("esrgan:")
    host.on_setting_change("upscale_half", _drop_models)

    # -- jobs -------------------------------------------------------------
    jobs = jobs_mod.Jobs(host, cfg)

    def _user():
        return (g.get("user") or {}).get("username", "")

    def _has(feature, level="write"):
        return host.can(feature, level)

    def _check_file(rel, mode):
        """! @brief Why `rel` can't be upscaled this way (None when it can)."""
        fp = host.safe_path(host.media_dir, rel) if rel else None
        if not fp or not os.path.isfile(fp) or not host.check_path(rel, write=False):
            return "file not found"
        media = host.media
        if media.kind(fp) != "image":
            return "only still pictures can be upscaled"
        anim = False
        if fp.lower().endswith(".jxl"):
            anim = bool((media.jxl_anim_info(fp) or {}).get("animated"))
        elif media.is_animated_input(fp):
            anim = True
        if anim:
            return "animations can't be upscaled"
        if mode == "replace":
            if not _has(FEATURE_REPLACE):
                return "you may not replace originals"
            if not host.check_path(rel, write=True):
                return "you may not change this file"
            if os.path.splitext(rel)[1].lower() not in jobs_mod.REPLACE_EXTS:
                return "replacing %s files is not supported" % os.path.splitext(rel)[1]
        else:
            if not _has("data.upload"):
                return "you may not add files"
            folder = os.path.dirname(rel)
            if not host.check_path((folder + "/" if folder else "") + "upscaled.png", write=True):
                return "you may not add files to this folder"
            for reason in host.emit("upload.check", folder=folder, filename="upscaled.png", size=0):
                if reason:
                    return str(reason)
            limit = core.storage_limit_reason() if hasattr(core, "storage_limit_reason") else ""
            if limit:
                return str(limit)
        return None

    def api_run():
        body = request.get_json(silent=True) or {}
        files = body.get("filenames") or ([body["filename"]] if body.get("filename") else [])
        files = [str(f).replace("\\", "/").strip("/") for f in files if str(f or "").strip()]
        if not files:
            return jsonify({"success": False, "error": tr("msg.no_file_given")}), 400
        if len(files) > 500:
            return jsonify({"success": False, "error": tr("msg.at_most_500_files_at_a_time")}), 400
        mode = str(body.get("mode") or cfg()["upscale_mode"])
        if mode not in ("copy", "replace"):
            return jsonify({"success": False, "error": tr("msg.unknown_mode")}), 400
        try:
            factor = parse_factor(body.get("factor"), cfg()["upscale_factor"])
        except ValueError as e:
            return jsonify({"success": False, "error": str(e)}), 400
        try:
            if not host.broker.selected_id(CAP):
                raise NoProviderError(CAP, "none_available", "no upscale model is available")
        except NoProviderError as e:
            return jsonify({"success": False, "error": str(e)}), 503
        queued, refused = [], []
        for rel in files:
            why = _check_file(rel, mode)
            if why:
                refused.append({"filename": rel, "error": why})
            else:
                queued.append(jobs.submit(rel, factor, mode, _user()))
        return jsonify({"success": bool(queued), "jobs": queued, "refused": refused,
                        **({} if queued else {"error": refused[0]["error"]})})

    def api_jobs():
        mine = None if host.is_admin() else _user()
        return jsonify({"success": True, "jobs": jobs.list(mine)})

    def api_cancel():
        jid = str((request.get_json(silent=True) or {}).get("id") or "")
        j = jobs.get(jid)
        if not j or (not host.is_admin() and j["user"] != _user()):
            return jsonify({"success": False, "error": tr("msg.no_such_job")}), 404
        return jsonify({"success": jobs.cancel(jid)})

    def api_info():
        c = cfg()
        try:
            sel = host.broker.selected_id(CAP)
        except Exception:
            sel = None
        custom = str(host.config.get("upscale_esrgan_weights") or "")
        if custom and os.path.isfile(custom):
            model = os.path.basename(custom)
        else:
            t = host.model_variant(CAP).get("type") or "x4plus"
            model = STOCK.get(t, STOCK["x4plus"])[0]
        return jsonify({"success": True, "available": HAVE_TORCH and bool(sel), "model": model,
                        "factor": c["upscale_factor"], "mode": c["upscale_mode"], "factors": FACTORS,
                        "can_replace": _has(FEATURE_REPLACE), "replace_exts": sorted(jobs_mod.REPLACE_EXTS)})

    # -- weight files (Settings -> Upscale) -------------------------------
    def api_weights():
        out = []
        for p in custom_weights():
            st = os.stat(p)
            out.append({"name": os.path.basename(p), "path": p, "size": st.st_size, "mtime": st.st_mtime,
                        "selected": p == host.config.get("upscale_esrgan_weights")})
        stock = [{"type": k, "label": v[0], "file": v[2], "factor": v[3], "note": v[4],
                  "downloaded": os.path.exists(os.path.join(stock_dir(), v[2]))} for k, v in STOCK.items()]
        return jsonify({"success": True, "custom": out, "stock": stock, "folder": custom_dir(),
                        "spandrel": bool(HAVE_TORCH and upscaler.HAVE_SPANDREL)})

    host.add_route("/api/upscale", api_run, methods=["POST"], feature=FEATURE, level="write",
                   action="upscale", fields=("filename", "filenames", "mode", "factor"))
    host.add_route("/api/upscale/jobs", api_jobs, feature=FEATURE)
    host.add_route("/api/upscale/cancel", api_cancel, methods=["POST"], feature=FEATURE, level="write")
    host.add_route("/api/upscale/info", api_info, feature=FEATURE)
    host.add_route("/api/upscale/weights", api_weights, feature="settings." + TAB)

    # -- the Upscale buttons for every front end, the desktop's dialog ----------------------
    T = lambda k, **p: core.t("esrgan.ui." + k, None, **p)

    def dialog_view():
        """! @brief The model, the choices for the form, and this user's recent jobs (Cancel while
        they run); polled while one is busy."""
        info = api_info().get_json()
        names = ui.arg_list(request.args, "filenames") or [n for n in [request.args.get("filename")] if n]
        modes = [["copy", T("mode_copy")]] + ([["replace", T("mode_replace")]] if info["can_replace"] else [])
        lines = [T("title_n", n=len(names)) if len(names) > 1 else T("title_one"),
                 T("model", name=info["model"] if info["available"] else T("unavailable"))]
        mine = None if host.is_admin() else _user()
        rows, busy = [], False
        for j in jobs.list(mine)[:8]:
            run = j["status"] in ("queued", "running")
            busy = busy or run
            state = "{} {}%".format(j.get("message") or T("working"), int((j.get("progress") or 0) * 100)) \
                if j["status"] == "running" else (j.get("error") if j["status"] == "error" else T("status." + j["status"]))
            rows.append({"title": os.path.basename(j["rel"]), "badge": state,
                         "tone": "danger" if j["status"] == "error" else ("ok" if j["status"] == "done" else None),
                         "progress": {"done": int((j.get("progress") or 0) * 100), "total": 100} if run else None,
                         "actions": [ui.row_action(core.t("common.cancel", "Cancel"), url="/api/upscale/cancel",
                                                   body={"id": j["id"]})] if run else []})
        return {"view": {"lines": lines, "items": rows, "busy": busy,
                         "note": T("copy_note") if not info["can_replace"] else
                         T("replace_note", exts=", ".join(info["replace_exts"])),
                         "options": {"factors": [[f["value"], f["label"]] for f in info["factors"]], "modes": modes},
                         "forms": {"run": {"values": {"factor": str(info["factor"]), "mode": info["mode"]}}}}}

    def run_upscale(body):
        r = api_run()
        d = r[0].get_json() if isinstance(r, tuple) else r.get_json()
        if d.get("success"):
            d["message"] = "{}: {} {}".format(T("upscale"), len(d.get("jobs") or []), T("status.queued"))
        return d
    # the desktop app's Upscale dialog (the page opens its own: upscale.js)
    host.add_panel("upscale_dialog", T("upscale"), place="dialog", feature=FEATURE, web=False, blocks=[
        ui.form("run", [ui.field("factor", T("factor"), "select", options_from="factors"),
                        ui.field("mode", T("output"), "select", options_from="modes")],
                actions=[ui.action("go", T("upscale"), run=run_upscale, variant="primary")]),
        ui.status(dialog_view, poll=1.5),
    ])
    host.add_button("ai_tools", "upscale", T("upscale"), needs="file", feature=FEATURE, title=T("btn_title"),
                    web_call="CIMUpscale.open()", desktop="upscale_dialog")
    host.add_button("gallery_bulk", "upscale_bulk", T("bulk"), needs="selection", feature=FEATURE,
                    title=T("bulk_title"), web_call="CIMUpscale.open('selection')", desktop="upscale_dialog")


    def recent_view():
        """! @brief Settings -> Upscale: the recent jobs (the model, its weights and run settings
        are on the Upscale card in Settings -> Models)."""
        mine = None if host.is_admin() else _user()
        rows = []
        for x in jobs.list(mine)[:15]:
            t = "{} - {}".format(x["rel"], T("status." + x["status"]))
            if x.get("result") and x["result"] != x["rel"]:
                t += " -> " + x["result"]
            if x.get("error"):
                t += ": " + x["error"]
            rows.append({"text": t, "tone": "danger" if x["status"] == "error" else None})
        return {"list": rows} if rows else {"note": T("none")}
    host.add_panel("upscale_recent", T("recent"), place="settings:" + TAB, feature="settings." + TAB,
                   blocks=[ui.text(T("settings_note"), tone="muted"), ui.status(recent_view, id="recent")])
    host.add_asset("upscale.js")
    host.add_asset("upscale.css", kind="css")
    host.provide_service("upscale", {"submit": jobs.submit, "job": jobs.get, "jobs": jobs.list,
                                     "cancel": jobs.cancel, "run_job": jobs.run})
    log.info("upscale module registered")