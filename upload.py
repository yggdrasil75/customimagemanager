"""! @file
@brief Command-line bulk uploader (standard library only, Python 3.6+).

Runs on an old machine with nothing but Python: urllib.request, a small
streaming multipart encoder and, for big files, the server's chunked upload
sessions (/api/upload/session) with resume after a dropped connection.

Away from home: paired once with the server (--pair, like the phone app), it
reaches a server that has no public address over Remote access's direct link
(--link). That part needs the `cryptography` package and Python 3.7+, or the
self-contained `cim-upload` executable (packaging/build_upload.py), which has
everything inside. Without a pairing nothing changes.

Google Takeout (--takeout): point it at the downloaded takeout-*.zip files or
the extracted folder; each photo goes up with its date, place, description,
people, favourite flag and albums from the Takeout sidecars.

Exit codes: 0 all uploaded (or expected duplicates), 1 some failed after
retries, 2 all failed (connection or configuration).
"""

import argparse
import asyncio
import base64
import getpass
import hashlib
import http.client
import http.cookiejar
import ipaddress
import importlib.util
import json
import os
import re
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from enum import Enum
import zipfile
import zlib
import tempfile
import shutil

# same as auth.COOKIE_NAME on the server
COOKIE_NAME = "cim_session"
## @brief Files above this go through chunked sessions when the server offers them.
CHUNKED_OVER = 8 * 1024 * 1024
## @brief Consecutive failed chunk sends before a chunked upload gives up (the
# file-level retry then resumes the same session).
CHUNK_RETRIES = 5


class AuthError(Exception):
    """! @brief The uploader could not get or refresh a server session."""


class TransportError(Exception):
    """! @brief The request never got an HTTP answer (connection refused / reset, timeout)."""


def log_error(msg):
    """! @brief Print a warning line to stderr."""
    print("  [!] {}".format(msg), file=sys.stderr)


def _json(raw):
    """! @brief Decode a JSON body, {} when it is not JSON."""
    try:
        out = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        return out if isinstance(out, dict) else {}
    except Exception:
        return {}


class Session(object):
    """! @brief The uploader's authenticated connection: session cookie plus the CSRF
    token every POST / PUT must echo.

    One opener (with a cookie jar) is shared by all workers; login and re-login
    happen under a lock. A 401 mid-run triggers one re-login and a retry. With
    auth off on the server, no credentials are sent.
    """

    def __init__(self, base_url, username="", password="", verify=True, opener=None):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.jar = http.cookiejar.CookieJar()
        handlers = [urllib.request.HTTPCookieProcessor(self.jar)]
        if not verify:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        if is_loopback_url(self.base_url):
            # this machine (the link's own port too): an http_proxy from the environment
            # can't reach it, and a proxy refuses such requests (a 403 of its own)
            handlers.append(urllib.request.ProxyHandler({}))
        self.opener = opener or urllib.request.build_opener(*handlers)
        self.csrf = ""
        self.auth_enabled = False
        self.user = None
        self.config = {}
        ## @brief How many files this run sends: a big run lets the server's other uploads go first.
        self.batch = 0
        self._lock = threading.Lock()
        # Bumped per login, so a 401 from a request sent before someone else's
        # re-login just retries.
        self._generation = 0

    def raw(self, method, path, body=None, headers=None, timeout=60):
        """! @brief One HTTP request, no auth handling.
        @param body  bytes, a file-like object with read() (Content-Length in
                     headers), or None.
        @return (status, response bytes).
        @throws TransportError when no HTTP answer came back.
        """
        req = urllib.request.Request(self.base_url + path, data=body,
                                     headers=dict(headers or {}), method=method)
        try:
            resp = self.opener.open(req, timeout=timeout)
            try:
                return resp.getcode(), resp.read()
            finally:
                resp.close()
        except urllib.error.HTTPError as e:
            try:
                return e.code, e.read()
            finally:
                e.close()
        except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
            raise TransportError(str(getattr(e, "reason", None) or e))

    def request(self, method, path, body=None, headers=None, timeout=60):
        """! @brief A request with the CSRF header, re-logging in once on a 401 / 403.
        @param body  bytes, or a zero-argument callable returning a fresh body (a
                     stream can only be sent once, a retry needs a new one).
        @return (status, decoded JSON dict).
        """
        for attempt in (1, 2):
            gen = self._generation
            h = dict(headers or {})
            if method not in ("GET", "HEAD"):
                h.update(self.headers())
            data = body() if callable(body) else body
            status, raw = self.raw(method, path, data, h, timeout)
            if status in AUTH_STATUS_CODES and self.auth_enabled and attempt == 1:
                if self.relogin(gen):
                    continue
            return status, _json(raw)
        return status, _json(raw)

    __call__ = request

    def probe(self):
        """! @brief Ask whether the server has auth on (an old server without the endpoint counts as off)."""
        try:
            status, raw = self.raw("GET", "/api/auth/config", timeout=30)
        except TransportError as e:
            raise AuthError("cannot reach server at {}: {}".format(self.base_url, e))
        if status == 404:
            self.auth_enabled = False
            return {"enabled": False, "mode": "none", "legacy": True}
        cfg = _json(raw)
        if not cfg:
            said = _one_line((raw or b"")[:160].decode("utf-8", "replace"))
            hint = "is --url pointing at the Media Manager?"
            if "not reachable through the link" in said:
                hint = ("the server lets this app's key reach only its family-share paths; pair it "
                        "as a device (My devices) with --pair")
            elif _proxy_env(self.base_url):
                hint = "an HTTP proxy is set ({}); add this host to no_proxy".format(
                    _proxy_env(self.base_url))
            raise AuthError(
                "unexpected response from {}/api/auth/config (HTTP {}{}); {}".format(
                    self.base_url, status, ": " + said if said else "", hint))
        self.auth_enabled = bool(cfg.get("enabled"))
        return cfg

    def server_config(self):
        """! @brief The server's upload offer ({} from an old server without sessions)."""
        try:
            status, body = self.request("GET", "/api/upload/config", timeout=30)
        except TransportError:
            return {}
        self.config = body if status == 200 and body.get("success") else {}
        return self.config

    def login(self):
        """! @brief Log in; store the session cookie and CSRF token."""
        with self._lock:
            self._login_locked()

    def _login_locked(self):
        if not self.username:
            raise AuthError(
                "server requires authentication but no username was given "
                "(use --username, or set CIM_USERNAME)")
        payload = json.dumps({"username": self.username,
                              "password": self.password}).encode("utf-8")
        try:
            status, raw = self.raw("POST", "/api/auth/login", payload,
                                   {"Content-Type": "application/json"}, timeout=60)
        except TransportError as e:
            raise AuthError("login request failed: {}".format(e))
        body = _json(raw)
        if status == 401:
            raise AuthError("invalid credentials for user {!r}".format(self.username))
        if status != 200:
            detail = body.get("error", "") or raw.decode("utf-8", "replace").strip()[:200]
            raise AuthError("login failed (HTTP {})".format(status)
                            + (": {}".format(detail) if detail else ""))
        if not body:
            raise AuthError("login succeeded but response was not JSON")
        self.csrf = body.get("csrf", "")
        self.user = body.get("user")
        if not self.csrf:
            raise AuthError("login succeeded but server returned no CSRF token")
        if not any(c.name == COOKIE_NAME for c in self.jar):
            raise AuthError("login succeeded but no session cookie was set")
        self._generation += 1

    def relogin(self, seen_generation):
        """! @brief Log in again after a 401, unless another worker already did.
        @param seen_generation  the generation the caller's request used.
        @return True when a usable session exists.
        """
        with self._lock:
            if self._generation != seen_generation:
                return True
            try:
                self._login_locked()
                return True
            except AuthError as e:
                log_error("re-authentication failed: {}".format(e))
                return False

    @property
    def generation(self):
        return self._generation

    def headers(self):
        """! @brief Headers for a POST / PUT (CSRF when signed in, the size of an upload run)."""
        h = {"X-CSRF-Token": self.csrf} if self.csrf else {}
        if self.batch:
            h["X-Upload-Count"] = str(self.batch)
        return h

    def logout(self):
        """! @brief End the server-side session (best effort)."""
        if not self.csrf:
            return
        try:
            self.raw("POST", "/api/auth/logout", b"", self.headers(), timeout=15)
        except TransportError:
            pass


def _quote_param(value):
    """! @brief A multipart header parameter value, quoted (quotes and newlines escaped)."""
    return str(value).replace("\\", "\\\\").replace('"', "%22").replace("\r", "%0D").replace("\n", "%0A")


class StreamingMultipart(object):
    """! @brief A multipart/form-data body streamed from disk: preamble, the file in
    1 MiB pieces, epilogue. Iterable, and file-like (read(n)) for http.client.
    """

    _CHUNK = 1024 * 1024

    def __init__(self, fields, file_field, filepath, filename, boundary=None):
        self.boundary = boundary or "----cimuploader" + os.urandom(16).hex()
        self._filepath = filepath
        pre = []
        for name, value in fields.items():
            pre.append(
                "--{b}\r\nContent-Disposition: form-data; name=\"{n}\"\r\n\r\n{v}\r\n".format(
                    b=self.boundary, n=_quote_param(name), v=value))
        pre.append(
            "--{b}\r\nContent-Disposition: form-data; name=\"{n}\"; filename=\"{f}\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n".format(
                b=self.boundary, n=_quote_param(file_field), f=_quote_param(filename)))
        self._preamble = "".join(pre).encode("utf-8")
        self._epilogue = "\r\n--{}--\r\n".format(self.boundary).encode("utf-8")
        self.content_type = "multipart/form-data; boundary={}".format(self.boundary)
        self.len = len(self._preamble) + os.path.getsize(filepath) + len(self._epilogue)
        self._stage = 0  # read(): 0 preamble, 1 file, 2 epilogue, 3 done
        self._buf = b""
        self._fh = None

    def __iter__(self):
        yield self._preamble
        with open(self._filepath, "rb") as fh:
            while True:
                chunk = fh.read(self._CHUNK)
                if not chunk:
                    break
                yield chunk
        yield self._epilogue

    def read(self, n=-1):
        """! @brief File-like read for http.client's streaming send."""
        if n is None or n < 0:
            n = self.len
        out = []
        want = n
        while want > 0 and self._stage < 3:
            if not self._buf:
                if self._stage == 0:
                    self._buf, self._stage = self._preamble, 1
                    self._fh = open(self._filepath, "rb")
                elif self._stage == 1:
                    self._buf = self._fh.read(self._CHUNK)
                    if not self._buf:
                        self._fh.close()
                        self._buf, self._stage = self._epilogue, 2
                else:
                    self._stage = 3
                    break
            piece, self._buf = self._buf[:want], self._buf[want:]
            out.append(piece)
            want -= len(piece)
        return b"".join(out)

    def headers(self):
        """! @brief Content-Type and Content-Length for this body."""
        return {"Content-Type": self.content_type, "Content-Length": str(self.len)}


