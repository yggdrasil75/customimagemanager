"""! @file
@brief Sessions & devices: see where an account is signed in and log devices out.
======================================================================
The auth core keeps one row per signed-in browser in `auth_sessions` (token,
user, created / expiry, the user agent and address seen at login). This
module lists those rows for the current account as "devices" - a short
label parsed from the user agent ("Chrome on Windows", "Safari on iPhone"),
the address, when it signed in and when it was last seen - and lets the user
log one device out, log out everywhere else, or give a device a name. An
admin can inspect any account's sessions and end them all.

Last-seen data lives in a module-owned side table, `session_activity`,
refreshed at most once a minute per session from a before_request hook that
reads `g.session` (set by the auth core). Rows whose session is gone are
pruned at startup and whenever a list is produced. Tokens never leave the
server: a session is addressed by a short hash of its token, matched against
the caller's own sessions only.

Plugged into core through host.add_table, host.app.before_request,
host.register_feature, host.route, host.add_settings_tab and host.add_panel.
"""
import hashlib
import re
import threading
import time

from flask import g, jsonify, request

from modules import ui_kit as ui

MANIFEST = {
    "id":          "sessions",
    "name":        "Sessions & devices",
    "version":     "1.0.0",
    "description": "List the browsers and apps signed in to an account, log one out, "
                   "or log out everywhere else.",
    "core":        False,
    "requires":    ["auth"],
    "pip":         [],
    "assets":      ["sessions.js"],
}

FEATURE = "sessions"
## @brief Seconds between two last-seen writes for the same session.
ACTIVITY_INTERVAL = 60
## @brief Length of the public session id (hex chars of the token's SHA-256).
ID_LEN = 12

## @brief (regex, label) pairs for the client; first match wins.
_CLIENTS = (
    (re.compile(r"cim[-_/ ]?android|customimagemanager.*android", re.I), "CIM Android"),
    (re.compile(r"\bcurl/", re.I), "curl"),
    (re.compile(r"\bwget/", re.I), "wget"),
    (re.compile(r"python-requests|python-urllib|aiohttp|httpx", re.I), "Python client"),
    (re.compile(r"\bEdg(e|A|iOS)?/", re.I), "Edge"),
    (re.compile(r"\bOPR/|\bOpera\b", re.I), "Opera"),
    (re.compile(r"\bVivaldi/", re.I), "Vivaldi"),
    (re.compile(r"\bBrave/", re.I), "Brave"),
    (re.compile(r"\bSamsungBrowser/", re.I), "Samsung Internet"),
    (re.compile(r"\bFirefox/|\bFxiOS/", re.I), "Firefox"),
    (re.compile(r"\bChrome/|\bCriOS/|\bChromium/", re.I), "Chrome"),
    (re.compile(r"\bSafari/", re.I), "Safari"),
)

## @brief (regex, label) pairs for the operating system; first match wins.
_SYSTEMS = (
    (re.compile(r"\biPhone\b", re.I), "iPhone"),
    (re.compile(r"\biPad\b", re.I), "iPad"),
    (re.compile(r"\bAndroid\b", re.I), "Android"),
    (re.compile(r"\bWindows\b", re.I), "Windows"),
    (re.compile(r"\bCrOS\b", re.I), "ChromeOS"),
    (re.compile(r"\bMac OS X\b|\bMacintosh\b", re.I), "macOS"),
    (re.compile(r"\bLinux\b|\bX11\b", re.I), "Linux"),
)


def device_label(user_agent):
    """! @brief A short device label for a user-agent string.
    @return "Chrome on Windows", "Safari on iPhone", "CIM Android", "curl", ...;
            "Unknown device" for an empty or unrecognised string.
    """
    ua = (user_agent or "").strip()
    if not ua:
        return "Unknown device"
    client = next((lbl for rx, lbl in _CLIENTS if rx.search(ua)), None)
    system = next((lbl for rx, lbl in _SYSTEMS if rx.search(ua)), None)
    # a dedicated app or a command-line tool names itself fully
    if client in ("CIM Android", "curl", "wget", "Python client"):
        return client
    if client and system:
        return f"{client} on {system}"
    if client:
        return client
    if system:
        return f"Browser on {system}"
    return ua.split("/")[0][:40] or "Unknown device"


def session_id(token):
    """! @brief The public id of a session: a short hash of its token."""
    return hashlib.sha256(str(token).encode()).hexdigest()[:ID_LEN]


