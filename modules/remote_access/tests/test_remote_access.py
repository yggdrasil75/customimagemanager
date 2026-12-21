"""! @file
@brief remote_access: the HTTP gate, the link end to end over loopback (through
a gateway, over a lossy path, found through a fake DHT), STUN parsing and the
BEP 44 test vectors.
"""

import asyncio
import base64
import hashlib
import io
import json
import os
import random
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest
from werkzeug.serving import make_server

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from modules.remote_access import dht as dhtmod
from modules.remote_access import gateway as gw
from modules.remote_access import guard as guardmod
from modules.remote_access import link
from modules.remote_access import module as ra
from modules.remote_access import sealed
from modules.family_share import crypto as fc
from modules.transport import module as tm
from cimtest import png_bytes

import upload as up
from desktop import route


def _priv():
    return link.raw_priv(X25519PrivateKey.generate())


def _settle(host, svc, **settings):
    """! @brief Set remote_access settings, let the module's debounced restart (0.5 s after a
    change) fire, then apply once more so the link runs with exactly these settings."""
    for k, v in settings.items():
        host.set_config("remote_access_" + k, v, save=False)
    time.sleep(1.0)
    svc["apply"]()


def run(coro, timeout=60):
    return asyncio.run(asyncio.wait_for(coro, timeout))


# -- HTTP gate -----------------------------------------------------------------
def test_gate_passes_allowed_requests_and_frames_bodies():
    g = link.HttpGate()
    a = b"POST /api/family_share/inbound/push HTTP/1.1\r\nHost: x\r\nContent-Length: 5\r\n\r\nhello"
    b = (b"POST /api/family_share/inbound/have HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n"
         b"3\r\nabc\r\n0\r\n\r\n")
    c = b"GET /api/remote_access/pub/client HTTP/1.1\r\n\r\n"
    data = a + b + c
    out = b"".join(g.feed(data[i:i + 7]) for i in range(0, len(data), 7))
    assert out == data and not g.refused


@pytest.mark.parametrize("req", [
    b"GET /api/auth/me HTTP/1.1\r\n\r\n",
    b"GET /api/family_share/inbound/../../api/files HTTP/1.1\r\n\r\n",
    b"GET /api/family_share/inbound/%2e%2e/x HTTP/1.1\r\n\r\n",
    b"GET http://evil/api/family_share/inbound/ping HTTP/1.1\r\n\r\n",
    b"POST /api/family_share/inbound/push HTTP/1.1\r\nContent-Length: 3\r\nTransfer-Encoding: chunked\r\n\r\n",
])
def test_gate_refuses(req):
    g = link.HttpGate()
    assert g.feed(req) == b"" and g.refused


def test_gate_checks_every_request_on_a_kept_alive_connection():
    g = link.HttpGate()
    ok = b"GET /api/family_share/inbound/ping HTTP/1.1\r\n\r\n"
    out = g.feed(ok + b"GET /api/settings HTTP/1.1\r\n\r\n")
    assert out == ok and g.refused


# -- small pieces ----------------------------------------------------------------
def test_bep44_vectors():
    pub = bytes.fromhex("77ff84905a91936367c01360803104f92432fcd904a43511876df5cdf3e7e548")
    sig = bytes.fromhex("6834284b6b24c3204eb2fea824d82f88883a3d95e8b4a21b8c0ded553d17d17d"
                        "df9a8a7104b1258f30bed3787e6cb896fca78c58f8e03b5f18f14951a87d9a08")
    assert dhtmod.verify_item(pub, b"foobar", 1, b"Hello World!", sig)
    assert dhtmod.mutable_target(pub, b"foobar").hex() == "411eba73b6f087ca51a3795d9c8c938d365e32c1"


def test_stun_parse_xor_mapped():
    txid = os.urandom(12)
    port = 40000 ^ (link.STUN_MAGIC >> 16)
    ip = bytes(a ^ b for a, b in zip(bytes([203, 0, 113, 7]), struct.pack("!I", link.STUN_MAGIC)))
    attr = struct.pack("!HHBBH", 0x0020, 8, 0, 1, port) + ip
    msg = struct.pack("!HHI", 0x0101, len(attr), link.STUN_MAGIC) + txid + attr
    assert link.stun_parse(msg) == (txid, ("203.0.113.7", 40000))


def test_pair_keys_agree_and_records_open_only_for_their_role():
    s, d = _priv(), _priv()
    ks, kd = link.PairKeys(s, link.pub_of(d), link.pub_of(s)), link.PairKeys(d, link.pub_of(s), link.pub_of(s))
    assert ks.token == kd.token and ks.box == kd.box and ks.srv_salt == kd.srv_salt
    # the other direction (d answering, s dialling) meets under different names
    back = link.PairKeys(s, link.pub_of(d), link.pub_of(d))
    assert back.token != ks.token and back.srv_salt != ks.srv_salt and back.box == ks.box
    rec = link.seal_record(ks.box, [("198.51.100.4", 5000)], b"srv")
    assert link.open_record(kd.box, rec, b"srv")[0] == [("198.51.100.4", 5000)]
    assert link.open_record(kd.box, rec, b"dev") is None


def test_ack_ranges_merge():
    c = link.Conn.__new__(link.Conn)
    c.recv_ranges = []
    for pn in [1, 2, 5, 4, 3, 9, 7, 8, 6, 12]:
        c._record(pn)
    assert c.recv_ranges == [[12, 12], [9, 1]]


# -- end to end -----------------------------------------------------------------
async def _echo_target():
    """! @brief A tiny HTTP/1.1 server: replies with the SHA-256 of the request body."""
    async def handle(reader, writer):
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                n = 0
                for ln in head.split(b"\r\n"):
                    if ln.lower().startswith(b"content-length:"):
                        n = int(ln.split(b":")[1])
                body = await reader.readexactly(n) if n else b""
                h = hashlib.sha256(body).hexdigest().encode()
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(h), h))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            writer.close()
    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


