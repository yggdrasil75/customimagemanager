"""! @file
@brief Actions: one list and one run process for everything that is run on a file or a
selection - the AI tools (describe, tag, detect, segment, OCR, pose, barcodes, smart tag,
quality, upscale...), the prompts of the vision LLM and the image tools (posterize, color
filters, adjustments).

Where actions come from:
  * host.register_action(): a module's action (pose, OCR, the core's object detector...);
  * presets of a kind (host.register_action_kind): named settings of a tool a user makes
    in Settings -> Actions - a prompt and where its answer goes (the vision LLM's "prompt"
    kind), "Posterize (4 levels)", "Sepia" (this module's image tools, tools.py);
  * host.register_ai_actions() (the older API): offered the same way.
An action is offered only while what it needs is there: its module on, the services it
`requires` (the prompt kind needs the vision LLM; nothing else does) and the requester's
permission on its feature.

What the front ends get (/api/actions, offered as the client service "action_picker"):
every action as the spec of a declared button
(add_button's: url /api/actions/run with {"action": id} in its body, needs file /
selection, on_done, confirm), so the page and the desktop app run them through the same
runner as any declared button. The editor's Edit tab and the bulk bar show the user's
favorites as one-click buttons, then a picker (group -> action -> Run) with a star to add
or remove the picked one. An admin sets the favorites everyone starts with (Settings ->
Actions); a user who stars or unstars one gets their own list (the per-user setting
actions_favorites, saved through /api/user/settings like any user setting; null goes
back to the admin's).

Running (/api/actions/run, {action, filename}, {action, filenames} or, for a comic archive,
{action, comic, pages}): on the open file
an action's result goes back to the editor (regions, description, tags as suggestions,
flag), or the module's handler answers; on a selection each file's result is written in a
background job (or the module's bulk handler runs); an archive's pages are no files, so what
an action says about them goes into the archive's description and tags.

Older routes kept for API clients: GET /api/ai/actions, POST /api/ai/run (the core
picker's), GET /api/ai_actions, POST /api/bulk_llm, POST /api/run_llm (the vision LLM's
prompt actions, by preset id).
"""

import re
import os
import uuid

from flask import g, jsonify, request, Response

from modules import ui_kit as ui
from . import tools

MANIFEST = {
    "id":          "actions",
    "name":        "Actions",
    "version":     "1.0.3",
    "description": "One list and one run process for every action on a file or a selection: "
                   "the AI tools, the vision LLM's prompts and image tools (posterize, filters), "
                   "with per-user favorites.",
    "core":        False,
    "requires":    [],
    "pip":         [],
    "assets":      [],
}

FEATURE = "ai_tooling"          # the core's: see and run actions (each has its own gate too)
TOOLS_FEATURE = "image_tools"

## @brief The picker's groups, in order (a module's own group comes after, by name).
GROUPS = [("describe", "Description"), ("tags", "Tags"), ("boxes", "Boxes"), ("segment", "Segment"),
          ("ocr", "Text (OCR)"), ("pose", "Pose"), ("flag", "Flag"), ("body", "Body"),
          ("quality", "Quality"), ("analysis", "Analysis"), ("image", "Image tools")]

## @brief The older API's targets (register_ai_actions) as groups.
_TARGET_GROUP = {"description": "describe", "regions": "boxes", "tags": "tags", "segment": "segment",
                 "flag": "flag", "body": "body", "ocr": "ocr", "pose": "pose"}

HOST = None


def tr(key, **params):
    """! @brief This module's text `key` ("actions.<key>" in locales/) in the request's language."""
    return HOST.core.t("actions." + key, None, **params)


def _kid(s):
    return "".join(c if c.isalnum() or c in "_-" else "_" for c in str(s))


# -- presets -------------------------------------------------------------------------
def _clean_presets(v):
    """! @brief Settings -> Actions rows: [{id, name, kind, option, value}], each with an id."""
    if not isinstance(v, list):
        raise ValueError("a list of presets")
    out, seen = [], set()
    for row in v:
        if not isinstance(row, dict) or not str(row.get("kind") or "").strip():
            continue
        pid = str(row.get("id") or "").strip() or uuid.uuid4().hex[:8]
        while pid in seen:
            pid = uuid.uuid4().hex[:8]
        seen.add(pid)
        out.append({"id": pid, "name": str(row.get("name") or "").strip()[:80] or pid,
                    "kind": str(row["kind"]).strip(), "option": str(row.get("option") or "").strip(),
                    "value": "" if row.get("value") is None else str(row.get("value"))[:4000]})
    return out


