"""! @file
@brief A file's own star rating: read from and written to its metadata.

The file is the source of truth for a user rating. Reading takes, in order:
EXIF RatingPercent (0..100), EXIF Rating (0..10 half stars, this app's convention),
then the folded XMP rating sources (acdsee:Rating > dex:Rating). 0 is "unrated"
(the XMP convention), so a file reads as None, never 0. Writing sets EXIF Rating
and RatingPercent together (Windows keeps the pair) or deletes both.
Plain functions over the metadata service's read / write keys (the service reads and
writes the file); no host, no DB.
"""

# The folded XMP rating sources, first wins.
XMP_KEYS = ("xmp:acdsee:Rating", "xmp:dex:Rating")
# What metadata.read is asked for a file's rating.
KEYS = ("exif:RatingPercent", "exif:Rating") + XMP_KEYS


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


def from_values(vals):
    """! @brief The user rating in a metadata.read answer for KEYS: 1..5 stars, or None
    (unrated / 0). EXIF RatingPercent, else EXIF Rating, else the folded XMP rating."""
    vals = vals or {}
    for key, conv in (("exif:RatingPercent", from_percent), ("exif:Rating", from_halfstar)):
        if vals.get(key) is not None:
            stars = conv(vals[key])
            if stars is not None:
                return int(stars) or None
    for key in XMP_KEYS:
        try:
            r = float(vals.get(key))
        except (TypeError, ValueError):
            continue
        return int(max(0, min(5, round(r)))) or None
    return None


def patch(stars):
    """! @brief The metadata.write values that write `stars` (None deletes the rating)."""
    if stars is None:
        return {"exif:Rating": None, "exif:RatingPercent": None}
    return {"exif:Rating": int(stars) * 2, "exif:RatingPercent": int(stars) * 20}


def touches(fields):
    """! @brief Whether a metadata change (update_file's `fields`: "exif:Rating",
    "xmp:Xmp.xmp.Rating", ...) may have changed the rating. No list: assume it did."""
    if not fields:
        return True
    return any("rating" in str(f).lower() for f in fields)
