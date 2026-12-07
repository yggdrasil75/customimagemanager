"""! @file
@brief Connection security: who may use this server over plain HTTP, which proxies
are believed about the client's address and scheme, and HSTS.
======================================================================
The app itself speaks plain HTTP (waitress). From another machine that is only
private when something else encrypts it:

  * an HTTPS reverse proxy (nginx, Caddy, Traefik) in front of the app;
  * the remote_access link: phones, the uploader and the desktop app paired in
    My devices talk end to end encrypted, and the link delivers their requests
    to the app from 127.0.0.1;
  * a VPN (WireGuard, Tailscale): list its range under "Networks treated as local".

"Plain HTTP from other machines" (admin, Settings -> Connection security) decides what
happens to a request that came over none of those:

  allow    served (the default; the old behaviour)
  private  served from private / link-local addresses (the home network), refused
           from public addresses
  local    served only from this machine (and the networks treated as local):
           everything else must come over HTTPS or the link

A refused browser gets a page saying how to connect instead - never the sign-in form,
so a password is never typed into a page that would send it in the clear. A refused
API call gets a 403 with "transport": "refused"; the uploader and the desktop app
read the policy first (/api/transport/pub/policy) and switch to the link by
themselves when they are paired. A module whose routes are sealed end to end
already (family_share's inbound API) or public and secret-free (remote_access's
client config) says so through this module's service, and those are always served:

    t = host.get_service("transport")      # None while this module is off
    if t is not None:
        t["exempt"]("/api/my_module/sealed/")

Clients ask GET /api/transport/pub/policy; a server without this module has no such
route, and the clients then treat plain HTTP as accepted (the old behaviour).

Proxies. X-Forwarded-For / -Proto are believed only from "Trusted proxies" (this
machine by default, for a proxy on the same host); from anyone else they are
removed before the app sees the request, so a client can't claim to be local or
on HTTPS. The real client address then drives this policy, the sign-in rate limits
and the sessions list; the real scheme the session cookie's Secure flag and HSTS.

HSTS: an HTTPS response carries Strict-Transport-Security (on by default), so a
browser that has seen the HTTPS address never falls back to plain HTTP for it.
"""

import ipaddress
import socket
import threading
import time

from flask import g, has_request_context, jsonify, request

MANIFEST = {
    "id":          "transport",
    "name":        "Connection security",
    "version":     "1.0.0",
    "description": "Refuse plain HTTP from other machines, trust only listed proxies, HSTS.",
    "core":        False,
    "requires":    ["auth"],
    "pip":         [],
    "assets":      [],
}

POLICY_KEY, NETS_KEY, PROXIES_KEY, HSTS_KEY = (
    "http_from_others", "trusted_networks", "trusted_proxies", "hsts")
POLICIES = ("allow", "private", "local")
TAB = "transport"
DEFAULTS = {POLICY_KEY: "allow", NETS_KEY: "", PROXIES_KEY: "127.0.0.1, ::1", HSTS_KEY: True}
PUB_PREFIX = "/api/transport/pub/"
## @brief Paths always served: this policy itself. Other modules add theirs (sealed end to
# end, or public and secret-free) with the service's exempt(prefix).
EXEMPT = (PUB_PREFIX,)
HSTS_VALUE = "max-age=31536000"
## @brief The module's Settings tab (admins). English here; locales/ translates them.
FIELDS = (
    (POLICY_KEY, "Plain HTTP from other machines", "select", {
        "options": [{"value": "allow", "label": "Allow"},
                    {"value": "private", "label": "Home network only"},
                    {"value": "local", "label": "Refuse (HTTPS or the encrypted link only)"}],
        "help": "Without HTTPS, passwords and photos cross the network unencrypted. Paired apps "
                "switch to the encrypted link by themselves."}),
    (NETS_KEY, "Networks treated as local", "text", {
        "help": "VPNs that already encrypt, e.g. 100.64.0.0/10 (Tailscale). Comma separated."}),
    (PROXIES_KEY, "Trusted proxies", "text", {
        "help": "Reverse proxies whose X-Forwarded-For / -Proto headers are believed. Empty: none."}),
    (HSTS_KEY, "HSTS on HTTPS", "toggle", {
        "help": "Browsers that saw the HTTPS address keep using HTTPS for it."}),
)
## @brief "The home network" for the private policy: RFC 1918, link-local and IPv6 unique-local.
# Explicit, not ipaddress.is_private (which also counts documentation and reserved ranges).
HOME_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10"))
_FORWARDED = ("HTTP_X_FORWARDED_FOR", "HTTP_X_FORWARDED_PROTO", "HTTP_X_FORWARDED_HOST",
              "HTTP_X_FORWARDED_PORT", "HTTP_X_FORWARDED_PREFIX", "HTTP_FORWARDED", "HTTP_X_REAL_IP")