_ready = False


def _ensure():
    """! @brief The presets and favorites set up once every module registered: at the
    server's startup (on_startup), else on the first use (a test app runs no startup)."""
    global _ready
    if not _ready:
        _ready = True
        try:
            _startup()
        except Exception as e:
            HOST.logger.error(f"actions: setting up presets: {e}")


def presets():
    _ensure()
    return list(HOST.config.get("actions_presets") or [])


def _kind_option(kind, option):
    """! @brief A preset's option, checked against its kind's (the first one when unknown)."""
    opts = kind.get("options")
    opts = opts() if callable(opts) else opts
    if not opts:
        return ""
    values = [o[0] if isinstance(o, (list, tuple)) else o.get("value") for o in opts]
    return option if option in values else values[0]


def _kind_value(kind, value):
    spec = kind.get("value")
    if not spec:
        return ""
    if spec.get("kind") == "number":
        try:
            v = float(value)
        except (TypeError, ValueError):
            return spec.get("default")
        lo, hi = spec.get("min"), spec.get("max")
        v = max(lo, v) if lo is not None else v
        return min(hi, v) if hi is not None else v
    return value if str(value or "").strip() else spec.get("default", "")


# -- the action list ---------------------------------------------------------------------
def _loaded(module_id):
    return HOST.core.module_loaded(module_id) if module_id else True


def _has_services(names):
    return all(HOST.get_service(n) is not None for n in names or ())


def _label(a):
    key = f"{a['module_id']}.actions.{_kid(a['uid'])}" if a.get("module_id") else f"actions.core.{_kid(a['uid'])}"
    return HOST.core.t(key, a["label"])


def all_actions(level="read"):
    """! @brief Every action the requester may use at `level`, available now.
    @return [action dict] (register_action's fields; presets and the older API's too)."""
    out = []
    for a in HOST.actions.values():
        if not _loaded(a["module_id"]) or not _has_services(a["requires"]):
            continue
        if a.get("feature") and not HOST.can(a["feature"], level if a["level"] == "write" else "read"):
            continue
        out.append(dict(a, label=_label(a)))
    for p in presets():
        k = HOST.action_kinds.get(p["kind"])
        if k is None or not _loaded(k["module_id"]) or not _has_services(k["requires"]):
            continue
        if k.get("feature") and not HOST.can(k["feature"], level if k["level"] == "write" else "read"):
            continue
        params = {"option": _kind_option(k, p.get("option")), "value": _kind_value(k, p.get("value")),
                  "name": p["name"]}
        group = k["group"](params) if callable(k["group"]) else k["group"]
        fn = k["file_fn"]
        out.append({"id": "preset." + p["id"], "uid": p["id"], "label": p["name"], "group": group,
                    "file_fn": (lambda fp, bgr, meta, _p, fn=fn, params=params: fn(fp, bgr, meta, params)),
                    "run": None, "bulk": None, "feature": k["feature"], "level": k["level"],
                    "requires": k["requires"], "on_done": k["on_done"], "bulk_on_done": k["bulk_on_done"],
                    "confirm": None, "bulk_confirm": None, "busy": None, "title": None, "when": None,
                    "web_call": None, "bulk_web_call": None, "desktop": None, "favorite": False,
                    "single": True, "multi": True, "order": 500, "module_id": k["module_id"],
                    "kind": p["kind"], "preset": p})
    for grp in HOST.ai_action_groups:                       # the older API
        if not _loaded(grp["module_id"]):
            continue
        feat = grp.get("feature") or FEATURE
        if not HOST.can(feat, level):
            continue
        try:
            acts = list(grp["list"]() or [])
        except Exception as e:
            HOST.logger.error(f"actions: {grp['source']}: {e}")
            acts = []
        for x in acts:
            aid, run = str(x["id"]), grp["run"]
            out.append({"id": f"legacy.{_kid(grp['source'])}.{_kid(aid)}", "uid": aid,
                        "label": x.get("label") or aid,
                        "group": _TARGET_GROUP.get(str(x.get("target") or "description"), str(x.get("target"))),
                        "file_fn": (lambda fp, bgr, meta, _p, run=run, aid=aid: run(aid, fp, bgr, meta)),
                        "run": None, "bulk": None, "feature": feat, "level": "write", "requires": (),
                        "on_done": "apply", "bulk_on_done": "reload", "confirm": None, "bulk_confirm": None,
                        "busy": None, "title": None, "when": None, "web_call": None, "bulk_web_call": None,
                        "desktop": None, "favorite": False, "single": True, "multi": True, "order": 800,
                        "module_id": grp["module_id"]})
    return out


