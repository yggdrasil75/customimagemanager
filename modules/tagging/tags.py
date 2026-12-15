"""! @file
@brief Tags as text and as keyword-contract entries: pure functions, no app state.

Text form (what every API, UI and search token uses):

    <namespace>:<seg>[|<seg>...]      "general:1girl"   "location:usa|north carolina"

- the namespace is the text before the FIRST ":" when that text (case-insensitive) is
  one of the known namespaces; otherwise the whole text belongs to `ns` (the caller's
  default namespace, else "general"), colon and all ("re:zero" is general:re:zero);
- segments are split on "|", stripped, empty ones dropped; names keep their case and
  comparisons are case-insensitive (str.casefold);
- the canonical text always carries its namespace, so it parses back to itself.

A tag record is {"ns", "path": [seg, ...], "text": canonical, "confirmed": bool}.
Suggestions are the confirmed=False flag (the mwg-kw Applied flag in files), never a
"?" prefix; a leading "?" is read only as the legacy suggestion marker and dropped.

keywords.py stores a tag as the mwg-kw path [namespace] + segments, Applied =
confirmed, through the metadata service.
"""

## @property DEFAULT_NAMESPACES
# The namespaces a fresh install knows (setting tagging_namespaces); "general" always exists.
## @property PEOPLE_NS
# Where the names of the people a picture shows go (IPTC PersonInImage on import).
PEOPLE_NS = "people"
DEFAULT_NAMESPACES = ("general", "artist", "character", "copyright", "species", "meta",
                      "people", "location", "genre")
## @property GENERAL
# The namespace of a tag without a known prefix.
GENERAL = "general"
## @property SEP
# Between the levels of a hierarchical tag.
SEP = "|"
## @property LEGACY_MARK
# The old suggestion prefix ("?dog"): read on import, never written.
LEGACY_MARK = "?"


# -- namespaces -------------------------------------------------------------------------
def clean_namespaces(value):
    """! @brief A namespace list from a setting value: a comma-separated string, a list of
    names or a list of {"name"} rows. Names are stripped, may not hold ":" "|" or ",",
    are de-duplicated case-insensitively, and "general" is always first.
    @return [name, ...].
    """
    if isinstance(value, str):
        items = value.split(",")
    elif isinstance(value, (list, tuple)):
        items = [v.get("name", "") if isinstance(v, dict) else v for v in value]
    else:
        items = []
    out, seen = [GENERAL], {GENERAL}
    for v in items:
        name = str(v or "").strip()
        if not name or any(c in name for c in ":|,") or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        out.append(name)
    return out


def _ns_lookup(namespaces):
    """! @brief {casefolded name: configured spelling} of the known namespaces."""
    out = {n.casefold(): n for n in (namespaces or DEFAULT_NAMESPACES)}
    out.setdefault(GENERAL, GENERAL)
    return out


def known_ns(name, namespaces):
    """! @brief The configured spelling of namespace `name`, or None when unknown."""
    return _ns_lookup(namespaces).get(str(name or "").strip().casefold())


# -- text form --------------------------------------------------------------------------
def _segments(body):
    """! @brief A tag body split on "|" into stripped, non-empty segments."""
    return [s.strip() for s in str(body or "").split(SEP) if s.strip()]


def _seg(s):
    """! @brief One segment from a file: stripped, a "|" inside it becomes "/" (the text
    form cannot hold it)."""
    return str(s or "").strip().replace(SEP, "/")


def format_tag(ns, path):
    """! @brief The canonical text of a tag: "<ns>:<seg>|<seg>"."""
    return f"{ns}:{SEP.join(path)}"


def parse(text, namespaces=None, ns=None):
    """! @brief Parse a tag's text.
    @param namespaces  the known namespaces (DEFAULT_NAMESPACES when None).
    @param ns          the namespace for text without a known prefix (default general).
    @return {"ns", "path", "text"} or None for an empty tag.
    """
    look = _ns_lookup(namespaces)
    s = str(text or "").strip()
    if not s:
        return None
    head, colon, rest = s.partition(":")
    if colon and head.strip().casefold() in look:
        space, body = look[head.strip().casefold()], rest
    else:
        space, body = look.get(str(ns or "").strip().casefold(), GENERAL), s
    path = _segments(body)
    if not path:
        return None
    return {"ns": space, "path": path, "text": format_tag(space, path)}


def parse_node(text, namespaces=None):
    """! @brief A tag-tree node: "ns:" (a whole namespace) or a tag's text (that tag and
    everything below it). @return the full path [ns, seg, ...] or None."""
    s = str(text or "").strip().strip('"').strip()
    if s.endswith(":"):
        space = known_ns(s[:-1], namespaces)
        if space:
            return [space]
    p = parse(s, namespaces)
    return [p["ns"]] + p["path"] if p else None


