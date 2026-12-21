"""! @file
@brief The encrypted link carried inside requests to the server's own URL: the server end
(link.SealedTunnel is the app's).

The direct way in for a paired app whose URL works: no UDP port, gateway or DHT. Over HTTPS it
is a second layer under TLS, so a proxy that ends the TLS sees only ciphertext; over plain HTTP
it is the encryption. Keys and handshake are the UDP link's (pinned X25519 keys, HELLO /
WELCOME), so only a paired and confirmed key gets a session.

  POST <prefix>hello  a HELLO packet -> the WELCOME packet. 403 {"sealed": "refused"}: this key
                      is not paired, or its check words are not confirmed.
  POST <prefix>req    sid(8) n(8) frames -> frames, the same request number n. 410 {"sealed":
                      "unknown"}: no such session (the server restarted) - nothing was run, the
                      app shakes hands again.

Frames are link.seal_frames': the first is the JSON head (method, path, headers / status,
headers), the rest the body, the last one marked, so nothing can be cut, reordered or replayed.

A WSGI wrapper around the whole app, not a route: the request inside runs on this very thread
as if it had arrived at 127.0.0.1, which is how the UDP link delivers it, behind the same path
gate and the same sign-in.
"""

import json
import os
import tempfile
import threading
import urllib.parse
from collections import OrderedDict

from werkzeug.wsgi import ClosingIterator

from . import link
from .guard import Guard

MAX_SESSIONS = 1024
REPLAY_WINDOW = 4096
SPOOL_MEMORY = 8 << 20
_DROP = link.HOP | {h.decode() for h in link.STRIP_HEADERS}


class Session:
    """! @brief One app's keys, and which request numbers it has used."""

    def __init__(self, pub, k_in, k_out):
        self.pub, self.k_in, self.k_out = pub, k_in, k_out
        self.top, self.seen, self.lock = -1, set(), threading.Lock()

    def fresh(self, n):
        """! @brief True the first time `n` comes (one too old to remember counts as used)."""
        with self.lock:
            if n in self.seen or n <= self.top - REPLAY_WINDOW:
                return False
            self.seen.add(n)
            if n > self.top:
                self.top = n
                if len(self.seen) > 2 * REPLAY_WINDOW:
                    self.seen = {x for x in self.seen if x > n - REPLAY_WINDOW}
            return True


