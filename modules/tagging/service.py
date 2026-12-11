"""! @file
@brief The `tagging` service: a file's tags read and written through the keyword
contract of its metadata home, the file_tags mirror, tag definitions, the SQL helpers
other modules and the search tokens use, and the library-wide jobs (rename / move a
node in every file, rewrite every file as mwg-kw).

The home of a file is the first metadata service whose `keywords.applies(rel)` is
true, in the order music_metadata, video_metadata, book_metadata, metadata (the
fallback). Writes go through that object's keywords.write only.
"""

import os
import threading
import time

from . import tags as T

## @property PERSON_KEY
# The metadata key of the IPTC Extension "persons shown" list.
PERSON_KEY = "xmp:iptcExt:PersonInImage"

## @property HOMES
# Metadata services asked for a file's keyword home, most specific first.
HOMES = ("music_metadata", "video_metadata", "comic_metadata", "book_metadata", "metadata")
## @property INLINE_MAX
# A library-wide rename touching more files than this runs in the background.
INLINE_MAX = 25

## @property DDL
# file_tags mirrors every file's tags (rebuilt from the files); tkey is the casefolded
# text, for case-insensitive lookups beyond ASCII.
DDL_FILE_TAGS = """
    CREATE TABLE IF NOT EXISTS file_tags (
        rel_path  TEXT NOT NULL,
        tag       TEXT NOT NULL,          -- canonical text "ns:a|b"
        ns        TEXT NOT NULL,
        confirmed INTEGER NOT NULL DEFAULT 1,
        tkey      TEXT NOT NULL,          -- casefold(tag)
        PRIMARY KEY (rel_path, tkey)
    );
    CREATE INDEX IF NOT EXISTS idx_file_tags_key ON file_tags(tkey);
"""
## @property DDL_TAG_DEFS
# Tag definitions: exist only in the DB.
DDL_TAG_DEFS = """
    CREATE TABLE IF NOT EXISTS tag_defs (
        tag         TEXT PRIMARY KEY COLLATE NOCASE,
        description TEXT NOT NULL DEFAULT '',
        created     REAL,
        updated     REAL
    );
"""


def like_escape(s):
    """! @brief `s` as a literal inside a LIKE pattern with ESCAPE '\\'."""
    return str(s).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def node_clause(full):
    """! @brief SQL over file_tags rows at or below a node (full path [ns, seg...]).
    @return (sql condition, params)."""
    if len(full) == 1:
        pre = T.key(full[0] + ":")
        return "substr(tkey, 1, ?) = ?", [len(pre), pre]
    k = T.key(T.node_text(full))
    return "(tkey = ? OR substr(tkey, 1, ?) = ?)", [k, len(k) + 1, k + T.SEP]


