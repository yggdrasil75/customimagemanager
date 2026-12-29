"""! @file
@brief Comics - a comic is a folder of ordered page images plus comic-level
metadata (comic.json is the portable source of truth; the `comics` table
and files.comic_folder are caches rebuilt from it on index). Moved out of
manager.py; core names are bound in register() (see _bind).

A comic's tags are the tagging module's: those of the archive file, or of a folder
comic's cover page (the comic editor's "Tags" field reads and writes them through the
`tagging` feature; the page pipeline adds its merged tags as suggestions through the
service). Without tagging the field is left out and no tags are written. comic.json
and the comics table no longer hold tags: an old comic.json "tags" key is read by the
comic_metadata module's keyword home (the cover page) until tagging first writes it.

Also owns the archive side (cbz/cbr/cb7 read through the books module's
format hook, see comic_pages.py) and the comic reader modal + JS.
"""
import json
import os
import time

from flask import request, jsonify

from . import comic_pages as cp

COMIC_SCHEMA = "mm.comic/1"
HOST = None
_db = state = MEDIA_DIR = get_safe_path = read_jxl = _to_bgr = read_metadata = None
update_file = access_logger = _rel = mt = _llm_call = _run_pipeline_on = None
_apply_pipeline_result = DEFAULT_PIPELINE = None


def tr(key, **params):
    """! @brief This module's text `key` ("comics.<key>" in locales/) in the request's language."""
    return HOST.core.t("comics." + key, None, **params)


def _pipe():
    svc = HOST.get_service("pipeline")
    if not svc:
        raise RuntimeError("Smart Tag pipeline module is disabled")
    return svc


def _bind(host):
    c = host.core
    globals().update({
        "HOST": host, "_db": host.db, "state": host.config, "MEDIA_DIR": host.media_dir,
        "get_safe_path": host.safe_path, "read_jxl": c.read_image, "_to_bgr": c.to_bgr,
        "read_metadata": c.read_metadata, "update_file": c.update_file,
        "access_logger": host.logger, "_rel": c.rel, "mt": host.media, "_llm_call": lambda *a, **k: (host.get_service("llm") or {"call": lambda *x, **y: None})["call"](*a, **k),
        "_run_pipeline_on": lambda *a, **k: _pipe()["run"](*a, **k),
        "_apply_pipeline_result": lambda *a, **k: _pipe()["apply"](*a, **k),
        "DEFAULT_PIPELINE": (host.get_service("pipeline") or {}).get("default_tree", {}),
    })


# in <folder>/comic.json (the portable source of truth); the `comics` table and
# the files.comic_folder column are caches rebuilt from it on index.

def _tag_rel(target: str, data: dict | None = None) -> str:
    """! @brief The file carrying a comic's tags: the archive itself, or a folder comic's
    cover page ("" when the folder has no pages)."""
    if data is None:
        return target
    return _cm().comic_json.cover(target, data)


def _tag_display(tg, text: str) -> str:
    """! @brief A tag as the editor shows it: a general tag without "general:" (unless the
    rest would read as another namespace)."""
    p = tg.parse(text)
    if not p or p["ns"] != "general":
        return text
    body = "|".join(p["path"])
    inner = tg.parse(body)
    return body if inner and inner["ns"] == "general" else text


def _tag_list(rel: str):
    """! @brief A comic's confirmed tags as the editor shows them, or None when tagging is
    off, the requester may not read tags, or there is no file."""
    api, tg = HOST.feature_api("tagging"), HOST.get_service("tagging")
    if api is None or tg is None or not rel:
        return None
    try:
        tags = api.get(rel)
    except PermissionError:
        return None
    return [_tag_display(tg, t["tag"]) for t in tags if t["confirmed"]]


