"""! @file
@brief The tag browser's server side (moved from the metadata module's tag_tree.py):
the tag tree of the gallery's current scope and the library-wide rename / move of a
node, over the file_tags mirror.

Node paths use the tag text: "ns:" is a whole namespace, "location:usa" that tag
and every tag below it ("location:usa|nc"); "|" between levels.

Routes (feature "tagging")
  GET  /api/tags/tree?q=&folder=&album=   -> {tree: [{name, path, count, children}], files}
  POST /api/tags/rename {from, to}        -> {changed, total} or {job: true, total} (write)
  GET  /api/tags/rename/status            -> {running, done, total, changed, error, from, to}
"""

from flask import jsonify, request

from . import tags as T


def build_tree(rows, namespaces=None):
    """! @brief The nested tree of (tag text, rel_path) rows: namespaces at the root, then
    each level of the tags, with the number of distinct files at or below every node.
    @return [{"name", "path", "count", "children"}], sorted lexicographically."""
    nodes, roots, files = {}, [], set()
    for text, rel in rows:
        p = T.parse(text, namespaces)
        if not p:
            continue
        files.add(rel)
        full = [p["ns"]] + p["path"]
        parent = None
        for i in range(1, len(full) + 1):
            path = T.node_text(full[:i])
            k = T.key(path)
            n = nodes.get(k)
            if n is None:
                n = nodes[k] = {"name": full[i - 1], "path": path, "files": set(), "children": []}
                (parent["children"] if parent else roots).append(n)
            n["files"].add(rel)
            parent = n

    def out(n):
        """! @brief A node as the reply holds it (children sorted, files counted)."""
        kids = sorted((out(c) for c in n["children"]), key=lambda c: T.sort_key(c["name"]))
        return {"name": n["name"], "path": n["path"], "count": len(n["files"]), "children": kids}
    return sorted((out(n) for n in roots), key=lambda c: T.sort_key(c["name"])), len(files)


def register(host, svc, tr):
    """! @brief The tag tree and rename routes.
    @param svc  the Tagging service object; @param tr  the module's text lookup."""
    core = host.core

    def api_tree():
        """! @brief The tag tree of the gallery's scope (its q / folder / album).
        @param q  the gallery search; @param folder  the folder; @param album  the album."""
        q = (request.args.get("q") or "").strip()
        if q.lower().startswith("sem:") or q.startswith("~"):
            q = ""
        where_sql, params, _t, _s = core.files_where(
            q, (request.args.get("folder") or "").strip(), (request.args.get("album") or "").strip())
        db = host.db()
        # with fewer tag rows than files, probing files once per tag row (EXISTS on its
        # primary key) is cheaper than building the set of every listed file
        n_tags = db.execute("SELECT COUNT(*) FROM file_tags").fetchone()[0]
        n_files = db.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        if n_tags < n_files:
            scope = (f"{where_sql} AND rel_path=file_tags.rel_path" if where_sql
                     else " WHERE rel_path=file_tags.rel_path")
            sql = f"SELECT tag, rel_path FROM file_tags WHERE EXISTS (SELECT 1 FROM files{scope})"
        else:
            sql = f"SELECT tag, rel_path FROM file_tags WHERE rel_path IN (SELECT rel_path FROM files{where_sql})"
        rows = [(r["tag"], r["rel_path"]) for r in db.execute(sql, params).fetchall()]
        tree, n = build_tree(rows, svc.namespaces())
        return jsonify({"success": True, "tree": tree, "files": n})

    def api_rename():
        """! @brief Rename or move a node (and everything below it) in every file.
        @param from  the node ("ns:" or a tag text); @param to  its new path."""
        data = request.get_json(force=True, silent=True) or {}
        ns = svc.namespaces()
        src = T.parse_node(data.get("from") or "", ns)
        dst = T.parse_node(data.get("to") or "", ns)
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
            return jsonify({"success": True, **res})
        return jsonify({"success": res.get("error") is None, **res})

    def api_rename_status():
        """! @brief The running (or last) rename's progress."""
        return jsonify({"success": True, **svc.rename_job})

    host.add_route("/api/tags/tree", api_tree, endpoint="tagging_tags_tree", feature="tagging")
    host.add_route("/api/tags/rename", api_rename, methods=["POST"], endpoint="tagging_tags_rename",
                   feature="tagging", level="write")
    host.add_route("/api/tags/rename/status", api_rename_status, endpoint="tagging_tags_rename_status",
                   feature="tagging", poll=True)
