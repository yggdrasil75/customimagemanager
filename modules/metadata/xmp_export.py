"""! @file
@brief Write XMP properties to a file's sidecar (or the file itself), merging into
what is there. Tokens are 'Xmp.ns.Prop' (or 'ns.Prop', 'ns:Prop'); tokens not
in the schema are skipped. The schema's `writable` flag (an editor rule) is not
applied here. Run after sidecar.write, which rewrites the whole sidecar packet.
repair_sidecar() makes a sidecar exiv2 can't parse writable first (core
update_file calls it before any write), keeping the original.
"""
import contextlib
import copy
import glob
import io
import os
import re
import shutil
import tempfile
import time
import xml.etree.ElementTree as ET

from . import xmp_fields as xfields
from . import xmp_import
from . import exif_export

try:
    import pyexiv2
except Exception:  # pragma: no cover
    pyexiv2 = None

# token -> (dtype, is_list), e.g. "Xmp.dc.creator": ("seq", True)
_SCHEMA = None


class _Empty:
    """! @brief The type of EMPTY."""

    def __repr__(self):
        return "xmp_export.EMPTY"


## @property EMPTY
# A patch value that writes the property with an empty value (a lang-alt's x-default
# ""), where "" alone is skipped: "this field is deliberately blank", as opposed to
# None, which removes it.
EMPTY = _Empty()

def _register_namespaces(namespaces):
    """! @brief Register every schema namespace with exiv2 (prism, mwg-coll, ... have no built-in table)."""
    if pyexiv2 is None:
        return
    for ns in namespaces:
        if ns.get("uri") and ns.get("ns"):
            try:
                pyexiv2.registerNs(ns["uri"], ns["ns"])
            except Exception:
                pass  # already known


def register_exiv2_namespace(ns, uri):
    """! @brief Teach exiv2 a namespace that is not in the editor schema (the sidecar
    packet's private ones), so its properties read back under `Xmp.<ns>.` whatever
    prefix a packet binds the URI to."""
    _register_namespaces([{"ns": ns, "uri": uri}])


def _schema():
    """! @brief {"Xmp.ns.Prop": (dtype, is_list)} of the schema, built once (its namespaces registered with exiv2)."""
    global _SCHEMA
    if _SCHEMA is None:
        _SCHEMA = {}
        _register_namespaces(xfields.schema_dict().get("namespaces", []))
        for ns in xfields.schema_dict().get("namespaces", []):
            for f in ns.get("fields", []):
                token = f"Xmp.{ns['ns']}.{f['name']}"
                _SCHEMA[token] = (f.get("dtype"), bool(f.get("is_list")))
    return _SCHEMA

def declare_namespace(ns, uri, **kw):
    """! @brief xmp_fields.declare_namespace, then refresh the writable schema."""
    global _SCHEMA
    out = xfields.declare_namespace(ns, uri, **kw)
    _SCHEMA = None
    return out

def ensure_namespaces():
    """! @brief Register the schema's namespaces with exiv2 now (before a read that needs them)."""
    _schema()

def known_tokens():
    """! @brief Every XMP token the schema defines."""
    return sorted(_schema().keys())

def _normalize_token(tok):
    """! @brief A token in pyexiv2 form 'Xmp.ns.Name', or None when not in the schema."""
    if not tok:
        return None
    t = tok.strip()
    if t[:4] in ("Xmp.", "Xmp:"):
        t = t[4:]
    cut = min((i for i in (t.find("."), t.find(":")) if i >= 0), default=-1)
    if cut <= 0:
        return None
    head, path = t[:cut], t[cut + 1:]
    if not path:
        return None
    if "/" not in path and "[" not in path:
        path = path.replace(":", ".")
    t = f"Xmp.{head}.{path}"
    if t in _schema():
        return t
    # a module's open namespace: any property or struct path below it
    if head in xfields.OPEN_NAMESPACES:
        _schema()
        return t
    return None

