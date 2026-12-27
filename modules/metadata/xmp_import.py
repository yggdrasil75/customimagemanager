"""! @file
@brief Read XMP from a file's sidecar or embedded packet, merged with the
xmp_fields.py schema for the editor (by namespace, unknown properties listed).
Also extracts the values that fold into the app's own fields at ingest
(description, rating, artist, regions, crop). Never raises.

open_image() is how anything reads a file through exiv2: exiv2 refuses a whole
file when its XMP isn't well-formed XML ("XMP Toolkit error 201": control
characters, a bare "&", Latin-1 bytes in a UTF-8 packet - common in sidecars
other tools wrote), which would make its EXIF, IPTC and XMP all read as nothing.
Such a file is read from a cleaned copy instead; reading never modifies it
(xmp_export.repair_sidecar fixes a sidecar before the app writes to it). A JPEG or WebP
whose color profile exiv2 refuses is read the same way, without the profile (icc.py).
"""

import codecs
import copy
import os
import logging
import re
import threading
import xml.etree.ElementTree as ET
from contextlib import contextmanager

try:
    import pyexiv2
except Exception:  # pragma: no cover
    pyexiv2 = None
try:
    import file_session          # one read of a file shared by a whole step (indexing)
except Exception:  # pragma: no cover
    file_session = None
import common

from . import xmp_fields as xfields
from . import iptc_fields as ifields
from . import exif_fields as efields
from . import icc

log = logging.getLogger("xmp_import")

if pyexiv2 is not None and hasattr(pyexiv2, "set_log_level"):
    # exiv2's own "[warn] Failed to decode XMP metadata." names no file;
    # open_image logs one line per file instead
    try:
        pyexiv2.set_log_level(3)
    except Exception:
        pass

# -- malformed XMP -----------------------------------------------------------

_warned = set()
_warned_lock = threading.Lock()
# characters XML 1.0 forbids
_XML_BAD_CHARS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_BARE_AMP = r"&(?!(?:[A-Za-z_][\w.\-]*|#[0-9]+|#x[0-9A-Fa-f]+);)"
_XML_BARE_AMP = re.compile(_BARE_AMP)
_PACKET = re.compile(rb"<x:x[am]pmeta\b.*?</x:x[am]pmeta\s*>|<rdf:RDF\b.*?</rdf:RDF\s*>", re.S)
_BAD_BYTES = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_BARE_AMP_B = re.compile(_BARE_AMP.encode("ascii"))
_LONE_BYTE = re.compile("[\udc80-\udcff]")
# The xpacket wrapper every packet the app writes starts with.
XPACKET_HEAD = '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
# ... and ends with (writable in place).
XPACKET_TAIL = '<?xpacket end="w"?>'
# a file bigger than this isn't copied into memory for a lenient read
_LENIENT_MAX = 512 * 1024 * 1024


def warn_once(path, msg):
    """! @brief Log `msg` the first time `path` comes up (a malformed file is re-read often)."""
    with _warned_lock:
        if path in _warned:
            return
        _warned.add(path)
    log.warning(msg)


def _cp1252_fallback(err):
    """! @brief codecs error handler: a byte that isn't UTF-8 is read as Windows-1252."""
    return err.object[err.start:err.end].decode("cp1252", errors="replace"), err.end


codecs.register_error("cim_cp1252", _cp1252_fallback)


def clean_xmp_text(data):
    """! @brief XMP text made well-formed where that is mechanical: decoded as UTF-8
    (UTF-16 by BOM; stray non-UTF-8 bytes as Windows-1252), characters XML forbids
    dropped, a bare "&" escaped. Values are otherwise unchanged.
    @param data  bytes or str.
    """
    if isinstance(data, (bytes, bytearray)):
        data = bytes(data)
        if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            text = data.decode("utf-16", errors="replace")
        else:
            text = data.decode("utf-8", errors="cim_cp1252")
    else:
        text = str(data)
    return _XML_BARE_AMP.sub("&amp;", _XML_BAD_CHARS.sub("", text))


def xmp_well_formed(data):
    """! @brief Whether XMP text / bytes parse as XML."""
    try:
        ET.fromstring(data.encode("utf-8") if isinstance(data, str) else data)
        return True
    except ET.ParseError:
        return False


def _neutralize(data):
    """! @brief `data` with each XMP packet made parseable without changing any length
    (offsets in the container stay valid): forbidden characters become spaces, a
    bare "&" a "+", a byte that isn't UTF-8 a "?". For EXIF / IPTC only."""
    def fix(m):
        b = _BARE_AMP_B.sub(b"+", _BAD_BYTES.sub(b" ", m.group(0)))
        return _LONE_BYTE.sub("?", b.decode("utf-8", errors="surrogateescape")).encode("utf-8")
    return _PACKET.sub(fix, data)


