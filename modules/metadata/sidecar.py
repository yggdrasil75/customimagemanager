"""! @file
@brief The app's sidecar packet: the one writer that rewrites a file's <stem>.xmp as a
whole, and the reader of the fields kept there (read_metadata).

A sidecar holds properties of two kinds:
- the fields of the sidecar parts registered here (regions, analysis, flag, pose,
  anim_delays, page_count; a module's own, such as the albums module's `albums`):
  rebuilt from their values on every write;
- everything else (dc:description, dc:subject and the mwg-kw tree, xmpMM, cim:Data,
  a module's own namespace): carried over verbatim (foreign_xml).

A part (Part) names one field, the namespace / properties it owns in the packet, a
reader (parsed XMP value dict -> value) and a builder (value -> (xml, namespace
attributes)). register_part adds or replaces one, so a module can own a field without
this package knowing it.

Seams for the modules that own what a field means (the package never imports them):
- regions normalizers (register_regions_normalizer): run on the regions before they
  are serialized (the boxes module settles oriented boxes and writes its label files);
- the regions policy (set_regions_merger, set_legacy_converter): the regions part owns
  the legacy region homes (ACDSee, legacy IPTC, DataOnScreen) too. Without a policy a
  read lists every source in turn with exact duplicates removed (merge_exact), and a
  regions write keeps every legacy home verbatim and leaves its items out of mwg-rs, so
  nothing is converted, lost or doubled. A merger folds overlapping regions on read; a
  converter lets a regions write drop a legacy property whose every item it says is in
  the written list (Part.release);
- the dims provider (set_dims_provider): the picture's size, for legacy pixel regions
  (the metadata module registers the files row, else a decode);
- after-write hooks (register_after_write): run once the packet is on disk, inside the
  caller's DB transaction when it passes a mirror (a module's DB mirror of its part).

Writes are atomic (temp file + fsync + os.replace). Core update_file is the only caller
of write(): modules change these fields through update_file(set=...).
"""
import base64
import json
import logging
import os
import tempfile
import xml.etree.ElementTree as ET
from types import SimpleNamespace
from xml.sax import saxutils

from . import mwg_fields, xmp_export, xmp_fields, xmp_import

# the core's log (logs/access.log)
log = logging.getLogger("access")

# The app's private namespace for AI output and timing (base64 JSON per property).
MM_NS = "mm"
MM_URI = "http://mediamanager/ns/1.0/"
# PRISM: prism:PageCount is written for comics (the rest of PRISM is read only).
PRISM_NS = "prism"
PRISM_URI = xmp_fields.PRISM_URI
DC_URI = xmp_fields.DC_URI
RDF_URI = xmp_fields.RDF_URI
# Per-file module data: one JSON object {module_id: value} (core file_data).
CIM_DATA_TOKEN = "Xmp.cim.Data"

# exiv2 reads mm:* under whatever prefix a packet binds; registered, the keys are always Xmp.mm.*
xmp_export.register_exiv2_namespace(MM_NS, MM_URI)


class Part:
    """! @brief One field of the sidecar packet: what it owns there, how it is read and
    how it is written."""

    def __init__(self, name, owns, read, build, *, resolve=None, sidecar_only=True,
                 with_path=False, empty=None, release=None, build_value=None):
        """! @brief
        @param name          the field name (an update_file field: "regions", "albums", ...).
        @param owns          ((namespace URI, local name or None), ...): the top-level
                             properties the part rebuilds; None owns the whole namespace.
                             Nothing it owns is carried over from the old packet.
        @param read          fn(xmp value dict) -> the value, or None when absent.
        @param build         fn(value) -> (xml, namespace attributes); ('', '') writes nothing.
        @param resolve       fn(value, stored) -> the value to write, `stored()` giving the
                             one in the sidecar now. Default: None keeps the stored one.
        @param sidecar_only  read only from the sidecar, never from an embedded packet.
        @param with_path     read is fn(values, filepath): the value needs the media file
                             (the regions: a legacy region in pixels needs its size).
        @param empty         the value read_metadata gives a module's part when the file
                             holds none ([] for a list field).
        @param release       fn(part, filepath, value, given, packet) -> the owned properties
                             ((namespace URI, local name) entries of `owns`) to carry over
                             verbatim from the old sidecar on this write instead of
                             rebuilding them: `value` is what would be written, `given`
                             True when the write names the field, packet() the file's
                             (parsed values, source) now. Releasing every entry of `owns`
                             carries the part whole (it is not built this write). Default:
                             nothing released, the part is rebuilt from its value.
                             carry_unless_written is the common rule.
        @param build_value   fn(part, filepath, value, packet) -> what build() serializes on
                             a write that names the field (the regions: the list without
                             the legacy items left in their homes). Default: the value.
        """
        self.name = name
        self.owns = tuple(owns)
        self.read = read
        self.build = build
        self.resolve = resolve or _keep_when_none
        self.sidecar_only = sidecar_only
        self.with_path = with_path
        self.empty = empty
        self.release = release
        self.build_value = build_value

    def owns_prop(self, uri, local):
        """! @brief True when the property (namespace URI, local name) is this part's."""
        return prop_in(self.owns, uri, local)

    def released(self, filepath, value, given, packet):
        """! @brief The owned properties this write carries over verbatim (see `release`)."""
        if self.release is None:
            return ()
        return tuple(self.release(self, filepath, value, given, packet) or ())

    def carried_whole(self, released):
        """! @brief True when `released` is everything the part owns: it is not built."""
        return bool(released) and all(o in released for o in self.owns)