def resolve(aid, level="write"):
    return next((a for a in all_actions(level) if a["id"] == str(aid or "")), None)


# -- favorites ---------------------------------------------------------------------------
def _ids(v):
    """! @brief A favorites list as ids: plain ids or Settings rows ({action: id})."""
    out = []
    for x in v or []:
        i = x.get("action") if isinstance(x, dict) else x
        if i and str(i) not in out:
            out.append(str(i))
    return out


def admin_favorites():
    """! @brief The favorites everyone starts with (Settings -> Actions)."""
    _ensure()
    v = HOST.config.get("actions_favorites")
    if v is None:
        return sorted(a for a, spec in HOST.actions.items() if spec.get("favorite"))
    return _ids(v)


def user_favorites():
    """! @brief The requester's favorites: their own list, else the admin's."""
    v = HOST.user_setting("actions_favorites")
    return _ids(v) if isinstance(v, list) else admin_favorites()


# -- Settings -> Actions: one list (every action, a star each; presets editable) ------
def _kind_text(k, field, default):
    spec = HOST.action_kinds.get(k) or {}
    return HOST.core.t(f"{spec.get('module_id') or 'actions'}.kind_fields.{_kid(k)}.{field}", default)


def list_columns():
    """! @brief The list's columns: name, tool, star on the line; the tool's own option and
    value in the row's panel (the variants follow the row's tool)."""
    opt_v, val_v = {}, {}
    for k, spec in sorted(HOST.action_kinds.items()):
        opts = spec.get("options")
        try:
            opts = opts() if callable(opts) else (opts or [])
        except Exception:
            opts = []
        opts = [[o[0], o[1]] if isinstance(o, (list, tuple)) else [o.get("value"), o.get("label")] for o in opts]
        if opts:
            opt_v[k] = {"label": _kind_text(k, "option", spec.get("option_label") or tr("col.option")),
                        "options": opts, "default": opts[0][0]}
        v = spec.get("value")
        if v:
            shape = {"label": _kind_text(k, "value", v.get("label") or tr("col.value")),
                     "default": "" if v.get("default") is None else v.get("default")}
            if v.get("kind") == "number":
                shape["number"] = {x: v[x] for x in ("min", "max", "step") if v.get(x) is not None}
            elif v.get("kind") == "textarea":
                shape["multiline"] = True
                shape["placeholder"] = _kind_text(k, "placeholder", "")
            val_v[k] = shape
    kinds = [[k, HOST.core.t(f"{spec['module_id'] or 'actions'}.kinds.{_kid(k)}", spec["label"])]
             for k, spec in sorted(HOST.action_kinds.items())]
    return [{"key": "name", "label": tr("col.name"), "width": 2},
            {"key": "kind", "label": tr("col.kind"), "options": kinds, "width": 1.4},
            {"key": "star", "label": tr("col.star"), "type": "star", "width": "40px", "optional": True},
            {"key": "option", "label": tr("col.option"), "detail": True, "by": "kind", "variants": opt_v,
             "optional": True},
            {"key": "value", "label": tr("col.value"), "detail": True, "by": "kind", "variants": val_v,
             "optional": True}]


def list_rows():
    """! @brief The list: the presets (editable), then every other action (locked: only its
    star changes), a star on those everyone starts with."""
    favs = set(admin_favorites())
    rows = [{"id": p["id"], "name": p["name"], "kind": p["kind"], "option": p.get("option", ""),
             "value": p.get("value", ""), "star": f"preset.{p['id']}" in favs}
            for p in presets() if p.get("kind") in HOST.action_kinds]    # its tool's module on
    others = sorted((a for a in all_actions("read") if not a["id"].startswith("preset.")),
                    key=lambda a: (a["group"], a["label"].lower()))
    rows += [{"id": a["id"], "name": a["label"], "kind": "module", "kind_text": _group_label(a["group"]),
              "star": a["id"] in favs, "locked": True} for a in others]
    return rows


