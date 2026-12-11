"""! @file
@brief Kodi / Plex .nfo (XML) reading. Pure: takes the file's text, returns plain
values; no app imports, no I/O. Which .nfo belongs to which item is the layout's
business (movies / tv), not this file's.
"""
import re
import xml.etree.ElementTree as ET

## @brief The .nfo root elements read by default (first found wins).
DEFAULT_ROOTS = ("movie", "tvshow", "episodedetails")


def _text(el, tag):
    """! @brief The stripped text of a child element, or ""."""
    c = el.find(tag) if el is not None else None
    return (c.text or "").strip() if c is not None else ""


def parse_nfo(text, roots=DEFAULT_ROOTS):
    """! @brief Read a Kodi / Plex .nfo: the first of `roots` found in it.
    Tolerates a missing XML declaration, several root elements (a multi-episode
    file's nfo) and trailing junk (an URL after the XML, as scrapers write);
    falls back to a tag scan when the XML does not parse at all.
    @param text   the .nfo file's text.
    @param roots  the root element names to look for, in order of preference.
    @return {"root", "title", "year", "plot", "genres", "season", "episode",
             "aired", "sorttitle", "rating"} ("" / None / [] when absent), or
             {} for text without any of the roots."""
    text = (text or "").strip()
    if not text:
        return {}
    body = re.sub(r"^\s*<\?xml[^>]*\?>", "", text, count=1)
    el = None
    try:
        doc = ET.fromstring("<cim_nfo>" + body + "</cim_nfo>")
        for r in roots:
            el = doc.find(r)
            if el is not None:
                break
    except ET.ParseError:
        el = None
    if el is None:
        # junk after the document, or not XML at all: cut at the closing root tag
        for r in roots:
            m = re.search(rf"<{r}\b.*?</{r}>", body, re.S | re.I)
            if m:
                try:
                    el = ET.fromstring(m.group(0))
                except ET.ParseError:
                    el = None
                if el is None:
                    return _scan_nfo(m.group(0), r)
                break
    if el is None:
        return {}
    genres = [(g.text or "").strip() for g in el.findall("genre")]
    genres = [g for g in genres if g]
    out = {"root": el.tag, "title": _text(el, "title"), "sorttitle": _text(el, "sorttitle"),
           "plot": _text(el, "plot") or _text(el, "outline"), "genres": genres,
           "aired": _text(el, "aired") or _text(el, "premiered"),
           "year": None, "season": None, "episode": None, "rating": None}
    for k in ("year", "season", "episode"):
        v = _text(el, k)
        if v.isdigit():
            out[k] = int(v)
    if out["year"] is None and re.match(r"^\d{4}-", out["aired"]):
        out["year"] = int(out["aired"][:4])
    r = _text(el, "rating")
    try:
        out["rating"] = float(r) if r else None
    except ValueError:
        out["rating"] = None
    return out


def _scan_nfo(text, root):
    """! @brief The parse_nfo fields by a plain tag scan (malformed XML)."""
    def tag(t):
        m = re.search(rf"<{t}>(.*?)</{t}>", text, re.S | re.I)
        return m.group(1).strip() if m else ""
    out = {"root": root, "title": tag("title"), "sorttitle": tag("sorttitle"),
           "plot": tag("plot") or tag("outline"),
           "genres": [g.strip() for g in re.findall(r"<genre>(.*?)</genre>", text, re.S | re.I) if g.strip()],
           "aired": tag("aired") or tag("premiered"), "year": None, "season": None,
           "episode": None, "rating": None}
    for k in ("year", "season", "episode"):
        v = tag(k)
        if v.isdigit():
            out[k] = int(v)
    return out
