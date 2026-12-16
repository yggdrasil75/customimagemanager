"""! @file
@brief AI actions - named prompts the user runs against an image (or many).
======================================================================
Each action is {id, name, prompt, target}; the target decides how the
model's answer lands in the file: description (append), regions (boxes,
unconfirmed), flag (review queue), body (person record fields via the people
module), or any target another module registered with
host.register_action_target: "tags" is the tagging module's (added as
suggestions; skipped while it is off), "segment" segmentation's.
"""
import os
import threading
from concurrent.futures import ThreadPoolExecutor

from flask import request, jsonify

from . import client

HOST = None


def tr(key, **params):
    """! @brief This module's text `key` ("vlm.<key>" in locales/) in the request's language."""
    return HOST.core.t("vlm." + key, None, **params)

DEFAULT_ACTIONS = [
    {"id": "1", "name": "Describe Scene", "prompt": "Describe the overall scene, lighting, and composition in a detailed paragraph.", "target": "description"},
    {"id": "2", "name": "Describe Clothes", "prompt": "Focus entirely on the subject's clothing, style, and accessories.", "target": "description"},
    {"id": "3", "name": "Booru Tags", "prompt": "Generate a comma-separated list of Danbooru-style tags for the subjects and scene.", "target": "tags"},
    {"id": "4", "name": "Box Objects", "prompt": "Identify the main objects in the image and draw bounding boxes around them.", "target": "regions"},
    {"id": "5", "name": "Flag if bad", "prompt": "Assess this image: is it blurry, corrupted, a duplicate-looking screenshot, or otherwise low quality?", "target": "flag"},
    {"id": "6", "name": "Natural Tags", "prompt": "List concise lowercase tags describing the subjects, setting, style, mood and notable details of this image. Respond ONLY as a comma-separated list.", "target": "tags"},
]

## @brief Defaults added after the first release: offered once to a saved action list
## (oai_actions_offered records which), so deleting one sticks.
LATER_DEFAULTS = ("6",)


def offer_new_defaults(saved, offered):
    """! @brief (actions, offered) with each LATER_DEFAULTS action not yet offered appended,
    unless the list already holds that id."""
    actions, offered = list(saved), list(offered)
    ids = {str(a.get("id")) for a in actions if isinstance(a, dict)}
    for d in DEFAULT_ACTIONS:
        if d["id"] in LATER_DEFAULTS and d["id"] not in offered:
            offered.append(d["id"])
            if d["id"] not in ids:
                actions.append(dict(d))
    return actions, offered


def all_actions():
    """! @brief The user's action list (editable in the module tab)."""
    return list(HOST.config.get("oai_actions", []) or [])


def _action(action_id):
    return next((a for a in all_actions() if str(a["id"]) == str(action_id)), None)


def apply_body(rel, bgr, action):
    """! @brief Fill the fixed body-description slots for each identified person in an
    image (people module's BODY_FIELDS) from one JSON answer."""
    people = HOST.get_service("people")
    if not people:
        return True
    clusters = people["clusters_in_image"](rel)
    if not clusters:
        return True
    fields = ", ".join(people["BODY_FIELDS"])
    prompt = (action.get("prompt", "") +
              f"\n\nDescribe the person. Respond ONLY as JSON with these keys: {fields}. "
              "Use a short phrase per key, empty string if unknown.")
    res = client.call(prompt, bgr, "json") or {}
    for cid in clusters:
        for key in people["BODY_FIELDS"]:
            val = str(res.get(key, "")).strip()
            if val:
                people["store_person_field"](cid, "body", key, val)
    return True


def _boxes(prompt, bgr):
    """! @brief The model's boxes for `prompt`, unconfirmed."""
    return [{**b, "confirmed": False} for b in
            (client.call(prompt + "\n\nReturn bounding boxes normalised 0..1.", bgr, "boxes") or [])]


def apply(fp, action):
    """! @brief Run one action against a file and merge the result into its metadata.
    Regions go through the boxes service (an overlapping box fills the existing region);
    while that module is off none are written (logged) and [] is returned.
    @return the regions found (list), or True/False."""
    c = HOST.core
    target = action.get("target", "description")
    prompt = action.get("prompt", "")
    img = c.read_image(fp)
    if img is None:
        return False
    bgr = c.to_bgr(img)
    meta = c.read_metadata(fp)
    if target == "flag":
        res = client.call(prompt + '\n\nRespond ONLY as JSON: {"delete": true|false, "reason": "short reason"}',
                          bgr, "json") or {}
        delete = bool(res.get("delete"))
        c.update_file(fp, set={"flag": {"delete": delete, "reason": str(res.get("reason", ""))[:300]}},
                      meta=meta)
        return True
    if target == "body":
        return apply_body(c.rel(fp), bgr, action)
    handler = HOST.action_targets.get(target)
    if handler:                      # another module's target (segmentation: "segment")
        return handler(fp, bgr, meta, action)
    if target == "regions":
        bx = HOST.get_service("boxes")
        if bx is None:
            HOST.logger.info(f"vlm: {fp}: the boxes module is off, no regions written")
            return []
        new = _boxes(prompt, bgr)
        if new:
            bx.add_classes([n["class_name"] for n in new if n.get("class_name")])
            bx.add(fp, new)
        return new
    if target == "tags":             # the tagging module's target; it is off: no tags
        return False
    text = (client.call(prompt, bgr, "text") or "").strip()     # description
    if text:
        # the description is the metadata module's: a new paragraph, once
        HOST.get_service("metadata").description.append(fp, text)
    return text


