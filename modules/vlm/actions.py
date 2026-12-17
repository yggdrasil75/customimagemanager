"""! @file
@brief The "prompt" action kind: a named prompt the vision LLM answers about a picture,
and where the answer goes (its target). Presets of it are made in Settings -> Actions
(the actions module keeps the list, runs them on a file or a selection and writes the
results); this file only asks the model, in the shape the target needs:
description (text), tags (a list, added as suggestions), regions (boxes, unconfirmed),
flag (the review queue), body (person record fields via the people module), or any
target another module registered with host.register_action_target ("segment":
segmentation's, "ocr": the OCR module's).
"""

from . import client

HOST = None


def tr(key, **params):
    """! @brief This module's text `key` ("vlm.<key>" in locales/) in the request's language."""
    return HOST.core.t("vlm." + key, None, **params)


## @brief The presets offered once (Settings -> Actions): id, name, prompt, target.
DEFAULT_ACTIONS = [
    {"id": "1", "name": "Describe Scene", "prompt": "Describe the overall scene, lighting, and composition in a detailed paragraph.", "target": "description"},
    {"id": "2", "name": "Describe Clothes", "prompt": "Focus entirely on the subject's clothing, style, and accessories.", "target": "description"},
    {"id": "3", "name": "Booru Tags", "prompt": "Generate a comma-separated list of Danbooru-style tags for the subjects and scene.", "target": "tags"},
    {"id": "4", "name": "Box Objects", "prompt": "Identify the main objects in the image and draw bounding boxes around them.", "target": "regions"},
    {"id": "5", "name": "Flag if bad", "prompt": "Assess this image: is it blurry, corrupted, a duplicate-looking screenshot, or otherwise low quality?", "target": "flag"},
    {"id": "6", "name": "Natural Tags", "prompt": "List concise lowercase tags describing the subjects, setting, style, mood and notable details of this image. Respond ONLY as a comma-separated list.", "target": "tags"},
]

## @brief The targets a prompt can have, and the actions picker's group of each.
TARGETS = ("description", "tags", "regions", "segment", "flag", "body")
GROUP_OF = {"description": "describe", "tags": "tags", "regions": "boxes", "segment": "segment",
            "flag": "flag", "body": "body", "ocr": "ocr"}


def target_options():
    """! @brief [[target, label]] for the preset's Option: the fixed ones, then every target
    another module registered."""
    names = list(TARGETS) + sorted(t for t in HOST.action_targets if t not in TARGETS)
    return [[t, HOST.core.t("vlm.ui.target." + t, t.title())] for t in names]


def group_of(params):
    t = params.get("option") or "description"
    return GROUP_OF.get(t, t)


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


def run_prompt(fp, bgr, meta, params):
    """! @brief The prompt kind's file_fn: ask the model about one picture.
    @return the editor's fields: {description} | {tags} | {regions} | {flag, note}; a
            target that stores its own answer (flag, body, another module's) says
            `written` so a selection's run does not store it twice."""
    c = HOST.core
    if not (HOST.config.get("oai_endpoint") and HOST.config.get("oai_model")):
        return {"success": False, "error": tr("msg.not_configured")}
    t = params.get("option") or "description"
    prompt = str(params.get("value") or "")
    action = {"prompt": prompt, "target": t, "name": params.get("name")}
    if t == "flag":
        res = client.call(prompt + '\n\nRespond ONLY as JSON: {"delete": true|false, "reason": "short reason"}',
                          bgr, "json") or {}
        delete, reason = bool(res.get("delete")), str(res.get("reason", ""))[:300]
        c.update_file(fp, set={"flag": {"delete": delete, "reason": reason}}, meta=meta or c.read_metadata(fp))
        return {"flag": {"delete": delete, "reason": reason}, "written": True,
                "note": tr("ui.flagged", reason=reason) if delete else tr("ui.keep")}
    if t == "tags":
        # nothing to ask for while tagging is off: the tags would go nowhere
        if HOST.get_service("tagging") is None:
            return {"tags": [], "note": tr("msg.tagging_off")}
        return {"tags": client.call(prompt, bgr, "tags") or []}
    if t == "body":
        apply_body(c.rel(fp), bgr, action)
        return {"written": True, "note": tr("ui.body_done")}
    handler = HOST.action_targets.get(t)
    if handler:                      # another module's target (segmentation: "segment")
        res = handler(fp, bgr, meta, action)
        return {"regions": res if isinstance(res, list) else [], "written": True}
    if t == "regions":
        bx = HOST.get_service("boxes")
        if bx is None:
            return {"regions": [], "note": tr("msg.boxes_off")}
        boxes = _boxes(prompt, bgr)
        bx.add_classes([b["class_name"] for b in boxes if b.get("class_name")])
        return {"regions": boxes}
    return {"description": (client.call(prompt, bgr, "text") or "").strip()}