def register(host):
    """! @brief Wire the module into the app: side table, activity hook, routes, tab."""
    db, authmgr, audit = host.db, host.core.authmgr, host.core.audit

    def tr(key, **params):
        """! @brief This module's text `key` ("sessions.<key>" in locales/) in the request's language."""
        return host.core.t("sessions." + key, None, **params)
    lock = threading.Lock()
    # token -> epoch of the last activity write (process memory; the table is the record)
    last_write = {}

    def prune(conn):
        """! @brief Drop activity rows whose session no longer exists."""
        conn.execute("DELETE FROM session_activity WHERE token NOT IN (SELECT token FROM auth_sessions)")
        conn.commit()

    host.add_table("""
        CREATE TABLE IF NOT EXISTS session_activity (
            token       TEXT PRIMARY KEY,
            last_seen   REAL,
            ip          TEXT,
            user_agent  TEXT,
            label       TEXT
        );""", kind="state", check=prune)  # per-session device info beside auth_sessions
    host.register_feature(FEATURE, "Sessions & devices", section="account",
                          section_label="Account", default="write",
                          role_defaults={"viewer": "write"})

    # -- activity ---------------------------------------------------------
    def touch():
        """! @brief before_request: record last-seen for the cookie session, once a minute."""
        sess = g.get("session")
        if not sess:
            return None
        token, now = sess["token"], time.time()
        with lock:
            if now - last_write.get(token, 0) < ACTIVITY_INTERVAL:
                return None
            last_write[token] = now
            if len(last_write) > 4096:   # forget tokens we have not seen in a while
                for k in [k for k, t in last_write.items() if now - t > 3600]:
                    last_write.pop(k, None)
        row = (token, now, request.remote_addr, request.headers.get("User-Agent", "")[:255])

        def write():
            try:
                db().execute(
                    "INSERT INTO session_activity(token,last_seen,ip,user_agent) VALUES(?,?,?,?) "
                    "ON CONFLICT(token) DO UPDATE SET last_seen=excluded.last_seen, "
                    "ip=excluded.ip, user_agent=excluded.user_agent", row)
                db().commit()
            except Exception as e:   # a missing table on first run must never break a request
                host.logger.debug(f"sessions: activity write skipped: {e}")
            finally:
                host.core.db_close()
        # on a thread of its own: the first request after a sign-in must not wait for a
        # busy database (normally this is done well within the wait)
        t = threading.Thread(target=write, name="session-activity", daemon=True)
        t.start()
        t.join(0.2)
        return None

    host.app.before_request(touch)

    # -- helpers ----------------------------------------------------------
    def current_token():
        """! @brief The token of the cookie session serving this request, or None."""
        sess = g.get("session")
        return sess["token"] if sess else None

    def rows_for(user_id):
        """! @brief The live auth_sessions rows of a user joined with their activity."""
        conn = db()
        prune(conn)
        return conn.execute(
            "SELECT s.token, s.user_id, s.created_at, s.expires_at, s.user_agent, s.ip, "
            "a.last_seen, a.ip AS seen_ip, a.user_agent AS seen_ua, a.label "
            "FROM auth_sessions s LEFT JOIN session_activity a ON a.token=s.token "
            "WHERE s.user_id=? AND s.expires_at>? ORDER BY s.created_at", (user_id, time.time())).fetchall()

    def public(r, cur):
        """! @brief The JSON view of a session row; never includes the token.
        The device is the client that logged in; the address follows the latest request."""
        ua = r["user_agent"] or r["seen_ua"] or ""
        return {"id": session_id(r["token"]), "device": device_label(ua), "user_agent": ua,
                "ip": r["seen_ip"] or r["ip"], "created_at": r["created_at"],
                "last_seen": r["last_seen"], "expires_at": r["expires_at"],
                "current": r["token"] == cur, "label": r["label"] or "",
                "user_id": r["user_id"]}

    def find(user_id, sid):
        """! @brief The row of `user_id` whose public id is `sid`, else None."""
        sid = str(sid or "")
        return next((r for r in rows_for(user_id) if session_id(r["token"]) == sid), None)

    def signed_in():
        """! @brief True for a real account (not the auth-off anonymous admin, not an API key)."""
        return bool(g.get("user") and g.user.get("id") and not g.get("api_key"))

    def empty(note):
        return jsonify({"success": True, "sessions": [], "note": note})

    # -- routes -----------------------------------------------------------
    @host.route("/api/sessions", feature=FEATURE)
    def _list():
        """! @brief The caller's sessions; empty with a note when auth is off or no cookie session."""
        if not authmgr.enabled() or not signed_in():
            return empty(tr("msg.auth_off_long"))
        cur = current_token()
        out = [public(r, cur) for r in rows_for(g.user["id"])]
        resp = {"success": True, "sessions": out, "is_admin": host.is_admin()}
        if cur is None:
            resp["note"] = tr("msg.api_key_request")
        if any(t.get("id") == "api_keys" for t in host.settings_tabs):
            resp["api_keys_note"] = tr("msg.api_keys_note")
        return jsonify(resp)

    @host.route("/api/sessions/revoke", methods=["POST"], feature=FEATURE, level="write")
    def _revoke():
        """! @brief Log one of the caller's devices out; the current one only with current=true."""
        if not authmgr.enabled() or not signed_in():
            return empty(tr("msg.auth_off"))
        d = request.get_json(silent=True) or {}
        r = find(g.user["id"], d.get("id"))
        if r is None:
            return jsonify({"success": False, "error": tr("msg.no_session")}), 404
        if r["token"] == current_token() and not d.get("current"):
            return jsonify({"success": False, "error": tr("msg.this_device")}), 400
        authmgr.revoke(r["token"])
        prune(db())
        audit("session_revoke", f"id={session_id(r['token'])} device={device_label(r['user_agent'])!r}")
        here = r["token"] == current_token()
        # reload: this front end's own session ended (declared UI: modules/ui_kit.py)
        return jsonify({"success": True, "current": here, "reload": here,
                        "message": tr("ui.logged_out")})

    @host.route("/api/sessions/revoke_others", methods=["POST"], feature=FEATURE, level="write")
    def _revoke_others():
        """! @brief Log out every device of the caller except this one."""
        if not authmgr.enabled() or not signed_in():
            return empty(tr("msg.auth_off"))
        cur = current_token()
        authmgr.drop_pending(g.user["id"], keep=cur)      # signed in, not in the table yet
        n = 0
        for r in rows_for(g.user["id"]):
            if r["token"] != cur:
                authmgr.revoke(r["token"])
                n += 1
        prune(db())
        audit("session_revoke_others", f"count={n}")
        return jsonify({"success": True, "revoked": n,
                        "message": tr("ui.logged_out_n." + ("one" if n == 1 else "other"), n=n)})

    @host.route("/api/sessions/label", methods=["POST"], feature=FEATURE, level="write")
    def _label():
        """! @brief Name one of the caller's devices."""
        if not authmgr.enabled() or not signed_in():
            return empty(tr("msg.auth_off"))
        d = request.get_json(silent=True) or {}
        r = find(g.user["id"], d.get("id"))
        if r is None:
            return jsonify({"success": False, "error": tr("msg.no_session")}), 404
        label = str(d.get("label") or "").strip()[:60]
        conn = db()
        conn.execute(
            "INSERT INTO session_activity(token,last_seen,ip,user_agent,label) VALUES(?,?,?,?,?) "
            "ON CONFLICT(token) DO UPDATE SET label=excluded.label",
            (r["token"], r["last_seen"], r["ip"], r["user_agent"], label))
        conn.commit()
        return jsonify({"success": True, "id": session_id(r["token"]), "label": label})

    @host.route("/api/sessions/all", feature=FEATURE)
    def _all():
        """! @brief Admin: the sessions of one account (?user_id=), or of every account."""
        if not authmgr.enabled() or not signed_in():
            return empty(tr("msg.auth_off"))
        if not host.is_admin():
            return jsonify({"success": False, "error": tr("msg.admin_required")}), 403
        uid = request.args.get("user_id", type=int)
        conn = db()
        prune(conn)
        users = {u["id"]: u["username"] for u in conn.execute("SELECT id, username FROM auth_users")}
        ids = [uid] if uid is not None else sorted(users)
        cur = current_token()
        out = []
        for i in ids:
            for r in rows_for(i):
                p = public(r, cur)
                p["username"] = users.get(i, "")
                out.append(p)
        return jsonify({"success": True, "sessions": out,
                        "users": [{"id": i, "username": n} for i, n in sorted(users.items(), key=lambda x: x[1].lower())]})

    @host.route("/api/sessions/revoke_user", methods=["POST"], feature=FEATURE, level="write")
    def _revoke_user():
        """! @brief Admin: log an account out of every device."""
        if not authmgr.enabled() or not signed_in():
            return empty(tr("msg.auth_off"))
        if not host.is_admin():
            return jsonify({"success": False, "error": tr("msg.admin_required")}), 403
        d = request.get_json(silent=True) or {}
        try:
            uid = int(d.get("user_id"))
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": tr("msg.user_id_required")}), 400
        n = len(rows_for(uid))
        authmgr.revoke_user_sessions(uid)
        prune(db())
        audit("session_revoke_user", f"user_id={uid} count={n}")
        name = (db().execute("SELECT username FROM auth_users WHERE id=?", (uid,)).fetchone() or [""])[0]
        return jsonify({"success": True, "revoked": n,
                        "message": tr("ui.logged_user_out." + ("one" if n == 1 else "other"), n=n, name=name)})

    _declare_ui(host, tr, _list, _all)