def prop_in(props, uri, local):
    """! @brief True when the property (namespace URI, local name) is one of `props`
    ((namespace URI, local name or None = the whole namespace), ...)."""
    return any(uri == u and (n is None or n == local) for u, n in props)


def carry_unless_written(part, filepath, value, given, packet):
    """! @brief A release rule: a write that does not name the field carries the part's
    properties over verbatim from the sidecar (whatever other programs put inside them
    survives); a write that names it rebuilds them from the value."""
    return part.owns if not given and _from_sidecar(packet()[1]) else ()


def _keep_when_none(value, stored):
    """! @brief The default resolve rule: None keeps the stored value."""
    return stored() if value is None else value


_parts = {}
_normalizers = {}
_after_write = {}
_merger = [None]
_dims = [None]
_converter = [None]


def register_part(part):
    """! @brief Add a sidecar part, or replace the one of the same name (it keeps its place
    in the packet)."""
    _parts[part.name] = part
    return part


def unregister_part(name):
    """! @brief Drop a part (no error when absent): what it owned is carried over verbatim
    from then on, like any other property."""
    _parts.pop(name, None)


def parts():
    """! @brief The registered parts, in packet order."""
    return list(_parts.values())


def part(name):
    """! @brief The part of a field, or None."""
    return _parts.get(name)


def register_regions_normalizer(name, fn):
    """! @brief Run fn(filepath, regions) on the regions before every write; it may change
    the dicts in place and returns the list to write, or None to keep it. Registering a
    name again replaces that normalizer (a module taking over the core's)."""
    _normalizers[name] = fn


def unregister_regions_normalizer(name):
    """! @brief Drop a regions normalizer (no error when absent)."""
    _normalizers.pop(name, None)


def set_regions_merger(fn):
    """! @brief fn(*sources) -> one region list: folds the region lists read from a file
    (MWG first, then ACDSee, legacy IPTC, DataOnScreen) into one. None restores the
    default (merge_exact: the sources in turn, exact duplicates removed)."""
    _merger[0] = fn


def set_legacy_converter(fn):
    """! @brief fn(item, written) -> True when legacy region `item` (converted to the app's
    region form) is in the written region list, so a regions write may drop its legacy
    property once every item of it is. None (the default) never converts: legacy homes
    stay as they are and their items are not written into mwg-rs."""
    _converter[0] = fn


def set_dims_provider(fn):
    """! @brief fn(filepath) -> (width, height) of the displayed picture, (0, 0) when
    unknown: what a legacy region given in pixels is divided by (and what the boxes module
    settles oriented boxes in, through image_dims). None drops it (the packet's own exif:PixelXDimension / tiff:ImageWidth
    are used then)."""
    _dims[0] = fn


def register_after_write(name, fn):
    """! @brief Run fn(filepath, values) after every sidecar write, `values` being every
    part's value as written. With a caller's mirror it runs inside that DB transaction
    (no commit of its own). Registering a name again replaces the hook."""
    _after_write[name] = fn


def unregister_after_write(name):
    """! @brief Drop an after-write hook (no error when absent)."""
    _after_write.pop(name, None)


def region_geometry(r):
    """! @brief A region's box and outline as the sidecar stores them (Area to 6 decimals,
    cim:Polygon points to 5): what makes two regions the same place. None when the box is
    not numeric (such a region is never the same as another)."""
    def num(v, digits):
        return f"{float(v):.{digits}f}"
    try:
        box = tuple(num(r.get(k), 6) for k in ("cx", "cy", "w", "h"))
        poly = r.get("polygon") or None
        pts = tuple((num(p[0], 5), num(p[1], 5)) for p in poly) if poly else None
    except (TypeError, ValueError, IndexError, KeyError, AttributeError):
        return None
    return box + (pts,)