class Sealed:
    """! @brief WSGI wrapper: answers `prefix`, passes everything else to `app`.
    @param private_key  fn() -> this server's raw key, or None.
    @param devices      fn() -> [(name, raw public key, allowed paths)] let in right now.
    @param guard        counts and holds the addresses that fail (guard.py).
    @param client       fn(environ) -> the client's address (behind a trusted proxy, its client)."""

    def __init__(self, app, prefix, private_key, devices, guard=None,
                 client=lambda environ: environ.get("REMOTE_ADDR", "")):
        self.app, self.prefix = app, prefix
        self.guard, self.client = guard or Guard(), client
        self.private_key, self.devices = private_key, devices
        self.sessions = OrderedDict()      # sid -> Session, the least recently used first
        self.hellos = OrderedDict()        # a hello's ephemeral key -> the answer it got
        self.tokens = (None, {})           # (the devices it was made for, token -> public key)
        self.lock = threading.Lock()

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "")
        if not path.startswith(self.prefix):
            return self.app(environ, start_response)
        step = path[len(self.prefix):]
        if environ.get("REQUEST_METHOD") != "POST" or step not in ("hello", "req"):
            return _say(start_response, "404 Not Found", "nothing")
        if self.guard.barred(self.client(environ)):
            return _say(start_response, "403 Forbidden", "refused")
        try:
            return (self.hello if step == "hello" else self.request)(environ, start_response)
        except link.LinkError:
            return _say(start_response, "400 Bad Request", "bad")

    def _paired(self, token):
        """! @brief The public key whose pair token this is, while it is let in; else None."""
        devs = self.devices()
        made_for, tokens = self.tokens
        if made_for != devs:
            priv, tokens = self.private_key(), {}
            if priv is not None:
                mine = link.pub_of(priv)
                for d in devs:
                    try:
                        tokens[link.PairKeys(priv, d[1], mine).token] = d[1]
                    except Exception:
                        continue               # a broken key pairs with nobody
            self.tokens = (list(devs), tokens)
        return tokens.get(token)

    def _name(self, pub):
        return next((d[0] for d in self.devices() if d[1] == pub), "a device")

    def hello(self, environ, start_response):
        data = environ["wsgi.input"].read(min(1024, int(environ.get("CONTENT_LENGTH") or 0)))
        if len(data) < link.HELLO_MIN or data[0] != link.T_HELLO or data[1] != link.VER:
            raise link.LinkError("not a hello")
        ip, pub = self.client(environ), self._paired(data[10:26])
        if pub is None:
            if self.guard.allow(ip, False):
                self.guard.fail((ip, None), "URL", "unknown device %s" % data[10:26].hex()[:8],
                                "not paired with this server, removed, or not confirmed", data)
            return _say(start_response, "403 Forbidden", "refused")
        e_i = data[26:58]
        with self.lock:
            pkt = self.hellos.get(e_i)         # sent again, or replayed: the same session
            if pkt is None:
                if not self.guard.allow(ip, True):
                    return _say(start_response, "429 Too Many Requests", "slow down")
                try:
                    got = link.answer_hello(self.private_key(), pub, data)
                except link.Stale as e:
                    self.guard.fail((ip, None), "URL", self._name(pub), str(e), data, counts=False)
                    raise
                if got is None:
                    self.guard.fail((ip, None), "URL", self._name(pub), "it does not have that device's key", data)
                    raise link.LinkError("bad hello")
                pkt, sid, k_i2r, k_r2i = got
                self.sessions[sid] = Session(pub, k_i2r, k_r2i)
                self.hellos[e_i] = pkt
                while len(self.sessions) > MAX_SESSIONS:
                    self.sessions.popitem(last=False)
                while len(self.hellos) > 256:
                    self.hellos.popitem(last=False)
        return _reply(start_response, "200 OK", pkt)

    def request(self, environ, start_response):
        hdr = link.read_exact(environ["wsgi.input"], 16)
        try:
            return self._request(environ, start_response, hdr)
        except link.Forged:
            s = self.sessions.get(hdr[:8])
            self.guard.fail((self.client(environ), None), "URL", self._name(s.pub) if s else "a device",
                            "a request its key does not open", hdr + os.urandom(8))   # each is an attempt
            raise

    def _request(self, environ, start_response, hdr):
        src = environ["wsgi.input"]
        sid, n = hdr[:8], int.from_bytes(hdr[8:], "big")
        with self.lock:
            s = self.sessions.get(sid)
            if s is not None:
                self.sessions.move_to_end(sid)
        if s is None:
            return _say(start_response, "410 Gone", "unknown")
        allowed = next((d[2] for d in self.devices() if d[1] == s.pub), None)
        if allowed is None:                    # removed or switched off since
            with self.lock:
                self.sessions.pop(sid, None)
            return _say(start_response, "403 Forbidden", "refused")
        frames = link.open_frames(s.k_in, hdr, src)
        head = _head(next(frames))             # it authenticates before its number is spent
        if not s.fresh(n):
            raise link.LinkError("replayed")
        body = tempfile.SpooledTemporaryFile(max_size=SPOOL_MEMORY)
        try:
            for part in frames:                # whole and authentic before anything runs
                body.write(part)
            size = body.tell()
            body.seek(0)
            method, path, headers = head["method"], head["path"], head["headers"]
            early = []
            if not link.HttpGate(allowed)._allowed("{} {} HTTP/1.1".format(method, path).encode("utf-8")):
                inner, out = [b"not reachable through the link"], ["403 Forbidden", [("Content-Type", "text/plain")]]
            else:
                out = []

                def started(status, hs, exc_info=None):
                    out[:] = [status, list(hs)]
                    return lambda data: early.append(data)
                inner = self.app(_environ(environ, method, path, headers, body, size), started)
        except BaseException:
            body.close()
            raise

        def plain():
            chunks = iter(inner)
            first = next(chunks, b"")          # an app may answer its head only with its first bytes
            yield json.dumps({"status": out[0], "headers": out[1]}).encode("utf-8")
            yield from early
            yield first
            yield from chunks

        def close():
            try:
                if hasattr(inner, "close"):
                    inner.close()
            finally:
                body.close()
        start_response("200 OK", [("Content-Type", "application/octet-stream"),
                                  ("Cache-Control", "no-store"), ("X-Accel-Buffering", "no")])
        return ClosingIterator(link.seal_frames(s.k_out, hdr, plain()), [close])


def _head(raw):
    """! @brief A request's head, checked: {method, path, headers: [[name, value]]}."""
    try:
        h = json.loads(raw.decode("utf-8"))
        ok = isinstance(h["method"], str) and h["method"].isalpha() and isinstance(h["path"], str) \
            and h["path"].startswith("/") and all(isinstance(k, str) and isinstance(v, str) for k, v in h["headers"])
    except (ValueError, KeyError, TypeError, AttributeError):
        ok = False
    if not ok:
        raise link.LinkError("bad request head")
    return h


def _environ(outer, method, path, headers, body, size):
    """! @brief The WSGI environ of the request inside. Nothing the outer request said about
    itself is kept; like a UDP link stream it comes from this machine."""
    raw, _, query = path.partition("?")
    env = {k: outer[k] for k in ("SCRIPT_NAME", "SERVER_NAME", "SERVER_PORT", "wsgi.version", "wsgi.errors",
                                 "wsgi.multithread", "wsgi.multiprocess", "wsgi.run_once") if k in outer}
    env.update({"REQUEST_METHOD": method.upper(), "PATH_INFO": urllib.parse.unquote(raw, "latin-1"),
                "QUERY_STRING": query, "SERVER_PROTOCOL": "HTTP/1.1", "REMOTE_ADDR": "127.0.0.1",
                "wsgi.url_scheme": "http", "wsgi.input": body, "CONTENT_LENGTH": str(size)})
    for k, v in headers:
        low = k.strip().lower()
        if low in _DROP or "_" in low:         # "X_Forwarded_For" would become the same key
            continue
        key = "CONTENT_TYPE" if low == "content-type" else "HTTP_" + low.upper().replace("-", "_")
        env[key] = env[key] + ("; " if low == "cookie" else ", ") + v if key in env else v
    return env


def _reply(start_response, status, body, ctype="application/octet-stream"):
    start_response(status, [("Content-Type", ctype), ("Content-Length", str(len(body))),
                            ("Cache-Control", "no-store")])
    return [body]


def _say(start_response, status, what):
    return _reply(start_response, status, json.dumps({"sealed": what}).encode(), "application/json")