def _backup_path(path):
    """! @brief Where a sidecar's original goes before it's repaired or rewritten:
    <root>/.cim/xmp-backup/<path under root>.<time>, root being the nearest
    directory up with a .cim folder (the media folder), else the sidecar's own."""
    here = os.path.dirname(os.path.abspath(path))
    root, cur = None, here
    while True:
        if os.path.isdir(os.path.join(cur, ".cim")):
            root = cur
            break
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    root = root or here
    rel = os.path.relpath(os.path.abspath(path), root)
    return os.path.join(root, ".cim", "xmp-backup", f"{rel}.{time.strftime('%Y%m%d-%H%M%S')}")

def _backup_rejected(path, data):
    """! @brief Back up a well-formed sidecar exiv2 rejects (a duplicate property), once per
    content: a backup holding the same bytes is reused.
    @return the backup path, or None when it can't be written."""
    bak = _backup_path(path)
    stem = bak.rsplit(".", 1)[0]
    for old in glob.glob(glob.escape(stem) + ".*"):
        try:
            with open(old, "rb") as fh:
                if fh.read() == data:
                    return old
        except OSError:
            continue
    try:
        os.makedirs(os.path.dirname(bak), exist_ok=True)
        shutil.copy2(path, bak)
    except OSError as e:
        xmp_import.log.warning(f"XMP sidecar {path} exiv2 rejects: can't back up ({e})")
        return None
    xmp_import.log.warning(f"XMP sidecar {path} is rejected by exiv2; original kept at {bak}")
    return bak


