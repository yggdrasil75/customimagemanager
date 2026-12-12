"""! @file
@brief Kodi / Plex .nfo (XML) reading and writing. Pure: takes the file's text (or
the fields), returns plain values (or the text); no app imports, no I/O. Which .nfo
belongs to which item is the layout's business (movies / tv), not this file's.

build_nfo writes the metadata-source field names (modules/metasrc: the movie and tv
kinds) as Kodi XML: title, originaltitle, year, plot, tagline, genres, runtime,
rating, mpaa, premiered, studios, directors, writers, countries, actors, ids,
poster / fanart / thumb, status, lockdata (Kodi's "don't refresh this item": the
identify pipelines leave a locked item alone); an episode's fields come under their episode keys
(episode_title, episode_plot, aired, season, episode, guests).
"""
import re
import xml.etree.ElementTree as ET

## @brief The .nfo root elements read by default (first found wins).
DEFAULT_ROOTS = ("movie", "tvshow", "episodedetails")
## @brief <id> / <imdbid> / <tmdbid> / <tvdbid> elements -> the ids key they fill.
_ID_TAGS = (("imdbid", "imdb"), ("imdb_id", "imdb"), ("tmdbid", "tmdb"), ("tvdbid", "tvdb"))
_IMDB = re.compile(r"\btt\d{6,9}\b")
## @brief The list keys parse_nfo returns, with the element each is read from.
_LISTS = (("studios", "studio"), ("directors", "director"), ("writers", "credits"),
          ("countries", "country"))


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
                    return _url_id(_scan_nfo(m.group(0), r), body)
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
    out["rating"] = _rating(el)
    out.update(_more(el))
    return _url_id(out, body)


def _url_id(out, text):
    """! @brief An IMDb id from the text around the XML (the URL scrapers append) when the
    elements gave none."""
    if not out.get("ids", {}).get("imdb"):
        m = _IMDB.search(text or "")
        if m:
            out.setdefault("ids", {})["imdb"] = m.group(0)
    return out


def _float(v):
    """! @brief A number from text, None when it is not one."""
    try:
        return float(v) if str(v or "").strip() else None
    except ValueError:
        return None


def _rating(el):
    """! @brief <rating>7.5</rating>, else the default (or first) <ratings><rating><value>."""
    r = _float(_text(el, "rating"))
    if r is not None:
        return r
    rated = el.findall("ratings/rating")
    best = next((x for x in rated if (x.get("default") or "").lower() == "true"), rated[0] if rated else None)
    return _float(_text(best, "value")) if best is not None else None


def _texts(el, tag):
    """! @brief The non-empty texts of every child `tag`, repeats dropped."""
    out = []
    for c in el.findall(tag):
        t = (c.text or "").strip()
        if t and t not in out:
            out.append(t)
    return out


def _more(el):
    """! @brief The fields parse_nfo reads beyond the basic ones (cast, crew, ids...)."""
    out = {"originaltitle": _text(el, "originaltitle"), "tagline": _text(el, "tagline"),
           "mpaa": _text(el, "mpaa"), "premiered": _text(el, "premiered"),
           "status": _text(el, "status"), "runtime": None, "thumb": "",
           "lockdata": _text(el, "lockdata").lower() in ("true", "1", "yes")}
    rt = _text(el, "runtime")
    m = re.match(r"^\s*(\d+)", rt)
    out["runtime"] = int(m.group(1)) if m else None
    for key, tag in _LISTS:
        out[key] = _texts(el, tag)
    if not out["writers"]:
        out["writers"] = _texts(el, "writer")
    for t in el.findall("thumb"):
        if (t.text or "").strip() and (t.get("aspect") or "poster") in ("poster", ""):
            out["thumb"] = t.text.strip()
            break
    actors = []
    for i, a in enumerate(el.findall("actor")):
        name = _text(a, "name")
        if not name:
            continue
        order = _text(a, "order")
        actors.append({"name": name, "role": _text(a, "role"),
                       "order": int(order) if order.isdigit() else i, "thumb": _text(a, "thumb")})
    out["actors"] = actors
    ids = {}
    for u in el.findall("uniqueid"):
        v = (u.text or "").strip()
        if v:
            ids[(u.get("type") or "unknown").strip().lower()] = v
    for tag, key in _ID_TAGS:
        v = _text(el, tag)
        if v:
            ids.setdefault(key, v)
    plain = _text(el, "id")
    if plain:
        ids.setdefault("imdb" if _IMDB.fullmatch(plain) else ("tmdb" if el.tag == "movie" else "tvdb"), plain)
    out["ids"] = ids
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
    imdb = _IMDB.search(text)
    out.update({"originaltitle": tag("originaltitle"), "tagline": tag("tagline"), "mpaa": tag("mpaa"),
                "premiered": tag("premiered"), "status": tag("status"), "runtime": None, "thumb": "",
                "lockdata": tag("lockdata").lower() in ("true", "1", "yes"),
                "studios": [], "directors": [], "writers": [], "countries": [], "actors": [],
                "ids": {"imdb": imdb.group(0)} if imdb else {}})
    return out