def save_list(v):
    """! @brief The edited list taken apart: its presets, and the favorites everyone starts
    with (kept in their order; one not in the list, its module off, stays)."""
    if not isinstance(v, list):
        raise ValueError("a list of actions")
    old = admin_favorites()
    shown, starred, mine = set(), [], []
    for r in v:
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or "").strip()
        # a preset is of a registered tool; any other row is an action of a module
        locked = bool(r.get("locked")) or str(r.get("kind") or "") not in HOST.action_kinds
        if locked and not rid:
            continue
        r = dict(r, locked=locked)
        aid = rid if locked else f"preset.{rid}"
        shown.add(aid)
        if not r.get("locked"):
            mine.append(r)
        if r.get("star") in (True, 1, "1", "true", "True") and rid:
            starred.append(aid)
    # a preset that was there before but is gone now is not starred any more
    shown |= {f"preset.{p['id']}" for p in presets()}
    favs = [i for i in old if i in starred or i not in shown]
    favs += [i for i in starred if i not in favs]
    # presets of a tool whose module is off are not in the list: kept as they are
    off = [p for p in presets() if p.get("kind") not in HOST.action_kinds]
    HOST.set_config("actions_presets", _clean_presets(mine) + off, save=False)
    HOST.set_config("actions_favorites", [{"action": i} for i in favs], save=False)
    return []


# -- what the front ends get ---------------------------------------------------------
def button(a, scope):
    """! @brief An action as a declared button's spec (add_button's fields) for the open
    file ("file") or the selection ("selection"); None when it is not offered there."""
    single = scope == "file"
    runs = bool(a["file_fn"] or a["run"] or a["bulk"]) if single else bool(a["file_fn"] or a["bulk"])
    web_call = a["web_call"] if single else a["bulk_web_call"]
    if not (a["single"] if single else a["multi"]) or not (runs or web_call):
        return None
    b = {"id": f"act_{_kid(a['id'])}_{scope}", "label": a["label"], "title": a.get("title"),
         "busy": a.get("busy"), "needs": scope, "variant": "secondary", "feature": None, "level": "write",
         "on_done": a["on_done"] if single else a["bulk_on_done"],
         "confirm": a.get("confirm") if single else (a.get("bulk_confirm") or None),
         "when": a.get("when") if single else None, "module_id": "actions", "action": a["id"]}
    if web_call:
        b.update(web_call=web_call, opens=a.get("desktop"), url=None)
    else:
        b.update(url="/api/actions/run", body={"action": a["id"]}, chunk=not single and bool(a["bulk"]))
    return b


def on_pages(a):
    """! @brief Can action `a` run on the pages of a comic archive? They are no library files:
    only an answer in words (a description, tags, text) has a place to go."""
    groups = ("describe", "tags") if a.get("preset") else ("describe", "tags", "ocr", "analysis")
    return bool(a["file_fn"]) and a["group"] in groups


def _group_label(gid):
    return HOST.core.t(f"actions.groups.{_kid(gid)}", dict(GROUPS).get(gid, gid.replace("_", " ").title()))


def listing():
    """! @brief /api/actions: groups, actions (each with its file / selection button),
    the requester's favorites and whether they may change them."""
    acts = all_actions("read")
    order = {gid: i for i, (gid, _) in enumerate(GROUPS)}
    acts.sort(key=lambda a: (order.get(a["group"], len(order)), a["group"], a["order"], a["label"].lower()))
    fav = user_favorites()
    known = {a["id"] for a in acts}
    groups = []
    for a in acts:
        if not any(gr["id"] == a["group"] for gr in groups):
            groups.append({"id": a["group"], "label": _group_label(a["group"])})
    # a button only for what the requester may run (the route asks write on both gates)
    may_write = HOST.can(FEATURE, "write")
    runnable = {a["id"] for a in all_actions("write")} if may_write else set()
    return {"success": True, "groups": groups,
            "actions": [{"id": a["id"], "label": a["label"], "group": a["group"], "title": a.get("title"),
                         "starred": a["id"] in fav,
                         "file": button(a, "file") if a["id"] in runnable else None,
                         "selection": button(a, "selection") if a["id"] in runnable else None,
                         "pages": a["id"] in runnable and on_pages(a)} for a in acts],
            "starred": [i for i in fav if i in known],
            # the requester keeps a list of their own (else the admin's applies)
            "own": isinstance(HOST.user_setting("actions_favorites"), list),
            "can_star": may_write}


