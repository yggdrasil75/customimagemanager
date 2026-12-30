"""! @file
@brief Search & sort: extra gallery search tokens and `sort:` keys.

Filters (prefix any with '-' to negate):
  ratio:16:9             aspect ratio, approximate (+/-5%); also 16/9, 16x9, 1.78
  ratio:16:9~0.1         custom relative tolerance
  ratio:>1  ratio:1.3..1.8  ratio:portrait|landscape|square|wide|ultrawide|tall
  orient:portrait        alias of ratio:<named>
  mp:>2  pixels:<500000  megapixels / pixel count
  name:alice             person name in the image (face or body region); '*'
                         wildcard, ',' all-of, '|' any-of
  people:>=2             number of detected faces
  ext:png|jpg  path:holiday  desc:beach  artist:ann  event:wedding  lang:en
  kind:photo|video|raw|<kind>  media kind (raw = developed from a camera raw; audio, book ...
                         as modules register them)

Tags are the tagging module's (tag:, -tag:, tagpath:, sort:tagcount) and star ratings
the rating module's (rating:, -rating:, sort:rating); the filter builder offers its tag
and rating fields only while those tokens are registered.

The filter builder (search_filter.js, a funnel icon in the search box; filter_form.py, a
dialog of the desktop app) writes these tokens from a form; GET /api/search_sort/values lists indexed metadata
values (camera models) for its suggestions, GET /api/search_sort/kinds the media types this install supports.

kind: and ext: also judge the tiles other modules list (books, comics, songs).

Numbers take < <= > >= = != or a range a..b.
Sort: sort:<key> / sort:-<key>, chainable - see SORT_KEYS.
"""
import re

from flask import jsonify, request

from common import table_exists

from . import filter_form

MANIFEST = {
    "id":          "search_sort",
    "name":        "Search & Sort",
    "version":     "1.2.0",
    "description": "Gallery filters (ratio, person name, counts, "
                   "ext, text fields) and sort: keys.",
    "core":        False,
    "requires":    [],
    "pip":         [],
    "assets":      ["search_sort.js", "search_sort.css", "search_filter.js"],
}

RATIO_TOL = 0.05
NAMED_RATIOS = {
    "square":    (1 / 1.05, 1.05),
    "portrait":  (0, 1 / 1.05),
    "tall":      (0, 0.6),
    "landscape": (1.05, 1e9),
    "wide":      (1.6, 1e9),
    "ultrawide": (2.2, 1e9),
}
RATIO = "(CAST(files.width AS REAL)/files.height)"
_NUM_RE = re.compile(r"^(<=|>=|!=|<|>|=)?(-?\d+(?:\.\d+)?)$")
_OPS = {"<", "<=", ">", ">=", "=", "!="}


def _like(term):
    """! @brief Glob term -> (sql op, param): '*' wildcards become LIKE, else equality."""
    term = term.lower()
    if "*" in term:
        return "LIKE", term.replace("%", r"\%").replace("_", r"\_").replace("*", "%")
    return "=", term


def _num_clause(expr, value, conv=float):
    """! @brief `expr` against '<op>N' or 'a..b'. Returns (clause, params) or ('', [])."""
    try:
        if ".." in value:
            lo, hi = value.split("..", 1)
            return f"({expr} BETWEEN ? AND ?)", [conv(lo), conv(hi)]
        m = _NUM_RE.match(value)
        if not m:
            return "", []
        return f"({expr} {m.group(1) or '='} ?)", [conv(m.group(2))]
    except ValueError:
        return "", []


def _parse_ratio(s):
    """! @brief '16:9' / '16/9' / '16x9' / '1.78' -> float, or None."""
    m = re.match(r"^(\d+(?:\.\d+)?)\s*[:/x]\s*(\d+(?:\.\d+)?)$", s)
    try:
        if m:
            return float(m.group(1)) / float(m.group(2))
        return float(s)
    except (ValueError, ZeroDivisionError):
        return None


def ratio_clause(value):
    value = value.lower()
    if "|" in value:
        parts = [ratio_clause(v) for v in value.split("|")]
        if not parts or any(not c for c, _ in parts):
            return "", []
        return "(" + " OR ".join(c for c, _ in parts) + ")", [x for _, p in parts for x in p]
    guard = "files.height>0 AND files.width>0 AND "
    if value in NAMED_RATIOS:
        lo, hi = NAMED_RATIOS[value]
        return f"({guard}{RATIO} BETWEEN ? AND ?)", [lo, hi]
    if ".." in value:
        lo, hi = (_parse_ratio(v) for v in value.split("..", 1))
        if lo is None or hi is None:
            return "", []
        return f"({guard}{RATIO} BETWEEN ? AND ?)", [min(lo, hi), max(lo, hi)]
    m = re.match(r"^(<=|>=|<|>)(.+)$", value)
    if m:
        r = _parse_ratio(m.group(2))
        return (f"({guard}{RATIO} {m.group(1)} ?)", [r]) if r is not None else ("", [])
    tol = RATIO_TOL
    if "~" in value:
        value, t = value.split("~", 1)
        try:
            tol = abs(float(t))
        except ValueError:
            return "", []
    r = _parse_ratio(value.lstrip("="))
    if r is None:
        return "", []
    return f"({guard}{RATIO} BETWEEN ? AND ?)", [r * (1 - tol), r * (1 + tol)]


