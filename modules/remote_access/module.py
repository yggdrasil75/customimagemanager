"""! @file
@brief Remote access: paired phones and family_share peers reach this server
(and it reaches its peers) from anywhere, with no port forwarding, no public
address and no relay carrying their data. Off by default (Settings -> Modules);
its knobs are on its row there (Settings button), its live status in Settings -> Info.

The server keeps one UDP socket and makes itself findable to each paired phone
in two independent ways:

  * gateways - small rendezvous servers (gateway.py, e.g. on a cheap VPS) that
    swap addresses so both sides can punch through their NATs: the built-in ones
    (DEFAULT_GATEWAYS, can be switched off) plus any you add; one answering is enough;
  * the BitTorrent DHT - the server stores a sealed, signed address record per
    phone and watches for the phone's "knock" record, so it works with no
    gateway at all (slower to connect: up to a minute).

The desktop app and the uploader need neither while the server's URL answers: the same
encryption then travels inside requests to that URL (sealed.py).

Once found, the phone and the server talk directly over an end-to-end
encrypted link (link.py), keyed by the same X25519 keys family_share pinned
when the phone was paired. The phone tunnels its ordinary HTTP calls to the
family_share inbound API through it; nothing else on the server is reachable
that way. When both sides sit behind NATs that cannot be punched (symmetric on
both ends) there is no link; the phone falls back to uploading once it is back
on the home network. IPv6 on both ends sidesteps NAT entirely and is used when
available.

Family share uses the same link between instances: a peer with route "link"
(or "auto" with no URL) is dialled directly, so two instances without a public
address share with each other without a mailbox or a hub in between.

The command-line uploader and the desktop app use it too: `upload.py --pair` (or
the cim-upload executable, packaging/build_upload.py) and `python -m desktop --pair`
pair like a phone in My devices, and connect over the link when the server URL
doesn't answer, when it refuses plain HTTP from them (the transport module), or always
when set to. Phones and the uploader may reach the inbound, login and upload API
through it (an account password is still needed for an upload); a device marked
"full app" (the desktop app's code marks itself) every path, behind the same login
as on the LAN; family peers only the inbound API.

Whoever fails to prove a paired key, on either way in, is logged, counted and held (guard.py);
Settings -> Info lists those addresses, blocks one by hand, and admins get a notification.

Nothing is announced and no socket is opened until at least one phone or
peer is paired in family_share.
"""

import asyncio
import base64
import os
import threading
import time

from flask import jsonify, request

from modules import ui_kit as ui

from . import dht as dhtmod
from . import guard as guardmod
from . import link
from . import sealed

MANIFEST = {
    "id":          "remote_access",
    "name":        "Remote access",
    "version":     "1.2.0",
    "description": "Reach this server from paired phones anywhere, without port forwarding. End-to-"
                   "end encrypted.",
    "core":        False,
    "requires":    ["family_share"],
    "after":       ["transport"],   # its exempt() is there when this registers
    "pip":         ["cryptography"],
    "assets":      [],
    "default_enabled": False,       # opens a UDP port and talks to outside servers: opt-in
}

# The built-in gateways: "host:port" of machines running modules/remote_access/gateway.py.
# Not a setting's default (a saved settings file would freeze that): every install uses
# this list as it is in the code unless "Use the built-in gateways" is turned off, and
# the "Extra gateways" setting adds to it.
DEFAULT_GATEWAYS = []
DEFAULT_STUN = ["stun.l.google.com:19302", "stun.cloudflare.com:3478"]
PUB_PREFIX = "/api/remote_access/pub/"
DEVICE_REFRESH = 60.0

DEFAULTS = {
    "remote_access_builtin_gateways": True,
    "remote_access_gateways": "",
    # on by default: with no gateway in this build, the DHT is the only way a device
    # paired for remote access finds the server (turn off where BitTorrent is blocked)
    "remote_access_dht": True,
    "remote_access_stun": "\n".join(DEFAULT_STUN),
    "remote_access_port": 47100,
    "remote_access_target": "127.0.0.1:8000",
    "remote_access_blocked": "",
}