def file_sha256(path):
    """! @brief The hex sha256 of a file, read in 1 MiB pieces."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            piece = fh.read(1024 * 1024)
            if not piece:
                break
            h.update(piece)
    return h.hexdigest()


def chunked_upload(http, filepath, fname, folder, metadata, mode, validate=False,
                   backoff=1.0, resume=None, progress=None, sha=None):
    """! @brief Send one file through an upload session, resuming after drops.
    @param http      callable(method, path, body=, headers=, timeout=) -> (status, dict);
                     a Session, or a fake in tests.
    @param resume    dict filepath -> session id, so a later attempt in this run
                     continues the same session.
    @param progress  fn(bytes_sent) after each stored chunk.
    @param sha       the file's sha256 when the caller already computed it (with
                     validate, saves hashing a big file twice).
    @return (status, body) of the final answer (the receipt, a duplicate, an error),
            or None when the server has no sessions (fall back to /api/upload).
    @throws TransportError after CHUNK_RETRIES consecutive failed sends.
    """
    resume = resume if resume is not None else {}
    size = os.path.getsize(filepath)
    sid, offset, chunk = resume.get(filepath), 0, 0
    if sid:
        status, body = http("GET", "/api/upload/session/" + sid, timeout=30)
        if status == 200 and body.get("success"):
            offset, chunk = int(body.get("received") or 0), int(body.get("chunk_size") or 0)
        else:
            sid = None
    if not sid:
        req = {"filename": fname, "size": size, "folder": folder, "mode": mode}
        if metadata:
            req["metadata"] = metadata
        if validate:
            req["sha256"] = sha or file_sha256(filepath)
        status, body = http("POST", "/api/upload/session",
                            body=json.dumps(req).encode("utf-8"),
                            headers={"Content-Type": "application/json"}, timeout=60)
        if status in (404, 405):
            return None
        if status >= 400 or not body.get("success") or not body.get("id"):
            return status, body  # a refusal, or a duplicate answered up front
        sid, offset = body["id"], int(body.get("received") or 0)
        chunk = int(body.get("chunk_size") or 0)
        resume[filepath] = sid
    chunk = chunk if chunk > 0 else CHUNKED_OVER
    failures = 0
    with open(filepath, "rb") as fh:
        while offset < size:
            fh.seek(offset)
            data = fh.read(chunk)
            try:
                status, body = http("PUT", "/api/upload/session/{}?offset={}".format(sid, offset),
                                    body=data, headers={"Content-Type": "application/octet-stream",
                                                        "Content-Length": str(len(data))},
                                    timeout=300)
            except TransportError:
                failures += 1
                if failures >= CHUNK_RETRIES:
                    raise
                time.sleep(backoff * failures)
                # ask the server how much arrived, then go on from there
                try:
                    status, body = http("GET", "/api/upload/session/" + sid, timeout=30)
                except TransportError:
                    continue
                if status != 200:
                    resume.pop(filepath, None)
                    return status, body
                offset = int(body.get("received") or 0)
                continue
            if status == 409 and "received" in body:
                offset = int(body["received"])  # the server's count wins
                continue
            if status >= 400:
                if status == 404:
                    resume.pop(filepath, None)  # expired: the next attempt starts over
                return status, body
            failures = 0
            offset = int(body.get("received", offset + len(data)))
            if progress:
                progress(offset)
    status, body = http("POST", "/api/upload/session/{}/complete".format(sid),
                        body=json.dumps({"mode": mode}).encode("utf-8"),
                        headers={"Content-Type": "application/json"}, timeout=600)
    if status != 409:
        resume.pop(filepath, None)  # done, refused or discarded (422): nothing to resume
    return status, body


IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.bmp', '.jxl', '.gif', '.apng',
                    '.heic', '.heif', '.hif', '.avif'}
VIDEO_EXTENSIONS = {'.mp4', '.webm', '.mkv', '.mov', '.avi', '.m4v', '.mpg',
                    '.mpeg', '.wmv', '.flv', '.ts', '.ogv'}
AUDIO_EXTENSIONS = {'.mp3', '.flac', '.aac', '.ogg', '.oga', '.opus',
                    '.wav', '.wma', '.aiff', '.aif', '.m4a', '.m4p'}
RAW_EXTENSIONS = {
    '.dng', '.cr2', '.cr3', '.crw', '.nef', '.nrw', '.arw', '.srf', '.sr2',
    '.raf', '.rw2', '.orf', '.pef', '.ptx', '.raw', '.rwl', '.iiq', '.3fr',
    '.fff', '.mef', '.mos', '.mrw', '.x3f', '.erf', '.kdc', '.dcr',
}
BOOK_EXTENSIONS = {
    '.epub', '.mobi', '.azw', '.azw3', '.kf8', '.kfx', '.lit', '.fb2',
    '.lrf', '.lrx', '.chm', '.ceb', '.docx', '.rtf', '.pdf',
    '.cbz', '.cbr', '.cb7', '.cbt', '.cba',
}
MEDIA_EXTENSIONS = (IMAGE_EXTENSIONS | VIDEO_EXTENSIONS | RAW_EXTENSIONS
                    | AUDIO_EXTENSIONS | BOOK_EXTENSIONS)

NON_MEDIA_EXTENSIONS = {'.txt', '.xmp', '.json', '.md', '.ini', '.log', '.db'}

## @brief Extension -> media kind, the client's copy of the server's input_kind()
# (a section only takes some kinds).
EXT_KIND = {}
for _ext in IMAGE_EXTENSIONS | RAW_EXTENSIONS:
    EXT_KIND[_ext] = "image"
for _ext in VIDEO_EXTENSIONS:
    EXT_KIND[_ext] = "video"
for _ext in AUDIO_EXTENSIONS:
    EXT_KIND[_ext] = "audio"
for _ext in BOOK_EXTENSIONS:
    EXT_KIND[_ext] = "book"
del _ext

## @brief Non-media files beside a section's items (the server's registered sections
# say theirs; this is what the usual three declare): .nfo and subtitles with videos,
# cue / log / playlist with music. Inside a section EVERY file is sent (the server
# stores what it does not handle as it is, so another app's library imports whole);
# these are the ones that are a media file's sidecar for --delete-source: they go
# only when their media file (same stem, optionally a language tag) went.
SECTION_SIDECARS = {
    "movies": {".nfo", ".srt", ".vtt", ".ass", ".ssa", ".sub", ".idx", ".sup"},
    "tv":     {".nfo", ".srt", ".vtt", ".ass", ".ssa", ".sub", ".idx", ".sup"},
    "music":  {".cue", ".log", ".m3u", ".m3u8", ".pls", ".xspf", ".wpl", ".nfo",
               ".accurip", ".ffp", ".toc", ".md5", ".sfv", ".st5", ".crc", ".sha1", ".sha256"},
}
SIDECAR_EXTENSIONS = {".txt", ".xmp"} | set().union(*SECTION_SIDECARS.values())
## @brief The three sections every server has, for a server without GET /api/sections.
SECTION_FALLBACK = {
    "music":  {"label": "Music", "kinds": {"audio", "video", "image", "book"}, "sidecars": SECTION_SIDECARS["music"]},
    "movies": {"label": "Movies", "kinds": {"video", "image", "book"}, "sidecars": SECTION_SIDECARS["movies"]},
    "tv":     {"label": "TV", "kinds": {"video", "image", "book"}, "sidecars": SECTION_SIDECARS["tv"]},
}
## @brief The personal-folder root on the server (users/<name>/<section>).
SECTION_USER_ROOT = "users"

_TITLE_YEAR_RE = re.compile(r"^.+ \((\d{4})\)$")
_SEASON_RE = re.compile(r"^(season\s*\d+|specials)$", re.IGNORECASE)
_EPISODE_RE = re.compile(r"s\d{1,2}e\d{1,3}", re.IGNORECASE)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def fetch_sections(session):
    """! @brief The server's library sections: {id: {"label", "kinds": set}}.
    An older server without GET /api/sections (or one that cannot be asked)
    gives SECTION_FALLBACK.
    """
    try:
        status, body = session.request("GET", "/api/sections", timeout=30)
    except TransportError:
        return dict((k, dict(v)) for k, v in SECTION_FALLBACK.items())
    rows = body.get("sections") if status == 200 else None
    if not isinstance(rows, list):
        return dict((k, dict(v)) for k, v in SECTION_FALLBACK.items())
    out = {}
    for row in rows:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        sid = str(row["id"]).lower()
        out[sid] = {"label": str(row.get("label") or sid),
                    "kinds": set(str(k) for k in (row.get("kinds") or [])),
                    "sidecars": set(str(e).lower() for e in (row.get("sidecars") or []))}
        SIDECAR_EXTENSIONS.update(out[sid]["sidecars"])
    return out


def dest_section(dest, sections):
    """! @brief (section_id, inner) when a destination is inside a library section:
    its first segment names one ("music/Artist"), or it is a personal section
    folder ("users/ann/music/Artist"). inner is the rest of the path within the
    section ("Artist"). (None, dest) elsewhere.
    """
    parts = [p for p in dest.replace("\\", "/").split("/") if p]
    if not parts:
        return None, dest
    head = parts[0].lower()
    if head in sections:
        return head, "/".join(parts[1:])
    if head == SECTION_USER_ROOT and len(parts) >= 3 and parts[2].lower() in sections:
        return parts[2].lower(), "/".join(parts[3:])
    return None, dest


def section_allows(section_id, kinds, fname):
    """! @brief Whether a file is sent into a section: everything is, except what never
    travels as a file (classes.txt, and the .txt / .xmp that go as metadata)."""
    return fname != "classes.txt" and os.path.splitext(fname)[1].lower() not in (".txt", ".xmp")


def layout_warning(section_id, inner_dir, filenames):
    """! @brief Why a folder's contents do not follow the section's Plex layout,
    or "" when they do (or the folder holds nothing the layout cares about).
    @param inner_dir   the folder's path within the section ("Artist/Album").
    @param filenames   the files of that folder that will be sent.
    """
    parts = [p for p in inner_dir.replace("\\", "/").split("/") if p]
    depth = len(parts)
    kinds = set(EXT_KIND.get(os.path.splitext(f)[1].lower()) for f in filenames)
    where = "/".join(parts) or "(section root)"
    if section_id == "music":
        if "audio" in kinds and depth != 2:
            return ("{}: tracks belong in Artist/Album/ (this folder is {} deep); "
                    "expected e.g. Artist/Album/01 - Track.flac".format(where, depth))
        return ""
    if section_id == "movies":
        if "video" not in kinds:
            return ""
        title = parts[0] if parts else ""
        if depth < 1 or not _TITLE_YEAR_RE.match(title):
            return ("{}: a movie belongs in its own 'Title (Year)/' folder, "
                    "e.g. 'Heat (1995)/Heat (1995).mkv'".format(where))
        if depth > 2:
            return ("{}: a movie folder holds the film and at most one level of extras "
                    "folders".format(where))
        return ""
    if section_id == "tv":
        if "video" not in kinds:
            return ""
        if depth != 2 or not _SEASON_RE.match(parts[1]):
            return ("{}: episodes belong in 'Show (Year)/Season 01/' (or 'Specials/'), "
                    "e.g. 'Show (2019)/Season 01/Show - s01e01 - Pilot.mkv'".format(where))
        bad = [f for f in filenames
               if EXT_KIND.get(os.path.splitext(f)[1].lower()) == "video"
               and not _EPISODE_RE.search(f)]
        if bad:
            return ("{}: {} episode file(s) without an s01e01 marker in the name, "
                    "e.g. {!r}".format(where, len(bad), bad[0]))
        return ""
    return ""


def receipt_sha(body, duplicate=False):
    """! @brief The sha256 a reply reports for the stored (or already existing)
    file, lower-case, or "" when the reply carries none. A stored file's receipt
    says `sha256` (or `source_sha256`, the bytes as sent when the server converted
    them); a duplicate reply says `sha256` or `existing_sha256`.
    """
    keys = ("sha256", "existing_sha256") if duplicate else ("sha256", "source_sha256")
    for k in keys:
        v = str(body.get(k) or "").strip().lower()
        if _SHA256_RE.match(v):
            return v
    return ""


def delete_decision(result):
    """! @brief Whether a source file may be deleted after its upload.
    @return (delete, reason). Only a REAL receipt deletes: a stored file whose
            reported sha256 equals the local one, or a duplicate naming an
            existing file whose reported sha256 equals the local one; and that
            on the first attempt, from an inline (200) answer.
    """
    o = result.outcome
    if o == Outcome.QUEUED:
        return False, "queued (202): no receipt yet"
    if o == Outcome.FAILED:
        return False, "failed"
    if o == Outcome.SKIPPED:
        return False, "rejected"
    if result.attempts > 1:
        return False, "needed a retry"
    if not result.local_sha:
        return False, "local sha256 not computed"
    if o == Outcome.SUCCESS:
        if result.status != 200:
            return False, "no inline receipt (HTTP {})".format(result.status)
        if not result.receipt_sha:
            return False, "receipt reports no sha256"
        if result.receipt_sha != result.local_sha:
            return False, "receipt sha256 differs from the local file"
        return True, "stored, sha256 verified"
    if o == Outcome.DUPLICATE:
        if not result.existing_file:
            return False, "duplicate reply names no existing file"
        if not result.receipt_sha:
            return False, "duplicate reply reports no sha256"
        if result.receipt_sha != result.local_sha:
            return False, "existing file's sha256 differs from the local file"
        return True, "duplicate of {}, sha256 verified".format(result.existing_file)
    return False, "unknown outcome"


def sidecar_owner(filepath, media_files):
    """! @brief The media file a sidecar belongs to ("Title (Year).en.srt" ->
    "Title (Year).mkv"), or None.
    @param media_files  the media files of the same folder, by stem:
                        {stem: filepath} (lower-case stems).
    """
    stem = os.path.splitext(os.path.basename(filepath))[0]
    for candidate in (stem, os.path.splitext(stem)[0]):
        if candidate and candidate.lower() in media_files:
            return media_files[candidate.lower()]
    return None


def is_sidecar(fname):
    """! @brief A file that travels with a media file of the same stem."""
    return os.path.splitext(fname)[1].lower() in SIDECAR_EXTENSIONS and fname != "classes.txt"


PERMANENT_ERROR_CODES = {
    "exact_duplicate",
    "filename_exists",
    "bad_folder",
    "no_file",
    "conversion_failed",
}
TEMPORARY_ERROR_CODES = {
    "server_error",
}
AUTH_STATUS_CODES = {401, 403}


class Outcome(Enum):
    SUCCESS   = "success"
    QUEUED    = "queued"  # spooled by the server, no verdict yet
    DUPLICATE = "duplicate"  # exact_duplicate or filename_exists
    SKIPPED   = "skipped"  # other permanent rejection
    FAILED    = "failed"  # gave up after retries


class UploadResult(object):
    """! @brief One file's outcome."""

    def __init__(self, filepath, outcome, message, error_code=None, existing_file=None,
                 attempts=1, size=0, chunked=False, status=0, local_sha="", receipt_sha=""):
        self.filepath = filepath
        self.outcome = outcome
        self.message = message
        self.error_code = error_code
        self.existing_file = existing_file
        self.attempts = attempts
        self.size = size
        self.chunked = chunked
        ## @brief HTTP status of the final answer (0: none).
        self.status = status
        ## @brief The file's sha256 as computed here (with --validate), else "".
        self.local_sha = local_sha
        ## @brief The sha256 the server reported for the stored / existing file, else "".
        self.receipt_sha = receipt_sha
        ## @brief Filled by --delete-source: True deleted, False kept, None not decided.
        self.deleted = None
        self.delete_reason = ""