# -- running -------------------------------------------------------------------------
def _reply(r):
    """! @brief A module handler's reply (dict, str, Response or (Response, status)) as a
    Flask reply."""
    if isinstance(r, (Response, tuple)):
        return r
    if isinstance(r, str):
        return jsonify({"success": True, "message": r})
    return jsonify(r if isinstance(r, dict) else {"success": True})


def _decode(fp):
    core = HOST.core
    img = core.read_image(fp)
    if img is None:
        raise RuntimeError(core.t("errors.decode_failed", "Decode failed"))
    return core.to_bgr(img), core.read_metadata(fp)


def _tagging():
    """! @brief The tagging feature when the requester may edit tags (an action's tags go
    in as suggestions), else None. Checked in the request: a job runs without one."""
    return HOST.feature_api("tagging") if HOST.can("tagging", "write") else None


def run_one(a, fp):
    """! @brief An action's file_fn on one file: its result, the editor's fields."""
    bgr, meta = _decode(fp)
    return a["file_fn"](fp, bgr, meta, {}) or {}


def write_result(fp, res, tagging):
    """! @brief One file's result into the file (the selection's runs): regions added, the
    description appended, the flag set, tags as suggestions. A result that says it was
    `written` already (the action stored it itself) adds nothing."""
    core = HOST.core
    if res.get("success") is False:
        raise RuntimeError(res.get("error") or "failed")
    if res.get("written"):
        return
    add = {"regions": res["regions"]} if res.get("regions") else {}
    bx = HOST.get_service("boxes")
    if add and bx is not None:
        # through the boxes service: a box over an existing region fills it
        bx.add_classes([r["class_name"] for r in add["regions"] if r.get("class_name")])
        bres = bx.add(fp, add["regions"])
        if not bres.get("success"):
            raise RuntimeError(bres.get("error") or "box write failed")
        add = {}
    if add or res.get("flag"):
        upd = core.update_file(fp, add=add, set={"flag": res["flag"]} if res.get("flag") else None,
                               meta=core.read_metadata(fp))
        if not upd.get("success"):
            raise RuntimeError(upd.get("error") or "write failed")
    if str(res.get("description") or "").strip():
        ds = getattr(HOST.get_service("metadata"), "description", None)
        dres = ds.append(core.rel(fp), res["description"]) if ds is not None else \
            {"success": False, "error": "the metadata module is off"}
        if not dres.get("success"):
            raise RuntimeError(dres.get("error") or "description write failed")
    if res.get("tags") and tagging is not None:
        tres = tagging.add(core.rel(fp), res["tags"], confirmed=False)
        if not tres.get("success"):
            raise RuntimeError(tres.get("error") or "tag write failed")


def _err_text(e):
    """! @brief A failure's text for the user: a service that can't be reached (the vision
    LLM's server, a model server) says so instead of the HTTP library's dump."""
    try:
        import requests
        if isinstance(e, (requests.exceptions.ConnectionError, requests.exceptions.Timeout)):
            req = getattr(e, "request", None)
            where = getattr(req, "url", None) or ""
            if not where:
                m = re.search(r"host='([^']+)', port=(\d+)", str(e))
                where = f"{m.group(1)}:{m.group(2)}" if m else ""
            else:
                where = re.sub(r"^(\w+://[^/]+).*$", r"\1", where)
            return tr("msg.unreachable", where=where or "?")
    except ImportError:
        pass
    return str(e)


def _guarded(a, fn, body):
    """! @brief Run a module's own handler; an exception is a failure reply, not a 500."""
    try:
        return _reply(fn(body))
    except Exception as e:
        HOST.logger.error(f"action {a['id']}: {e}")
        return jsonify({"success": False, "error": _err_text(e)})


