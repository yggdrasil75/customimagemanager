"""! @file
@brief MusicBrainz web service replies (recording, release, artist) and Wikidata /
Wikipedia replies read into plain fields. No app imports, no I/O: the module fetches,
these read, the unit tests feed them canned replies.
"""
import re
import urllib.parse

## @brief Recording relation types that name who performed on it, by relation type.
PERFORMER_TYPES = ("vocal", "instrument", "performer", "performing orchestra", "conductor",
                   "chorus master")
## @brief Recording relation types that name who made it in the studio.
PRODUCTION_TYPES = ("producer", "mix", "engineer", "recording", "remixer", "arranger")
## @brief Work relation types that name who wrote it.
WRITER_TYPES = ("composer", "lyricist", "writer", "librettist")
_QID = re.compile(r"/(Q\d+)$")


def credit_name(credits):
    """! @brief An artist-credit list as one display name (with its joinphrases)."""
    return "".join((c.get("name") or (c.get("artist") or {}).get("name") or "") + (c.get("joinphrase") or "")
                   for c in credits or () if isinstance(c, dict)).strip()


def credit_ids(credits):
    """! @brief The artist MBIDs of an artist-credit list, in order."""
    return [(c.get("artist") or {}).get("id") for c in credits or ()
            if isinstance(c, dict) and (c.get("artist") or {}).get("id")]


def _uniq(xs):
    """! @brief A list without repeats, order kept."""
    out = []
    for x in xs:
        if x and x not in out:
            out.append(x)
    return out


def parse_recording(rec):
    """! @brief A recording reply as fields:
    {title, artist, artist_ids, length (s), first_release_date, isrcs, genres,
     composers, lyricists, writers, performers [{name, role}], producers [{name, role}],
     work_ids, release_ids}."""
    rec = rec or {}
    out = {"title": rec.get("title") or "", "artist": credit_name(rec.get("artist-credit")),
           "artist_ids": credit_ids(rec.get("artist-credit")),
           "length": round(rec["length"] / 1000.0, 1) if rec.get("length") else None,
           "first_release_date": rec.get("first-release-date") or "",
           "isrcs": list(rec.get("isrcs") or []),
           "genres": [g["name"] for g in sorted(rec.get("genres") or [], key=lambda g: -(g.get("count") or 0))
                      if g.get("name")],
           "composers": [], "lyricists": [], "writers": [], "performers": [], "producers": [],
           "work_ids": [], "release_ids": [r["id"] for r in rec.get("releases") or [] if r.get("id")]}
    for rel in rec.get("relations") or ():
        typ = (rel.get("type") or "").lower()
        if rel.get("target-type") == "artist" and rel.get("artist"):
            name = rel["artist"].get("name") or ""
            role = ", ".join(rel.get("attributes") or []) or typ
            if typ in PERFORMER_TYPES:
                out["performers"].append({"name": name, "role": role})
            elif typ in PRODUCTION_TYPES:
                out["producers"].append({"name": name, "role": typ})
        elif rel.get("target-type") == "work" and rel.get("work"):
            work = rel["work"]
            if work.get("id"):
                out["work_ids"].append(work["id"])
            for wr in work.get("relations") or ():
                wtyp = (wr.get("type") or "").lower()
                if wtyp in WRITER_TYPES and wr.get("artist"):
                    key = {"composer": "composers", "lyricist": "lyricists"}.get(wtyp, "writers")
                    out[key].append(wr["artist"].get("name") or "")
    for k in ("composers", "lyricists", "writers", "work_ids"):
        out[k] = _uniq(out[k])
    return out


