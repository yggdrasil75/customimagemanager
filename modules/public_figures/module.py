"""! @file
@brief Public figures: an unnamed face that matches a famous person gets their name as a
suggestion (confirmed in the People tab like every other suggestion; nothing is named
automatically). Off until switched on in Settings > Modules.

What it adds:
  - the "Public figures" step of the person pipeline (people.name_public; the people
    module keeps its place in the default graph, after "Names from tags / description",
    switched off). Faces the user named, marked or edited are never touched; a face must
    be big enough and its best match clear of the runner-up.
  - Settings > Models > Public figures: the gallery of the face identity model in use
    (gallery.py: built from Wikidata, or a prebuilt one downloaded from a URL), its build
    job, its export.
"""
import io
import os

from flask import jsonify, request, send_file

from . import gallery as gl

MANIFEST = {
    "id":              "public_figures",
    "name":            "Public figures",
    "version":         "1.0.2",
    "description":     "Suggest famous people's names for faces that match them (a gallery from Wikidata)",
    "core":            False,
    "default_enabled": False,
    "requires":        ["people", "faces"],
    "after":           ["task_pipeline"],
    "pip":             [],
    "pip_optional":    [],
    "assets":          [],
}

## @brief The step's id (the people module's default person graph names it).
STEP = "people.name_public"
## @brief The person pipeline's id.
PERSON_PID = "person"
_CACHE = {"path": None, "mtime": None, "gallery": None}
CTX = {}


def cached(path):
    """! @brief The gallery in `path`, read once and again only when the file changes."""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        _CACHE.update(path=None, mtime=None, gallery=None)
        return None
    if _CACHE["path"] != path or _CACHE["mtime"] != mtime:
        _CACHE.update(path=path, mtime=mtime, gallery=gl.Gallery.load(path))
    return _CACHE["gallery"]


def step_name_public(items, o, env):
    """! @brief An unnamed face that matches a famous person in the gallery (same face
    model; best match clear of the runner-up): that name as a suggestion."""
    people = CTX["host"].get_service("people") or {}
    unnamed, excluded = people.get("unnamed_faces"), people.get("people_excluded")
    g = CTX["gallery"]()
    if g is None or not len(g) or not callable(unnamed):
        return
    if not g.same_model({**CTX["model"](), "mode": "arcface"}):
        return
    min_sim = 1.0 - float(o.get("max_distance") or 0.45)
    margin = float(o.get("margin") if o.get("margin") is not None else 0.08)
    min_px = float(o.get("min_face") or 64)
    for it in items:
        if it.get("face_mode") != "arcface" or not it.get("face_ids"):
            continue
        if callable(excluded) and excluded(it["rel"]):
            continue
        free, taken = unnamed(it)
        img = it.get("img")
        width = img.shape[1] if img is not None else 0
        for i, _fid in free:
            if i >= len(it.get("face_info") or []) or i >= len(it.get("faces") or []):
                continue
            if width and float(it["faces"][i].get("w") or 0) * width < min_px:
                continue                  # too small for a trustworthy vector
            m = g.match(it["face_info"][i].get("vec"), min_sim=min_sim, margin=margin)
            if m and m["name"] and m["name"].lower() not in taken:
                it["hints"][i] = (m["name"], "public:" + str(m.get("qid") or ""))
                taken.add(m["name"].lower())


def _status(env=None):
    """! @brief Can the step run: a gallery for the face model in use."""
    g = CTX["gallery"]() if CTX.get("gallery") else None
    if g is None or not len(g):
        return {"ok": False, "reason": "no public figures gallery for this face model "
                                       "(Settings > Models > Public figures)"}
    return {"ok": True}