def _plain(v):
    """! @brief A region field value made comparable: numbers to 6 decimals, an empty value
    (None, '', False, an empty list or dict, a dict of empty values) as None."""
    if isinstance(v, bool):
        return True if v else None
    if isinstance(v, (int, float)):
        return f"{float(v):.6f}"
    if isinstance(v, (list, tuple)):
        out = tuple(_plain(x) for x in v)
        return out or None
    if isinstance(v, dict):
        out = tuple(sorted((k, x) for k, x in ((k, _plain(x)) for k, x in v.items()) if x is not None))
        return out or None
    return v if v not in (None, "") else None


def same_region(a, b):
    """! @brief True when two regions are equal field for field (an empty field equals a
    missing one; confirmed defaults to True, as the writer stores it)."""
    if not (isinstance(a, dict) and isinstance(b, dict)):
        return False
    if bool(a.get("confirmed", True)) != bool(b.get("confirmed", True)):
        return False
    return all(_plain(a.get(k)) == _plain(b.get(k)) for k in set(a) | set(b) if k != "confirmed")


def merge_exact(*sources):
    """! @brief The default merger: the sources in turn, each in its own order, a region of
    a later source in the same place as one of an earlier source (region_geometry, whatever
    its name: a renamed or described copy stands for it) left out.
    @return one new list."""
    merged, seen = [], set()
    for src in sources:
        prior = set(seen)
        for r in src or []:
            if not isinstance(r, dict):
                continue
            geo = region_geometry(r)
            if geo is not None and geo in prior:
                continue
            seen.add(geo)
            merged.append(dict(r))
    return merged


def merge_regions(*sources):
    """! @brief The region sources folded by the registered merger (default: merge_exact)."""
    return (_merger[0] or merge_exact)(*sources)


def _num(v):
    """! @brief A positive number from an XMP value (a list's first item), or None."""
    if isinstance(v, (list, tuple)):
        v = v[0] if v else None
    try:
        n = float(str(v).strip())
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def image_dims(filepath, values=None):
    """! @brief (width, height) of a file's displayed picture: the registered provider's,
    else the packet's exif:PixelXDimension / tiff:ImageWidth; None when unknown.
    @param values  the file's parsed packet when the caller has it."""
    if _dims[0] is not None and filepath:
        try:
            w, h = _dims[0](filepath) or (0, 0)
            if w and h:
                return int(w), int(h)
        except Exception as e:
            log.warning(f"sidecar image size of {filepath}: {e}")
    values = values or {}
    for kw, kh in (("Xmp.exif.PixelXDimension", "Xmp.exif.PixelYDimension"),
                   ("Xmp.tiff.ImageWidth", "Xmp.tiff.ImageLength")):
        w, h = _num(values.get(kw)), _num(values.get(kh))
        if w and h:
            return int(w), int(h)
    return None


def _sources(values, filepath):
    """! @brief The region lists of a parsed packet: mwg-rs, then ACDSee, legacy IPTC
    ImageRegion and DataOnScreen (a legacy source that fails to parse is logged, [])."""
    sources = [mwg_fields.parse_regions(values)]
    for name, fn in (("acdsee", xmp_import.parse_acdsee_regions),
                     ("iptc", lambda v: xmp_import.parse_legacy_iptc_regions(
                         v, lambda: image_dims(filepath, v))),
                     ("dataonscreen", xmp_import.parse_dataonscreen_regions)):
        try:
            sources.append(fn(values))
        except Exception as e:
            log.warning(f"{name} region fold {filepath}: {e}")
            sources.append([])
    return sources


def read_regions(values, filepath=None):
    """! @brief Every region a parsed packet holds, folded into one list by the merger."""
    return merge_regions(*_sources(values, filepath))



def b64_json(obj):
    """! @brief A value as the base64 JSON an mm:* property holds."""
    return base64.b64encode(json.dumps(obj).encode("utf-8")).decode("ascii")


def _mm_part(name, tag, present, resolve=None):
    """! @brief A part stored as base64 JSON in mm:<tag>; written when present(value)."""
    token = f"Xmp.{MM_NS}.{tag}"

    def read(values):
        raw = values.get(token)
        if isinstance(raw, (list, tuple)):
            raw = raw[0] if raw else None
        if not raw:
            return None
        try:
            return json.loads(base64.b64decode(str(raw).strip()).decode("utf-8"))
        except Exception as e:
            log.warning(f"sidecar mm:{tag}: {e}")
            return None

    def build(value):
        if not present(value):
            return "", ""
        return f'<{MM_NS}:{tag}>{b64_json(value)}</{MM_NS}:{tag}>', f' xmlns:{MM_NS}="{MM_URI}"'

    return Part(name, ((MM_URI, tag),), read, build, resolve=resolve)