async def _http(port, path, body=b""):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(b"POST %s HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % (path.encode(), len(body)) + body)
    await writer.drain()
    head = await reader.readuntil(b"\r\n\r\n")
    n = int([ln for ln in head.split(b"\r\n") if ln.lower().startswith(b"content-length")][0].split(b":")[1])
    data = await reader.readexactly(n)
    writer.close()
    return head.split(b" ")[1], data


async def _pair(target_port, gateways=(), use_dht=False, lossy=0.0):
    s_priv, d_priv = _priv(), _priv()
    server = link.Server(s_priv, target=("127.0.0.1", target_port), use_dht=use_dht, gateways=gateways)
    await server.open()
    server.set_devices([("phone", link.pub_of(d_priv))])
    client = link.Client(d_priv, link.pub_of(s_priv), use_dht=use_dht, gateways=gateways)
    await client.open()
    if lossy:
        rnd = random.Random(7)
        for node in (server, client):
            orig = node.sendto

            def flaky(data, a, orig=orig):
                if data[0] == link.T_DATA and rnd.random() < lossy:
                    return
                orig(data, a)
            node.sendto = flaky
    return server, client


def test_link_through_a_gateway_carries_http_both_ways():
    async def go():
        target, tport = await _echo_target()
        ready = asyncio.get_running_loop().create_future()
        gtask = asyncio.ensure_future(gw.serve(0, "127.0.0.1", log=lambda *_: None, ready=ready))
        _, _, gport = await ready
        server, client = await _pair(tport, gateways=["127.0.0.1:%d" % gport])
        server.last_reg = -1e9          # register at once
        await asyncio.sleep(0.3)
        conn = await client.connect(timeout=10)
        assert conn.path[1] == server.port
        port = await client.serve_local()
        body = os.urandom(3 * 1024 * 1024 + 17)
        code, got = await _http(port, "/api/family_share/inbound/push", body)
        assert code == b"200" and got == hashlib.sha256(body).hexdigest().encode()
        code, _ = await _http(port, "/api/auth/me")
        assert code == b"403"
        assert server.status()["links"][0]["label"] == "phone"
        client.close()
        server.close()
        gtask.cancel()
        target.close()
    run(go())


def test_link_survives_packet_loss():
    async def go():
        target, tport = await _echo_target()
        server, client = await _pair(tport, lossy=0.08)
        await client.connect(extra_targets=[("127.0.0.1", server.port)], timeout=10)
        port = await client.serve_local()
        bodies = [os.urandom(700_000 + i) for i in range(3)]
        results = await asyncio.gather(*(_http(port, "/api/family_share/inbound/push", b) for b in bodies))
        for b, (code, got) in zip(bodies, results):
            assert code == b"200" and got == hashlib.sha256(b).hexdigest().encode()
        client.close()
        server.close()
        target.close()
    run(go(), timeout=120)


# -- fake DHT -------------------------------------------------------------------
class FakeNode(asyncio.DatagramProtocol):
    """! @brief A minimal BEP 5 / BEP 44 node: answers get with every other node and
    the stored item, stores verified puts."""

    def __init__(self, swarm, router=False):
        self.id = os.urandom(20)
        self.swarm = swarm
        self.items = {}
        # like router.bittorrent.com: BEP 5 only - find_node answers, anything else is 204
        self.router = router

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        msg = dhtmod.bdecode(data)
        q, a, t = msg[b"q"], msg[b"a"], msg[b"t"]
        r = {"id": self.id}
        others = b"".join(n.id + bytes([127, 0, 0, 1]) + struct.pack("!H", n.port) for n in self.swarm if n is not self)
        if self.router and q != b"find_node":
            self.transport.sendto(dhtmod.bencode({"t": t, "y": "e", "e": [204, "Method Unknown"]}), addr)
            return
        if q == b"find_node":
            r.update(nodes=others)
        elif q == b"get":
            r.update(nodes=others, token=b"tok")
            it = self.items.get(a[b"target"])
            if it:
                r.update(it)
        elif q == b"put":
            salt = a.get(b"salt", b"")
            if a[b"token"] != b"tok" or not dhtmod.verify_item(a[b"k"], salt, a[b"seq"], a[b"v"], a[b"sig"]):
                self.transport.sendto(dhtmod.bencode({"t": t, "y": "e", "e": [206, "bad"]}), addr)
                return
            target = dhtmod.mutable_target(a[b"k"], salt)
            old = self.items.get(target)
            if old is None or old["seq"] < a[b"seq"]:
                self.items[target] = {"v": a[b"v"], "k": a[b"k"], "sig": a[b"sig"], "seq": a[b"seq"]}
        self.transport.sendto(dhtmod.bencode({"t": t, "y": "r", "r": r}), addr)


async def _start_router(loop, swarm):
    """! @brief A BEP 5-only bootstrap router that knows the swarm (not part of it)."""
    r = FakeNode(swarm, router=True)
    tr, _ = await loop.create_datagram_endpoint(lambda: r, local_addr=("127.0.0.1", 0))
    r.port = tr.get_extra_info("sockname")[1]
    return r, tr


def test_found_through_the_dht_alone():
    async def go():
        loop = asyncio.get_running_loop()
        swarm = []
        for _ in range(12):
            n = FakeNode(swarm)
            tr, _ = await loop.create_datagram_endpoint(lambda n=n: n, local_addr=("127.0.0.1", 0))
            n.port = tr.get_extra_info("sockname")[1]
            swarm.append(n)
        router, rtr = await _start_router(loop, swarm)
        boot = ["127.0.0.1:%d" % router.port]
        target, tport = await _echo_target()
        server, client = await _pair(tport, use_dht=True)
        for node in (server, client):
            node.dht = dhtmod.Dht(node.sendto, node.resolve, bootstrap=boot, allow_private=True)
        server.DHT_POLL_EVERY = 0.5
        await asyncio.sleep(1.5)                      # first announce
        assert server.dht_state["stored"] > 0
        conn = await client.connect(timeout=20)
        assert conn.path[1] == server.port
        port = await client.serve_local()
        code, _ = await _http(port, "/api/family_share/inbound/ping")
        assert code == b"200"
        # the router was only an entry point: never kept as a node
        assert all(a[1] != router.port for a, _ in client.dht.good.values())
        client.close()
        server.close()
        target.close()
        rtr.close()
    run(go(), timeout=90)


def test_dht_is_a_light_client_cached_nearest_rate_limit_and_warm_restart(tmp_path):
    """! @brief A repeat get asks only the cached nearest nodes (not a full walk), the
    query budget holds, and a restart reuses the saved id and nodes."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    async def go():
        loop = asyncio.get_running_loop()
        swarm = []
        for _ in range(30):
            n = FakeNode(swarm)
            tr, _ = await loop.create_datagram_endpoint(lambda n=n: n, local_addr=("127.0.0.1", 0))
            n.port = tr.get_extra_info("sockname")[1]
            swarm.append(n)
        class Sink(asyncio.DatagramProtocol):
            to = None

            def datagram_received(self, data, a):
                if self.to is not None:
                    self.to.handle(data, a)
        sink = Sink()
        me, _ = await loop.create_datagram_endpoint(lambda: sink, local_addr=("127.0.0.1", 0))
        state = str(tmp_path / "dht.json")

        async def resolve(h, p):
            return [(h, p)]
        d = dhtmod.Dht(me.sendto, resolve, bootstrap=["127.0.0.1:%d" % swarm[0].port],
                       allow_private=True, state_path=state, qps=200, burst=50)
        sink.to = d
        key = Ed25519PrivateKey.generate()
        assert await d.put(key, b"s", b"hello", 5) > 0
        pub = dhtmod.raw_ed_pub(key)
        before = d.sent
        got = await d.get(pub, b"s")
        assert got == (b"hello", 5)
        assert d.sent - before <= dhtmod.K                       # the cached nearest only
        d.close()                                                  # saves
        d2 = dhtmod.Dht(me.sendto, resolve, bootstrap=[], allow_private=True, state_path=state)
        assert d2.id == d.id and d2.node_count() >= dhtmod.K       # warm: no router needed
        sink.to = d2
        assert await d2.get(pub, b"s") == (b"hello", 5)
        # the budget: 20 queries at 40/s with a burst of 4 take about 0.4 s
        slow = dhtmod.Dht(me.sendto, resolve, bootstrap=[], qps=40, burst=4)
        t0 = loop.time()
        for _ in range(20):
            await slow._take_token()
        assert loop.time() - t0 >= 0.35
        me.close()
    run(go(), timeout=60)


def test_dht_stale_cache_falls_back_to_the_routers():
    """! @brief A cache whose nodes have all gone away (a phone or server back after a
    long sleep) must not end the lookup: the routers are asked, dead nodes dropped."""

    async def go():
        loop = asyncio.get_running_loop()
        swarm = []
        for _ in range(12):
            n = FakeNode(swarm)
            tr, _ = await loop.create_datagram_endpoint(lambda n=n: n, local_addr=("127.0.0.1", 0))
            n.port = tr.get_extra_info("sockname")[1]
            swarm.append(n)

        class Sink(asyncio.DatagramProtocol):
            to = None

            def datagram_received(self, data, a):
                if self.to is not None:
                    self.to.handle(data, a)

        async def resolve(h, p):
            return [(h, p)]
        router, rtr = await _start_router(loop, swarm)
        boot = ["127.0.0.1:%d" % router.port]
        sinks = []
        for _ in range(2):
            sk = Sink()
            tr, _ = await loop.create_datagram_endpoint(lambda sk=sk: sk, local_addr=("127.0.0.1", 0))
            sinks.append((sk, tr))
        writer = dhtmod.Dht(sinks[0][1].sendto, resolve, bootstrap=boot, allow_private=True, qps=200, burst=50)
        sinks[0][0].to = writer
        key = Ed25519PrivateKey.generate()
        assert await writer.put(key, b"s", b"hello", 7) > 0
        # a reader whose cache holds only dead nodes (2*K of them: the routers would not be asked up front)
        reader = dhtmod.Dht(sinks[1][1].sendto, resolve, bootstrap=boot, allow_private=True, qps=200, burst=50)
        sinks[1][0].to = reader
        dead = []
        for _ in range(dhtmod.K * 2):
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind(("127.0.0.1", 0))
            dead.append(s)                          # bound, never answers
            reader.good[os.urandom(20)] = (("127.0.0.1", s.getsockname()[1]), time.monotonic())
        assert await reader.get(dhtmod.raw_ed_pub(key), b"s") == (b"hello", 7)
        gone = {s.getsockname()[1] for s in dead}
        assert sum(a[1] in gone for a, _ in reader.good.values()) < len(dead), "silent nodes are dropped"
        for s in dead:
            s.close()
        for _, tr in sinks:
            tr.close()
        rtr.close()
    run(go(), timeout=90)


# -- the module in the app -------------------------------------------------------
def test_client_config_is_public_and_carries_no_secret(client):
    j = client.get("/api/remote_access/pub/client").get_json()
    assert j["ok"] and isinstance(j["gateways"], list) and isinstance(j["stun"], list)
    assert set(j) == {"ok", "version", "enabled", "gateways", "stun", "dht", "port"}
    assert isinstance(j["port"], int) and j["port"] > 0


def test_family_share_hands_its_key_and_phones_to_the_link(host):
    fs = host.get_service("family_share")
    key = fs["private_key"]()
    assert len(base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))) == 32
    assert isinstance(fs["devices"](), list)


def test_runner_starts_reports_and_stops():
    r = ra.Runner(None)
    cfg = dict(ra.DEFAULTS, remote_access_port=0, remote_access_dht=False, gateways=[], stun=[])
    assert r.start(cfg, _priv(), [("phone", link.pub_of(_priv()))])
    st = r.call(lambda srv: srv.status())
    assert st["devices"] == 1 and st["port"] > 0 and st["links"] == []
    r.stop()
    assert not r.running()


def test_streams_opening_out_of_order_are_all_served():
    class Quiet:
        def sendto(self, *a):
            pass

        def conn_closed(self, c):
            pass
    c = link.Conn(Quiet(), False, b"r" * 8, b"i" * 8, bytes(32), bytes(32), ("127.0.0.1", 9))
    c._on_stream_frame(5, 0, b"GET", False)          # stream 5's first packet beat stream 3's
    c._on_stream_frame(3, 0, b"GET", False)
    assert set(c.streams) == {3, 5}
    c._forget(3)
    c._on_stream_frame(3, 3, b" late copy", False)   # a retransmit for a finished stream
    assert set(c.streams) == {5}


def test_a_paired_phone_reaches_the_inbound_api_through_the_running_link(app, client, host):
    """! @brief Pair a phone in My devices, let the module start the link, and ping the real
    app (served on a port) through it with the phone's own keys and headers."""
    priv = fc.generate_private_key()
    code = fc.make_pairing_code("ra-phone", "", fc.public_key(priv), "phone-secret", "dev-ra-phone")
    j = client.post("/api/family_share/devices/save", json={"name": "ra-phone", "pairing_code": code}).get_json()
    if not j or not j.get("ok"):
        pytest.skip("cannot pair a phone here: %r" % (j,))
    me = fc.parse_pairing_code(client.post("/api/family_share/devices/key", json={"id": j["id"]}).get_json()["pairing_code"])
    web = make_server("127.0.0.1", 0, app.app, threaded=True)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    svc = host.get_service("remote_access")
    try:
        _settle(host, svc, dht=False, port=0, target="127.0.0.1:%d" % web.server_port)
        st = client.get("/api/remote_access/status").get_json()
        assert st["running"] and st["status"]["devices"] >= 1, st
        port = st["status"]["port"]

        async def go():
            dev = link.Client(base64.urlsafe_b64decode(priv + "=="),
                              base64.urlsafe_b64decode(me["pub_key"] + "=="), use_dht=False)
            await dev.open()
            await dev.connect(extra_targets=[("127.0.0.1", port)], timeout=10)
            lport = await dev.serve_local()
            reader, writer = await asyncio.open_connection("127.0.0.1", lport)
            writer.write(("GET /api/family_share/inbound/ping HTTP/1.1\r\nHost: x\r\nConnection: close\r\n"
                          "X-Family-Peer: %s\r\nX-Family-Key: %s\r\n\r\n" % (me["my_name"], me["key_out"])).encode())
            await writer.drain()
            data = await reader.read()
            writer.close()
            dev.close()
            return data
        data = run(go(), timeout=30)
        assert data.startswith(b"HTTP/1.1 200"), data[:200]
        assert b"pub_key" in data
    finally:
        svc["stop"]()
        web.shutdown()
        client.post("/api/family_share/devices/delete", json={"id": j["id"]})


def test_module_off_and_dht_on_by_default_and_settings_live_on_the_module_row(host):
    # the module opens a UDP port: opt-in. Once on, the DHT is on too - it is how a
    # remote pairing code finds the server when no gateway is configured.
    assert ra.MANIFEST["default_enabled"] is False and ra.DEFAULTS["remote_access_dht"] is True
    mine = [f for f in host.settings_fields if f["module_id"] == "remote_access"]
    assert mine and all(f["pane"] == "module" for f in mine)
    assert not [t for t in host.settings_tabs if t.get("module_id") == "remote_access"]


def test_builtin_gateways_follow_the_code_and_extras_add_to_them(client, host, monkeypatch):
    monkeypatch.setattr(ra, "DEFAULT_GATEWAYS", ["builtin.example:7777"])
    old = host.config.get("remote_access_gateways")
    try:
        assert client.post("/api/update_settings", json={"remote_access_gateways": "mine.example:7000"}).get_json()["success"]
        assert host.config["remote_access_gateways"] == "mine.example:7000"            # saved
        got = client.get("/api/remote_access/pub/client").get_json()["gateways"]
        assert got == ["builtin.example:7777", "mine.example:7000"]
        host.set_config("remote_access_builtin_gateways", False, save=False)
        assert client.get("/api/remote_access/pub/client").get_json()["gateways"] == ["mine.example:7000"]
    finally:
        host.set_config("remote_access_builtin_gateways", True, save=False)
        host.set_config("remote_access_gateways", old or "", save=False)


def test_status_is_in_settings_info(client):
    secs = client.get("/api/info").get_json()["sections"]
    assert any(sec["id"] == "remote_access" and sec["rows"] for sec in secs)


# -- family_share between two instances ------------------------------------------
async def _gateway():
    ready = asyncio.get_running_loop().create_future()
    task = asyncio.ensure_future(gw.serve(0, "127.0.0.1", log=lambda *_: None, ready=ready))
    _, _, port = await ready
    return task, "127.0.0.1:%d" % port


def test_two_servers_dial_each_other_at_the_same_time():
    """! @brief Instance A sends to B while B sends to A: two links over one pair of keys,
    found through a gateway, neither side with a public address."""
    async def go():
        ta, pa = await _echo_target()
        tb, pb = await _echo_target()
        gtask, gspec = await _gateway()
        ka, kb = _priv(), _priv()
        a = link.Server(ka, target=("127.0.0.1", pa), use_dht=False, gateways=[gspec])
        b = link.Server(kb, target=("127.0.0.1", pb), use_dht=False, gateways=[gspec])
        for s, name, other in ((a, "mom", kb), (b, "me", ka)):
            await s.open()
            s.set_devices([(name, link.pub_of(other))])
            s.last_reg = -1e9
        await asyncio.sleep(0.3)
        port_ab, port_ba = await asyncio.gather(a.peer_port("mom", link.pub_of(kb), timeout=10),
                                                b.peer_port("me", link.pub_of(ka), timeout=10))
        body = os.urandom(400_000)
        (c1, h1), (c2, h2) = await asyncio.gather(_http(port_ab, "/api/family_share/inbound/push", body),
                                                  _http(port_ba, "/api/family_share/inbound/push", body[::-1]))
        assert c1 == c2 == b"200"
        assert h1 == hashlib.sha256(body).hexdigest().encode()
        assert h2 == hashlib.sha256(body[::-1]).hexdigest().encode()
        assert await a.peer_port("mom", link.pub_of(kb)) == port_ab          # reused, not re-dialled
        assert [o["up"] for o in a.status()["peers_out"]] == [True]
        for x in (a, b):
            x.close()
        for t in (ta, tb):
            t.close()
        gtask.cancel()
    run(go())


def test_an_unreachable_peer_fails_fast_after_the_first_try():
    async def go():
        s = link.Server(_priv(), use_dht=False)
        await s.open()
        nobody = link.pub_of(_priv())
        with pytest.raises(link.LinkError):
            await s.peer_port("ghost", nobody, timeout=1)
        t0 = asyncio.get_running_loop().time()
        with pytest.raises(link.LinkError, match="last try"):
            await s.peer_port("ghost", nobody, timeout=1)
        assert asyncio.get_running_loop().time() - t0 < 0.5
        s.close()
    run(go())


def test_family_share_link_route_reaches_a_peer_without_any_url(app, client, host):
    """! @brief A family peer paired with no URL and route "link": Test reaches it over the
    link (through a gateway), with family_share's own ping and key check."""
    async def boot():
        gtask, gspec = await _gateway()
        return gtask, gspec
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()

    def on_loop(coro, timeout=20):
        return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout)
    gtask, gspec = on_loop(boot())
    fs = host.get_service("family_share")
    my_pub = base64.urlsafe_b64decode(fs["private_key"]() + "==")
    my_pub = link.pub_of(my_pub)
    mom_priv = _priv()
    mom_pub_b64 = base64.urlsafe_b64encode(link.pub_of(mom_priv)).decode().rstrip("=")
    # mom's instance: a link server whose app answers the inbound ping like family_share does
    async def mom_app():
        async def handle(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            body = ('{"ok": true, "name": "mom", "id": "mom-id", "pub_key": "%s"}' % mom_pub_b64).encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n"
                         b"Connection: close\r\n\r\n%s" % (len(body), body))
            await writer.drain()
            writer.close()
        srv = await asyncio.start_server(handle, "127.0.0.1", 0)
        mom = link.Server(mom_priv, target=("127.0.0.1", srv.sockets[0].getsockname()[1]), use_dht=False,
                          gateways=[gspec])
        await mom.open()
        mom.set_devices([("me", my_pub)])
        mom.last_reg = -1e9
        return srv, mom
    web, mom = on_loop(mom_app())
    code = fc.make_pairing_code("mom", "", mom_pub_b64, "mom-secret", "mom-id")
    j = client.post("/api/family_share/peers/save", json={"name": "mom", "pairing_code": code, "route": "link"}).get_json()
    if not j or not j.get("ok"):
        pytest.skip("cannot add a family peer here: %r" % (j,))
    svc = host.get_service("remote_access")
    try:
        _settle(host, svc, dht=False, port=0, gateways=gspec)
        assert svc["running"]()
        r = client.post("/api/family_share/peers/test", json={"id": j["id"]}).get_json()
        assert r["ok"], r
        assert r["peer"]["name"] == "mom" and r["pinned"]
        st = client.get("/api/remote_access/status").get_json()["status"]
        assert any(o["name"] == "mom" and o["up"] for o in st["peers_out"])
    finally:
        host.set_config("remote_access_gateways", "", save=False)
        svc["stop"]()
        client.post("/api/family_share/peers/delete", json={"id": j["id"]})
        loop.call_soon_threadsafe(mom.close)
        loop.call_soon_threadsafe(web.close)
        loop.call_soon_threadsafe(gtask.cancel)