def _lines(v):
    """! @brief A textarea of "host:port" entries -> the cleaned text (one per line)."""
    out = []
    for raw in str(v or "").replace(",", "\n").splitlines():
        s = raw.strip()
        if not s:
            continue
        if link.split_hostport(s, 1) is None:
            raise ValueError("not host:port: %r" % s)
        if s not in out:
            out.append(s)
    return "\n".join(out)


def _port(v):
    try:
        n = int(float(v if v not in (None, "") else 0))
    except (TypeError, ValueError):
        raise ValueError("must be a number")
    if n != 0 and not 1024 <= n <= 65535:
        raise ValueError("1024-65535, or 0 for any free port")
    return n


def _target(v):
    hp = link.split_hostport(v, 8000)
    if hp is None:
        raise ValueError("host:port of this app")
    return "%s:%d" % hp


def _b64d(s):
    s = str(s or "")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Runner:
    """! @brief The link server on its own asyncio loop thread."""

    def __init__(self, log, guard=None):
        self.log, self.guard = log, guard
        self.loop = None
        self.thread = None
        self.server = None
        self.error = ""
        self.started = 0.0
        self.lock = threading.Lock()
        self.dht_state_path = None

    def running(self):
        return self.server is not None and self.thread is not None and self.thread.is_alive()

    def start(self, cfg, priv_raw, devices):
        """! @brief Open the socket and begin announcing; devices: [(name, pub_raw)]."""
        with self.lock:
            self._stop_locked()
            self.error = ""
            loop = asyncio.new_event_loop()
            ready = threading.Event()
            box = {}

            def main():
                asyncio.set_event_loop(loop)

                async def boot():
                    srv = link.Server(priv_raw, target=link.split_hostport(cfg["remote_access_target"], 8000),
                                      use_dht=bool(cfg["remote_access_dht"]), port=int(cfg["remote_access_port"]),
                                      stun=cfg["stun"], gateways=cfg["gateways"], log=self.log,
                                      guard=self.guard)
                    await srv.open()
                    if cfg["remote_access_dht"]:
                        # node id + node cache kept across restarts: a warm start, no router walk
                        srv.dht = dhtmod.Dht(srv.sendto, srv.resolve, state_path=self.dht_state_path)
                    srv.set_devices(devices)
                    return srv
                try:
                    box["server"] = loop.run_until_complete(boot())
                except Exception as e:
                    box["error"] = str(e)
                ready.set()
                if "server" in box:
                    loop.run_forever()
                pending = asyncio.all_tasks(loop)
                for t in pending:
                    t.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()

            self.thread = threading.Thread(target=main, name="remote_access", daemon=True)
            self.thread.start()
            ready.wait(10)
            if "error" in box or "server" not in box:
                self.error = box.get("error", "did not start")
                self.thread = None
                return False
            self.loop, self.server = loop, box["server"]
            self.started = time.time()
            return True

    def _stop_locked(self):
        srv, loop = self.server, self.loop
        self.server = None
        if srv is not None and loop is not None:
            loop.call_soon_threadsafe(srv.close)
            loop.call_soon_threadsafe(loop.stop)
        if self.thread is not None:
            self.thread.join(5)
        self.thread = None
        self.loop = None

    def stop(self):
        with self.lock:
            self._stop_locked()

    def call_async(self, make_coro, timeout):
        """! @brief Run make_coro(server) on the loop thread and wait for its result."""
        srv, loop = self.server, self.loop
        if srv is None or loop is None:
            raise RuntimeError("remote access is not running")
        return asyncio.run_coroutine_threadsafe(make_coro(srv), loop).result(timeout)

    def call(self, fn, *args):
        """! @brief Run fn(server, *args) on the loop thread and return its result."""
        srv, loop = self.server, self.loop
        if srv is None or loop is None:
            return None

        async def job():
            return fn(srv, *args)
        try:
            return asyncio.run_coroutine_threadsafe(job(), loop).result(5)
        except Exception:
            return None