def _resolve_pose(value, stored):
    """! @brief {"clear": True} drops the skeleton; a pose without people keeps the stored one."""
    if isinstance(value, dict) and value.get("clear"):
        return None
    if value and value.get("people"):
        return value
    return stored()


def _flag_on(flag):
    """! @brief True for a deletion flag worth writing (delete set or a reason given)."""
    return bool(flag and (flag.get("delete") or flag.get("reason")))


def read_page_count(values):
    """! @brief prism:PageCount from an XMP value dict as an int, or None."""
    pc = (values or {}).get(f"Xmp.{PRISM_NS}.PageCount")
    if pc is None:
        return None
    if isinstance(pc, (list, tuple)):
        pc = pc[0] if pc else None
    try:
        return int(str(pc).strip())
    except (TypeError, ValueError):
        return None


def _build_page_count(value):
    """! @brief prism:PageCount as XML, or ('', '') for None or a non-number."""
    if value is None:
        return "", ""
    try:
        xml = f'<{PRISM_NS}:PageCount>{int(value)}</{PRISM_NS}:PageCount>'
    except (TypeError, ValueError):
        return "", ""
    return xml, f' xmlns:{PRISM_NS}="{PRISM_URI}"'


def _legacy_tail(written, legacy_seq, stored):
    """! @brief Where the tail of the written list that mwg-rs need not get starts, on a
    regions write without a legacy converter: the longest tail made of legacy items exactly
    as read (same_region with a parsed legacy item, and not a region mwg-rs already
    stores), in the order a read lists them. The regions before it are written, so the
    next read (mwg-rs, then the legacy items not in the place of an mwg-rs region) lists
    the regions in the order the client saw.
    @return the index the tail starts at (len(written) for none)."""
    start, after = len(written), len(legacy_seq)
    for i in range(len(written) - 1, -1, -1):
        w = written[i]
        if any(same_region(w, m) for m in stored):
            break
        j = next((j for j in range(after - 1, -1, -1) if same_region(w, legacy_seq[j])), None)
        if j is None:
            break
        start, after = i, j
    return start


def _regions_plan(filepath, written, packet):
    """! @brief What a regions write does with the legacy region homes, worked out once per
    write (memoized on `packet`).
    @return (the list mwg-rs gets, the legacy properties carried over verbatim).
    Without a sidecar packet to compare with (none yet, or one exiv2 can't read) the list
    is written whole and an old sidecar file's legacy homes are kept. Otherwise each legacy
    item is accounted for when it is in mwg-rs after this write (the converter finds it in
    the list; without one, a written region is in its place) or the user deleted it (a
    region was shown in its place and none is in the written list). A legacy property is
    dropped when every item of it converts losslessly (xmp_import.legacy_region_items) and
    is accounted for; any other is carried over, so an item deleted from it shows again."""
    memo = getattr(packet, "memo", {})
    if "regions" in memo:
        return memo["regions"]
    values, source = packet()
    written = [r for r in written or [] if isinstance(r, dict)]
    plan = (written, ())
    if not _from_sidecar(source):
        if os.path.exists(sidecar_path(filepath)):
            plan = (written, xmp_import.LEGACY_REGION_PROPS)
    else:
        try:
            legacy = xmp_import.legacy_region_items(values, lambda: image_dims(filepath, values))
        except Exception as e:
            log.warning(f"sidecar legacy regions of {filepath}: {e}; kept as they are")
            legacy = None
        if legacy is None:
            plan = (written, xmp_import.LEGACY_REGION_PROPS)
        elif legacy:
            plan = _plan_legacy(filepath, written, values, legacy)
    memo["regions"] = plan
    return plan


def _plan_legacy(filepath, written, values, legacy):
    """! @brief _regions_plan for a sidecar that holds legacy region properties. Without a
    converter, the legacy items at the tail of the list stay in their homes only while
    their property is left as it is: once one of its items was deleted or written into
    mwg-rs, the property's other items are written too (with every region before them, to
    keep the order) and the property goes when it converts losslessly."""
    sources = _sources(values, filepath)
    shown = {region_geometry(r) for r in merge_regions(*sources)}
    in_list = [region_geometry(w) for w in written]

    def deleted(item):
        geo = region_geometry(item)
        return geo is not None and geo in shown and geo not in in_list

    convert = _converter[0]
    start = len(written)
    if convert is None:
        start = _legacy_tail(written, [r for src in sources[1:] for r in src if isinstance(r, dict)],
                             sources[0])
        moved = True
        while moved:
            moved = False
            in_mwg = set(in_list[:start])
            for items in legacy.values():
                if any(r is None for r in items) or not any(
                        deleted(r) or region_geometry(r) in in_mwg for r in items):
                    continue
                for r in items:
                    geo = region_geometry(r)
                    hits = [i for i in range(start, len(written)) if in_list[i] == geo]
                    if hits:
                        start, moved = hits[-1] + 1, True
        in_mwg = set(in_list[:start])
        convert = lambda item, _written: region_geometry(item) in in_mwg
    return written[:start], tuple(
        prop for prop, items in legacy.items()
        if not all(r is not None and (convert(r, written) or deleted(r)) for r in items))


