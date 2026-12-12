"""! @file
@brief Pure helpers of the movie identify pipeline: release-name cleanup, the evidence
a file gives about which movie it is, how well a metadata-source candidate fits that
evidence, and the Plex names a confident match is filed under. No app imports, no I/O.

Scoring (0..1): a candidate sharing an id (IMDb tt..., TMDb, Wikidata Q...) with the
file's .nfo or name is the movie (1.0). Otherwise the best title similarity over every
hint the file gives (its .nfo, its folder, its own name) against the candidate's title
and original title, moved by the year: the same year +0.1, one year off unchanged,
further off -0.25. A title that only shares some words ("Twilight of the Dark Matter"
against "Dark Matter") scores low, so a wrong name is corrected only from stronger
evidence (an id, the folder, the year) and never renamed on a weak match.
"""
import difflib
import re
import unicodedata

## @brief Words that end the title part of a release name (quality, source, codec...).
JUNK = {
    "480p", "576p", "720p", "1080p", "1080i", "2160p", "4320p", "4k", "8k", "uhd", "hd", "fhd", "sd",
    "bluray", "blu-ray", "bdrip", "brrip", "bdremux", "remux", "web", "web-dl", "webdl", "webrip",
    "hdtv", "hdrip", "dvdrip", "dvdscr", "dvd", "dvd5", "dvd9", "hddvd", "camrip", "cam", "ts",
    "telesync", "screener", "x264", "x265", "h264", "h265", "h.264", "h.265", "hevc", "avc", "xvid",
    "divx", "vp9", "av1", "aac", "aac2", "ac3", "eac3", "dts", "dts-hd", "truehd", "atmos", "dd5",
    "ddp5", "flac", "mp3", "10bit", "8bit", "hdr", "hdr10", "hdr10+", "dv", "dovi", "sdr", "imax",
    "extended", "unrated", "uncut", "remastered", "proper", "repack", "internal", "limited",
    "criterion", "multi", "dual", "dubbed", "subbed", "nf", "amzn", "dsnp", "hmax", "atvp",
}
_JUNK_RX = re.compile(r"^(?:dd\+?\d\.\d|ddp?\d\.\d|\d\.\d|[257]\.1|\d{3,4}x\d{3,4})$", re.I)
_IMDB = re.compile(r"\b(tt\d{7,9})\b", re.I)
_TMDB = re.compile(r"[\[{(]\s*tmdb(?:id)?[-_= ]\s*(\d+)\s*[\]})]", re.I)
_TAGS = re.compile(r"[\[{][^\]}]*[\]}]")
_YEAR = re.compile(r"(?<![\d])((?:18|19|20)\d{2})(?![\d])")
_PAREN_YEAR = re.compile(r"\(\s*((?:18|19|20)\d{2})\s*\)")
_ARTICLE = re.compile(r"^(the|a|an)\s+")
## @brief Characters a file name may not hold (Windows, the strictest) -> what replaces them.
_UNSAFE = {":": " -", "/": "-", "\\": "-", "*": "", "?": "", '"': "'", "<": "", ">": "", "|": "-"}


def ids_in(text):
    """! @brief {"imdb": "tt...", "tmdb": "..."} found in a name ("[imdb-tt0113277]", "{tmdb-949}")."""
    out = {}
    m = _IMDB.search(text or "")
    if m:
        out["imdb"] = m.group(1).lower()
    m = _TMDB.search(text or "")
    if m:
        out["tmdb"] = m.group(1)
    return out


def clean_release_name(name):
    """! @brief A folder or file stem as a scene / Plex release name -> what it names.
    "Heat.1995.1080p.BluRay.x264-GRP" -> {"title": "Heat", "year": 1995, "ids": {}};
    "2001 A Space Odyssey (1968) [imdb-tt0062622]" keeps the leading number.
    @return {"title", "year" (int or None), "ids"}."""
    raw = str(name or "")
    ids = ids_in(raw)
    text = _TAGS.sub(" ", raw)
    m = _PAREN_YEAR.search(text)
    if m:                                     # "Title (Year) rest": the Plex form wins
        title, year = text[:m.start()], int(m.group(1))
    else:
        if " " not in text.strip() or text.count(".") + text.count("_") >= 2:
            text = _undot(text.replace("_", " "))
        words = text.split()
        year, cut = None, len(words)
        for i, w in enumerate(words):
            core = w.strip("()[],").lower()
            if i > 0 and _YEAR.fullmatch(core):
                year, cut = int(core), i       # the last year-like word after the first
            elif i > 0 and year is None and _is_junk(core):
                cut = i
                break
        for j, w in enumerate(words[:cut]):
            if j > 0 and _is_junk(w.strip("()[],").lower()):
                cut = j                        # junk before the year ("Title 1080p 1999")
                break
        title = " ".join(words[:cut])
    title = re.sub(r"\s+", " ", title).strip(" -_.,")
    return {"title": title, "year": year, "ids": ids}