def _write_tags(rel: str, value) -> bool:
    """! @brief The editor's "Tags" text as the file's confirmed tags (its suggestions not
    named in it are kept). @return True when written; False when tagging is off, the
    requester may not write tags, or the write failed."""
    api, tg = HOST.feature_api("tagging"), HOST.get_service("tagging")
    if api is None or tg is None or not rel:
        return False
    new = [t.strip() for t in str(value or "").split(",") if t.strip()]
    keys = set()
    for t in new:
        p = tg.parse(t)
        if p:
            keys.add(p["text"].casefold())
    try:
        keep = [{"tag": c["tag"], "confirmed": False} for c in api.get(rel)
                if not c["confirmed"] and c["tag"].casefold() not in keys]
        res = api.set(rel, [{"tag": t, "confirmed": True} for t in new] + keep)
    except PermissionError:
        return False
    return bool(res.get("success"))


def _cm():
    """! @brief The comic_metadata service (comic.json and ComicInfo.xml formats)."""
    return HOST.get_service("comic_metadata")

def _comic_json_path(folder: str) -> str:
    """! @brief Resolve a folder's comic.json path (safe-joined under MEDIA_DIR)."""
    return _cm().comic_json.path(folder)

def _auto_pages(folder: str) -> list:
    """! @brief Library asset filenames directly inside a folder, sorted ([] if missing)."""
    return _cm().comic_json.auto_pages(folder)

def _load_comic_json(folder: str) -> dict | None:
    """! @brief Load a folder's comic.json, or None if absent/unreadable."""
    return _cm().comic_json.load(folder)

def _write_comic_json(folder: str, data: dict) -> bool:
    """! @brief Write a folder's comic.json. @return True on success."""
    return _cm().comic_json.write(folder, data)

def _set_comic_membership(folder: str) -> None:
    """! @brief Flag a folder's page files as comic members so they leave the flat gallery."""
    if not folder:
        return
    update_file(where=("rel_path > ? AND rel_path < ? AND instr(substr(rel_path, ?), '/') = 0 "
                       "AND COALESCE(comic_folder, '') <> ?",
                       (folder + "/", folder + "0", len(folder) + 2, folder)),
                db={"comic_folder": folder}, dont_write=True)

def _write_comic_page_count(folder: str, data: dict) -> None:
    """!
    @brief Write prism:PageCount into the comic's cover-page XMP so the count travels with the file.
    @note Best-effort; leaves tags/description/regions untouched. No-op if the cover can't be resolved.
    """
    try:
        pages = _comic_ordered_pages(folder, data)
        if not pages:
            return
        cover = data.get("cover") or pages[0]
        cover_rel = f"{folder}/{cover}" if folder else cover
        fp = get_safe_path(MEDIA_DIR, cover_rel)
        if not fp or not os.path.exists(fp):
            return
        update_file(fp, set={"page_count": len(pages)})
    except Exception as e:
        access_logger.warning(f"_write_comic_page_count {folder}: {e}")

def _upsert_comic_row(folder, data):
    pages = data.get("pages") or _auto_pages(folder)
    _db().execute("""
        INSERT INTO comics(folder,title,author,description,characters,cover,page_order,created,mtime)
        VALUES(?,?,?,?,?,?,?,?,?)
        ON CONFLICT(folder) DO UPDATE SET
            title=excluded.title, author=excluded.author, description=excluded.description,
            characters=excluded.characters, cover=excluded.cover,
            page_order=excluded.page_order, mtime=excluded.mtime
    """, (folder, data.get("title", ""), data.get("author", ""), data.get("description", ""),
          json.dumps(data.get("characters", [])),
          data.get("cover", pages[0] if pages else ""), json.dumps(pages),
          data.get("created", time.time()), time.time()))
    _db().commit()

def _comic_ordered_pages(folder, data=None):
    """! @brief Declared order, dropping missing files and appending any new ones."""
    return _cm().comic_json.ordered_pages(folder, data)