def _release_regions(part, filepath, value, given, packet):
    """! @brief The regions part's release rule: a write that does not name the regions
    carries mwg-rs and every legacy home over verbatim (nothing is converted on an
    unrelated write); a regions write carries the legacy properties _regions_plan keeps."""
    if not given:
        return part.owns
    return _regions_plan(filepath, value, packet)[1]


def _regions_to_build(part, filepath, value, packet):
    """! @brief What mwg-rs gets on a regions write (_regions_plan)."""
    return _regions_plan(filepath, value, packet)[0]


# The regions part owns the legacy region homes too: they are read into the list; a regions
# write drops one only when it converted losslessly, else it is carried over (_release_regions).
register_part(Part("regions", ((mwg_fields.MWG_RS_URI, None),) + xmp_import.LEGACY_REGION_PROPS,
                   read_regions, mwg_fields.build_regions_xml, sidecar_only=False, with_path=True,
                   release=_release_regions, build_value=_regions_to_build))
register_part(_mm_part("analysis", "analysis", bool))
register_part(_mm_part("flag", "flag", _flag_on))
register_part(_mm_part("pose", "pose", lambda v: bool(v and v.get("people")), resolve=_resolve_pose))
register_part(_mm_part("anim_delays", "animDelays",
                       lambda v: bool(v and (v.get("delays_ms") or v.get("duration_ms")))))
register_part(Part("page_count", ((PRISM_URI, "PageCount"),), read_page_count, _build_page_count))

# The parts this package registers itself; read_metadata reads these by name, every other
# registered part (a module's) generically.
BUILTIN_PARTS = frozenset(_parts)


def collections_xml(names):
    """! @brief An mwg-coll:Collections bag of album names as a self-contained element
    (its namespace declared on it), for write(carry=); '' without names."""
    xml, _ns = mwg_fields.build_collections_xml(names)
    if not xml:
        return ""
    return xml.replace("<mwg-coll:Collections>",
                       f'<mwg-coll:Collections xmlns:mwg-coll="{mwg_fields.MWG_COLL_URI}" '
                       f'xmlns:rdf="{RDF_URI}">', 1)


def albums_part(name="albums"):
    """! @brief The mwg-coll:Collections part: a list of album names (CollectionName),
    read from an embedded packet too. Not registered here: the albums module registers it,
    and while it is off mwg-coll is carried over verbatim like any foreign property. A
    write that leaves the albums alone carries the bag over verbatim (CollectionURI and
    all; carry_unless_written)."""
    return Part(name, ((mwg_fields.MWG_COLL_URI, None),),
                mwg_fields.parse_collections, mwg_fields.build_collections_xml,
                sidecar_only=False, empty=[], release=carry_unless_written)



def sidecar_path(filepath):
    """! @brief The sidecar of a media file (a sidecar path is its own)."""
    return os.path.splitext(filepath)[0] + ".xmp"


def _from_sidecar(source):
    """! @brief True when resolve_xmp's source is a sidecar (not an embedded packet)."""
    return bool(source) and str(source).lower().endswith(".xmp")


def part_value(p, values, source, filepath=None):
    """! @brief One part's value from a parsed packet, None when the part can't come from
    that source (a sidecar-only part in an embedded packet) or fails to read.
    @param filepath  the media file, for a part that reads with its path (else `source`)."""
    if not values or (p.sidecar_only and not _from_sidecar(source)):
        return None
    try:
        return p.read(values, filepath or source) if p.with_path else p.read(values)
    except Exception as e:
        log.warning(f"sidecar part {p.name} from {source}: {e}")
        return None


def read_field(path, name):
    """! @brief One part's value of a file (media or sidecar path), or None."""
    p = _parts.get(name)
    if p is None:
        raise KeyError(f"no sidecar part {name!r}")
    values, source, _xml = xmp_import.resolve_xmp(path)
    return part_value(p, values, source, path)