def register(host):
    """! @brief Module settings (Settings -> Modules -> Remote access), the Info section,
    the public client config route and the link's lifecycle. The module being enabled
    is the on switch; it does nothing until a phone or family peer is paired."""
    log = host.logger

    def tr(key, **params):
        """! @brief This module's text `key` ("remote_access.<key>" in locales/) in the request's language."""
        return host.core.t("remote_access." + key, None, **params)
    def alert(kind, info):
        """! @brief Tell the admins (guard.Guard's on_alert), on a thread of its own: it writes to
        the database, and the link's loop must not wait for that."""
        def tell():
            try:
                if kind == "flood":
                    title, body = tr("alert.flood_title"), tr("alert.flood", n=info["n"])
                else:
                    title = tr("alert.source_title", address=info["address"])
                    body = tr("alert.source", n=info["attempts"], address=info["address"], how=info["how"],
                              who=info["who"], why=info["why"], minutes=int(guardmod.HOLD // 60))
                    if info["devices"] == 1:
                        body += " " + tr("alert.one_device")
                host.core.audit("remote_access_attack", " ".join("%s=%r" % kv for kv in info.items()))
                host.emit("notify", username="admins", title=title, body=body, kind="security", level="warn",
                          dedupe_key="remote_access:" + info.get("address", kind))
            finally:
                host.core.db_close()
        threading.Thread(target=tell, name="remote_access_alert", daemon=True).start()

    guard = guardmod.Guard(log, alert)
    runner = Runner(log, guard)
    # beside library.db (a dot-file: the library scan skips it)
    runner.dht_state_path = os.path.join(os.path.abspath(host.media_dir), ".remote_access_dht.json")
    state = {"timer": None, "devices_at": 0.0, "devices": [], "note": "", "lock": threading.Lock()}

    validators = {
        "remote_access_builtin_gateways": bool,
        "remote_access_gateways": _lines,
        "remote_access_dht": bool,
        "remote_access_stun": _lines,
        "remote_access_port": _port,
        "remote_access_target": _target,
        "remote_access_blocked": guardmod.clean_blocked,
    }

    def changed(new, old):
        """! @brief A saved setting: restart once the whole save has landed."""
        t = state["timer"]
        if t is not None:
            t.cancel()
        state["timer"] = threading.Timer(0.5, apply)
        state["timer"].daemon = True
        state["timer"].start()

    def blocked_changed(new, old):
        """! @brief The blocklist applies at once, without restarting the link."""
        guard.set_blocked(new)
        runner.call(lambda srv: srv.drop_blocked())

    for key, dflt in DEFAULTS.items():
        host.add_config_key(key, default=dflt, validate=validators[key],
                            on_change=blocked_changed if key == "remote_access_blocked" else changed)

    builtin = ", ".join(DEFAULT_GATEWAYS) or "none in this build"
    fields = [
        ("remote_access_builtin_gateways", "Use the built-in gateways (%s)" % builtin, "toggle",
         {"help": "Rendezvous servers that only introduce the two ends; no photo ever passes through them."}),
        ("remote_access_gateways", "Extra gateways", "textarea",
         {"help": "One host:port per line: your own machines running modules/remote_access/gateway.py "
                  "(a small VPS is plenty). Any one gateway that answers is enough."}),
        ("remote_access_dht", "Also use the BitTorrent DHT", "toggle",
         {"help": "Works with no gateway at all (connecting takes up to a minute). The records are sealed: "
                  "nobody else can read them or tell they belong to this server. On by default (it is what "
                  "remote pairing codes rely on when there's no gateway); turn it off where firewalls block "
                  "or flag BitTorrent traffic."}),
        ("remote_access_stun", "STUN servers", "textarea",
         {"help": "Used to learn this server's public address. One host:port per line."}),
        ("remote_access_port", "UDP port", "number",
         {"help": "0 picks a free one. If your router can forward a port (no CGNAT), forwarding this one "
                  "UDP port makes every connection succeed."}),
        ("remote_access_target", "This app's address (for the link)", "text",
         {"help": "Where link connections are delivered; the app listens on 127.0.0.1:8000 by default."}),
        ("remote_access_blocked", "Blocked addresses", "textarea",
         {"help": "One address or network (203.0.113.0/24) per line: never answered by the link, paired or not. "
                  "Addresses that keep failing are held for a while without being listed here. The sign-in "
                  "page is not affected."}),
    ]
    for key, label, kind, extra in fields:
        host.add_settings_field(key=key, label=label, kind=kind, pane="module", **extra)

    def cfg():
        c = {k: host.config.get(k, d) for k, d in DEFAULTS.items()}
        gws = list(DEFAULT_GATEWAYS) if c["remote_access_builtin_gateways"] else []
        for g in str(c["remote_access_gateways"] or "").splitlines():
            if g.strip() and g.strip() not in gws:
                gws.append(g.strip())
        c["gateways"] = gws
        c["stun"] = [s for s in str(c["remote_access_stun"] or "").splitlines() if s.strip()]
        return c

    def devices():
        """! @brief [(name, pub_raw, allowed paths)] of every key family_share pinned: phones and the
        upload tool (My devices) reach the inbound, login and upload API, a device marked "full app"
        (the desktop app) every path behind the login; family peers the inbound API."""
        fs = host.get_service("family_share")
        if fs is None or "devices" not in fs:
            return []
        out = []
        rows = [(d, link.FULL_ACCESS if d.get("link_access") == "full" else link.DEVICE_PREFIXES)
                for d in fs["devices"]()]
        rows += [(d, link.GATE_PREFIXES) for d in (fs["peers"]() if "peers" in fs else [])]
        for d, allowed in rows:
            try:
                pub = _b64d(d["pub_key"])
            except (ValueError, TypeError):
                continue
            if len(pub) == 32:
                out.append((d["name"], pub, allowed))
        return out

    def private_key():
        fs = host.get_service("family_share")
        return _b64d(fs["private_key"]()) if fs is not None and "private_key" in fs else None

    def apply():
        """! @brief (Re)start the link with the current settings and paired keys; idle without any."""
        runner.stop()
        runner.error = ""
        state["note"] = ""
        c = cfg()
        guard.set_blocked(c["remote_access_blocked"])
        devs = devices()
        state["devices"], state["devices_at"] = devs, time.monotonic()
        if not devs:
            state["note"] = ("no phone or family peer is paired yet (My devices / Family share); "
                             "nothing is announced until one is")
            return
        priv = private_key()
        if priv is None:
            runner.error = "family_share is off: it holds the keys the link uses"
            return
        if runner.start(c, priv, devs):
            log.info("remote_access: link listening on UDP %s for %d key(s), as server key %s"
                     % (runner.server.port, len(devs), link.fingerprint(runner.server.pub)))
        else:
            log.error("remote_access: did not start: %s" % runner.error)

    def devices_changed():
        """! @brief Pick up phones and peers paired or removed: hand the live link the new keys,
        or start / stop it (the link runs only while something is paired)."""
        with state["lock"]:
            devs = devices()
            if devs == state["devices"]:
                return
            state["devices"] = devs
            if runner.running() and devs:
                runner.call(lambda srv, ds: srv.set_devices(ds), devs)
            else:
                apply()

    def refresh_devices():
        """! @brief Every DEVICE_REFRESH seconds, in case a pairing didn't say so (another process
        edited the table); family_share calls devices_changed() itself on every save."""
        while True:
            time.sleep(DEVICE_REFRESH)
            try:
                devices_changed()
            except Exception as e:
                log.error("remote_access: device refresh: %s" % e)

    def on_startup():
        apply()
        threading.Thread(target=refresh_devices, name="remote_access_devices", daemon=True).start()

    host.on_startup(on_startup)
    transport = host.get_service("transport")          # optional: None while off

    def client_ip(environ):
        """! @brief Who sent a request: this wrapper sits outside the transport module's, which
        is what puts a trusted proxy's client into REMOTE_ADDR."""
        return transport["client_ip"](environ) if transport is not None else environ.get("REMOTE_ADDR", "")
    # the link inside requests to this server's own URL: the first way in for a paired app
    host.app.wsgi_app = sealed.Sealed(host.app.wsgi_app, link.SEALED_PREFIX, private_key,
                                      lambda: state["devices"], guard, client_ip)

    def status_rows():
        """! @brief The link's state as label / value rows (Settings -> Info, /api/remote_access/status)."""
        c = cfg()
        st = runner.call(lambda srv: srv.status()) if runner.running() else None
        if st is None:
            why = tr("status.not_running_why", error=runner.error) if runner.error \
                else (state["note"] or tr("status.not_running"))
            rows = [{"label": tr("status.link"), "value": why}]
        else:
            rows = [{"label": tr("status.link"), "value": tr("status.listening", port=st["port"], n=st["devices"])
                     + ("" if st["ipv6"] else tr("status.ipv4_only"))},
                    {"label": tr("status.reachable_at"), "value": ", ".join(st["candidates"]) or tr("status.no_address")}]
            for g in c["gateways"]:
                age = st["gateways"].get(g)
                rows.append({"label": tr("status.gateway", host=g),
                             "value": tr("status.answered", s=age) if age is not None else tr("status.no_answer")})
            if c["remote_access_dht"]:
                d = st["dht"]
                if d.get("announce_ok") is None:
                    v = tr("status.announcing")
                elif d.get("announce_ok"):
                    v = tr("status.announced", n=d["stored"])
                else:
                    v = (tr("status.no_node", n=d.get("fails", 0))
                         + (": " + d["error"] if d.get("error") else ""))
                rows.append({"label": tr("status.dht"), "value": v})
                rows.append({"label": tr("status.dht_nodes"), "value": tr("status.dht_nodes_value",
                    nodes=d.get("nodes", 0), queries=d.get("queries", 0))})
            for ln in st["links"]:
                rows.append({"label": tr("status.linked", name=ln["label"]),
                             "value": tr("status.link_stats", peer=ln["peer"], rtt=ln["rtt_ms"],
                                         mb_in="%.1f" % (ln["bytes_in"] / 1e6), mb_out="%.1f" % (ln["bytes_out"] / 1e6))})
            for o in st.get("peers_out", []):
                rows.append({"label": tr("status.to_peer", name=o["name"]),
                             "value": tr("status.linked_via", via=o["via"]) if o["up"]
                             else tr("status.not_linked") + (": " + o["error"] if o["error"] else "")})
        if not c["gateways"] and not c["remote_access_dht"]:
            rows.append({"label": tr("status.warning"), "value": tr("status.no_way")})
        return rows, st

    host.on("info.sections", lambda **_: {"id": "remote_access", "title": tr("info.title"),
                                          "description": tr("info.description"),
                                          "rows": status_rows()[0], "feature": "settings.modules"})

    def api_status():
        rows, st = status_rows()
        return jsonify({"success": True, "running": st is not None, "error": runner.error,
                        "status": st, "rows": rows})

    def api_client():
        """! @brief What a phone or the uploader needs to find this server from outside (no
        secrets): the gateways, STUN servers, whether the DHT is in use, and the link's UDP
        port (so a device on the same network can dial this host directly, no gateway
        needed). Public; the route only exists while the module is enabled."""
        c = cfg()
        port = int(c["remote_access_port"])
        if runner.running():
            st = runner.call(lambda srv: srv.status())
            if st and st.get("port"):
                port = int(st["port"])
        return jsonify({"ok": True, "version": link.VER, "enabled": True,
                        "gateways": c["gateways"], "stun": c["stun"], "dht": bool(c["remote_access_dht"]),
                        "port": port})

    # -- attempts and blocking (Settings -> Info) -----------------------------------
    def blocked():
        return str(host.config.get("remote_access_blocked") or "").split()

    def attempts_view():
        """! @brief The panel's view: blocked addresses, then those that failed since the start."""
        def button(what, address):
            return ui.row_action(tr("attempts." + what), url="/api/remote_access/" + what,
                                 body={"address": address}, variant="danger" if what == "block" else "secondary")

        def when(t):
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))
        listed = blocked()
        rows = [{"cells": [a, tr("attempts.blocked"), "", "", ""], "tone": "danger",
                 "actions": [button("unblock", a)]} for a in listed]
        for s in guard.snapshot()[:100]:
            if s["address"] in listed:
                continue
            held = s["held_until"]
            acts = [button("block", s["address"])] if s["address"] != "?" else []
            rows.append({"cells": [s["address"], tr("attempts.held", until=when(held)) if held else tr("attempts.watched"),
                                   s["attempts"], "%s (%s): %s" % (s["who"], s["how"], s["why"]), when(s["last"])],
                         "tone": "warn" if held else None,
                         "actions": acts + ([button("unblock", s["address"])] if held else [])})
        if not rows:
            return {"lines": [tr("attempts.none")]}
        return {"table": {"head": [tr("attempts.head." + h) for h in ("address", "state", "attempts", "last", "when")],
                          "rows": rows}}

    def api_attempts():
        """! @brief The addresses that failed to prove a paired key, and the blocked ones."""
        return jsonify({"success": True, "blocked": blocked(), "attempts": guard.snapshot(),
                        "view": attempts_view()})

    def set_blocked(address, on):
        """! @brief Add / remove one entry of the blocklist. @throws ValueError for a bad address."""
        one = guardmod.clean_blocked(address)
        if not one or "\n" in one:
            raise ValueError(tr("attempts.one_address"))
        rest = [a for a in blocked() if a != one]
        host.set_config("remote_access_blocked", "\n".join(rest + [one] if on else rest))
        if not on:
            guard.release(one)
        host.core.audit("remote_access_" + ("block" if on else "unblock"), "address=%s" % one)
        return one

    def block_route(on):
        def view():
            try:
                one = set_blocked((request.get_json(silent=True) or {}).get("address"), on)
            except ValueError as e:
                return jsonify({"success": False, "error": str(e)}), 400
            return jsonify({"success": True, "message": tr("attempts.now_" + ("blocked" if on else "unblocked"),
                                                           address=one)})
        view.__name__ = "api_block" if on else "api_unblock"
        return view

    host.add_route("/api/remote_access/attempts", api_attempts, feature="settings.modules")
    host.add_route("/api/remote_access/block", block_route(True), methods=["POST"], feature="settings.modules",
                   level="write")
    host.add_route("/api/remote_access/unblock", block_route(False), methods=["POST"], feature="settings.modules",
                   level="write")
    host.add_panel("remote_access_attempts", "Remote access: failed attempts", place="settings:info",
                   feature="settings.modules", blocks=[
                       ui.text("Devices that tried the encrypted link without proving a paired key. An address "
                               "that keeps failing is held for an hour; Block refuses it for good.", id="intro"),
                       ui.status("/api/remote_access/attempts"),
                       ui.form("block", [ui.field("address", "Address or network", placeholder="203.0.113.7")],
                               actions=[ui.action("add", "Block", url="/api/remote_access/block", variant="danger",
                                                  on_done="clear")])])

    host.add_public_prefix(PUB_PREFIX)
    # public and secret-free (how a device finds this server): served whatever plain-HTTP policy the
    # transport module enforces
    if transport is not None:
        transport["exempt"](PUB_PREFIX)
    host.add_route(PUB_PREFIX + "client", api_client, methods=["GET"])
    host.add_route("/api/remote_access/status", api_status, feature="settings.modules")

    def peer_url(name, pub_b64, timeout=45.0):
        """! @brief family_share: a local URL that reaches peer `name` (pinned key pub_b64)
        over a direct link, dialling it now if needed. None when the link is not running;
        raises when the peer can't be reached (a failed dial is not retried for 5 min)."""
        if not runner.running():
            return None
        pub = _b64d(pub_b64)
        port = runner.call_async(lambda srv: srv.peer_port(name, pub, timeout=timeout), timeout + 5)
        return "http://127.0.0.1:%d" % port

    def client_info():
        """! @brief What a device needs to find this server from outside (no secrets), for
        a pairing code: {gateways, stun, dht, running, ready}. ready: running, or idle only
        because no key is paired (or confirmed) yet - it starts the moment one is, so a
        code made now can already say how to reach it."""
        c = cfg()
        running = bool(runner.running())
        idle = not running and not runner.error and not state["devices"]
        return {"gateways": list(c["gateways"]), "stun": list(c["stun"]),
                "dht": bool(c["remote_access_dht"]), "running": running, "ready": running or idle}

    host.provide_service("remote_access", {"apply": apply, "running": runner.running, "stop": runner.stop,
                                           "peer_url": peer_url, "client_info": client_info,
                                           "devices_changed": devices_changed})
    log.info("remote_access registered")