def test_gate_paths_differ_for_devices_and_family_peers():
    up = b"POST /api/upload/session/abc HTTP/1.1\r\n\r\n"
    assert not link.HttpGate(link.GATE_PREFIXES).feed(up) and link.HttpGate(link.GATE_PREFIXES).feed(up) == b""
    g = link.HttpGate(link.DEVICE_PREFIXES)
    assert g.feed(up) == up and not g.refused
    g = link.HttpGate(link.DEVICE_PREFIXES)
    g.feed(b"POST /api/auth/users HTTP/1.1\r\n\r\n")             # not an upload path
    assert g.refused
    g = link.HttpGate(link.DEVICE_PREFIXES)
    g.feed(b"POST /api/uploadx HTTP/1.1\r\n\r\n")                # exact, not a prefix
    assert g.refused


def test_the_uploader_pairs_and_uploads_over_the_link(app, client, host, tmp_path):
    """! @brief upload.py (or the cim-upload executable, $CIM_UPLOAD_BIN) pairs in My devices,
    then uploads a folder to a server whose URL doesn't answer: through the gateway and the
    direct link into the real app, login and chunked path included."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    exe = os.environ.get("CIM_UPLOAD_BIN")
    cmd = [exe] if exe else [sys.executable, os.path.join(root, "upload.py")]
    cfg = str(tmp_path / "link.json")

    def tool(*args):
        r = subprocess.run(cmd + list(args) + ["--link-config", cfg], capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout + r.stderr

    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    gtask, gspec = asyncio.run_coroutine_threadsafe(_gateway(), loop).result(10)
    web = make_server("127.0.0.1", 0, app.app, threaded=True)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    enc = host.get_service("encoding")
    old_prefs = enc.media_prefs()
    enc.set_media_prefs(dict(old_prefs, image={"target": ".jxl", "mode": "none"}))  # no cjxl needed
    svc = host.get_service("remote_access")
    dev_id = None
    try:
        rc, out = tool("--pair", "--name", "nas-uploader")
        assert rc == 0, out
        mine = [ln for ln in out.splitlines() if ln.startswith("fs1.")][0]
        j = client.post("/api/family_share/devices/save", json={"name": "nas-uploader", "pairing_code": mine}).get_json()
        if not j or not j.get("ok"):
            pytest.skip("cannot pair a device here: %r" % (j,))
        dev_id = j["id"]
        theirs = client.post("/api/family_share/devices/key", json={"id": dev_id}).get_json()["pairing_code"]
        rc, out = tool("--pair", theirs)
        assert rc == 0 and "Paired with" in out, out
        _settle(host, svc, dht=False, port=0, gateways=gspec,
                target="127.0.0.1:%d" % web.server_port)
        assert svc["running"]()
        src = tmp_path / "pics"
        src.mkdir()
        for i in range(3):
            (src / ("link-%d.png" % i)).write_bytes(png_bytes(seed=7700 + i))
        rc, out = tool(str(src), "--url", "http://127.0.0.1:9", "--gateway", gspec, "--dest", "via-link",
                       "--mode", "sync", "--chunked", "--workers", "2")
        assert rc == 0, out
        assert "direct link" in out and "Linked to" in out and "destroyed" not in out, out
        for i in range(3):
            assert os.path.exists(os.path.join(host.media_dir, "via-link", "link-%d.png" % i)), out
        # unpaired / --link off: nothing changes
        rc, out = tool(str(src), "--url", "http://127.0.0.1:9", "--link", "off")
        assert rc == 2 and "direct link" not in out
    finally:
        enc.set_media_prefs(old_prefs)
        host.set_config("remote_access_gateways", "", save=False)
        svc["stop"]()
        web.shutdown()
        if dev_id:
            client.post("/api/family_share/devices/delete", json={"id": dev_id})
        loop.call_soon_threadsafe(gtask.cancel)


# -- link hardening ----------------------------------------------------------------
def test_a_replayed_packet_from_elsewhere_does_not_move_the_path():
    async def go():
        target, tport = await _echo_target()
        server, client = await _pair(tport)
        wire = []
        orig = client.sendto
        client.sendto = lambda d, a: (wire.append(bytes(d)), orig(d, a))
        await client.connect(extra_targets=[("127.0.0.1", server.port)], timeout=10)
        port = await client.serve_local()
        code, _ = await _http(port, "/api/family_share/inbound/push", b"hi")
        assert code == b"200"
        sc = next(iter(server.conns.values()))
        real = sc.path
        old = [d for d in wire if d[0] == link.T_DATA][0]
        server.datagram_received(old, ("192.0.2.66", 4444))
        assert sc.path == real
        client.close()
        server.close()
        target.close()
    run(go())


def test_replay_floor_holds_after_old_ranges_are_dropped():
    c = link.Conn.__new__(link.Conn)
    c.recv_ranges, c.rx_floor = [], 0
    for pn in range(2, 200, 2):              # 99 gaps: only 64 ranges are kept
        c._record(pn)
    assert len(c.recv_ranges) == 64 and c.rx_floor > 0
    assert c._seen(2) and c._seen(c.rx_floor)
    for pn in range(3, 200, 2):              # filling the gaps merges ranges below 64 ...
        c._record(pn)
    assert len(c.recv_ranges) < 64
    assert c._seen(2)                        # ... and the dropped ones still count as seen


def test_unpairing_a_device_closes_its_live_link():
    async def go():
        target, tport = await _echo_target()
        server, client = await _pair(tport)
        await client.connect(extra_targets=[("127.0.0.1", server.port)], timeout=10)
        port = await client.serve_local()
        code, _ = await _http(port, "/api/family_share/inbound/push", b"hi")
        assert code == b"200" and len(server.conns) == 1
        server.set_devices([])
        assert not server.conns
        await asyncio.sleep(0.2)
        assert client.conn.closed and client.conn.close_reason == "unpaired"
        client.close()
        server.close()
        target.close()
    run(go())


def test_an_answer_only_counts_from_a_configured_gateway():
    async def go():
        node = link.Client(_priv(), link.pub_of(_priv()), use_dht=False, gateways=["127.0.0.1:7777"])
        await node.open()
        await node.gateway_addrs()
        d = link.Dialer(node, node.dev_priv, node.srv_pub)
        node.dial_tokens[d.keys.token] = d
        ans = (bytes([link.T_ANSWER, link.VER, 1]) + d.keys.token + link.enc_addr(("198.51.100.9", 1))
               + link.enc_addr(("203.0.113.66", 4444)) + link.enc_cands([]))
        node.datagram_received(ans, ("127.0.0.1", 9))
        assert not d.targets and not node.reflexive
        node.datagram_received(ans, ("127.0.0.1", 7777))
        assert ("203.0.113.66", 4444) in d.targets
        node.close()
    run(go())

# -- the whole app over the link (desktop app), proxy headers ----------------------------
def test_full_access_passes_every_path_and_proxy_headers_are_dropped():
    g = link.HttpGate(link.FULL_ACCESS)
    req = (b"GET /api/file/trip..2024.jpg HTTP/1.1\r\nHost: x\r\nX-Forwarded-For: 203.0.113.9\r\n"
           b"X-Forwarded-Proto: https\r\nforwarded: for=1.2.3.4\r\nX-Real-IP: 1.2.3.4\r\nAccept: */*\r\n\r\n")
    out = g.feed(req)
    assert not g.refused
    assert out == b"GET /api/file/trip..2024.jpg HTTP/1.1\r\nHost: x\r\nAccept: */*\r\n\r\n"
    for bad in (b"GET api/list HTTP/1.1\r\n\r\n", b"GET /api/list FTP/1.0\r\n\r\n"):
        g = link.HttpGate(link.FULL_ACCESS)
        g.feed(bad)
        assert g.refused
    # the device gate strips them too: a link client can't claim another address to the
    # app (which believes a proxy on 127.0.0.1, where every link stream arrives)
    g = link.HttpGate(link.DEVICE_PREFIXES)
    out = g.feed(b"POST /api/auth/login HTTP/1.1\r\nX-Forwarded-For: 10.9.9.9\r\nContent-Length: 2\r\n\r\n{}")
    assert not g.refused and b"10.9.9.9" not in out and out.endswith(b"\r\n\r\n{}")


def _device_code(name, app=None, sas=False, pub=None, key=None):
    """! @brief A device's fs1 pairing code, as upload.py / the desktop app make one."""
    body = {"v": 1, "name": name, "url": "", "pub": pub or fc.public_key(fc.generate_private_key()),
            "key": key or fc.b64e(os.urandom(32)), "id": "id-" + name, "peer_name": ""}
    if app:
        body["app"] = app
    if sas:
        body["sas"] = 1
    return "fs1." + fc.b64e(json.dumps(body).encode())


