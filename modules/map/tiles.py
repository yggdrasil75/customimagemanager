"""! @file
@brief The map's pictures, kept on this server so the map needs the internet less, or not
at all. Two sources share one cache file, <media>/.cim/map/tiles.db:

  * the online tile server (Settings -> Map): every tile somebody looks at is fetched by
    this server once, kept for as long as its server allows (7 days when it doesn't say),
    then asked for again with a conditional request, and served old while there is no
    connection. Only tiles somebody looks at are fetched: OpenStreetMap's tile policy
    forbids fetching ahead (https://operations.osmfoundation.org/policies/tiles/);
  * the offline map: OpenStreetMap data as vector tiles, cut out of a Protomaps daily
    build (a PMTiles archive made to be cut up: https://docs.protomaps.com/basemaps/downloads)
    with range requests: the whole world at low zoom, and the places the library's photos
    were taken at street level. A new build replaces the old one only once it is complete.
"""
import gzip
import http.client
import math
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime

from modules.threading import thread_manager
from optional_deps import optional_import

pm, HAVE_PMTILES = optional_import("pmtiles.tile")

USER_AGENT = "customimagemanager/1.0 (+https://github.com/yggdrasil75/customimagemanager)"
WEEK = 7 * 86400
MAX_TILE = 4 << 20
## @brief Seconds the tile server is left alone after it could not be reached, so an offline
# server answers a screenful of tiles at once instead of waiting for each.
OFFLINE_FOR = 30
## @brief Bytes of online tiles kept; past it the ones fetched longest ago go.
# ponytail: a constant, a setting if anyone needs another size
CACHE_BYTES = 500 << 20
BUILDS = "https://build.protomaps.com/{date}.pmtiles"
MAX_ZOOM = 15                      # what the builds hold
_NET_ERRORS = (urllib.error.URLError, http.client.HTTPException, OSError)

_DDL = """
CREATE TABLE IF NOT EXISTS online (
    url TEXT PRIMARY KEY, data BLOB, ctype TEXT, etag TEXT, modified TEXT, fetched REAL, expires REAL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_online_fetched ON online(fetched);
CREATE TABLE IF NOT EXISTS offline (
    build TEXT, z INTEGER, x INTEGER, y INTEGER, data BLOB, PRIMARY KEY (build, z, x, y)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS info (key TEXT PRIMARY KEY, value TEXT);
"""


def expiry(headers, now):
    """! @brief When a fetched tile goes stale: Cache-Control max-age, else Expires, else a
    week (the tile policy's minimum for a cache that is told nothing)."""
    m = re.search(r"max-age=(\d+)", headers.get("Cache-Control") or "")
    if m:
        return now + int(m.group(1))
    try:
        return parsedate_to_datetime(headers.get("Expires") or "").timestamp()
    except (TypeError, ValueError):
        return now + WEEK


def tile_at(lat, lon, z):
    """! @brief The (x, y) of the web-mercator tile a position is in at zoom z."""
    n = 1 << z
    lat = math.radians(max(-85.05, min(85.05, lat)))
    x = int((lon + 180) / 360 * n)
    y = int((1 - math.asinh(math.tan(lat)) / math.pi) / 2 * n)
    return min(n - 1, max(0, x)), min(n - 1, max(0, y))


def wanted(points, world_zoom, detail_zoom):
    """! @brief The tiles of an offline map per zoom: every tile up to world_zoom, then the
    ones around each point (3 x 3, so a place never sits at an edge) up to detail_zoom.
    @return {z: set of (x, y)}."""
    out = {z: {(x, y) for x in range(1 << z) for y in range(1 << z)} for z in range(world_zoom + 1)}
    for z in range(world_zoom + 1, detail_zoom + 1):
        n = 1 << z
        out[z] = {((x + dx) % n, y + dy) for x, y in {tile_at(lat, lon, z) for lat, lon in points}
                  for dx in (-1, 0, 1) for dy in (-1, 0, 1) if 0 <= y + dy < n}
    return out


