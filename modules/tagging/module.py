"""! @file
@brief Tagging module: the only module that knows what a tag is.

A tag is "<namespace>:<seg>[|<seg>...]" (tags.py). In files it is a node of the mwg-kw
keyword tree ([namespace] + segments, Applied = confirmed; a suggestion is Applied
False), read and written as XMP properties through the metadata service (keywords.py);
the metadata modules keep every copy of them in step. See README.md.

Owns: the `tagging` service and feature (service.py), the file_tags mirror and
tag_defs tables, the search tokens tag: -tag: tagpath: -tagpath: and
is:tagged / is:untagged / is:tagunconfirmed, free-text matching, the Review queue
"tag", a file enricher (tags, unconfirmed_tags, tag_suggestions), the sort key
tagcount, the editor tag box / bulk tag / tile badge / AI results on the web page
(static/tagging.js) and a declared controls panel for the desktop app, the tag
browser (browser.py, static/tag_browser.js), Settings -> Tags (settings.py) and the
AI action target "tags".
"""

import os
import threading

from flask import g, has_request_context, jsonify, request

from modules import ui_kit as ui

from . import browser, service, settings
from . import tags as T

MANIFEST = {
    "id":          "tagging",
    "name":        "Tags",
    "version":     "1.2.0",
    "description": "Tags with namespaces and hierarchies, kept in each file's mwg-kw keyword tree: "
                   "the tag box, bulk tagging, suggestions, tag search, the tag browser and Settings -> Tags.",
    "core":        False,
    "requires":    ["metadata"],
    "pip":         [],
    "assets":      ["tagging.js", "tagging.css", "tag_browser.js", "tag_browser.css"],
}

## @property FEATURE
# The permission: read = see tags, write = edit them (replaces the core annot.tags).
FEATURE = "tagging"
## @property _SUGGEST_MAX
# Most autocomplete entries one request returns.
_SUGGEST_MAX = 50


def _unquote(value):
    """! @brief A search token's value without its quotes."""
    return str(value or "").strip().strip('"').strip()