def test_the_desktop_code_gets_the_whole_app_over_the_link(client, host):
    fs = host.get_service("family_share")
    save = lambda body: client.post("/api/family_share/devices/save", json=body).get_json()
    ids = []
    try:
        j = save({"name": "d1", "pairing_code": _device_code("d1", "desktop")})
        assert j["ok"], j
        ids.append(j["id"])
        assert j["peer"]["link_access"] == "full"
        j2 = save({"name": "u1", "pairing_code": _device_code("u1", "upload")})
        ids.append(j2["id"])
        assert j2["peer"]["link_access"] == ""
        assert j2["peer"]["confirmed"] is True, "a code without check words is not held (uploader, as before)"
        rows = {d["name"]: d for d in fs["devices"]()}
        assert rows["d1"]["link_access"] == "full" and rows["u1"]["link_access"] == ""
        # the "Full app" box in My devices turns it off and on
        j = save({"id": ids[0], "name": "d1", "link_access": ""})
        assert j["ok"] and j["peer"]["link_access"] == ""
        j = save({"id": ids[1], "name": "u1", "link_access": "full"})
        assert j["ok"] and j["peer"]["link_access"] == "full"
        j = save({"id": ids[1], "name": "u1"})                      # not sent: kept
        assert j["peer"]["link_access"] == "full"
        assert save({"id": ids[1], "name": "u1", "link_access": "root"})["ok"] is False
    finally:
        for i in ids:
            client.post("/api/family_share/devices/delete", json={"id": i})