def _terms_clause(value, one):
    """! @brief Split 'a,+b,-c|d' into AND of terms; each term an OR of '|' alternatives.
    `one(alt)` -> (clause, params) for a single positive alternative."""
    clauses, params = [], []
    for term in filter(None, value.split(",")):
        neg = term.startswith("-")
        term = term.lstrip("+-")
        alts = [a for a in term.split("|") if a]
        if not alts:
            continue
        parts = [one(a) for a in alts]
        c = "(" + " OR ".join(c for c, _ in parts) + ")"
        clauses.append(("NOT " if neg else "") + c)
        params += [x for _, p in parts for x in p]
    if not clauses:
        return "", []
    return "(" + " AND ".join(clauses) + ")", params




def kind_clause(value):
    """! @brief kind:photo|video|raw|<media kind> -> (clause, params).
    photo / image = still images, raw = images developed from a camera raw,
    anything else matches files.media_kind (video, audio, book ...)."""
    parts, params = [], []
    for k in filter(None, value.lower().split("|")):
        k = filter_form.KIND_ALIASES.get(k, k)
        if k == "photo":
            parts.append("COALESCE(files.media_kind,'image')='image'")
        elif k == "raw":
            parts.append("files.rel_path IN (SELECT derived_rel FROM raws WHERE derived_rel IS NOT NULL)")
        elif re.match(r"^[a-z0-9_]+$", k):
            parts.append("COALESCE(files.media_kind,'image')=?")
            params.append(k)
    if not parts:
        return "", []
    return "(" + " OR ".join(parts) + ")", params


def kind_entry(value, entry):
    """! @brief kind: for a module's gallery entry, by the entry's own kind."""
    return entry.get("kind") in {filter_form.KIND_ALIASES.get(k, k) for k in value.lower().split("|")}


def _exts(value):
    """! @brief The extensions of an ext: value, lower case, without their dots."""
    return [e.lstrip(".").lower() for e in value.split("|") if e.strip(".")]


def ext_entry(value, entry):
    """! @brief ext: for a module's gallery entry, by the file it names."""
    name = str(entry.get("rel_path") or entry.get("filename") or "").lower()
    return name.endswith(tuple("." + e for e in _exts(value)))


def _negatable(fn):
    """! @brief Register-ready handler pair: (positive, negated)."""
    def pos(tok, value):
        return fn(value)

    def neg(tok, value):
        c, p = fn(value)
        return (f"NOT {c}", p) if c else ("", [])
    return pos, neg