def run_pages(a, rel, wanted):
    """! @brief Run an action on pages of a comic archive; what it says goes, page by page, into
    the archive's description and its tags (as suggestions), written once at the end.
    @param rel     the archive.
    @param wanted  page numbers from 0 (None: every page)."""
    core = HOST.core
    items, _missing = core.resolve_bulk([rel])
    comics = HOST.get_service("comic_pages")
    book = comics["archive"](rel) if items and comics else None
    if not on_pages(a) or book is None:
        return jsonify({"success": False, "error": tr("msg.no_pages")})
    fp, (count, read) = items[0][1], book
    pages = [n for n in range(count) if wanted is None or n in wanted]
    if not pages:
        return jsonify({"success": False, "error": tr("msg.no_pages")})
    names = {n: tr("msg.page", n=n + 1) for n in pages}
    tagging, meta, found, left = _tagging(), core.read_metadata(fp), {}, set(pages)

    def store():
        """! @brief Write what every page gave into the archive."""
        said = [(n, str(found[n].get("description") or "").strip()) for n in sorted(found)]
        tags = [t for n in sorted(found) for t in found[n].get("tags") or []]
        write_result(fp, {"description": "\n\n".join(f"{names[n]}: {t}" for n, t in said if t),
                          "tags": list(dict.fromkeys(tags))}, tagging)

    def work(item, job):
        """! @brief One page; the last one stores them all."""
        n = item[1]
        try:
            bgr = read(n)
            if bgr is None:
                raise RuntimeError(core.t("errors.decode_failed", "Decode failed"))
            res = a["file_fn"](fp, bgr, meta, {}) or {}
            if res.get("success") is False:
                raise RuntimeError(res.get("error") or "failed")
            found[n] = res
        except Exception as e:
            raise RuntimeError(_err_text(e)) from e
        finally:
            left.discard(n)
            if not left and found:
                store()
        return True
    res = core.bulk_reply(core.run_bulk(a["label"], [(names[n], n) for n in pages], work,
                                        audit_action="action_run", source="actions"))
    if not res.get("background"):
        notes = [str(r.get("description") or r.get("note") or ", ".join(r.get("tags") or []))
                 for r in found.values()]
        res["message"] = "\n".join(x for x in notes if x) or (None if res["errors"] else tr("msg.nothing"))
    return jsonify(res)


def run(body):
    """! @brief POST /api/actions/run: {action, filename} (the open file), {action,
    filenames} (a selection) or {action, comic, pages} (a comic archive: these pages,
    counted from 0, or all)."""
    core = HOST.core
    a = resolve(body.get("action"), "write")
    if a is None:
        return jsonify({"success": False, "error": tr("msg.unknown")})
    if body.get("comic"):
        return run_pages(a, str(body["comic"]), body.get("pages"))
    bulk = "filenames" in body
    files = body.get("filenames") or ([body["filename"]] if body.get("filename") else [])
    if not files:
        return jsonify({"success": False, "error": core.t("errors.no_file", "No file.")})
    if not bulk:
        if a["run"] is not None:
            return _guarded(a, a["run"], body)
        if a["file_fn"] is None:                        # a selection handler only
            return _guarded(a, a["bulk"], {**body, "filenames": files})
        items, missing = core.resolve_bulk(files[:1])
        if not items:
            return jsonify({"success": False, "error": core.t("errors.file_not_found", "File not found.")})
        fn, fp = items[0]
        try:
            res = run_one(a, fp)
        except Exception as e:
            HOST.logger.error(f"action {a['id']} {fn}: {e}")
            return jsonify({"success": False, "error": f"{fn}: {_err_text(e)}"})
        if res.get("success") is False:
            return jsonify(res)
        tagging = _tagging()
        if res.get("tags") and tagging is not None and not res.get("written"):
            # stored here as suggestions, so every front end shows them
            tres = tagging.add(core.rel(fp), res["tags"], confirmed=False)
            if not tres.get("success"):
                return jsonify({"success": False, "error": f"{fn}: {tres.get('error') or 'tag write failed'}"})
        res.pop("written", None)
        return jsonify({"success": True, **res})
    # a selection
    if a["bulk"] is not None:
        return _guarded(a, a["bulk"], body)
    if a["file_fn"] is None:
        return jsonify({"success": False, "error": tr("msg.no_bulk")})
    items, missing = core.resolve_bulk(files)
    errors = [f"{fn}: not found" for fn in missing]
    tagging = _tagging()

    def work(item, job):
        fn, fp = item
        try:
            res = run_one(a, fp)
        except Exception as e:
            raise RuntimeError(_err_text(e)) from e
        write_result(fp, res, tagging)
        return True
    return jsonify(core.bulk_reply(core.run_bulk(f"{a['label']}", items, work,
                                                 audit_action="action_run", errors=errors,
                                                 source="actions")))