def load_classes(source_dir):
    p = os.path.join(source_dir, "classes.txt")
    if os.path.exists(p):
        with open(p, encoding='utf-8') as f:
            return [l.strip() for l in f if l.strip()]
    return []


def parse_sidecar(filepath, classes_map):
    """! @brief Read a file's .txt sidecar: "tag|tag|description: text", YOLO label
    lines, or plain text as the description.
    @return (regions, description, tags).
    """
    sidecar = os.path.splitext(filepath)[0] + ".txt"
    # A .txt book would be its own sidecar.
    if os.path.abspath(sidecar) == os.path.abspath(filepath):
        return [], "", []
    # Books carry their own metadata; a .txt beside one is a stray note.
    if os.path.splitext(filepath)[1].lower() in BOOK_EXTENSIONS:
        return [], "", []
    if not os.path.exists(sidecar):
        return [], "", []
    try:
        with open(sidecar, encoding='utf-8') as fh:
            content = fh.read().strip()
    except Exception as e:
        print("  [!] Could not read sidecar {}: {}".format(sidecar, e))
        return [], "", []
    if not content:
        return [], "", []

    # pipe-separated tags
    if content.count('|') > 1:
        tags, desc_parts = [], []
        for t in [x.strip() for x in content.split('|') if x.strip()]:
            tl = t.lower()
            if tl.startswith('description:'):
                clean = t[12:].strip()
                if clean:
                    desc_parts.append(clean)
            elif len(t) > 20:
                desc_parts.append(t)
            else:
                tags.append(t)
        return [], "; ".join(desc_parts), tags

    # YOLO labels
    lines = [l.strip() for l in content.split('\n') if l.strip()]
    regions = []
    is_yolo = True
    for line in lines:
        parts = line.split()
        if len(parts) != 5:
            is_yolo = False
            break
        try:
            cid = int(parts[0])
            cx, cy, w, h = map(float, parts[1:])
            if not all(0.0 <= v <= 1.0 for v in (cx, cy, w, h)):
                is_yolo = False
                break
            name = classes_map[cid] if cid < len(classes_map) else "class_{}".format(cid)
            regions.append({"class_name": name, "cx": cx, "cy": cy, "w": w, "h": h})
        except ValueError:
            is_yolo = False
            break
    if is_yolo and regions:
        return regions, "", []

    # plain description
    return [], content, []


def _post_streaming(session, filepath, fname, form_data, timeout, sha=None):
    """! @brief POST a file to /api/upload as a streamed multipart body.
    @return (status, decoded JSON).
    """
    first = StreamingMultipart(form_data, "file", filepath, fname)

    def body():  # a fresh stream per send (a re-login resends), same boundary
        return StreamingMultipart(form_data, "file", filepath, fname, first.boundary)
    headers = first.headers()
    if sha:
        headers["X-Content-SHA256"] = sha
    return session.request("POST", "/api/upload", body=body, headers=headers, timeout=timeout)


def _use_chunked(session, size, chunked):
    """! @brief Whether a file goes through an upload session.
    @param chunked  "on" (always), "off" (never) or "auto" (big files, when offered).
    """
    if chunked == "off":
        return False
    if chunked == "on":
        return True  # a server without sessions answers 404: single request then
    return bool(session.config.get("sessions")) and \
        size > int(session.config.get("chunked_over") or CHUNKED_OVER)


## @brief Server-side hints sent with every file in the upload's metadata (keys starting
## with "_": how to store, not what to write), e.g. {"_organize_music": True} from
## --organize-music. Set once by main(); the workers only read it.
UPLOAD_HINTS = {}


def upload_file(filepath, source_dir, classes_map, endpoint, max_attempts,
                initial_backoff, session, dest="", mode="auto", chunked="auto",
                validate=False, resume=None, plan=None):
    """! @brief Upload one file with retries. @return an UploadResult.
    @param plan  {"folder", "name", "metadata"} to send instead of what the file's
                 place under source_dir and its .txt sidecar say (a Takeout item).
    """
    size    = os.path.getsize(filepath)
    use_chunks = _use_chunked(session, size, chunked)
    resume = resume if resume is not None else {}
    if plan is not None:
        folder, fname, metadata = plan["folder"], plan["name"], plan["metadata"]
    else:
        rel_dir = os.path.relpath(os.path.dirname(filepath), source_dir)
        parts   = [p for p in (dest, rel_dir if rel_dir != "." else "") if p]
        folder  = "/".join(parts).replace('\\', '/')
        fname   = os.path.basename(filepath)
        regions, description, tags = parse_sidecar(filepath, classes_map)
        metadata = {}
        if regions or description or tags:
            metadata = {"tags": tags, "description": description, "regions": regions}
    if UPLOAD_HINTS:
        metadata = {**(metadata or {}), **UPLOAD_HINTS}

    last_error  = ""
    last_code   = ""
    last_detail = ""
    sha = None
    status = 0

    def result(outcome, message, attempt, **kw):
        return UploadResult(filepath, outcome, message, attempts=attempt, size=size,
                            chunked=use_chunks, status=status, local_sha=sha or "", **kw)

    for attempt in range(1, max_attempts + 1):
        try:
            if validate and sha is None:
                sha = file_sha256(filepath)
            got = None
            if use_chunks:
                got = chunked_upload(session, filepath, fname, folder, metadata, mode,
                                     validate=validate, backoff=initial_backoff, resume=resume,
                                     sha=sha)
                if got is None:
                    use_chunks = False  # no sessions on this server
            if got is None:
                form_data = {'folder': folder, 'mode': mode}
                if metadata:
                    form_data['metadata'] = json.dumps(metadata)
                got = _post_streaming(session, filepath, fname, form_data, timeout=180,
                                      sha=sha if validate else None)
            status, body = got

            if status == 200 and body.get('success'):
                # The server reports a pre-existing file as a duplicate on a 200.
                if body.get('duplicate'):
                    existing = body.get('existing_file') or body.get('filename')
                    return result(Outcome.DUPLICATE,
                                  "duplicate of {}".format(existing) if existing else "duplicate",
                                  attempt, error_code=body.get('error_code'),
                                  existing_file=existing,
                                  receipt_sha=receipt_sha(body, duplicate=True))
                # The server fixed a wrong extension: report it.
                corrected = body.get('corrected_extension') or {}
                note = ""
                if corrected:
                    note = "  [type corrected {} -> {}]".format(
                        corrected.get('from') or '(none)', corrected.get('to'))
                return result(Outcome.SUCCESS,
                              "-> {}{}".format(body.get('filename', fname), note), attempt,
                              receipt_sha=receipt_sha(body))

            if status == 202 and body.get('success'):
                if mode == 'sync' and attempt < max_attempts:
                    last_error = "server queued instead of confirming inline"
                    last_code  = "unexpected_queue"
                    time.sleep(initial_backoff * (2 ** (attempt - 1)))
                    continue
                return result(Outcome.QUEUED, "queued -> {} (queue_id {})".format(
                    body.get('filename', fname), body.get('queue_id', '?')), attempt)

            error_code = body.get('error_code', '')
            error_msg  = body.get('error', "HTTP {}".format(status))
            detail     = body.get('detail', '')
            existing   = body.get('existing_file')

            # Expired or revoked session that a re-login could not fix.
            if status in AUTH_STATUS_CODES and session.auth_enabled:
                return result(Outcome.FAILED, "authentication failed and could not be renewed",
                              attempt, error_code="auth_failed")

            if error_code in ('exact_duplicate', 'filename_exists'):
                return result(Outcome.DUPLICATE,
                              "duplicate of {}".format(existing) if existing else error_msg,
                              attempt, error_code=error_code, existing_file=existing,
                              receipt_sha=receipt_sha(body, duplicate=True))

            # the bytes arrived damaged and were discarded: send again
            if error_code == "checksum_mismatch":
                last_error, last_code = error_msg, error_code
            # permanent: no retry
            elif error_code in PERMANENT_ERROR_CODES or (
                    400 <= status < 500 and status not in (408, 409)):
                msg = error_msg
                if detail:
                    msg += " ({})".format(detail)
                return result(Outcome.SKIPPED, msg, attempt, error_code=error_code)
            else:
                # temporary: retry
                last_error  = error_msg
                last_code   = error_code
                last_detail = detail

        except TransportError as e:
            last_error = "connection error: {}".format(e)
            last_code  = "connection_error"
        except Exception as e:
            last_error = str(e)
            last_code  = "client_error"

        if attempt < max_attempts:
            time.sleep(initial_backoff * (2 ** (attempt - 1)))

    msg = "gave up after {} attempt(s): {}".format(max_attempts, last_error)
    if last_detail:
        msg += " ({})".format(last_detail)
    return result(Outcome.FAILED, msg, max_attempts, error_code=last_code)


def _human(n):
    """! @brief A byte count for people (1.5 MB)."""
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "{:.1f} {}".format(n, unit) if unit != "B" else "{} B".format(int(n))
        n /= 1024.0
    return "{} B".format(int(n))


## @brief How many example files the on-screen summary shows per reason.
SUMMARY_EXAMPLES = 5

_QUOTED_NAME = re.compile(r"'[^'\s]*\.\w{2,5}'")


def _one_line(msg):
    """! @brief A (possibly multi-line) server message as one line."""
    return " ".join(str(msg or "").split())


def _reason(msg, filepath):
    """! @brief A message with the file's own name taken out, so the same
    failure on many files groups as one reason."""
    msg = _one_line(msg)
    base = os.path.basename(filepath)
    if base:
        msg = msg.replace(base, "<file>")
    return _QUOTED_NAME.sub("'<file>'", msg)


def _display_path(path):
    return path if "/" in path and not os.path.isabs(path) else os.path.basename(path)


def _grouped(items):
    """! @brief [(reason, path, message)] -> [(reason, [(path, message)])], largest group first."""
    groups = {}
    order = []
    for reason, path, message in items:
        if reason not in groups:
            groups[reason] = []
            order.append(reason)
        groups[reason].append((path, message))
    order.sort(key=lambda k: -len(groups[k]))
    return [(k, groups[k]) for k in order]


def _section(title, items, limit):
    """! @brief One summary section, grouped by reason.
    @param items  [(reason, path, message)]: the reason groups files, a file's own
                  message is shown when its line stands alone.
    @param limit  example files per reason (None: every file).
    @return (lines, truncated)."""
    if not items:
        return [], False
    groups = _grouped(items)
    lines = ["", "{} ({} file{}, {} reason{}):".format(
        title, len(items), "" if len(items) == 1 else "s",
        len(groups), "" if len(groups) == 1 else "s")]
    truncated = False
    for reason, paths in groups:
        if len(paths) <= SUMMARY_EXAMPLES:
            # a few files: one plain "name: reason" line each
            for path, message in paths:
                lines.append("  {}: {}".format(_display_path(path), message))
            continue
        lines.append("  {}x  {}".format(len(paths), reason))
        shown = paths if limit is None else paths[:limit]
        for path, _message in shown:
            lines.append("        {}".format(_display_path(path)))
        if len(shown) < len(paths):
            truncated = True
            lines.append("        ... and {} more".format(len(paths) - len(shown)))
    return lines, truncated


