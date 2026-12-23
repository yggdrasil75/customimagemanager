"""! @file
@brief The app's own HTTPS port and the certificate it answers with.

Two kinds of certificate:

  * yours: a PEM certificate (the full chain) and its key from a real authority, such as
    certbot's fullchain.pem and privkey.pem. A renewed file is picked up while running;
  * signed here: a private authority made for this install (<media>/.cim/tls/ca.pem, its
    key sealed with the install's secret key) signs a certificate for every name and
    address of this machine, again at each start and before it runs out. A device that
    installs ca.pem once trusts every later one, and its browser stops warning.

Served by werkzeug's threaded server on a fixed set of threads. The TLS handshake runs on
the request's thread, never on the accepting one, so a client that stalls holds up nobody.
"""
import datetime
import ipaddress
import os
import socket
import ssl
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor

from werkzeug.serving import ThreadedWSGIServer, WSGIRequestHandler

from optional_deps import optional_import

x509, HAVE_CRYPTO = optional_import("cryptography.x509")
if HAVE_CRYPTO:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

DAY = datetime.timedelta(days=1)
## @brief Days a signed certificate runs (phones refuse longer ones), and when a new one is made.
LEAF_DAYS, RENEW_DAYS = 397, 30
CA_DAYS = 3650
## @brief Seconds a client may take over the handshake, and then over each read or write.
HANDSHAKE_TIMEOUT, IO_TIMEOUT = 15, 120
# ponytail: a fixed pool and a connection per request (werkzeug closes each one); a reverse
# proxy in front is faster for a busy public server
THREADS = 48


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def _pem_key(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def _write(path, data):
    """! @brief Write a file whole or not at all, readable by this user only."""
    tmp = path + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _builder(subject, issuer, public_key, days):
    now = _now()
    name = lambda cn: x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn[:64])])
    return (x509.CertificateBuilder().subject_name(name(subject) if isinstance(subject, str) else subject)
            .issuer_name(name(issuer) if isinstance(issuer, str) else issuer)
            .public_key(public_key).serial_number(x509.random_serial_number())
            .not_valid_before(now - DAY).not_valid_after(now + days * DAY))


def _usage(**on):
    keys = ("digital_signature", "content_commitment", "key_encipherment", "data_encipherment", "key_agreement",
            "key_cert_sign", "crl_sign", "encipher_only", "decipher_only")
    return x509.KeyUsage(**{k: on.get(k, False) for k in keys})


class Authority:
    """! @brief This install's own certificate authority, kept in `folder`.
    @param seal / unseal  how its private key is stored (host.core.seal / unseal)."""

    def __init__(self, folder, seal, unseal):
        self.cert_path, key_path = os.path.join(folder, "ca.pem"), os.path.join(folder, "ca.key")
        try:
            with open(self.cert_path, "rb") as f:
                self.cert = x509.load_pem_x509_certificate(f.read())
            with open(key_path, encoding="ascii") as f:
                self.key = serialization.load_pem_private_key(unseal(f.read()).encode("ascii"), None)
        except FileNotFoundError:
            self.cert = None
        if self.cert is None or self.cert.not_valid_after_utc < _now() + LEAF_DAYS * DAY:
            os.makedirs(folder, exist_ok=True)
            self.key = ec.generate_private_key(ec.SECP256R1())
            pub, cn = self.key.public_key(), "Media Library CA (%s)" % socket.gethostname()
            self.cert = (_builder(cn, cn, pub, CA_DAYS)
                         .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                         .add_extension(_usage(key_cert_sign=True, crl_sign=True), critical=True)
                         .add_extension(x509.SubjectKeyIdentifier.from_public_key(pub), critical=False)
                         .sign(self.key, hashes.SHA256()))
            _write(key_path, seal(_pem_key(self.key).decode("ascii")).encode("ascii"))
            _write(self.cert_path, self.cert.public_bytes(serialization.Encoding.PEM))

    def sign(self, names):
        """! @brief A certificate and a fresh key for host names and addresses. @return (pem chain, pem key)"""
        key, alt = ec.generate_private_key(ec.SECP256R1()), []
        for n in names:
            try:
                alt.append(x509.IPAddress(ipaddress.ip_address(n)))
            except ValueError:
                alt.append(x509.DNSName(n))
        cert = (_builder(names[0], self.cert.subject, key.public_key(), LEAF_DAYS)
                .add_extension(x509.SubjectAlternativeName(alt), critical=False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(_usage(digital_signature=True), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()),
                               critical=False)
                .sign(self.key, hashes.SHA256()))
        return b"".join(c.public_bytes(serialization.Encoding.PEM) for c in (cert, self.cert)), _pem_key(key)


def machine_names(extra=(), addresses=()):
    """! @brief What this machine is reached by: `extra` first, its host names, its addresses."""
    host = socket.gethostname().lower()
    out = [*extra, host, socket.getfqdn().lower()]
    if "." not in host:
        out.append(host + ".local")
    out += ["localhost", "127.0.0.1", "::1", *sorted(str(a) for a in addresses)]
    # an underscore or a trailing ".arpa" is no host name a certificate can carry
    return list(dict.fromkeys(n for n in out if n and "_" not in n and n.isascii() and not n.endswith(".arpa")))