# -- the image tools -------------------------------------------------------------------
def _tool_fn(op, writer, label_of):
    def fn(fp, bgr, meta, params):
        why = writer.check(fp)
        if why:
            return {"success": False, "error": why}
        rgb = HOST.core.read_image(fp)
        if rgb is None:
            return {"success": False, "error": HOST.core.t("errors.decode_failed", "Decode failed")}
        out = tools.run_op(op, rgb, params)
        res = writer.store(fp, out, label_of(params))
        if not res.get("success"):
            return res
        return {"written": True, "note": res.get("message"), "message": res.get("message"),
                "refresh": True}
    return fn


def register(host):
    global HOST
    HOST = host
    host.register_feature(TOOLS_FEATURE, "Image tools (posterize, color filters...): change pictures",
                          section="ai_tooling", section_label="AI Tooling", default="write",
                          role_defaults={"viewer": "block"})
    host.add_settings_tab("actions", "Actions", admin_only=True)

    # presets (the vision LLM's prompts were its "oai_actions": taken over once, below)
    host.add_config_key("actions_presets", default=None,
                        validate=lambda v: _clean_presets(v), tab="actions")
    host.add_config_key("actions_offered", default=[], tab="actions",
                        validate=lambda v: [str(x) for x in v] if isinstance(v, list) else [])
    host.add_config_key("actions_favorites", default=None, tab="actions",
                        validate=lambda v: [{"action": i} for i in _ids(v)])
    host.add_config_key("actions_fav_offered", default=[], tab="actions",
                        validate=lambda v: [str(x) for x in v] if isinstance(v, list) else [])
    host.add_config_key("actions_tool_output", default="version", tab="actions",
                        validate=lambda v: v if v in ("version", "copy") else "version")
    # the vision LLM's own list before this module, read once (not saved again)
    host.add_config_key("oai_actions", default=None, save=False)
    host.add_config_key("oai_actions_offered", default=None, save=False)

    # Settings -> Actions: one list, the presets and the favorites taken apart on save
    host.add_config_key("actions_list", default=[], save=False, validate=save_list, tab="actions")
    host.add_settings_field(key="actions_list", label="Actions", kind="rows", pane="actions",
                            help="Every action. The star: a favorite everyone starts with (a one-click "
                                 "button in the Edit tab and the bulk bar; a user who stars their own "
                                 "keeps their list). Add a preset to make a named setting of a tool: a "
                                 "prompt (needs the vision LLM module) or an image tool; the arrow "
                                 "opens what that tool takes. Actions from modules can only be starred.",
                            columns=list_columns, value=list_rows)
    host.add_settings_field(key="actions_tool_output", label="Image tool results", kind="select",
                            pane="actions",
                            options=[{"value": "version", "label": "A new version of the file (Versions tab)"},
                                     {"value": "copy", "label": "A copy beside the original"}],
                            help="Without the revisions module a result is always a copy.")

    def _valid_favs(v):
        if v is None:
            return None
        if not isinstance(v, list):
            raise ValueError("a list of action ids")
        return _ids(v)[:200]
    host.add_user_setting("actions_favorites", label="Favorite actions", kind="text", default=None,
                          validate=_valid_favs, feature=FEATURE, listed=False)

    # the image tools: preset kinds
    writer = tools.Writer(host, tr)
    for kind, (op, opts, opt_label, value) in tools.KINDS.items():
        defaults = [{"id": i, "name": n, "option": o, "value": v} for k, i, n, o, v in tools.DEFAULTS if k == kind]
        host.register_action_kind(kind, {"posterize": "Posterize", "color": "Color filter", "adjust": "Adjust",
                                         "blur": "Blur", "sharpen": "Sharpen", "auto": "Auto fix"}[kind],
                                  group="image", file_fn=_tool_fn(op, writer, lambda p: p.get("name") or kind),
                                  options=opts, option_label=opt_label, value=value,
                                  feature=TOOLS_FEATURE, on_done="refile",
                                  defaults=defaults)

    # -- routes ------------------------------------------------------------------
    host.add_route("/api/actions", lambda: jsonify(listing()), endpoint="actions_list", feature=FEATURE)
    host.add_route("/api/actions/run", lambda: run(request.get_json(silent=True) or {}), methods=["POST"],
                   endpoint="actions_run", feature=FEATURE, level="write")

    # the routes of the core picker and of the vision LLM before this module
    def legacy_groups():
        out = {}
        for a in all_actions("read"):
            if button(a, "file") is None:
                continue
            out.setdefault(a["group"], []).append({"id": a["id"], "label": a["label"]})
        return [{"target": gid, "label": _group_label(gid), "actions": acts} for gid, acts in out.items()]
    host.add_route("/api/ai/actions", lambda: jsonify({"success": True, "groups": legacy_groups()}),
                   endpoint="actions_legacy_list", feature=FEATURE)
    host.add_route("/api/ai/run", lambda: run(request.get_json(silent=True) or {}), methods=["POST"],
                   endpoint="actions_legacy_run", feature=FEATURE, level="write")

    def _prompt_presets():
        return [{"id": p["id"], "name": p["name"], "prompt": p.get("value", ""),
                 "target": p.get("option") or "description"} for p in presets() if p["kind"] == "prompt"]
    host.add_route("/api/ai_actions", lambda: jsonify({"success": True, "actions": _prompt_presets()}),
                   endpoint="actions_legacy_prompts", feature=FEATURE)

    def bulk_llm():
        d = request.get_json(silent=True) or {}
        return run({"action": "preset." + str(d.get("action_id") or ""), "filenames": d.get("filenames") or []})

    def run_llm():
        d = request.get_json(silent=True) or {}
        return run({"action": "preset." + str(d.get("action_id") or ""), "filename": d.get("filename") or ""})
    host.add_route("/api/bulk_llm", bulk_llm, methods=["POST"], endpoint="actions_legacy_bulk",
                   feature=FEATURE, level="write")
    host.add_route("/api/run_llm", run_llm, methods=["POST"], endpoint="actions_legacy_one",
                   feature=FEATURE, level="write")

    host.provide_service("actions", {"list": all_actions, "resolve": resolve, "favorites": user_favorites})
    # what front ends do with the actions: the page's side is actions.js; the desktop app
    # (desktop/actions_bar.py) reads the list, runs through the specs and saves the favorites setting
    host.offer_client_service("action_picker", feature=FEATURE, list_url="/api/actions",
                              setting="actions_favorites", script="actions.js")
    host.add_asset("actions.js")
    host.on_startup(_startup)