class _LenientImage:
    """! @brief Read-only stand-in for a pyexiv2.Image exiv2 rejected: EXIF / IPTC from a
    cleaned copy, XMP from the properly cleaned packet. Writing raises: the file itself
    is never touched."""

    def __init__(self, path, body, xmp, profile=b""):
        """! @brief Wrap the cleaned copy of a file (`body`), its packet alone (`xmp`) and
        the color profile taken out of it."""
        self.filename = path
        self._d, self._x, self._icc = body, xmp, profile

    def read_icc(self):
        """! @brief The color profile as the file holds it."""
        return self._icc or (self._d.read_icc() if self._d is not None else b"")

    def copy_to_another_image(self, other, exif=True, iptc=True, xmp=True, comment=True,
                              icc=True, thumbnail=True):
        """! @brief The blocks into another image, the XMP from the cleaned packet."""
        rest = {"exif": exif, "iptc": iptc, "comment": comment, "icc": icc, "thumbnail": thumbnail}
        if self._d is not None and any(rest.values()):
            self._d.copy_to_another_image(other, xmp=False, **rest)
        if xmp:
            (self._x or self._d).copy_to_another_image(other, xmp=True, **dict.fromkeys(rest, False))

    def _xmp(self, name, empty):
        """! @brief A read method of the XMP source, or one answering `empty` without a source."""
        src = self._x or self._d
        return (lambda *a, **k: getattr(src, name)(*a, **k)) if src else (lambda *a, **k: empty)

    def __getattr__(self, name):
        """! @brief Reads go to the cleaned copies; writes are refused."""
        if name.startswith(("modify_", "clear_", "copy_to")):
            raise RuntimeError(f"{self.filename}: its metadata is malformed, opened read-only")
        if name in ("read_xmp", "read_xmp_detail"):
            return self._xmp(name, {})
        if name == "read_raw_xmp":
            return self._xmp(name, "")
        d = self.__dict__.get("_d")
        if d is None:
            if name.startswith("read_"):
                return lambda *a, **k: {}
            raise AttributeError(name)
        return getattr(d, name)

    def close(self):
        for o in (self._d, self._x):
            if o is not None:
                try:
                    o.close()
                except Exception:
                    pass


def _lenient_image(path, data=None):
    """! @brief A _LenientImage for `path`, or None when nothing in it can be read.
    @param data  the file's bytes when they were already read."""
    if data is None:
        try:
            if os.path.getsize(path) > _LENIENT_MAX:
                return None
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            return None
    is_side = path.lower().endswith(".xmp")
    m = None if is_side else _PACKET.search(data)
    packet = clean_xmp_text(data) if is_side else (clean_xmp_text(m.group(0)) if m else None)
    xmp = body = None
    if packet and xmp_well_formed(packet):
        if not packet.lstrip().startswith("<?xpacket"):
            packet = XPACKET_HEAD + packet + XPACKET_TAIL
        try:
            xmp = pyexiv2.ImageData(packet.encode("utf-8"))
        except Exception:
            xmp = None
    if is_side:
        body = xmp
    else:
        try:
            body = pyexiv2.ImageData(_neutralize(data))
        except Exception:
            body = None
    if body is None and xmp is None:
        return None
    return _LenientImage(path, body, xmp)


def _open_without_profile(path, data, error):
    """! @brief A read-only image of a file whose color profile exiv2 refuses.
    @param error  exiv2's refusal, raised again when the file can't be read without it."""
    if not data:
        if os.path.getsize(path) > _LENIENT_MAX:
            raise error
        with open(path, "rb") as fh:
            data = fh.read()
    bare, profile = icc.split(data)
    if not profile:
        raise error
    try:
        img = _LenientImage(path, pyexiv2.ImageData(bare), None, profile)
    except Exception as e:
        img = _lenient_image(path, bare) if "XMP Toolkit" in str(e) else None
        if img is None:
            raise
        img._icc = profile
    warn_once(path, f"malformed color profile in {path}; its other metadata was read without it")
    return img


def _open(path, data=None):
    """! @brief pyexiv2.Image(path) - or pyexiv2.ImageData(data) when its bytes were read
    already - surviving malformed XMP and a malformed color profile (see open_image)."""
    try:
        img = pyexiv2.ImageData(data) if data else pyexiv2.Image(path)
    except Exception as e:
        if icc.is_refusal(e):
            return _open_without_profile(path, data, e)
        if "XMP Toolkit" not in str(e):
            raise
        img = _lenient_image(path, data or None)
        if img is None:
            warn_once(path, f"malformed XMP in {path} ({str(e).strip()}); unreadable")
            raise
        warn_once(path, f"malformed XMP in {path} ({str(e).strip()}); read from a cleaned copy")
    return img


class _Shared:
    """! @brief One exiv2 handle for every reader in a file_session: each read_* call is
    made once and its result handed out as a copy (a reader may change what it got).
    Read-only: writing through it raises. The session closes it."""

    def __init__(self, img):
        """! @brief Wrap a session's shared handle; reads are memoized."""
        self._img = img
        self._memo = {}

    def __getattr__(self, name):
        """! @brief A read method, memoized per arguments; writes are refused."""
        if name.startswith(("modify_", "clear_", "copy_to")):
            raise RuntimeError("open_image: a shared read handle cannot write")
        attr = getattr(self._img, name)
        if not (callable(attr) and name.startswith("read_")):
            return attr

        def call(*a, **k):
            try:
                mk = (name, a, tuple(sorted(k.items())))
                hash(mk)
            except TypeError:
                return attr(*a, **k)
            if mk not in self._memo:
                self._memo[mk] = attr(*a, **k)
            return copy.deepcopy(self._memo[mk])
        return call

    def close(self):
        """! @brief Nothing: the session that shares the handle closes it."""
        pass                                  # shared: the session closes it

    def close_now(self):
        """! @brief Close the shared handle (the session's end)."""
        self._img.close()


def _shared_handle(s, path):
    """! @brief The session's handle for `path`: opened on first use, again when the file
    changed since (a sidecar written meanwhile). An open that failed fails the same way
    for the rest of the session without reading the file again."""
    k, sig = file_session.key(path), file_session.stat_sig(path)
    got = s["handles"].get(k)
    if got is not None and got[0] == sig:
        if isinstance(got[1], BaseException):
            raise got[1]
        return got[1]
    if got is not None and not isinstance(got[1], BaseException):
        got[1].close_now()
    try:
        h = _Shared(_open(path, file_session.data(path)))
    except Exception as e:
        s["handles"][k] = (sig, e)
        raise
    s["handles"][k] = (sig, h)
    return h


