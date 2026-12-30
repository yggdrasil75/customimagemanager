"""! @file
@brief The desktop app's connection to the server.

Built on upload.Session (cookie jar, CSRF header, one re-login on a 401), so the
desktop app and the command-line uploader authenticate the same way. Adds what a
GUI needs on top: a second factor at login, an API key instead of a password,
plain JSON GET / POST helpers and raw bytes for thumbnails and files.
"""

import http.cookiejar
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import upload

TransportError = upload.TransportError
AuthError = upload.AuthError


class SecondFactorRequired(AuthError):
    """! @brief The password was right; the server wants a TOTP / recovery code too."""


def path_url(prefix, rel, **query):
    """! @brief `prefix` + the quoted library path + an optional query string.
    @param prefix  e.g. "/api/thumb/".
    @param rel     a library-relative path ("trips/img 1.jpg").
    """
    url = prefix + urllib.parse.quote(rel, safe="/")
    q = {k: v for k, v in query.items() if v not in (None, "")}
    return url + ("?" + urllib.parse.urlencode(q) if q else "")


class Use:
    """! @brief Whether somebody uses the window: input within the last minute. The server lets
    its background jobs go on for a window that is only open."""
    last = 0.0

    @classmethod
    def touch(cls):
        """! @brief The mouse or a key was used."""
        cls.last = time.monotonic()

    @classmethod
    def headers(cls):
        """! @brief The header every request carries."""
        return {"X-CIM-Use": "active" if time.monotonic() - cls.last < 60 else "idle"}