def parse_release(rel, recording_id=""):
    """! @brief A release reply as fields:
    {album, albumartist, albumartist_ids, date, year, country, status, barcode, labels,
     catalog_numbers, release_group_id, release_type, secondary_types,
     original_date, disc_count, track, track_count, disc}; the track / disc are where
    `recording_id` is on it (None when it is not, or the reply has no tracks)."""
    rel = rel or {}
    rg = rel.get("release-group") or {}
    media = rel.get("media") or []
    out = {"album": rel.get("title") or "", "albumartist": credit_name(rel.get("artist-credit")),
           "albumartist_ids": credit_ids(rel.get("artist-credit")),
           "date": rel.get("date") or "", "year": (rel.get("date") or "")[:4],
           "country": rel.get("country") or "", "status": rel.get("status") or "",
           "barcode": rel.get("barcode") or "",
           "labels": _uniq([(li.get("label") or {}).get("name") for li in rel.get("label-info") or ()]),
           "catalog_numbers": _uniq([li.get("catalog-number") for li in rel.get("label-info") or ()]),
           "release_group_id": rg.get("id") or "", "release_type": rg.get("primary-type") or "",
           "secondary_types": list(rg.get("secondary-types") or []),
           "original_date": rg.get("first-release-date") or "",
           "disc_count": len(media) or None, "track": None, "track_count": None, "disc": None}
    for m in media:
        for t in m.get("tracks") or ():
            if recording_id and (t.get("recording") or {}).get("id") == recording_id:
                out.update(track=t.get("position"), track_count=m.get("track-count"),
                           disc=m.get("position"))
                return out
    return out


def parse_artist(a):
    """! @brief An artist reply as fields: {name, sort_name, type, country, area, begin,
    end, disambiguation, genres, wikidata (Q id), wikipedia (URL), urls {type: url}}."""
    a = a or {}
    life = a.get("life-span") or {}
    urls = {}
    for r in a.get("relations") or ():
        res = (r.get("url") or {}).get("resource")
        if res and r.get("type") and r["type"] not in urls:
            urls[r["type"]] = res
    m = _QID.search(urls.get("wikidata", ""))
    return {"name": a.get("name") or "", "sort_name": a.get("sort-name") or "",
            "type": a.get("type") or "", "country": a.get("country") or "",
            "area": (a.get("area") or {}).get("name") or "", "begin": life.get("begin") or "",
            "end": life.get("end") or "", "disambiguation": a.get("disambiguation") or "",
            "genres": [g["name"] for g in sorted(a.get("genres") or [], key=lambda g: -(g.get("count") or 0))
                       if g.get("name")],
            "wikidata": m.group(1) if m else "", "wikipedia": urls.get("wikipedia", ""),
            "urls": urls}


def parse_wikidata(reply, qid, lang="en"):
    """! @brief {wiki_title, wiki_lang, image (Commons file name)} of an entity from
    Special:EntityData/<Q>.json; the `lang` Wikipedia first, else English."""
    ent = ((reply or {}).get("entities") or {}).get(qid) or {}
    links = ent.get("sitelinks") or {}
    title, wl = "", ""
    for code in _uniq([lang, "en"]):
        if (links.get(f"{code}wiki") or {}).get("title"):
            title, wl = links[f"{code}wiki"]["title"], code
            break
    image = ""
    for claim in (ent.get("claims") or {}).get("P18") or ():
        v = ((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(v, str) and v:
            image = v
            break
    return {"wiki_title": title, "wiki_lang": wl, "image": image}


def wikipedia_title(url):
    """! @brief (lang, title) of a Wikipedia article URL, ("", "") otherwise."""
    m = re.match(r"https?://([a-z\-]+)\.wikipedia\.org/wiki/(.+)$", url or "")
    return (m.group(1), urllib.parse.unquote(m.group(2)).replace("_", " ")) if m else ("", "")


def commons_file_url(filename, width=1000):
    """! @brief A Commons file's download URL, scaled to `width` pixels."""
    name = urllib.parse.quote(str(filename).replace(" ", "_"))
    return f"https://commons.wikimedia.org/wiki/Special:FilePath/{name}?width={int(width)}"