def node_text(full):
    """! @brief The text of a node path: "ns:" for a namespace, else the tag text."""
    return f"{full[0]}:" if len(full) == 1 else format_tag(full[0], full[1:])


def key(text):
    """! @brief The case-insensitive identity of a canonical tag text."""
    return str(text or "").casefold()


def sort_key(text):
    """! @brief Lexicographic order of tag texts: casefolded, then as written."""
    return (str(text).casefold(), str(text))


def display(text, namespaces=None):
    """! @brief A tag as the UI may show it: general tags without "general:" unless the
    rest would read as another namespace."""
    p = parse(text, namespaces)
    if not p:
        return ""
    body = SEP.join(p["path"])
    if p["ns"] == GENERAL:
        head, colon, _rest = body.partition(":")
        if not (colon and known_ns(head, namespaces)):
            return body
    return p["text"]


# -- records ----------------------------------------------------------------------------
def record(ns, path, confirmed=True):
    """! @brief A tag record from a namespace and segments."""
    path = [_seg(s) for s in path if _seg(s)]
    return {"ns": ns, "path": path, "text": format_tag(ns, path), "confirmed": bool(confirmed)}


def from_full(full, namespaces=None, confirmed=True):
    """! @brief A record from a full keyword path [ns?, seg, ...]: a first segment naming a
    known namespace is the namespace (when more follow), else the tag is general and
    every segment is its path. @return None for an empty path."""
    segs = [_seg(s) for s in full or () if _seg(s)]
    if not segs:
        return None
    space = known_ns(segs[0], namespaces)
    if space and len(segs) > 1:
        return record(space, segs[1:], confirmed)
    return record(GENERAL, segs, confirmed)


def dedupe(records):
    """! @brief Records de-duplicated by identity, first spelling and order kept; a
    confirmed duplicate confirms the kept one."""
    out, at = [], {}
    for r in records:
        k = key(r["text"])
        if k in at:
            if r["confirmed"]:
                out[at[k]]["confirmed"] = True
            continue
        at[k] = len(out)
        out.append(dict(r))
    return out


def coerce(items, namespaces=None, ns=None, confirmed=True):
    """! @brief Caller input as records.
    @param items  a str (comma-separated), a list of str, or a list of {"tag", "confirmed"}
                  dicts (records are accepted too). A str with a leading "?" (the legacy
                  suggestion marker) is a suggestion; the "?" is dropped.
    @param ns     the namespace of entries without a known prefix.
    @param confirmed  the flag of entries that do not carry their own.
    """
    if items is None:
        return []
    if isinstance(items, str):
        items = items.split(",")
    elif isinstance(items, dict):
        items = [items]
    out = []
    for it in items:
        conf = confirmed
        if isinstance(it, dict):
            text = it.get("tag", it.get("text", ""))
            if it.get("confirmed") is not None:
                conf = bool(it.get("confirmed"))
            if it.get("path") and it.get("ns") and not text:
                text = format_tag(it["ns"], it["path"])
        else:
            text = it
        text = str(text or "").strip()
        if text.startswith(LEGACY_MARK):
            text, conf = text.lstrip(LEGACY_MARK).strip(), False
        p = parse(text, namespaces, ns)
        if p:
            out.append({**p, "confirmed": bool(conf)})
    return dedupe(out)


def as_api(records):
    """! @brief Records as the API returns them: [{"tag", "confirmed"}]."""
    return [{"tag": r["text"], "confirmed": bool(r["confirmed"])} for r in records]


def same(a, b):
    """! @brief Two record lists say exactly the same (order, spelling, flags)."""
    return [(r["text"], r["confirmed"]) for r in a] == [(r["text"], r["confirmed"]) for r in b]


# -- merges ------------------------------------------------------------------------------
def _keys(records):
    """! @brief The identity set of some records."""
    return {key(r["text"]) for r in records}


def union(cur, new):
    """! @brief Add tags: a new name is appended; a confirmed tag confirms a suggestion of
    the same name; a suggestion never downgrades a confirmed tag."""
    out = [dict(r) for r in cur]
    at = {key(r["text"]): i for i, r in enumerate(out)}
    for r in new:
        k = key(r["text"])
        if k in at:
            if r["confirmed"]:
                out[at[k]]["confirmed"] = True
            continue
        at[k] = len(out)
        out.append(dict(r))
    return out


def remove(cur, names):
    """! @brief Drop tags by name, confirmed or not."""
    drop = _keys(names)
    return [dict(r) for r in cur if key(r["text"]) not in drop]