class Tagging:
    """! @brief The tagging service object (host.get_service("tagging")).
    @param host  the module host.
    """

    def __init__(self, host):
        """! @brief Bind to the host; jobs start idle."""
        self.host = host
        self._lock = threading.Lock()
        self.rename_job = {"running": False, "done": 0, "total": 0, "changed": 0, "error": None,
                           "from": "", "to": ""}
        self.rewrite_job = {"running": False, "done": 0, "total": 0, "changed": 0, "errors": 0,
                            "error": None, "started": None, "finished": None}

    # -- settings -------------------------------------------------------------------------
    def namespaces(self):
        """! @brief The known namespaces, "general" first."""
        return T.clean_namespaces(self.host.config.get("tagging_namespaces") or list(T.DEFAULT_NAMESPACES))

    def flat_keywords(self):
        """! @brief The tagging_flat_keywords setting (write the confirmed leaves as flat
        keywords too)."""
        v = self.host.config.get("tagging_flat_keywords", True)
        return str(v).strip().lower() not in ("0", "false", "no", "off", "")

    # -- text --------------------------------------------------------------------------------
    def parse(self, text, ns=None):
        """! @brief {"ns", "path", "text"} of a tag's text, or None."""
        return T.parse(text, self.namespaces(), ns)

    def format(self, ns, path):
        """! @brief The canonical text of (ns, path); an unknown ns becomes the first
        segment of a general tag."""
        r = T.from_full([ns] + list(path or ()), self.namespaces())
        return r["text"] if r else ""

    def _coerce(self, tags, ns=None, confirmed=True):
        """! @brief Caller input as records."""
        return T.coerce(tags, self.namespaces(), ns, confirmed)

    # -- the keyword home -------------------------------------------------------------------
    def home(self, rel):
        """! @brief The keyword contract object of a file's metadata home, or None."""
        for name in HOMES:
            svc = self.host.get_service(name)
            kw = getattr(svc, "keywords", None) if svc is not None else None
            try:
                if kw is not None and kw.applies(rel):
                    return kw
            except Exception as e:
                self.host.logger.warning(f"tagging: {name}.keywords.applies({rel}): {e}")
        return None

    def read(self, rel):
        """! @brief A file's tag records, read through its home (nothing is written)."""
        kw = self.home(rel)
        if kw is None:
            return []
        data = kw.read(rel)
        persons = () if data.get("has_tree") else self._persons(rel)
        return T.from_read(data, self.namespaces(), persons)

    def _persons(self, rel):
        """! @brief The names IPTC PersonInImage lists for a file (another program's "who
        is in this picture"), imported as people: tags while the file has no tree yet."""
        md = self.host.get_service("metadata")
        try:
            v = md.read(rel, [PERSON_KEY]).get(PERSON_KEY) if md is not None else None
        except Exception as e:  # unreadable / unsupported file: no names
            self.host.logger.debug(f"tagging: PersonInImage of {rel}: {e}")
            return ()
        if not v:
            return ()
        return [str(x) for x in (v if isinstance(v, (list, tuple)) else [v])]

    def write(self, rel, records):
        """! @brief Replace a file's whole tag list through its home, then mirror it.
        @return {"success", "changed", "error"?} of the home's write."""
        kw = self.home(rel)
        if kw is None:
            return {"success": False, "changed": [], "error": "no metadata home for this file"}
        res = kw.write(rel, **T.write_args(records, self.flat_keywords()))
        if res.get("success"):
            self.mirror(rel, records)
        return res

    # -- the service API -----------------------------------------------------------------
    def get(self, rel):
        """! @brief [{"tag", "confirmed"}] of a file, from the file."""
        return T.as_api(self.read(rel))

    def _apply(self, rel, fn):
        """! @brief Read, change with fn(records) -> records, write when different.
        @return {"success", "tags", "changed", "error"?}."""
        try:
            cur = self.read(rel)
            new = T.tree_order(T.dedupe(fn(cur)))
            if T.same(cur, new):
                return {"success": True, "tags": T.as_api(cur), "changed": False}
            res = self.write(rel, new)
        except Exception as e:
            self.host.logger.error(f"tagging {rel}: {e}")
            return {"success": False, "tags": [], "changed": False, "error": str(e)}
        out = {"success": bool(res.get("success")), "tags": T.as_api(new if res.get("success") else cur),
               "changed": bool(res.get("success"))}
        if not res.get("success"):
            out["error"] = res.get("error") or "write failed"
        return out

    def set(self, rel, tags, ns=None):
        """! @brief Replace a file's tags (str / [str] are confirmed; dicts carry their flag)."""
        new = self._coerce(tags, ns)
        return self._apply(rel, lambda cur: new)

    def add(self, rel, tags, ns=None, confirmed=True):
        """! @brief Union: confirmed=False adds suggestions; a confirmed tag confirms a
        suggestion; a suggestion never downgrades a confirmed tag."""
        new = self._coerce(tags, ns, confirmed)
        return self._apply(rel, lambda cur: T.union(cur, new))

    def remove(self, rel, tags):
        """! @brief Drop tags by name, confirmed or not."""
        drop = self._coerce(tags)
        return self._apply(rel, lambda cur: T.remove(cur, drop))

    def confirm(self, rel, tags=None):
        """! @brief Confirm suggestions (None: every one)."""
        names = None if tags is None else self._coerce(tags)
        return self._apply(rel, lambda cur: T.confirm(cur, names))

    def reject(self, rel, tags=None):
        """! @brief Drop suggestions (None: every one)."""
        names = None if tags is None else self._coerce(tags)
        return self._apply(rel, lambda cur: T.reject(cur, names))

    def bulk(self, rels, add=None, remove=None, ns=None):
        """! @brief Add (confirmed) and / or remove tags on many files.
        @return {"success", "updated", "errors": [rel: error]}."""
        new = self._coerce(add, ns) if add else []
        drop = self._coerce(remove) if remove else []
        updated, errors = 0, []
        for rel in rels or ():
            res = self._apply(rel, lambda cur: T.remove(T.union(cur, new), drop))
            if not res.get("success"):
                errors.append(f"{rel}: {res.get('error')}")
            elif res.get("changed"):
                updated += 1
        return {"success": not errors, "updated": updated, "errors": errors}

    def leaves(self, rel):
        """! @brief The confirmed tags' leaf texts of a file."""
        return T.leaves(self.read(rel))

    def count_unconfirmed(self, rel_or_tags):
        """! @brief How many suggestions a file (a rel path of an existing file) or a tag
        list (str / [str] / [{"tag", "confirmed"}]) holds."""
        if isinstance(rel_or_tags, str):
            fp = self.host.safe_path(self.host.media_dir, rel_or_tags)
            if fp and os.path.isfile(fp):
                return sum(1 for r in self.read(rel_or_tags) if not r["confirmed"])
        return sum(1 for r in self._coerce(rel_or_tags) if not r["confirmed"])

    def files_with(self, tag_text, confirmed=None):
        """! @brief (subquery selecting rel_path, params) of the files carrying a tag, for
        other modules' SQL: `rel_path IN (<sql>)`.
        @param confirmed  True / False to ask for confirmed tags or suggestions only."""
        p = self.parse(tag_text)
        if not p:
            return "SELECT rel_path FROM file_tags WHERE 0", []
        sql, params = "SELECT rel_path FROM file_tags WHERE tkey = ?", [T.key(p["text"])]
        if confirmed is not None:
            sql += " AND confirmed = ?"
            params.append(1 if confirmed else 0)
        return sql, params

    def files_matching(self, text, confirmed=None):
        """! @brief (subquery selecting rel_path, params) of the files carrying a tag whose
        text contains `text` (case-insensitive, namespace and levels included), for other
        modules' free-text searches: `rel_path IN (<sql>)`.
        @param confirmed  True / False to match confirmed tags or suggestions only."""
        q = T.key(str(text or "").strip())
        if not q:
            return "SELECT rel_path FROM file_tags WHERE 0", []
        sql = "SELECT rel_path FROM file_tags WHERE tkey LIKE ? ESCAPE '\\'"
        params = ["%" + like_escape(q) + "%"]
        if confirmed is not None:
            sql += " AND confirmed = ?"
            params.append(1 if confirmed else 0)
        return sql, params

    # -- many files at once (from the file_tags mirror, no file reads) ----------------------
    def _chunks(self, rels, size=500):
        """! @brief `rels` in slices small enough for one SQL IN list."""
        rels = list(dict.fromkeys(rels or ()))
        return [rels[i:i + size] for i in range(0, len(rels), size)]

    def get_many(self, rels):
        """! @brief {rel: [{"tag", "confirmed"}]} for many files, from the index (what the
        files held when last read; a file with no tags maps to []). For listings, plans and
        comparisons; use get() when the file itself must be read."""
        out = {r: [] for r in rels or ()}
        db = self.host.db()
        for part in self._chunks(out):
            q = (f"SELECT rel_path, tag, confirmed FROM file_tags WHERE rel_path IN "
                 f"({','.join('?' * len(part))}) ORDER BY rel_path, rowid")
            for r in db.execute(q, part).fetchall():
                out[r["rel_path"]].append({"tag": r["tag"], "confirmed": bool(r["confirmed"])})
        return out

    def counts(self, rels=None):
        """! @brief The tags in use among these files (None: the whole library), sorted
        lexicographically: [{"tag", "files", "suggested"}] (`suggested`: how many of those
        files hold it as a suggestion)."""
        db = self.host.db()
        acc = {}
        base = ("SELECT MIN(tag) AS tag, tkey, COUNT(DISTINCT rel_path) AS n, "
                "SUM(CASE WHEN confirmed=0 THEN 1 ELSE 0 END) AS s FROM file_tags")
        parts = [None] if rels is None else self._chunks(rels)
        for part in parts:
            if part is None:
                rows = db.execute(base + " GROUP BY tkey").fetchall()
            else:
                rows = db.execute(base + f" WHERE rel_path IN ({','.join('?' * len(part))}) "
                                  "GROUP BY tkey", part).fetchall()
            for r in rows:
                a = acc.setdefault(r["tkey"], {"tag": r["tag"], "files": 0, "suggested": 0})
                a["files"] += r["n"]
                a["suggested"] += r["s"] or 0
        return sorted(acc.values(), key=lambda v: T.sort_key(v["tag"]))

    # -- the mirror -------------------------------------------------------------------------
    def mirror(self, rel, records):
        """! @brief Replace one file's file_tags rows with these records."""
        uf = self.host.update_file
        uf(rel, table="file_tags", remove=True, dont_write=True, commit=False)
        for r in records:
            uf(rel, table="file_tags", key={"tkey": T.key(r["text"])},
               set={"tag": r["text"], "ns": r["ns"], "confirmed": 1 if r["confirmed"] else 0},
               dont_write=True, commit=False)
        self.host.db().commit()

    def refresh(self, rel, abs_path=None):
        """! @brief Re-read one file's tags into file_tags. @return its records."""
        try:
            records = self.read(rel)
        except Exception as e:
            self.host.logger.warning(f"tagging refresh {rel}: {e}")
            return []
        self.mirror(rel, records)
        return records

    def rebuild(self, rel_paths=None):
        """! @brief Rebuild file_tags for these files, or for every file (None)."""
        db = self.host.db()
        if rel_paths is None:
            rel_paths = [r[0] for r in db.execute("SELECT rel_path FROM files").fetchall()]
            self.host.update_file(table="file_tags", where=("1=1", ()), remove=True, dont_write=True)
        for rel in rel_paths:
            self.refresh(rel)

    def drop(self, rel):
        """! @brief Forget a deleted file's rows."""
        self.host.update_file(rel, table="file_tags", remove=True, dont_write=True)

    def repoint(self, old_rel, new_rel):
        """! @brief Move a renamed file's rows."""
        self.host.update_file(table="file_tags", where=("rel_path=?", (old_rel,)),
                              set={"rel_path": new_rel}, dont_write=True)

    # -- the library's tags -------------------------------------------------------------------
    def all_tags(self, query="", limit=None):
        """! @brief Every tag in the library (file_tags union tag_defs), sorted
        lexicographically: [{"tag", "files", "suggested", "description"}]."""
        db = self.host.db()
        rows = {}
        for r in db.execute("SELECT MIN(tag) AS tag, tkey, COUNT(DISTINCT rel_path) AS n, "
                            "SUM(CASE WHEN confirmed=0 THEN 1 ELSE 0 END) AS s "
                            "FROM file_tags GROUP BY tkey").fetchall():
            rows[r["tkey"]] = {"tag": r["tag"], "files": r["n"], "suggested": r["s"] or 0,
                               "description": ""}
        for r in db.execute("SELECT tag, description FROM tag_defs").fetchall():
            k = T.key(r["tag"])
            rows.setdefault(k, {"tag": r["tag"], "files": 0, "suggested": 0, "description": ""})
            rows[k]["description"] = r["description"] or ""
        q = str(query or "").strip().casefold()
        out = [v for k, v in rows.items() if not q or q in k or q in v["description"].casefold()]
        out.sort(key=lambda v: T.sort_key(v["tag"]))
        return out[:limit] if limit else out

    def suggest(self, query="", limit=20):
        """! @brief Tags for an add box's autocomplete: names containing `query`, the most
        used first. @return [{"tag", "files"}]."""
        q = T.key(str(query or "").strip())
        db = self.host.db()
        sql = ("SELECT MIN(tag) AS tag, COUNT(DISTINCT rel_path) AS n FROM file_tags "
               "WHERE confirmed=1 AND tkey LIKE ? ESCAPE '\\' GROUP BY tkey "
               "ORDER BY (instr(tkey, ?) > 0 AND substr(tkey, instr(tkey, ':') + 1, ?) = ?) DESC, "
               "n DESC, tkey LIMIT ?")
        rows = db.execute(sql, ["%" + like_escape(q) + "%", q, len(q), q, int(limit)]).fetchall()
        out = [{"tag": r["tag"], "files": r["n"]} for r in rows]
        if len(out) < limit:
            seen = {T.key(x["tag"]) for x in out}
            for r in db.execute("SELECT tag FROM tag_defs WHERE tag LIKE ? ESCAPE '\\' LIMIT ?",
                                ["%" + like_escape(q) + "%", int(limit)]).fetchall():
                if T.key(r["tag"]) not in seen and len(out) < limit:
                    out.append({"tag": r["tag"], "files": 0})
        return out

    def define(self, tag, description):
        """! @brief Set a tag's definition (description). @return the canonical text."""
        p = self.parse(tag)
        if not p:
            raise ValueError("empty tag")
        now = time.time()
        uf = self.host.update_file
        # the key matches whatever case the row has; the text takes this spelling
        old = self.host.db().execute("SELECT created FROM tag_defs WHERE tag=?", (p["text"],)).fetchone()
        uf(table="tag_defs", key={"tag": p["text"]}, remove=True, dont_write=True, commit=False)
        uf(table="tag_defs", key={"tag": p["text"]}, set={"description": str(description or ""), "updated": now},
           defaults={"created": old[0] if old else now}, dont_write=True)
        return p["text"]

    def files_under(self, full, writable=True):
        """! @brief The files carrying a tag at or below a node (full path), sorted."""
        sql, params = node_clause(full)
        rels = [r[0] for r in self.host.db().execute(
            f"SELECT DISTINCT rel_path FROM file_tags WHERE {sql} ORDER BY rel_path", params).fetchall()]
        return [r for r in rels if not writable or self.host.check_path(r, write=True)]

    def move_in_file(self, rel, src, dst):
        """! @brief Move node src -> dst (full paths) in one file. @return True if changed."""
        ns = self.namespaces()
        res = self._apply(rel, lambda cur: T.move(cur, src, dst, ns)[0])
        if not res.get("success"):
            raise RuntimeError(res.get("error") or "write failed")
        return bool(res.get("changed"))

    def move_defs(self, src, dst):
        """! @brief Carry tag definitions at or below src over to dst."""
        db = self.host.db()
        ns = self.namespaces()
        for r in db.execute("SELECT tag, description, created FROM tag_defs").fetchall():
            p = T.parse(r["tag"], ns)
            if not p:
                continue
            full = [p["ns"]] + p["path"]
            if not T.under(full, src):
                continue
            nr = T.from_full(list(dst) + full[len(src):], ns)
            if not nr or nr["text"] == r["tag"]:
                continue
            uf = self.host.update_file
            uf(table="tag_defs", key={"tag": r["tag"]}, remove=True, dont_write=True, commit=False)
            uf(table="tag_defs", key={"tag": nr["text"]}, remove=True, dont_write=True, commit=False)
            uf(table="tag_defs", key={"tag": nr["text"]}, set={"description": r["description"], "updated": time.time()},
               defaults={"created": r["created"]}, dont_write=True, commit=False)
        db.commit()

    def run_rename(self, rels, src, dst):
        """! @brief Move node src -> dst in every listed file (the rename job's body)."""
        job = self.rename_job
        job.update(running=True, done=0, total=len(rels), changed=0, error=None,
                   **{"from": T.node_text(src), "to": T.node_text(dst)})
        big = len(rels) > INLINE_MAX
        try:
            for rel in rels:
                try:
                    if self.move_in_file(rel, src, dst):
                        job["changed"] += 1
                except Exception as e:
                    job["error"] = f"{rel}: {e}"
                    self.host.logger.warning(f"tag rename {rel}: {e}")
                job["done"] += 1
                if big and job["done"] % 10 == 0:
                    self.host.set_status(f"Renaming tag {job['from']} -> {job['to']}: "
                                         f"{job['done']}/{job['total']}")
            self.move_defs(src, dst)
        finally:
            job["running"] = False
            if big:
                self.host.set_status(f"Renamed tag {job['from']} -> {job['to']} in {job['changed']} file(s)")

    def start_rename(self, src, dst):
        """! @brief Rename / move a node in every file the requester may write.
        @return {"job": True, "total"} when it runs in the background, else the result
        {"changed", "total", "error"}; None when no file carries the node.
        @throws RuntimeError while another rename runs."""
        with self._lock:
            if self.rename_job["running"]:
                raise RuntimeError("busy")
            rels = self.files_under(src)
            if not rels:
                if self.host.db().execute("SELECT 1 FROM tag_defs WHERE tag=?",
                                          (T.node_text(src),)).fetchone():
                    self.move_defs(src, dst)
                    return {"changed": 0, "total": 0, "error": None}
                return None
            self.rename_job["running"] = True
        if len(rels) > INLINE_MAX:
            threading.Thread(target=self.run_rename, args=(rels, src, dst), daemon=True,
                             name="tag_rename").start()
            return {"job": True, "total": len(rels)}
        self.run_rename(rels, src, dst)
        return {"changed": self.rename_job["changed"], "total": len(rels), "error": self.rename_job["error"]}

    def delete_everywhere(self, tag):
        """! @brief Remove a tag (that exact name) from every file the requester may write,
        and its definition. @return {"changed", "total", "errors"}."""
        p = self.parse(tag)
        if not p:
            raise ValueError("empty tag")
        sql, params = self.files_with(p["text"])
        rels = [r[0] for r in self.host.db().execute(sql + " ORDER BY rel_path", params).fetchall()]
        rels = [r for r in rels if self.host.check_path(r, write=True)]
        out = self.bulk(rels, remove=[p["text"]])
        self.host.update_file(table="tag_defs", key={"tag": p["text"]}, remove=True, dont_write=True)
        return {"changed": out["updated"], "total": len(rels), "errors": out["errors"]}

    # -- rewrite every file as mwg-kw ---------------------------------------------------------
    def run_rewrite(self, rels):
        """! @brief Read each file's tags through the contract and write them back through it
        (the tree, the flat leaves per the setting)."""
        job = self.rewrite_job
        job.update(running=True, done=0, total=len(rels), changed=0, errors=0, error=None,
                   started=time.time(), finished=None)
        try:
            for rel in rels:
                try:
                    records = self.read(rel)
                    if records:
                        res = self.write(rel, records)
                        if res.get("success"):
                            job["changed"] += 1
                        else:
                            raise RuntimeError(res.get("error") or "write failed")
                except Exception as e:
                    job["errors"] += 1
                    job["error"] = f"{rel}: {e}"
                    self.host.logger.warning(f"tag rewrite {rel}: {e}")
                job["done"] += 1
                if job["done"] % 25 == 0:
                    self.host.set_status(f"Rewriting tags as mwg-kw: {job['done']}/{job['total']}")
        finally:
            job["running"] = False
            job["finished"] = time.time()
            self.host.set_status(f"Rewrote tags as mwg-kw in {job['changed']} file(s)")

    def start_rewrite(self, background=True):
        """! @brief Start the rewrite job over every file. @return False when one runs."""
        with self._lock:
            if self.rewrite_job["running"]:
                return False
            self.rewrite_job["running"] = True
        rels = [r[0] for r in self.host.db().execute("SELECT rel_path FROM files ORDER BY rel_path").fetchall()]
        if background:
            threading.Thread(target=self.run_rewrite, args=(rels,), daemon=True,
                             name="tag_rewrite").start()
        else:
            self.run_rewrite(rels)
        return True
