"""! @file
@brief Settings -> Tags: the namespace list, the flat-keywords toggle, every tag of the
library with its file count (filter, edit its definition, rename / move, delete from
all files) and the "Rewrite all files as mwg-kw" job. Declared UI only (ui_kit).

Routes (permission settings.tagging; changes to files also need write on "tagging")
  GET  /api/tagging/settings/tags?q=     the tag table view
  POST /api/tagging/settings/define      {tag, description}
  POST /api/tagging/settings/rename      {from, to}
  POST /api/tagging/settings/delete      {tag}
  GET  /api/tagging/settings/rewrite     the rewrite job's view
  POST /api/tagging/settings/rewrite     start it
"""

from flask import g, jsonify, request

from modules import ui_kit as ui

from . import tags as T

## @property TAB
# The Settings tab id (permission settings.tagging).
TAB = "tagging"
FEATURE = "settings." + TAB
## @property TABLE_MAX
# Rows the tag table shows; the filter narrows the rest.
TABLE_MAX = 300


def validate_namespaces(value):
    """! @brief The tagging_namespaces setting as rows [{"name"}], "general" first."""
    return [{"name": n} for n in T.clean_namespaces(value)]


def validate_flag(value):
    """! @brief A toggle value as a bool."""
    return str(value).strip().lower() not in ("0", "false", "no", "off", "")