# -- addresses -------------------------------------------------------------------
def parse_ip(s):
    """! @brief An address from a REMOTE_ADDR / X-Forwarded-For entry (IPv4-mapped IPv6
    unwrapped, a zone id or brackets dropped), or None."""
    s = str(s or "").strip().strip("[]").split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(s)
    except ValueError:
        return None
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip


def parse_networks(text):
    """! @brief "10.8.0.0/24, 100.64.0.0/10, ::1" (commas, spaces or lines) -> [ip_network].
    @throws ValueError naming the first entry that isn't an address or a network."""
    out = []
    for part in str(text or "").replace(",", " ").split():
        try:
            out.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            raise ValueError("not an address or network: %r" % part)
    return out


def clean_networks(text):
    """! @brief Settings validator: the list re-joined in a canonical form."""
    return ", ".join(str(n) if n.num_addresses > 1 else str(n.network_address)
                     for n in parse_networks(text))


def in_any(ip, nets):
    return ip is not None and any(ip.version == n.version and ip in n for n in nets)


_OWN = {"at": 0.0, "ips": frozenset()}
OWN_TTL = 300.0


def own_addresses():
    """! @brief This machine's own addresses (refreshed every few minutes): a request from
    one of them never crossed a network (the link delivering to a LAN-address target,
    a proxy on this host bound to it)."""
    now = time.monotonic()
    if now - _OWN["at"] < OWN_TTL:
        return _OWN["ips"]
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            ip = parse_ip(info[4][0])
            if ip is not None:
                ips.add(ip)
    except OSError:
        pass
    for family, probe in ((socket.AF_INET, ("10.255.255.255", 1)), (socket.AF_INET6, ("fd00::1", 1))):
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as sk:
                sk.connect(probe)                 # UDP: no packet is sent, the route picks the address
                ip = parse_ip(sk.getsockname()[0])
                if ip is not None:
                    ips.add(ip)
        except OSError:
            pass
    _OWN["at"], _OWN["ips"] = now, frozenset(ips)
    return _OWN["ips"]


def is_local(ip, policy, nets):
    """! @brief May `ip` use plain HTTP under `policy`? This machine always may (loopback or
    one of its own addresses: a proxy or the link here); `nets` are the admin's extra local
    networks (VPNs)."""
    if policy == "allow":
        return True
    if ip is None:
        return False
    if ip.is_loopback or in_any(ip, nets) or ip in own_addresses():
        return True
    if policy == "private":
        return in_any(ip, HOME_NETWORKS)
    return False