## @brief The step as the task pipeline service takes it.
STEP_DEF = {
    "id": STEP, "label": "Public figures", "run": step_name_public, "status": _status,
    "off_note": "it suggests famous people's names for faces that look like them; it needs a "
                "gallery (Settings > Models > Public figures)",
    "summary": "An unnamed face that matches a famous person (Wikidata's best-known people, in a "
               "gallery built for the face model in use) gets their name as a suggestion.",
    "options": [{"key": "max_distance", "label": "Max cosine distance", "kind": "number",
                 "default": 0.45, "min": 0.1, "max": 0.7},
                {"key": "margin", "label": "Lead over the next best match", "kind": "number",
                 "default": 0.08, "min": 0.0, "max": 0.3,
                 "help": "A face about as close to two famous people is left alone."},
                {"key": "min_face", "label": "Smallest face (pixels wide)", "kind": "number",
                 "default": 64, "min": 24, "max": 512}],
}


def register(host):
    """! @brief The step, the gallery's settings, routes and Settings > Models block."""
    def tr(key, **p):
        """! @brief This module's text."""
        return host.core.t("public_figures." + key, None, **p)

    def faces():
        """! @brief The faces service."""
        return host.get_service("faces") or {}

    def model():
        """! @brief The face identity model in use ({"provider", "recognition", "mode"})."""
        rec = faces().get("recognition_model")
        return {"provider": host.broker.selected_id("embed.faces") or "",
                "recognition": str((rec() if callable(rec) else "") or ""), "mode": "arcface"}

    def path(m=None):
        """! @brief The gallery file of a face model (the one in use by default)."""
        return os.path.join(gl.gallery_dir(host.media_dir), gl.model_tag(m or model()) + ".npz")

    def gallery():
        """! @brief The gallery of the model in use, None when there is none."""
        try:
            return cached(path())
        except ValueError as e:
            host.logger.warning(f"public figures: {e}")
            return None
    CTX.update(host=host, model=model, path=path, gallery=gallery)

    def detect(img):
        """! @brief Face boxes in a reference picture (the detect.faces pick)."""
        return host.request_model("detect.faces")(img) or []

    def embed(img, boxes):
        """! @brief Identity vectors of `boxes` (the faces service, which loads the model)."""
        fs = faces()
        if callable(fs.get("have_identity_embedder")):
            fs["have_identity_embedder"]()
        return fs["embed_faces"](img, boxes)

    svc = host.get_service("task_pipeline")
    if svc:
        svc["register_step"]({**STEP_DEF, "module_id": MANIFEST["id"]})
    else:
        host.logger.info("public figures: no task pipeline module, the person pipeline runs its own steps only")

    host.add_config_key("public_figures_limit", default=20000,
                        validate=lambda v: max(100, min(500000, int(v or 20000))))
    host.add_config_key("public_figures_min_sitelinks", default=30,
                        validate=lambda v: max(1, min(400, int(v or 30))))
    host.add_config_key("public_figures_url", default="", validate=lambda v: str(v or "").strip())
    host.add_settings_field(key="public_figures_limit", label="People in the gallery",
                            kind="number", pane="module", help="The most known first; about 2 KB each.")
    host.add_settings_field(key="public_figures_min_sitelinks", label="How known",
                            kind="number", pane="module",
                            help="Wikipedia language editions with an article on the person, at least.")
    host.add_settings_field(key="public_figures_url", label="Prebuilt gallery URL", kind="text", pane="module",
                            help="An .npz another install exported (Settings > Models > Public figures > "
                                 "Export), for the same face model.")

    def status():
        """! @brief The settings block's view: the gallery of the model in use and the job."""
        m, g, job = model(), gallery(), gl.JOB
        rows = [{"label": tr("ui.model"), "value": gl.model_tag(m)},
                {"label": tr("ui.people"), "value": len(g) if g else 0, "tone": "ok" if g else "muted"}]
        if job["running"] or job["started"]:
            rows.append({"label": tr("ui.job"), "tone": "warn" if job["running"] else "ok",
                         "value": (job["phase"] or tr("ui.finished")) +
                                  f" ({job['added']} / {job['total']}, {job['skipped']} skipped)"})
        if job["error"]:
            rows.append({"label": tr("ui.error"), "value": job["error"], "tone": "danger"})
        view = {"busy": job["running"], "rows": rows, "log": list(job["log"][-20:])}
        if g:
            view["link"] = {"url": "/api/public_figures/export", "label": tr("ui.export")}
        return view

    def api_status():
        """! @brief GET -> {"view"}."""
        return jsonify({"success": True, "view": status()})

    def run_build(_body=None):
        """! @brief Build (or grow) the gallery of the model in use from Wikidata."""
        if not gl._HAVE_CV2:
            return {"success": False, "error": tr("msg.no_opencv")}
        ctx = {"model": model, "path": path, "detect": detect, "embed": embed}
        if not gl.start_build(host.thread_manager, ctx, int(host.config.get("public_figures_limit") or 20000),
                              int(host.config.get("public_figures_min_sitelinks") or 30)):
            return {"success": False, "error": tr("msg.busy")}
        host.core.audit("public_figures_build", f"model={gl.model_tag(model())}")
        return {"success": True, "message": tr("msg.started")}

    def run_stop(_body=None):
        """! @brief Stop a running build (what it has is kept)."""
        gl.JOB["stop"] = True
        return {"success": True, "message": tr("msg.stopping")}

    def run_fetch(_body=None):
        """! @brief Download the prebuilt gallery at the URL setting and keep it under its
        own model's name (it is used while that model is the one in use)."""
        url = str(host.config.get("public_figures_url") or "").strip()
        if not url.startswith(("https://", "http://")):
            return {"success": False, "error": tr("msg.no_url")}
        try:
            g = gl.Gallery.from_bytes(gl._http(url, accept="application/octet-stream", timeout=300))
        except Exception as e:
            return {"success": False, "error": str(e)}
        g.save(path(g.model))
        host.core.audit("public_figures_fetch", f"url={url!r} people={len(g)}")
        note = "" if g.same_model(model()) else " " + tr("msg.other_model", model=gl.model_tag(g.model))
        return {"success": True, "message": tr("msg.fetched", n=len(g)) + note}

    def api_export():
        """! @brief GET: the gallery of the model in use as a file, to share with another install."""
        p = path()
        if not os.path.exists(p):
            return jsonify({"success": False, "error": tr("msg.none")}), 404
        with open(p, "rb") as fh:       # read whole: send_file(p) holds the file open
            data = fh.read()               # until the response closes, and Windows can't
        return send_file(io.BytesIO(data), as_attachment=True,   # replace or delete it meanwhile
                         download_name="public_figures-" + os.path.basename(p),
                         mimetype="application/octet-stream")

    def api_import():
        """! @brief POST the bytes of a gallery file (an export) to keep it."""
        try:
            g = gl.Gallery.from_bytes(request.get_data() or b"")
        except ValueError as e:
            return jsonify({"success": False, "error": str(e)}), 400
        g.save(path(g.model))
        return jsonify({"success": True, "people": len(g), "model": gl.model_tag(g.model)})

    host.add_route("/api/public_figures/status", api_status, admin=True, poll=True)
    host.add_route("/api/public_figures/export", api_export, admin=True)
    host.add_route("/api/public_figures/import", api_import, methods=["POST"], admin=True)
    host.add_settings_section("models", "public_figures", title=tr("ui.title"), text=tr("ui.text"),
                              status_url="/api/public_figures/status", poll=3,
                              actions=[{"id": "public_figures_build", "label": tr("ui.build"),
                                        "run": run_build, "confirm": tr("ui.build_confirm"),
                                        "level": "write"},
                                       {"id": "public_figures_fetch", "label": tr("ui.fetch"),
                                        "run": run_fetch, "level": "write"},
                                       {"id": "public_figures_stop", "label": host.core.t("common.stop", "Stop"),
                                        "run": run_stop, "level": "write"}])