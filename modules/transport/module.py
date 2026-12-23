"""! @file
@brief Connection security: who may use this server over plain HTTP, which proxies
are believed about the client's address and scheme, the app's own HTTPS port, and HSTS.
======================================================================
The app's main port speaks plain HTTP (waitress). From another machine a connection is
only private when something encrypts it:

  * the app's own HTTPS port ("HTTPS port", off by default): https.py, with your
    certificate or one signed by this install's own authority, whose certificate
    (GET /api/transport/pub/ca.crt) is installed once on each device;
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
browser that has seen the HTTPS address never falls back to plain HTTP for it. Not on the
app's own HTTPS port: HSTS covers every port of a host name, and would turn the plain
port beside it into an address that never answers.
"""

import ipaddress
import os
import re
import socket
import threading
import time

from flask import g, has_request_context, jsonify, request, send_file

from . import https

MANIFEST = {
    "id":          "transport",
    "name":        "Connection security",
    "version":     "1.1.0",
    "description": "An HTTPS port with its certificates, refuse plain HTTP from other machines, trust only "
                   "listed proxies, HSTS.",
    "core":        False,
    "requires":    ["auth"],
    "pip":         [],
    "pip_optional": ["cryptography"],
    "assets":      [],
}

POLICY_KEY, NETS_KEY, PROXIES_KEY, HSTS_KEY = (
    "http_from_others", "trusted_networks", "trusted_proxies", "hsts")
POLICIES = ("allow", "private", "local")
TAB = "transport"
DEFAULTS = {POLICY_KEY: "allow", NETS_KEY: "", PROXIES_KEY: "127.0.0.1, ::1", HSTS_KEY: True}
PORT_KEY, CERT_KEY, CERTKEY_KEY, NAMES_KEY = "https_port", "https_cert", "https_key", "https_names"
HTTPS_DEFAULTS = {PORT_KEY: 0, CERT_KEY: "", CERTKEY_KEY: "", NAMES_KEY: ""}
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
        "help": "Reverse proxies whose X-Forwarded-For / -Proto headers are believed: addresses, "
                "networks (172.16.0.0/12 for Docker) or host names (nginx, proxy.lan). The address "
                "the proxy connects to this app FROM, not its public URL. Comma separated. Empty: none."}),
    (HSTS_KEY, "HSTS on HTTPS", "toggle", {
        "help": "Browsers that saw the HTTPS address keep using HTTPS for it."}),
    (PORT_KEY, "HTTPS port", "number", {
        "help": "The app answers HTTPS here by itself, e.g. 8443 (docker: publish the port too). 0: off."}),
    (CERT_KEY, "Certificate file", "text", {
        "help": "PEM with the full chain (certbot: fullchain.pem); a renewed file is picked up. "
                "Empty: signed by this server's own authority, which each device installs once."}),
    (CERTKEY_KEY, "Key file", "text", {
        "help": "PEM (certbot: privkey.pem). Empty when the certificate file holds the key."}),
    (NAMES_KEY, "More names for the certificate", "text", {
        "help": "Host names and addresses people use for this server besides its own, for a certificate "
                "signed here. Comma separated."}),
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


_HOSTNAME = re.compile(r"^(?=.{1,253}$)[a-z0-9_](?:[a-z0-9_-]{0,62}[a-z0-9_])?"
                       r"(?:\.[a-z0-9_](?:[a-z0-9_-]{0,62}[a-z0-9_])?)*\.?$")


def _entry_host(part):
    """! @brief The host of one list entry as people paste it: a bare address or network,
    a host name, host:port, or a URL (https://proxy.lan:443/path) -> "proxy.lan".
    A network ("10.0.0.0/8") comes back unchanged."""
    s = str(part or "").strip()
    if "://" in s:
        s = s.split("://", 1)[1]
    s = s.rsplit("@", 1)[-1]                       # user:pass@host
    if "/" in s:
        head, tail = s.split("/", 1)
        # keep a prefix length (10.0.0.0/8, fd00::/8); drop a URL path
        if not tail.isdigit():
            s = head
    if s.startswith("["):                          # [::1]:443
        return s[1:].split("]", 1)[0]
    if s.count(":") == 1:                          # host:port (IPv6 has several colons)
        s = s.split(":", 1)[0]
    return s