# -- trusted proxies ------------------------------------------------------------
class ProxyHeaders:
    """! @brief WSGI middleware, outermost: believe X-Forwarded-For / -Proto only from a
    trusted proxy, and remove them (and Forwarded / X-Real-IP) from anyone else.

    From a trusted proxy the client is the right-most X-Forwarded-For entry that is not
    itself a trusted proxy (entries further left are whatever the client sent) and the
    scheme is the last X-Forwarded-Proto value. REMOTE_ADDR and wsgi.url_scheme are
    rewritten before Flask builds the request, so request.remote_addr / is_secure are
    right everywhere. The proxy's own address stays in environ["cim.peer"].

    Forwarded headers from an address that is not trusted are dropped, and that address
    is kept in environ["cim.untrusted_proxy"]: a reverse proxy left out of "Trusted
    proxies" makes HTTPS look like plain HTTP, so steps that need a protected connection
    can say which address to add (and on_untrusted logs it once per address)."""

    def __init__(self, app, proxies, on_untrusted=None):
        self.app = app
        self.proxies = proxies         # fn() -> [ip_network]
        self.on_untrusted = on_untrusted

    def __call__(self, environ, start_response):
        peer = environ.get("REMOTE_ADDR", "")
        environ["cim.peer"] = peer
        trusted = self.proxies()
        if in_any(parse_ip(peer), trusted):
            hops = [h.strip() for h in environ.get("HTTP_X_FORWARDED_FOR", "").split(",") if h.strip()]
            for h in reversed(hops):
                ip = parse_ip(h)
                if ip is None:
                    break                   # garbage: keep the last good address
                environ["REMOTE_ADDR"] = str(ip)
                if not in_any(ip, trusted):
                    break
            proto = environ.get("HTTP_X_FORWARDED_PROTO", "").split(",")[-1].strip().lower()
            if proto in ("http", "https"):
                environ["wsgi.url_scheme"] = proto
            environ["cim.proxied"] = bool(hops) or bool(proto)
        else:
            if environ.get("HTTP_X_FORWARDED_PROTO") or environ.get("HTTP_X_FORWARDED_FOR"):
                environ["cim.untrusted_proxy"] = peer
                if self.on_untrusted is not None:
                    self.on_untrusted(peer, environ.get("HTTP_X_FORWARDED_PROTO", ""))
            for k in _FORWARDED:
                environ.pop(k, None)
        return self.app(environ, start_response)


