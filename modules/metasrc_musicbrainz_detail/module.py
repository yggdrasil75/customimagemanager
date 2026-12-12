"""! @file
@brief MusicBrainz by id: recordings, releases and artists by MBID, plus an artist's
Wikipedia summary and picture (through Wikidata). No key.
======================================================================
The `musicbrainz_detail` service, for the music identify pipeline (the metasrc
MusicBrainz source searches by text; this one reads what an id points at):

    svc = host.get_service("musicbrainz_detail")
    svc.recording(mbid)          -> mb_core.parse_recording (credits, genres, ISRCs, ...)
    svc.release(mbid, rec_id="") -> mb_core.parse_release (label, date, track position, ...)
    svc.artist(mbid)             -> mb_core.parse_artist (+ "bio", "image_url" with wiki=True)
    svc.fields(rec_id, rel_id)   -> the metasrc music fields + "extra" (everything else)

MusicBrainz asks for at most one request a second: calls are spaced by a lock.
Replies are kept for the life of the process (one album's tracks share a release).
"""
import threading
import time
import urllib.error
import urllib.parse

from . import mb_core

MANIFEST = {
    "id": "metasrc_musicbrainz_detail", "name": "MusicBrainz details (music)", "version": "1.0.0",
    "description": "Recording, release and artist details by MusicBrainz id: composers, "
                   "performers, label, release date, track position, artist biography and "
                   "picture (Wikipedia / Wikidata). Used by the music identify pipeline.",
    "core": False, "requires": ["metasrc"], "pip": [], "assets": [],
}
API = "https://musicbrainz.org/ws/2"
## @brief Seconds between two MusicBrainz requests (its rate limit is one a second).
MB_INTERVAL = 1.1
_REC_INC = "artist-credits+releases+genres+isrcs+artist-rels+work-rels+work-level-rels"
_REL_INC = "artist-credits+labels+recordings+release-groups+media"
_ART_INC = "url-rels+genres"
## @brief How many replies are kept per kind.
CACHE_MAX = 512


class Service:
    """! @brief The `musicbrainz_detail` service."""

    def __init__(self, http_json, interval=MB_INTERVAL):
        """! @brief Keep the JSON fetcher and the minimum interval between MusicBrainz requests."""
        self.http_json = http_json
        self.interval = interval
        self._lock = threading.Lock()
        self._last = 0.0
        self._cache = {}

    def _mb(self, kind, mbid, inc):
        """! @brief One MusicBrainz lookup (spaced, cached); {} for an unknown id."""
        key = (kind, mbid)
        if key in self._cache:
            return self._cache[key]
        with self._lock:
            wait = self._last + self.interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                reply = self.http_json(f"{API}/{kind}/{mbid}", {"inc": inc, "fmt": "json"}) or {}
            except urllib.error.HTTPError as e:
                if e.code not in (400, 404):
                    raise
                reply = {}
            finally:
                self._last = time.monotonic()
        if len(self._cache) >= CACHE_MAX:
            self._cache.clear()
        self._cache[key] = reply
        return reply

    def recording(self, mbid):
        """! @brief A recording's fields (mb_core.parse_recording), {} when unknown."""
        r = self._mb("recording", mbid, _REC_INC) if mbid else {}
        return mb_core.parse_recording(r) if r else {}

    def recording_raw(self, mbid):
        """! @brief The recording reply itself (its releases list, for picking one)."""
        return self._mb("recording", mbid, _REC_INC) if mbid else {}

    def release(self, mbid, recording_id=""):
        """! @brief A release's fields (mb_core.parse_release), {} when unknown."""
        r = self._mb("release", mbid, _REL_INC) if mbid else {}
        return mb_core.parse_release(r, recording_id) if r else {}

    def artist(self, mbid, wiki=False, lang="en"):
        """! @brief An artist's fields; with wiki, "bio" (the Wikipedia summary) and
        "image_url" (the Wikidata picture) too, "" where there is none."""
        r = self._mb("artist", mbid, _ART_INC) if mbid else {}
        if not r:
            return {}
        out = mb_core.parse_artist(r)
        if wiki:
            out.update(self.wiki(out, lang))
        return out

    def wiki(self, artist, lang="en"):
        """! @brief {"bio", "bio_url", "image_url"} for an artist (parse_artist fields)."""
        out = {"bio": "", "bio_url": "", "image_url": ""}
        wl, title = mb_core.wikipedia_title(artist.get("wikipedia"))
        if artist.get("wikidata"):
            q = artist["wikidata"]
            try:
                wd = mb_core.parse_wikidata(
                    self.http_json(f"https://www.wikidata.org/wiki/Special:EntityData/{q}.json"), q, lang)
            except (urllib.error.URLError, ValueError):
                wd = {}
            if wd.get("image"):
                out["image_url"] = mb_core.commons_file_url(wd["image"])
            if wd.get("wiki_title"):
                wl, title = wd["wiki_lang"], wd["wiki_title"]
        if title:
            try:
                s = self.http_json(f"https://{wl or 'en'}.wikipedia.org/api/rest_v1/page/summary/"
                                   + urllib.parse.quote(title.replace(" ", "_"), safe="")) or {}
            except (urllib.error.URLError, ValueError):
                s = {}
            out["bio"] = (s.get("extract") or "").strip()
            out["bio_url"] = ((s.get("content_urls") or {}).get("desktop") or {}).get("page") or ""
        return out

    def fields(self, recording_id, release_id=""):
        """! @brief The metasrc music fields of a recording on a release, plus "extra":
        credits, label, dates, ids. {} when the recording is unknown."""
        rec = self.recording(recording_id)
        if not rec:
            return {}
        rel = self.release(release_id, recording_id) if release_id else {}
        out = {"title": rec["title"], "artist": rec["artist"],
               "album": rel.get("album", ""), "albumartist": rel.get("albumartist", ""),
               "year": rel.get("year") or rec["first_release_date"][:4],
               "track": rel.get("track"), "disc": rel.get("disc"),
               "genre": "; ".join(rec["genres"][:3]), "composer": ", ".join(rec["composers"]),
               "tags": {"genre": rec["genres"][:5]} if rec["genres"] else None}
        out["extra"] = {
            "recording": rec, "release": rel,
            "ids": {"musicbrainz_recordingid": recording_id, "musicbrainz_albumid": release_id or "",
                    "musicbrainz_releasegroupid": rel.get("release_group_id", ""),
                    "musicbrainz_artistid": rec["artist_ids"],
                    "musicbrainz_albumartistid": rel.get("albumartist_ids", []),
                    "isrc": rec["isrcs"][:1]}}
        return out


def register(host):
    """! @brief Publish the `musicbrainz_detail` service."""
    reg = host.get_service("metasrc")
    host.provide_service("musicbrainz_detail", Service(reg.http_json))
