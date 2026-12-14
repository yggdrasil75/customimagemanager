"""! @file
@brief MWG description / keyword reconciliation with exiv2.

The app's own home for a file's description and keywords is XMP: dc:description
and dc:subject in the sidecar (description.py writes the one, the tagging module the
other, through the metadata service). The Metadata Working Group guidance
also names the legacy copies a file may carry inside itself:

    Description   EXIF ImageDescription, IPTC Caption-Abstract, XMP dc:description
    Keywords      IPTC Keywords, XMP dc:subject

plus the Windows XP tags Explorer writes (XPComment, XPKeywords). A writer has to
keep every copy in agreement, or other programs show stale text.

Reading the description (read_description): the sidecar's dc:description when it has
one (written blank, it is a cleared description); else the file's own copies, as
exiftool's MWG:Description reads them: a non-blank EXIF ImageDescription wins; else
XMP when there is no IPTC caption or the Photoshop IPTC digest says IPTC and XMP were
written together; else IPTC, with a caption cut at the 2000-byte IIM limit recovered
from a longer XMP that starts with it. XPComment and other programs' copies (ACDSee,
Camera Raw) are only a fallback for files without any MWG copy. The metadata module
adopts what the file's copies say into the sidecar when it indexes the file, so the
sidecar is the one home from then on.

Writing the description (sync_embedded) follows MWG too: EXIF ImageDescription is
written into a file that has an EXIF block, IPTC Caption-Abstract into one that
already has IPTC (exiftool's EditGroup), embedded dc:description into one that has an
XMP packet; XPComment only where it is already present; the stale IPTC digest exiv2
leaves behind is refreshed. Keyword copies are only kept in step where present.

Nothing is added to a file without any EXIF / IPTC / XMP block. Files exiv2 can't
write (JXL, video containers, read-only files) are left alone and reported as skipped.
sync_sidecar_copies() does the same for the other homes inside the sidecar that the
reader folds into the two fields (ACDSee, Camera Raw, Expression Media, PRISM,
IPTC Extension persons), so none of them brings a cleared value back.
"""
import contextlib
import copy
import io
import logging
import os
import re
import tempfile
import xml.etree.ElementTree as ET

try:
    import pyexiv2
except Exception:  # pragma: no cover
    pyexiv2 = None

from . import exif_import, iptc_fields, xmp_import, xmp_export

log = logging.getLogger("mwg_sync")

EXIF_DESC = "Exif.Image.ImageDescription"
XP_COMMENT = "Exif.Image.XPComment"
XP_KEYWORDS = "Exif.Image.XPKeywords"
IPTC_CAPTION = "Iptc.Application2.Caption"
IPTC_KEYWORDS = "Iptc.Application2.Keywords"
IPTC_CHARSET = "Iptc.Envelope.CharacterSet"
XMP_DESC = "Xmp.dc.description"
XMP_SUBJECT = "Xmp.dc.subject"
## @brief Not an exiv2 key: names the Photoshop IPTC digest in a write report.
IPTC_DIGEST = "Photoshop.IPTCDigest"

## @brief IPTC-IIM limits: Caption-Abstract 2000 bytes, each Keyword 64 bytes.
IPTC_CAPTION_MAX = 2000
IPTC_KEYWORD_MAX = 64
## @brief ISO 2022 escape for UTF-8, set on any IPTC record we write non-ASCII into.
UTF8_ESC = "\x1b%G"

## @brief Formats exiv2 writes EXIF / IPTC / XMP into. Everything else (JXL, HEIF / AVIF
# and video containers, GIF, audio, books) keeps its metadata in the sidecar only.
WRITABLE = {".jpg", ".jpeg", ".jpe", ".png", ".webp", ".tif", ".tiff", ".jp2", ".psd"}


def _langalt_text(v):
    """! @brief The x-default text of a lang-alt value pyexiv2 returns ({'lang="x-default"': t})."""
    if isinstance(v, dict):
        return str(v.get('lang="x-default"') or next(iter(v.values()), "") or "")
    return "" if v is None else str(v)


