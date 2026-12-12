"""! @file
@brief AcoustID helpers with no app imports: running fpcalc, the lookup request's form
body and reading the lookup reply into plain matches. The module wires them to the app;
the unit tests call them as they are.

A match is
    {"score": 0..1, "acoustid": id, "recording_id": MBID, "title", "artist",
     "artist_ids": [MBID], "duration": seconds | None,
     "releases": [{"id", "title", "date", "year", "country", "track", "track_count",
                   "disc", "disc_count", "albumartist", "release_group_id",
                   "type", "secondary_types": [...]}]}
"""
import json
import os
import re
import shutil
import subprocess
import urllib.parse

LOOKUP_URL = "https://api.acoustid.org/v2/lookup"
## @brief What the lookup asks for: recordings with their releases and tracks.
LOOKUP_META = "recordings releases releasegroups tracks compress"
## @brief Seconds of audio fingerprinted (AcoustID's own default).
FP_SECONDS = 120


def fpcalc_path():
    """! @brief The fpcalc (Chromaprint) command: $FPCALC, else fpcalc on PATH, else None."""
    env = os.environ.get("FPCALC")
    if env and (os.path.isfile(env) or shutil.which(env)):
        return env
    return shutil.which("fpcalc")


def fingerprint_fpcalc(path, exe=None, seconds=FP_SECONDS, timeout=120):
    """! @brief (duration seconds, fingerprint) of an audio file through fpcalc.
    @raise RuntimeError when fpcalc is missing or fails."""
    exe = exe or fpcalc_path()
    if not exe:
        raise RuntimeError("fpcalc not found")
    out = subprocess.run([exe, "-json", "-length", str(int(seconds)), path],
                         capture_output=True, text=True, timeout=timeout)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or "fpcalc failed").strip()[:200])
    d = json.loads(out.stdout or "{}")
    if not d.get("fingerprint"):
        raise RuntimeError("fpcalc gave no fingerprint")
    return float(d.get("duration") or 0), str(d["fingerprint"])


def lookup_body(client_key, duration, fingerprint, meta=LOOKUP_META):
    """! @brief The lookup's form body (POST: a fingerprint is too long for a URL)."""
    return urllib.parse.urlencode({"client": client_key, "duration": int(round(duration)),
                                   "fingerprint": fingerprint, "meta": meta,
                                   "format": "json"}).encode()


def _artist(credits):
    """! @brief (joined name, [MBIDs]) of an AcoustID artists list (with joinphrases)."""
    name, ids = "", []
    for a in credits or ():
        if not isinstance(a, dict):
            continue
        name += (a.get("name") or "") + (a.get("joinphrase") or "")
        if a.get("id"):
            ids.append(a["id"])
    if not any(isinstance(a, dict) and "joinphrase" in a for a in credits or ()):
        name = ", ".join(a.get("name", "") for a in credits or () if isinstance(a, dict))
    return name.strip(), ids


def _date(d):
    """! @brief An AcoustID date ({year, month, day}) as YYYY[-MM[-DD]], or ""."""
    if not isinstance(d, dict) or not d.get("year"):
        return ""
    out = f"{int(d['year']):04d}"
    if d.get("month"):
        out += f"-{int(d['month']):02d}"
        if d.get("day"):
            out += f"-{int(d['day']):02d}"
    return out


def parse_lookup(reply):
    """! @brief The lookup reply as matches, best first (one per recording, the highest
    score its AcoustID gave it).
    @raise RuntimeError for an error reply (bad key, bad fingerprint)."""
    if not isinstance(reply, dict):
        return []
    if reply.get("status") != "ok":
        err = (reply.get("error") or {}).get("message") or "AcoustID lookup failed"
        raise RuntimeError(err)
    best = {}
    for res in reply.get("results") or ():
        score = float(res.get("score") or 0)
        for rec in res.get("recordings") or ():
            rid = rec.get("id")
            if not rid or (rid in best and best[rid]["score"] >= score):
                continue
            artist, artist_ids = _artist(rec.get("artists"))
            releases = []
            for rg in rec.get("releasegroups") or ():
                rg_artist, _ = _artist(rg.get("artists"))
                for rel in rg.get("releases") or ():
                    medium = (rel.get("mediums") or [{}])[0]
                    track = (medium.get("tracks") or [{}])[0]
                    date = _date(rel.get("date"))
                    releases.append({
                        "id": rel.get("id", ""), "title": rel.get("title") or rg.get("title") or "",
                        "date": date, "year": date[:4], "country": rel.get("country") or "",
                        "track": track.get("position"), "track_count": medium.get("track_count"),
                        "disc": medium.get("position"), "disc_count": rel.get("medium_count"),
                        "albumartist": _artist(rel.get("artists"))[0] or rg_artist,
                        "release_group_id": rg.get("id", ""), "type": rg.get("type") or "",
                        "secondary_types": list(rg.get("secondarytypes") or [])})
            best[rid] = {"score": score, "acoustid": res.get("id", ""), "recording_id": rid,
                         "title": rec.get("title") or "", "artist": artist, "artist_ids": artist_ids,
                         "duration": rec.get("duration"), "releases": releases}
    return sorted(best.values(), key=lambda m: -m["score"])


def _fold(s):
    """! @brief Lower-case words only, for comparing titles."""
    return " ".join(re.findall(r"\w+", str(s or "").lower()))


def pick_release(match, album="", year=""):
    """! @brief The release of a match a song most likely belongs to: the one named like
    the album it is tagged with, else the earliest dated studio album (no compilation,
    live or soundtrack), else the earliest of any kind. None without releases."""
    rels = list((match or {}).get("releases") or ())
    if not rels:
        return None
    want = _fold(album)
    if want:
        same = [r for r in rels if _fold(r["title"]) == want]
        if same:
            if year:
                same.sort(key=lambda r: (r["year"] != str(year)[:4], r["date"] or "9999"))
            else:
                same.sort(key=lambda r: r["date"] or "9999")
            return same[0]
    plain = [r for r in rels if (r["type"] or "").lower() == "album" and not r["secondary_types"]]
    pool = plain or rels
    return sorted(pool, key=lambda r: r["date"] or "9999")[0]


def match_fields(match, release=None):
    """! @brief A match (and the release picked for it) as the metasrc music fields plus
    the MusicBrainz / AcoustID ids."""
    rel = release or {}
    return {"title": match.get("title", ""), "artist": match.get("artist", ""),
            "album": rel.get("title", ""), "albumartist": rel.get("albumartist", ""),
            "year": rel.get("year", ""), "date": rel.get("date", ""),
            "track": rel.get("track"), "disc": rel.get("disc"),
            "track_count": rel.get("track_count"), "disc_count": rel.get("disc_count"),
            "musicbrainz_recordingid": match.get("recording_id", ""),
            "musicbrainz_albumid": rel.get("id", ""),
            "musicbrainz_releasegroupid": rel.get("release_group_id", ""),
            "musicbrainz_artistid": list(match.get("artist_ids") or []),
            "acoustid_id": match.get("acoustid", ""), "score": match.get("score", 0)}
