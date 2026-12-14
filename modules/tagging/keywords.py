"""! @file
@brief Keywords as the tagging module keeps them in a file's metadata: the mwg-kw
keyword tree (each node's Applied flag: confirmed or suggested), the flat keyword list
(dc:subject, read with the copies other programs keep: ACDSee, PRISM) and the other
hierarchical stores (Lightroom lr:hierarchicalSubject, digiKam:TagsList).

Only plain XMP properties pass between this module and the metadata module: read with
`metadata.read(rel, ["xmp:*"])` and written with `metadata.write(rel, {...})`. The
metadata module knows nothing of keywords; it keeps every write sound: the MWG copies
of dc:subject inside the file (IPTC Keywords, XPKeywords, the embedded packet) and a
format's own keyword slot (a song's, a book's) follow dc:subject, and a file without a
sidecar reads as what its legacy blocks say.
"""

import re

## @property MWG_KW_NS
# The MWG keywords namespace (its prefix and URI).
MWG_KW_NS = "mwg-kw"
MWG_KW_URI = "http://www.metadataworkinggroup.com/schemas/keywords/"

## @property KW_ROOT
# The struct root of the keyword tree as exiv2 names it.
KW_ROOT = "Xmp.mwg-kw.Keywords"
## @property _HIER
# The top-level node list below the root.
_HIER = KW_ROOT + "/mwg-kw:Hierarchy"
_KEYWORD = "/mwg-kw:Keyword"
_APPLIED = "/mwg-kw:Applied"
_CHILDREN = "/mwg-kw:Children"
## @property _NODE_RE
# One node key: the Hierarchy index, then any Children indices.
_NODE_RE = re.compile(r"^Xmp\.mwg-kw\.Keywords/mwg-kw:Hierarchy\[(\d+)\]((?:/mwg-kw:Children\[\d+\])*)$")
_CHILD_IDX_RE = re.compile(r"\[(\d+)\]")

DC_SUBJECT = "Xmp.dc.subject"
LR_KEY = "Xmp.lr.hierarchicalSubject"
DIGIKAM_KEY = "Xmp.digiKam.TagsList"
## @property FLAT_COPIES
# Other flat keyword lists a sidecar may carry (read with dc:subject, kept in step on write).
FLAT_COPIES = ("Xmp.acdsee.Keywords", "Xmp.prism.Keyword")
_BAG = 'type="Bag"'


def _as_list(v):
    """! @brief A raw XMP value as a list of stripped, non-empty strings."""
    if v is None:
        return []
    items = v if isinstance(v, (list, tuple)) else [v]
    return [str(x).strip() for x in items if str(x).strip()]


def _truth(v):
    """! @brief An XMP boolean ("True" / "False") as a bool, None when absent or unreadable."""
    s = str(v).strip().lower() if v is not None else ""
    if s in ("true", "1", "yes"):
        return True
    if s in ("false", "0", "no"):
        return False
    return None


def _dedupe(items):
    """! @brief Strings de-duplicated case-insensitively, first spelling and order kept."""
    out, seen = [], set()
    for s in items:
        s = str(s).strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out


def _split(text, seps):
    """! @brief A keyword path split on any of `seps` into stripped, non-empty segments."""
    s = str(text or "")
    for sep in seps[1:]:
        s = s.replace(sep, seps[0])
    return [p.strip() for p in s.split(seps[0]) if p.strip()]