@contextmanager
def open_image(path):
    """! @brief `with open_image(p) as img:` - pyexiv2.Image(p) for reading, surviving
    malformed XMP (read from a cleaned copy; the file is not modified, and writing
    through the handle raises). Other errors propagate. Inside a file_session (indexing
    one file) the file and its sidecar are each opened once and shared."""
    s = file_session.current(path) if file_session is not None else None
    if s is not None:
        yield _shared_handle(s, path)
        return
    img = _open(path)
    try:
        yield img
    finally:
        try:
            img.close()
        except Exception:
            pass


def read_gps(path):
    """! @brief A file's position as (lat, lon), or None: the XMP sidecar first (where
    the app writes), then the file's EXIF GPS, then its embedded XMP."""
    if pyexiv2 is None or not path or not os.path.exists(path):
        return None
    side = os.path.splitext(path)[0] + ".xmp"
    sources = [(side, "xmp")] if os.path.exists(side) else []
    sources += [(path, "exif"), (path, "xmp")]
    for src, kind in sources:
        try:
            with open_image(src) as img:
                data = (img.read_exif() if kind == "exif" else img.read_xmp()) or {}
        except Exception:
            continue
        if kind == "exif":
            lat = efields.exif_degrees(data.get("Exif.GPSInfo.GPSLatitude"),
                                       data.get("Exif.GPSInfo.GPSLatitudeRef", "N"))
            lon = efields.exif_degrees(data.get("Exif.GPSInfo.GPSLongitude"),
                                       data.get("Exif.GPSInfo.GPSLongitudeRef", "E"))
        else:
            lat = xfields.parse_xmp_gps(data.get("Xmp.exif.GPSLatitude"))
            lon = xfields.parse_xmp_gps(data.get("Xmp.exif.GPSLongitude"))
        if lat is not None and lon is not None and not (abs(lat) < 1e-9 and abs(lon) < 1e-9):
            return lat, lon
    return None

# -- reading -----------------------------------------------------------------

def _candidate_paths(filepath):
    """! @brief Paths to read XMP from: the sidecar first (the app writes there), then the
    file's embedded packet (raw / DNG / JPEG imports). A JXL is never opened
    directly (pyexiv2 throws on many).
    """
    stem = os.path.splitext(filepath)[0]
    sidecar = stem + ".xmp"
    ext = os.path.splitext(filepath)[1].lower()
    seen = []
    order = [sidecar]
    if ext != ".jxl":
        order.append(filepath)
    for p in order:
        if p not in seen and os.path.exists(p):
            seen.append(p)
            yield p

def _read_raw_xmp(filepath):
    """! @brief Raw XMP {'Xmp.ns.Prop': value} from the first readable path. @return (values, source)."""
    raw, source, _ = resolve_xmp(filepath)
    return raw, source

def resolve_xmp(filepath):
    """! @brief The one XMP entry point: sidecar first, else the embedded packet.
    @return (values, source path, packet XML text or '').
    """
    if pyexiv2 is None:
        log.warning("pyexiv2 unavailable; cannot read XMP")
        return {}, None, ""
    for p in _candidate_paths(filepath):
        try:
            with open_image(p) as img:
                raw = img.read_xmp()
                xml = ""
                try:
                    # pyexiv2's raw packet, else the sidecar's text
                    xml = img.read_raw_xmp() if hasattr(img, "read_raw_xmp") else ""
                except Exception:
                    xml = ""
            if not xml and p.lower().endswith(".xmp"):
                try:
                    xml = open(p, encoding="utf-8", errors="replace").read()
                except Exception:
                    xml = ""
            if raw:
                return raw, p, xml
        except Exception as e:
            log.warning(f"pyexiv2 read_xmp failed on {p}: {e}")
    return {}, None, ""

def sidecar_unreadable(path):
    """! @brief True when an XMP sidecar exists but exiv2 rejects it (resolve_xmp then reads
    the embedded packet instead); False for a missing sidecar or one exiv2 reads, even an
    empty one."""
    if pyexiv2 is None or not os.path.isfile(path):
        return False
    try:
        with open_image(path) as img:
            img.read_xmp()
    except Exception:
        return True
    return False

def _split_tag(tag_string):
    """! @brief 'Xmp.ns.Prop' -> (ns, Prop); (None, None) otherwise."""
    parts = tag_string.split(".")
    if len(parts) >= 3 and parts[0] == "Xmp":
        # property names may contain dots (struct paths)
        return parts[1], ".".join(parts[2:])
    return None, None

def read_xmp(filepath):
    """! @brief XMP by namespace, every schema field included:
    {"source", "namespaces": [{ns, title, uri, mapped, description, fields:
    [{name, dtype, writable, is_list, feeds, note, values, raw, display,
    present}], unknown}]}. Namespaces the schema lacks are synthesised.
    """
    raw, source = _read_raw_xmp(filepath)

    by_ns = {}
    for tag_string, value in raw.items():
        ns, prop = _split_tag(tag_string)
        if ns is None:
            continue
        by_ns.setdefault(ns, {})[prop] = value

    namespaces_out = []
    for ns in xfields.XMP_NAMESPACES:
        raw_for_ns = dict(by_ns.get(ns.ns, {}))
        fields_out = []
        for f in ns.fields:
            present = f.name in raw_for_ns
            rawval = raw_for_ns.pop(f.name, None)
            d = f.to_dict()
            d["raw"] = rawval
            d["present"] = present
            d["display"] = f.label_for(rawval) if present else None
            fields_out.append(d)

        # on the file, not in the schema
        unknown = [{"name": k, "raw": v} for k, v in raw_for_ns.items()]

        namespaces_out.append({
            "ns": ns.ns,
            "title": ns.title,
            "uri": ns.uri,
            "description": ns.description,
            "mapped": ns.mapped,
            "fields": fields_out,
            "unknown": unknown,
        })

    # namespaces the schema doesn't know
    known = {n.ns for n in xfields.XMP_NAMESPACES}
    for ns_token, vals in by_ns.items():
        if ns_token in known:
            continue
        namespaces_out.append({
            "ns": ns_token,
            "title": f"{ns_token} (namespace)",
            "uri": "",
            "description": "Present on file but not yet in the schema.",
            "mapped": False,
            "fields": [],
            "unknown": [{"name": k, "raw": v} for k, v in vals.items()],
        })

    return {"source": source, "namespaces": namespaces_out}