def decode_file_data(values):
    """! @brief The decoded Xmp.cim.Data object of an XMP value dict; {} when absent or
    unreadable."""
    raw = (values or {}).get(CIM_DATA_TOKEN)
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else ""
    if not raw or not isinstance(raw, str):
        return {}
    try:
        obj = json.loads(raw)
    except ValueError:
        log.warning(f"{CIM_DATA_TOKEN}: not JSON, ignored")
        return {}
    return obj if isinstance(obj, dict) else {}


def read_file_data(path):
    """! @brief A file's Xmp.cim.Data object ({} when absent or unreadable)."""
    return decode_file_data(xmp_import.resolve_xmp(path)[0])


def _empty_metadata():
    """! @brief read_metadata's answer for a file without XMP (or one that fails to read)."""
    return {"regions": [],
            "artist": "", "language": "",
            "event": "", "catalog_sets": "",
            "ai_generated": False, "model_age": None, "persons": "",
            "genre": "", "alt_of": "", "page_count": None,
            "file_data": {},
            "analysis": None, "flag": None, "pose": None,
            **{p.name: p.empty for p in _parts.values() if p.name not in BUILTIN_PARTS}}


def _module_parts(xmp, source):
    """! @brief {name: value} of every registered part a module owns (its `empty` when the
    file holds none)."""
    out = {}
    for p in _parts.values():
        if p.name not in BUILTIN_PARTS:
            v = part_value(p, xmp, source)
            out[p.name] = p.empty if v is None else v
    return out


def read_metadata(filepath):
    """! @brief Everything known about a file: regions and folded XMP fields;
    `file_data` is the decoded Xmp.cim.Data object (per-file module data); every part a
    module registered is read under its name (the albums module's `albums`). Properties a
    module writes as plain XMP are not read here: that module reads its own (keywords and
    so tags: the tagging module; the description: the metadata module's `description`
    service). Never raises.
    """
    try:
        xmp, source, _xmp_xml = xmp_import.resolve_xmp(filepath)
        if not xmp:
            return _empty_metadata()

        # every region source folded into one list (the regions part's reader)
        regions = part_value(_parts["regions"], xmp, source, filepath) or []

        acd_event, acd_catsets = "", ""
        try:
            acd = xmp_import.folded_values(filepath)
            acd_event = acd.get("event") or ""
            acd_catsets = ", ".join(acd.get("catalog_sets") or [])
        except Exception as e:
            log.warning(f"acdsee fold {filepath}: {e}")

        try:
            mwg_sets = mwg_fields.parse_collections(xmp)
            if mwg_sets:
                existing = [s for s in acd_catsets.split(", ") if s]
                for s in mwg_sets:
                    if s not in existing:
                        existing.append(s)
                acd_catsets = ", ".join(existing)
        except Exception as e:
            log.warning(f"mwg fold {filepath}: {e}")

        artist, language = "", ""
        try:
            dcx = xmp_import.dc_extras(filepath)
            creators = list(dcx.get("creator") or [])
            language = ", ".join(dcx.get("language") or [])
            try:
                for c in xmp_import.iptcext_creators(filepath):
                    if c not in creators:
                        creators.append(c)
            except Exception as e:
                log.warning(f"iptcext_creators {filepath}: {e}")
            artist = ", ".join(creators)
        except Exception as e:
            log.warning(f"dc_extras {filepath}: {e}")

        ai_generated = False
        try:
            ai_generated = xmp_import.is_ai_generated(filepath)
        except Exception as e:
            log.warning(f"is_ai_generated {filepath}: {e}")

        model_age = None
        try:
            model_age = xmp_import.iptcext_model_age(filepath)
        except Exception as e:
            log.warning(f"model_age {filepath}: {e}")

        persons = ""
        try:
            persons = ", ".join(xmp_import.iptcext_persons(filepath))
        except Exception as e:
            log.warning(f"persons {filepath}: {e}")

        genre, alt_of, page_count = "", "", None
        try:
            px = xmp_import.prism_extras(filepath)
            genre = ", ".join(px.get("genre") or [])
            alt_of = ", ".join(px.get("alt_of") or [])
            page_count = px.get("page_count")
        except Exception as e:
            log.warning(f"prism_extras {filepath}: {e}")

        return {"regions": regions,
                "artist": artist, "language": language,
                "event": acd_event, "catalog_sets": acd_catsets,
                "ai_generated": ai_generated, "model_age": model_age,
                "persons": persons,
                "genre": genre, "alt_of": alt_of, "page_count": page_count,
                "file_data": decode_file_data(xmp),
                "analysis": part_value(_parts["analysis"], xmp, source),
                "flag": part_value(_parts["flag"], xmp, source),
                "pose": part_value(_parts["pose"], xmp, source),
                **_module_parts(xmp, source)}
    except Exception as e:
        log.error(f"read_metadata {filepath}: {e}")
        return _empty_metadata()