# -- the tree ---------------------------------------------------------------------
def parse_tree(raw):
    """! @brief The mwg-kw tree of a raw XMP dict ({'Xmp.ns.Prop': value}, exiv2 keys).
    @return (entries, has_tree): entries are {"path", "applied"} for every leaf and every
            interior node whose Applied flag is true, in document order; has_tree is
            True when the file carries the keyword struct at all.
    """
    raw = raw or {}
    has_tree = any(k == KW_ROOT or k.startswith(KW_ROOT + "/") for k in raw)
    nodes = {}  # node key -> (sort key, name, applied flag or None)
    for k, v in raw.items():
        if not k.endswith(_KEYWORD):
            continue
        node = k[:-len(_KEYWORD)]
        m = _NODE_RE.match(node)
        if not m:
            continue
        name = str(v).strip()
        if not name:
            continue
        order = (int(m.group(1)),) + tuple(int(x) for x in _CHILD_IDX_RE.findall(m.group(2)))
        nodes[node] = (order, name, _truth(raw.get(node + _APPLIED)))
    parents = set()
    for node in nodes:
        i = node.rfind(_CHILDREN + "[")
        if i > 0:
            parents.add(node[:i])
    out = []
    for node in sorted(nodes, key=lambda n: nodes[n][0]):
        _order, _name, flag = nodes[node]
        interior = node in parents
        if interior and flag is not True:
            continue
        chain, cur = [], node
        while cur:
            if cur not in nodes:
                chain = []  # a node whose parent has no keyword: unreadable branch
                break
            chain.append(nodes[cur][1])
            i = cur.rfind(_CHILDREN + "[")
            cur = cur[:i] if i > 0 else ""
        if chain:
            out.append({"path": list(reversed(chain)),
                        "applied": True if interior else (flag is not False)})
    return out, has_tree


def _norm_entries(tree):
    """! @brief Caller entries as clean {"path": [str], "applied": bool} (empty paths dropped)."""
    out = []
    for e in tree or []:
        if isinstance(e, dict):
            path, applied = e.get("path"), e.get("applied", True)
        else:
            path, applied = e, True
        segs = [str(s).strip() for s in (path or []) if str(s).strip()]
        if segs:
            out.append({"path": segs, "applied": bool(applied)})
    return out


def _nest(entries):
    """! @brief Entries merged into nested nodes [{"name", "applied", "children"}],
    first-seen order kept; a node is applied when any entry naming it is."""
    roots = []
    for e in entries:
        level, last = roots, len(e["path"]) - 1
        for i, seg in enumerate(e["path"]):
            node = next((n for n in level if n["name"] == seg), None)
            if node is None:
                node = {"name": seg, "applied": False, "listed": False, "children": []}
                level.append(node)
            if i == last:
                node["listed"] = True
                node["applied"] = node["applied"] or e["applied"]
            level = node["children"]
    return roots


def build_patch(tree):
    """! @brief An update_file xmp= patch (insertion-ordered) that writes the tree.
    Array nodes are declared ('type="Bag"') before their items, as exiv2 needs.
    @return {} when the tree is empty.
    """
    roots = _nest(_norm_entries(tree))
    patch = {}
    if not roots:
        return patch

    def emit(base, nodes):
        patch[base] = _BAG
        for i, n in enumerate(nodes, 1):
            key = f"{base}[{i}]"
            patch[key + _KEYWORD] = n["name"]
            patch[key + _APPLIED] = "True" if (n["listed"] and n["applied"]) else "False"
            if n["children"]:
                emit(key + _CHILDREN, n["children"])
    emit(_HIER, roots)
    return patch


# -- flat lists and other hierarchies ---------------------------------------------
def flat_from_xmp(raw):
    """! @brief dc:subject, then the sidecar's other flat keyword copies, de-duplicated."""
    raw = raw or {}
    items = _as_list(raw.get(DC_SUBJECT))
    for k in FLAT_COPIES:
        items += _as_list(raw.get(k))
    return _dedupe(items)


def hierarchies_from_xmp(raw):
    """! @brief lr:hierarchicalSubject ("a|b") and digiKam:TagsList ("a/b") as segment lists,
    de-duplicated by their segments (case-insensitive), source order kept."""
    raw = raw or {}
    found = [_split(v, ("|",)) for v in _as_list(raw.get(LR_KEY))]
    found += [_split(v, ("/", "\\")) for v in _as_list(raw.get(DIGIKAM_KEY))]
    out, seen = [], set()
    for segs in found:
        key = "\x00".join(s.lower() for s in segs)
        if segs and key not in seen:
            seen.add(key)
            out.append(segs)
    return out