def _scan_comics() -> None:
    """! @brief Walk MEDIA_DIR for comic.json files and rebuild the comics cache."""
    found = {}
    for root, dirs, files in os.walk(MEDIA_DIR):
        dirs[:] = [d for d in dirs if not d.startswith('.') and d != 'runs']
        if 'comic.json' in files:
            rel = _rel(root)
            if rel == '.':
                continue   # don't treat the whole library as one comic
            data = _load_comic_json(rel)
            if data is not None:
                found[rel] = data
    existing = {r["folder"] for r in _db().execute("SELECT folder FROM comics").fetchall()}
    for folder, data in found.items():
        _upsert_comic_row(folder, data)
        _set_comic_membership(folder)
    for gone in existing - set(found):
        _db().execute("DELETE FROM comics WHERE folder=?", (gone,))
        update_file(where=("comic_folder=?", (gone,)), db={"comic_folder": ""},
                    dont_write=True, commit=False)
    _db().commit()
    access_logger.info(f"Comic scan: {len(found)} comic(s)")

def _comic_folder_set() -> set:
    """! @brief Set of all folders currently registered as comics."""
    return {r["folder"] for r in _db().execute("SELECT folder FROM comics").fetchall()}


def _merge_comic_analyses(folder, page_analyses, summarize=True):
    """! @brief Aggregate per-page pipeline analyses into comic-level metadata.

    - tags: union across all pages (order-preserving, deduped), added to the
      comic's cover page as suggestions through the tagging service (skipped while
      tagging is off); returned in the dict, not kept in comic.json
    - characters: distinct subject labels across pages, each with the longest
      per-page description seen for that label (a reasonable 'best' blurb)
    - description: per-page scene summaries joined into a synopsis; if
      `summarize` and an LLM is configured, condensed into a short series blurb
    Writes the result into comic.json + the comics DB row. Returns the dict.
    """
    all_tags, seen = [], set()
    characters = {}            # label -> best (longest) description
    page_lines = []
    for idx, (page, analysis) in enumerate(page_analyses):
        for t in analysis.get("tags", []):
            if t and t.lower() not in seen:
                all_tags.append(t); seen.add(t.lower())
        for s in analysis.get("subjects", []):
            label = (s.get("label") or "").strip()
            if not label:
                continue
            desc = (s.get("detail") or "").strip()
            if label not in characters or len(desc) > len(characters[label]):
                characters[label] = desc
        scene = (analysis.get("summary") or "").strip()
        if scene:
            page_lines.append(f"Page {idx + 1}: {scene}")

    synopsis = "\n".join(page_lines)
    if summarize and synopsis and state.get("oai_endpoint") and state.get("oai_model"):
        try:
            prompt = ("Below are one-line summaries of each page of a comic, in order. "
                      "Write a short synopsis (2-4 sentences) of the comic as a whole.\n\n"
                      + synopsis)
            condensed = (_llm_call(prompt, None, "text") or "").strip()
            if condensed:
                synopsis = condensed
        except Exception as e:
            access_logger.warning(f"comic synopsis {folder}: {e}")

    data = _load_comic_json(folder) or {}
    data["characters"] = sorted(characters.keys())
    data["character_notes"] = characters          # label -> blurb
    data["description"] = synopsis
    if "pages" not in data:
        data["pages"] = _comic_ordered_pages(folder)
    data.setdefault("schema", COMIC_SCHEMA)
    _write_comic_json(folder, data)
    _upsert_comic_row(folder, data)
    tg = HOST.get_service("tagging")
    rel = _tag_rel(folder, data)
    if tg is not None and all_tags and rel:
        res = tg.add(rel, all_tags, confirmed=False)
        if not res.get("success"):
            access_logger.warning(f"comic tags {folder}: {res.get('error')}")
    return dict(data, tags=all_tags)


def api_comic_get():
    """! @brief A folder comic (title, cover, pages); not found for a folder the access
    policies hide."""
    folder = request.args.get("folder", "").strip()
    data = _load_comic_json(folder) if get_safe_path(MEDIA_DIR, folder) else None
    if data is None:
        return jsonify({"success": False, "error": tr("msg.not_a_comic")})
    pages = _comic_ordered_pages(folder, data)
    return jsonify({"success": True,
                    "comic": {"folder": folder,
                              "title": data.get("title", ""),
                              "author": data.get("author", ""),
                              "description": data.get("description", ""),
                              "tags": _tag_list(_tag_rel(folder, data)) or [],
                              "characters": data.get("characters", []),
                              "cover": data.get("cover", pages[0] if pages else "")},
                    "pages": [folder + "/" + p for p in pages]})