def _summary_details(by_outcome, verbose_duplicates, not_allowed, deleted, limit):
    """! @brief The per-file part of the report. @return (lines, truncated)."""
    lines = []
    truncated = False

    def add(section):
        nonlocal truncated
        lines.extend(section[0])
        truncated = truncated or section[1]

    add(_section("Not sent", [(why, path, why) for path, why in not_allowed], limit))
    if deleted is not None:
        add(_section("Source files kept",
                     [(why, path, why) for path, why in deleted.get("kept", [])], limit))
    if verbose_duplicates and by_outcome[Outcome.DUPLICATE]:
        lines.extend(["", "Duplicate files:"])
        for r in by_outcome[Outcome.DUPLICATE]:
            fname = os.path.basename(r.filepath)
            if r.existing_file:
                lines.append("  {}  ->  exists as  {}".format(fname, r.existing_file))
            else:
                lines.append("  {}  (filename conflict)".format(fname))
    add(_section("Permanently rejected",
                 [("[{}] {}".format(r.error_code, _reason(r.message, r.filepath)), r.filepath,
                   "[{}] {}".format(r.error_code, _one_line(r.message)))
                  for r in by_outcome[Outcome.SKIPPED]], limit))
    add(_section("Failed after all retries",
                 [(_reason(r.message, r.filepath), r.filepath, _one_line(r.message))
                  for r in by_outcome[Outcome.FAILED]], limit))
    return lines, truncated


def print_summary(results, verbose_duplicates, elapsed=None, not_allowed=None,
                  deleted=None, report_path=None):
    """! @brief The end-of-run report.

    The per-file problems come first, grouped by reason with a few example
    files each; the totals come last so they stay on screen however many
    files went wrong. When an on-screen group is cut short (or report_path is
    given) every file is written to a report file.
    @param not_allowed  files not sent because the section does not take their
                        kind: [(filepath, reason)].
    @param deleted      --delete-source's tally: {"deleted": [paths], "kept": [(path, why)]}.
    @param report_path  where to write the full report (None: a timestamped
                        file in the current folder, only when needed).
    @return the report file's path, or None.
    """
    by_outcome = dict((o, []) for o in Outcome)
    for r in results:
        by_outcome[r.outcome].append(r)

    total     = len(results)
    succeeded = len(by_outcome[Outcome.SUCCESS])
    queued    = len(by_outcome[Outcome.QUEUED])
    dupes     = len(by_outcome[Outcome.DUPLICATE])
    skipped   = len(by_outcome[Outcome.SKIPPED])
    failed    = len(by_outcome[Outcome.FAILED])
    sent      = sum(r.size for r in results if r.outcome in (Outcome.SUCCESS, Outcome.QUEUED))
    chunked   = sum(1 for r in results if r.chunked)
    not_allowed = not_allowed or []

    totals = ["-" * 60]
    totals.append("  Total:      {}".format(total))
    totals.append("  Uploaded:   {}".format(succeeded))
    if queued:
        totals.append("  Queued:     {}  (spooled on server; converts later)".format(queued))
    totals.append("  Duplicates: {}  (skipped - already on server)".format(dupes))
    totals.append("  Skipped:    {}  (permanent rejection)".format(skipped))
    if not_allowed:
        totals.append("  Not sent:   {}  (kind the section does not take)".format(len(not_allowed)))
    totals.append("  Failed:     {}  (gave up after retries)".format(failed))
    if chunked:
        totals.append("  Chunked:    {}  (resumable sessions)".format(chunked))
    if deleted is not None:
        totals.append("  Deleted:    {}  (source files removed after a verified receipt)".format(
            len(deleted.get("deleted", []))))
        totals.append("  Kept:       {}  (source files left in place)".format(
            len(deleted.get("kept", []))))
    if elapsed:
        rate = sent / elapsed if elapsed > 0 else 0
        totals.append("  Sent:       {} in {:.1f}s ({}/s)".format(_human(sent), elapsed, _human(rate)))

    details, truncated = _summary_details(by_outcome, verbose_duplicates, not_allowed,
                                          deleted, SUMMARY_EXAMPLES)

    written = None
    if truncated or report_path:
        path = report_path or os.path.abspath(
            time.strftime("upload-report-%Y%m%d-%H%M%S.txt"))
        full, _ = _summary_details(by_outcome, True, not_allowed, deleted, None)
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(full[1:] + [""] + totals + ["-" * 60]) + "\n")
            written = path
        except OSError as e:
            log_error("Could not write the report {}: {}".format(path, e))

    for line in details:
        print(line)
    print()
    for line in totals:
        print(line)
    if written:
        print("  Report:     {}  (every file, by reason)".format(written))
    print("-" * 60)
    return written


def _should_upload(fname, aggressive):
    ext = os.path.splitext(fname)[1].lower()
    if aggressive:
        # Anything that isn't a sidecar goes up; the server rejects what it can't convert.
        if fname == "classes.txt":
            return False
        return ext not in NON_MEDIA_EXTENSIONS
    return ext in MEDIA_EXTENSIONS


def _long_path(path):
    """! @brief On Windows, path in its extended-length form (\\\\?\\ or \\\\?\\UNC\\), so
    files deeper than MAX_PATH (260 chars) can still be opened. Elsewhere, unchanged."""
    if os.name != "nt" or path.startswith("\\\\?\\"):
        return path
    path = os.path.abspath(path)
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def _walk(source_dir):
    """! @brief Every file under source_dir (absolute paths), folders in walk order."""
    return [os.path.join(root, f)
            for root, _, filenames in os.walk(source_dir)
            for f in sorted(filenames)]


def _clean_dest(dest):
    """! @brief A destination as the server sees it: forward slashes, no empty / dot segments."""
    return "/".join(
        s for s in dest.replace('\\', '/').split('/')
        if s and s not in ('.', '..')
    )


def plan_files(source_dir, all_files, dest, sections, aggressive=False):
    """! @brief Pick the files to send and check them against the destination section.
    @param all_files  every file under source_dir (see _walk).
    @param sections   {id: {"label", "kinds"}} from fetch_sections.
    @return (to_send, not_allowed, warnings): the files to send; [(path, why)] for
            files the section does not take; one layout warning per folder that
            does not follow the section's Plex layout (advice only).
    """
    section, inner_dest = dest_section(dest, sections)
    kinds = sections.get(section, {}).get("kinds", set()) if section else set()
    label = sections.get(section, {}).get("label", section) if section else ""
    to_send, not_allowed, warnings = [], [], []
    by_dir = {}
    for path in all_files:
        fname = os.path.basename(path)
        if section is None:
            if _should_upload(fname, aggressive):
                to_send.append(path)
            continue
        # inside a section every file goes (the server keeps what it does not handle
        # as it is), so a library exported by another app imports unchanged
        if section_allows(section, kinds, fname):
            to_send.append(path)
            by_dir.setdefault(os.path.dirname(path), []).append(fname)
    if section is not None:
        for folder in sorted(by_dir):
            rel_dir = os.path.relpath(folder, source_dir).replace("\\", "/")
            inner = "/".join(p for p in (inner_dest, rel_dir if rel_dir != "." else "") if p)
            why = layout_warning(section, inner, by_dir[folder])
            if why:
                warnings.append(why)
    return to_send, not_allowed, warnings


def apply_delete_source(results, all_files, dry_run=False):
    """! @brief --delete-source: remove the source files that have a real receipt
    (delete_decision), then the sidecars of the media files that went.
    @param results    every UploadResult of the run.
    @param all_files  every file under the source folder, sent or not (a .txt
                      sidecar travels as metadata and has no result of its own).
    @param dry_run    decide and report, delete nothing.
    @return {"deleted": [path], "kept": [(path, why)]}
    """
    by_path = dict((r.filepath, r) for r in results)
    deleted, kept = [], []
    gone = set()

    def remove(path):
        if not dry_run:
            try:
                os.remove(path)
            except OSError as e:
                return "could not delete: {}".format(e)
        deleted.append(path)
        gone.add(path)
        return ""

    # 1. the media files (everything sent that is not a sidecar)
    owners = {}  # dir -> {stem lower: path} of the media files sent
    for r in results:
        fname = os.path.basename(r.filepath)
        if is_sidecar(fname):
            continue
        owners.setdefault(os.path.dirname(r.filepath), {})[
            os.path.splitext(fname)[0].lower()] = r.filepath
        ok, why = delete_decision(r)
        if ok:
            err = remove(r.filepath)
            if err:
                ok, why = False, err
        r.deleted, r.delete_reason = ok, why
        if not ok:
            kept.append((r.filepath, why))

    # 2. the sidecars: only with their media file, and only with their own real
    #    receipt when they were sent as files
    for path in all_files:
        fname = os.path.basename(path)
        if not is_sidecar(fname):
            continue
        owner = sidecar_owner(path, owners.get(os.path.dirname(path), {}))
        r = by_path.get(path)
        if owner is None:
            if r is not None:
                r.deleted, r.delete_reason = False, "sidecar without a media file in this run"
                kept.append((path, r.delete_reason))
            continue  # a stray note, not part of the run
        if owner not in gone:
            why = "its media file {} was kept".format(os.path.basename(owner))
            if r is not None:
                r.deleted, r.delete_reason = False, why
            kept.append((path, why))
            continue
        if r is not None:
            ok, why = delete_decision(r)
            if not ok:
                r.deleted, r.delete_reason = False, why
                kept.append((path, why))
                continue
        err = remove(path)
        if err:
            kept.append((path, err))
            if r is not None:
                r.deleted, r.delete_reason = False, err
        elif r is not None:
            r.deleted, r.delete_reason = True, "with {}".format(os.path.basename(owner))
    return {"deleted": deleted, "kept": kept}


def _connect(server_url, username, password, verify_tls, dry_run=False):
    """! @brief Probe the server and log in when it wants that.
    @return (session, cfg, error): error is a message (exit 2) when the run cannot
            go on; in a dry run a server that cannot be reached is not an error
            (session is None then).
    """
    session = Session(server_url, username, password, verify=verify_tls)
    try:
        cfg = session.probe()
    except AuthError as e:
        if dry_run:
            print("[*] {} - dry run goes on with the built-in section list.".format(e))
            return None, {}, ""
        return None, {}, "Error: {}".format(e)

    if session.auth_enabled:
        if cfg.get("needs_bootstrap"):
            print("[*] Server has no users yet - this login will create the "
                  "initial admin account.")
        if not session.username:
            msg = ("Error: server requires authentication. Pass --username "
                   "(and --password, or set CIM_PASSWORD, or be prompted).")
            if dry_run:
                print("[*] Server requires authentication; dry run goes on with the "
                      "built-in section list.")
                return None, cfg, ""
            return None, cfg, msg
        try:
            session.login()
        except AuthError as e:
            if dry_run:
                print("[*] {} - dry run goes on with the built-in section list.".format(e))
                return None, cfg, ""
            return None, cfg, "Error: {}".format(e)
        who = (session.user or {}).get("username", session.username)
        admin = " (admin)" if (session.user or {}).get("is_admin") else ""
        print("[*] Authenticated as {}{} (mode: {}).".format(who, admin, cfg.get('mode', '?')))
    elif username:
        # Credentials the server doesn't want usually mean a wrong --url.
        print("[*] Server has authentication disabled; ignoring --username.")
    return session, cfg, ""


def _print_dry_run(source_dir, to_send, not_allowed, dest, delete_source):
    """! @brief What a run would do, nothing done."""
    print("[*] Dry run: nothing is sent, nothing is deleted.\n")
    for path in to_send:
        rel_dir = os.path.relpath(os.path.dirname(path), source_dir)
        folder = "/".join(p for p in (dest, rel_dir if rel_dir != "." else "") if p)
        print("  would send    {}  ->  {}/".format(
            os.path.relpath(path, source_dir).replace("\\", "/"), folder.replace("\\", "/")))
    for path, why in not_allowed:
        print("  would not send {}  ({})".format(
            os.path.relpath(path, source_dir).replace("\\", "/"), why))
    sidecars = sum(1 for p in to_send if is_sidecar(os.path.basename(p)))
    print("\n" + "-" * 60)
    print("  Would send:     {}  ({} media, {} sidecar)".format(
        len(to_send), len(to_send) - sidecars, sidecars))
    print("  Would not send: {}  (kind the section does not take)".format(len(not_allowed)))
    if delete_source:
        print("  Would delete:   each sent file after a verified receipt (sha256 match), "
              "its sidecars with it; nothing after a 202, a retry or an error")
    print("-" * 60)