def _resolve(host):
    """! @brief A host name's addresses as single-address networks.
    @throws ValueError when it doesn't resolve."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        infos = []
    nets = []
    for info in infos:
        ip = parse_ip(info[4][0])
        if ip is not None:
            n = ipaddress.ip_network(ip)
            if n not in nets:
                nets.append(n)
    if not nets:
        raise ValueError("host name does not resolve: %r" % host)
    return nets


def _parse_entry(part):
    """! @brief One entry -> ([ip_network], hostname or None).
    @throws ValueError when it is neither an address, a network nor a host that resolves."""
    try:
        return [ipaddress.ip_network(part, strict=False)], None
    except ValueError:
        pass
    host = _entry_host(part)
    try:
        return [ipaddress.ip_network(host, strict=False)], None
    except ValueError:
        pass
    ip = parse_ip(host)
    if ip is not None:
        return [ipaddress.ip_network(ip)], None
    name = host.lower()
    if not _HOSTNAME.match(name):
        raise ValueError("not an address, network or host name: %r" % part)
    return _resolve(name), name.rstrip(".")


def parse_networks(text, on_error=None):
    """! @brief "10.8.0.0/24, 100.64.0.0/10, ::1, nginx, https://proxy.lan" (commas, spaces
    or lines) -> [ip_network]. Host names and URLs are resolved to their current addresses.
    @param on_error  fn(message) to skip a bad entry and go on; None raises instead.
    @throws ValueError naming the first entry that isn't usable (on_error None)."""
    out = []
    for part in str(text or "").replace(",", " ").split():
        try:
            nets, _ = _parse_entry(part)
        except ValueError as e:
            if on_error is None:
                raise
            on_error(str(e))
            continue
        out.extend(n for n in nets if n not in out)
    return out


def has_hostnames(text):
    """! @brief Does the list name a host (whose addresses can change: a container, DHCP)?"""
    for part in str(text or "").replace(",", " ").split():
        try:
            ipaddress.ip_network(part, strict=False)
            continue
        except ValueError:
            pass
        host = _entry_host(part)
        try:
            ipaddress.ip_network(host, strict=False)
        except ValueError:
            if parse_ip(host) is None:
                return True
    return False


def clean_networks(text):
    """! @brief Settings validator: the list re-joined in a canonical form. Addresses and
    networks are normalised; a host name (from a URL too) is kept as a name and
    resolved again while running, so a proxy whose address changes stays trusted.
    @throws ValueError for an entry that isn't usable (a name that doesn't resolve now)."""
    out = []
    for part in str(text or "").replace(",", " ").split():
        nets, name = _parse_entry(part)
        if name is not None:
            item = name
        else:
            n = nets[0]
            item = str(n) if n.num_addresses > 1 else str(n.network_address)
        if item not in out:
            out.append(item)
    return ", ".join(out)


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
def client_ip(environ, trusted):
    """! @brief The client's address: the peer's, or behind a trusted proxy the right-most
    X-Forwarded-For entry that is not itself a trusted proxy."""
    addr = environ.get("REMOTE_ADDR", "")
    if in_any(parse_ip(addr), trusted):
        for h in reversed([h for h in environ.get("HTTP_X_FORWARDED_FOR", "").split(",") if h.strip()]):
            ip = parse_ip(h)
            if ip is None:
                break                       # garbage: keep the last good address
            addr = str(ip)
            if not in_any(ip, trusted):
                break
    return addr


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
            hops = environ.get("HTTP_X_FORWARDED_FOR", "").replace(",", " ").strip()
            environ["REMOTE_ADDR"] = client_ip(environ, trusted)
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


# -- the HTTPS port's settings -----------------------------------------------------
def _port(v):
    """! @brief Settings validator: a port number, 0 for off."""
    try:
        n = int(float(v or 0))
    except (TypeError, ValueError):
        n = -1
    if not 0 <= n <= 65535:
        raise ValueError("must be a port number, or 0 for off")
    return n


def _pem_file(v):
    """! @brief Settings validator: the path of a file the server can read, or ""."""
    v = str(v or "").strip()
    if v:
        try:
            with open(v, "rb") as f:
                if b"-----BEGIN " not in f.read(1 << 20):
                    raise ValueError("not a PEM file: %s" % v)
        except OSError as e:
            raise ValueError("can't read %s: %s" % (v, e.strerror or e))
    return v