def test_remote_access_gives_full_devices_every_path(host, monkeypatch):
    fs = host.get_service("family_share")
    k1, k2 = fc.public_key(fc.generate_private_key()), fc.public_key(fc.generate_private_key())
    monkeypatch.setitem(fs, "devices", lambda: [{"name": "desk", "pub_key": k1, "link_access": "full"},
                                                {"name": "phone", "pub_key": k2, "link_access": ""}])
    monkeypatch.setitem(fs, "peers", lambda: [])
    # devices() is a closure in register(): see what apply() hands the link server
    captured = {}
    monkeypatch.setattr(ra.Runner, "start", lambda self, cfg, priv, devs: captured.setdefault("devs", devs) and False)
    host.get_service("remote_access")["apply"]()
    devs = {d[0]: d[2] for d in captured["devs"]}
    assert devs["desk"] == link.FULL_ACCESS and devs["phone"] == link.DEVICE_PREFIXES


def _lan_ip():
    """! @brief This machine's non-loopback address, or None (only loopback here)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    return None if ip.startswith("127.") else ip


def _drive(d, cond, seconds=90):
    """! @brief Run the window's loop (no screen) until cond() or the time is up."""
    end = time.time() + seconds
    while time.time() < end and not cond():
        d.pump()
        d.tick()
        time.sleep(0.02)
    return cond()


def test_the_desktop_app_pairs_and_works_over_the_link(app, client, host, tmp_path, monkeypatch):
    """! @brief The desktop app's own window code. Signed in directly (at home), Server > Pair
    this app adds it to My devices and keeps the server's code - nothing copied by hand; the
    code gives it the whole app over the link. Then, link set to always and the URL dead, it
    signs in, lists and reads metadata through the gateway and the encrypted link into the real
    app. With "auto", a server that refuses plain HTTP from this machine (the transport module:
    local) is reached over the link by itself."""
    dpg = pytest.importorskip("dearpygui.dearpygui", exc_type=ImportError)
    import desktop.app as desktop_app       # only importable with dearpygui (skipped above)
    from desktop import schema as dschema
    monkeypatch.setattr(desktop_app, "CONFIG_PATH", str(tmp_path / "config.json"))
    lpath = str(tmp_path / "link.json")
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    gtask, gspec = asyncio.run_coroutine_threadsafe(_gateway(), loop).result(10)
    lan = _lan_ip()
    web = make_server("0.0.0.0" if lan else "127.0.0.1", 0, app.app, threaded=True)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    svc = host.get_service("remote_access")
    d = None
    old_policy = host.config.get(tm.POLICY_KEY, "allow")
    try:
        # Remote access running with a gateway first: the server's code carries it
        host.set_config("remote_access_gateways", gspec, save=False)
        _settle(host, svc, dht=False, port=0, gateways=gspec, target="127.0.0.1:%d" % web.server_port)
        client.post("/api/upload", data={"file": (io.BytesIO(png_bytes(seed=8801)), "linkdesk.png"),
                                         "folder": "linkdesk"}, content_type="multipart/form-data")

        # at home: sign in directly, then Server > Pair this app
        d = desktop_app.Desktop(url="http://127.0.0.1:%d" % web.server_port, start_local=False,
                                link="off", link_path=lpath)
        d.build(viewport=False)
        d.start()
        assert _drive(d, lambda: d.client is not None and d.module_ui), d.server.message
        # the window knows the pairing service, not the module offering it
        if not dschema.client_service(d.module_ui, "device_pairing") or svc is None:
            pytest.skip("no device pairing / remote access here")
        d.pair_from_app()
        assert _drive(d, lambda: route.paired(lpath) and dpg.does_item_exist("check_words_win"), 30), \
            "paired from the window, which shows the check words"
        cfg = up.read_link_config(lpath)
        assert cfg["app"] == "desktop" and cfg["device_id"] and gspec in cfg["gateways"], cfg
        dev = client.get("/api/family_share/devices").get_json()["devices"]
        mine = [x for x in dev if x["id"] == cfg["device_id"]][0]
        assert mine["link_access"] == "full" and mine["paired"]
        # held: the window shows four words, the row the same ones, and the key is off the link
        assert dpg.does_item_exist("check_words_win")
        shown = dpg.get_value("check_words_text").lower().split()
        assert mine["confirmed"] is False and mine["words"] == shown == route.words(lpath) and len(shown) == 4
        fs = host.get_service("family_share")
        assert cfg["name"] not in {x["name"] for x in fs["devices"]()}, "a held key never reaches the link"
        assert "check words" in route.status(lpath)
        # confirming over plain HTTP from another machine is refused; from this machine it is taken
        r = client.post("/api/family_share/devices/confirm", json={"id": cfg["device_id"]},
                        environ_base={"REMOTE_ADDR": "192.168.1.77"})
        assert r.status_code == 403 and "HTTPS" in r.get_json()["error"]
        j = client.post("/api/family_share/devices/confirm", json={"id": cfg["device_id"]}).get_json()
        assert j["ok"] and j["peer"]["confirmed"] is True and "words" not in j["peer"]
        assert cfg["name"] in {x["name"] for x in fs["devices"]()}
        d.pair_from_app()                                   # again: the same device, re-keyed, held again
        _drive(d, lambda: False, 2)
        dev2 = client.get("/api/family_share/devices").get_json()["devices"]
        assert len(dev2) == len(dev)
        assert [x for x in dev2 if x["id"] == cfg["device_id"]][0]["confirmed"] is False
        client.post("/api/family_share/devices/confirm", json={"id": cfg["device_id"]})
        d.keep_server = True
        d.shutdown()
        d = None

        # away: the URL is dead, the link always
        d = desktop_app.Desktop(url="http://127.0.0.1:9", start_local=False, link="on", link_path=lpath)
        d.build(viewport=False)
        d.start()
        assert _drive(d, lambda: d.client is not None and d.gallery.entries), d.server.message
        assert d.tunnel is not None and d.server.state == "linked" and d.api_url.startswith("http://127.0.0.1:")
        assert not up.read_link_config(lpath).get("confirm_pending"), "a link came up: the words were confirmed"
        listing = d.client.get("/api/list", folder="linkdesk")       # not on the phone/uploader list
        assert any("linkdesk" in e.get("filename", "") for e in listing["files"]), listing
        meta = d.client.post("/api/metadata", {"action": "read", "filename": listing["files"][0]["filename"]})
        assert meta["success"]
        d.keep_server = True
        d.shutdown()
        d = None

        if lan:
            # auto + a server refusing plain HTTP from this machine's LAN address: the link.
            # (Its own addresses count as local; here the LAN address stands in for another machine.)
            monkeypatch.setattr(tm, "own_addresses", lambda: frozenset())
            host.set_config(tm.POLICY_KEY, "local", save=False)
            url = "http://%s:%d" % (lan, web.server_port)
            assert up.transport_policy(url)["accepted"] is False
            base, tunnel, err = route.open_route(url, "auto", lpath)
            try:
                assert not err and tunnel is not None and base.startswith("http://127.0.0.1:"), err
                assert up.transport_policy(base)["accepted"] is True     # over the link: local
            finally:
                if tunnel is not None:
                    tunnel.close()
            # unpaired, the refusal says how to connect
            base, tunnel, err = route.open_route(url, "auto", str(tmp_path / "none.json"))
            assert tunnel is None and "refuses plain HTTP" in err and "pair" in err
    finally:
        host.config[tm.POLICY_KEY] = old_policy
        if d is not None:
            d.keep_server = True
            d.shutdown()
        host.set_config("remote_access_gateways", "", save=False)
        svc["stop"]()
        web.shutdown()
        cfg = up.read_link_config(lpath)
        if cfg.get("device_id"):
            client.post("/api/family_share/devices/delete", json={"id": cfg["device_id"]})
        loop.call_soon_threadsafe(gtask.cancel)