def bulk_upload(source_dir, server_url, workers, max_attempts, initial_backoff,
                verbose_dupes, aggressive=False, username="", password="",
                verify_tls=True, dest="", mode="auto", chunked="auto", validate=False,
                delete_source=False, dry_run=False, takeout=False, takeout_edited="both",
                report=None):
    """! @brief Upload a folder tree (or, with takeout, a Google Takeout). @return the exit code."""
    source_dir = _long_path(os.path.abspath(source_dir))
    if not os.path.isdir(source_dir):
        print("Error: '{}' is not a directory.".format(source_dir))
        return 2
    if delete_source and mode != "sync":
        print("Error: --delete-source needs --mode sync (only an inline receipt proves "
              "the server stored the file).")
        return 2
    if takeout and delete_source:
        print("Error: --delete-source can't be used with --takeout (album copies and zips "
              "hold the same photo more than once).")
        return 2
    if delete_source and not validate:
        validate = True
        print("[*] --delete-source: sending sha256 checksums (--validate).")

    dest = _clean_dest(dest)

    session, cfg, err = _connect(server_url, username, password, verify_tls, dry_run)
    if err:
        print(err)
        return 2

    offer = session.server_config() if session else {}
    if offer.get("validate") and not validate:
        validate = True
        print("[*] The server asks for verified uploads: sending sha256 checksums.")

    sections = fetch_sections(session) if session else \
        dict((k, dict(v)) for k, v in SECTION_FALLBACK.items())
    section, _ = dest_section(dest, sections)
    classes_map = load_classes(source_dir)
    all_files = _walk(source_dir)
    planned = {}
    if takeout:
        section, warnings = None, []
        items, not_allowed = takeout_plan(takeout_entries(source_dir), dest or "google-photos",
                                          takeout_edited)
        files = [e for e, _ in items]
        planned = dict((id(e), p) for e, p in items)
        print("[*] Google Takeout: {} photo(s) / video(s) to send, {} left out; dates, places, "
              "descriptions, people, favourites and albums come from the sidecars.".format(
                  len(files), len(not_allowed)))
    else:
        files, not_allowed, warnings = plan_files(source_dir, all_files, dest, sections, aggressive)
        if looks_like_takeout(source_dir):
            print("[*] This looks like a Google Takeout: add --takeout to send each photo with its "
                  "date, place, people and albums from the Takeout's .json files.")
    if section:
        spec = sections[section]
        print("[*] Destination is the {} section: every file is sent as it is ({} are its items).".format(
            spec["label"], ", ".join(sorted(spec["kinds"])) or "none"))
        for w in warnings:
            log_error("layout: " + w)
    if not files:
        if takeout:
            print("No photos or videos found in the Takeout." if not not_allowed else
                  "Nothing to send: all {} item(s) were left out ({}).".format(
                      len(not_allowed), not_allowed[0][1]))
        else:
            print("No media files found." if not not_allowed else
                  "Nothing to send: {} file(s) are of a kind the section does not take.".format(
                      len(not_allowed)))
        if session:
            session.logout()
        return 0

    if aggressive:
        print("[*] Aggressive mode: uploading all non-sidecar files, including "
              "misnamed / extension-less ones (server will attempt conversion).")

    if dry_run and takeout:
        for e in files:
            p = planned[id(e)]
            extra = [t for t in p["metadata"]["tags"]] + ["album:" + a for a in p["metadata"].get("albums", [])]
            print("  {} -> {}/{}{}".format(e.vpath, p["folder"], p["name"],
                                           "  [{}]".format(", ".join(extra)) if extra else ""))
        for vpath, why in not_allowed:
            print("  left out: {} ({})".format(vpath, why))
        if session:
            session.logout()
        return 0
    if dry_run:
        _print_dry_run(source_dir, files, not_allowed, dest, delete_source)
        if session:
            session.logout()
        return 0

    endpoint = "{}/api/upload".format(server_url.rstrip('/'))
    total    = len(files)
    session.batch = total
    print("[*] Found {} file(s).  Server: {}".format(total, endpoint))
    _mode_desc = {"sync":  "sync (inline convert; true receipt per file)",
                  "spool": "spool (server queues; converts later)",
                  "auto":  "auto (inline while the server keeps up, else spool)"}
    print("[*] Ingest mode: {}".format(_mode_desc.get(mode, mode)))
    if offer.get("sessions"):
        print("[*] Chunked sessions: {}".format(
            {"on": "every file", "off": "never"}.get(chunked, "files over {}".format(
                _human(offer.get("chunked_over") or CHUNKED_OVER)))))
    if delete_source:
        print("[*] Delete source: each file is removed only after a receipt whose sha256 "
              "matches it (never after a 202, a retry or an error).")
    if max_attempts > 1:
        print("[*] Retries: up to {} attempts, {}s initial backoff (exponential).\n".format(
            max_attempts, initial_backoff))
    else:
        print()

    results = []
    completed = 0
    resume = {}  # filepath -> session id, so a retry continues a chunked upload
    started = time.time()

    with ThreadPoolExecutor(max_workers=workers) as ex:
        if takeout:
            futures = dict(
                (ex.submit(upload_planned, e, planned[id(e)], classes_map, endpoint, max_attempts,
                           initial_backoff, session, mode, chunked, validate, resume), e)
                for e in files)
        else:
            futures = dict(
                (ex.submit(upload_file, fp, source_dir, classes_map, endpoint, max_attempts,
                           initial_backoff, session, dest, mode, chunked, validate, resume), fp)
                for fp in files)
        for future in as_completed(futures):
            completed += 1
            r = future.result()
            results.append(r)
            icon = {"success": "+", "queued": "...", "duplicate": "=", "skipped": "!",
                    "failed": "x"}[r.outcome.value]
            fname = os.path.basename(r.filepath)
            atts  = " (attempt {})".format(r.attempts) if r.attempts > 1 else ""
            print("  [{:>{w}}/{}] {} {}{}  {}".format(completed, total, icon, fname, atts,
                                                     _one_line(r.message), w=len(str(total))))

    session.logout()

    tally = apply_delete_source(results, all_files) if delete_source else None
    print_summary(results, verbose_dupes, elapsed=time.time() - started,
                  not_allowed=not_allowed, deleted=tally, report_path=report)

    failed_count = sum(1 for r in results if r.outcome == Outcome.FAILED)
    if failed_count == total:
        return 2
    if failed_count > 0:
        return 1
    return 0


# -- Google Takeout (--takeout) ----------------------------------------------
# The same reading as the server's Google Takeout importer, done here so a
# Takeout goes up from the machine it was downloaded to. Input: the extracted
# Takeout folder, the takeout-*.zip files as downloaded, or a mix (one export
# is split over many zips and a sidecar can sit in another zip than its photo).
#   * sidecars: <name>.json, <name>.supplemental-metadata.json, truncated
#     (".supplemental-met.json", ".sup.json"), with the duplicate counter moved
#     (IMG(1).jpg <-> IMG.jpg(1).json); long names truncated, so the sidecar's
#     "title" is the original name;
#   * an album folder (with its metadata.json title) holds COPIES: identical
#     files go up once, in every album they appear in;
#   * "-edited" copies (localised) share the original's sidecar;
#   * live photos: the video beside a still with the same stem gets the still's
#     date and albums;
#   * trashed items (sidecar "trashed", a Trash / Bin folder) are left out.
TAKEOUT_MEDIA = MEDIA_EXTENSIONS - AUDIO_EXTENSIONS - BOOK_EXTENSIONS
TAKEOUT_YEAR_RE = re.compile(r"(?:^|\D)((?:19|20)\d\d)\s*$")
TAKEOUT_SUPP = "supplemental-metadata"
TAKEOUT_EDITED = ("-edited", "-bearbeitet", "-modifié", "-modifie", "-modificato", "-editado", "-editada",
                  "-bewerkt", "-edytowane", "-redigerad", "-redigeret", "-redigert", "-muokattu", "-upraveno",
                  "-szerkesztett", "-编辑", "-編集済み", "-편집됨", "-изменено")
TAKEOUT_TRASH = {"trash", "bin", "papierkorb", "corbeille", "papelera", "cestino", "prullenbak", "kosz",
                 "lixeira", "papperskorg", "roskakori", "koš", "корзина", "ゴミ箱", "휴지통", "回收站"}