def clean_names(text):
    """! @brief Settings validator: host names and addresses (or the URLs they were copied
    from) as a comma separated list. @throws ValueError for anything else."""
    out = []
    for part in str(text or "").replace(",", " ").split():
        name = _entry_host(part).lower().rstrip(".")
        ip = parse_ip(name)
        # a wildcard is fine as the first label
        if ip is None and ("_" in name or not _HOSTNAME.match(name[2:] if name.startswith("*.") else name)):
            raise ValueError("not a host name or address: %r" % part)
        name = str(ip) if ip is not None else name
        if name not in out:
            out.append(name)
    return ", ".join(out)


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
        PORT_KEY: _port, CERT_KEY: _pem_file, CERTKEY_KEY: _pem_file, NAMES_KEY: clean_names,
    }
    pending = {"timer": None}

    def https_changed(_new, _old):
        """! @brief A saved HTTPS setting: restart the port once the whole save has landed."""
        if pending["timer"] is not None:
            pending["timer"].cancel()
        pending["timer"] = threading.Timer(0.5, https_apply)
        pending["timer"].daemon = True
        pending["timer"].start()

    host.add_settings_tab(TAB, "Connection security", admin_only=True, group="admin")
    for key, dflt in DEFAULTS.items():
        host.add_config_key(key, default=dflt, validate=validators[key])
    for key, dflt in HTTPS_DEFAULTS.items():
        host.add_config_key(key, default=dflt, validate=validators[key], on_change=https_changed)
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

    # parsed lists, re-parsed when the saved text changes, and every few minutes when the
    # list names hosts (a proxy container's address changes when it is recreated)
    cache = {"lock": threading.Lock()}
    logged = set()

    def nets(key):
        raw = host.config.get(key, DEFAULTS[key])
        hit = cache.get(key)
        now = time.monotonic()
        if hit is not None and hit[0] == raw and (not hit[2] or now - hit[3] < OWN_TTL):
            return hit[1]

        def bad(msg):                       # a hand-edited file, a host that's down: skip it, say why
            if (key, msg) not in logged and len(logged) < 64:
                logged.add((key, msg))
                log.error("transport: %s: %s" % (key, msg))
        parsed = parse_networks(raw, on_error=bad)
        with cache["lock"]:
            cache[key] = (raw, parsed, has_hostnames(raw), now)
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
        if request.is_secure and not request.environ.get("cim.own_https") and host.config.get(HSTS_KEY, True):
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

    # -- the app's own HTTPS port (https.py) ----------------------------------------
    # host.app is called per request, so whatever wraps wsgi_app later (remote_access) is in
    runner = https.Runner(host.app, log)
    tls_dir = os.path.join(os.path.abspath(host.media_dir), ".cim", "tls")

    def https_apply():
        """! @brief Start, restart or stop the HTTPS port to match the settings."""
        runner.stop()
        runner.error = ""
        cfg = {k: host.config.get(k) or d for k, d in HTTPS_DEFAULTS.items()}
        if not cfg[PORT_KEY]:
            return
        try:
            if not cfg[CERT_KEY] and not https.HAVE_CRYPTO:
                raise RuntimeError("signing a certificate needs the cryptography package")
            files = (cfg[CERT_KEY], cfg[CERTKEY_KEY]) if cfg[CERT_KEY] else None
            extra = [n for n in cfg[NAMES_KEY].replace(",", " ").split()]
            runner.start(cfg[PORT_KEY], https.Certificate(
                files, lambda: https.Authority(tls_dir, host.core.seal, host.core.unseal),
                lambda: https.machine_names(extra, own_addresses()), log))
            log.info("https: serving on port %d (%s)" % (cfg[PORT_KEY], runner.certificate.issuer))
        except Exception as e:              # a taken port, a key that isn't the certificate's
            runner.error = str(e)
            log.error("https: not started: %s" % e)
    host.on_startup(https_apply)

    def https_view():
        """! @brief The HTTPS status in the settings tab."""
        cert = runner.certificate
        if cert is None:
            state = {"value": tr("https.failed", error=runner.error), "tone": "danger"} if runner.error \
                else {"value": tr("https.off"), "tone": "muted"}
            return {"rows": [{"label": tr("https.port"), **state}]}
        view = {"rows": [{"label": tr("https.port"), "value": tr("https.on", port=runner.server.port), "tone": "ok"}]}
        if cert.until is not None:
            soon = cert.until < https._now() + 14 * https.DAY
            view["rows"] += [{"label": tr("https.signed_by"), "value": cert.issuer},
                             {"label": tr("https.until"), "value": cert.until.strftime("%Y-%m-%d"),
                              "tone": "danger" if soon else None}]
        if not cert.files:
            view["lines"] = [tr("https.install_ca")]
            view["link"] = {"url": PUB_PREFIX + "ca.crt", "label": tr("https.ca_link")}
        return view

    host.add_settings_section(TAB, "https", title="HTTPS", status=https_view)

    def api_ca():
        """! @brief Public: the certificate of this install's own authority, to install on a
        device. It holds no secret; 404 before one was made."""
        path = os.path.join(tls_dir, "ca.pem")
        if not os.path.exists(path):
            return jsonify({"success": False, "error": tr("https.no_ca")}), 404
        return send_file(path, mimetype="application/x-x509-ca-cert", as_attachment=True,
                         download_name="media-library-ca.crt")

    host.add_public_prefix(PUB_PREFIX)
    host.add_route(PUB_PREFIX + "ca.crt", api_ca, methods=["GET"])
    host.add_route(PUB_PREFIX + "policy", api_policy, methods=["GET"])
    host.provide_service("transport", {"policy": policy, "verdict": verdict, "exempt": add_exempt,
                                       "protected": protected, "untrusted_proxy": untrusted_proxy,
                                       # for a WSGI wrapper outside the one above (remote_access)
                                       "client_ip": lambda environ: client_ip(environ, nets(PROXIES_KEY))})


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
                if not is_local(parse_ip(request.remote_addr), v,
                                parse_networks(svc_nets, on_error=lambda _m: None)):
                    raise ValueError(tr("err.lockout", address=request.remote_addr or "?"))
        except ValueError:
            raise
        except Exception:
            pass
        return v
    return check