def _is_junk(word):
    """! @brief Is a lower-cased word of a release name quality / source / codec junk
    ("x264", "x264-grp", "dd5.1")?"""
    return word in JUNK or word.split("-")[0] in JUNK or bool(_JUNK_RX.match(word))


def _undot(text):
    """! @brief Dots of a scene name as spaces, except inside an acronym ("S.H.I.E.L.D")."""
    out = []
    for i, c in enumerate(text):
        if c == ".":
            prev2 = text[max(0, i - 2):i]
            nxt2 = text[i + 1:i + 3]
            single = (len(prev2) < 2 or not prev2[0].isalnum()) and prev2[-1:].isalpha() and \
                (len(nxt2) < 2 or not nxt2[1].isalnum()) and nxt2[:1].isalpha()
            out.append("." if single else " ")
        else:
            out.append(c)
    return "".join(out)


def normalise(title):
    """! @brief A title for comparing: no accents, case, punctuation or leading article;
    "&" reads as "and"."""
    t = unicodedata.normalize("NFKD", str(title or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).casefold().replace("&", " and ")
    t = re.sub(r"[^\w\s]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return _ARTICLE.sub("", t)


def title_score(a, b):
    """! @brief How alike two titles are, 0..1 (1.0 when they normalise the same)."""
    na, nb = normalise(a), normalise(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def _year(v):
    """! @brief A year as an int ("1995-12-15" -> 1995), None when there is none."""
    s = str(v or "").strip()[:4]
    return int(s) if s.isdigit() else None


def _same_id(ids, cand_ids):
    """! @brief Do the file's ids and a candidate's share one (case-insensitive)?"""
    for k, v in (ids or {}).items():
        c = (cand_ids or {}).get(k)
        if v and c and str(v).strip().lower() == str(c).strip().lower():
            return True
    return False


def score(hints, ids, fields):
    """! @brief How well a candidate fits the file's evidence.
    @param hints   [{"title", "year"}, ...] from the .nfo, folder and file name.
    @param ids     {"imdb", "tmdb", ...} the file carries.
    @param fields  the candidate's metasrc movie fields (title, originaltitle, year, ids).
    @return 0..1 (1.0 for an id match)."""
    if _same_id(ids, fields.get("ids")):
        return 1.0
    names = [x for x in (fields.get("title"), fields.get("originaltitle")) if x]
    cy = _year(fields.get("year") or fields.get("premiered"))
    best = 0.0
    for h in hints or ():
        t = max((title_score(h.get("title"), n) for n in names), default=0.0)
        hy = _year(h.get("year"))
        if hy and cy:
            t += 0.1 if hy == cy else (0.0 if abs(hy - cy) == 1 else -0.25)
        best = max(best, t)
    return round(max(0.0, min(0.99, best)), 3)


def years_agree(hints, fields):
    """! @brief False only when every hint with a year is more than a year away from
    the candidate's (no year on either side agrees)."""
    cy = _year(fields.get("year") or fields.get("premiered"))
    ys = [y for y in (_year(h.get("year")) for h in hints or ()) if y]
    return not cy or not ys or any(abs(y - cy) <= 1 for y in ys)


def distinct_titles(hints, limit=3):
    """! @brief The hint titles worth a search each, most trusted first, no repeats."""
    out, seen = [], set()
    for h in hints or ():
        n = normalise(h.get("title"))
        if n and n not in seen:
            seen.add(n)
            out.append(h)
        if len(out) >= limit:
            break
    return out


def safe_name(text):
    """! @brief A title as a file / folder name: no characters a file system refuses,
    no trailing dots or spaces."""
    t = "".join(_UNSAFE.get(c, c) for c in str(text or "") if ord(c) >= 32)
    t = re.sub(r"\s+", " ", t).strip().rstrip(". ")
    return t[:150]


def plex_name(title, year, edition=""):
    """! @brief "Title (Year)" (+ " {edition-X}"), the folder and file stem Plex expects."""
    base = safe_name(title)
    if year:
        base += f" ({year})"
    if edition:
        base += " {edition-" + safe_name(edition) + "}"
    return base


def renamed(name, old_prefixes, new_prefix):
    """! @brief A file name with the first matching old prefix swapped for the new one
    ("Old (2000).en.srt" -> "New (2001).en.srt"); None when no prefix matches. A prefix
    matches only at a boundary: end of name, ".", " ", "-" or "_" after it."""
    for p in sorted({p for p in old_prefixes if p}, key=len, reverse=True):
        if name.startswith(p) and (len(name) == len(p) or name[len(p)] in ". -_"):
            return new_prefix + name[len(p):]
    return None