def register(host):
    """! @brief Wire the tagging module into the app."""
    core = host.core
    svc = service.Tagging(host)

    def tr(key, **params):
        """! @brief This module's text `key` ("tagging.<key>" in locales/) in the request's language."""
        return core.t("tagging." + key, None, **params)

    # -- tables + settings ------------------------------------------------------------------
    host.add_table(service.DDL_FILE_TAGS, kind="mirrored")   # rebuilt from each file's keyword tree
    host.add_table(service.DDL_TAG_DEFS, kind="state")       # definitions exist only in the DB
    settings.register(host, svc, tr)

    # -- the feature and the service ---------------------------------------------------------
    def guard(rel):
        """! @brief A requester may only change files they may write (access policies)."""
        if has_request_context() and not host.check_path(rel, write=True):
            raise PermissionError(f"no write access to {rel}")

    def guarded(fn):
        """! @brief A write action that checks the file first."""
        def act(rel, *a, **kw):
            """! @brief The action, after the file check."""
            guard(rel)
            return fn(rel, *a, **kw)
        act.__name__ = fn.__name__
        return act

    def bulk_action(rels, add=None, remove=None, ns=None):
        """! @brief The bulk action: only the files the requester may write."""
        for r in rels or ():
            guard(r)
        return svc.bulk(rels, add=add, remove=remove, ns=ns)

    tags_param = {"description": "a str (comma-separated), a list of str, or [{tag, confirmed}]"}
    file_param = {"type": "string", "description": "the file's rel path"}
    host.register_feature(FEATURE, "Tags (write=edit)", section="annotations",
                          section_label="Image annotations", default="write",
                          role_defaults={"viewer": "read", "uploader": "block"}, actions={
        "get": {"fn": svc.get, "level": "read", "description": "A file's tags: [{tag, confirmed}].",
                "params": {"type": "object", "properties": {"rel": file_param}, "required": ["rel"]}},
        "set": {"fn": guarded(svc.set), "description": "Replace a file's tags.",
                "params": {"type": "object", "properties": {"rel": file_param, "tags": tags_param,
                                                            "ns": {"type": "string"}}, "required": ["rel", "tags"]}},
        "add": {"fn": guarded(svc.add), "description": "Add tags (confirmed=False adds suggestions).",
                "params": {"type": "object", "properties": {"rel": file_param, "tags": tags_param,
                                                            "ns": {"type": "string"},
                                                            "confirmed": {"type": "boolean"}},
                           "required": ["rel", "tags"]}},
        "remove": {"fn": guarded(svc.remove), "description": "Remove tags by name.",
                   "params": {"type": "object", "properties": {"rel": file_param, "tags": tags_param},
                              "required": ["rel", "tags"]}},
        "confirm": {"fn": guarded(svc.confirm), "description": "Confirm suggestions (all when tags is omitted).",
                    "params": {"type": "object", "properties": {"rel": file_param, "tags": tags_param},
                               "required": ["rel"]}},
        "reject": {"fn": guarded(svc.reject), "description": "Drop suggestions (all when tags is omitted).",
                   "params": {"type": "object", "properties": {"rel": file_param, "tags": tags_param},
                              "required": ["rel"]}},
        "bulk": {"fn": bulk_action, "description": "Add and / or remove tags on many files.",
                 "params": {"type": "object", "properties": {
                     "rels": {"type": "array", "items": {"type": "string"}}, "add": tags_param,
                     "remove": tags_param, "ns": {"type": "string"}}, "required": ["rels"]}},
    })
    host.provide_service("tagging", svc)

    # -- the mirror follows the files -----------------------------------------------------------
    host.on("file.indexed", lambda rel_path, abs_path=None: svc.refresh(rel_path, abs_path))
    host.on("file.metadata_changed", lambda rel_path, abs_path=None, fields=():
            svc.refresh(rel_path, abs_path))
    host.on("file.deleted", lambda rel_path: svc.drop(rel_path))
    host.on("file.renamed", lambda old_rel, new_rel: svc.repoint(old_rel, new_rel))

    def on_sidecar_rebuild(rel_path):
        """! @brief A broken sidecar is rebuilt (core rebuild_sidecar): the tags the index
        last read from it are written back once the new one exists."""
        held = svc.get_many([rel_path]).get(rel_path) or []
        return (lambda: svc.set(rel_path, held)) if held else None
    host.on("sidecar.rebuild", on_sidecar_rebuild)
    host.on("library.sync", lambda direction, rel_paths=None:
            svc.rebuild(rel_paths) if direction == "pull" else None)

    def backfill():
        """! @brief First start (or a dropped table): fill file_tags from the files in the
        background."""
        db = host.db()
        if db.execute("SELECT 1 FROM file_tags LIMIT 1").fetchone():
            return
        if db.execute("SELECT 1 FROM files LIMIT 1").fetchone():
            threading.Thread(target=svc.rebuild, daemon=True, name="tagging_backfill").start()
    host.on_startup(backfill)

    # -- search ---------------------------------------------------------------------------
    def tag_sub(value):
        """! @brief The file_tags subquery of one tag token value."""
        p = svc.parse(_unquote(value))
        if not p:
            return None, []
        return "SELECT rel_path FROM file_tags WHERE tkey = ?", [T.key(p["text"])]

    def node_sub(value):
        """! @brief The file_tags subquery of a tagpath: value (the node and below)."""
        full = T.parse_node(_unquote(value), svc.namespaces())
        if not full:
            return None, []
        sql, params = service.node_clause(full)
        return f"SELECT rel_path FROM file_tags WHERE {sql}", params

    def token(sub, negate):
        """! @brief A search handler from a subquery builder."""
        def handler(tok, value):
            """! @brief The token's clause over files."""
            sql, params = sub(value)
            if not sql:
                return "", []
            return f"rel_path {'NOT IN' if negate else 'IN'} ({sql})", params
        return handler

    host.register_search_type("tag:", token(tag_sub, False),
                              help='tag:<tag> - files with that tag (tag:cat = general:cat, tag:artist:ann, '
                                   'tag:"location:usa|north carolina")')
    host.register_search_type("-tag:", token(tag_sub, True), help="-tag:<tag> - files without that tag")
    host.register_search_type("tagpath:", token(node_sub, False),
                              help='tagpath:<tag> - files with that tag or any tag below it '
                                   '(tagpath:location:usa matches location:usa|nc); tagpath:location: = the namespace')
    host.register_search_type("-tagpath:", token(node_sub, True),
                              help="-tagpath:<tag> - files with no tag at or below it")

    prev_is = host.search_types.get("is:")
    is_values = {
        "tagged": "rel_path IN (SELECT rel_path FROM file_tags)",
        "untagged": "rel_path NOT IN (SELECT rel_path FROM file_tags)",
        "tagunconfirmed": "rel_path IN (SELECT rel_path FROM file_tags WHERE confirmed = 0)",
    }

    def is_token(tok, value):
        """! @brief is:tagged / is:untagged / is:tagunconfirmed; other values go to whoever
        handled is: before (else ("", []): the core keeps its own)."""
        sql = is_values.get(_unquote(value).lower())
        if sql:
            return sql, []
        return prev_is(tok, value) if prev_is else ("", [])
    host.register_search_type("is:", is_token,
                              help="is:tagged / is:untagged / is:tagunconfirmed - at least one tag / "
                                   "no tag / tag suggestions to review")

    def text_match(text):
        """! @brief Free text also matches tag names."""
        t = str(text or "").strip().casefold()
        if not t:
            return "", []
        return ("rel_path IN (SELECT rel_path FROM file_tags WHERE tkey LIKE ? ESCAPE '\\')",
                ["%" + service.like_escape(t) + "%"])
    host.register_text_match(text_match)
    host.register_review_queue("tag", "rel_path IN (SELECT rel_path FROM file_tags WHERE confirmed = 0)")
    host.register_sort_key("tagcount", "(SELECT COUNT(*) FROM file_tags WHERE file_tags.rel_path = files.rel_path)",
                           help="tagcount: the number of tags")

    def enrich(db, rel_paths):
        """! @brief tags (every tag's text), unconfirmed_tags (the suggestions) and
        tag_suggestions (their number, when any) on listing rows."""
        out = {r: {"tags": [], "unconfirmed_tags": []} for r in rel_paths}
        for i in range(0, len(rel_paths), 400):
            chunk = rel_paths[i:i + 400]
            q = ("SELECT rel_path, tag, confirmed FROM file_tags WHERE rel_path IN (%s) ORDER BY rowid"
                 % ",".join("?" * len(chunk)))
            for r in db.execute(q, chunk).fetchall():
                row = out.setdefault(r["rel_path"], {"tags": [], "unconfirmed_tags": []})
                row["tags"].append(r["tag"])
                if not r["confirmed"]:
                    row["unconfirmed_tags"].append(r["tag"])
        for row in out.values():
            if row["unconfirmed_tags"]:
                row["tag_suggestions"] = len(row["unconfirmed_tags"])
        return out
    host.register_file_enricher(enrich)
    host.add_tile_badge("tag_suggestions", "{value}?", title="Tag suggestions to review", tone="warn",
                        feature=FEATURE)

    # -- routes for the front ends ------------------------------------------------------------
    def body():
        """! @brief The posted JSON object."""
        return request.get_json(force=True, silent=True) or {}

    def writable(filename):
        """! @brief (rel, None) for a file the requester may write, else (None, reply)."""
        g.cim_write = True
        fp = host.safe_path(host.media_dir, filename or "")
        if not fp or not os.path.exists(fp):
            return None, (jsonify({"success": False, "error": core.t("errors.file_not_found", None)}), 404)
        return core.rel(fp), None

    def reply(rel, res):
        """! @brief A file action's reply."""
        out = {"success": bool(res.get("success")), "filename": rel, "tags": res.get("tags") or [],
               "changed": bool(res.get("changed"))}
        if res.get("error"):
            out["error"] = res["error"]
        return jsonify(out), (200 if out["success"] else 422)

    def api_file():
        """! @brief A file's tags. @param filename  the file."""
        fp = host.safe_path(host.media_dir, request.args.get("filename") or "")
        if not fp or not os.path.exists(fp):
            return jsonify({"success": False, "error": core.t("errors.file_not_found", None)}), 404
        rel = core.rel(fp)
        return jsonify({"success": True, "filename": rel, "tags": svc.get(rel),
                        "namespaces": svc.namespaces(), "can_write": host.can(FEATURE, "write")})

    def file_action(name):
        """! @brief A POST route running one write of the service on one file."""
        def view():
            """! @brief One write of the service on one file."""
            d = body()
            rel, err = writable(d.get("filename"))
            if err:
                return err
            tags, ns = d.get("tags"), d.get("ns") or None
            if name == "set":
                res = svc.set(rel, tags or [], ns=ns)
            elif name == "add":
                if not tags:
                    return jsonify({"success": False, "error": tr("msg.tag_required")}), 400
                res = svc.add(rel, tags, ns=ns, confirmed=d.get("confirmed") is not False)
            elif name == "remove":
                res = svc.remove(rel, tags or [])
            elif name == "confirm":
                res = svc.confirm(rel, tags if tags else None)
            else:
                res = svc.reject(rel, tags if tags else None)
            return reply(rel, res)
        view.__name__ = f"tagging_{name}"
        view.__doc__ = f"""! @brief {name.capitalize()} tags of one file.
        @param filename  the file; @param tags  str / [str] / [{{tag, confirmed}}]; @param ns  the
        namespace of entries without one; @param confirmed  false adds suggestions (add)."""
        return view

    def api_bulk():
        """! @brief Add and / or remove tags on many files (a background job past a few).
        @param filenames  the files; @param add  tags to add; @param remove  tags to remove;
        @param ns  the namespace of entries without one."""
        d = body()
        add, drop, ns = d.get("add"), d.get("remove"), d.get("ns") or None
        if not d.get("filenames") or not (add or drop):
            return jsonify({"success": False, "error": tr("msg.need_files_and_tags")}), 400
        g.cim_write = True
        items, errors = core.resolve_bulk(d.get("filenames"))
        new = T.coerce(add, svc.namespaces(), ns) if add else []
        gone = T.coerce(drop, svc.namespaces()) if drop else []

        def work(item, job):
            """! @brief One file of the bulk job."""
            rel = core.rel(item[1])
            res = svc._apply(rel, lambda cur: T.remove(T.union(cur, new), gone))
            if not res.get("success"):
                raise RuntimeError(res.get("error") or "write failed")
            return True
        label = "Tagging" if add else "Untagging"
        return jsonify(core.bulk_reply(core.run_bulk(label, items, work, audit_action="tagging_bulk",
                                                     errors=errors)))

    def api_suggest():
        """! @brief Tags for the add box's autocomplete. @param q  the typed text; @param limit  how many."""
        try:
            limit = max(1, min(_SUGGEST_MAX, int(request.args.get("limit") or 20)))
        except ValueError:
            limit = 20
        q = request.args.get("q") or ""
        return jsonify({"success": True, "tags": svc.suggest(q, limit), "namespaces": svc.namespaces()})

    def api_parse():
        """! @brief The canonical form of some tags (for a front end's preview).
        @param tags  a comma-separated list."""
        return jsonify({"success": True, "tags": T.as_api(T.coerce(request.args.get("tags") or "",
                                                                    svc.namespaces()))})

    host.add_route("/api/tagging/file", api_file, feature=FEATURE)
    for name in ("set", "add", "remove", "confirm", "reject"):
        host.add_route(f"/api/tagging/{name}", file_action(name), methods=["POST"], feature=FEATURE,
                       level="write", endpoint=f"tagging_file_{name}")
    host.add_route("/api/tagging/bulk", api_bulk, methods=["POST"], feature=FEATURE, level="write")

    # the selection's tags for front ends without the page's bulk-bar box (tagging.js): a
    # button each, asking for the tags
    for kind in ("add", "remove"):
        host.add_button("gallery_bulk", f"tagging_bulk_{kind}", tr(f"ui.bulk_{kind}"), url="/api/tagging/bulk",
                        needs="selection", feature=FEATURE, web=False, on_done="reload",
                        variant="primary" if kind == "add" else "danger",
                        ask={"label": tr(f"ui.bulk_{kind}_placeholder"), "field": kind})
    host.add_route("/api/tagging/suggest", api_suggest, feature=FEATURE)
    host.add_route("/api/tagging/parse", api_parse, feature=FEATURE)
    browser.register(host, svc, tr)

    # -- the desktop's tag editor (the web page draws its own box: tagging.js) -----------------
    def api_panel():
        """! @brief The open file's tags as a view, for the controls panel.
        @param filename  the open file."""
        fp = host.safe_path(host.media_dir, request.args.get("filename") or "")
        if not fp or not os.path.exists(fp):
            return jsonify({"success": True, "view": {"note": tr("panel.no_file")}})
        rel = core.rel(fp)
        tags = svc.get(rel)
        ns = svc.namespaces()
        items = []
        for t in tags:
            acts = []
            if not t["confirmed"]:
                acts.append(ui.row_action(tr("panel.confirm"), url="/api/tagging/confirm",
                                          body={"tags": [t["tag"]]}, variant="ok"))
            acts.append(ui.row_action(core.t("common.remove", None), url="/api/tagging/remove",
                                      body={"tags": [t["tag"]]}, variant="danger"))
            items.append({"title": T.display(t["tag"], ns),
                          "badge": None if t["confirmed"] else tr("panel.suggested"),
                          "tone": None if t["confirmed"] else "warn", "actions": acts})
        view = {"items": items, "note": None if tags else tr("panel.none")}
        if any(not t["confirmed"] for t in tags):
            view["actions"] = [ui.row_action(tr("panel.confirm_all"), url="/api/tagging/confirm", body={}),
                               ui.row_action(tr("panel.reject_all"), url="/api/tagging/reject", body={})]
        return jsonify({"success": True, "view": view})
    host.add_route("/api/tagging/panel", api_panel, feature=FEATURE)
    # the desktop counterpart of the tag box the page puts in the editor (editor_fields)
    host.add_panel("tagging_editor", "Tags", place="area:editor_fields", feature=FEATURE, web=False, blocks=[
        ui.status("/api/tagging/panel", id="tags"),
        ui.form("add", [ui.field("tags", "Add tags", placeholder="cat, character:reimu, location:usa|nc")],
                actions=[ui.action("add", "Add", url="/api/tagging/add", variant="primary", on_done="clear")]),
    ])

    # -- AI ------------------------------------------------------------------------------------
    def action_target(fp, bgr, meta, action):
        """! @brief The AI action target "tags": the action's result tags (`tags` in the
        action, else the vision LLM asked with its prompt) added as suggestions."""
        tags = action.get("tags") or (action.get("result") or {}).get("tags")
        if tags is None:
            llm = host.get_service("llm")
            if llm is None:
                return False
            tags = llm["call"](action.get("prompt", ""), bgr, "tags") or []
        res = svc.add(core.rel(fp), tags, ns=action.get("ns") or None, confirmed=False)
        return bool(res.get("success"))
    host.register_action_target("tags", action_target)

    for name in MANIFEST["assets"]:
        host.add_asset(name)
    host.logger.info("tagging module: service, feature, tables, search, settings registered")
