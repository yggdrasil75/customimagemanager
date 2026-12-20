"""! @file
@brief The map's tiles: the online cache (kept, asked for again when stale, served without a
connection) and the offline map cut out of a PMTiles archive with range requests."""
import gzip
import http.server
import io
import logging
import threading

import pytest

from modules.map import tiles

PNG = b"\x89PNG\r\n\x1a\nxx"


class _Server(http.server.BaseHTTPRequestHandler):
    """! @brief A tile server and an archive with range requests; class attributes drive it."""
    seen, headers_out, status, archive = [], {}, 200, b""

    def do_GET(self):
        cls = type(self)
        cls.seen.append((self.path, dict(self.headers)))
        rng = self.headers.get("Range")
        if self.path.endswith(".pmtiles"):
            if "today" not in self.path:
                return self.send_error(404)
            a, b = map(int, rng[6:].split("-"))
            body = cls.archive[a:b + 1]
            self.send_response(206)
        else:
            if cls.status != 200:
                self.send_response(cls.status)
                self.end_headers()
                return
            body = PNG
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
        for k, v in cls.headers_out.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    _Server.seen, _Server.headers_out, _Server.status = [], {}, 200
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def store(tmp_path):
    return tiles.Tiles(str(tmp_path), logging.getLogger("t"))


def _expire(store):
    with store.db() as db:
        db.execute("UPDATE online SET expires=0")


def test_online_tile_is_kept_and_revalidated(server, store):
    url = server + "/{z}/{x}/{y}.png"
    _Server.headers_out = {"Cache-Control": "max-age=1000", "ETag": '"e1"'}
    data, ctype, left = store.online(url, 3, 1, 2, referer="https://photos.example/")
    assert (data, ctype) == (PNG, "image/png") and 900 < left <= 1000
    path, sent = _Server.seen[0]
    assert path == "/3/1/2.png" and sent["Referer"] == "https://photos.example/"
    assert sent["User-Agent"].startswith("customimagemanager/") and "http" in sent["User-Agent"]
    assert store.online(url, 3, 1, 2)[0] == PNG and len(_Server.seen) == 1       # no second request
    _expire(store)
    _Server.status = 304
    assert store.online(url, 3, 1, 2)[0] == PNG
    assert _Server.seen[1][1]["If-None-Match"] == '"e1"' and "Referer" not in _Server.seen[1][1]