# -- ingest folding --
def _as_list(v):
    """! @brief A value as a list ([] for None)."""
    if v is None:
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]

def _langalt_text(value):
    """! @brief Plain text of a value that may be lang-alt (x-default preferred), or ""."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if not value:
            return ""
        for k, v in value.items():
            if "x-default" in str(k):
                return str(v)
        return str(next(iter(value.values())))
    lst = _as_list(value)
    return str(lst[0]) if lst else ""

def folded_values(filepath):
    """! @brief XMP values that fold into the app's own fields, by fixed precedence:
    description: acdsee:Caption > dc:description > crd/crs:Description;
    rating: acdsee:Rating > dex:Rating. Keyword sources (feeds "keywords") are not
    folded here: the tagging module reads them.
    @return {"description": str or None, "rating": float or None, "event": str or None,
            "catalog_sets": [...]}.
    """
    raw, _ = _read_raw_xmp(filepath)
    feeds = xfields.feed_map()

    # lower index wins; unlisted sources go last
    DESC_ORDER = [("acdsee", "Caption"), ("dc", "description"),
                  ("crd", "Description"), ("crs", "Description")]
    RATING_ORDER = [("acdsee", "Rating"), ("dex", "Rating")]

    def _rank(order, key):
        try:
            return order.index(key)
        except ValueError:
            return len(order)

    desc_cands, rating_cands = [], []
    event, catalog_sets = None, []
    for tag_string, value in raw.items():
        ns, prop = _split_tag(tag_string)
        target = feeds.get((ns, prop)) if ns else None
        if not target:
            continue
        if target == "description":
            text = _langalt_text(value)
            if text and text.strip():
                desc_cands.append((_rank(DESC_ORDER, (ns, prop)), text.strip()))
        elif target == "rating":
            try:
                rating_cands.append((_rank(RATING_ORDER, (ns, prop)), float(value)))
            except (TypeError, ValueError):
                log.warning(f"{ns}:{prop} rating not numeric on {filepath}: {value!r}")
        elif target == "event":
            text = _langalt_text(value)
            if text and text.strip() and not event:
                event = text.strip()
        elif target == "catalog_sets":
            catalog_sets.extend(str(x).strip() for x in _as_list(value) if str(x).strip())

    description = min(desc_cands, key=lambda t: t[0])[1] if desc_cands else None
    rating = min(rating_cands, key=lambda t: t[0])[1] if rating_cands else None
    return {"description": description, "rating": rating,
            "event": event, "catalog_sets": catalog_sets}

def dc_extras(filepath):
    """! @brief Dublin Core creator, earliest date and language (nothing consumes this yet).
    @return {"creator": [...], "date": str or None, "language": [...]}.
    """
    raw, _ = _read_raw_xmp(filepath)
    creator = [str(x) for x in _as_list(raw.get("Xmp.dc.creator")) if str(x).strip()]
    language = [str(x) for x in _as_list(raw.get("Xmp.dc.language")) if str(x).strip()]
    dates = [str(x) for x in _as_list(raw.get("Xmp.dc.date")) if str(x).strip()]
    date = min(dates) if dates else None  # ISO dates sort chronologically
    return {"creator": creator, "date": date, "language": language}

# -- IPTC Extension: artist, AI provenance, model age, persons, DataOnScreen regions --

def iptcext_creators(filepath):
    """! @brief Artist names from IPTC Extension ArtworkCreator and CreatorName ([] when none)."""
    raw, _ = _read_raw_xmp(filepath)
    if not raw:
        return []
    names = []
    for key, val in raw.items():
        ns, prop = _split_tag(key)
        if ns != "iptcExt":
            continue
        # the property or its flattened array forms
        base = prop.split("[", 1)[0] if prop else prop
        if base in ("ArtworkCreator", "CreatorName"):
            text = _langalt_text(val)
            if text and text.strip():
                names.append(text.strip())
    seen, out = set(), []
    for n in names:
        if n not in seen:
            seen.add(n); out.append(n)
    return out

def iptcext_model_age(filepath):
    """! @brief The lowest IPTC Extension ModelAge, or None."""
    raw, _ = _read_raw_xmp(filepath)
    if not raw:
        return None
    ages = []
    for key, val in raw.items():
        ns, prop = _split_tag(key)
        if ns != "iptcExt" or not prop:
            continue
        if prop.split("[", 1)[0] == "ModelAge":
            for v in _as_list(val):
                try:
                    ages.append(int(str(v).strip()))
                except (TypeError, ValueError):
                    continue
    return min(ages) if ages else None

def iptcext_persons(filepath):
    """! @brief Names from PersonInImage and PersonInImageWDetails, de-duplicated."""
    raw, _ = _read_raw_xmp(filepath)
    if not raw:
        return []
    names = []
    for key, val in raw.items():
        ns, prop = _split_tag(key)
        if ns != "iptcExt" or not prop:
            continue
        base = prop.split("[", 1)[0]
        if base == "PersonInImage":
            for v in _as_list(val):
                s = str(v).strip()
                if s:
                    names.append(s)
        elif base == "PersonInImageName":
            s = _langalt_text(val).strip()
            if s:
                names.append(s)
    seen, out = set(), []
    for n in names:
        if n not in seen:
            seen.add(n); out.append(n)
    return out

def prism_extras(filepath):
    """! @brief PRISM fields that map to columns.
    @return {"genre": [...], "alt_of": [...] (HasAlternative and IsAlternativeOf),
            "page_count": int or None}.
    """
    raw, _ = _read_raw_xmp(filepath)
    if not raw:
        return {"genre": [], "alt_of": [], "page_count": None}

    def _strs(*keys):
        out, seen = [], set()
        for k in keys:
            for v in _as_list(raw.get(k)):
                s = str(v).strip()
                if s and s not in seen:
                    seen.add(s); out.append(s)
        return out

    genre = _strs("Xmp.prism.Genre")
    alt_of = _strs("Xmp.prism.HasAlternative", "Xmp.prism.IsAlternativeOf")
    page_count = None
    pc = raw.get("Xmp.prism.PageCount")
    if pc is not None:
        try:
            page_count = int(str(_as_list(pc)[0]).strip())
        except (TypeError, ValueError, IndexError):
            page_count = None
    return {"genre": genre, "alt_of": alt_of, "page_count": page_count}

def is_ai_generated(filepath):
    """! @brief True when IPTC Extension marks the file AI-generated: an AI prompt / system
    field has a value, or DigitalSourceType is a synthetic one.
    """
    raw, _ = _read_raw_xmp(filepath)
    if not raw:
        return False
    AI_FIELDS = ("AIPromptInformation", "AIPromptWriterName",
                 "AISystemUsed", "AISystemVersionUsed")
    for key, val in raw.items():
        ns, prop = _split_tag(key)
        if ns != "iptcExt" or not prop:
            continue
        base = prop.split("[", 1)[0]
        if base in AI_FIELDS:
            if str(_langalt_text(val)).strip():
                return True
        elif base == "DigitalSourceType":
            iri = str(_langalt_text(val)).strip().lower()
            if any(m in iri for m in ifields.AI_DIGITAL_SOURCE_MARKERS):
                return True
    return False

# IPTC Extension DataOnScreen text regions -> MWG regions (unconfirmed).
# IPTC areas are top-left x / y with w / h (normalized); converted to centre form.
# RegionText becomes the label. Keys are matched without their prefixes (see
# _strip_prefixes), like ImageRegion's.

def _dos_field(fields, *names):
    """! @brief The first non-empty DataOnScreen field of `names` (prefix-free, lower case)."""
    for n in names:
        v = fields.get(n)
        if v is not None and str(v).strip() != "":
            return v
    return None


def _dos_region(fields):
    """! @brief One DataOnScreen item as a region dict, or None when it has no usable box."""
    try:
        x = float(_dos_field(fields, "region/x", "regionx"))
        y = float(_dos_field(fields, "region/y", "regiony"))
        w = float(_dos_field(fields, "region/w", "regionw"))
        h = float(_dos_field(fields, "region/h", "regionh"))
    except (TypeError, ValueError):
        return None
    if not (w > 0 and h > 0):
        return None
    text = _dos_field(fields, "regiontext", "region/regiontext")
    label = str(text).strip() if text else ""
    return {
        # top-left -> centre
        "class_name": label or "text",
        "region_type": "text",
        "cx": x + w / 2.0, "cy": y + h / 2.0, "w": w, "h": h,
        "confirmed": False,
        "uuid": None,
        "region_description": label,
        "region_tags": [],
    }


def parse_dataonscreen_regions(xmp):
    """! @brief DataOnScreen text regions as MWG region dicts, or []. Accepts the nested
    struct path and ExifTool's flattened 'DataOnScreenRegionX' names, under whatever
    prefix the packet binds.
    """
    return [r for _idx, fields in sorted(_struct_items(xmp, _DOS_ITEM).items())
            if (r := _dos_region(fields)) is not None]

# Legacy IPTC Extension ImageRegion -> MWG regions (centre form, normalized).
# Keys are matched without their prefix and case-insensitively: exiv2 names struct
# fields with the packet's own prefix ("Iptc4xmpExt:rbX" in a file another program
# wrote, "iptcExt:RbX" elsewhere). Shapes: a rectangle is its box; a circle (rbX / rbY
# the centre, rbRx the radius, relative to the image width) its bounding box; a
# polygon (rbVertices) its bounding box with the outline kept as the region's
# `polygon`. Pixel units are divided by the image size, which `dims` gives; without
# it a pixel region is skipped.

# The IPTC Extension namespace (ImageRegion, DataOnScreen).
IPTC_EXT_URI = ifields.IPTCEXT_URI
# ACDSee's region namespace (acdsee-rs:Regions).
ACDSEE_RS_URI = xfields.ACDSEE_RS_URI
# The top-level properties holding regions in a legacy form (namespace URI, local name).
# They are folded into the MWG list on read; the sidecar's regions part owns them and
# drops one on a regions write only when it converted losslessly (legacy_region_items),
# else it is carried over verbatim.
LEGACY_REGION_PROPS = ((IPTC_EXT_URI, "ImageRegion"), (IPTC_EXT_URI, "DataOnScreen"),
                       (ACDSEE_RS_URI, "Regions"))

# exiv2 names a struct's fields with the prefix the packet binds, and the top property
# with the one registered for the namespace (or the packet's while none is), so the
# legacy region parsers match keys without their prefixes.
_IR_ITEM = re.compile(r"^Xmp\.[^.]+\.ImageRegion\[(\d+)\](?:/(.*))?$")
_DOS_ITEM = re.compile(r"^Xmp\.[^.]+\.DataOnScreen\[(\d+)\](?:/(.*))?$")
_ACD_ITEM = re.compile(r"^(Xmp\.[^.]+)\.Regions/[^/]+:RegionList\[(\d+)\](?:/(.*))?$")


def _strip_prefixes(path):
    """! @brief "Iptc4xmpExt:RegionBoundary/Iptc4xmpExt:rbX" -> "regionboundary/rbx"."""
    return "/".join(seg.split(":", 1)[-1] for seg in path.split("/")).lower()


def _struct_items(xmp, pattern):
    """! @brief {item key: {prefix-free lower-case sub path: value}} of the struct array
    items `pattern` matches. Its last group is the sub path, the others make the item
    key (a tuple; digits as ints, so keys sort in document order)."""
    items = {}
    for k, v in (xmp or {}).items():
        m = pattern.match(str(k))
        if m and m.groups()[-1]:
            key = tuple(int(g) if g.isdigit() else g for g in m.groups()[:-1])
            items.setdefault(key, {})[_strip_prefixes(m.groups()[-1])] = v
    return items


def _legacy_region_items(xmp):
    """! @brief {(item index,): {prefix-free lower-case sub path: value}} of ImageRegion."""
    return _struct_items(xmp, _IR_ITEM)


def _num(v):
    """! @brief A float from an XMP value, or None."""
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def _clamp01(v):
    return max(0.0, min(1.0, v))


def _iptc_boundary(fields, dims):
    """! @brief (cx, cy, w, h, polygon or None) of one RegionBoundary, normalized, or None
    when it can't be placed (bad numbers, pixel units without the image size)."""
    rb = "regionboundary/"
    shape = str(fields.get(rb + "rbshape") or "rectangle").strip().lower()
    unit = str(fields.get(rb + "rbunit") or "relative").strip().lower()
    W = H = None
    if unit == "pixel" or shape == "circle":
        got = dims() if callable(dims) else dims
        if got and got[0] and got[1]:
            W, H = float(got[0]), float(got[1])
    if unit == "pixel" and not W:
        return None
    sx, sy = (W, H) if unit == "pixel" else (1.0, 1.0)
    if shape == "polygon":
        idx = sorted({int(m.group(1)) for k in fields
                      for m in [re.match(r"regionboundary/rbvertices\[(\d+)\]/rbx$", k)] if m})
        pts = []
        for i in idx:
            x = _num(fields.get(f"{rb}rbvertices[{i}]/rbx"))
            y = _num(fields.get(f"{rb}rbvertices[{i}]/rby"))
            if x is None or y is None:
                return None
            pts.append([_clamp01(x / sx), _clamp01(y / sy)])
        if len(pts) < 3:
            return None
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        return (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0, pts
    x, y = _num(fields.get(rb + "rbx")), _num(fields.get(rb + "rby"))
    if x is None or y is None:
        return None
    if shape == "circle":
        r = _num(fields.get(rb + "rbrx"))
        if r is None or r <= 0:
            return None
        if unit == "pixel":
            rw, rh = r / W, r / H
        else:                       # relative to the width; the height needs the aspect
            rw, rh = r, (r * W / H if W else r)
        cx, cy = x / sx, y / sy
        x0, x1 = _clamp01(cx - rw), _clamp01(cx + rw)
        y0, y1 = _clamp01(cy - rh), _clamp01(cy + rh)
        return (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0, None
    if shape != "rectangle":
        return None
    w, h = _num(fields.get(rb + "rbw")), _num(fields.get(rb + "rbh"))
    if w is None or h is None:
        return None
    x0, y0 = _clamp01(x / sx), _clamp01(y / sy)
    x1, y1 = _clamp01((x + w) / sx), _clamp01((y + h) / sy)
    return (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0, None


def _iptc_region(fields, dims):
    """! @brief One ImageRegion item as a region dict, or None when it can't be placed.
    @param dims  (width, height), or fn() -> that, or None (see parse_legacy_iptc_regions)."""
    geo = _iptc_boundary(fields, dims)
    if geo is None:
        return None
    cx, cy, w, h, poly = geo
    if not (w > 0 and h > 0):
        return None
    rid = str(fields.get("rid") or "").strip().lower()
    name = next((_langalt_text(fields.get(k)).strip()
                 for k in ("name", "name/alt/li[1]", "regionname")
                 if _langalt_text(fields.get(k)).strip()), "object")
    # IPTC has no MWG Type; the class stands in, as for an MWG region without one
    r = {"class_name": name, "region_type": name, "cx": cx, "cy": cy, "w": w, "h": h,
         "confirmed": rid != "unconfirmed",
         "uuid": None, "region_description": "", "region_tags": []}
    if poly:
        r["polygon"] = poly
    return r


def _once(dims):
    """! @brief fn() -> the image size from `dims` ((w, h), fn() -> that, or None), asked
    for once (a failure is logged and reads as unknown)."""
    cache = []

    def size():
        if not cache:
            try:
                cache.append(dims() if callable(dims) else dims)
            except Exception as e:
                log.warning(f"legacy IPTC regions: image size: {e}")
                cache.append(None)
        return cache[0]
    return size


def parse_legacy_iptc_regions(xmp, dims=None):
    """! @brief Xmp.iptcExt.ImageRegion regions as centre-form region dicts, or [].
    @param xmp   the parsed XMP value dict.
    @param dims  (width, height) of the image, or fn() -> that (called only when a region
                 needs it: pixel units, a circle's aspect); None when unknown.
    The region's Name is its class; an rId of "unconfirmed" (how this app once wrote a
    suggestion) imports unconfirmed, anything else confirmed.
    """
    size = _once(dims)
    return [r for _idx, fields in sorted(_legacy_region_items(xmp).items())
            if (r := _iptc_region(fields, size)) is not None]

# ACDSee regions (acdsee-rs) -> MWG regions. Areas are centre x / y with w / h,
# normalized, so the conversion is a rename. DLYArea (user-placed) is preferred
# over ALGArea (detector guess). Keys are matched without their prefixes; an item
# without either area (an mwg-rs RegionList item has Area) is not an ACDSee region.

def _acd_area(fields, which):
    """! @brief (cx, cy, w, h) of a region's DLYArea or ALGArea ("dlyarea" / "algarea"),
    or None."""
    try:
        cx, cy, w, h = (float(fields.get(f"{which}/{c}", "")) for c in ("x", "y", "w", "h"))
    except (TypeError, ValueError):
        return None
    if not (w > 0 and h > 0):
        return None
    return cx, cy, w, h

def _acd_region(fields):
    """! @brief One ACDSee RegionList item as a region dict, or None without an area."""
    area = _acd_area(fields, "dlyarea")
    confirmed = area is not None
    if area is None:
        area = _acd_area(fields, "algarea")
    if area is None:
        return None
    cx, cy, w, h = area
    name = str(fields.get("name") or "")
    rtype = str(fields.get("type") or "")
    return {
        "class_name": name or rtype or "object",
        "region_type": rtype or name or "object",
        "cx": cx, "cy": cy, "w": w, "h": h,
        "confirmed": confirmed,
        "uuid": None,
        "region_description": "",
        "region_tags": [],
    }


def parse_acdsee_regions(xmp):
    """! @brief ACDSee regions as MWG region dicts, or []. A DLYArea imports confirmed, an
    ALGArea unconfirmed; Type is the class only when Name is missing.
    """
    return [r for _key, fields in sorted(_struct_items(xmp, _ACD_ITEM).items())
            if (r := _acd_region(fields)) is not None]

# A legacy region property is dropped from a rewritten sidecar only when every item of it
# converts losslessly: it parses, and it carries nothing the mwg-rs form can't hold (an
# IPTC circle, PersonInImage, rRole, rCtype, an rId that is an identifier, a Name in more
# than one language, ACDSee's second area, a DataOnScreen unit or rotation, ...). Fields
# are prefix-free, lower-case sub paths (see _strip_prefixes); a struct or array node's
# own key ('type="Struct"') is the empty path or a listed container.

# ImageRegion item fields the mwg-rs form holds (rbvertices[n]/... checked apart).
_IR_LOSSLESS = {"", "regionboundary", "regionboundary/rbshape", "regionboundary/rbunit",
                "regionboundary/rbx", "regionboundary/rby", "regionboundary/rbw",
                "regionboundary/rbh", "regionboundary/rbvertices", "name", "regionname", "rid"}
_IR_VERTEX = re.compile(r"^regionboundary/rbvertices\[\d+\](?:/rb[xy])?$")
# DataOnScreen item fields the mwg-rs form holds (relative units only).
_DOS_LOSSLESS = {"", "region", "region/x", "region/y", "region/w", "region/h", "region/unit",
                 "regionx", "regiony", "regionw", "regionh", "regionunit",
                 "regiontext", "region/regiontext"}
# ACDSee item fields the mwg-rs form holds (one area: DLYArea or ALGArea, not both).
_ACD_LOSSLESS = {"", "name", "type", "dlyarea", "dlyarea/x", "dlyarea/y", "dlyarea/w",
                 "dlyarea/h", "algarea", "algarea/x", "algarea/y", "algarea/w", "algarea/h"}
# Every exiv2 key of the ImageRegion property: the bag itself, then its items.
_IR_KEY = re.compile(r"^Xmp\.[^.]+\.ImageRegion(?:\[|$)")
_DOS_KEY = re.compile(r"^Xmp\.[^.]+\.DataOnScreen(?:\[|$)")
# acdsee-rs:Regions under whatever prefix the packet binds (mwg-rs:Regions is exiv2's
# registered "mwg-rs" prefix, so it is told apart by that).
_ACD_KEY = re.compile(r"^Xmp\.(?!mwg-rs\.)[^.]+\.Regions(?:/|$)")
# acdsee-rs:Regions sub paths outside the item list that carry nothing of their own.
_ACD_TOP = re.compile(r"^Xmp\.[^.]+\.Regions(?:/[^/]+:RegionList|/[^/]+:AppliedToDimensions(?:/.*)?)?$")


def _bag_or_struct(v):
    """! @brief True for exiv2's value of an array / struct node itself."""
    return isinstance(v, str) and v.strip().startswith("type=")


def _single_lang(v):
    """! @brief True for a text value, or a lang-alt with only its default language."""
    if isinstance(v, dict):
        return len(v) <= 1
    return not isinstance(v, (list, tuple)) or len(v) <= 1


def _iptc_lossless(fields):
    """! @brief True when an ImageRegion item carries only what the mwg-rs form holds."""
    for k, v in fields.items():
        if k not in _IR_LOSSLESS and not _IR_VERTEX.match(k):
            return False
    shape = str(fields.get("regionboundary/rbshape") or "rectangle").strip().lower()
    unit = str(fields.get("regionboundary/rbunit") or "relative").strip().lower()
    rid = str(fields.get("rid") or "").strip().lower()
    return (shape in ("rectangle", "polygon") and unit in ("relative", "pixel")
            and rid in ("", "unconfirmed")
            and _single_lang(fields.get("name")) and _single_lang(fields.get("regionname")))


def _dos_lossless(fields):
    """! @brief True when a DataOnScreen item carries only what the mwg-rs form holds."""
    unit = str(_dos_field(fields, "region/unit", "regionunit") or "relative").strip().lower()
    return all(k in _DOS_LOSSLESS for k in fields) and unit in ("relative", "normalized")


def _acd_lossless(fields):
    """! @brief True when an ACDSee item carries only what the mwg-rs form holds."""
    return (all(k in _ACD_LOSSLESS for k in fields)
            and not (_acd_area(fields, "dlyarea") and _acd_area(fields, "algarea")))


def _items_of(xmp, key_re, item_re, lossless, convert, top_ok):
    """! @brief One legacy property's items as converted regions (None for an item that
    does not convert losslessly), or None when the property is absent from `xmp`."""
    keys = [k for k in (xmp or {}) if key_re.match(str(k))]
    if not keys:
        return None
    items = _struct_items({k: xmp[k] for k in keys}, item_re)
    out = []
    # a key of the property that is neither an item field nor a node carrying nothing
    # (the bag, the region list) holds something no item conversion keeps
    for k in keys:
        m = item_re.match(str(k))
        if m is None and not top_ok(str(k), xmp[k]):
            out.append(None)
    for _key, fields in sorted(items.items()):
        out.append(convert(fields) if lossless(fields) else None)
    return out


def legacy_region_items(xmp, dims=None):
    """! @brief Each legacy region property a parsed packet holds, item by item, as its
    conversion to the app's region form.
    @param dims  as parse_legacy_iptc_regions.
    @return {(namespace URI, local name): [region dict, or None for an item that does not
            convert losslessly (not parsed, or carrying fields mwg-rs can't hold)]};
            a property the packet lacks is left out.
    """
    size = _once(dims)
    out = {}
    for prop, key_re, item_re, lossless, convert, top_ok in (
            ((IPTC_EXT_URI, "ImageRegion"), _IR_KEY, _IR_ITEM, _iptc_lossless,
             lambda f: _iptc_region(f, size),
             lambda k, v: "[" not in k and _bag_or_struct(v)),
            ((IPTC_EXT_URI, "DataOnScreen"), _DOS_KEY, _DOS_ITEM, _dos_lossless, _dos_region,
             lambda k, v: "[" not in k and _bag_or_struct(v)),
            ((ACDSEE_RS_URI, "Regions"), _ACD_KEY, _ACD_ITEM, _acd_lossless, _acd_region,
             lambda k, v: bool(_ACD_TOP.match(k)))):
        items = _items_of(xmp, key_re, item_re, lossless, convert, top_ok)
        if items is not None:
            out[prop] = items
    return out

def document_id(path):
    """! @brief A file's xmpMM:DocumentID (media file or sidecar path), or None."""
    return resolve_xmp(path)[0].get("Xmp.xmpMM.DocumentID") or None

def raw_file_name(path):
    """! @brief The camera raw a file was developed from (crs / crd RawFileName), or None."""
    xmp = resolve_xmp(path)[0] or {}
    name = xmp.get("Xmp.crs.RawFileName") or xmp.get("Xmp.crd.RawFileName")
    return (str(name).strip() or None) if name else None

def sidecar_orientation(path):
    """! @brief The EXIF Orientation a file's sidecar adds (tiff:Orientation), 1 when the
    file has no sidecar or the sidecar none."""
    if not os.path.exists(os.path.splitext(path)[0] + ".xmp"):
        return 1
    try:
        vals, src, _xml = resolve_xmp(path)
    except Exception:
        return 1
    if not (src and src.lower().endswith(".xmp")):
        return 1
    return common.norm_orientation((vals or {}).get("Xmp.tiff.Orientation"))

def crs_crop(vals):
    """! @brief Camera Raw's crs:HasCrop / CropTop / CropLeft / CropBottom / CropRight /
    CropAngle from an XMP value dict, normalised to the frame before orientation (Adobe
    semantics).
    @return (crop {left, top, right, bottom} 0..1 or None, angle in degrees)."""
    vals = vals or {}
    if str(vals.get("Xmp.crs.HasCrop", "")).strip().lower() not in ("true", "1"):
        return None, 0.0
    try:
        raw = {"left": float(vals["Xmp.crs.CropLeft"]), "top": float(vals["Xmp.crs.CropTop"]),
               "right": float(vals["Xmp.crs.CropRight"]),
               "bottom": float(vals["Xmp.crs.CropBottom"])}
        crop = common.clean_crop(raw)
    except (KeyError, TypeError, ValueError):
        return None, 0.0
    try:
        return crop, float(vals.get("Xmp.crs.CropAngle") or 0.0)
    except (TypeError, ValueError):
        return crop, 0.0

# -- crop geometry (crd), for crop / duplicate detection --
def crop_box(filepath):
    """! @brief Camera Raw's crd crop as {x, y, w, h, angle}, top-left and 0..1 of the
    original frame, or None. A full frame still returns a box.
    """
    raw, _ = _read_raw_xmp(filepath)
    if not raw:
        return None

    def _f(key):
        v = raw.get(f"Xmp.crd.{key}")
        if v is None:
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    top, left = _f("CropTop"), _f("CropLeft")
    bottom, right = _f("CropBottom"), _f("CropRight")
    if None in (top, left, bottom, right):
        return None
    w, h = right - left, bottom - top
    if not (w > 0 and h > 0):
        return None
    angle = _f("CropAngle") or 0.0
    return {"x": left, "y": top, "w": w, "h": h, "angle": angle}

def is_cropped(filepath, epsilon=1e-3):
    """! @brief True when the crd crop keeps less than the full frame."""
    box = crop_box(filepath)
    if box is None:
        return False
    return box["w"] < 1.0 - epsilon or box["h"] < 1.0 - epsilon

def summarize(filepath):
    """! @brief Counts of present known fields and unknown tags."""
    data = read_xmp(filepath)
    present = sum(1 for n in data["namespaces"]
                  for f in n["fields"] if f.get("present"))
    unknown = sum(len(n["unknown"]) for n in data["namespaces"])
    return {"present": present, "unknown": unknown, "source": data["source"]}