class TakeoutEntry(object):
    """! @brief One file of the export: loose on disk or a zip member."""

    def __init__(self, vpath, size, path, member=None, crc=None):
        self.vpath, self.size, self.path, self.member = vpath, size, path, member
        self.name = vpath.rsplit("/", 1)[-1]
        self.folder = vpath.rsplit("/", 1)[0] if "/" in vpath else ""
        self._crc = crc

    def read(self):
        if self.member is None:
            with open(self.path, "rb") as fh:
                return fh.read()
        with zipfile.ZipFile(self.path) as z:
            return z.read(self.member)

    def key(self):
        """! @brief (size, CRC32): equal for an album's copy of a photo."""
        if self._crc is None:
            crc = 0
            with open(self.path, "rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""):
                    crc = zlib.crc32(block, crc)
            self._crc = crc
        return (self.size, self._crc)

    def materialize(self, tmpdir):
        """! @brief A path to upload from: the file itself, or the member unpacked."""
        if self.member is None:
            return self.path
        out = os.path.join(tmpdir, self.name)
        with zipfile.ZipFile(self.path) as z, z.open(self.member) as src, open(out, "wb") as dst:
            for block in iter(lambda: src.read(1 << 20), b""):
                dst.write(block)
        return out


def takeout_entries(source_dir):
    """! @brief Every file of the export: loose files by their path under source_dir,
    zip members by their path inside the zip (so all the zips merge into one tree)."""
    out = []
    for path in _walk(source_dir):
        if path.lower().endswith(".zip"):
            try:
                with zipfile.ZipFile(path) as z:
                    for info in z.infolist():
                        if not info.is_dir():
                            out.append(TakeoutEntry(info.filename.replace("\\", "/"), info.file_size,
                                                    path, info.filename, info.CRC))
            except (zipfile.BadZipFile, OSError) as e:
                log_error("takeout: can't read {}: {}".format(path, e))
            continue
        rel = os.path.relpath(path, source_dir).replace("\\", "/")
        out.append(TakeoutEntry(_tk_anchor(rel), os.path.getsize(path), path))
    return out


def _tk_anchor(rel):
    """! @brief A loose file's path from its 'Takeout' folder on, as inside the zips.
    The zips may be unpacked all into one folder or each into its own
    takeout-...-001/ folder (Windows' Extract All), with or without the
    Takeout/ folder inside: every layout gives the same path."""
    parts = rel.split("/")
    for i in range(len(parts) - 2, -1, -1):
        if parts[i].lower() == "takeout":
            return "/".join(parts[i:])
    for i in range(len(parts) - 2, -1, -1):
        if parts[i].lower().startswith("takeout-"):
            return "Takeout/" + "/".join(parts[i + 1:])
    return rel


def _tk_counter(b):
    m = re.match(r"^(.*)\((\d+)\)$", b)
    return (m.group(1), int(m.group(2))) if m else (b, None)


def takeout_json_target(json_name):
    """! @brief 'IMG.jpg.supplemental-metadata(1).json' -> ('IMG.jpg', 1),
    'IMG.jpg(1).json' -> ('IMG.jpg', 1), 'IMG.jpg.sup.json' -> ('IMG.jpg', None)."""
    base, n = _tk_counter(json_name[:-5])
    if "." in base:
        head, last = base.rsplit(".", 1)
        if "." in head and last and TAKEOUT_SUPP.startswith(last.lower()):
            base = head
            if n is None:
                base, n = _tk_counter(base)
    return base, n


def _tk_with_counter(name, n):
    st, ext = os.path.splitext(name)
    return "{}({}){}".format(st, n, ext)


def _tk_edited_original(name):
    st, ext = os.path.splitext(name)
    low = st.lower()
    for suf in TAKEOUT_EDITED:
        if low.endswith(suf):
            return st[:len(st) - len(suf)] + ext
    return None


def _tk_is_video(name):
    return os.path.splitext(name)[1].lower() in VIDEO_EXTENSIONS


def _tk_taken(data):
    """! @brief The sidecar's capture time as an XMP date (UTC), or None."""
    ts = ((data or {}).get("photoTakenTime") or {}).get("timestamp")
    try:
        if ts in (None, "", "0"):
            return None
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _tk_gps_coord(value, pos, neg):
    v = abs(float(value))
    d = int(v)
    return "{},{:.6f}{}".format(d, (v - d) * 60, pos if float(value) >= 0 else neg)


def _tk_gps(data):
    """! @brief The sidecar's position as XMP tokens ({} when it has none)."""
    for k in ("geoData", "geoDataExif"):
        g = (data or {}).get(k) or {}
        try:
            lat, lon = float(g.get("latitude")), float(g.get("longitude"))
        except (TypeError, ValueError):
            continue
        if (abs(lat) < 1e-9 and abs(lon) < 1e-9) or abs(lat) > 90 or abs(lon) > 180:
            continue
        out = {"exif:GPSLatitude": _tk_gps_coord(lat, "N", "S"),
               "exif:GPSLongitude": _tk_gps_coord(lon, "E", "W")}
        try:
            if g.get("altitude") not in (None, "") and float(g["altitude"]) != 0:
                out["exif:GPSAltitude"] = float(g["altitude"])
        except (TypeError, ValueError):
            pass
        return out
    return {}


def _tk_json(entry):
    try:
        d = json.loads(entry.read().decode("utf-8", "replace"))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def _tk_is_sidecar(d):
    return "title" in d and ("photoTakenTime" in d or "creationTime" in d)


def takeout_scan(entries):
    """! @brief -> [(entry, data, albums, edited, trashed, has_edited_twin, companions)],
    one per distinct photo / video (album copies folded in)."""
    folders = {}
    for e in entries:
        folders.setdefault(e.folder, []).append(e)
    records = []
    companions_of, companion_ids = {}, set()
    for folder, es in folders.items():
        fname = folder.rsplit("/", 1)[-1]
        media = dict((e.name, e) for e in es if os.path.splitext(e.name)[1].lower() in TAKEOUT_MEDIA)
        if not media:
            continue
        album_title, sidecars = None, []
        for e in es:
            if not e.name.lower().endswith(".json"):
                continue
            d = _tk_json(e)
            if d is None:
                continue
            if _tk_is_sidecar(d):
                sidecars.append((e, d))
            elif d.get("title") and not album_title:
                album_title = str(d["title"]).strip()
        is_year = bool(TAKEOUT_YEAR_RE.search(fname)) and not album_title
        trash = fname.strip().lower() in TAKEOUT_TRASH

        match, leftovers, stems = {}, [], {}
        for n in media:
            stems.setdefault(os.path.splitext(n)[0], []).append(n)
        for je, d in sidecars:
            target, cnt = takeout_json_target(je.name)
            title = str(d.get("title") or "")
            cands = [_tk_with_counter(target, cnt), _tk_with_counter(title, cnt)] if cnt else [target, title]
            if cnt is None and "." not in target and len(stems.get(target, [])) == 1:
                cands.append(stems[target][0])          # old style: IMG_1234.json
            hit = next((c for c in cands if c in media and c not in match), None)
            if hit:
                match[hit] = d
            else:
                leftovers.append((cnt, title or target, d))
        for cnt, title, d in leftovers:                  # truncated long names
            tst, text = os.path.splitext(title)
            for mn in media:
                if mn in match:
                    continue
                mst, mext = os.path.splitext(mn)
                core = re.sub(r"\(\d+\)$", "", mst)
                if mext.lower() != text.lower() or len(core) < 10 or not tst.startswith(core):
                    continue
                if cnt is not None and not mst.endswith("({})".format(cnt)):
                    continue
                match[mn] = d
                break

        by_stem = {}
        for n, e in media.items():
            by_stem.setdefault(os.path.splitext(n)[0].lower(), []).append(e)
        for es2 in by_stem.values():
            imgs = [e for e in es2 if not _tk_is_video(e.name)]
            vids = [e for e in es2 if _tk_is_video(e.name)]
            if len(imgs) == 1 and vids:
                companions_of[id(imgs[0])] = vids
                companion_ids.update(id(v) for v in vids)

        with_edit = set(o for o in (_tk_edited_original(n) for n in media) if o and o in media)
        for n, e in media.items():
            d = match.get(n)
            orig = _tk_edited_original(n)
            edited = bool(orig and orig in media)
            if edited:
                d = d or match.get(orig)
            if d is None and id(e) in companion_ids:
                parent = next((p for p in media.values()
                               if id(e) in set(id(v) for v in companions_of.get(id(p), []))), None)
                d = match.get(parent.name) if parent else None
            records.append((e, d, album_title, is_year, edited, trash, n in with_edit))

    # one item per distinct content; only same-size files need their CRC
    sizes = {}
    for r in records:
        sizes[r[0].size] = sizes.get(r[0].size, 0) + 1
    groups = {}
    for r in records:
        groups.setdefault(r[0].key() if sizes[r[0].size] > 1 else (r[0].size, id(r[0])), []).append(r)
    out = []
    for recs in groups.values():
        if all(id(r[0]) in companion_ids for r in recs):
            continue                                     # goes up with its still
        recs.sort(key=lambda r: (r[1] is None, not r[3], r[0].vpath))
        entry, data, _a, _y, edited = recs[0][:5]
        data = data or next((r[1] for r in recs if r[1]), None) or {}
        albums = list(dict.fromkeys(r[2] for r in recs if r[2]))
        comps, seen = [], set()
        for r in recs:
            for v in companions_of.get(id(r[0]), []):
                if (v.size, v.vpath) not in seen:
                    seen.add((v.size, v.vpath))
                    comps.append(v)
        out.append((entry, data, albums, edited, any(r[5] for r in recs) or bool(data.get("trashed")),
                    any(r[6] for r in recs), comps))
    return out


def takeout_plan(entries, dest="google-photos", edited_mode="both", people_prefix="people:"):
    """! @brief What goes up: [(entry, {"folder", "name", "metadata"})] and
    [(vpath, why)] for what is left out. Each item lands in <dest>/<year taken>."""
    plan, left_out = [], []
    for entry, data, albums, edited, trashed, has_edit, comps in takeout_scan(entries):
        if trashed:
            left_out.append((entry.vpath, "in Google Photos' trash"))
            continue
        if edited_mode == "original" and edited:
            left_out.append((entry.vpath, "edited copy (--takeout-edited original)"))
            continue
        if edited_mode == "edited" and has_edit and not edited:
            left_out.append((entry.vpath, "original of an edited photo (--takeout-edited edited)"))
            continue
        taken = _tk_taken(data)
        year = taken[:4] if taken else None
        if not year:
            m = TAKEOUT_YEAR_RE.search(entry.folder.rsplit("/", 1)[-1])
            year = m.group(1) if m else "unknown-date"
        name = entry.name
        title = str(data.get("title") or "")
        st, ext = os.path.splitext(name)
        tst, text = os.path.splitext(title)
        core = re.sub(r"\(\d+\)$", "", st)
        if title and text.lower() == ext.lower() and len(tst) > len(core) and tst.startswith(core) \
                and not edited and "/" not in title and "\\" not in title:
            name = title                                 # Takeout truncated the file name
        tags = []
        if data.get("favorited"):
            tags.append("favorite")
        if data.get("archived"):
            tags.append("archived")
        if edited:
            tags.append("edited")
        tags += ["{}{}".format(people_prefix, str(p.get("name")).strip())
                 for p in data.get("people") or [] if isinstance(p, dict) and p.get("name")]
        meta = {"tags": list(dict.fromkeys(tags)), "description": str(data.get("description") or ""),
                "regions": []}
        if albums:
            meta["albums"] = albums
        xmp = {}
        if taken:
            xmp["exif:DateTimeOriginal"] = taken
        xmp.update(_tk_gps(data))
        if xmp:
            meta["xmp_fallback"] = xmp                    # the file's own EXIF wins
        folder = "/".join(p for p in (dest, year) if p)
        plan.append((entry, {"folder": folder, "name": name, "metadata": meta}))
        for v in comps:
            cm = dict(meta, tags=list(dict.fromkeys(meta["tags"] + ["live-photo"])))
            plan.append((v, {"folder": folder, "name": v.name, "metadata": cm}))
    return plan, left_out


def looks_like_takeout(source_dir):
    """! @brief A Google Takeout in source_dir (for a hint when --takeout is missing)."""
    for root, dirs, files in os.walk(source_dir):
        if any(f.lower().startswith("takeout-") and f.lower().endswith(".zip") for f in files):
            return True
        if any(f.endswith(".supplemental-metadata.json") for f in files):
            return True
        if os.path.relpath(root, source_dir).count(os.sep) > 3:
            dirs[:] = []
    return False


def upload_planned(entry, plan, classes_map, endpoint, max_attempts, initial_backoff, session,
                   mode, chunked, validate, resume):
    """! @brief upload_file for a Takeout item: a zip member is unpacked to a
    temporary file first and removed after."""
    tmp = tempfile.mkdtemp(prefix="cim-takeout-") if entry.member is not None else None
    try:
        path = entry.materialize(tmp)
        r = upload_file(path, "", classes_map, endpoint, max_attempts, initial_backoff, session,
                        "", mode, chunked, validate, resume, plan=plan)
        r.filepath = entry.vpath
        return r
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


# -- remote link (Remote access on the server) ------------------------------
## @brief Where the pairing (this tool's key, the server's key) is kept.
LINK_CONFIG = os.path.join(os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config"),
                           "cim-upload", "link.json")
DEFAULT_STUN = ["stun.l.google.com:19302", "stun.cloudflare.com:3478"]


def _b64e(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _b64d(s):
    s = str(s or "")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def load_link():
    """! @brief The link client (modules/remote_access/link.py and dht.py): bundled
    inside the cim-upload executable, else read from the repo next to this script.
    @return (link, dht) modules; raises RuntimeError with what is missing."""
    if sys.version_info < (3, 7):
        raise RuntimeError("the direct link needs Python 3.7+ (or the cim-upload executable)")
    base = getattr(sys, "_MEIPASS", None)
    here = os.path.join(base, "cimlink") if base else \
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "modules", "remote_access")
    mods = []
    for name, fname in (("cimlink", "link.py"), ("cimlink_dht", "dht.py")):
        path = os.path.join(here, fname)
        if name in sys.modules:
            mods.append(sys.modules[name])
            continue
        if not os.path.exists(path):
            raise RuntimeError("the direct link code is not here ({}); use the cim-upload executable".format(path))
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
        except ImportError as e:
            raise RuntimeError("the direct link needs the 'cryptography' package ({}): pip install "
                               "cryptography, or use the cim-upload executable".format(e))
        sys.modules[name] = mod
        mods.append(mod)
    return mods[0], mods[1]


def read_link_config(path=LINK_CONFIG):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_link_config(cfg, path=LINK_CONFIG):
    """! @brief Save the pairing, readable by this user only (it holds a private key)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    os.replace(tmp, path)


def pairing_code(cfg):
    """! @brief This tool's pairing code (same fs1 format as the phone app's). "app" tells
    the server which client it is: the desktop app's gets the whole app over the link."""
    d = {"v": 1, "name": cfg["name"], "url": "", "pub": cfg["pub"], "key": cfg["key_in"],
         "id": cfg["id"], "peer_name": "", "app": cfg.get("app") or "upload"}
    if cfg.get("sas"):
        d["sas"] = 1        # this app shows check words: the server holds its key until they match
    body = json.dumps(d, separators=(",", ":")).encode()
    return "fs1." + _b64e(body)


def parse_pairing_code(code):
    code = str(code or "").strip()
    if not code.startswith("fs1."):
        raise ValueError("not a pairing code (it starts with fs1.)")
    try:
        d = json.loads(_b64d(code[4:]).decode())
    except Exception:
        raise ValueError("the pairing code is damaged")
    if not isinstance(d, dict) or not d.get("pub") or len(_b64d(d["pub"])) != 32:
        raise ValueError("the pairing code has no key")
    return d


## @brief The 64 check words, in the same order as modules/family_share/pairing.py WORDS and
# the phone app's Sas.WORDS (tests pin them together).
CHECK_WORDS = ["apple", "anchor", "bear", "bell", "bike", "bird", "boat", "book", "bread", "bus", "cake",
               "camera", "car", "carrot", "cat", "cheese", "cherry", "clock", "cloud", "corn", "cow", "crab",
               "crown", "dog", "drum", "duck", "egg", "fire", "fish", "flower", "fox", "frog", "gift", "grapes",
               "guitar", "hammer", "hat", "heart", "horse", "house", "key", "kite", "lemon", "lion", "lock",
               "moon", "mouse", "mushroom", "owl", "panda", "pear", "pencil", "pig", "pizza", "rabbit", "rocket",
               "shoe", "snail", "star", "sun", "tiger", "train", "tree", "whale"]


def check_words(server_pub_b64, device_pub_b64):
    """! @brief The four words that prove both ends hold the same two keys: what My devices
    shows for this app's row (pairing.code_words). A key swapped in transit changes them."""
    h = hashlib.sha256(b"cimfamily/pair/v1\ncode" + _b64d(server_pub_b64) + _b64d(device_pub_b64)).digest()
    bits = (h[0] << 16) | (h[1] << 8) | h[2]
    return [CHECK_WORDS[(bits >> (18 - 6 * i)) & 63] for i in range(4)]


