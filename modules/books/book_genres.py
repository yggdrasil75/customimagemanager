"""! @file
@brief Book genre regrouping: a book's genres put in their place in the book genre tree
(genre_tree.json, plus the rules in Settings > Media > Book genre tree) as tags of the
tagging module: "High Fantasy" becomes genre:Fantasy|High Fantasy.

What it reads: the book's subjects (the publisher's own: EPUB dc:subject, PDF keywords,
ComicInfo Genre...; regrouping never edits them, though a format whose only keyword slot
is its subject list, EPUB, also gets the new tags' leaves there from the tagging write)
and its flat genre tags (genre:high fantasy). Subjects come in many shapes: plain ("Dark Fantasy"),
BISAC ("FICTION / Fantasy / Epic") and library headings ("Dragons -- Fiction"); a subject
the tree has no place for is skipped (no tag), a flat genre tag the tree places is
replaced by its path tag. A bare Fiction / Nonfiction is only tagged when nothing more
precise was found.

Runs on demand: Settings > Media > "Regroup book genres" (every book, a background job)
and POST /api/books/genres/regroup (chosen books).
"""
import json
import re
import threading
import time

from flask import jsonify, request

from . import genres as gnr

## @brief Subject segments that say nothing about the genre.
_FILLER = {"general", "other", "misc", "miscellaneous", "fiction", "nonfiction", "juvenile",
           "adult", "books", "ebooks", "literature"}
## @brief Tree names too broad to tag next to a more precise one.
_BROAD = {"fiction", "nonfiction"}
_SEG = re.compile(r"\s+/\s+|\s*--\s*|\s*>\s*|\s*\|\s*")

## @brief The regroup job's state (one at a time).
JOB = {"running": False, "total": 0, "done": 0, "changed": 0, "started": None, "finished": None,
       "errors": [], "log": []}
_lock = threading.Lock()
CTX = {}


def subject_candidates(subject):
    """! @brief The readings of a subject to look up, most precise first: the whole text;
    for a path ("Fiction / Fantasy / Epic", "Fantasy fiction -- Juvenile") each level
    with its parent ("Epic Fantasy"), then the levels themselves from the deepest up,
    filler levels ("General", "Fiction") last or not at all."""
    text = str(subject or "").strip()
    if not text:
        return []
    out = [text]
    segs = [s.strip() for s in _SEG.split(text) if s and s.strip()]
    if len(segs) > 1:
        useful = [s for s in segs if gnr.key(s) not in {gnr.key(f) for f in _FILLER}]
        for i in range(len(useful) - 1, 0, -1):
            out += [f"{useful[i]} {useful[i - 1]}", f"{useful[i - 1]} {useful[i]}"]
        out += useful[::-1]
        out += [s for s in segs if s not in useful]
    seen, uniq = set(), []
    for c in out:
        if gnr.key(c) and gnr.key(c) not in seen:
            seen.add(gnr.key(c))
            uniq.append(c)
    return uniq


def place(gm, subject):
    """! @brief The tree path of a subject (its first reading the tree knows), or None."""
    for c in subject_candidates(subject):
        p = gm.path(c)
        if p:
            return p
    return None


def regroup_plan(gm, subjects, flat_tags):
    """! @brief What regrouping changes for one book (pure).
    @param subjects   the book's subjects.
    @param flat_tags  its flat genre tags ("genre:high fantasy").
    @return {"add": path tag texts, "remove": the flat genre tags the paths now cover}."""
    flat_names = [t.split(":", 1)[1] for t in flat_tags]
    paths, seen = [], set()
    for s in list(subjects or []) + flat_names:
        p = place(gm, s)
        if p and tuple(gnr.key(x) for x in p) not in seen:
            seen.add(tuple(gnr.key(x) for x in p))
            paths.append(p)
    if any(gnr.key(p[0]) not in _BROAD for p in paths):
        paths = [p for p in paths if gnr.key(p[0]) not in _BROAD or len(p) > 1]
    add = ["genre:" + gnr.PATH_SEP.join(p) for p in paths]
    covered = {gnr.key(p[-1]) for p in paths}
    remove = [t for t, n in zip(flat_tags, flat_names) if (place(gm, n) or [""])[-1] and
              gnr.key(place(gm, n)[-1]) in covered]
    return {"add": add, "remove": remove}


def _flat_genre_tags(tagger, rel):
    """! @brief A book's flat tags in the genre namespace ("genre:x", no levels)."""
    out = []
    for t in tagger.get(rel) or []:
        text = t.get("tag") if isinstance(t, dict) else str(t)
        if str(text or "").lower().startswith("genre:") and gnr.PATH_SEP not in text:
            out.append(text)
    return out


def regroup_one(rel):
    """! @brief Regroup one book's genres through the tagging service.
    @return the tags added (a list; [] when nothing changed)."""
    host = CTX["host"]
    tagger = host.get_service("tagging")
    if tagger is None:
        raise RuntimeError("the tagging module is off")
    row = host.db().execute("SELECT subjects FROM books WHERE rel_path=?", (rel,)).fetchone()
    if row is None:
        return []
    try:
        subjects = json.loads(row["subjects"] or "[]")
    except ValueError:
        subjects = []
    plan = regroup_plan(CTX["genre_map"](), subjects, _flat_genre_tags(tagger, rel))
    have = {str(t.get("tag") if isinstance(t, dict) else t).lower() for t in tagger.get(rel) or []}
    new = [t for t in plan["add"] if t.lower() not in have]
    if new:
        tagger.add(rel, new, confirmed=True)
    if plan["remove"]:
        tagger.remove(rel, plan["remove"])
    return new if (new or plan["remove"]) else []