def owned(uri, local, released=()):
    """! @brief True for a top-level sidecar property some part rebuilds (not carried over).
    @param released  owned properties this write carries over all the same (Part.release)."""
    return any(p.owns_prop(uri, local) for p in _parts.values()) and not prop_in(released, uri, local)


def foreign_xml(xmp_path, released=()):
    """! @brief The sidecar properties no part owns (or a part released for this write),
    as XML (attributes become elements), '' when there is no sidecar or it can't be parsed."""
    if not os.path.exists(xmp_path):
        return ""
    try:
        prefixes = {}
        for _ev, (pfx, uri) in ET.iterparse(xmp_path, events=("start-ns",)):
            if pfx and uri not in prefixes.values():
                prefixes[pfx] = uri
        for pfx, uri in prefixes.items():
            try:
                ET.register_namespace(pfx, uri)
            except ValueError:
                pass
        root = ET.parse(xmp_path).getroot()
    except Exception as e:
        log.warning(f"sidecar rewrite: can't read {xmp_path} to carry its other fields: {e}")
        return ""
    by_uri = {u: p for p, u in prefixes.items()}
    out = []
    # top-level descriptions only: a struct inside an array item (exiv2 writes mwg-kw
    # nodes as <rdf:li><rdf:Description ...>) is part of its property, carried whole with it
    rdf_el = next(root.iter(f"{{{RDF_URI}}}RDF"), None)
    tops = [d for d in (rdf_el if rdf_el is not None else [])
            if d.tag == f"{{{RDF_URI}}}Description"]
    for desc in tops:
        for k, v in desc.attrib.items():
            ns, local = xmp_export.split_qname(k)
            if ns in ("", RDF_URI) or owned(ns, local, released):
                continue
            pfx = by_uri.get(ns) or "ns" + str(abs(hash(ns)) % 10000)
            out.append(f'<{pfx}:{local} xmlns:{pfx}="{saxutils.escape(ns)}">{saxutils.escape(v)}</{pfx}:{local}>')
        for child in list(desc):
            ns, local = xmp_export.split_qname(child.tag)
            if owned(ns, local, released):
                continue
            out.append(ET.tostring(child, encoding="unicode"))
    return "".join(out)


def build_packet(values, carried="", skip=()):
    """! @brief The whole sidecar packet: every part's XML from `values` (but the parts
    named in `skip`: carried whole), then `carried`."""
    body, ns_attrs = [], []
    for p in _parts.values():
        if p.name in skip:
            continue
        xml, ns = p.build(values.get(p.name))
        if not xml:
            continue
        body.append(xml)
        if ns and ns not in ns_attrs:
            ns_attrs.append(ns)
    return (f'{xmp_import.XPACKET_HEAD}'
            f'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            f'<rdf:RDF xmlns:rdf="{RDF_URI}">'
            f'<rdf:Description rdf:about="" '
            f'xmlns:dc="{DC_URI}"'
            f'{"".join(ns_attrs)}>'
            f'{"".join(body)}{carried}'
            f'</rdf:Description></rdf:RDF></x:xmpmeta>{xmp_import.XPACKET_TAIL}')