class Client(upload.Session):
    """! @brief An authenticated session for the desktop app.

    Sign in with a username and password (plus `totp` when the account has a
    second factor), or pass `api_key` (a `cim_...` key from Settings > API keys):
    a key is sent as a Bearer header on every request and needs no login or CSRF.
    """

    def __init__(self, base_url, username="", password="", api_key="", totp="", verify=True):
        super().__init__(base_url, username, password, verify=verify)
        self.api_key = api_key.strip()
        self.totp = totp

    # -- transport ---------------------------------------------------------------
    def raw(self, method, path, body=None, headers=None, timeout=60):
        """! @brief One request; adds the Bearer header when signed in with a key."""
        h = {**Use.headers(), **(headers or {})}
        if self.api_key:
            h["Authorization"] = "Bearer " + self.api_key
        return super().raw(method, path, body, h, timeout)

    def request(self, method, path, body=None, headers=None, timeout=60):
        """! @brief A request with the CSRF header, signing in again once on a 401.
        A 403 is a permission answer here (a GUI hits gated routes), never a re-login.
        @return (status, decoded JSON dict).
        """
        for attempt in (1, 2):
            gen = self._generation
            h = dict(headers or {})
            if method not in ("GET", "HEAD"):
                h.update(self.headers())
            data = body() if callable(body) else body    # a stream is re-made per send
            status, raw = self.raw(method, path, data, h, timeout)
            if status == 401 and self.auth_enabled and attempt == 1 and self.relogin(gen):
                continue
            break
        return status, upload._json(raw)

    __call__ = request

    def _login_locked(self):
        """! @brief Log in with username, password and (when set) the second factor."""
        if self.api_key:
            self._generation += 1
            return
        if not self.username:
            raise AuthError("enter a username")
        if not self.password:              # also a resumed session that ended: nothing to renew it with
            raise AuthError("enter your password")
        data = {"username": self.username, "password": self.password}
        if self.totp:
            data["totp"] = self.totp
        try:
            status, raw = self.raw("POST", "/api/auth/login", json.dumps(data).encode("utf-8"),
                                   {"Content-Type": "application/json"}, timeout=60)
        except TransportError as e:
            raise AuthError("login request failed: {}".format(e))
        body = upload._json(raw)
        if status == 403 and body.get("second_factor"):
            raise SecondFactorRequired(body.get("error") or "enter your authenticator code")
        if status != 200:
            raise AuthError(body.get("error") or "login failed (HTTP {})".format(status))
        self.csrf = body.get("csrf", "")
        self.user = body.get("user")
        self._generation += 1

    def connect(self):
        """! @brief Probe the server and sign in as needed.
        @return the signed-in user dict (None while auth is off on the server).
        @throws AuthError / SecondFactorRequired.
        """
        cfg = self.probe()
        if self.api_key:
            status, me = self.request("GET", "/api/auth/me")
            if status != 200:
                raise AuthError("the API key was not accepted")
            self.user = me.get("user")
            return self.user
        if cfg.get("enabled"):
            self.login()
        return self.user

    def token(self):
        """! @brief The session cookie's value ("" without one: auth off, an API key)."""
        return next((c.value for c in self.jar if c.name == upload.COOKIE_NAME), "")

    def resume(self, token):
        """! @brief Go on with the session `token` of an earlier run instead of signing in.
        @return the signed-in user dict (None while auth is off on the server).
        @throws AuthError when the session has ended."""
        cfg = self.probe()
        if not cfg.get("enabled"):
            return None
        req = urllib.request.Request(self.base_url)
        host = http.cookiejar.eff_request_host(req)[1]      # what the server's own cookie is filed under
        self.jar.set_cookie(http.cookiejar.Cookie(
            0, upload.COOKIE_NAME, token, None, False, host, False, False, "/", True,
            req.type == "https", None, True, None, None, {}))
        status, raw = self.raw("GET", "/api/auth/me")
        if status == 401:
            raise AuthError("the saved sign-in has ended: enter your password")
        me = upload._json(raw)
        if status != 200 or not me.get("user"):
            raise TransportError("could not check the saved sign-in (HTTP {})".format(status))
        self.csrf, self.user = me.get("csrf") or "", me["user"]
        return self.user

    def needs_bootstrap(self):
        """! @brief True when the server has no accounts yet (the first login creates the admin)."""
        try:
            status, raw = self.raw("GET", "/api/auth/config", timeout=15)
        except TransportError:
            return False
        return status == 200 and bool(upload._json(raw).get("needs_bootstrap"))

    # -- helpers -----------------------------------------------------------------
    def get(self, path, **query):
        """! @brief GET a JSON route.
        @return the decoded dict ({} when the body is not JSON).
        @throws AuthError on 401 / 403 after one re-login attempt.
        """
        if query:
            q = {k: v for k, v in query.items() if v is not None}
            path += ("&" if "?" in path else "?") + urllib.parse.urlencode(q)
        status, body = self.request("GET", path)
        self._check(status, body, path)
        return body

    def post(self, path, payload=None):
        """! @brief POST a JSON body to a route; the reply as a dict (errors included)."""
        status, body = self.request("POST", path, json.dumps(payload or {}).encode("utf-8"),
                                    {"Content-Type": "application/json"})
        self._check(status, body, path)
        if status >= 400 and "success" not in body:
            body["success"] = False
            body.setdefault("error", "HTTP {}".format(status))
        return body

    def post_any(self, path, payload=None, timeout=600):
        """! @brief POST JSON to a route that may answer with a file instead of JSON
        (a declared button's route may send_file()).
        @return (reply dict, None) for JSON, else ({"success": True}, (filename, bytes)).
        """
        h = {"Content-Type": "application/json", **Use.headers()}
        h.update(self.headers())
        if self.api_key:
            h["Authorization"] = "Bearer " + self.api_key
        req = urllib.request.Request(self.base_url + path, data=json.dumps(payload or {}).encode("utf-8"),
                                     headers=h, method="POST")
        try:
            resp = self.opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            resp = e
        except (urllib.error.URLError, OSError) as e:
            raise TransportError(str(getattr(e, "reason", None) or e))
        try:
            ctype = resp.headers.get("Content-Type", "")
            disp = resp.headers.get("Content-Disposition", "")
            data = resp.read()
            status = resp.getcode() if hasattr(resp, "getcode") else resp.code
        finally:
            resp.close()
        if status == 401:
            raise AuthError("signed out ({})".format(path))
        if status < 400 and "json" not in ctype:
            m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", disp)
            name = urllib.parse.unquote(m.group(1)) if m else "download"
            return {"success": True}, (os.path.basename(name) or "download", data)
        body = upload._json(data)
        if status >= 400:
            body.setdefault("success", False)
            body.setdefault("error", "HTTP {}".format(status))
        return body, None

    def send_file(self, path, file, fields=None, timeout=600):
        """! @brief POST a file of this computer as multipart `file`, `fields` beside it.
        @return the reply as a dict (errors included)."""
        first = upload.StreamingMultipart(fields or {}, "file", file, os.path.basename(file))
        make = lambda: upload.StreamingMultipart(fields or {}, "file", file, os.path.basename(file), boundary=first.boundary)
        status, body = self.request("POST", path, make, {"Content-Type": first.content_type,
                                                         "Content-Length": str(first.len)}, timeout=timeout)
        self._check(status, body, path)
        if status >= 400:
            body.setdefault("success", False)
            body.setdefault("error", "HTTP {}".format(status))
        return body

    def get_bytes(self, path, timeout=120):
        """! @brief GET raw bytes (a thumbnail, a file).
        @return (status, bytes).
        """
        status, data = self.raw("GET", path, timeout=timeout)
        if status == 401 and self.auth_enabled and self.relogin(self._generation):
            status, data = self.raw("GET", path, timeout=timeout)
        return status, data

    def await_job(self, reply, on_progress=None, poll=1.0):
        """! @brief Follow a bulk reply's background job to its end (globals.js awaitBulk).
        @return the reply as is when it started no job, else the finished job's summary.
        """
        if not isinstance(reply, dict) or not reply.get("background") or not reply.get("job"):
            return reply
        job = reply["job"]
        while job.get("running"):
            if on_progress:
                on_progress(job)
            time.sleep(poll)
            r = self.get(path_url("/api/job/", str(job.get("id", ""))))
            if not r.get("success"):
                return {"success": False, "error": "job lost"}
            job = r["job"]
        return {"success": True, "background": True, "done": job.get("done"), "total": job.get("total"),
                "errors": job.get("errors") or [], "counts": job.get("counts") or {},
                "label": job.get("label")}

    @staticmethod
    def _check(status, body, path):
        """! @brief Raise AuthError on a 401 (the session ended and could not be renewed)."""
        if status == 401:
            raise AuthError(body.get("error") or "signed out ({})".format(path))