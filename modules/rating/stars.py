"""! @file
@brief A file's own star rating: read from and written to its metadata.

The file is the source of truth for a user rating. Reading takes, in order:
EXIF RatingPercent (0..100), EXIF Rating (0..10 half stars, this app's convention),
then the folded XMP rating sources (acdsee:Rating > dex:Rating). 0 is "unrated"
(the XMP convention), so a file reads as None, never 0. Writing sets EXIF Rating
and RatingPercent together (Windows keeps the pair) or deletes both.
Plain functions; no host, no DB.
"""

from modules.metadata import exif_import, xmp_import

## @property NAMES
# The EXIF tags that hold a star rating.
NAMES = ("Rating", "RatingPercent")


def from_halfstar(v):
    """! @brief EXIF Rating 0..10 half stars -> 0..5 stars (out of range: None, a 'likes' count)."""
    try:
        iv = int(v)
    except (ValueError, TypeError):
        return None
    return round(iv / 2) if 0 <= iv <= 10 else None


def from_percent(v):
    """! @brief EXIF RatingPercent 0..100 -> 0..5 stars."""
    try:
        iv = int(v)
    except (ValueError, TypeError):
        return None
    return max(0, min(5, round(iv / 20)))


def clamp(v):
    """! @brief A requested rating as 1..5 stars; None (and 0) clear it.
    @throws ValueError  not a number."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    stars = int(max(0, min(5, round(float(v)))))
    return stars or None


def _exif_stars(filepath, log=None):
    """! @brief EXIF RatingPercent (else Rating) as 0..5 stars, or None."""
    try:
        raw = {}
        for grp in exif_import.read_exif(filepath).get("groups", []):
            for f in grp.get("fields", []):
                if f.get("present") and f.get("name") in NAMES:
                    raw[f["name"]] = f.get("raw")
        for name, conv in (("RatingPercent", from_percent), ("Rating", from_halfstar)):
            if raw.get(name) is not None:
                stars = conv(raw[name])
                if stars is not None:
                    return int(stars)
    except Exception as e:
        if log:
            log.warning(f"rating: EXIF read {filepath}: {e}")
    return None


def _xmp_stars(filepath, log=None):
    """! @brief The folded XMP rating (acdsee:Rating > dex:Rating) as 0..5 stars, or None."""
    try:
        r = xmp_import.folded_values(filepath).get("rating")
        return None if r is None else int(max(0, min(5, round(float(r)))))
    except Exception as e:
        if log:
            log.warning(f"rating: XMP read {filepath}: {e}")
    return None


def read(filepath, log=None):
    """! @brief The user rating a file carries: 1..5 stars, or None (unrated / 0)."""
    stars = _exif_stars(filepath, log)
    if stars is None:
        stars = _xmp_stars(filepath, log)
    return stars or None


def exif_patch(stars):
    """! @brief The EXIF patch that writes `stars` (None deletes the rating)."""
    if stars is None:
        return {"Rating": None, "RatingPercent": None}
    return {"Rating": int(stars) * 2, "RatingPercent": int(stars) * 20}


def touches(fields):
    """! @brief Whether a metadata change (update_file's `fields`: "exif:Rating",
    "xmp:Xmp.xmp.Rating", ...) may have changed the rating. No list: assume it did."""
    if not fields:
        return True
    return any("rating" in str(f).lower() for f in fields)