def _paths(entries):
    """! @brief Hierarchy entries (segment lists or {"path"} dicts) as clean segment lists."""
    return [e["path"] for e in _norm_entries(entries)]


def _token(ref):
    """! @brief A metadata.read key ("xmp:dc:subject", "xmp:mwg-kw:Keywords/...") as the
    XMP token ("Xmp.dc.subject", "Xmp.mwg-kw.Keywords/...")."""
    k = ref[4:] if ref.startswith("xmp:") else ref
    head, _sep, path = k.partition(":")
    return f"Xmp.{head}.{path}"


class KeywordFields:
    """! @brief A file's keyword stores, read and written as XMP properties through the
    metadata service. @param host  the module host."""

    def __init__(self, host):
        self.host = host

    def _md(self):
        """! @brief The metadata service (looked up per call), or None while it is off."""
        return self.host.get_service("metadata")

    def raw(self, rel):
        """! @brief {XMP token: value} of a file (its sidecar, else what its own blocks say)."""
        md = self._md()
        if md is None:
            return {}
        vals = md.read(rel, ["xmp:*"]) or {}
        return {_token(k): v for k, v in vals.items()}

    @staticmethod
    def shape(raw):
        """! @brief {"tree", "has_tree", "keywords", "hierarchies"} of raw XMP."""
        tree, has_tree = parse_tree(raw)
        return {"tree": tree, "has_tree": has_tree, "keywords": flat_from_xmp(raw),
                "hierarchies": hierarchies_from_xmp(raw)}

    def read(self, rel):
        """! @brief The file's keyword stores (see shape)."""
        try:
            return self.shape(self.raw(rel))
        except FileNotFoundError:
            return self.shape({})

    def write(self, rel, tree=None, keywords=None, hierarchies=None):
        """! @brief Replace the stores given (None leaves one untouched) as XMP properties.
        @return {"success", "changed", "error"?}."""
        md = self._md()
        if md is None:
            return {"success": False, "changed": [],
                    "error": self.host.core.t("tagging.msg.no_metadata", None)}
        if tree is None and keywords is None and hierarchies is None:
            return {"success": True, "changed": []}
        raw = self.raw(rel)
        changed = []
        if tree is not None and any(k == KW_ROOT or k.startswith(KW_ROOT + "/") for k in raw):
            # the struct is replaced whole: cut the old one first (a write only adds)
            res = md.write(rel, {"xmp:" + KW_ROOT: None})
            if not res.get("success"):
                return {"success": False, "changed": changed, "error": res.get("error")}
            changed += list(res.get("changed") or [])
        patch = dict(build_patch(tree)) if tree is not None else {}
        if keywords is not None:
            patch[DC_SUBJECT] = _dedupe(keywords) or None
        if hierarchies is not None:
            segs = _paths(hierarchies)
            patch[LR_KEY] = ["|".join(s) for s in segs] or None
            if DIGIKAM_KEY in raw:
                patch[DIGIKAM_KEY] = ["/".join(s) for s in segs] or None
        # a None for a property the file lacks is nothing to do, but for dc:subject: written
        # (even empty) its copies elsewhere follow (other programs' keyword and person lists)
        patch = {k: v for k, v in patch.items() if v is not None or k in raw or k == DC_SUBJECT}
        if not patch:
            return {"success": True, "changed": changed}
        res = md.write(rel, {"xmp:" + k: v for k, v in patch.items()})
        changed += list(res.get("changed") or [])
        out = {"success": bool(res.get("success")), "changed": changed}
        if not res.get("success"):
            out["error"] = res.get("error") or self.host.core.t("errors.save_failed", None)
        return out