class Stopped(Exception):
    """! @brief The download was stopped."""


class Archive:
    """! @brief A remote PMTiles archive read with range requests (its directories are kept)."""

    def __init__(self, url):
        self.url = url
        self.dirs = {}
        self.head = pm.deserialize_header(self.read(0, 127))

    def read(self, offset, length):
        """! @brief Bytes of the archive. @throws RuntimeError when the server sends others."""
        req = urllib.request.Request(self.url, headers={
            "User-Agent": USER_AGENT, "Range": f"bytes={offset}-{offset + length - 1}"})
        for attempt in (1, 2, 3):
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    if r.status != 206 and offset:
                        raise RuntimeError("the map source does not support range requests")
                    data = r.read(length)
                if len(data) == length:
                    return data
                err = RuntimeError("the map source sent too little")
            except urllib.error.HTTPError as e:
                if e.code < 500:
                    raise
                err = e
            except _NET_ERRORS as e:
                err = e
            if attempt < 3:
                time.sleep(attempt)
        raise err

    def _dir(self, offset, length):
        if offset not in self.dirs:
            self.dirs[offset] = pm.deserialize_directory(self.read(offset, length))
        return self.dirs[offset]

    def find(self, z, x, y):
        """! @brief (offset, length) of a tile's data, or None (open sea at high zoom)."""
        tid, h = pm.zxy_to_tileid(z, x, y), self.head
        at = (h["root_offset"], h["root_length"])
        for _depth in range(4):
            e = pm.find_tile(self._dir(*at), tid)
            if e is None:
                return None
            if e.run_length:
                return h["tile_data_offset"] + e.offset, e.length
            at = (h["leaf_directory_offset"] + e.offset, e.length)
        return None


def chunks(spans, gap=1 << 16, limit=4 << 20):
    """! @brief Join sorted (offset, length) spans that lie close together into ranges worth
    one request each. @return [(offset, length, [span])]."""
    out = []
    for off, ln in sorted(set(spans)):
        if out and off - (out[-1][0] + out[-1][1]) <= gap and off + ln - out[-1][0] <= limit:
            start, size, members = out[-1]
            out[-1] = (start, max(size, off + ln - start), members + [(off, ln)])
        else:
            out.append((off, ln, [(off, ln)]))
    return out