def test_a_key_with_check_words_is_held_until_they_are_confirmed(client, host):
    """! @brief A code that says its app shows check words: the server holds the key - not on the
    link, refused by the device API even with the right secret - and shows the same words as the
    app on the row, until "They match" over a protected connection."""
    priv = fc.generate_private_key()
    pub, secret = fc.public_key(priv), fc.b64e(os.urandom(32))
    j = client.post("/api/family_share/devices/save", json={
        "name": "held1", "pairing_code": _device_code("held1", "desktop", sas=True, pub=pub, key=secret)}).get_json()
    assert j["ok"], j
    pid = j["id"]
    try:
        row = j["peer"]
        server_pub = client.post("/api/family_share/devices/key", json={"id": pid}).get_json()["pairing_code"]
        srv = up.parse_pairing_code(server_pub)
        assert row["confirmed"] is False and row["words"] == up.check_words(srv["pub"], pub)
        assert not row["enabled"], "a held device is off, not just held"
        j2 = client.post("/api/family_share/devices/save", json={"id": pid, "name": "held1", "enabled": True}).get_json()
        assert j2["ok"] and not j2["peer"]["enabled"], "and can't be switched on before the words match"
        assert "held1" not in {x["name"] for x in host.get_service("family_share")["devices"]()}
        key_in = host.db().execute("SELECT key_in FROM fs_peers WHERE id=?", (pid,)).fetchone()["key_in"]
        hdr = {"X-Family-Peer": "held1", "X-Family-Key": key_in}
        assert client.get("/api/family_share/inbound/caps", headers=hdr).status_code in (401, 403)
        r = client.post("/api/family_share/devices/confirm", json={"id": pid},
                        environ_base={"REMOTE_ADDR": "10.0.0.9"})
        assert r.status_code == 403
        c = client.post("/api/family_share/devices/confirm", json={"id": pid}).get_json()
        assert c["ok"] and c["peer"]["enabled"], "confirming switches it on"
        assert "held1" in {x["name"] for x in host.get_service("family_share")["devices"]()}
        assert client.get("/api/family_share/inbound/caps", headers=hdr).status_code == 200
    finally:
        client.post("/api/family_share/devices/delete", json={"id": pid})

def test_confirm_through_an_untrusted_proxy_names_it(client, host):
    """! @brief HTTPS through a reverse proxy left out of Trusted proxies reaches the app as
    plain HTTP from the proxy: "They match" is still refused (its forwarded headers can't be
    believed), but the answer names the proxy to add instead of telling an HTTPS user to
    use HTTPS. A trusted proxy's HTTPS passes."""
    if host.get_service("transport") is None:
        pytest.skip("transport module off")
    priv = fc.generate_private_key()
    pub, secret = fc.public_key(priv), fc.b64e(os.urandom(32))
    j = client.post("/api/family_share/devices/save", json={
        "name": "held2", "pairing_code": _device_code("held2", "desktop", sas=True, pub=pub, key=secret)}).get_json()
    pid = j["id"]
    via = {"REMOTE_ADDR": "172.18.0.5"}
    https = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "10.0.0.9"}
    before = host.config.get("trusted_proxies")
    try:
        r = client.post("/api/family_share/devices/confirm", json={"id": pid}, environ_base=via, headers=https)
        e = r.get_json()
        assert r.status_code == 403 and "172.18.0.5" in e["error"]
        assert e["untrusted_proxy"] == "172.18.0.5" and e["can_trust"] is True
        # one click: the admin trusts the proxy their own request came through - not any address
        d = client.post("/api/transport/trust_proxy", json={}).get_json()
        assert d["ok"] and d["proxy"] is None, "came direct: nothing to trust, nothing to report"
        t = client.post("/api/transport/trust_proxy", json={"proxy": "6.6.6.6"}, environ_base=via, headers=https)
        assert t.get_json()["ok"] and "172.18.0.5" in t.get_json()["trusted_proxies"]
        assert "6.6.6.6" not in t.get_json()["trusted_proxies"]
        r = client.post("/api/family_share/devices/confirm", json={"id": pid}, environ_base=via, headers=https)
        assert r.get_json()["ok"], r.get_json()
    finally:
        host.set_config("trusted_proxies", before, save=False)
        client.post("/api/family_share/devices/delete", json={"id": pid})

def test_a_known_address_is_dialled_before_anything_else(monkeypatch):
    """! @brief With the server's address given, the link comes up without STUN, a gateway or the
    DHT being asked; only when it does not answer are they."""
    async def go():
        target, tport = await _echo_target()
        server, client = await _pair(tport, use_dht=True)
        asked = []

        async def stun():
            asked.append("stun")

        async def gateways():
            asked.append("gateways")
            return {}
        client.stun_once, client.gateway_addrs = stun, gateways
        await client.connect(extra_targets=[("127.0.0.1", server.port)], timeout=10)
        assert not asked and "given" in client.path_note
        client.close()
        # nobody there: now the others are asked
        lost = link.Client(_priv(), link.pub_of(_priv()), use_dht=False)
        await lost.open()
        lost.stun_once, lost.gateway_addrs = stun, gateways
        monkeypatch.setattr(link.Dialer, "DIRECT_FIRST", 0.3)
        with pytest.raises(link.LinkError):
            await lost.connect(extra_targets=[("127.0.0.1", 9)], timeout=1)
        assert asked == ["stun", "gateways"]
        lost.close()
        server.close()
        target.close()
    run(go())


# -- the link inside requests to the server's own URL (sealed.py) ------------------------
def _sealed_server(app, devices):
    """! @brief `app` behind sealed.Sealed on a local port that records what crosses the wire."""
    priv = _priv()
    wire = []

    class Tap:
        def __init__(self, src):
            self.src = src

        def read(self, n=-1):
            data = self.src.read(n)
            wire.append(data)
            return data
    box = {"sealed": sealed.Sealed(app, link.SEALED_PREFIX, lambda: priv, lambda: devices)}

    def outer(environ, start_response):
        environ["wsgi.input"] = Tap(environ["wsgi.input"])
        for part in box["sealed"](environ, start_response):
            wire.append(part)
            yield part
    web = make_server("127.0.0.1", 0, outer, threaded=True)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    return priv, web, wire, box


def test_sealed_requests_carry_everything_and_show_nothing():
    """! @brief Bodies both ways, headers, cookies, HEAD and streamed answers pass whole; the wire
    holds none of it; the app inside sees this machine and no proxy header; paths stay gated."""
    seen = {}

    def app(environ, start_response):
        body = environ["wsgi.input"].read()
        seen.update(environ, body=body)
        if environ["PATH_INFO"] == "/stream":
            start_response("200 OK", [("Content-Type", "text/plain")])
            return (b"part%d" % i for i in range(3))
        start_response("201 Created", [("Content-Length", str(len(body))), ("Set-Cookie", "a=1"),
                                       ("Set-Cookie", "b=2")])
        return [] if environ["REQUEST_METHOD"] == "HEAD" else [body]
    dev, devices = _priv(), []
    devices.append(("desk", link.pub_of(dev), link.FULL_ACCESS))
    priv, web, wire, box = _sealed_server(app, devices)
    t = link.SealedTunnel("http://127.0.0.1:%d" % web.server_port, dev, link.pub_of(priv))
    try:
        base = t.start()
        big = b"top secret " * 40000                       # several frames
        req = urllib.request.Request(base + "/caf%C3%A9/a%20b?q=1&r=%2F", data=big, headers={
            "X-Forwarded-For": "1.2.3.4", "Cookie": "cim_session=tok", "X-CSRF-Token": "c"})
        with urllib.request.urlopen(req, timeout=20) as r:
            assert r.status == 201 and r.read() == big and r.headers.get_all("Set-Cookie") == ["a=1", "b=2"]
        assert seen["PATH_INFO"].encode("latin-1").decode() == "/caf\u00e9/a b" and seen["QUERY_STRING"] == "q=1&r=%2F"
        assert seen["REMOTE_ADDR"] == "127.0.0.1" and "HTTP_X_FORWARDED_FOR" not in seen
        assert seen["HTTP_COOKIE"] == "cim_session=tok" and seen["HTTP_X_CSRF_TOKEN"] == "c"
        assert urllib.request.urlopen(base + "/stream", timeout=20).read() == b"part0part1part2"
        assert urllib.request.urlopen(urllib.request.Request(base + "/x", method="HEAD"), timeout=20).status == 201
        on_wire = b"".join(wire)
        assert b"secret" not in on_wire and b"cim_session" not in on_wire and b"part1" not in on_wire

        # the server restarts: its sessions are gone, the app never notices
        box["sealed"] = sealed.Sealed(app, link.SEALED_PREFIX, lambda: priv, lambda: devices)
        with urllib.request.urlopen(base + "/again", data=b"once", timeout=20) as r:
            assert r.read() == b"once"
        # a phone's key reaches a phone's paths only; a removed one nothing at all
        devices[:] = [("desk", link.pub_of(dev), link.DEVICE_PREFIXES)]
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/api/settings", timeout=20)
        assert e.value.code == 403
        devices[:] = []
        with pytest.raises(OSError):
            urllib.request.urlopen(base + "/api/sections", timeout=20)
        with pytest.raises(link.LinkRefused):
            link.SealedTunnel(t.url, dev, link.pub_of(priv)).start()
    finally:
        t.close()
        web.shutdown()