# -- writing -----------------------------------------------------------------
def _year_of(fields):
    """! @brief The year field as an int, else the year of the premiere / air date."""
    y = str(fields.get("year") or "").strip()[:4]
    if y.isdigit():
        return int(y)
    d = str(fields.get("premiered") or fields.get("aired") or "")
    return int(d[:4]) if re.match(r"^\d{4}", d) else None


def _list(v):
    """! @brief A field as a list of non-empty strings (a text is split on commas)."""
    if v in (None, ""):
        return []
    if isinstance(v, str):
        v = v.split(",")
    return [str(x).strip() for x in v if str(x or "").strip()]


def _sub(parent, tag, value, **attrs):
    """! @brief Append <tag>value</tag> unless the value is empty; the element or None."""
    if value in (None, "", [], {}):
        return None
    c = ET.SubElement(parent, tag, {k: str(v) for k, v in attrs.items()})
    c.text = str(value)
    return c


def _actors(parent, people):
    """! @brief <actor><name/><role/><order/><thumb/></actor> for each person."""
    for i, a in enumerate(people or []):
        if isinstance(a, str):
            a = {"name": a}
        if not isinstance(a, dict) or not str(a.get("name") or "").strip():
            continue
        el = ET.SubElement(parent, "actor")
        _sub(el, "name", str(a["name"]).strip())
        _sub(el, "role", a.get("role"))
        _sub(el, "order", a.get("order") if a.get("order") is not None else i)
        _sub(el, "thumb", a.get("thumb"))


def build_nfo(root, fields):
    """! @brief A Kodi / Plex .nfo for a movie, a show or an episode.
    @param root    "movie", "tvshow" or "episodedetails".
    @param fields  metadata-source fields (see the file comment); empty ones are left out.
    @return the XML text (UTF-8 declaration, indented)."""
    if root not in DEFAULT_ROOTS:
        raise ValueError(f"build_nfo: bad root {root!r}")
    f = dict(fields or {})
    if root == "episodedetails":
        f["title"] = f.get("episode_title") or f.get("title")
        f["plot"] = f.get("episode_plot") or f.get("plot")
        f["actors"] = f.get("guests") or []
        f["premiered"] = ""
    el = ET.Element(root)
    _sub(el, "title", f.get("title"))
    _sub(el, "originaltitle", f.get("originaltitle"))
    _sub(el, "sorttitle", f.get("sorttitle"))
    if root == "episodedetails":
        _sub(el, "season", f.get("season"))
        _sub(el, "episode", f.get("episode"))
        _sub(el, "aired", f.get("aired"))
    rating = _float(f.get("rating"))
    if rating is not None:
        r = ET.SubElement(ET.SubElement(el, "ratings"), "rating", {"name": "default", "default": "true",
                                                                   "max": "10"})
        _sub(r, "value", rating)
        _sub(r, "votes", f.get("votes"))
        _sub(el, "rating", rating)
    _sub(el, "year", _year_of(f) if root != "episodedetails" else None)
    _sub(el, "plot", f.get("plot"))
    _sub(el, "outline", f.get("outline"))
    _sub(el, "tagline", f.get("tagline"))
    _sub(el, "runtime", f.get("runtime"))
    for kind in ("poster", "fanart"):
        if f.get(kind) and root != "episodedetails":
            _sub(el, "thumb", f[kind], aspect=kind)
    _sub(el, "thumb", f.get("thumb"))
    _sub(el, "mpaa", f.get("mpaa"))
    ids = {str(k).lower(): str(v) for k, v in (f.get("ids") or {}).items() if v not in (None, "")}
    default = next((k for k in (("tmdb", "imdb") if root == "movie" else ("tvdb", "tmdb", "imdb")) if k in ids), None)
    for k, v in ids.items():
        _sub(el, "uniqueid", v, type=k, **({"default": "true"} if k == default else {}))
    if ids.get("imdb") and root == "movie":
        _sub(el, "imdbid", ids["imdb"])
    for g in _list(f.get("genres") or f.get("genre")):
        _sub(el, "genre", g)
    for c in _list(f.get("countries")):
        _sub(el, "country", c)
    for w in _list(f.get("writers")):
        _sub(el, "credits", w)
    for d in _list(f.get("directors")):
        _sub(el, "director", d)
    if root != "episodedetails":
        _sub(el, "premiered", f.get("premiered"))
    _sub(el, "status", f.get("status") if root == "tvshow" else None)
    for st in _list(f.get("studios")):
        _sub(el, "studio", st)
    _actors(el, f.get("actors"))
    if f.get("lockdata"):
        _sub(el, "lockdata", "true")
    ET.indent(el, space="  ")
    return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + \
        ET.tostring(el, encoding="unicode") + "\n"