class Tiles:
    """! @brief The tile cache and the offline map's download job."""

    def __init__(self, media_dir, logger):
        self.path = os.path.join(media_dir, ".cim", "map", "tiles.db")
        self.logger = logger
        self.local = threading.local()
        self.unreachable = 0.0
        self.job_lock = threading.Lock()
        self.stop = threading.Event()
        self.job = {"running": False, "done": 0, "total": 0, "bytes": 0, "error": "", "note": ""}

    def db(self):
        """! @brief This thread's connection to tiles.db (a file of its own: big, disposable,
        and its writes never hold up the library)."""
        con = getattr(self.local, "con", None)
        if con is None:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            con = self.local.con = sqlite3.connect(self.path, timeout=30)
            con.execute("PRAGMA auto_vacuum=INCREMENTAL")
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(_DDL)
        return con

    # -- online tiles --------------------------------------------------------------------
    def online(self, template, z, x, y, referer=None):
        """! @brief A tile of the configured server: from the cache while it is fresh, else
        asked for again; the old one when the server can't be reached.
        @param referer  the site the map is on, passed along as the tile policy asks.
        @return (data, content type, seconds it may be reused) or None."""
        url = template
        for k, v in (("{z}", z), ("{x}", x), ("{y}", y), ("{s}", "abc"[(x + y) % 3]), ("{r}", "")):
            url = url.replace(k, str(v))
        row = self.db().execute("SELECT data, ctype, etag, modified, expires FROM online WHERE url=?",
                                (url,)).fetchone()
        now = time.time()
        if row and row[4] > now:
            return row[0], row[1], row[4] - now
        old = (row[0], row[1], 60) if row else None
        if now < self.unreachable:
            return old
        headers = {"User-Agent": USER_AGENT}
        if referer:
            headers["Referer"] = referer
        if row and row[2]:
            headers["If-None-Match"] = row[2]
        if row and row[3]:
            headers["If-Modified-Since"] = row[3]
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as r:
                data, h = r.read(MAX_TILE + 1), r.headers
        except urllib.error.HTTPError as e:
            if e.code == 304 and row:
                until = max(expiry(e.headers, now), now + 60)
                with self.db() as db:
                    db.execute("UPDATE online SET fetched=?, expires=? WHERE url=?", (now, until, url))
                return row[0], row[1], until - now
            self.logger.warning(f"map: tile server answered {e.code} for {z}/{x}/{y}")
            return old
        except _NET_ERRORS as e:
            self.unreachable = time.time() + OFFLINE_FOR
            self.logger.warning(f"map: tile server not reachable: {e}")
            return old
        ctype = (h.get("Content-Type") or "").split(";")[0].strip().lower()
        if h.get("x-blocked"):                    # OSM: an "access blocked" picture, status 200
            self.logger.error(f"map: the tile server blocks this app: {h['x-blocked']}")
            return old or (data, ctype, 0)
        if not ctype.startswith("image/") or ctype == "image/svg+xml" or len(data) > MAX_TILE:
            self.logger.warning(f"map: tile server sent {ctype or 'no type'} for {z}/{x}/{y}")
            return old
        until = max(expiry(h, now), now + 60)
        if "no-store" not in (h.get("Cache-Control") or ""):
            with self.db() as db:
                db.execute("INSERT OR REPLACE INTO online VALUES (?,?,?,?,?,?,?)",
                           (url, data, ctype, h.get("ETag"), h.get("Last-Modified"), now, until))
            if int(now) % 50 == 0:
                self.trim()
        return data, ctype, until - now

    def trim(self):
        """! @brief Forget the online tiles fetched longest ago past CACHE_BYTES."""
        with self.db() as db:
            over = db.execute("SELECT COALESCE(SUM(LENGTH(data)), 0) FROM online").fetchone()[0] - CACHE_BYTES
            gone = []
            for url, size in db.execute("SELECT url, LENGTH(data) FROM online ORDER BY fetched") if over > 0 else ():
                if over <= 0:
                    break
                gone.append((url,))
                over -= size
            db.executemany("DELETE FROM online WHERE url=?", gone)

    # -- the offline map -------------------------------------------------------------------
    def info(self):
        """! @brief The offline map in use: {build, updated, world, detail, tiles, bytes}, or {}."""
        d = dict(self.db().execute("SELECT key, value FROM info").fetchall())
        return {**d, **{k: float(d[k]) for k in ("updated", "world", "detail", "tiles", "bytes") if k in d}}

    def offline(self, z, x, y):
        """! @brief A vector tile of the offline map (gzipped), or None when it has none."""
        r = self.db().execute("SELECT data FROM offline WHERE build=(SELECT value FROM info WHERE key='build') "
                              "AND z=? AND x=? AND y=?", (z, x, y)).fetchone()
        return r[0] if r else None

    def forget(self):
        """! @brief Delete the offline map."""
        with self.db() as db:
            db.execute("DELETE FROM info")
            db.execute("DELETE FROM offline")
        self.db().execute("PRAGMA incremental_vacuum").fetchall()

    def latest(self, source):
        """! @brief The newest archive at `source`: an address, or one with {date} (the builds
        of the last days are tried). @return (name of the build, Archive)."""
        if "{date}" not in source:
            return time.strftime("%Y%m%d%H%M"), Archive(source)
        for back in range(10):
            day = time.strftime("%Y%m%d", time.gmtime(time.time() - back * 86400))
            try:
                return day, Archive(source.replace("{date}", day))
            except urllib.error.HTTPError as e:
                if e.code not in (403, 404):
                    raise
        raise RuntimeError("no build of the last 10 days found")

    def start(self, **kw):
        """! @brief Download in the background. @return False when one is running."""
        if self.job["running"]:
            return False
        thread_manager.start("map_offline", self.download, priority=5, **kw)
        return True

    def download(self, source, points, world_zoom, detail_zoom, max_mb):
        """! @brief Fetch the offline map's tiles into a new build, then switch to it and drop
        the old one; on any failure the old one stays. Street level stops at the last zoom
        that fits into max_mb. @return True when the new map is in use."""
        if not self.job_lock.acquire(blocking=False):
            return False
        self.stop.clear()
        self.job.update(running=True, done=0, total=0, bytes=0, error="", note="")
        build = None
        try:
            name, arc = self.latest(source)
            build = f"{name}-{time.time_ns()}"
            plain = arc.head["tile_compression"] == pm.Compression.NONE
            if arc.head["tile_type"] != pm.TileType.MVT or not (
                    plain or arc.head["tile_compression"] == pm.Compression.GZIP):
                raise RuntimeError("the map source holds no gzipped vector tiles")
            spans, seen, size, detail = {}, set(), 0, world_zoom
            for z, tiles in wanted(points, world_zoom, min(detail_zoom, arc.head["max_zoom"])).items():
                level = {}
                for x, y in sorted(tiles, key=lambda t, z=z: pm.zxy_to_tileid(z, *t)):
                    self._check()
                    at = arc.find(z, x, y)
                    if at:
                        level.setdefault(at, []).append((z, x, y))
                more = sum(ln for _o, ln in level.keys() - seen)
                if size + more > max_mb * 1e6:
                    if z <= world_zoom:
                        raise RuntimeError(f"the world map alone is over {max_mb} MB")
                    self.job["note"] = f"detail stops at zoom {z - 1}: the next one passes {max_mb} MB"
                    break
                size, detail = size + more, z
                seen |= level.keys()
                for at, ts in level.items():
                    spans.setdefault(at, []).extend(ts)
            todo = chunks(spans)
            self.job.update(total=len(todo))
            db, count = self.db(), 0
            with thread_manager.pool(4, "map-offline", io=True) as pool:
                for i in range(0, len(todo), 16):           # a few at a time: what is held in memory
                    thread_manager.checkpoint()
                    self._check()
                    part = todo[i:i + 16]
                    got = list(pool.map(lambda c: arc.read(c[0], c[1]), part))
                    with db:
                        for (start, _size, members), data in zip(part, got):
                            for off, ln in members:
                                blob = data[off - start:off - start + ln]
                                blob = gzip.compress(blob) if plain else blob
                                rows = [(build, z, x, y, blob) for z, x, y in spans[(off, ln)]]
                                db.executemany("INSERT OR REPLACE INTO offline VALUES (?,?,?,?,?)", rows)
                                count += len(rows)
                            self.job["done"] += 1
                            self.job["bytes"] += _size
            with db:                                        # in use from here, all at once
                db.execute("DELETE FROM info")
                db.executemany("INSERT INTO info VALUES (?,?)", [(k, str(v)) for k, v in {
                    "build": build, "updated": time.time(), "world": world_zoom, "detail": detail,
                    "tiles": count, "bytes": size}.items()])
            self.logger.info(f"map: offline map {name}: {count} tiles, {size / 1e6:.0f} MB")
            return True
        except Stopped:
            self.job["note"] = "stopped"
            return False
        except Exception as e:
            self.job["error"] = str(e)
            self.logger.error(f"map: offline map download: {e}")
            return False
        finally:
            try:                                            # the old build, or what came of this one
                with self.db() as db:
                    db.execute("DELETE FROM offline WHERE build IS NOT (SELECT value FROM info WHERE key='build')")
                self.db().execute("PRAGMA incremental_vacuum").fetchall()
            finally:
                self.job["running"] = False
                self.job_lock.release()

    def _check(self):
        if self.stop.is_set():
            raise Stopped()