def _work(rels):
    """! @brief Background job: regroup `rels`, keeping the status view current."""
    try:
        for rel in CTX["host"].thread_manager.paced(rels):
            try:
                added = regroup_one(rel)
                if added:
                    JOB["changed"] += 1
                    JOB["log"].append({"at": time.time(), "text": f"{rel}: " + ", ".join(added)})
                    del JOB["log"][:-200]
            except Exception as e:
                JOB["errors"].append(f"{rel}: {e}")
                del JOB["errors"][:-20]
            JOB["done"] += 1
    finally:
        JOB["running"], JOB["finished"] = False, time.time()


def start_job(rels):
    """! @brief Regroup `rels` on a background thread. @return False when one is running."""
    with _lock:
        if JOB["running"]:
            return False
        JOB.update(running=True, total=len(rels), done=0, changed=0, started=time.time(),
                   finished=None, errors=[], log=[])
    CTX["host"].thread_manager.start("book_genres", _work, list(rels))
    return True


def status_view(tr):
    """! @brief The settings block's view of the job."""
    rows = []
    if JOB["started"]:
        rows = [{"label": tr("genres.status.progress"), "value": f"{JOB['done']} / {JOB['total']}",
                 "tone": "warn" if JOB["running"] else "ok"},
                {"label": tr("genres.status.changed"), "value": JOB["changed"]}]
    if CTX["host"].get_service("tagging") is None:
        rows.append({"label": tr("genres.status.tagging"), "value": tr("genres.tagging_off"), "tone": "muted"})
    return {"busy": JOB["running"], "rows": rows,
            "log": list(JOB["log"][-30:]) + [{"at": time.time(), "text": e} for e in JOB["errors"][-5:]]}


def register(host, *, tr):
    """! @brief The book genre tree setting, the regroup route and its settings block.
    Called by the books module."""
    base = gnr.load_tree()
    cache = {"rows": None, "map": None}

    def genre_map():
        """! @brief The book genre tree: the bundled one with the Settings rules applied."""
        rows = host.config.get("books_genre_overrides") or []
        if cache["map"] is None or cache["rows"] != rows:
            cache.update(rows=[dict(r) for r in rows], map=gnr.GenreMap(base[0], base[1], rows))
        return cache["map"]
    CTX.update(host=host, genre_map=genre_map)

    host.add_config_key("books_genre_overrides", default=[], validate=gnr.clean_overrides)
    host.add_settings_field(key="books_genre_overrides", label="Book genre tree: your own rules", kind="rows",
                            pane="media", section="book",
                            columns=[{"key": "name", "label": "Genre", "placeholder": "Grimdark Fantasy"},
                                     {"key": "path", "label": "Goes under", "placeholder": "Fantasy|Dark Fantasy|Grimdark"}],
                            help="Where a book genre sits in the genre tree, levels separated by |. A rule "
                                 "can add a genre, move one (with its subgenres) or map another spelling "
                                 "onto one. The built-in tree covers the common genres.")

    def regroup(d):
        """! @brief {rel_paths: [...]} | {all: true}: regroup those books' genres (a few
        inline, with what each got) or start the background job.
        @return (reply dict, HTTP status)."""
        if host.get_service("tagging") is None:
            return {"success": False, "error": tr("genres.tagging_off")}, 503
        if d.get("all"):
            rels = [r[0] for r in host.db().execute("SELECT rel_path FROM books ORDER BY rel_path")]
        else:
            rels = [str(r).strip("/") for r in d.get("rel_paths") or [] if str(r or "").strip()]
        rels = [r for r in rels if host.check_path(r, write=True)]
        if not rels:
            return {"success": False, "error": tr("genres.nothing")}, 400
        if len(rels) <= 5 and not d.get("all"):
            items = []
            for r in rels:
                try:
                    items.append({"rel_path": r, "added": regroup_one(r)})
                except Exception as e:
                    items.append({"rel_path": r, "error": str(e)})
            return {"success": True, "items": items,
                    "message": tr("genres.done", n=sum(1 for i in items if i.get("added")))}, 200
        if not start_job(rels):
            return {"success": False, "error": tr("genres.busy")}, 409
        return {"success": True, "background": True, "message": tr("genres.started", n=len(rels))}, 200

    def api_regroup():
        """! @brief POST: see regroup()."""
        body, code = regroup(request.get_json(silent=True) or {})
        return jsonify(body), code

    def api_status():
        """! @brief GET -> {"view": the job's status view}."""
        return jsonify({"success": True, "running": JOB["running"], "view": status_view(tr)})

    host.add_route("/api/books/genres/regroup", api_regroup, methods=["POST"], feature="tab.books", level="write")
    host.add_route("/api/books/genres/status", api_status, feature="tab.books", poll=True)
    host.add_settings_section("media", "book_genres", title=tr("genres.title"), text=tr("genres.text"),
                              status_url="/api/books/genres/status", poll=3, feature="tab.books",
                              actions=[{"id": "book_genres_all", "label": tr("genres.run_all"),
                                        "run": lambda body: regroup({"all": True})[0],
                                        "confirm": tr("genres.run_all_confirm"), "level": "write"}])
    return genre_map