def new_link_identity(cfg, name="", app="upload", sas=False):
    """! @brief Give a link config its own key pair, secret and name (once). @return cfg.
    @param sas  this app shows check words (check_words): its code asks the server to hold
                its key until they are confirmed in My devices."""
    link, _ = load_link()
    if not cfg.get("priv"):
        priv = link.raw_priv(link.X25519PrivateKey.generate())
        cfg.update(priv=_b64e(priv), pub=_b64e(link.pub_of(priv)), key_in=_b64e(os.urandom(32)),
                   id=uuid.uuid4().hex, name=name or app + "-" + re.sub(r"[^a-z0-9-]+", "-",
                                                                       socket.gethostname().lower())[:40])
    elif name:
        cfg["name"] = name
    cfg["app"] = app
    cfg["sas"] = bool(sas)
    return cfg


def take_server_code(cfg, code):
    """! @brief Store the server's pairing code ("Code for the app") in cfg.
    @throws ValueError with what is wrong with it."""
    d = parse_pairing_code(code)
    if d["pub"] == cfg.get("pub"):
        raise ValueError("that is this app's own pairing code; paste the server's.")
    cfg.update(server_pub=d["pub"], server_name=str(d.get("name") or ""),
               server_url=str(d.get("url") or ""))
    if d.get("peer_name"):
        cfg["name"] = str(d["peer_name"])
    ra = d.get("ra") if isinstance(d.get("ra"), dict) else {}
    if ra.get("mode") == "remote":
        # how to find the server from outside, so the link works before it is ever
        # reached directly (refresh_link_config keeps it current while it is)
        cfg.update(gateways=list(ra.get("gw") or []), stun=list(ra.get("stun") or []) or DEFAULT_STUN,
                   dht=bool(ra.get("dht")))
    return cfg


def link_pair(code="", name="", path=LINK_CONFIG, app="upload", cmd="cim-upload", sas=False):
    """! @brief --pair: make this tool's key (once), take the server's code when given,
    print this tool's code (and, with sas, the check words to confirm). @return the exit code."""
    cfg = read_link_config(path)
    try:
        new_link_identity(cfg, name, app, sas)
    except RuntimeError as e:
        print("Error: {}".format(e))
        return 2
    if code:
        try:
            take_server_code(cfg, code)
        except ValueError as e:
            print("Error: {}".format(e))
            return 2
    write_link_config(cfg, path)
    print("This app's pairing code (name {}):\n\n{}\n".format(cfg["name"], pairing_code(cfg)))
    if cfg.get("server_pub"):
        print("[*] Paired with {} (key {}). Settings saved in {}.".format(
            cfg.get("server_name") or "the server", fingerprint(cfg["server_pub"]), path))
        print("    If the server doesn't have the code above yet: Settings -> My devices -> add a device, "
              "paste it.")
        if sas:
            print("[!] Check words: {}\n    In My devices this app's row must show exactly these; press "
                  "\"They match\" there\n    (over HTTPS, on the server itself or from a local network). "
                  "Different words: remove the device, someone swapped a key.".format(
                      " ".join(check_words(cfg["server_pub"], cfg["pub"]))))
    else:
        print("Next: on the server, Settings -> My devices -> add a device and paste the code above,\n"
              "then click \"Code for the app\" and run:  {} --pair <that code>".format(cmd))
    return 0


def fingerprint(pub_b64):
    h = hashlib.sha256(_b64d(pub_b64)).hexdigest()[:16]
    return " ".join(h[i:i + 4] for i in range(0, 16, 4))


LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
NEARBY_TIMEOUT = 10.0       # seconds for the link to a server on this network
LINK_PORT_DEFAULT = 47100   # the server's remote_access_port default


def normalize_url(url):
    """! @brief `10.11.0.3` or `host:8000` -> `http://10.11.0.3` / `http://host:8000`
    (a bare host has no scheme, so urllib can't use it and it never "answers")."""
    url = (url or "").strip()
    if url and "://" not in url:
        url = "http://" + url
    return url.rstrip("/")


def direct_link_targets(cfg, urls=()):
    """! @brief UDP addresses to dial the server's link at directly (same network: no
    gateway or DHT needed): each known host of the server (the --url given, the last one
    that answered, the one in the pairing code) on the link's port. @return [(ip, port)]."""
    port = int(cfg.get("port") or LINK_PORT_DEFAULT)
    hosts = []
    for u in list(urls) + [cfg.get("lan_url") or "", cfg.get("server_url") or ""]:
        h = urllib.parse.urlsplit(normalize_url(u)).hostname if u else None
        if h and h not in hosts:
            hosts.append(h)
    out = []
    for h in hosts:
        try:
            infos = socket.getaddrinfo(h, port, 0, socket.SOCK_DGRAM)
        except (OSError, UnicodeError):
            continue
        for info in infos:
            a = (info[4][0], port)
            if a not in out:
                out.append(a)
    return out


def _proxy_env(url=""):
    """! @brief The proxy variables in the environment that a request to `url` would use, by
    name (for messages), else ""."""
    scheme = (urllib.parse.urlsplit(url).scheme or "http").lower()
    names = ("{}_proxy".format(scheme), "all_proxy")
    if urllib.request.proxy_bypass_environment(urllib.parse.urlsplit(url).hostname or ""):
        return ""
    return ", ".join(sorted(k for k in os.environ if k.lower() in names and os.environ[k]))


def _urlopen(url, timeout, context=None):
    """! @brief urlopen, without the environment's proxy for an address on this machine."""
    if is_loopback_url(url):
        handlers = [urllib.request.ProxyHandler({})]
        if context is not None:
            handlers.append(urllib.request.HTTPSHandler(context=context))
        return urllib.request.build_opener(*handlers).open(url, timeout=timeout)
    return urllib.request.urlopen(url, timeout=timeout, context=context)


def is_loopback_url(url):
    """! @brief Does `url` point at this machine (nothing crosses a network)?"""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in LOOPBACK_HOSTS or host.startswith("127.")


def plain_http_warning(url):
    """! @brief A warning when `url` is plain HTTP to another machine (a password, an API key
    and every file would cross the network unencrypted), else ""."""
    if urllib.parse.urlsplit(url).scheme != "http" or is_loopback_url(url):
        return ""
    return ("Warning: {} is plain HTTP to another machine: your password and files cross the "
            "network unencrypted. Use its https:// address, or pair this app (--pair) and use "
            "the encrypted link (--link on).".format(url))


def transport_policy(url, verify=True, timeout=5.0):
    """! @brief The server's answer to "may I use plain HTTP from here?"
    (/api/transport/pub/policy: {policy, secure, local, accepted}), or None when it
    doesn't say (an older server, or no answer)."""
    ctx = None
    if url.startswith("https") and not verify:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    try:
        with _urlopen(url.rstrip("/") + "/api/transport/pub/policy", timeout, ctx) as r:
            j = _json(r.read())
    except Exception:
        return None
    return j if isinstance(j, dict) and j.get("ok") else None


def reachable(url, timeout=3.0):
    """! @brief Does anything answer TCP at the URL's host and port?"""
    u = urllib.parse.urlsplit(url)
    port = u.port or (443 if u.scheme == "https" else 80)
    try:
        socket.create_connection((u.hostname, port), timeout).close()
        return True
    except (OSError, ValueError, TypeError):
        return False


def answers(url, verify=True, timeout=5.0):
    """! @brief Does the server itself answer at `url` (over HTTPS: with a certificate that
    checks out)? An open port alone may be a proxy whose app is down, or a self-signed server."""
    ctx = None
    if url.startswith("https") and not verify:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    try:
        with _urlopen(url.rstrip("/") + "/api/auth/config", timeout, ctx) as r:
            return "enabled" in _json(r.read())
    except Exception:
        return False


def refresh_link_config(url, cfg, verify=True, path=LINK_CONFIG):
    """! @brief While the server answers directly, keep its gateway list (public endpoint)."""
    ctx = None
    if url.startswith("https") and not verify:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    try:
        with _urlopen(url.rstrip("/") + "/api/remote_access/pub/client", 5, ctx) as r:
            j = _json(r.read())
    except Exception:
        return
    if j.get("ok"):
        cfg.update(gateways=list(j.get("gateways") or []), stun=list(j.get("stun") or []) or DEFAULT_STUN,
                   dht=bool(j.get("dht")), lan_url=url)
        if j.get("port"):
            cfg["port"] = int(j["port"])
        try:
            write_link_config(cfg, path)
        except OSError:
            pass


class LinkTunnel(object):
    """! @brief The direct link on its own thread: a 127.0.0.1 port that reaches the
    server's app. Everything else in this script talks to that port unchanged."""

    def __init__(self, cfg, gateways=(), dht=False, url=""):
        self.cfg = cfg
        self.gateways = list(cfg.get("gateways") or []) + [g for g in gateways if g not in (cfg.get("gateways") or [])]
        self.dht = dht or bool(cfg.get("dht"))
        self.targets = direct_link_targets(cfg, [url] if url else [])
        last = cfg.get("last_addr")            # where it answered last: worth one try first
        if isinstance(last, list) and len(last) == 2 and tuple(last) not in self.targets:
            self.targets.append(tuple(last))
        self.dht_state = None                  # the file the DHT's nodes are kept in between runs
        self.url = url
        self.loop = None
        self.client = None
        self.via = ""

    def _nearby(self):
        """! @brief Is the server on this very network: its address private, and answering?"""
        try:
            ip = ipaddress.ip_address(socket.gethostbyname(urllib.parse.urlsplit(self.url).hostname or ""))
        except (OSError, ValueError):
            return False
        return ip.is_private and answers(self.url, False, timeout=3.0)

    def start(self, timeout=0.0):
        """! @brief Find the server and connect. @return the local base URL."""
        link, dht = load_link()
        # over the DHT: a walk from cold, then up to 30 s until the server next looks for us
        timeout = timeout or (75.0 if self.dht else 45.0)
        if self.targets and self._nearby():
            # right here: the link port answers or it doesn't (closed, or this app's key is not
            # let in yet); the DHT could only tell where the server is
            self.dht, timeout = False, min(timeout, NEARBY_TIMEOUT)
        if not self.gateways and not self.dht and not self.targets:
            raise RuntimeError("no gateway known, no server address and the DHT is off: pass --url "
                               "<server address>, --gateway host:port or --dht")
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="cimlink", daemon=True).start()

        async def boot():
            c = link.Client(_b64d(self.cfg["priv"]), _b64d(self.cfg["server_pub"]), use_dht=self.dht,
                            gateways=self.gateways, stun=self.cfg.get("stun") or DEFAULT_STUN)
            await c.open()
            if self.dht:
                c.dht = dht.Dht(c.sendto, c.resolve, state_path=self.dht_state, qps=20, burst=32)
            try:
                await c.connect(extra_targets=self.targets, timeout=timeout)
            except Exception:
                c.close()
                raise
            port = await c.serve_local()
            return c, port
        try:
            self.client, port = asyncio.run_coroutine_threadsafe(boot(), self.loop).result(timeout + 15)
        except Exception as e:
            self.close()
            raise RuntimeError(str(e) or type(e).__name__)
        self.via = self.client.path_note
        return "http://127.0.0.1:{}".format(port)

    def close(self):
        """! @brief Close the link and stop its thread, letting its tasks finish cancelling."""
        if self.loop is None:
            return

        async def down():
            if self.client is not None:
                self.client.close()
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        try:
            asyncio.run_coroutine_threadsafe(down(), self.loop).result(5)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.loop = None


def sealed_route(url, cfg, verify=True):
    """! @brief The encrypted link inside requests to `url` itself: no UDP, gateway or DHT, and a
    second layer when `url` is HTTPS. @return (base_url, tunnel).
    @throws when the server has no such link (older, Remote access off) or refuses this key
    (the link module's LinkRefused)."""
    link, _ = load_link()
    ctx = None
    if url.startswith("https") and not verify:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    tunnel = link.SealedTunnel(url, _b64d(cfg["priv"]), _b64d(cfg["server_pub"]), ctx)
    return tunnel.start(), tunnel