def register(host):
    db = host.db

    def tr(key, **params):
        """! @brief This module's text `key` ("search.<key>" in locales/) in the request's language."""
        return host.core.t("search." + key, None, **params)

    def has(t):
        return table_exists(db(), t)

    def name_clause(value):
        tables = [t for t in ("face_regions", "body_regions") if has(t)]
        if not tables:
            return "0", []          # no people data: a name can't match anything

        def one(n):
            op, v = _like(n)
            esc = " ESCAPE '\\'" if op == "LIKE" else ""
            ors = " OR ".join(f"files.rel_path IN (SELECT rel_path FROM {t} "
                              f"WHERE lower(name) {op} ?{esc})" for t in tables)
            return f"({ors})", [v] * len(tables)
        return _terms_clause(value, one)

    def people_count():
        if not has("face_regions"):
            return None
        return ("(SELECT COUNT(*) FROM face_regions fr WHERE fr.rel_path=files.rel_path "
                "AND COALESCE(fr.not_face,0)=0)")

    def person_name_expr():
        if not has("face_regions"):
            return None
        # NULL (unnamed) last in both directions: the IS NULL key sorts first, ASC.
        e = ("(SELECT MIN(lower(name)) FROM face_regions fr "
             "WHERE fr.rel_path=files.rel_path AND name<>'')")
        return f"({e} IS NULL), {e}"

    def count_or_none(expr_fn):
        def f(value):
            e = expr_fn()
            return _num_clause(e, value) if e else ("0", [])
        return f

    def text_col(col):
        def f(value):
            return f"(lower(files.{col}) LIKE ?)", [f"%{value.lower()}%"]
        return f

    def ext_clause(value):
        exts = _exts(value)
        if not exts:
            return "", []
        return ("(" + " OR ".join("lower(files.rel_path) LIKE ?" for _ in exts) + ")",
                [f"%.{e}" for e in exts])

    filters = {
        "ratio":    (ratio_clause, "ratio:16:9 (+/-5%) | ratio:16:9~0.1 | ratio:>1 | "
                                   "ratio:1.3..1.8 | ratio:portrait|square|landscape|wide|ultrawide|tall"),
        "orient":   (ratio_clause, "orient:portrait|landscape|square - orientation"),
        "mp":       (lambda v: _num_clause("(files.width*files.height/1000000.0)", v),
                     "mp:>2 - megapixels"),
        "pixels":   (lambda v: _num_clause("(files.width*files.height)", v, int),
                     "pixels:<500000 - pixel count"),
        "name":     (name_clause, "name:alice | name:al* | name:alice,bob (both) | "
                                  "name:alice|bob (either) - named person in the image"),
        "people":   (count_or_none(people_count), "people:>=2 | people:0 - detected faces"),
        "ext":      (ext_clause, "ext:png|jpg - file extension"),
        "path":     (text_col("rel_path"), "path:holiday - path contains"),
        "desc":     (text_col("description"), "desc:beach - description contains"),
        "artist":   (text_col("artist"), "artist:ann - artist contains"),
        "event":    (text_col("event"), "event:wedding - event contains"),
        "lang":     (text_col("language"), "lang:en - language contains"),
        "kind":     (kind_clause, "kind:photo|video|raw|audio|book - media kind (raw = developed from a camera raw)"),
    }
    entry_tests = {"kind": kind_entry, "ext": ext_entry}
    for prefix, (fn, help_) in filters.items():
        pos, neg = _negatable(fn)
        test = entry_tests.get(prefix)
        host.register_search_type(prefix + ":", pos, help=help_ + f" (-{prefix}: negates)", entry=test)
        host.register_search_type("-" + prefix + ":", neg,
                                  entry=test and (lambda value, entry, test=test: not test(value, entry)))
        host.search_help.pop("-" + prefix + ":", None)

    sort_keys = {
        "width":    "files.width",
        "height":   "files.height",
        "pixels":   "(files.width*files.height)",
        "size":     "(files.width*files.height)",
        "minside":  "MIN(files.width,files.height)",
        "maxside":  "MAX(files.width,files.height)",
        "ratio":    f"(CASE WHEN files.height>0 THEN {RATIO} END)",
        "path":     "files.rel_path COLLATE NOCASE",
        "filename": "lower(replace(files.rel_path, rtrim(files.rel_path, "
                    "replace(files.rel_path, '/', '')), ''))",
        "mtime":    "files.mtime",
        "date":     "(COALESCE(files.d_actual,files.d_original,files.d_digitized) IS NULL), "
                    "COALESCE(files.d_actual,files.d_original,files.d_digitized)",
        "name":     person_name_expr,
        "person":   person_name_expr,
        "people":   people_count,
    }
    for k, e in sort_keys.items():
        host.register_sort_key(k, e)
    def api_values():
        """! @brief GET ?ns=exif&tag=Model&q=can: the most common indexed values of one
        metadata tag (the filter builder's camera suggestions), restricted to files the
        requester may see. Empty when the metadata index is absent."""
        tag = (request.args.get("tag") or "").strip()
        ns = (request.args.get("ns") or "").strip().lower()
        q = (request.args.get("q") or "").strip()
        if not tag:
            return jsonify({"success": False, "error": tr("msg.tag_required")}), 400
        d = db()
        if not has("metadata_index"):
            return jsonify({"success": True, "values": []})
        clauses, params = ["tag=? COLLATE NOCASE"], [tag]
        if ns:
            clauses.append("ns=?"); params.append(ns)
        if q:
            clauses.append("value LIKE ? COLLATE NOCASE"); params.append(f"%{q}%")
        vc, vp = host.files_clause("rel_path")
        clauses += vc; params += vp
        rows = d.execute("SELECT value, COUNT(*) AS n FROM metadata_index WHERE "
                         + " AND ".join(clauses)
                         + " GROUP BY value COLLATE NOCASE ORDER BY n DESC, value LIMIT 50",
                         params).fetchall()
        return jsonify({"success": True, "values": [{"value": r[0], "count": r[1]} for r in rows]})
    host.add_route("/api/search_sort/values", api_values, feature="tab.gallery")

    def api_kinds():
        """! @brief GET: the media types the filter offers, each with its file types."""
        return jsonify({"success": True, "kinds": filter_form.media_kinds(host)})
    host.add_route("/api/search_sort/kinds", api_kinds, feature="tab.gallery")

    filter_form.register(host, tr=tr)
    host.add_asset("search_sort.js")
    host.add_asset("search_sort.css", kind="css")
    host.add_asset("search_filter.js")