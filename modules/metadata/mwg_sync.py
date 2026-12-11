"""! @file
@brief MWG description / keyword reconciliation with exiv2.

The app's own home for a file's description and keywords is XMP: dc:description
and dc:subject in the sidecar (core write_metadata). The Metadata Working Group
guidance also names the legacy copies a file may carry inside itself:

    Description   EXIF ImageDescription, IPTC Caption-Abstract, XMP dc:description
    Keywords      IPTC Keywords, XMP dc:subject

plus the Windows XP tags Explorer writes (XPComment, XPKeywords). A writer has to
keep every copy that exists in agreement, or other programs show stale text.

embedded_values() reads the copies the media file carries (never its sidecar);
sync_embedded() rewrites the ones that already exist so they match. Nothing is
added to a file that did not hold the field before. Files exiv2 can't write
(JXL, video containers, read-only files) are left alone and reported as skipped.
sync_sidecar_copies() does the same for the other homes inside the sidecar that the
reader folds into the two fields (ACDSee, Camera Raw, Expression Media, PRISM,
IPTC Extension persons), so none of them brings a cleared value back.
sidecar_values() reads the two fields back from a sidecar for kinds whose own
container has no home for them (plain-text books without embedded metadata).
"""
import logging
import os

try:
    import pyexiv2
except Exception:  # pragma: no cover
    pyexiv2 = None

from . import xmp_import, xmp_export

log = logging.getLogger("mwg_sync")

EXIF_DESC = "Exif.Image.ImageDescription"
XP_COMMENT = "Exif.Image.XPComment"
XP_KEYWORDS = "Exif.Image.XPKeywords"
IPTC_CAPTION = "Iptc.Application2.Caption"
IPTC_KEYWORDS = "Iptc.Application2.Keywords"
IPTC_CHARSET = "Iptc.Envelope.CharacterSet"
XMP_DESC = "Xmp.dc.description"
XMP_SUBJECT = "Xmp.dc.subject"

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
    return exif, iptc, xmp


def embedded_values(filepath):
    """! @brief The legacy description / keyword copies inside the media file.
    @return {"description": first non-empty of EXIF ImageDescription, IPTC
            Caption-Abstract, XPComment ('' when none), "keywords": IPTC Keywords
            then XPKeywords (deduplicated, case-insensitive), "sources": {key: value}}.
    """
    exif, iptc, _xmp = _read_file(filepath)
    sources = {}
    for k in (EXIF_DESC, XP_COMMENT, XP_KEYWORDS):
        if exif.get(k) not in (None, ""):
            sources[k] = str(exif[k])
    for k in (IPTC_CAPTION, IPTC_KEYWORDS):
        if iptc.get(k) not in (None, "", []):
            sources[k] = iptc[k]
    desc = ""
    for k in (EXIF_DESC, IPTC_CAPTION, XP_COMMENT):
        v = str(sources.get(k) or "").strip()
        if v:
            desc = v
            break
    kws, seen = [], set()
    for kw in _as_list(sources.get(IPTC_KEYWORDS)) + split_xp(sources.get(XP_KEYWORDS)):
        kw = kw.strip()
        if kw and kw.lower() not in seen:
            seen.add(kw.lower())
            kws.append(kw)
    return {"description": desc, "keywords": kws, "sources": sources}


def sidecar_path(media_path):
    """! @brief The app's sidecar for a media file: <stem>.xmp beside it."""
    return os.path.splitext(media_path)[0] + ".xmp"


def sidecar_values(media_path):
    """! @brief Description and keywords from a media file's XMP sidecar, for kinds
    whose own container has no home for them (plain-text books, a song's free keywords).
    @return {"keywords": [..] or None, "description": str or None}; None = the
            sidecar doesn't hold that property (unknown, not empty).
    """
    out = {"keywords": None, "description": None}
    side = sidecar_path(media_path)
    if pyexiv2 is None or not os.path.isfile(side):
        return out
    try:
        with xmp_import.open_image(side) as img:
            x = img.read_xmp() or {}
    except Exception as e:
        log.debug(f"sidecar read {side}: {e}")
        return out
    # a reconciled sidecar (xmp:MetadataDate, stamped by core write_metadata) is
    # complete: a property it lacks is empty, not unknown
    own = "Xmp.xmp.MetadataDate" in x
    if XMP_SUBJECT in x or own:
        out["keywords"] = [k.strip() for k in _as_list(x.get(XMP_SUBJECT)) if k.strip()]
    if XMP_DESC in x or own:
        out["description"] = _langalt_text(x.get(XMP_DESC)).strip()
    return out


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
    (mwg-kw, Lightroom and digiKam paths are written by keywords.py, not here.)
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
    """! @brief Make the description / keyword copies the file already holds match.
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

    def put(patch, have, key, want, cur):
        """! Queue `want` for `key` when the file holds the key and the value differs."""
        if key not in have or not (do_kw if key in (XP_KEYWORDS, IPTC_KEYWORDS, XMP_SUBJECT) else do_desc):
            return
        if want in (None, "", []):
            patch[key] = None
            out["deleted"].append(key)
        elif want != cur:
            patch[key] = want
            out["written"].append(key)

    put(exif_p, exif, EXIF_DESC, description, str(exif.get(EXIF_DESC) or "").strip())
    put(exif_p, exif, XP_COMMENT, description, str(exif.get(XP_COMMENT) or "").strip())
    put(exif_p, exif, XP_KEYWORDS, "; ".join(keywords), "; ".join(split_xp(exif.get(XP_KEYWORDS))))

    caption = _clip_bytes(description, IPTC_CAPTION_MAX)
    put(iptc_p, iptc, IPTC_CAPTION, caption, str(iptc.get(IPTC_CAPTION) or "").strip())
    iptc_kws = [_clip_bytes(k, IPTC_KEYWORD_MAX) for k in keywords]
    put(iptc_p, iptc, IPTC_KEYWORDS, iptc_kws, _as_list(iptc.get(IPTC_KEYWORDS)))
    if any(v is not None for v in iptc_p.values()) and iptc.get(IPTC_CHARSET) != UTF8_ESC:
        texts = [v for v in iptc_p.values() if v is not None]
        flat = [t for v in texts for t in (v if isinstance(v, list) else [v])]
        if any(not t.isascii() for t in flat):
            iptc_p[IPTC_CHARSET] = UTF8_ESC  # tell IIM readers the text is UTF-8

    put(xmp_p, xmp, XMP_DESC, {'lang="x-default"': description} if description else "",
        {'lang="x-default"': _langalt_text(xmp.get(XMP_DESC)).strip()})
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