def open_route(url, link_mode, gateways=(), dht=False, verify=True, path=LINK_CONFIG, say=print,
               who="this uploader", pair_hint="--pair"):
    """! @brief Pick how to reach the server.

    Paired, the link goes through url itself whenever that answers (sealed_route): the modes
    differ in what happens when it can't.

    off   always url. on: always the link (paired, else an error).
    auto  url when it answers and accepts plain HTTP from here (or is HTTPS with a valid
          certificate, or this machine); the link (when paired) when it doesn't answer, or refuses plain HTTP from
          here (the server's "Plain HTTP from other machines" setting) - unpaired, that
          refusal is an error saying how to connect.
    @return (base_url, tunnel or None, error)."""
    url = normalize_url(url)
    if link_mode == "off":
        return url, None, ""
    cfg = read_link_config(path)
    paired = bool(cfg.get("priv") and cfg.get("server_pub"))
    if link_mode == "on" and not paired:
        return url, None, "Error: the link is on, but {} is not paired yet ({}).".format(who, pair_hint)
    why = "the link is on"
    refused = ""
    if paired and (link_mode == "on" or not is_loopback_url(url)) and reachable(url):
        try:
            base, tunnel = sealed_route(url, cfg, verify)
        except Exception as e:
            if type(e).__name__ == "LinkRefused":
                refused = "Error: {}".format(e)
        else:
            refresh_link_config(url, cfg, verify, path)   # for when url doesn't answer one day
            say("[*] Encrypted link to {} through {}.".format(cfg.get("server_name") or "the server", url))
            return base, tunnel, ""
    if link_mode == "on" and not is_loopback_url(url) and reachable(url):
        refresh_link_config(url, cfg, verify, path)   # it answers: learn its link port and gateways
    if link_mode == "auto":
        # paired, an HTTPS address must really work (certificate, app behind the proxy): the
        # link is there for when it doesn't
        if reachable(url) and (not paired or not url.startswith("https") or answers(url, verify)):
            if is_loopback_url(url):
                return url, None, ""        # this machine: nothing crosses a network
            pol = transport_policy(url, verify)
            if pol is None or pol.get("accepted", True):
                if paired:
                    refresh_link_config(url, cfg, verify, path)
                return url, None, ""
            if not paired:
                return url, None, ("Error: {} refuses plain HTTP from this machine. Use its https:// "
                                   "address, or pair {} ({}) to connect over the encrypted link."
                                   ).format(url, who, pair_hint)
            if pol.get("policy"):
                refresh_link_config(url, cfg, verify, path)   # it answers: learn its gateways
            why = "{} refuses plain HTTP from here".format(url)
        elif not paired:
            return url, None, ""
        else:
            why = "{} does not answer from here".format(url)
    if refused:
        return url, None, refused              # it would refuse the same key over UDP
    say("[*] {} - connecting over the direct link (end-to-end encrypted)...".format(why))
    tunnel = LinkTunnel(cfg, gateways, dht, url=url)
    tunnel.dht_state = os.path.join(os.path.dirname(path), "dht.json")
    try:
        base = tunnel.start()
    except RuntimeError as e:
        tunnel.close()
        return url, None, "Error: no direct link to the server: {}".format(e)
    conn = getattr(getattr(tunnel, "client", None), "conn", None)
    if conn is not None and cfg.get("last_addr") != list(conn.path):
        cfg["last_addr"] = list(conn.path)
        try:
            write_link_config(cfg, path)
        except OSError:
            pass
    say("[*] Linked to {} via {}.".format(cfg.get("server_name") or "the server", tunnel.via))
    return base, tunnel, ""


def main():
    parser = argparse.ArgumentParser(
        description="Bulk-upload media to the AI Media & Asset Manager.",
        epilog="Library sections: when --dest starts with a section (music, movies, tv, "
               "or any the server lists at /api/sections; also users/<name>/<section>), "
               "only files of the kinds that section takes are sent (plus its sidecars: "
               ".nfo and subtitles with videos, .cue/.log/.m3u with music); the rest are "
               "counted as not sent. Folders that do not follow the Plex layout "
               "(Artist/Album/track, 'Title (Year)/Title (Year).mkv', "
               "'Show (Year)/Season 01/Show - s01e01 - Title.mkv') get a warning, "
               "never a refusal.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("source_dir", nargs="?",
        help="Local folder to upload (recursively).")
    parser.add_argument("--url", default="http://localhost:8000",
        help="Base URL of the Media Manager server.")
    parser.add_argument("--dest", default="",
        help="Destination folder on the server to nest uploads under. The "
             "source's own subfolders are preserved beneath it, e.g. "
             "--dest myphotos uploads photos/cat.jpg to myphotos/photos/cat.jpg. "
             "A section name (music, movies, tv, ...) as the first segment "
             "filters by kind and checks the Plex layout (see below).")
    parser.add_argument("--delete-source", action="store_true",
        help="Remove each local file once the server's receipt proves it is stored: "
             "an inline receipt (needs --mode sync) or a duplicate reply whose "
             "reported sha256 equals the file's own (implies --validate). Nothing "
             "is removed after a 202 (queued), a retry, an error or a receipt "
             "without a sha256. Sidecars (.txt, .xmp, .nfo, subtitles, ...) go "
             "only together with their media file.")
    parser.add_argument("--dry-run", action="store_true",
        help="Send nothing and delete nothing: list what would be sent, what the "
             "section would not take, and the layout warnings.")
    parser.add_argument("--workers", type=int, default=8,
        help="Number of concurrent uploads.")
    parser.add_argument("--retries", type=int, default=3,
        help="Max attempts per file for transient errors (1 = no retry).")
    parser.add_argument("--backoff", type=float, default=2.0,
        help="Initial retry backoff in seconds (doubles each attempt).")
    parser.add_argument("--mode", choices=("auto", "sync", "spool"),
        default="auto",
        help="Ingest mode.")
    parser.add_argument("--verbose-duplicates", action="store_true",
        help="List every duplicate with its existing server path in the summary.")
    parser.add_argument("--report", default=None, metavar="FILE",
        help="Write every skipped / failed / not-sent file, grouped by reason, to FILE. "
             "Without it a report is written to the current folder only when the "
             "on-screen summary has to cut a list short.")
    parser.add_argument("--aggressive", action="store_true",
        help="Upload every file (except sidecars), including ones with a wrong "
             "or missing extension, and let the server try to convert them. "
             "Useful for recovering misnamed media.")
    chunk_group = parser.add_mutually_exclusive_group()
    chunk_group.add_argument("--chunked", dest="chunked", action="store_const", const="on",
        default="auto",
        help="Send every file through resumable chunked sessions (default: only files "
             "over 8 MB, when the server offers sessions; falls back to a single "
             "request on a server without them).")
    chunk_group.add_argument("--no-chunked", dest="chunked", action="store_const", const="off",
        help="Never use chunked sessions.")
    org_group = parser.add_mutually_exclusive_group()
    org_group.add_argument("--organize-music", dest="organize_music", action="store_const", const=True,
                           default=None,
                           help="Move each uploaded song into music/<artist>/<album>/ from its tags "
                                "(the server's music library template), after filling missing tags. "
                                "Default: the server's setting.")
    org_group.add_argument("--no-organize-music", dest="organize_music", action="store_const", const=False,
                           help="Keep songs where they are uploaded, whatever the server's setting.")
    parser.add_argument("--validate", action="store_true",
        help="Send each file's sha256; the server refuses damaged bytes and the file "
             "is sent again (on automatically when the server asks for it).")

    auth_group = parser.add_argument_group("authentication")
    auth_group.add_argument("--username", default=os.environ.get("CIM_USERNAME", ""),
        help="Username for servers with authentication enabled. "
             "Defaults to $CIM_USERNAME.")
    auth_group.add_argument("--password", default=None,
        help="Password. Prefer $CIM_PASSWORD or the interactive prompt - a "
             "password passed here is visible in ps output and shell history.")
    auth_group.add_argument("--password-file", default=None,
        help="Read the password from this file (first line). Safer than "
             "--password for scripts and cron jobs.")
    auth_group.add_argument("--no-verify-tls", action="store_true",
        help="Skip TLS certificate verification (self-signed https servers).")

    tk_group = parser.add_argument_group("Google Takeout")
    tk_group.add_argument("--takeout", action="store_true",
        help="source_dir is a Google Takeout of Google Photos (the extracted folder, the "
             "takeout-*.zip files as downloaded, or both): each photo goes up once with its "
             "date, place, description, people, favourite flag and albums from the .json "
             "sidecars, into <--dest, default google-photos>/<year>. A date or place the photo's "
             "own EXIF already has is kept.")
    tk_group.add_argument("--takeout-edited", choices=("both", "original", "edited"), default="both",
        help="Edited copies (IMG-edited.jpg): send both, only the originals, or only the "
             "edited copy where there is one.")
    link_group = parser.add_argument_group("away from home (Remote access on the server)")
    link_group.add_argument("--pair", nargs="?", const="", default=None, metavar="CODE",
        help="Pair this uploader like the phone app: without CODE, print this uploader's pairing "
             "code (paste it in Settings -> My devices); with the server's code (\"Code for the app\"), "
             "store it. Then exit.")
    link_group.add_argument("--name", default="",
        help="This uploader's name for --pair (default upload-<hostname>).")
    link_group.add_argument("--link", choices=("auto", "on", "off"), default=None,
        help="auto: use the encrypted link when paired and --url does not answer or refuses plain "
             "HTTP from here; on: always (nothing crosses the network unencrypted); off: never. "
             "Default: the one saved with --set-link, else auto.")
    link_group.add_argument("--set-link", choices=("auto", "on", "off"), default=None, metavar="MODE",
        help="Save the default for --link (auto, on, off) with the pairing. 'on' makes every run "
             "go over the encrypted link. With no source_dir, exits after saving.")
    link_group.add_argument("--gateway", action="append", default=[], metavar="HOST:PORT",
        help="A Remote access gateway to try (repeatable); the server's own list is learnt "
             "whenever it answers directly.")
    link_group.add_argument("--dht", action="store_true",
        help="Also look the server up on the BitTorrent DHT (slower; when it has no gateway).")
    link_group.add_argument("--link-config", default=LINK_CONFIG,
        help="Where the pairing is kept.")
    args = parser.parse_args()

    if args.set_link is not None:
        cfg = read_link_config(args.link_config)
        cfg["link"] = args.set_link
        write_link_config(cfg, args.link_config)
        print("[*] --link defaults to '{}' from now on ({}).".format(args.set_link, args.link_config))
    if args.pair is not None:
        code = link_pair(args.pair, args.name, args.link_config)
        if code == 0 and args.source_dir:
            print("[*] Nothing was uploaded: --pair only pairs. Run the same command without "
                  "--pair to upload {}.".format(args.source_dir))
        sys.exit(code)
    if not args.source_dir:
        if args.set_link is not None:
            sys.exit(0)
        parser.error("source_dir is required (or --pair)")
    link_mode = args.link or read_link_config(args.link_config).get("link") or "auto"
    args.url = normalize_url(args.url)

    # Password: --password-file, then $CIM_PASSWORD, then --password, then a prompt
    # (only with a tty, so cron never hangs).
    password = ""
    if args.password_file:
        try:
            with open(args.password_file, "r", encoding="utf-8") as fh:
                password = fh.readline().strip()
        except OSError as e:
            print("Error: cannot read --password-file: {}".format(e))
            sys.exit(2)
    elif os.environ.get("CIM_PASSWORD"):
        password = os.environ["CIM_PASSWORD"]
    elif args.password is not None:
        password = args.password
    elif args.username and sys.stdin.isatty():
        try:
            password = getpass.getpass("Password for {}: ".format(args.username))
        except (EOFError, KeyboardInterrupt):
            print("\nAborted.")
            sys.exit(2)

    if args.organize_music is not None:
        UPLOAD_HINTS["_organize_music"] = args.organize_music
    server_url, tunnel, err = open_route(args.url, link_mode, args.gateway, args.dht,
                                         not args.no_verify_tls, args.link_config)
    if err:
        print(err)
        sys.exit(2)
    if tunnel is None and args.username and plain_http_warning(server_url):
        print("[!] " + plain_http_warning(server_url))
    try:
        code = bulk_upload(
            source_dir      = args.source_dir,
            server_url      = server_url,
            workers         = args.workers,
            max_attempts    = args.retries,
            initial_backoff = args.backoff,
            verbose_dupes   = args.verbose_duplicates,
            aggressive      = args.aggressive,
            username        = args.username,
            password        = password,
            verify_tls      = not args.no_verify_tls,
            dest            = args.dest,
            mode            = args.mode,
            chunked         = args.chunked,
            validate        = args.validate,
            delete_source   = args.delete_source,
            dry_run         = args.dry_run,
            takeout         = args.takeout,
            takeout_edited  = args.takeout_edited,
            report          = args.report,
        )
    finally:
        if tunnel is not None:
            tunnel.close()
    sys.exit(code)


if __name__ == "__main__":
    main()