def _declare_ui(host, tr, list_route, all_route):
    """! @brief Settings > Sessions & devices as a declared panel (no script ships): this
    account's devices with Rename / Log out, Log out everywhere else, and for an admin
    every account's devices and Log out this user."""
    T = lambda key, **p: tr("ui." + key, **p)

    def Tn(key, n, **p):
        """! @brief A translated count string (one / other)."""
        return T("{}.{}".format(key, "one" if n == 1 else "other"), n=n, **p)

    def when(ts):
        """! @brief A date and time for a timestamp, or "-"."""
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"

    def ago(ts):
        """! @brief A short "time ago" text for a timestamp."""
        s = max(0, time.time() - (ts or 0)) if ts else None
        if s is None:
            return "-"
        if s < 60:
            return T("just_now")
        if s < 3600:
            return T("min_ago", n=int(s // 60))
        if s < 86400:
            return T("h_ago", n=int(s // 3600))
        return T("d_ago", n=int(s // 86400))

    def item(x, mine):
        """! @brief A session as a list item."""
        name = x["label"] + " (" + x["device"] + ")" if x["label"] else x["device"]
        acts = []
        if mine:
            acts = [ui.row_action(host.core.t("common.rename", "Rename"), url="/api/sessions/label", title=T("rename_title"),
                                  body={"id": x["id"]},
                                  ask={"label": T("rename_prompt"), "field": "label", "default": x["label"]}),
                    ui.row_action(T("logout_here") if x["current"] else T("logout"),
                                  url="/api/sessions/revoke",
                                  body={"id": x["id"], "current": bool(x["current"])}, variant="danger",
                                  confirm=T("confirm_this") if x["current"] else None)]
        who = (x.get("username") + " | ") if x.get("username") else ""
        return {"title": name, "badge": T("this_device") if x["current"] else "", "badge_tone": "ok",
                "lines": [who + (x["ip"] or "-") + " | " + T("row_times", signed_in=when(x["created_at"]),
                                                             last_seen=ago(x["last_seen"]),
                                                             expires=when(x["expires_at"]))],
                "actions": acts}

    def view():
        """! @brief The sessions panel view."""
        d = list_route().get_json() or {}
        if not d.get("success"):
            return {"lines": [d.get("error") or T("load_failed")]}
        rows = d.get("sessions") or []
        out = {"items": [item(x, True) for x in rows], "empty": d.get("note") or T("none"),
               "lines": [Tn("devices", len(rows))] + ([d["api_keys_note"]] if d.get("api_keys_note") else []),
               "forms": {"admin": {"hidden": not d.get("is_admin")}}}
        others = sum(1 for x in rows if not x["current"])
        if others:
            out["actions"] = [ui.row_action(T("revoke_others"), url="/api/sessions/revoke_others", variant="danger",
                                            confirm=T("confirm_others"), title=T("revoke_others_title"))]
        if d.get("note") and rows:
            out["note"] = d["note"]
        return out

    def admin_view():
        """! @brief Every account's sessions, narrowed to the account picked above it."""
        if not host.is_admin():
            return {}
        d = all_route().get_json() or {}
        if not d.get("success"):
            return {}
        uid = str(request.args.get("user_id") or "")
        rows = [x for x in d.get("sessions") or [] if not uid or str(x.get("user_id")) == uid]
        return {"items": [item(x, False) for x in rows], "empty": T("none"),
                "options": {"users": [["", T("every_account")]] +
                            [[str(u["id"]), u["username"]] for u in d.get("users") or []]},
                # Log out everywhere is for one picked account
                "disabled": [] if uid else ["revoke_user"]}

    host.add_panel("sessions", "Sessions & devices", place="settings", feature="sessions", group="you", blocks=[
        ui.text(T("intro"), id="intro"),
        ui.status(view, id="mine"),
        # admin: an account picker narrowing the list below it, with its Log out everywhere
        ui.form("admin", [ui.field("user_id", T("all_accounts"), "select", options_from="users", context=True)],
                actions=[ui.action("revoke_user", T("revoke_user"), url="/api/sessions/revoke_user", variant="danger",
                                   title=T("revoke_user_title"), confirm=T("revoke_user_title") + "?")]),
        ui.status(admin_view, id="all"),
    ])