def _as_list(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    return [str(v)]


def split_xp(text):
    """! @brief XPKeywords text ("a; b; c") as a list."""
    return [s.strip() for s in str(text or "").replace(",", ";").split(";") if s.strip()]


def _read_file(filepath):
    """! @brief (exif, iptc, xmp) dicts the media file itself carries; {} for any it can't give."""
    exif, iptc, xmp = {}, {}, {}
    if pyexiv2 is None or not filepath or not os.path.isfile(filepath):
        return exif, iptc, xmp
    try:
        with xmp_import.open_image(filepath) as img:
            for name, fn in (("exif", img.read_exif), ("iptc", img.read_iptc), ("xmp", img.read_xmp)):
                try:
                    val = fn() or {}
                except Exception:
                    val = {}
                if name == "exif":
                    exif = val
                elif name == "iptc":
                    iptc = val
                else:
                    xmp = val
    except Exception as e:
        log.debug(f"embedded read {filepath}: {e}")
    if not exif and filepath.lower().endswith(".jxl"):
        # exiv2 refuses most JXL containers: their Exif box, as bare TIFF
        try:
            blob = exif_import._jxl_exif_blob(filepath)
            exif = (pyexiv2.ImageData(blob).read_exif() or {}) if blob else {}
        except Exception as e:
            log.debug(f"jxl Exif box {filepath}: {e}")
    return exif, iptc, xmp


def sidecar_path(media_path):
    """! @brief The app's sidecar for a media file: <stem>.xmp beside it."""
    return os.path.splitext(media_path)[0] + ".xmp"


def _read_sidecar(media_path):
    """! @brief The raw XMP dict of a media file's sidecar, or None when it has none."""
    side = sidecar_path(media_path)
    if pyexiv2 is None or not os.path.isfile(side):
        return None
    try:
        with xmp_import.open_image(side) as img:
            return img.read_xmp() or {}
    except Exception as e:
        log.debug(f"sidecar read {side}: {e}")
        return {}


def _first_text(raw, keys):
    """! @brief (key, text) of the first non-blank lang-alt / text value among `keys`."""
    for k in keys:
        t = _langalt_text((raw or {}).get(k)).strip()
        if t:
            return k, t
    return None, ""


def exif_description(media_path):
    """! @brief The media file's own EXIF ImageDescription ('' when it has none)."""
    exif, _iptc, _xmp = _read_file(media_path)
    return str(exif.get(EXIF_DESC) or "").strip()


def recover_truncated(iptc, xmp, limit=IPTC_CAPTION_MAX):
    """! @brief exiftool's RecoverTruncatedIPTC: an IPTC value cut at the IIM limit comes
    back whole from an XMP value that is longer and starts with it.
    @param iptc   the IPTC text.
    @param xmp    the XMP text, or None.
    @param limit  the dataset's byte limit."""
    if xmp is None or iptc is None:
        return iptc
    # a clip on a character boundary may end up to 3 bytes short of the limit
    if len(iptc.encode("utf-8")) >= limit - 3 and len(xmp) > len(iptc) and xmp.startswith(iptc):
        return xmp
    return iptc


def read_description(media_path, sidecar=True):
    """! @brief A file's description by the MWG rules (see the file comment).
    @param media_path  the media file (its sidecar is <stem>.xmp).
    @param sidecar     False ignores the sidecar (what the file alone says).
    @return {"text": str, "source": the key it came from ("" when none)}.
    """
    side = _read_sidecar(media_path) if sidecar else None
    if side is not None and XMP_DESC in side:
        # the app's home holds one (an empty one is a cleared description): the answer
        return {"text": _langalt_text(side[XMP_DESC]).strip(), "source": f"sidecar:{XMP_DESC}"}

    exif, iptc, emb_xmp = _read_file(media_path)
    exif_t = str(exif.get(EXIF_DESC) or "")
    if exif_t.strip(" ").strip():
        return {"text": exif_t.strip(), "source": EXIF_DESC}

    if XMP_DESC in emb_xmp:
        xmp_t = _langalt_text(emb_xmp.get(XMP_DESC)).strip()
    else:
        xmp_t = None
    iptc_v = iptc.get(IPTC_CAPTION)
    iptc_t = (iptc_v[0] if isinstance(iptc_v, (list, tuple)) and iptc_v else iptc_v)
    iptc_t = str(iptc_t).strip() if iptc_t not in (None, "", []) else None

    if iptc_t is None:
        if xmp_t:
            return {"text": xmp_t, "source": XMP_DESC}
    else:
        dig = iptc_fields.digest_state(media_path)
        in_step = dig["stored"] is not None and (dig["current"] is None or dig["match"])
        if in_step and xmp_t:
            return {"text": xmp_t, "source": XMP_DESC}
        text = recover_truncated(iptc_t, xmp_t)
        return {"text": text, "source": XMP_DESC if text is not iptc_t else IPTC_CAPTION}

    # outside MWG: Windows Explorer's comment, then other programs' XMP copies
    xp = str(exif.get(XP_COMMENT) or "").strip()
    if xp:
        return {"text": xp, "source": XP_COMMENT}
    key, text = _first_text(side if side is not None else emb_xmp, SIDECAR_DESC_COPIES)
    if key:
        return {"text": text, "source": (f"sidecar:{key}" if side is not None else key)}
    return {"text": "", "source": ""}


# -- adopting legacy metadata into the sidecar ---------------------------------------
# When a file enters the library its legacy copies are pulled into the XMP sidecar, so
# the sidecar is the one home and the fall-through to EXIF / IPTC is only for a file
# without one. legacy_values() is what the file's own blocks say, as XMP tokens:
#   - every IPTC-IIM dataset exiv2 maps to XMP (its standard conversion table), the
#     MWG digest deciding against the embedded packet, truncated text recovered;
#   - the EXIF text fields MWG gives an XMP home (Artist, Copyright; ImageDescription
#     through read_description), EXIF winning when non-blank as MWG says;
#   - the Windows XP fields (XPTitle, XPAuthor, XPKeywords; XPComment through
#     read_description) where nothing else holds the value.
# Technical EXIF (exposure, camera, capture date) is not legacy: EXIF is its own home.
# The embedded XMP packet itself is merged in whole (merge_packet). plan_adoption()
# decides what to write: the first time only what the sidecar lacks; later only what
# changed in the file since the last adoption, so an edit or a clear made in the app
# is never undone, while an edit made to the file by another program comes through.

## @brief EXIF text tags with an MWG XMP home (dc:creator, dc:rights); EXIF wins.
EXIF_MWG_TEXT = ("Exif.Image.Artist", "Exif.Image.Copyright")
## @brief Windows XP tags -> their XMP home, used where nothing else has the value.
XP_TO_XMP = {"Exif.Image.XPTitle": "Xmp.dc.title", "Exif.Image.XPAuthor": "Xmp.dc.creator"}
## @brief Namespaces never copied from the embedded packet into an existing sidecar
# (xmpMM identity: the sidecar's DocumentID is the file's id in the library).
_PACKET_SKIP_NS = ("http://ns.adobe.com/xap/1.0/mm/",)
_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
_LIST_TOKENS = ("Xmp.dc.creator", "Xmp.dc.subject")


def _plain(v):
    """! @brief A value pyexiv2 returns as one write_xmp takes: a lang-alt as its
    x-default text, a list as strings, anything else as text."""
    if isinstance(v, dict):
        return _langalt_text(v).strip()
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return "" if v is None else str(v).strip()


def _convert(fn, data):
    """! @brief exiv2's conversion of `data` to XMP, one key at a time (a key it refuses
    is skipped). exiv2 only names the XMP property: a repeatable dataset's whole list is
    carried over here, as exiv2 keeps just one item once a process has re-registered
    the namespace (the app's schema registers its namespaces)."""
    out = {}
    for k, v in (data or {}).items():
        try:
            if isinstance(v, (list, tuple)):
                if not v:
                    continue
                for tok in (fn({k: [v[0]]}) or {}):
                    out[tok] = [str(x) for x in v]
            else:
                out.update(fn({k: v}) or {})
        except Exception:
            continue
    return out


def _dedupe(items):
    """! @brief Strings de-duplicated case-insensitively, order kept."""
    seen, out = set(), []
    for s in items:
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out


def _tok(t):
    """! @brief An XMP token in this app's naming: exiv2's "Xmp.iptc." (Iptc4xmpCore) is
    the schema's "Xmp.iptcCore." (the same namespace URI)."""
    return "Xmp.iptcCore." + t[9:] if t.startswith("Xmp.iptc.") else t


def tokens(raw):
    """! @brief A raw XMP dict with its tokens in this app's naming (_tok)."""
    return {_tok(k): v for k, v in (raw or {}).items()}


def legacy_values(media_path):
    """! @brief What the media file's own legacy blocks say, as {XMP token: value} (see
    the section comment). The embedded packet's other properties are merge_packet's."""
    exif, iptc, emb = _read_file(media_path)
    emb = tokens(emb)
    out = {}
    app2 = {k: v for k, v in iptc.items() if k.startswith("Iptc.Application2.")}
    if app2:
        dig = iptc_fields.digest_state(media_path)
        in_step = dig["stored"] is not None and (dig["current"] is None or dig["match"])
        for tok, v in tokens(_convert(pyexiv2.convert_iptc_to_xmp, app2)).items():
            v, e = _plain(v), _plain(emb.get(tok)) if tok in emb else None
            if e and in_step:
                v = e
            elif isinstance(v, str) and isinstance(e, str):
                v = recover_truncated(v, e)
            if v:
                out[tok] = v
    text = {k: exif[k] for k in EXIF_MWG_TEXT if str(exif.get(k) or "").strip()}
    for tok, v in tokens(_convert(pyexiv2.convert_exif_to_xmp, text)).items():
        if _plain(v):
            out[tok] = _plain(v)
    for xp, tok in XP_TO_XMP.items():
        v = str(exif.get(xp) or "").strip()
        if v and tok not in out and not _plain(emb.get(tok)):
            out[tok] = split_xp(v) if tok in _LIST_TOKENS else v
    for t in _LIST_TOKENS:                             # one item comes back as a string
        if isinstance(out.get(t), str):
            out[t] = [out[t]]
    xpk = split_xp(exif.get(XP_KEYWORDS))
    if xpk:
        base = out.get(XMP_SUBJECT) or _as_list(_plain(emb.get(XMP_SUBJECT))) or []
        out[XMP_SUBJECT] = _dedupe(list(base) + xpk)
    d = read_description(media_path, sidecar=False)["text"]
    if d:
        out[XMP_DESC] = d
    else:
        out.pop(XMP_DESC, None)
    return out


def embedded_packet(media_path):
    """! @brief The XMP packet inside the media file as XML text ('' when none)."""
    if pyexiv2 is None or not media_path or not os.path.isfile(media_path) \
            or media_path.lower().endswith(".jxl"):
        return ""
    try:
        with xmp_import.open_image(media_path) as img:
            return (img.read_raw_xmp() or "") if hasattr(img, "read_raw_xmp") else ""
    except Exception as e:
        log.debug(f"embedded packet {media_path}: {e}")
        return ""


def _descriptions_of(root):
    """! @brief The top-level rdf:Description elements of an XMP tree."""
    rdf = root if root.tag == f"{{{_RDF}}}RDF" else root.find(f"{{{_RDF}}}RDF")
    return [] if rdf is None else rdf.findall(f"{{{_RDF}}}Description")


def _prop_ns(tag):
    """! @brief The namespace URI of a "{uri}local" name."""
    return tag[1:].split("}", 1)[0] if tag.startswith("{") else ""


def _write_atomic(path, text):
    """! @brief Replace `path` with `text` (UTF-8), atomically."""
    fd, tmp = tempfile.mkstemp(suffix=".xmp.tmp", dir=os.path.dirname(os.path.abspath(path)) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp and os.path.exists(tmp):
            os.remove(tmp)


def merge_packet(media_path, packet):
    """! @brief The embedded packet into the sidecar: it becomes the sidecar when there
    is none (verbatim), else the top-level properties the sidecar lacks are added
    (xmpMM identity excepted). @return "created", "merged", or "" (nothing done)."""
    if not packet or not packet.strip():
        return ""
    side = sidecar_path(media_path)
    if not os.path.exists(side):
        body = packet.strip()
        if not body.startswith("<?xpacket"):
            body = ('<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>' + body
                    + '<?xpacket end="w"?>')
        _write_atomic(side, body)
        return "created"
    try:
        for text in (packet, open(side, encoding="utf-8", errors="replace").read()):
            for _ev, (pfx, uri) in ET.iterparse(io.StringIO(text), events=("start-ns",)):
                if pfx:
                    with contextlib.suppress(ValueError):
                        ET.register_namespace(pfx, uri)
        src = ET.fromstring(re.sub(r"<\?xpacket[^>]*\?>", "", packet))
        dst_text = open(side, encoding="utf-8").read()
        dst = ET.fromstring(re.sub(r"<\?xpacket[^>]*\?>", "", dst_text))
    except (ET.ParseError, OSError, ValueError) as e:
        log.debug(f"packet merge {media_path}: {e}")
        return ""
    targets = _descriptions_of(dst)
    if not targets:
        return ""
    have = set()
    for d in targets:
        have |= {k for k in d.attrib if _prop_ns(k) != _RDF}
        have |= {c.tag for c in d}
    added = 0
    for d in _descriptions_of(src):
        for k, v in d.attrib.items():
            if _prop_ns(k) in (_RDF,) + _PACKET_SKIP_NS or k in have:
                continue
            targets[0].set(k, v)
            have.add(k)
            added += 1
        for c in d:
            if _prop_ns(c.tag) in _PACKET_SKIP_NS or c.tag in have:
                continue
            targets[0].append(copy.deepcopy(c))
            have.add(c.tag)
            added += 1
    if not added:
        return ""
    _write_atomic(side, '<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>'
                  + ET.tostring(dst, encoding="unicode") + '<?xpacket end="w"?>')
    return "merged"


def _same(a, b):
    """! @brief Two values equal as write_xmp would store them."""
    return _plain(a) == _plain(b)


def plan_adoption(before, now, old, new):
    """! @brief The sidecar patch adopting `new` (legacy_values).
    @param before  the sidecar's tokens before this adoption ({} when there was none).
    @param now     the sidecar's tokens now (after merge_packet).
    @param old     the legacy values adopted last time, or None (never adopted).
    @param new     the legacy values now.
    @return {token: value, or None to remove}."""
    before, now = tokens(before), tokens(now)
    patch = {}
    if old is None:
        for t, v in new.items():
            if t not in before and not _same(now.get(t), v):
                patch[t] = v
        return patch
    for t, v in new.items():
        if t in old and _same(old[t], v):
            continue                                   # unchanged in the file
        cur = now.get(t)
        if _same(cur, v):
            continue
        if isinstance(v, str) and cur is not None and recover_truncated(v, _plain(cur)) != v:
            continue                                   # a clipped copy of what the sidecar holds
        patch[t] = v
    for t, ov in old.items():
        if t not in new and t in now and _same(now[t], ov):
            patch[t] = None                            # removed from the file by another program
    return patch


## @brief Sidecar properties the reader folds into the description: kept equal to it.
SIDECAR_DESC_COPIES = ("Xmp.acdsee.Caption", "Xmp.crd.Description", "Xmp.crs.Description")
## @brief Flat keyword lists read with dc:subject: kept equal to it.
SIDECAR_KEYWORD_COPIES = ("Xmp.acdsee.Keywords", "Xmp.prism.Keyword")
## @brief Person-name lists: a name no longer among the keywords is dropped
# (names are never added: not every keyword is a person).
SIDECAR_PERSON_COPIES = ("Xmp.expressionmedia.People", "Xmp.iptcExt.PersonInImage")


def sync_sidecar_copies(media_path, keywords, description):
    """! @brief Keep the sidecar's other description / keyword properties in step with
    dc:description / dc:subject. Only properties the sidecar already holds change.
    (mwg-kw, Lightroom and digiKam paths are the tagging module's, not here.)
    @param keywords     the flat keyword list; None leaves the keyword / person copies.
    @param description  the description; None leaves the description copies.
    @return {"written": [...], "deleted": [...]}. Never raises."""
    out = {"written": [], "deleted": []}
    side = sidecar_path(media_path)
    if pyexiv2 is None or not os.path.isfile(side):
        return out
    try:
        with xmp_import.open_image(side) as img:
            x = img.read_xmp() or {}
    except Exception as e:
        log.debug(f"sidecar copies read {side}: {e}")
        return out
    patch = {}
    if description is not None:
        description = str(description).strip()
        for k in SIDECAR_DESC_COPIES:
            if k in x and _langalt_text(x[k]).strip() != description:
                patch[k] = description or None
    names = [str(t).strip() for t in keywords or [] if str(t).strip()]
    plain = {n.lower() for n in names}
    for k in SIDECAR_KEYWORD_COPIES if keywords is not None else ():
        if k in x and _as_list(x[k]) != names:
            patch[k] = names or None
    for k in SIDECAR_PERSON_COPIES if keywords is not None else ():
        if k in x:
            have = _as_list(x[k])
            keep = [p for p in have if p.strip().lower() in plain]
            if keep != have:
                patch[k] = keep or None
    if not patch:
        return out
    res = xmp_export.write_xmp(media_path, patch)
    if res.get("success"):
        out["written"] = list(res.get("written") or [])
        out["deleted"] = list(res.get("deleted") or [])
    else:
        log.warning(f"sidecar copies of {media_path} not synced: {res.get('skipped')}")
    return out


def _clip_bytes(text, limit):
    """! @brief `text` cut to at most `limit` UTF-8 bytes, on a character boundary."""
    b = text.encode("utf-8")
    if len(b) <= limit:
        return text
    return b[:limit].decode("utf-8", "ignore")


def sync_embedded(filepath, keywords, description):
    """! @brief Bring the copies inside the media file in step (see the file comment:
    the description goes into every EXIF / IPTC / XMP block the file has, keywords
    only into the copies it already holds).
    @param keywords     the keyword list (what dc:subject holds); None leaves the
                        keyword copies alone.
    @param description  the description text ('' clears); None leaves it alone.
    @return {"written": [exiv2 keys changed], "deleted": [...], "skipped": reason or ""}.
            Never raises.
    """
    out = {"written": [], "deleted": [], "skipped": ""}
    if pyexiv2 is None:
        out["skipped"] = "pyexiv2 unavailable"
        return out
    if not filepath or not os.path.isfile(filepath):
        out["skipped"] = "no file"
        return out
    if os.path.splitext(filepath)[1].lower() not in WRITABLE:
        out["skipped"] = "format not writable by exiv2"
        return out
    do_kw, do_desc = keywords is not None, description is not None
    keywords = [str(k).strip() for k in (keywords or []) if str(k).strip()]
    description = str(description or "").strip()

    exif, iptc, xmp = _read_file(filepath)
    if not (exif or iptc or xmp):
        out["skipped"] = "no embedded metadata"
        return out

    exif_p, iptc_p, xmp_p = {}, {}, {}

    def put(patch, have, key, want, cur, create=False):
        """! Queue `want` for `key` when the value differs: into a key the file holds,
        or (create) a new one in a block the file already has."""
        if not (do_kw if key in (XP_KEYWORDS, IPTC_KEYWORDS, XMP_SUBJECT) else do_desc):
            return
        if want in (None, "", []):
            if key in have:
                patch[key] = None
                out["deleted"].append(key)
        elif (key in have or (create and have)) and want != cur:
            patch[key] = want
            out["written"].append(key)

    # MWG: the description goes into every block the file has; XPComment only where it is
    put(exif_p, exif, EXIF_DESC, description, str(exif.get(EXIF_DESC) or "").strip(), create=True)
    put(exif_p, exif, XP_COMMENT, description, str(exif.get(XP_COMMENT) or "").strip())
    put(exif_p, exif, XP_KEYWORDS, "; ".join(keywords), "; ".join(split_xp(exif.get(XP_KEYWORDS))))

    caption = _clip_bytes(description, IPTC_CAPTION_MAX)
    put(iptc_p, iptc, IPTC_CAPTION, caption, str(iptc.get(IPTC_CAPTION) or "").strip(), create=True)
    iptc_kws = [_clip_bytes(k, IPTC_KEYWORD_MAX) for k in keywords]
    put(iptc_p, iptc, IPTC_KEYWORDS, iptc_kws, _as_list(iptc.get(IPTC_KEYWORDS)))
    if any(v is not None for v in iptc_p.values()) and iptc.get(IPTC_CHARSET) != UTF8_ESC:
        texts = [v for v in iptc_p.values() if v is not None]
        flat = [t for v in texts for t in (v if isinstance(v, list) else [v])]
        if any(not t.isascii() for t in flat):
            iptc_p[IPTC_CHARSET] = UTF8_ESC  # tell IIM readers the text is UTF-8

    put(xmp_p, xmp, XMP_DESC, {'lang="x-default"': description} if description else "",
        {'lang="x-default"': _langalt_text(xmp.get(XMP_DESC)).strip()}, create=True)
    put(xmp_p, xmp, XMP_SUBJECT, keywords, _as_list(xmp.get(XMP_SUBJECT)))

    if not (exif_p or iptc_p or xmp_p):
        return out
    try:
        with pyexiv2.Image(filepath) as img:
            if exif_p:
                img.modify_exif(exif_p)
            if iptc_p:
                img.modify_iptc(iptc_p)
            if xmp_p:
                img.modify_xmp(xmp_p)
    except Exception as e:
        log.warning(f"MWG sync of {filepath} failed: {e}")
        out.update(written=[], deleted=[], skipped=f"write failed: {e}")
        return out
    if iptc_p:
        # exiv2 keeps the old Photoshop digest: MWG readers would take IPTC for a legacy edit
        try:
            if iptc_fields.refresh_digest(filepath):
                out["written"].append(IPTC_DIGEST)
        except Exception as e:
            log.warning(f"IPTC digest of {filepath} not refreshed: {e}")
    return out