def api_comic_create():
    d = request.json or {}
    folder = (d.get("folder", "") or "").strip().strip('/')
    if not folder:
        return jsonify({"success": False, "error": tr("msg.folder_required")})
    if not get_safe_path(MEDIA_DIR, folder):
        return jsonify({"success": False, "error": tr("msg.invalid_folder")})
    pages = _auto_pages(folder)
    if not pages:
        return jsonify({"success": False, "error": tr("msg.no_images")})
    data = {"schema": COMIC_SCHEMA,
            "title": d.get("title") or folder.split('/')[-1],
            "author": d.get("author", ""), "description": d.get("description", ""),
            "characters": d.get("characters", []),
            "cover": pages[0], "pages": pages, "created": time.time()}
    if not _write_comic_json(folder, data):
        return jsonify({"success": False, "error": tr("msg.write_failed")})
    _upsert_comic_row(folder, data)
    _set_comic_membership(folder)
    _write_comic_page_count(folder, data)
    if d.get("tags"):
        _write_tags(_tag_rel(folder, data), _list_text(d["tags"]))
    return jsonify({"success": True, "folder": folder})

def api_comic_update():
    d = request.json or {}
    folder = (d.get("folder", "") or "").strip().strip('/')
    data = _load_comic_json(folder)
    if data is None:
        return jsonify({"success": False, "error": tr("msg.not_a_comic")})
    for k in ("title", "author", "description", "characters", "cover", "pages"):
        if k in d:
            data[k] = d[k]
    data["schema"] = COMIC_SCHEMA
    _write_comic_json(folder, data)
    _upsert_comic_row(folder, data)
    _write_comic_page_count(folder, data)
    if "tags" in d:
        _write_tags(_tag_rel(folder, data), _list_text(d["tags"]))
    return jsonify({"success": True})

def api_comic_delete():
    """! @brief Unpackage a comic (keeps all images, just removes comic status)."""
    folder = (request.json.get("folder", "") or "").strip().strip('/')
    p = _comic_json_path(folder)
    if p and os.path.exists(p):
        os.remove(p)
    _db().execute("DELETE FROM comics WHERE folder=?", (folder,))
    update_file(where=("comic_folder=?", (folder,)), db={"comic_folder": ""}, dont_write=True)
    return jsonify({"success": True})

def comic_pipeline_route():
    """! @brief Run the pipeline across every page of a comic IN ORDER, store each page's
    result, then merge tags / characters / description up to the comic level.
    Expects {"folder": "<comic folder rel path>"}. Uses the comic pipeline tree
    if configured (state['comic_pipeline_tree']), else the default tree."""
    folder = (request.json.get("folder") or "").strip().strip("/")
    if not folder:
        return jsonify({"success": False, "error": tr("msg.no_folder")})
    if not state.get("oai_endpoint") or not state.get("oai_model"):
        return jsonify({"success": False, "error": tr("msg.no_llm")})
    pages = _comic_ordered_pages(folder)
    if not pages:
        return jsonify({"success": False, "error": tr("msg.no_pages")})
    tree = state.get("comic_pipeline_tree") or state.get("pipeline_tree") or DEFAULT_PIPELINE
    total = len(pages)
    page_analyses, errors, why = [], [], ""
    for i, page in enumerate(pages):
        rel = f"{folder}/{page}"
        fp = get_safe_path(MEDIA_DIR, rel)
        if not fp or not os.path.exists(fp):
            errors.append(page); continue
        try:
            img = read_jxl(fp)
            if img is None:
                errors.append(page); continue
            def _prog(msg, i=i): HOST.set_status(f"Comic {i+1}/{total}: {msg}")
            analysis = _run_pipeline_on(_to_bgr(img), fp, tree, _prog)
            _apply_pipeline_result(fp, analysis)      # store per-page result too
            page_analyses.append((page, analysis))
        except Exception as e:
            errors.append(page)
            why = str(e)
            access_logger.error(f"comic_pipeline {rel}: {e}")
    if not page_analyses:
        HOST.set_status("Ready.")
        return jsonify({"success": False, "errors": errors, "error": why or tr("msg.no_pages")})
    HOST.set_status("Merging comic...")
    merged = _merge_comic_analyses(folder, page_analyses,
                                   summarize=request.json.get("summarize", True))
    HOST.set_status("Ready.")
    return jsonify({"success": True, "pages_done": len(page_analyses),
                    "errors": errors, "comic": {
                        "tags": merged.get("tags", []),
                        "characters": merged.get("characters", []),
                        "description": merged.get("description", "")}})