def test_sealed_requests_cannot_be_replayed_altered_or_cut():
    ran = []

    def app(environ, start_response):
        ran.append(environ["PATH_INFO"])
        start_response("200 OK", [])
        return [b"ok"]
    dev, priv = _priv(), _priv()
    s = sealed.Sealed(app, link.SEALED_PREFIX, lambda: priv, lambda: [("d", link.pub_of(dev), link.FULL_ACCESS)])

    def post(step, body):
        out = []
        data = b"".join(s({"REQUEST_METHOD": "POST", "PATH_INFO": link.SEALED_PREFIX + step, "CONTENT_LENGTH": str(len(body)),
                           "wsgi.input": io.BytesIO(body)}, lambda st, h: out.append(st[:3])))
        return out[0], data
    h = link.Hello(dev, link.pub_of(priv), link.PairKeys(dev, link.pub_of(priv), link.pub_of(priv)).token)
    code, welcome = post("hello", h.packet)
    assert code == "200" and post("hello", h.packet) == ("200", welcome) and len(s.sessions) == 1
    sid, k_out, k_in = h.finish(welcome)

    def packet(n, path="/a"):
        hdr = sid + struct.pack("!Q", n)
        return hdr + b"".join(link.seal_frames(k_out, hdr, [json.dumps(
            {"method": "POST", "path": path, "headers": []}).encode(), b"body"]))
    good = packet(0)
    assert post("req", good)[0] == "200" and ran == ["/a"]
    assert post("req", good)[0] == "400", "replayed"
    p = packet(1)
    assert post("req", p[:8] + struct.pack("!Q", 9) + p[16:])[0] == "400", "another number"
    assert post("req", p[:-21])[0] == "400", "its last frame cut"
    flipped = bytearray(packet(2))
    flipped[40] ^= 1
    assert post("req", bytes(flipped))[0] == "400"
    assert post("req", os.urandom(8) + p[8:])[0] == "410"
    assert ran == ["/a"], "none of them ran"
    assert s.guard.snapshot()[0]["attempts"] == 2, "the altered ones, not the cut or repeated one"
    stranger = _priv()
    h = link.Hello(stranger, link.pub_of(priv), link.PairKeys(stranger, link.pub_of(priv), link.pub_of(priv)).token)
    assert post("hello", h.packet)[0] == "403"


def test_the_desktop_goes_through_the_url_without_udp_or_the_dht(app, host, client, tmp_path, monkeypatch):
    """! @brief A paired desktop app and the real app: the URL answers, so the link is inside it
    (no UDP tunnel is even made), the sign-in and every path work, and a key whose check words are
    not confirmed is told so at once."""
    web = make_server("127.0.0.1", 0, app.app, threaded=True)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    svc = host.get_service("remote_access")
    lpath = str(tmp_path / "link.json")
    url = "http://127.0.0.1:%d" % web.server_port
    j = client.post("/api/family_share/devices/save", json={"name": "sealdesk", "pairing_code": route.own_code(lpath)}).get_json()
    assert j["ok"], j
    try:
        code = client.post("/api/family_share/devices/key", json={"id": j["id"]}).get_json()["pairing_code"]
        route.take_code(lpath, code)

        def no_udp(*a, **k):
            raise AssertionError("UDP link used")
        monkeypatch.setattr(up, "LinkTunnel", no_udp)
        svc["devices_changed"]()
        began = time.time()
        base, tunnel, err = route.open_route(url, "on", lpath)
        assert tunnel is None and "does not let this app in" in err and "check words" in err
        assert time.time() - began < 5
        assert client.post("/api/family_share/devices/confirm", json={"id": j["id"]}).get_json()["ok"]
        base, tunnel, err = route.open_route(url, "on", lpath)
        assert not err and tunnel is not None and base != url, err
        try:
            from desktop.client import Client
            c = Client(base)
            c.connect()
            assert c.get("/api/list")["files"] is not None and c.get("/api/desktop_code").get("files") is not None
        finally:
            tunnel.close()
    finally:
        client.post("/api/family_share/devices/delete", json={"id": j["id"]})
        svc["stop"]()
        web.shutdown()