def _startup():
    """! @brief Once every module registered: take the vision LLM's old list over, offer
    each kind's default presets once, and the favorites modules suggest once."""
    global _ready
    _ready = True
    host = HOST
    saved = host.config.get("actions_presets")
    offered = list(host.config.get("actions_offered") or [])
    changed = False
    if saved is None:
        saved, changed = [], True
        old = host.config.get("oai_actions")
        if isinstance(old, list):
            for a in old:
                if isinstance(a, dict) and a.get("id") is not None:
                    saved.append({"id": str(a["id"]), "name": a.get("name") or str(a["id"]), "kind": "prompt",
                                  "option": a.get("target") or "description", "value": a.get("prompt") or ""})
            # the user had the vision LLM's defaults offered already
            k = host.action_kinds.get("prompt")
            offered += [f"prompt:{d['id']}" for d in (k or {}).get("defaults", [])]
            offered += [f"prompt:{i}" for i in (host.config.get("oai_actions_offered") or [])]
    ids = {p["id"] for p in saved}
    for kind, spec in host.action_kinds.items():
        for d in spec.get("defaults") or []:
            key = f"{kind}:{d['id']}"
            if key in offered:
                continue
            offered.append(key)
            pid = str(d["id"]) if str(d["id"]) not in ids else f"{kind}-{d['id']}"
            ids.add(pid)
            saved.append({"id": pid, "name": d.get("name") or pid, "kind": kind,
                          "option": d.get("option") or "", "value": "" if d.get("value") is None else str(d["value"])})
            changed = True
    if changed or offered != list(host.config.get("actions_offered") or []):
        host.set_config("actions_presets", _clean_presets(saved), save=False)
        host.set_config("actions_offered", list(dict.fromkeys(offered)), save=False)
    # favorites: the ones modules suggest, offered once (an admin's removal sticks)
    favs = host.config.get("actions_favorites")
    fav_offered = list(host.config.get("actions_fav_offered") or [])
    suggested = sorted(a for a, spec in host.actions.items() if spec.get("favorite"))
    new = [a for a in suggested if a not in fav_offered]
    if favs is None or new:
        cur = _ids(favs) if favs is not None else []
        host.set_config("actions_favorites", [{"action": i} for i in cur + [a for a in new if a not in cur]],
                        save=False)
        host.set_config("actions_fav_offered", fav_offered + new, save=False)
        changed = True
    if changed:
        host.save_config()