# -- unified viewer/editor API: folder comics and archive comics look the same --
# ComicInfo field <-> comic.json key, so one editor serves both kinds. "Tags" is
# neither: it is the tagging module's (see _tag_list / _write_tags).
_FOLDER_MAP = {"Title": "title", "Writer": "author", "Summary": "description",
               "Characters": "characters"}
_LIST_KEYS = {"characters"}
## @property TAGS_FIELD
# The editor field that shows / edits the comic's tags through the tagging module.
TAGS_FIELD = "Tags"


def _list_text(v):
    """! @brief A list (or comma text) as comma-separated text."""
    return ", ".join(str(x) for x in v) if isinstance(v, (list, tuple)) else str(v or "")


def _tags_into(vals, rel):
    """! @brief The editor's "Tags" value from the tagging module; the field is left out
    when tagging is off or not allowed (an archive's raw ComicInfo Tags is not shown:
    it is the flat copy the tagging module keeps in step)."""
    tags = _tag_list(rel)
    if tags is None:
        vals.pop(TAGS_FIELD, None)
    else:
        vals[TAGS_FIELD] = ", ".join(tags)


def _tags_result(res, rel, value):
    """! @brief Write the editor's "Tags" through the tagging module and report it in a
    write reply's written / skipped lists."""
    if _write_tags(rel, value):
        res.setdefault("written", []).append({"tag": TAGS_FIELD, "value": value})
    else:
        res.setdefault("skipped", []).append({"tag": TAGS_FIELD, "reason": tr("msg.tags_not_written")})


def _folder_values(data):
    out = {}
    for ci, key in _FOLDER_MAP.items():
        v = data.get(key, "")
        out[ci] = ", ".join(v) if isinstance(v, list) else (v or "")
    return out


def _archive_row(rel):
    return _db().execute("SELECT fmt, reader, title, page_count FROM books WHERE rel_path=?",
                         (rel,)).fetchone()


def archive_pages(rel):
    """! @brief The pages of a comic archive, numbered as the reader shows them.
    @return (how many, fn(n) -> BGR picture or None), or None when `rel` is no such archive."""
    row, ap = _archive_row(rel), get_safe_path(MEDIA_DIR, rel)
    if row is None or not ap or not os.path.exists(ap):
        return None
    fmt = row["fmt"]
    names = None if fmt == "pdf" else cp.BOOKS["comic_page_names"](ap, fmt)
    return (int(row["page_count"] or 0) if names is None else len(names),
            lambda n: cp.page_bgr(ap, fmt, n, page_names=names))


def _mirror_archive(rel, fmt):
    """! @brief Bring an archive's shelf row in step with its ComicInfo.xml, so the next
    book edit does not write older values back over it."""
    bm = HOST.get_service("book_metadata")
    if bm is None:
        return
    fields = bm.file_fields(bm.read(rel, fmt=fmt, covers=False))
    fields.pop("identifiers", None)
    if not fields["title"]:
        fields.pop("title")
    update_file(rel, set=fields, dont_write=True)


def api_comics_schema():
    return jsonify({"success": True, "schema": _cm().comicinfo.schema()})