def test_dht_keeps_a_long_list_and_survives_being_offline(tmp_path):
    """! @brief One lookup fills the saved list with nodes only heard of too, saves it at once, and
    a lookup nobody answers (no network) loses none of it."""
    async def go():
        loop = asyncio.get_running_loop()
        path = str(tmp_path / "dht.json")
        heard = b"".join(os.urandom(20) + socket.inet_aton("127.1.%d.%d" % (i // 200, i % 200 + 1))
                         + struct.pack("!H", 7000) for i in range(300))

        class Net(asyncio.DatagramProtocol):            # one of K nodes next to the target
            def __init__(self, nid):
                self.nid = nid

            def connection_made(self, tr):
                self.tr = tr

            def datagram_received(self, data, a):
                m = dhtmod.bdecode(data)
                self.tr.sendto(dhtmod.bencode({"t": m[b"t"], "y": "r", "r": {"id": self.nid, "nodes": heard}}), a)

        class Sink(asyncio.DatagramProtocol):
            to = None

            def datagram_received(self, data, a):
                self.to.handle(data, a)
        ids = [b"t" * 19 + bytes([i]) for i in range(dhtmod.K)]
        nets = [(await loop.create_datagram_endpoint(lambda n=n: Net(n), local_addr=("127.0.0.1", 0)))[0] for n in ids]
        me, sink = await loop.create_datagram_endpoint(Sink, local_addr=("127.0.0.1", 0))
        monkey = dhtmod.QUERY_TIMEOUT
        dhtmod.QUERY_TIMEOUT = 0.05
        try:
            async def resolve(h, p):
                return []
            d = sink.to = dhtmod.Dht(me.sendto, resolve, allow_private=True, state_path=path, qps=5000, burst=500)
            for nid, net in zip(ids, nets):
                d.good[nid] = (net.get_extra_info("sockname"), time.monotonic())
            await d.lookup(b"t" * 20)
            with open(path) as f:
                assert len(json.load(f)["nodes"]) == dhtmod.KEEP_NODES, "saved by the lookup, not only on close"
            off = dhtmod.Dht(lambda data, a: None, resolve, allow_private=True, state_path=path, qps=5000, burst=500)
            assert off.id == d.id and off.node_count() == dhtmod.KEEP_NODES
            assert await off.lookup(b"t" * 20) == [] and off.node_count() == dhtmod.KEEP_NODES
        finally:
            dhtmod.QUERY_TIMEOUT = monkey
        for net in nets:
            net.close()
        me.close()
    run(go())


# -- several servers on one network ----------------------------------------------
@pytest.mark.parametrize("way", ["dht", "gateway"])
def test_servers_on_one_network_are_told_apart(way):
    """! @brief Two servers share a network, a DHT and a gateway, and a phone is paired with both:
    each dial finds its own server, and one handed the other server's address never links to it."""
    async def go():
        loop = asyncio.get_running_loop()
        swarm, gtask, gws, opened = [], None, [], []
        if way == "dht":
            for _ in range(12):
                n = FakeNode(swarm)
                tr, _ = await loop.create_datagram_endpoint(lambda n=n: n, local_addr=("127.0.0.1", 0))
                n.port = tr.get_extra_info("sockname")[1]
                swarm.append(n)
                opened.append(tr)
            router, rtr = await _start_router(loop, swarm)
            opened.append(rtr)
        else:
            gtask, gspec = await _gateway()
            gws = [gspec]

        async def up_(node):
            await node.open()
            if way == "dht":
                node.dht = dhtmod.Dht(node.sendto, node.resolve, bootstrap=["127.0.0.1:%d" % router.port],
                                      allow_private=True, qps=200, burst=200)
            opened.append(node)
            return node
        phone, keys = _priv(), [_priv(), _priv()]
        servers = []
        for k in keys:
            s = await up_(link.Server(k, use_dht=way == "dht", gateways=gws))
            s.DHT_POLL_EVERY = 0.5
            s.set_devices([("phone", link.pub_of(phone))])
            servers.append(s)
        await asyncio.sleep(1.5)
        # nothing either one publishes is under a name of the other's
        a, b = (next(iter(s.pairs.values())).keys for s in servers)
        assert a.token != b.token and a.box != b.box and a.srv_salt != b.srv_salt
        assert link.raw_pub(a.srv_key.public_key()) != link.raw_pub(b.srv_key.public_key())
        for mine, other in ((0, 1), (1, 0)):
            c = await up_(link.Client(phone, link.pub_of(keys[mine]), use_dht=way == "dht", gateways=gws))
            # the other server's address first, as a stale address or a shared LAN would give it
            conn = await c.connect(extra_targets=[("127.0.0.1", servers[other].port)], timeout=20)
            assert conn.path[1] == servers[mine].port
            assert [x.sid_local for x in servers[mine].conns.values()] == [conn.sid_remote]
            assert not any(x.path[1] == c.port for x in servers[other].conns.values())
            c.close()
            servers[mine].conns.clear()
        # paired with the first only: the second refuses it and never answers
        servers[1].set_devices([("someone else", link.pub_of(_priv()))])
        c = await up_(link.Client(phone, link.pub_of(keys[0]), use_dht=False))
        with pytest.raises(link.LinkError):
            await c.connect(extra_targets=[("127.0.0.1", servers[1].port)], timeout=1)
        assert not servers[1].conns
        for x in opened:
            x.close()
        if gtask is not None:
            gtask.cancel()
    run(go(), timeout=90)


# -- failed attempts --------------------------------------------------------------
class Lines:
    """! @brief A logger that keeps its lines."""

    def __init__(self):
        self.all = []

    def info(self, text):
        self.all.append(text)
    warning = error = info

    def has(self, *parts):
        return any(all(p in ln for p in parts) for ln in self.all)


def test_a_brute_forcer_is_held_and_a_paired_phone_still_gets_in():
    async def go():
        log, alerts = Lines(), []
        guard = guardmod.Guard(log, lambda kind, info: alerts.append((kind, info)))
        s_priv, phone = _priv(), _priv()
        server = link.Server(s_priv, use_dht=False, guard=guard, log=log)
        await server.open()
        server.set_devices([("phone", link.pub_of(phone))])
        token = next(iter(server.pairs))
        at = ("127.0.0.1", 40001)
        first = link.Hello(_priv(), link.pub_of(s_priv), token).packet
        for _ in range(50):                          # one dial, repeated: one attempt
            server.datagram_received(first, at)
        assert guard.snapshot()[0]["attempts"] == 1 and not alerts
        # it knows the phone's token (seen on the wire) but not its key
        for _ in range(guardmod.LIMIT - 1):
            server.datagram_received(link.Hello(_priv(), link.pub_of(s_priv), token).packet, at)
        assert [k for k, _ in alerts] == ["source"] and guard.snapshot()[0]["held_until"]
        assert log.has("phone", "127.0.0.1 port 40001", "direct", "attempt 1 of 10") and log.has("held for 60 min")
        # unknown devices from there are dropped unread
        server.datagram_received(link.Hello(_priv(), link.pub_of(s_priv), os.urandom(16)).packet, at)
        assert guard.snapshot()[0]["dropped"] == 1 and not server.conns
        # the phone itself, at that same address, links
        client = link.Client(phone, link.pub_of(s_priv), use_dht=False)
        await client.open()
        await client.connect(extra_targets=[("127.0.0.1", server.port)], timeout=10)
        assert log.has("link up with phone", link.fingerprint(link.pub_of(phone)), "(direct)")
        # until the admin blocks the address: the live link closes, and nothing is answered
        guard.set_blocked("127.0.0.1")
        server.drop_blocked()
        assert not server.conns
        again = link.Client(phone, link.pub_of(s_priv), use_dht=False)
        await again.open()
        with pytest.raises(link.LinkError):
            await again.connect(extra_targets=[("127.0.0.1", server.port)], timeout=1)
        for n in (client, again, server):
            n.close()
    run(go())


def test_a_wrong_clock_and_forged_packets_are_told_apart(monkeypatch):
    async def go():
        log = Lines()
        guard = guardmod.Guard(log)
        s_priv, phone = _priv(), _priv()
        server = link.Server(s_priv, use_dht=False, guard=guard, log=log)
        await server.open()
        server.set_devices([("phone", link.pub_of(phone))])
        token, now = next(iter(server.pairs)), time.time()
        with monkeypatch.context() as m:
            m.setattr(link.time, "time", lambda: now - 3600)
            late = [link.Hello(phone, link.pub_of(s_priv), token).packet for _ in range(guardmod.LIMIT + 5)]
        for p in late:
            server.datagram_received(p, ("192.0.2.1", 1))
        assert log.has("phone", "clock is -60 min off") and guard.snapshot()[0]["held_until"] is None
        client = link.Client(phone, link.pub_of(s_priv), use_dht=False)
        await client.open()
        await client.connect(extra_targets=[("127.0.0.1", server.port)], timeout=10)
        sid = next(iter(server.conns))
        for i in range(guardmod.LIMIT):
            server.datagram_received(bytes([link.T_DATA]) + sid + os.urandom(60), ("192.0.2.2", 1))
        assert next(s for s in guard.snapshot() if s["address"] == "192.0.2.2")["held_until"]
        assert len(server.conns) == 1, "the link they were aimed at lives on"
        client.close()
        server.close()
    run(go())


def test_sealed_attempts_count_by_the_real_client():
    dev, priv = _priv(), _priv()
    guard = guardmod.Guard()
    s = sealed.Sealed(None, link.SEALED_PREFIX, lambda: priv, lambda: [("d", link.pub_of(dev), link.FULL_ACCESS)],
                      guard, lambda e: tm.client_ip(e, tm.parse_networks("127.0.0.1")))
    token = link.PairKeys(dev, link.pub_of(priv), link.pub_of(priv)).token

    def hello(key, tok, client):
        out, body = [], link.Hello(key, link.pub_of(priv), tok).packet
        list(s({"REQUEST_METHOD": "POST", "PATH_INFO": link.SEALED_PREFIX + "hello", "CONTENT_LENGTH": str(len(body)),
                "wsgi.input": io.BytesIO(body), "REMOTE_ADDR": "127.0.0.1",
                "HTTP_X_FORWARDED_FOR": "10.9.9.9, " + client}, lambda st, h: out.append(st[:3])))
        return out[0]
    for _ in range(guardmod.LIMIT):
        assert hello(_priv(), token, "203.0.113.7") == "400"
    row, = guard.snapshot()
    assert row["address"] == "203.0.113.7" and row["held_until"] and row["how"] == "URL" and row["who"] == "d"
    assert hello(dev, token, "203.0.113.7") == "200", "the paired app behind the same address"
    assert hello(_priv(), token, "203.0.113.7") == "429" and hello(dev, token, "198.51.100.1") == "200"
    guard.set_blocked("203.0.113.0/24")
    assert hello(dev, token, "203.0.113.7") == "403" and hello(dev, token, "198.51.100.1") == "200"


def test_blocking_from_settings_and_the_admin_notice(app, host, client):
    svc_guard = next(c.cell_contents for c in host.get_service("remote_access")["apply"].__closure__
                     if isinstance(c.cell_contents, guardmod.Guard))
    before = host.config.get("remote_access_blocked") or ""
    try:
        r = client.post("/api/remote_access/block", json={"address": "203.0.113.9/24"}).get_json()
        assert r["success"] and svc_guard.barred("203.0.113.77") and "203.0.113.0/24" in r["message"]
        for bad in ("127.0.0.1", "0.0.0.0/0", "nope", "", "1.1.1.1 2.2.2.2"):
            assert client.post("/api/remote_access/block", json={"address": bad}).status_code == 400, bad
        for i in range(guardmod.LIMIT):
            svc_guard.fail(("198.51.100.9", 5), "DHT", "unknown device aa", "not paired", b"%d" % i)
        j = client.get("/api/remote_access/attempts").get_json()
        cells = {row["cells"][0]: row for row in j["view"]["table"]["rows"]}
        assert cells["203.0.113.0/24"]["tone"] == "danger" and len(cells["198.51.100.9"]["actions"]) == 2
        for _ in range(50):
            got = [n for n in client.get("/api/notifications").get_json().get("items", [])
                   if "198.51.100.9" in n["title"]]
            if got:
                break
            time.sleep(0.1)
        assert got and got[0]["level"] == "warn" and "same device" in got[0]["body"] and "{" not in got[0]["body"]
        assert client.post("/api/remote_access/unblock", json={"address": "203.0.113.0/24"}).get_json()["success"]
        assert client.post("/api/remote_access/unblock", json={"address": "198.51.100.9"}).get_json()["success"]
        assert not svc_guard.barred("203.0.113.77")
        assert "198.51.100.9" not in [s["address"] for s in svc_guard.snapshot()]
    finally:
        host.set_config("remote_access_blocked", before)


def test_guard_forgets_groups_ipv6_and_notices_a_spread_out_attack():
    now, alerts, log = [1e6], [], Lines()
    g = guardmod.Guard(log, lambda k, i: alerts.append(k), clock=lambda: now[0])
    for i in range(guardmod.LIMIT):                       # a new address of one /64 every time
        g.fail(("2001:db8::%x" % (i + 1), 1), "direct", "x", "y", b"%d" % i)
    assert not g.allow("2001:db8::ffff", False) and g.allow("2001:db8:0:1::1", False)
    assert g.allow("2001:db8::ffff", True) and not g.allow("2001:db8::ffff", True), "a paired one, once per second"
    now[0] += guardmod.HOLD + 1
    assert g.allow("2001:db8::ffff", False)
    for i in range(guardmod.LIMIT * 2):                   # slower than the window: never held
        now[0] += guardmod.WINDOW / (guardmod.LIMIT - 2)
        g.fail(("192.0.2.1", 1), "direct", "x", "y", b"s%d" % i)
    assert g.allow("192.0.2.1", False) and alerts == ["source"]
    del log.all[:]
    for i in range(guardmod.MAX_SOURCES + 200):
        g.fail(("10.0.%d.%d" % (i // 250, i % 250), 1), "direct", "x", "y", b"f")
    assert alerts == ["source", "flood"]
    assert len(g.sources) == guardmod.MAX_SOURCES and len(log.all) < guardmod.LINES_PER_MINUTE + 20