# -- the refusal ----------------------------------------------------------------
_PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:40em;margin:4em auto;padding:0 1em;
color:#ddd;background:#111}}h1{{font-size:1.3em}}code{{background:#222;padding:0 .3em}}
li{{margin:.4em 0}}</style></head><body><h1>{title}</h1><p>{why}</p><ul>{ways}</ul>
<p style="color:#888">{admin}</p></body></html>"""


def register(host):
    """! @brief Settings, the proxy middleware, the policy gate, HSTS and the public policy route."""
    log = host.logger

    def tr(key, **params):
        return host.core.t("transport." + key, None, **params)

    validators = {
        POLICY_KEY: _policy_validator(host, tr),
        NETS_KEY: clean_networks,
        PROXIES_KEY: clean_networks,
        HSTS_KEY: lambda v: v in (True, 1, "1", "true", "on", "yes"),
    }
    host.add_settings_tab(TAB, "Connection security", admin_only=True, group="admin")
    for key, dflt in DEFAULTS.items():
        host.add_config_key(key, default=dflt, validate=validators[key])
    for key, label, kind, extra in FIELDS:
        host.add_settings_field(key=key, label=label, kind=kind, pane=TAB, **extra)
    exempt = list(EXEMPT)

    def add_exempt(prefix):
        """! @brief Always serve paths under `prefix`, whatever the policy: a module's routes that
        are sealed end to end, or public and secret-free. Absolute, like add_public_prefix."""
        prefix = str(prefix or "")
        if not prefix.startswith("/api/"):
            raise ValueError("an exempt prefix is an /api/ path")
        if prefix not in exempt:
            exempt.append(prefix)

    # parsed lists, re-parsed only when the saved text changes
    cache = {"lock": threading.Lock()}

    def nets(key):
        raw = host.config.get(key, DEFAULTS[key])
        hit = cache.get(key)
        if hit is not None and hit[0] == raw:
            return hit[1]
        try:
            parsed = parse_networks(raw)
        except ValueError as e:             # a hand-edited config file: keep serving, say why
            log.error("transport: %s: %s" % (key, e))
            parsed = []
        with cache["lock"]:
            cache[key] = (raw, parsed)
        return parsed

    def policy():
        p = host.config.get(POLICY_KEY, "allow")
        return p if p in POLICIES else "allow"

    warned = set()

    def untrusted(peer, proto):
        if peer not in warned and len(warned) < 64:
            warned.add(peer)
            log.warning("transport: X-Forwarded headers%s from %s ignored: it is not in Trusted "
                        "proxies, so requests through it count as plain HTTP from the proxy. A "
                        "reverse proxy of yours: add it there (Settings)."
                        % (" (%s)" % proto if proto else "", peer))

    host.app.wsgi_app = ProxyHeaders(host.app.wsgi_app, lambda: nets(PROXIES_KEY), untrusted)

    def untrusted_proxy():
        """! @brief The current request came through an address that sent forwarded headers
        but is not a trusted proxy: that address, else None."""
        return request.environ.get("cim.untrusted_proxy") or None

    def verdict():
        """! @brief (accepted, secure, local) for the current request."""
        secure = request.is_secure
        local = is_local(parse_ip(request.remote_addr), policy(), nets(NETS_KEY))
        return secure or local, secure, local

    def protected():
        """! @brief Could someone on the network have read or changed the current request?
        False means no: HTTPS, this machine, or a network the admin treats as local (a VPN)
        - whatever the plain-HTTP policy. For steps that must not be tampered with (confirming
        a device's check words)."""
        return request.is_secure or is_local(parse_ip(request.remote_addr), "local", nets(NETS_KEY))

    def gate():
        """! @brief before_request, ahead of the sign-in gate: refuse plain HTTP the policy
        doesn't allow, before any cookie is looked at or a sign-in form is served."""
        if policy() == "allow" or request.path.startswith(tuple(exempt)):
            return None
        ok, _, _ = verdict()
        if ok:
            return None
        g.cim_transport_refused = True
        if request.path.startswith("/api/") or request.accept_mimetypes.best == "application/json":
            return jsonify({"success": False, "ok": False, "transport": "refused",
                            "error": tr("refused.api")}), 403
        ways = "".join("<li>%s</li>" % tr("refused.way_" + w) for w in ("https", "link", "vpn"))
        html = _PAGE.format(title=tr("refused.title"), why=tr("refused.why"), ways=ways,
                            admin=tr("refused.admin"))
        return html, 403, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}

    host.app.before_request_funcs.setdefault(None, []).insert(0, gate)

    @host.app.after_request
    def _hsts(resp):
        if request.is_secure and host.config.get(HSTS_KEY, True):
            resp.headers.setdefault("Strict-Transport-Security", HSTS_VALUE)
        return resp

    def api_policy():
        """! @brief Public: may this client use plain HTTP here? The uploader and the desktop
        app ask before sending a password, and use the link when the answer is no.
        Carries no address and nothing secret."""
        ok, secure, local = verdict()
        return jsonify({"ok": True, "policy": policy(), "secure": secure, "local": local,
                        "accepted": ok})

    def api_trust_proxy():
        """! @brief Admin: add the reverse proxy THIS request came through to Trusted proxies.
        Only that address - the one that just sent forwarded headers and was not believed -
        never one from the body, so it is the admin's own proxy that gets trusted. Not
        through an untrusted proxy (already trusted meanwhile): nothing to do, ok."""
        proxy = untrusted_proxy()
        if not proxy:
            return jsonify({"ok": True, "proxy": None})
        cur = host.config.get(PROXIES_KEY, DEFAULTS[PROXIES_KEY]) or ""
        new = clean_networks(", ".join(x for x in (cur, proxy) if x))
        host.set_config(PROXIES_KEY, new)
        log.info("transport: %s added to Trusted proxies by an admin" % proxy)
        return jsonify({"ok": True, "proxy": proxy, "trusted_proxies": new})
    host.add_route("/api/transport/trust_proxy", api_trust_proxy, methods=["POST"], admin=True)

    host.add_public_prefix(PUB_PREFIX)
    host.add_route(PUB_PREFIX + "policy", api_policy, methods=["GET"])
    host.provide_service("transport", {"policy": policy, "verdict": verdict, "exempt": add_exempt,
                                       "protected": protected, "untrusted_proxy": untrusted_proxy})


def _policy_validator(host, tr):
    """! @brief Settings validator for the policy: a known value, and never one that would
    refuse the admin's own connection while they save it (they'd be locked out of the
    page that could undo it)."""
    def check(v):
        v = str(v or "allow").strip().lower()
        if v not in POLICIES:
            raise ValueError(tr("err.bad_policy"))
        try:
            if has_request_context() and not request.is_secure:
                svc_nets = host.config.get(NETS_KEY, "")
                if not is_local(parse_ip(request.remote_addr), v, parse_networks(svc_nets)):
                    raise ValueError(tr("err.lockout", address=request.remote_addr or "?"))
        except ValueError:
            raise
        except Exception:
            pass
        return v
    return check