def api_comics_open():
    """! @brief Everything the viewer + editor need for one comic: kind, title, page
    image URLs, ComicInfo-shaped values, and whether metadata is writable."""
    target = request.args.get("target", "").strip()
    if not get_safe_path(MEDIA_DIR, target):
        return jsonify({"success": False, "error": tr("msg.not_a_comic")})
    row = _archive_row(target)
    if row is not None:
        fmt = row["fmt"]
        ap = get_safe_path(MEDIA_DIR, target)
        n = int(row["page_count"] or 0)
        info = _cm().comicinfo.read(ap, fmt) if ap and os.path.exists(ap) else {"values": {}, "writable": False}
        vals = dict(info["values"]); vals.setdefault("PageCount", str(n))
        _tags_into(vals, target)
        return jsonify({"success": True, "kind": "archive", "target": target, "fmt": fmt,
                        "pipeline": HOST.has_service("pipeline"),
                        "title": vals.get("Title") or row["title"] or os.path.basename(target),
                        "pages": [f"/api/books/page/{target}?n={i}" for i in range(n)],
                        "thumbs": [f"/api/books/page/{target}?n={i}&dpi=72" for i in range(n)],
                        "values": vals, "writable": bool(info.get("writable")),
                        "note": "" if info.get("writable") else f"{fmt} archives are read-only"})
    data = _load_comic_json(target)
    if data is None:
        return jsonify({"success": False, "error": tr("msg.not_a_comic")})
    pages = _comic_ordered_pages(target, data)
    full = [target + "/" + p for p in pages]
    vals = _folder_values(data); vals["PageCount"] = str(len(pages))
    _tags_into(vals, _tag_rel(target, data))
    return jsonify({"success": True, "kind": "folder", "target": target, "fmt": "folder",
                    "pipeline": HOST.has_service("pipeline"),
                    "title": data.get("title") or target.split("/")[-1],
                    "pages": [f"/api/file/{p}" for p in full], "thumbs": [f"/api/thumb/{p}" for p in full],
                    "page_files": full, "cover": data.get("cover", pages[0] if pages else ""),
                    "values": vals, "writable": True, "note": ""})


def api_comics_write():
    d = request.json or {}
    target = (d.get("target") or "").strip()
    patch = dict(d.get("patch") or {})
    tags = patch.pop(TAGS_FIELD) if TAGS_FIELD in patch else None   # the tagging module's
    row = _archive_row(target)
    if row is not None:
        ap = get_safe_path(MEDIA_DIR, target)
        if not ap or not os.path.exists(ap):
            return jsonify({"success": False, "error": tr("msg.file_missing")}), 404
        # the tags first: their write goes through the book writer, which rewrites the
        # archive's ComicInfo from the shelf row; the editor's own fields go on top
        done = {}
        if tags is not None:
            _tags_result(done, target, tags)
        res = {"written": [], "skipped": []}
        if patch:
            try:
                res = _cm().comicinfo.write(ap, row["fmt"], patch)
            except Exception as e:
                return jsonify({"success": False, "error": str(e)}), 500
        if res.get("written"):
            _mirror_archive(target, row["fmt"])
        for k in ("written", "skipped"):
            res[k] = list(res.get(k) or []) + done.get(k, [])
        return jsonify({"success": True, **res})
    data = _load_comic_json(target)
    if data is None:
        return jsonify({"success": False, "error": tr("msg.not_a_comic")})
    written = []
    for ci, key in _FOLDER_MAP.items():
        if ci in patch:
            v = patch[ci] or ""
            data[key] = [t.strip() for t in str(v).split(",") if t.strip()] if key in _LIST_KEYS else str(v)
            written.append({"tag": ci, "value": v})
    if not _write_comic_json(target, data):
        return jsonify({"success": False, "error": tr("msg.write_failed_lc")}), 500
    _upsert_comic_row(target, data)
    res = {"written": written,
           "skipped": [{"tag": k, "reason": "folder comics keep Title/Writer/Summary/Tags/Characters"}
                       for k in patch if k not in _FOLDER_MAP]}
    if tags is not None:
        _tags_result(res, _tag_rel(target, data), tags)
    return jsonify({"success": True, **res})