def confirm(cur, names=None):
    """! @brief Confirm the named suggestions (every one when names is None)."""
    want = None if names is None else _keys(names)
    return [dict(r, confirmed=True) if want is None or key(r["text"]) in want else dict(r)
            for r in cur]


def reject(cur, names=None):
    """! @brief Drop the named suggestions (every one when names is None); confirmed tags
    stay."""
    want = None if names is None else _keys(names)
    return [dict(r) for r in cur
            if r["confirmed"] or (want is not None and key(r["text"]) not in want)]


def under(full, node):
    """! @brief A full path is the node or below it (case-insensitive)."""
    n = [s.casefold() for s in node]
    return bool(n) and [s.casefold() for s in full[:len(n)]] == n


def move(cur, src, dst, namespaces=None):
    """! @brief Rename / move a node: every tag at or below full path `src` gets `dst`
    in place of that prefix ("location:usa" -> "location:united states" moves
    "location:usa|nc" too). @return (records, changed)."""
    out, changed = [], False
    for r in cur:
        full = [r["ns"]] + r["path"]
        if under(full, src):
            nr = from_full(list(dst) + full[len(src):], namespaces, r["confirmed"])
            if nr is not None:
                changed = changed or nr["text"] != r["text"]
                out.append(nr)
                continue
        out.append(dict(r))
    return dedupe(out), changed


# -- the keyword contract -----------------------------------------------------------------
def to_tree(records):
    """! @brief Records as keyword-contract tree entries [{"path", "applied"}]."""
    return [{"path": [r["ns"]] + list(r["path"]), "applied": bool(r["confirmed"])} for r in records]


def tree_order(records):
    """! @brief Records in the order a file's tree lists them once written: grouped by
    namespace, then level by level (first-seen order, segments compared exactly as the
    tree merges them), a node before what sits below it."""
    root = {"kids": {}, "here": []}
    for r in records:
        node = root
        for seg in [r["ns"]] + list(r["path"]):
            node = node["kids"].setdefault(seg, {"kids": {}, "here": []})
        node["here"].append(r)
    out = []

    def walk(node):
        """! @brief Emit a level's records, each node before its children."""
        for child in node["kids"].values():
            out.extend(child["here"])
            walk(child)
    walk(root)
    return out


def from_tree(entries, namespaces=None):
    """! @brief Tree entries (kw.read()["tree"]) as records: confirmed = applied."""
    out = []
    for e in entries or ():
        r = from_full(e.get("path") or [], namespaces, e.get("applied", True))
        if r:
            out.append(r)
    return dedupe(out)


def from_read(data, namespaces=None, persons=()):
    """! @brief A file's tags from kw.read(): the tree is the truth when the file has one;
    otherwise the other hierarchies plus the flat keywords are imported (a legacy "?x"
    keyword is the suggestion x; a keyword equal to an imported hierarchy's leaf is
    covered by it; "ns:x" with a known ns keeps it, anything else is general), and the
    names of the people shown (IPTC PersonInImage, `persons`) as people: tags."""
    data = data or {}
    if data.get("has_tree"):
        return from_tree(data.get("tree"), namespaces)
    out = []
    for name in persons or ():
        name = str(name or "").strip()
        if name:
            out.append({"ns": PEOPLE_NS, "path": [name],
                        "text": format_tag(PEOPLE_NS, [name]), "confirmed": True})
    for segs in data.get("hierarchies") or ():
        r = from_full(segs, namespaces, True)
        if r:
            out.append(r)
    leaves = {r["path"][-1].casefold() for r in out}
    for kw in data.get("keywords") or ():
        text, conf = str(kw or "").strip(), True
        if text.startswith(LEGACY_MARK):
            text, conf = text.lstrip(LEGACY_MARK).strip(), False
        if not text or text.casefold() in leaves:
            continue
        p = parse(text, namespaces)
        if p:
            out.append({**p, "confirmed": conf})
    return dedupe(out)


def leaves(records, suggestions=False):
    """! @brief The confirmed tags' leaves (with `suggestions`, every tag's), de-duplicated
    case-insensitively: the flat keyword copy (dc:subject) and what captions / exports use."""
    out, seen = [], set()
    for r in records:
        if not (r["confirmed"] or suggestions):
            continue
        leaf = r["path"][-1]
        if leaf.casefold() not in seen:
            seen.add(leaf.casefold())
            out.append(leaf)
    return out


def write_args(records, flat=True):
    """! @brief The kw.write() arguments for a file's whole tag list: the tree always, the
    flat keywords while `flat` (else None), hierarchies None; an empty list clears the
    keywords and the hierarchies too, so no legacy copy brings tags back."""
    if not records:
        return {"tree": [], "keywords": [], "hierarchies": []}
    return {"tree": to_tree(records), "keywords": leaves(records) if flat else None,
            "hierarchies": None}