def make_context(cert_file, key_file=None):
    """! @brief A server context for a certificate file and its key.
    @throws OSError / ssl.SSLError when they can't be read or don't belong together."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    # password: an encrypted key must fail here, not ask on the server's terminal
    ctx.load_cert_chain(cert_file, key_file or None, password=lambda: "")
    return ctx


class Certificate:
    """! @brief The certificate in use, renewed while the server runs.
    @param files      (certificate, key) paths of the admin's own, or None to sign here.
    @param authority  fn() -> Authority; @param names  fn() -> [name or address]."""

    def __init__(self, files, authority, names, log):
        self.files, self.authority, self.names, self.log = files, authority, names, log
        self.lock = threading.Lock()
        self.until = self.stamp = self.failed = None
        self.issuer = ""
        self._load()

    def _file_stamp(self):
        return tuple(os.stat(p).st_mtime_ns for p in self.files if p)

    def _load(self):
        if self.files:
            stamp = self._file_stamp()
            ctx = make_context(*self.files)
            with open(self.files[0], "rb") as f:
                pem = f.read()
        else:
            stamp = None
            pem, key = self.authority().sign(self.names())
            # the ssl module only loads files: these exist for the length of this block
            with tempfile.TemporaryDirectory(prefix="cim-tls-") as d:
                _write(os.path.join(d, "c.pem"), pem)
                _write(os.path.join(d, "k.pem"), key)
                ctx = make_context(os.path.join(d, "c.pem"), os.path.join(d, "k.pem"))
        self.ctx, self.stamp = ctx, stamp
        if HAVE_CRYPTO:
            cert = x509.load_pem_x509_certificate(pem)
            self.until, self.issuer = cert.not_valid_after_utc, cert.issuer.rfc4514_string()

    def _stale(self):
        if self.files:
            return self._file_stamp() not in (self.stamp, self.failed)
        return self.until < _now() + RENEW_DAYS * DAY

    def context(self):
        """! @brief The context for a new connection; one that can't be renewed stays in use."""
        with self.lock:
            try:
                if self._stale():
                    self._load()
                    self.log.info("https: certificate renewed")
            except Exception as e:
                if self.files:                  # half-copied files: again once they change
                    try:
                        self.failed = self._file_stamp()
                    except OSError:
                        return self.ctx
                self.log.error("https: the certificate could not be renewed, the old one stays: %s" % e)
            return self.ctx


class _Handler(WSGIRequestHandler):
    timeout = IO_TIMEOUT

    def make_environ(self):
        """! @brief The WSGI environ, marked as this port's (module.py keeps HSTS off for it)."""
        return dict(super().make_environ(), **{"cim.own_https": True})

    def log(self, type, message, *args):
        """! @brief Nothing per request, as on the plain port."""


class Server(ThreadedWSGIServer):
    """! @brief The HTTPS port. The socket is bound by the caller, so a taken port raises there."""

    def __init__(self, sock, app, certificate):
        host, port = sock.getsockname()[:2]
        super().__init__(host, port, app, _Handler, fd=sock.fileno())
        self.certificate = certificate
        self.ssl_context = certificate.context()        # makes werkzeug say https in the environ
        self.pool = ThreadPoolExecutor(THREADS, thread_name_prefix="https")

    def process_request(self, request, client_address):
        """! @brief Hand an accepted connection to the pool."""
        self.pool.submit(self.process_request_thread, request, client_address)

    def finish_request(self, request, client_address):
        """! @brief (pool thread) The handshake, then the request."""
        request.settimeout(HANDSHAKE_TIMEOUT)
        try:
            tls = self.certificate.context().wrap_socket(request, server_side=True)
        except (OSError, ValueError):           # not TLS, a scanner, a browser that refused the certificate
            return
        with tls:
            super().finish_request(tls, client_address)

    def handle_error(self, request, client_address):
        """! @brief A dropped connection is no error of the server's; the app logs its own."""

    def server_close(self):
        """! @brief Close the port and let running requests finish."""
        super().server_close()
        if hasattr(self, "pool"):
            self.pool.shutdown(wait=False, cancel_futures=True)


class Runner:
    """! @brief Owns the HTTPS server and its thread."""

    def __init__(self, app, log):
        self.app, self.log = app, log
        self.server = self.thread = self.certificate = None
        self.error = ""

    def start(self, port, certificate, host="0.0.0.0"):
        """! @brief Serve on `port`. @throws OSError when it is taken."""
        self.stop()
        with socket.create_server((host, port), backlog=128) as sock:
            self.server = Server(sock, self.app, certificate)
        self.certificate = certificate
        self.thread = threading.Thread(target=self.server.serve_forever, name="https-server", daemon=True)
        self.thread.start()

    def stop(self):
        """! @brief Stop serving (nothing when it does not run)."""
        if self.server is not None:
            self.server.shutdown()
            self.thread.join(timeout=10)
        self.server = self.thread = self.certificate = None