def write_atomic(path, text):
    """! @brief Replace `path` with `text` (UTF-8): a temp file beside it, fsync, os.replace."""
    fd, tmp = tempfile.mkstemp(suffix=".xmp.tmp", dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _packet_reader(filepath):
    """! @brief fn() -> (values, source) of the file's packet, parsed once and only when
    needed; its `memo` dict keeps what a write worked out from it."""
    cache = []

    def packet():
        if not cache:
            cache.append(xmp_import.resolve_xmp(filepath)[:2])
        return cache[0]
    packet.memo = {}
    return packet


def resolve(filepath, values, packet=None, unknown=()):
    """! @brief Every part's value to write: `values` through each part's resolve rule
    (by default None keeps what the sidecar holds; a module part without a value gets its
    `empty`), the regions normalized.
    @param packet   fn() -> the file's (values, source) (_packet_reader), shared with the caller.
    @param unknown  names of parts whose stored value can't be read (a sidecar exiv2
                    rejects): None, and the regions normalizers do not run on them."""
    packet = packet or _packet_reader(filepath)
    out = {}
    for p in _parts.values():
        if p.name in unknown:
            out[p.name] = None
            continue
        out[p.name] = p.resolve(values.get(p.name),
                                lambda p=p: part_value(p, *packet(), filepath))
        if out[p.name] is None and p.name not in BUILTIN_PARTS:
            out[p.name] = p.empty
    if "regions" in unknown:
        return out
    regions = out.get("regions") or []
    for fn in list(_normalizers.values()):
        got = fn(filepath, regions)
        if got is not None:
            regions = got
    out["regions"] = regions
    return out


def unreadable(filepath, packet=None):
    """! @brief True when the file has a sidecar that exiv2 rejects (resolve_xmp could not
    read it) and that may hold something: what it holds is unknown, so nothing may be
    rebuilt or mirrored from it. A well-formed one without a single property (a bare
    x:xmpmeta) holds nothing to lose and counts as readable.
    @param packet  fn() -> the file's (values, source), when the caller has one."""
    side = sidecar_path(filepath)
    if not os.path.isfile(side):
        return False
    source = (packet or _packet_reader(filepath))()[1]
    if _from_sidecar(source) or not xmp_import.sidecar_unreadable(side):
        return False
    try:
        with open(side, "rb") as f:
            data = f.read()
    except OSError:
        return True
    every = tuple(o for p in _parts.values() for o in p.owns)
    return not (xmp_import.xmp_well_formed(data) and not foreign_xml(side, every))


def write(filepath, values, *, mirror=None, on_error=None, carry=""):
    """! @brief Rewrite a file's sidecar packet: the parts from `values`, everything else
    carried over. The one sidecar packet writer (core update_file calls it).
    @param values    {field: value}; a field left out or None keeps its stored value
                     (pose: {"clear": True} drops it; a list, even [], replaces). A part
                     may carry some or all of what it owns over verbatim (Part.release:
                     the regions on a write that leaves them alone, a legacy region home
                     that did not convert losslessly). With a sidecar exiv2 rejects, every
                     part the write leaves alone is carried over verbatim and written as
                     None (unknown) to the mirror and the after-write hooks.
    @param mirror    fn(filepath, written, after): the caller's DB mirror of the write;
                     it calls after() (the after-write hooks) inside its transaction.
                     Without one the hooks run directly.
    @param on_error  fn(filepath, exc): told of a failed write (logged here too).
    @param carry     extra top-level property XML (each element declaring its own
                     namespace) to carry like a foreign property: what a rebuild salvaged
                     from an unreadable sidecar that no part owns.
    @return {field: value as written}, or None when the write failed (a part's release
            rule that fails fails the write: nothing is dropped on a doubt).
    """
    try:
        values = values or {}
        packet = _packet_reader(filepath)
        side = sidecar_path(filepath)
        # a sidecar exiv2 rejects: every part the write leaves alone is carried verbatim
        unknown = {p.name for p in _parts.values() if values.get(p.name) is None} \
            if unreadable(filepath, packet) else set()
        out = resolve(filepath, values, packet, unknown)
        released, whole, built = [], set(), dict(out)
        for p in _parts.values():
            given = values.get(p.name) is not None
            got = p.owns if p.name in unknown else p.released(filepath, out.get(p.name), given, packet)
            released += got
            if p.carried_whole(got):
                whole.add(p.name)
            elif given and p.build_value is not None:
                built[p.name] = p.build_value(p, filepath, out.get(p.name), packet)
        carried = mwg_fields.current_area_uri(foreign_xml(side, released)) + (carry or "")
        write_atomic(side, build_packet(built, carried, whole))

        def after():
            for fn in list(_after_write.values()):
                fn(filepath, out)
        if mirror is not None:
            mirror(filepath, out, after)
        else:
            after()
        return out
    except Exception as e:
        log.error(f"sidecar write FAILED for {filepath}: {type(e).__name__}: {e}", exc_info=True)
        if on_error is not None:
            try:
                on_error(filepath, e)
            except Exception:
                pass
        return None


def api():
    """! @brief The registry and hooks as the `metadata` service's `sidecar` namespace."""
    return SimpleNamespace(
        Part=Part, register_part=register_part, unregister_part=unregister_part,
        parts=parts, part=part, albums_part=albums_part, BUILTIN_PARTS=BUILTIN_PARTS,
        register_regions_normalizer=register_regions_normalizer,
        unregister_regions_normalizer=unregister_regions_normalizer,
        set_regions_merger=set_regions_merger, set_legacy_converter=set_legacy_converter,
        set_dims_provider=set_dims_provider, image_dims=image_dims,
        unreadable=unreadable,
        carry_unless_written=carry_unless_written,
        register_after_write=register_after_write,
        unregister_after_write=unregister_after_write,
        read_field=read_field, read_metadata=read_metadata, sidecar_path=sidecar_path,
        salvage_collection_names=mwg_fields.salvage_collection_names,
        collections_xml=collections_xml,
        MM_NS=MM_NS, MM_URI=MM_URI, b64_json=b64_json)