def register(host, svc, tr):
    """! @brief The tab, its fields, its panel and the routes behind them.
    @param svc  the Tagging service object; @param tr  the module's text lookup."""
    core = host.core
    host.add_config_key("tagging_namespaces", default=[{"name": n} for n in T.DEFAULT_NAMESPACES],
                        validate=validate_namespaces)
    host.add_config_key("tagging_flat_keywords", default=True, validate=validate_flag)
    host.add_settings_tab(TAB, "Tags", icon="tag")
    host.add_settings_field(key="tagging_namespaces", label="Namespaces", kind="rows", pane=TAB,
                            columns=[{"key": "name", "label": "Namespace", "placeholder": "character"}],
                            help="The words a tag may start with (\"character:reimu\"). general always exists.")
    host.add_settings_field(key="tagging_flat_keywords", label="Also write tags as flat keywords",
                            kind="toggle", pane=TAB,
                            help="Copies each confirmed tag's last level into dc:subject (and the copies "
                                 "MWG keeps in step), for programs that do not read mwg-kw.")

    def can_write_files():
        """! @brief The requester may change tags in files."""
        return host.can("tagging", "write")

    def body():
        """! @brief The posted JSON object."""
        return request.get_json(force=True, silent=True) or {}

    def denied():
        """! @brief The reply when the requester may not change tags."""
        return jsonify({"success": False, "error": tr("msg.no_tag_write")}), 403

    def api_tags():
        """! @brief The tag table: every tag with its file count, sorted.
        @param q  a filter on the name or the description."""
        q = (request.args.get("q") or "").strip()
        rows = svc.all_tags(q)
        shown = rows[:TABLE_MAX]
        table_rows = []
        for r in shown:
            acts = [ui.row_action(core.t("common.edit", None), fill="define",
                                  values={"tag": r["tag"], "description": r["description"]}),
                    ui.row_action(core.t("common.rename", None), url="/api/tagging/settings/rename",
                                  body={"from": r["tag"]},
                                  ask={"label": tr("settings.rename_to"), "field": "to", "default": r["tag"]}),
                    ui.row_action(core.t("common.delete", None), url="/api/tagging/settings/delete",
                                  body={"tag": r["tag"]}, variant="danger",
                                  confirm=tr("settings.delete_confirm", tag=r["tag"], n=r["files"]))]
            files = str(r["files"]) + (" " + tr("settings.n_suggested", n=r["suggested"]) if r["suggested"] else "")
            table_rows.append({"cells": [r["tag"], files, r["description"]], "actions": acts,
                               "tone": None if r["files"] else "muted"})
        note = tr("settings.more", shown=len(shown), total=len(rows)) if len(rows) > len(shown) else None
        return jsonify({"success": True, "view": {
            "table": {"head": [tr("settings.col_tag"), tr("settings.col_files"), tr("settings.col_description")],
                      "rows": table_rows},
            "note": note if rows else tr("settings.none")}})

    def api_define():
        """! @brief Save a tag's definition. @param tag  its text; @param description  the text."""
        d = body()
        try:
            text = svc.define(d.get("tag"), d.get("description"))
        except ValueError:
            return jsonify({"success": False, "error": tr("msg.tag_required")}), 400
        return jsonify({"success": True, "message": tr("settings.defined", tag=text),
                        "form": {"id": "define", "values": {"tag": "", "description": ""}}})

    def api_rename():
        """! @brief Rename / move a tag and everything below it in every file.
        @param from  the tag (or "ns:"); @param to  the new text."""
        if not can_write_files():
            return denied()
        d = body()
        g.cim_write = True
        ns = svc.namespaces()
        src, dst = T.parse_node(d.get("from") or "", ns), T.parse_node(d.get("to") or "", ns)
        if not src or not dst:
            return jsonify({"success": False, "error": tr("msg.from_to_required")}), 400
        if src == dst:
            return jsonify({"success": False, "error": tr("msg.from_to_same")}), 400
        try:
            res = svc.start_rename(src, dst)
        except RuntimeError:
            return jsonify({"success": False, "error": tr("msg.rename_running")}), 409
        if res is None:
            return jsonify({"success": False, "error": tr("msg.no_files_carry", tag=T.node_text(src))}), 404
        if res.get("job"):
            return jsonify({"success": True, "message": tr("settings.renaming_bg", n=res["total"]), **res})
        out = {"success": res.get("error") is None, "message": tr("settings.renamed", n=res["changed"]),
               **{k: v for k, v in res.items() if v is not None}}
        return jsonify(out)

    def api_delete():
        """! @brief Remove a tag from every file and drop its definition. @param tag  its text."""
        if not can_write_files():
            return denied()
        g.cim_write = True
        try:
            res = svc.delete_everywhere(body().get("tag"))
        except ValueError:
            return jsonify({"success": False, "error": tr("msg.tag_required")}), 400
        out = {"success": not res["errors"], "message": tr("settings.deleted", n=res["changed"]),
               "changed": res["changed"], "total": res["total"]}
        if res["errors"]:
            out["error"] = "; ".join(res["errors"][:3])
        return jsonify(out)

    def rewrite_view():
        """! @brief The rewrite job as a view."""
        j = svc.rewrite_job
        lines = []
        if j["started"] or j["running"]:
            lines.append(tr("settings.rewrite_state", done=j["done"], total=j["total"],
                            changed=j["changed"], errors=j["errors"]))
        if j["error"]:
            lines.append(tr("settings.last_error", error=j["error"]))
        v = {"busy": bool(j["running"]), "lines": lines}
        if j["running"]:
            v["progress"] = {"done": j["done"], "total": j["total"]}
        return v

    def api_rewrite_status():
        """! @brief The rewrite job's progress."""
        return jsonify({"success": True, "view": rewrite_view(), **svc.rewrite_job})

    def api_rewrite():
        """! @brief Start rewriting every file's tags as mwg-kw."""
        if not can_write_files():
            return denied()
        if not svc.start_rewrite():
            return jsonify({"success": False, "error": tr("msg.rewrite_running")}), 409
        return jsonify({"success": True, "message": tr("settings.rewrite_started")})

    host.add_route("/api/tagging/settings/tags", api_tags, feature=FEATURE)
    host.add_route("/api/tagging/settings/define", api_define, methods=["POST"], feature=FEATURE, level="write")
    host.add_route("/api/tagging/settings/rename", api_rename, methods=["POST"], feature=FEATURE, level="write")
    host.add_route("/api/tagging/settings/delete", api_delete, methods=["POST"], feature=FEATURE, level="write")
    host.add_route("/api/tagging/settings/rewrite", api_rewrite_status, endpoint="tagging_rewrite_status",
                   feature=FEATURE, poll=True)
    host.add_route("/api/tagging/settings/rewrite", api_rewrite, endpoint="tagging_rewrite_start",
                   methods=["POST"], feature=FEATURE, level="write")

    host.add_panel("tagging_tags", "Tags in the library", place="settings:" + TAB, feature=FEATURE, blocks=[
        ui.text("Every tag of the library, with the number of files that carry it.", id="intro"),
        ui.form("filter", [ui.field("q", "Filter", placeholder="location:", context=True)]),
        ui.status("/api/tagging/settings/tags", id="tags"),
        ui.form("define", [ui.field("tag", "Tag", placeholder="character:hakurei reimu"),
                           ui.field("description", "Description", "textarea", rows=3)],
                title="Tag definition",
                actions=[ui.action("save", "Save definition", url="/api/tagging/settings/define",
                                   variant="primary")]),
    ])
    host.add_panel("tagging_rewrite", "Rewrite all files as mwg-kw", place="settings:" + TAB,
                   feature=FEATURE, order=110, blocks=[
        ui.text("Reads every file's tags and writes them back as an mwg-kw keyword tree "
                "(plus the flat keywords while that setting is on).", id="intro"),
        ui.status("/api/tagging/settings/rewrite", id="job", poll=2),
        ui.form("run", [], actions=[ui.action("rewrite", "Rewrite all files", url="/api/tagging/settings/rewrite",
                                              confirm="Rewrite the tags of every file in the library?")]),
    ])