def repair_sidecar(path, backup_unrepairable=True):
    """! @brief Make a malformed XMP sidecar well-formed in place (xmp_import.clean_xmp_text),
    keeping the original under .cim/xmp-backup/. Other well-formed sidecars, other files
    and missing ones are left alone.
    @param backup_unrepairable  still back up a sidecar cleaning can't fix, or a
                                well-formed one exiv2 rejects, so a rewrite of it loses
                                nothing.
    @return the backup path when the sidecar was repaired / backed up, else None.
    """
    if not path or not path.lower().endswith(".xmp") or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    if xmp_import.xmp_well_formed(data):
        if backup_unrepairable and xmp_import.sidecar_unreadable(path):
            return _backup_rejected(path, data)
        return None
    text = xmp_import.clean_xmp_text(data)
    fixed = xmp_import.xmp_well_formed(text)
    if not fixed and not backup_unrepairable:
        return None
    bak = _backup_path(path)
    try:
        os.makedirs(os.path.dirname(bak), exist_ok=True)
        shutil.copy2(path, bak)
        if fixed:
            fd, tmp = tempfile.mkstemp(suffix=".xmp.tmp", dir=os.path.dirname(os.path.abspath(path)))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(text)
                shutil.copymode(path, tmp)
                os.replace(tmp, path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
    except OSError as e:
        xmp_import.log.warning(f"malformed XMP sidecar {path}: can't back up / repair ({e})")
        return None
    if fixed:
        xmp_import.log.warning(f"repaired malformed XMP sidecar {path} (original kept at {bak})")
    else:
        xmp_import.log.warning(f"malformed XMP sidecar {path} can't be repaired; original kept at {bak}")
    return bak

def _coerce(value, dtype, is_list):
    """! @brief A value shaped for modify_xmp: a list for bag / seq, else a string."""
    if is_list or dtype in ("bag", "seq"):
        if isinstance(value, (list, tuple)):
            items = value
        elif isinstance(value, str):
            # a delimited string becomes list items
            items = [p for p in value.replace(",", " ").split() if p]
        else:
            items = [value]
        return [str(v) for v in items]
    if isinstance(value, (list, tuple)):
        return " ".join(str(v) for v in value)
    return str(value)

def _as_declared_bags(sidecar, to_set):
    """! @brief `to_set` with every bag-typed list written as an rdf:Bag (exiv2 writes a
    plain list as an rdf:Seq): the property declared ('type="Bag"') before its indexed
    items. A bag the sidecar already holds is cut from the packet first, so the new one
    replaces it whole (exiv2 cannot re-declare an array in place).
    @param sidecar  the XMP sidecar being written.
    @param to_set   {full token: coerced value}, insertion order kept.
    @return the patch to hand modify_xmp."""
    bags = [k for k, v in to_set.items()
            if isinstance(v, list) and _schema().get(k, ("string", False))[0] == "bag"]
    if not bags:
        return to_set
    with pyexiv2.Image(sidecar) as img:
        have = img.read_xmp() or {}
    present = [k for k in bags if k in have]
    if present:
        exif_export._remove_xmp_properties(sidecar, present)
    out = {}
    for k, v in to_set.items():
        if k in bags:
            out[k] = 'type="Bag"'
            for i, item in enumerate(v, 1):
                out[f"{k}[{i}]"] = item
        else:
            out[k] = v
    return out

def write_xmp(filepath, patch):
    """! @brief Apply a {token: value} patch, to the sidecar when there is one, else the file.
    A None value deletes the property; "" / [] are skipped; EMPTY writes it blank. A
    pixel-size token (exif_export.PIXEL_SIZE_TAGS) is written only to correct it. A copy
    of a patched property in an exiv2 .exv sidecar beside the file follows (_sync_present).
    @return {"success", "written", "deleted", "skipped": [{token, reason}], "target"}.
    """
    result = {"success": False, "written": [], "skipped": [], "target": None}
    if pyexiv2 is None:
        result["skipped"].append({"token": "*", "reason": "pyexiv2 unavailable"})
        return result

    to_set, to_del = {}, []
    for tok, value in (patch or {}).items():
        full = _normalize_token(tok)
        if full is None and tok in exif_export.PIXEL_SIZE_TAGS:
            # a size tag (no schema field: it describes the pixels) only to correct it
            if not exif_export.size_correction(filepath, tok, value):
                result["skipped"].append({"token": tok, "reason": "read-only"})
                continue
            full = tok
        if full is None:
            result["skipped"].append({"token": tok, "reason": "unknown token"})
            continue
        dtype, is_list = _schema().get(full, ("string", False))
        if value is None:
            # None deletes the property
            to_del.append(full)
            continue
        if value is EMPTY:
            to_set[full] = ""
            continue
        if value == "" or value == []:
            result["skipped"].append({"token": tok, "reason": "empty value"})
            continue
        to_set[full] = _coerce(value, dtype, is_list)

    stem = os.path.splitext(filepath)[0]
    sidecar = stem + ".xmp"
    target = sidecar if os.path.exists(sidecar) else filepath
    result["target"] = target

    if not to_set and not to_del:
        result["success"] = True  # nothing to do
        return result

    try:
        if to_set:
            write = to_set
            if target == sidecar:
                write = _as_declared_bags(target, to_set)
            with pyexiv2.Image(target) as img:
                if target == sidecar:
                    img.clear_exif()
                img.modify_xmp(write)
        if to_del:
            if target == sidecar:
                # cut from the packet: exiv2 would re-add an Exif-mapped property
                exif_export._remove_xmp_properties(target, to_del)
            else:
                with pyexiv2.Image(target) as img:
                    img.modify_xmp({k: None for k in to_del})
        result["written"] = list(to_set.keys())
        result["deleted"] = list(to_del)
        result["success"] = True
    except Exception as e:
        result["skipped"].append({"token": "*", "reason": str(e)})
        return result
    if os.path.exists(stem + ".exv"):
        _sync_present(stem + ".exv", to_set, to_del)
    return result


def _sync_present(path, to_set, to_del):
    """! @brief Keep the copies of patched properties another sidecar already holds (an
    exiv2 .exv) in step: updated or deleted there, never added, so none is left behind
    with an old value (exif_export does the same for EXIF). Failures are logged."""
    try:
        with pyexiv2.Image(path) as img:
            have = img.read_xmp() or {}
            patch = {k: v for k, v in to_set.items() if k in have}
            patch.update({k: None for k in to_del if k in have})
            if patch:
                img.modify_xmp(patch)
    except Exception as e:
        xmp_import.log.warning(f"could not sync {sorted(set(to_set) | set(to_del))} into {path}: {e}")

if __name__ == "__main__":
    # offline self-check
    assert _normalize_token("Xmp.dc.creator") == "Xmp.dc.creator"
    assert _normalize_token("dc.creator") == "Xmp.dc.creator"
    assert _normalize_token("dc:creator") == "Xmp.dc.creator"
    assert _normalize_token("dc.not_a_real_field") is None
    assert _normalize_token("") is None

    assert _coerce(["a", "b"], "seq", True) == ["a", "b"]
    assert _coerce("a, b c", "bag", True) == ["a", "b", "c"]
    assert _coerce(["x", "y"], "lang-alt", False) == "x y"
    assert _coerce("solo", "string", False) == "solo"
    assert isinstance(known_tokens(), list) and len(known_tokens()) > 100
    print("xmp_export self-check OK")


# -- a sidecar as a whole: handed to another library, property by property -----------

def _ns_uris():
    """! @brief {prefix: namespace URI} of every namespace the schema knows."""
    return {n["ns"]: n["uri"] for n in xfields.schema_dict().get("namespaces", []) if n.get("uri")}


def _name_set(names):
    """! @brief Property names ("Xmp.ns.Prop", "Xmp.ns.*") as {(uri, local or "*")}."""
    uris, out = _ns_uris(), set()
    for n in names or ():
        parts = str(n).split(".", 2)
        if len(parts) == 3 and parts[0] == "Xmp" and parts[1] in uris:
            out.add((uris[parts[1]], parts[2]))
    return out


def split_qname(tag):
    """! @brief An ElementTree name "{uri}local" -> (uri, local); ("", tag) without a
    namespace."""
    return tuple((tag[1:].split("}", 1) + [""])[:2]) if tag.startswith("{") else ("", tag)


def _hits(tag, names):
    """! @brief True when a property ("{uri}local") is one of `names` (_name_set)."""
    uri, local = split_qname(tag)
    return (uri, local) in names or (uri, "*") in names


def parse_packet(text):
    """! @brief An XMP packet as an ElementTree root, its prefixes kept for writing back
    (registered with ElementTree). @throws ET.ParseError."""
    for _ev, (pfx, uri) in ET.iterparse(io.StringIO(text), events=("start-ns",)):
        if pfx:
            with contextlib.suppress(ValueError):
                ET.register_namespace(pfx, uri)
    return ET.fromstring(re.sub(r"<\?xpacket[^>]*\?>", "", text))


def packet_descriptions(root):
    """! @brief The top-level rdf:Description elements of an XMP tree."""
    rdf_uri = xfields.RDF_URI
    rdf = root if root.tag == f"{{{rdf_uri}}}RDF" else root.find(f"{{{rdf_uri}}}RDF")
    return [] if rdf is None else rdf.findall(f"{{{rdf_uri}}}Description")


def packet_text(root):
    """! @brief An XMP tree serialized as a packet, xpacket wrapper included."""
    return xmp_import.XPACKET_HEAD + ET.tostring(root, encoding="unicode") + xmp_import.XPACKET_TAIL


def strip_properties(xml, names):
    """! @brief An XMP packet without the top-level properties `names` ("Xmp.ns.Prop" or
    "Xmp.ns.*"), whatever they hold; the rest as it was. @throws ET.ParseError."""
    want = _name_set(names)
    root = parse_packet(xml)
    for d in packet_descriptions(root):
        for k in [k for k in d.attrib if _hits(k, want)]:
            del d.attrib[k]
        for c in [c for c in d if _hits(c.tag, want)]:
            d.remove(c)
    return packet_text(root)


def overlay_properties(base_xml, other_xml, names):
    """! @brief `base_xml` with the top-level properties `names` taken from `other_xml`
    instead (its own of those dropped; the other's added, when it has them).
    @throws ET.ParseError."""
    want = _name_set(names)
    root = parse_packet(strip_properties(base_xml, names))
    targets = packet_descriptions(root)
    if not targets:
        return packet_text(root)
    for d in packet_descriptions(parse_packet(other_xml)):
        for k, v in d.attrib.items():
            if _hits(k, want):
                targets[0].set(k, v)
        for c in d:
            if _hits(c.tag, want):
                targets[0].append(copy.deepcopy(c))
    return packet_text(root)
