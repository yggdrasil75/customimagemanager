"""! @file
@brief Keywords: the mwg-kw keyword tree, the flat keyword list (MWG "Keywords":
dc:subject and the copies MWG names) and the other hierarchical keyword stores
(Lightroom lr:hierarchicalSubject, digiKam:TagsList), read and written for any file.

This is format plumbing only. A keyword is a string, a tree node is a path of
strings with an Applied flag; what they mean (namespaces, suggestions, tags) is the
caller's business. Every write goes through core update_file.

The contract every metadata module offers as `service.keywords`:

    applies(rel) -> bool
    read(rel) -> {"tree": [{"path": [...], "applied": bool}], "has_tree": bool,
                  "keywords": [str], "hierarchies": [[str]]}
    write(rel, tree=None, keywords=None, hierarchies=None) -> {"success", "changed", "error"?}

This module's object is the fallback home (images and anything no media module
claims) and also offers read_sidecar / write_sidecar: the same shapes, always the
XMP sidecar, for media modules whose own container has no slot for a tree.
"""

import os
import re

from . import mwg_sync, xmp_export, xmp_import
from .mwg_fields import MWG_KW_NS, MWG_KW_URI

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
FLAT_COPIES = mwg_sync.SIDECAR_KEYWORD_COPIES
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


class Keywords:
    """! @brief The keyword contract for any file, homed in XMP (the sidecar first).
    @param host  the module host (update_file, config, media paths).
    """

    def __init__(self, host):
        """! @brief Bind to the host; make the mwg-kw namespace writable (struct paths)."""
        self.host = host
        xmp_export.declare_namespace(MWG_KW_NS, MWG_KW_URI, open=True)

    # -- paths ----------------------------------------------------------------------
    def _paths(self, target):
        """! @brief (rel, abs) for a rel or absolute path; abs None outside the library."""
        if os.path.isabs(str(target)):
            return self.host.core.rel(target), target
        return target, self.host.safe_path(self.host.media_dir, target)

    @staticmethod
    def _sidecar(fp):
        """! @brief The XMP sidecar path of a media file."""
        return mwg_sync.sidecar_path(fp)

    def _raw_sidecar(self, fp):
        """! @brief The raw XMP dict of the file's sidecar ({} when it has none)."""
        side = self._sidecar(fp)
        if not os.path.isfile(side):
            return {}
        try:
            with xmp_import.open_image(side) as img:
                return img.read_xmp() or {}
        except Exception as e:
            self.host.logger.warning(f"keywords: cannot read {side}: {e}")
            return {}

    def _raw_any(self, fp):
        """! @brief The raw XMP dict: the sidecar, else the media file's own packet."""
        try:
            raw, _src = xmp_import._read_raw_xmp(fp)
            return raw or {}
        except Exception as e:
            self.host.logger.warning(f"keywords: cannot read XMP of {fp}: {e}")
            return {}

    @staticmethod
    def _shape(raw, extra_keywords=()):
        """! @brief The read() dict of a raw XMP dict plus more flat keywords."""
        tree, has_tree = parse_tree(raw)
        return {"tree": tree, "has_tree": has_tree,
                "keywords": _dedupe(flat_from_xmp(raw) + list(extra_keywords)),
                "hierarchies": hierarchies_from_xmp(raw)}

    # -- the contract -----------------------------------------------------------------
    def applies(self, target):
        """! @brief The fallback home: every file in the library."""
        _rel, fp = self._paths(target)
        return bool(fp)

    def read(self, target):
        """! @brief The keyword tree, flat keywords and other hierarchies of a file: XMP
        (sidecar first, else embedded) plus the IPTC Keywords / XPKeywords inside it."""
        _rel, fp = self._paths(target)
        if not fp or not (os.path.exists(fp) or os.path.exists(self._sidecar(fp))):
            return self._shape({})
        raw = self._raw_any(fp)
        # a sidecar the app has reconciled (xmp:MetadataDate) or one holding dc:subject is
        # the truth: stale copies left inside the media file (MWG sync off, a format exiv2
        # cannot write) never bring a cleared keyword back
        side = self._raw_sidecar(fp) if os.path.isfile(self._sidecar(fp)) else {}
        settled = "Xmp.xmp.MetadataDate" in side or DC_SUBJECT in side
        embedded = mwg_sync.embedded_values(fp)["keywords"] if os.path.isfile(fp) and not settled else []
        return self._shape(raw, embedded)

    def write(self, target, tree=None, keywords=None, hierarchies=None):
        """! @brief Replace the tree / flat keywords / other hierarchies (None = leave).
        Flat keywords also go to the copies the file already holds: the sidecar's
        (ACDSee, PRISM) always, the ones inside the media file (IPTC, XP, embedded XMP)
        while the `metadata_mwg_sync` setting is on."""
        rel, fp = self._paths(target)
        if not fp:
            return {"success": False, "changed": [], "error": "file not found"}
        changed = []
        if keywords is not None:
            names = _dedupe(keywords)
            res = mwg_sync.sync_sidecar_copies(fp, names, None)
            changed += [f"xmp:{k}" for k in res["written"] + res["deleted"]]
            if self._mwg_sync_on():
                res = mwg_sync.sync_embedded(fp, names, None)
                changed += res["written"] + res["deleted"]
        out = self.write_sidecar(rel, tree=tree, keywords=keywords, hierarchies=hierarchies)
        out["changed"] = changed + list(out.get("changed") or [])
        return out

    # -- the sidecar, for media modules -------------------------------------------------
    def read_sidecar(self, target):
        """! @brief read(), from the XMP sidecar only (a song's or a book's tree)."""
        _rel, fp = self._paths(target)
        if not fp:
            return self._shape({})
        return self._shape(self._raw_sidecar(fp))

    def write_sidecar(self, target, tree=None, keywords=None, hierarchies=None):
        """! @brief Write the tree / dc:subject / other hierarchies into the XMP sidecar
        (created first), through update_file. None leaves a part untouched.
        @return {"success", "changed", "error"?}."""
        rel, fp = self._paths(target)
        if not fp:
            return {"success": False, "changed": [], "error": "file not found"}
        if tree is None and keywords is None and hierarchies is None:
            return {"success": True, "changed": []}
        uf = self.host.update_file
        if not os.path.isfile(self._sidecar(fp)):
            made = uf(rel, force=True)
            if not made.get("success"):
                return {"success": False, "changed": [], "error": made.get("error") or "no sidecar"}
        raw = self._raw_sidecar(fp)
        changed = []
        if tree is not None and any(k == KW_ROOT or k.startswith(KW_ROOT + "/") for k in raw):
            # the struct is replaced whole: cut the old one first (a write only adds)
            res = uf(rel, xmp={KW_ROOT: None})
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
        # a None for a property the sidecar lacks is nothing to do
        patch = {k: v for k, v in patch.items() if v is not None or k in raw}
        if not patch:
            return {"success": True, "changed": changed}
        res = uf(rel, xmp=patch)
        changed += list(res.get("changed") or [])
        out = {"success": bool(res.get("success")), "changed": changed}
        if not res.get("success"):
            out["error"] = res.get("error") or "xmp write failed"
        return out

    def _mwg_sync_on(self):
        """! @brief The `metadata_mwg_sync` setting (copies inside the media file kept in step)."""
        v = self.host.config.get("metadata_mwg_sync", True)
        return str(v).strip().lower() not in ("0", "false", "no", "off", "")