def run_one(action, fp, bgr, meta=None):
    """! @brief Run one action on one decoded image; return the editor-apply dict
    ({regions} | {tags} | {description} | {flag}) - the core AI picker's
    contract. Nothing is written except the flag (it lives in the sidecar,
    not the editor's autosave)."""
    c = HOST.core
    t = action["target"]
    if t == "flag":
        res = client.call(action["prompt"] + '\n\nRespond ONLY as JSON: {"delete": true|false, "reason": "short reason"}',
                          bgr, "json") or {}
        delete, reason = bool(res.get("delete")), str(res.get("reason", ""))[:300]
        meta = meta or c.read_metadata(fp)
        c.update_file(fp, set={"flag": {"delete": delete, "reason": reason}}, meta=meta)
        return {"flag": {"delete": delete, "reason": reason},
                "note": tr("ui.flagged", reason=reason) if delete else tr("ui.keep")}
    if t == "tags":
        # handed to the editor (cim:ai-result), where the tagging module adds them as
        # suggestions as the user; nothing to ask for while tagging is off
        if HOST.get_service("tagging") is None:
            return {"tags": []}
        return {"tags": client.call(action["prompt"], bgr, "tags") or []}
    if t == "body" or t in HOST.action_targets:
        res = apply(fp, action)
        return {"regions": res if isinstance(res, list) else []}
    if t == "regions":
        bx = HOST.get_service("boxes")
        if bx is None:
            return {"regions": [], "note": tr("msg.boxes_off")}
        boxes = _boxes(action["prompt"], bgr)
        bx.add_classes([b["class_name"] for b in boxes if b.get("class_name")])
        return {"regions": boxes}
    return {"description": client.call(action["prompt"], bgr, "text") or ""}


def picker_run(action_id, fp, bgr, meta):
    """! @brief host.register_ai_actions run_fn: the "Vision LLM" class."""
    action = _action(action_id)
    if not action:
        raise RuntimeError("Unknown AI action.")
    return run_one(action, fp, bgr, meta)


# -- routes --------------------------------------------------------------------
def run_llm():
    """! @brief Run one action on one file and return the raw result for the editor to
    apply live (it is NOT written here; the editor's autosave does that).
    For API clients; the editor uses /api/ai/run, the bulk / comic bars /api/bulk_llm."""
    c = HOST.core
    fp = HOST.safe_path(HOST.media_dir, request.json.get("filename", ""))
    action = _action(request.json.get("action_id", ""))
    if not fp or not os.path.exists(fp):
        return jsonify({"success": False, "error": HOST.core.t("errors.file_not_found", None)})
    if not action:
        return jsonify({"success": False, "error": tr("msg.unknown_action")})
    try:
        img = c.read_image(fp)
        if img is None:
            raise RuntimeError("Decode failed")
        res = run_one(action, fp, c.to_bgr(img))
        if "flag" in res:
            return jsonify({"success": True, "target": "flag", **res["flag"]})
        if "regions" in res:
            return jsonify({"success": True, "target": "regions", "regions": res["regions"]})
        if "tags" in res:
            return jsonify({"success": True, "target": "tags", "tags": res["tags"]})
        return jsonify({"success": True, "target": "description", "description": res.get("description", "")})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


def bulk_llm():
    """! @brief Run an action on many files, writing the result into each."""
    return bulk_llm_body(request.json or {})


def bulk_llm_body(d):
    """! @brief bulk_llm on a body {filenames, action_id} (the declared Run AI button too)."""
    filenames = d.get("filenames", [])
    action = _action(d.get("action_id", ""))
    if not action:
        return jsonify({"success": False, "error": tr("msg.unknown_action")})
    # the "tags" target writes through the tagging service on the worker threads:
    # check here, in the request, that the requester may edit tags
    if action.get("target") == "tags" and HOST.feature_api("tagging") is not None \
            and not HOST.can("tagging", "write"):
        return jsonify({"success": False, "error": tr("msg.tags_not_permitted")}), 403
    done, applied, errors = 0, 0, []
    total = len(filenames)
    lock = threading.Lock()

    def one(fn):
        nonlocal done, applied
        fp = HOST.safe_path(HOST.media_dir, fn)
        if not fp or not os.path.exists(fp):
            with lock: errors.append(fn)
            return
        try:
            hit = apply(fp, action)
            with lock:
                applied += 1 if hit else 0
                done += 1
                HOST.set_status(f"AI ({action.get('name', 'action')}): {done}/{total}")
        except Exception as e:
            with lock: errors.append(fn)
            HOST.logger.error(f"bulk_llm {fn}: {e}")

    # as many files at once as the endpoint takes requests (oai_concurrency)
    workers = max(1, min(len(filenames) or 1, client._int(HOST.config.get("oai_concurrency"), 1)))
    if workers == 1:
        for fn in filenames:
            one(fn)
    else:
        ex = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ai-bulk")
        try:
            list(ex.map(one, filenames))
        finally:
            release = getattr(getattr(HOST, "core", None), "db_release_pool", None)
            if release:
                release(ex, workers)
            ex.shutdown(wait=True)
    HOST.set_status("Ready.")
    out = {"success": True, "done": done, "applied": applied, "errors": errors,
           "message": HOST.core.t("vlm.ui.applied", None, name=action.get("name") or action.get("id"),
                                  applied=applied, done=done, what=HOST.core.t("vlm.ui.images_word", None),
                                  errors=HOST.core.t("vlm.ui.errors", None, n=len(errors)) if errors else "")}
    if action.get("target") == "regions" and HOST.get_service("boxes") is None:
        out["note"] = tr("msg.boxes_off")
    return jsonify(out)