def test_a_tile_seen_before_shows_without_a_connection(server, store, monkeypatch):
    url = server + "/{z}/{x}/{y}.png"
    store.online(url, 1, 0, 0)
    _expire(store)
    monkeypatch.setattr(tiles.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    assert store.online(url, 1, 0, 0)[0] == PNG
    assert store.online(url, 1, 1, 0) is None                 # never seen
    assert store.unreachable                                  # the next ones answer at once


def test_a_block_notice_is_not_kept(server, store):
    _Server.headers_out = {"x-blocked": "no referer"}
    assert store.online(server + "/{z}/{x}/{y}.png", 1, 0, 0)[2] == 0
    assert store.db().execute("SELECT COUNT(*) FROM online").fetchone()[0] == 0


def test_expiry_defaults_to_a_week():
    assert tiles.expiry({}, 100) == 100 + tiles.WEEK
    assert tiles.expiry({"Cache-Control": "public, max-age=5"}, 100) == 105
    assert tiles.expiry({"Expires": "Thu, 01 Jan 1970 00:10:00 GMT"}, 100) == 600


def test_wanted_tiles():
    w = tiles.wanted([(48.8584, 2.2945)], 2, 4)
    assert [len(w[z]) for z in range(5)] == [1, 4, 16, 9, 9]
    assert tiles.tile_at(48.8584, 2.2945, 14) == (8296, 5636)
    assert len(tiles.wanted([(0, 179.99)], 0, 3)[3]) == 9 and (0, 4) in tiles.wanted([(0, 179.99)], 0, 3)[3]   # wraps


def _archive(compressed=True):
    """! @brief A world archive to zoom 5 with a hole, each tile naming itself."""
    writer = pytest.importorskip("pmtiles.writer")
    t = pytest.importorskip("pmtiles.tile")
    buf = io.BytesIO()
    w = writer.Writer(buf)
    body = (lambda b: gzip.compress(b, mtime=0)) if compressed else (lambda b: b)
    for tid in range(t.zxy_to_tileid(6, 0, 0)):
        z, x, y = t.tileid_to_zxy(tid)
        if (z, x, y) != (2, 0, 0):
            w.write_tile(tid, body(f"{z}/{x}/{y}".encode() * 40))
    w.finalize({"tile_type": t.TileType.MVT, "min_zoom": 0, "max_zoom": 5,
                "tile_compression": t.Compression.GZIP if compressed else t.Compression.NONE,
                "min_lon_e7": -1800000000, "min_lat_e7": -850000000, "max_lon_e7": 1800000000,
                "max_lat_e7": 850000000, "center_zoom": 0, "center_lon_e7": 0, "center_lat_e7": 0}, {})
    return buf.getvalue()


@pytest.mark.parametrize("compressed", [True, False])
def test_offline_map_download_update_and_failure(server, store, compressed):
    _Server.archive = _archive(compressed)
    kw = dict(points=[(48.85, 2.29)], world_zoom=2, detail_zoom=13, max_mb=100)
    assert store.download(source=server + "/today.pmtiles", **kw), store.job
    info = store.info()
    assert (info["world"], info["detail"]) == (2, 5) and info["tiles"] == 1 + 4 + 15 + 9 * 3
    assert len(_Server.seen) < 12                              # ranges, not one request per tile
    x, y = tiles.tile_at(48.85, 2.29, 5)
    assert gzip.decompress(store.offline(5, x, y)) == f"5/{x}/{y}".encode() * 40
    assert store.offline(2, 0, 0) is None and store.offline(5, 0, 0) is None
    # a failed update leaves the map in use, and nothing of its own behind
    assert not store.download(source=server + "/gone.pmtiles", **kw)
    assert store.job["error"] and not store.job["running"] and store.info()["build"] == info["build"]
    # an update replaces it
    assert store.download(source=server + "/today.pmtiles", **dict(kw, detail_zoom=0))
    assert store.offline(5, x, y) is None and store.offline(1, 0, 0)
    assert store.db().execute("SELECT COUNT(DISTINCT build) FROM offline").fetchone()[0] == 1
    store.forget()
    assert store.info() == {} and store.offline(1, 0, 0) is None


def test_offline_detail_stops_at_the_size_limit(server, store):
    _Server.archive = _archive()
    size = sum(len(gzip.compress(f"{z}/{x}/{y}".encode() * 40, mtime=0)) for z in range(3)
               for x in range(1 << z) for y in range(1 << z))
    kw = dict(source=server + "/today.pmtiles", points=[(48.85, 2.29)], world_zoom=2, detail_zoom=5)
    assert store.download(max_mb=(size + 100) / 1e6, **kw)
    assert store.info()["detail"] == 2 and "zoom 2" in store.job["note"]
    assert not store.download(max_mb=100 / 1e6, **kw) and "over" in store.job["error"]


# -- through the app ------------------------------------------------------------------------
def test_routes_and_settings(client, host):
    store = host.get_service("geo")["tile_store"]
    t = client.get("/api/map/tiles").get_json()["tiles"]
    assert t["url"].startswith("/api/map/tile/{z}/{x}/{y}?v=") and t["offline"] is None
    assert client.get("/api/map/tile/1/2/0").status_code == 404         # no such tile
    assert client.get("/api/map/offline/1/0/0").status_code == 204
    with store.db() as db:
        db.execute("INSERT INTO offline VALUES ('b',1,0,0,?)", (gzip.compress(b"tile"),))
        db.executemany("INSERT INTO info VALUES (?,?)", [("build", "b"), ("world", "6"), ("detail", "13"),
                                                         ("updated", "1"), ("bytes", "5")])
    try:
        off = client.get("/api/map/tiles").get_json()["tiles"]["offline"]
        assert off["world"] == 6 and off["detail"] == 13
        r = client.get("/api/map/offline/1/0/0")
        assert r.headers["Content-Encoding"] == "gzip" and gzip.decompress(r.data) == b"tile"
        due = host.get_service("geo")["offline_due"]
        assert not due()
        host.set_config("map_offline_auto", True, save=False)
        assert due()                                                     # from 1970
    finally:
        host.set_config("map_offline_auto", False, save=False)
        store.forget()
    sec = next(s for s in client.get("/api/module_ui").get_json()["sections"] if s["id"] == "offline")
    assert client.get(sec["status_url"]).get_json()
    old = host.config.get("map_tile_url")
    try:
        host.set_config("map_tile_url", "/my/{z}/{x}/{y}.png", save=False)        # this server's own: as it is
        assert client.get("/api/map/tiles").get_json()["tiles"]["url"] == "/my/{z}/{x}/{y}.png"
        assert client.get("/api/map/tile/1/0/0").status_code == 404
    finally:
        host.set_config("map_tile_url", old, save=False)
