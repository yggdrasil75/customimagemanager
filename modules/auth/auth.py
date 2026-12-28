"""! @file
@brief Authentication: local (SQLite, pbkdf2) accounts, server-side cookie
sessions, CSRF and per-feature permission gates.
Configured under "auth" in app_config.json (enabled, mode, session_days).

The first account: while there is none, the first sign-in becomes the administrator,
which on a server open to the network is whoever finds it first. The installer
(install.sh / install.bat --admin NAME) closes that window by leaving
"auth": {"bootstrap": {"username", "password_hash"}} in the settings, and docker by
CIM_ADMIN_USER / CIM_ADMIN_PASSWORD (or CIM_ADMIN_PASSWORD_HASH) in the environment:
the account is created at the first start that finds no account (bootstrap_admin).

Other account sources are modules, on equal terms; the core names none of them:
  * a password backend (host.register_password_backend) checks a username and
    password against something else (a directory); `mode` picks which run:
    "local", a backend's name for that backend only, or "both" for every backend
    and then the local accounts. A mode naming a backend that is not loaded
    falls back to local accounts, so turning a module off never locks the
    local admin out.
  * a login provider (host.register_login_provider) puts a button on the login
    page that starts its own flow (OIDC / OAuth2) and ends in start_session().
Both create their users with upsert_external_user() and map their directory
groups onto local groups with sync_external_groups().
"""

import json
import os
import re
import time
import secrets
import functools
import logging
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime

from flask import request, jsonify, redirect, g, render_template
from werkzeug.security import generate_password_hash, check_password_hash

from modules.threading import thread_manager
import features
import capabilities
from cimlogger import audit

log = logging.getLogger("auth")
if not log.handlers:
    log.addHandler(logging.StreamHandler())
log.setLevel(logging.INFO)

COOKIE_NAME = "cim_session"
# How long a sign-in waits for the database to take its session before going on without
# (the write lock may be held for minutes by indexing or a bulk job): Auth._new_session.
_WRITE_WAIT = 0.5
# Usernames reach password backends' queries (directory DN templates and filters): this
# allowlist is the injection defence; external_username() applies it to names from elsewhere.
_USERNAME_RE = re.compile(r"^[\w.@+-]{1,128}$")
# (ip, username) -> [failures, first failure time]
_LOGIN_FAILS = {}
_LOGIN_MAX, _LOGIN_WINDOW = 10, 900
# ip -> [failures, first failure time, {usernames tried}]: a client guessing many
# usernames (or failing a lot overall) is blocked as a client, never an account
# for everyone. A success does not clear it, so one known password can't reset
# an attack on other names.
_CLIENT_FAILS = {}
_CLIENT_MAX_FAILS, _CLIENT_MAX_USERS = 30, 5


def _client_blocked(client, now):
    """! @brief True while `client` is over the client-wide limits in the window."""
    c = _CLIENT_FAILS.get(client)
    if c and now - c[1] > _LOGIN_WINDOW:
        _CLIENT_FAILS.pop(client, None)
        return False
    return bool(c) and (c[0] >= _CLIENT_MAX_FAILS or len(c[2]) >= _CLIENT_MAX_USERS)


def _note_failure(client, username, now):
    """! @brief Count a failed sign-in for (client, username) and for the client."""
    f = _LOGIN_FAILS.setdefault((client, username.lower()), [0, now])
    f[0] += 1
    c = _CLIENT_FAILS.setdefault(client, [0, now, set()])
    c[0] += 1
    c[2].add(username.lower())
_UNSET = object()

def require_feature(feature_key, action=None, fields=(), level="read"):
    """! @brief Decorator: 403 unless the current user has `level` on `feature_key`.
    @param level   "read" to view, "write" to change.
    @param action  audit action name; `fields` are body keys to log.
    """
    def deco(fn):
        @functools.wraps(fn)
        def wrap(*a, **k):
            u = g.get("user")
            if not u:
                return jsonify({"success": False, "error": "authentication required"}), 401
            g.cim_write = (level == "write")  # mutating endpoint (access policies read this)
            g.cim_feature = feature_key       # which feature: an ACL maps it to the right it needs
            if capabilities.capability_denials().get(feature_key) is False:
                return jsonify({"success": False, "error": "feature unavailable on this server"}), 503
            if not u.get("is_admin"):
                feats = u.get("features") or {}
                if not features.has_level(feats, feature_key, level):
                    return jsonify({"success": False, "error": "feature not permitted"}), 403
            resp = fn(*a, **k)
            if action:
                try:
                    body = request.get_json(silent=True) or {}
                    parts = []
                    for f in fields:
                        if f in body:
                            v = body[f]
                            if isinstance(v, (list, dict)) and len(str(v)) > 300:
                                v = str(v)[:300] + "..."
                            parts.append(f"{f}={v!r}")
                    audit(action, " ".join(parts))
                except Exception:
                    pass
            return resp
        wrap._cim_gate = (feature_key, level)
        return wrap
    return deco

_PUBLIC_PATHS = {
    "/api/auth/login",
    "/api/auth/config",  # says which modes are on, no secrets
    "/login",
    "/favicon.ico",
    "/tailwind",  # the login page loads it
}
_PUBLIC_PREFIXES = ["/static/"]


def add_public_prefix(prefix):
    """! @brief Let a URL prefix through the login gate (host.add_public_prefix).
    The module authenticates those requests itself; prefixes must be absolute.
    """
    prefix = str(prefix or "")
    # /api/<module>/.../ for machine calls, or one short top-level segment such as
    # /s/ for a page a visitor opens from a link; never a core path.
    ok_api = prefix.startswith("/api/") and prefix.endswith("/")
    ok_page = bool(re.fullmatch(r"/[a-z][a-z0-9_-]{0,15}/", prefix)) and \
        prefix not in ("/api/", "/static/", "/modules/", "/web/", "/login/")
    if not (ok_api or ok_page):
        raise ValueError("public prefix must look like '/api/<module>/.../' or '/<segment>/'")
    if prefix not in _PUBLIC_PREFIXES:
        _PUBLIC_PREFIXES.append(prefix)

def is_public(path):
    """! @brief True when `path` passes the login gate without a session (the login
    page and its API, /static/, and prefixes modules opened with add_public_prefix)."""
    return path in _PUBLIC_PATHS or any(path.startswith(p) for p in _PUBLIC_PREFIXES)


# Per-account fields modules add (host.add_account_field):
# key -> {label, options, scopes, help, kind, module_id}. Stored in the `extra` JSON of
# auth_users / auth_groups; a user's value beats the group's.
_ACCOUNT_FIELDS = {}
## @brief fn(key, default) -> text in the request's language (set by the app, as features').
_TRANSLATE = None


def set_translator(fn):
    """! @brief How account field texts are translated: fn(catalog key, default)."""
    global _TRANSLATE
    _TRANSLATE = fn


def _tr(key, default):
    """! @brief `key` through the translator, else `default`."""
    if _TRANSLATE is None:
        return default
    try:
        return _TRANSLATE(key, default)
    except Exception:
        return default


# Read-only columns modules add to Settings > Users (host.add_user_column):
# key -> {label, fn(users) -> {username: text | {text, tone, title}}, module_id}.
_USER_COLUMNS = {}


def register_user_column(key, label, fn, module_id=None):
    """! @brief A read-only column in the users table: quotas' storage used.
    @param fn  fn(users) -> {username: text, or {text, tone ("danger" ...), title}}."""
    _USER_COLUMNS[str(key)] = {"key": str(key), "label": label or key, "fn": fn, "module_id": module_id}


def user_columns(users):
    """! @brief [{key, label}] of the columns, after filling each user's `columns`."""
    out = []
    for c in _USER_COLUMNS.values():
        try:
            vals = c["fn"](users) or {}
        except Exception:
            continue
        ns = (f"{c['module_id']}." if c["module_id"] else "") + f"user_columns.{c['key']}"
        out.append({"key": c["key"], "label": _tr(ns, c["label"])})
        for u in users:
            v = vals.get(u.get("username"))
            if v is not None:
                u.setdefault("columns", {})[c["key"]] = v if isinstance(v, dict) else {"text": str(v)}
    return out


def register_account_field(key, label, *, options=None, scopes=("user", "group"), help=None,
                           kind="select", module_id=None):
    """! @brief Add a field to the user / group editor.
    @param kind       "select" (a choice from `options`) or "text" (free text, e.g. a
                      directory group name a sign-in module maps onto the group).
    @param module_id  whose catalog has its texts: <module>.account_fields.<key>.label,
                      .help and .options.<value>; `label` / `help` are the fallback.
    """
    key = str(key or "").strip()
    if not key or not key.replace("_", "").isalnum():
        raise ValueError("account field key: letters, digits and _ only")
    if kind not in ("select", "text"):
        raise ValueError("account field kind: select or text")
    _ACCOUNT_FIELDS[key] = {"key": key, "label": label or key, "options": options,
                            "scopes": tuple(s for s in scopes if s in ("user", "group")),
                            "help": help or "", "kind": kind, "module_id": module_id}
    return key


def account_fields():
    """! @brief Account fields with their options resolved."""
    out = []
    for f in _ACCOUNT_FIELDS.values():
        opts = f["options"]
        if callable(opts):
            try:
                opts = opts()
            except Exception:
                opts = []
        ns = (f"{f['module_id']}." if f["module_id"] else "") + f"account_fields.{f['key']}."
        opts = [dict(o, label=_tr(f"{ns}options.{o.get('value')}", o.get("label")))
                if isinstance(o, dict) else o for o in (opts or [])]
        out.append({"key": f["key"], "label": _tr(ns + "label", f["label"]), "options": opts,
                    "scopes": list(f["scopes"]),
                    "help": _tr(ns + "help", f["help"]) if f["help"] else "", "kind": f["kind"]})
    return out


def _clean_extra(raw, scope):
    """! @brief Validate an account-editor `extra` dict: registered keys for this scope,
    values from the option list, "" clears.
    """
    if not isinstance(raw, dict):
        return {}
    allowed = {f["key"]: f for f in account_fields() if scope in f["scopes"]}
    out = {}
    for k, v in raw.items():
        f = allowed.get(k)
        if f is None:
            raise ValueError(f"unknown account field {k!r}")
        v = "" if v is None else str(v).strip()[:1024]
        if v and f["kind"] == "select" and f["options"] and v not in {str(o.get("value")) for o in f["options"]}:
            raise ValueError(f"invalid value for {k!r}")
        out[k] = v
    return out


_DEFAULT_CFG = {
    "enabled": True,
    "mode": "local",  # local | <a password backend's name> | both
    "session_days": 14,
}

class Auth:
    """! @brief Authentication wired into the Flask app."""

    def __init__(self, app, db_factory, get_cfg, save_cfg=None):
        self.app = app
        self._db = db_factory
        self._get_cfg = get_cfg
        self._save_cfg = save_cfg
        self._init_db()
        self.bootstrap_admin()
        # sessions signed in to but not in the table yet (token -> row), and the one thread
        # that writes them
        self._pending = {}
        self._writer = thread_manager.executor(1, "auth-writes")
        # module authenticators (host.register_authenticator), tried before the cookie
        self.authenticators = []
        # fn(event, **kw) for account lifecycle: "user.deleted" (user_id, username) and
        # "user.disabled" (user_id, username); the host forwards them as module events
        self.user_hooks = []
        # fn(user_row, login_data) -> None to allow, or (json_dict, status) to stop the
        # login (a second factor the module asks for; see host.register_login_check)
        self.login_checks = []
        # name -> fn(username, password) -> user row or None (host.register_password_backend)
        self.password_backends = {}
        # fn() -> [{id, label, url}]: buttons on the login page (host.register_login_provider)
        self.login_providers = []

    def cfg(self):
        raw = self._get_cfg() or {}
        merged = dict(_DEFAULT_CFG)
        merged.update(raw)
        return merged

    def enabled(self):
        return bool(self.cfg().get("enabled", True))

    def _init_db(self):
        db = self._db()
        db.executescript("""
        CREATE TABLE IF NOT EXISTS auth_users (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            username      TEXT UNIQUE NOT NULL COLLATE NOCASE,
            source        TEXT NOT NULL DEFAULT 'local',   -- local, or the source a sign-in module gave it
            password_hash TEXT,                            -- null for external users
            display_name  TEXT,
            email         TEXT,
            is_admin      INTEGER NOT NULL DEFAULT 0,
            disabled      INTEGER NOT NULL DEFAULT 0,
            role          TEXT NOT NULL DEFAULT 'custom',   -- admin|uploader|viewer|custom
            perms         TEXT,                             -- JSON overrides {feature:bool}
            group_id      INTEGER,                          -- optional group membership
            created_at    TEXT,
            last_login    TEXT
        );
        CREATE TABLE IF NOT EXISTS auth_groups (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            name          TEXT UNIQUE NOT NULL COLLATE NOCASE,
            role          TEXT NOT NULL DEFAULT 'custom',
            perms         TEXT,                             -- JSON overrides {feature:bool}
            created_at    TEXT
        );
        CREATE TABLE IF NOT EXISTS auth_sessions (
            token       TEXT PRIMARY KEY,
            user_id     INTEGER NOT NULL,
            csrf        TEXT NOT NULL,
            created_at  REAL NOT NULL,
            expires_at  REAL NOT NULL,
            user_agent  TEXT,
            ip          TEXT,
            FOREIGN KEY(user_id) REFERENCES auth_users(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id);
        """)
        have = {row[1] for row in db.execute("PRAGMA table_info(auth_users)")}
        for col, ddl in (("role", "TEXT NOT NULL DEFAULT 'custom'"),
                         ("perms", "TEXT"),
                         ("group_id", "INTEGER"),
                         ("extra", "TEXT")):
            if col not in have:
                db.execute(f"ALTER TABLE auth_users ADD COLUMN {col} {ddl}")
        have_g = {row[1] for row in db.execute("PRAGMA table_info(auth_groups)")}
        if "extra" not in have_g:
            db.execute("ALTER TABLE auth_groups ADD COLUMN extra TEXT")
        # A user belongs to any number of groups. auth_users.group_id stays as the
        # first one, for readers that predate the list; the single value it held
        # becomes the first membership.
        db.executescript("""
        CREATE TABLE IF NOT EXISTS auth_user_groups (
            user_id   INTEGER NOT NULL,
            group_id  INTEGER NOT NULL,
            source    TEXT NOT NULL DEFAULT 'local',   -- local, or a module's source (synced at sign-in)
            PRIMARY KEY (user_id, group_id)
        );
        CREATE INDEX IF NOT EXISTS idx_aug_group ON auth_user_groups(group_id);
        """)
        db.execute("INSERT OR IGNORE INTO auth_user_groups(user_id, group_id) "
                   "SELECT id, group_id FROM auth_users WHERE group_id IS NOT NULL "
                   "AND group_id IN (SELECT id FROM auth_groups)")
        db.commit()

    def _load_perms(self, raw):
        if not raw:
            return {}
        try:
            d = json.loads(raw)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def get_group(self, group_id):
        if not group_id:
            return None
        return self._db().execute(
            "SELECT * FROM auth_groups WHERE id=?", (group_id,)).fetchone()

    def _group_dict(self, r, members=None):
        keys = r.keys()
        d = {"id": r["id"], "name": r["name"], "role": r["role"],
             "perms": self._load_perms(r["perms"]),
             "extra": self._load_perms(r["extra"] if "extra" in keys else None)}
        if members is not None:
            d["member_count"] = members
        return d

    def list_groups(self):
        db = self._db()
        rows = db.execute("SELECT * FROM auth_groups ORDER BY name").fetchall()
        counts = {r["group_id"]: r["n"] for r in db.execute(
            "SELECT group_id, COUNT(*) n FROM auth_user_groups GROUP BY group_id")}
        return [self._group_dict(r, counts.get(r["id"], 0)) for r in rows]

    def user_group_rows(self, user_id):
        """! @brief The groups a user belongs to (rows), in id order."""
        if not user_id:
            return []
        return self._db().execute(
            "SELECT gr.* FROM auth_user_groups m JOIN auth_groups gr ON gr.id=m.group_id "
            "WHERE m.user_id=? ORDER BY gr.id", (user_id,)).fetchall()

    def user_group_ids(self, user_id):
        """! @brief Ids of the groups a user belongs to."""
        return [r["id"] for r in self.user_group_rows(user_id)]

    def group_members(self, group_id):
        """! @brief User ids in a group."""
        return [r["user_id"] for r in self._db().execute(
            "SELECT user_id FROM auth_user_groups WHERE group_id=?", (group_id,))]

    def set_user_groups(self, user_id, group_ids, source="local"):
        """! @brief Replace the `source` memberships of a user with `group_ids` (unknown
        ids are dropped); memberships from the other source stay. Keeps
        auth_users.group_id on the first membership."""
        db = self._db()
        want = []
        for gid in group_ids or ():
            try:
                gid = int(gid)
            except (TypeError, ValueError):
                raise ValueError("group ids must be integers")
            if gid not in want:
                want.append(gid)
        known = {r["id"] for r in db.execute("SELECT id FROM auth_groups")}
        want = [gid for gid in want if gid in known]
        db.execute("DELETE FROM auth_user_groups WHERE user_id=? AND source=?", (user_id, source))
        db.executemany("INSERT OR IGNORE INTO auth_user_groups(user_id, group_id, source) VALUES(?,?,?)",
                       [(user_id, gid, source) for gid in want])
        self._sync_first_group(user_id)
        db.commit()

    def _sync_first_group(self, user_id):
        first = self._db().execute("SELECT MIN(group_id) g FROM auth_user_groups WHERE user_id=?",
                                   (user_id,)).fetchone()
        self._db().execute("UPDATE auth_users SET group_id=? WHERE id=?",
                           (first["g"] if first else None, user_id))

    def effective_perms_for(self, user_row):
        """! @brief A user's effective permission levels: role defaults, group overrides, then the user's own."""
        perms = self._resolve_perms(user_row)
        return capabilities.apply_machine_limits(perms)

    def _resolve_perms(self, user_row):
        if user_row is None:
            # anonymous: everything blocked
            return {k: features.BLOCK for k in features.ALL_KEYS}
        if user_row["is_admin"]:
            return features.effective_permissions("admin", {})

        role = (user_row["role"] if "role" in user_row.keys()
                else None) or "custom"
        # legacy boolean overrides become levels, user and group kept apart
        overrides = features.migrate_perms(self._load_perms(
            user_row["perms"] if "perms" in user_row.keys() else None))

        groups = self.user_group_rows(user_row["id"])
        if groups and (not role or role == "custom"):
            # a custom account takes its groups' role: the most permissive of them
            role = features.best_role([gr["role"] for gr in groups]) or role
        group_overrides = features.merge_group_overrides(
            [features.migrate_perms(self._load_perms(gr["perms"])) for gr in groups])
        return features.effective_permissions(role, overrides, group_overrides)

    def _row_to_user(self, r):
        if r is None:
            return None
        keys = r.keys()
        u = {
            "id": r["id"], "username": r["username"], "source": r["source"],
            "display_name": r["display_name"], "email": r["email"],
            "is_admin": bool(r["is_admin"]), "disabled": bool(r["disabled"]),
            "created_at": r["created_at"], "last_login": r["last_login"],
            "role": (r["role"] if "role" in keys else "custom") or "custom",
            "group_id": r["group_id"] if "group_id" in keys else None,
            "perms": self._load_perms(r["perms"] if "perms" in keys else None),
            "extra": self._load_perms(r["extra"] if "extra" in keys else None),
        }
        u["features"] = self.effective_perms_for(r)
        groups = self.user_group_rows(r["id"])
        u["group_ids"] = [gr["id"] for gr in groups]
        u["groups"] = [{"id": gr["id"], "name": gr["name"]} for gr in groups]
        if groups and not u["group_id"]:
            u["group_id"] = groups[0]["id"]
        # what modules read off g.user: resolved account fields and role
        # (a later group's field beats an earlier one's; the user's own beats both)
        gextra = {}
        for gr in groups:
            gextra.update({k: v for k, v in self._load_perms(
                gr["extra"] if "extra" in gr.keys() else None).items() if v})
        u["account"] = {k: v for k, v in {**gextra, **u["extra"]}.items() if v}
        role = u["role"]
        if groups and (not role or role == "custom"):
            role = features.best_role([gr["role"] for gr in groups]) or role
        u["effective_role"] = "admin" if u["is_admin"] else (role or "custom")
        return u

    def get_user(self, username):
        r = self._db().execute(
            "SELECT * FROM auth_users WHERE username=?", (username,)).fetchone()
        return r

    def list_users(self):
        rows = self._db().execute(
            "SELECT * FROM auth_users ORDER BY username").fetchall()
        return [self._row_to_user(r) for r in rows]

    def user_count(self):
        return self._db().execute(
            "SELECT COUNT(*) c FROM auth_users").fetchone()["c"]

    def bootstrap_admin(self):
        """! @brief Create the first administrator the installer or the environment names
        (see the file brief), when there is no account yet. The installer's entry is
        removed from the settings either way.
        @return the username created, or None.
        """
        raw = self._get_cfg()
        boot = raw.get("bootstrap") if isinstance(raw, dict) else None
        name = pw_hash = password = None
        if isinstance(boot, dict):
            name, pw_hash = boot.get("username"), boot.get("password_hash")
        elif os.environ.get("CIM_ADMIN_USER"):
            name = os.environ.get("CIM_ADMIN_USER")
            pw_hash = os.environ.get("CIM_ADMIN_PASSWORD_HASH") or None
            password = None if pw_hash else os.environ.get("CIM_ADMIN_PASSWORD")
        if not name:
            return None
        made = None
        if self.user_count() == 0:
            try:
                made = self.create_local_user(name, password, is_admin=True, password_hash=pw_hash)["username"]
                log.info("bootstrap: created the administrator %r named by the %s", made,
                         "installer" if boot else "environment")
                audit("bootstrap_admin", f"user={made!r}")
            except Exception as e:
                log.error("bootstrap: could not create the administrator %r: %s", name, e)
        elif boot:
            log.info("bootstrap: accounts exist already; the installer's administrator %r was not created", name)
        if isinstance(boot, dict):
            raw.pop("bootstrap", None)
            if self._save_cfg:
                try:
                    self._save_cfg()
                except Exception as e:
                    log.error("bootstrap: could not save the settings: %s", e)
        return made

    def create_local_user(self, username, password, is_admin=False,
                          display_name=None, email=None, role=None,
                          group_id=None, perms=None, extra=None, group_ids=None,
                          password_hash=None):
        """! @brief A local account. @param password_hash  a werkzeug hash to store instead of
        hashing `password` (the installer hashes the first admin's password itself)."""
        username = (username or "").strip()
        if not _USERNAME_RE.match(username):
            raise ValueError("invalid username")
        if not password and not password_hash:
            raise ValueError("password required")
        if role is None:
            role = "admin" if is_admin else "custom"
        db = self._db()
        db.execute(
            "INSERT INTO auth_users(username,source,password_hash,display_name,"
            "email,is_admin,role,perms,group_id,created_at,extra) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (username, "local", password_hash or generate_password_hash(password),
             display_name or username, email, 1 if is_admin else 0,
             role, json.dumps(perms or {}), group_id,
             datetime.utcnow().isoformat(),
             json.dumps({k: v for k, v in _clean_extra(extra or {}, "user").items() if v})))
        db.commit()
        if group_ids is None and group_id:
            group_ids = [group_id]
        if group_ids:
            self.set_user_groups(self.get_user(username)["id"], group_ids)
        return self._row_to_user(self.get_user(username))

    def group_ids_matching(self, field_key, values):
        """! @brief Ids of the groups whose account field `field_key` (a group extra a
        module registered, such as a directory group name) is one of `values`, compared
        case-insensitively. Groups with the field empty never match."""
        want = {str(v or "").strip().lower() for v in values or () if v}
        if not want:
            return []
        out = []
        for r in self._db().execute("SELECT id, extra FROM auth_groups ORDER BY id"):
            v = str(self._load_perms(r["extra"]).get(field_key) or "").strip().lower()
            if v and v in want:
                out.append(r["id"])
        return out

    def sync_external_groups(self, user_id, source, group_ids):
        """! @brief Make the user's `source` memberships (a sign-in module's) exactly
        `group_ids`; memberships set by hand or by another source stay."""
        self.set_user_groups(user_id, group_ids, source=source)

    @staticmethod
    def external_username(name):
        """! @brief `name` as a username when it is a valid one, else None."""
        name = str(name or "").strip()
        return name if _USERNAME_RE.match(name) else None

    def upsert_external_user(self, username, source, display_name=None, email=None, is_admin=None):
        """! @brief Create or refresh an account another system vouches for, and stamp
        last_login. A new account is `source`; an existing one keeps its source (the
        caller decides whether a name collision is acceptable).
        @param is_admin  True / False sets the flag (a directory admin group); None
                         leaves an existing account's flag alone (new accounts: off).
        @return the user row.
        """
        username = self.external_username(username)
        if username is None:
            raise ValueError("invalid username")
        db = self._db()
        existing = self.get_user(username)
        now = datetime.utcnow().isoformat()
        if existing:
            sets, vals = ["last_login=?"], [now]
            if display_name:
                sets.append("display_name=?"); vals.append(display_name)
            if email:
                sets.append("email=?"); vals.append(email)
            if is_admin is not None:
                sets.append("is_admin=?"); vals.append(1 if is_admin else 0)
            db.execute(f"UPDATE auth_users SET {','.join(sets)} WHERE id=?", (*vals, existing["id"]))
        else:
            db.execute(
                "INSERT INTO auth_users(username,source,display_name,email,"
                "is_admin,created_at,last_login) VALUES(?,?,?,?,?,?,?)",
                (username, source, display_name or username, email,
                 1 if is_admin else 0, now, now))
        db.commit()
        return self.get_user(username)

    def set_password(self, user_id, password):
        self._db().execute(
            "UPDATE auth_users SET password_hash=? WHERE id=? AND source='local'",
            (generate_password_hash(password), user_id))
        self._db().commit()

    def update_user(self, user_id, is_admin=None, disabled=None,
                    display_name=None, email=None, role=None, perms=None,
                    group_id=_UNSET, extra=None, group_ids=_UNSET):
        sets, vals = [], []
        for col, val in (("is_admin", is_admin), ("disabled", disabled)):
            if val is not None:
                sets.append(f"{col}=?"); vals.append(1 if val else 0)
        for col, val in (("display_name", display_name), ("email", email),
                         ("role", role)):
            if val is not None:
                sets.append(f"{col}=?"); vals.append(val)
        if perms is not None:
            sets.append("perms=?"); vals.append(json.dumps(perms))
        if group_ids is _UNSET and group_id is not _UNSET:  # legacy single group; None clears
            group_ids = [group_id] if group_id else []
        if group_ids is not _UNSET:
            self.set_user_groups(user_id, group_ids or [])
        if extra is not None:
            r = self._db().execute("SELECT extra FROM auth_users WHERE id=?", (user_id,)).fetchone()
            cur = self._load_perms(r["extra"] if r is not None else None)
            cur.update(_clean_extra(extra, "user"))
            sets.append("extra=?"); vals.append(json.dumps({k: v for k, v in cur.items() if v}))
        if not sets:
            return
        vals.append(user_id)
        self._db().execute(
            f"UPDATE auth_users SET {','.join(sets)} WHERE id=?", vals)
        self._db().commit()

    def create_group(self, name, role="custom", perms=None, extra=None):
        name = (name or "").strip()
        if not name:
            raise ValueError("group name required")
        db = self._db()
        db.execute(
            "INSERT INTO auth_groups(name,role,perms,created_at,extra) VALUES(?,?,?,?,?)",
            (name, role or "custom", json.dumps(perms or {}),
             datetime.utcnow().isoformat(),
             json.dumps({k: v for k, v in _clean_extra(extra or {}, "group").items() if v})))
        db.commit()
        r = db.execute("SELECT * FROM auth_groups WHERE name=?", (name,)).fetchone()
        return self._group_dict(r, 0)

    def update_group(self, group_id, name=None, role=None, perms=None, extra=None,
                     members=None):
        """! @brief Change a group; `members` (user ids) replaces its hand-set members."""
        sets, vals = [], []
        if members is not None:
            db = self._db()
            ids = []
            for uid in members:
                try:
                    ids.append(int(uid))
                except (TypeError, ValueError):
                    raise ValueError("members must be user ids")
            before = set(self.group_members(group_id))
            db.execute("DELETE FROM auth_user_groups WHERE group_id=? AND source='local'", (group_id,))
            db.executemany("INSERT OR IGNORE INTO auth_user_groups(user_id, group_id, source) "
                           "SELECT id, ?, 'local' FROM auth_users WHERE id=?",
                           [(group_id, uid) for uid in ids])
            for uid in before | set(ids):
                self._sync_first_group(uid)
            db.commit()
        if extra is not None:
            r = self._db().execute("SELECT extra FROM auth_groups WHERE id=?", (group_id,)).fetchone()
            cur = self._load_perms(r["extra"] if r is not None else None)
            cur.update(_clean_extra(extra, "group"))
            sets.append("extra=?"); vals.append(json.dumps({k: v for k, v in cur.items() if v}))
        if name is not None:
            sets.append("name=?"); vals.append(name)
        if role is not None:
            sets.append("role=?"); vals.append(role)
        if perms is not None:
            sets.append("perms=?"); vals.append(json.dumps(perms))
        if not sets:
            return
        vals.append(group_id)
        self._db().execute(
            f"UPDATE auth_groups SET {','.join(sets)} WHERE id=?", vals)
        self._db().commit()

    def delete_group(self, group_id):
        db = self._db()
        members = self.group_members(group_id)
        db.execute("DELETE FROM auth_user_groups WHERE group_id=?", (group_id,))
        db.execute("DELETE FROM auth_groups WHERE id=?", (group_id,))
        for uid in members:
            self._sync_first_group(uid)
        db.execute("UPDATE auth_users SET group_id=NULL WHERE group_id=?", (group_id,))
        db.commit()

    def _user_event(self, event, user_id):
        """! @brief Tell the user hooks about an account change; a failing hook is logged."""
        r = self._db().execute("SELECT username FROM auth_users WHERE id=?", (user_id,)).fetchone()
        for fn in self.user_hooks:
            try:
                fn(event, user_id=user_id, username=r["username"] if r else None)
            except Exception as e:
                log.error("user hook %s failed: %s", event, e)

    def delete_user(self, user_id):
        name = self._db().execute("SELECT username FROM auth_users WHERE id=?", (user_id,)).fetchone()
        db = self._db()
        db.execute("DELETE FROM auth_sessions WHERE user_id=?", (user_id,))
        db.execute("DELETE FROM auth_user_groups WHERE user_id=?", (user_id,))
        db.execute("DELETE FROM auth_users WHERE id=?", (user_id,))
        db.commit()
        for fn in self.user_hooks:
            try:
                fn("user.deleted", user_id=user_id, username=name["username"] if name else None)
            except Exception as e:
                log.error("user hook user.deleted failed: %s", e)

    def authenticate(self, username, password):
        """! @brief Check credentials against the configured mode: "local", one
        password backend by name, or "both" (every backend, then local accounts).
        @return the user row, or None.
        """
        mode = str(self.cfg().get("mode") or "local")
        username = (username or "").strip()
        if not _USERNAME_RE.match(username) or password is None:
            return None
        if mode == "both":
            for name, backend in list(self.password_backends.items()):
                u = self._try_backend(name, backend, username, password)
                if u:
                    return u
        elif mode != "local":
            backend = self.password_backends.get(mode)
            if backend is not None:
                return self._try_backend(mode, backend, username, password)
            # the module is off or failed to load: local accounts still work, so the
            # local admin can sign in and fix it
            log.error("auth mode %r: no such sign-in module is loaded; "
                      "using local accounts only", mode)
        return self._auth_local(username, password)

    def _try_backend(self, name, backend, username, password):
        """! @brief One password backend; an exception counts as a refusal. A
        disabled account is refused whatever the backend says."""
        try:
            u = backend(username, password)
        except Exception as e:
            log.error("password backend %s failed: %s", name, e)
            return None
        if u is None or u["disabled"]:
            return None
        return u

    def local_accounts_on(self):
        """! @brief True when password sign-in reaches the local accounts: mode local
        or both, or a mode whose backend is not loaded (the fallback)."""
        mode = str(self.cfg().get("mode") or "local")
        return mode in ("local", "both") or mode not in self.password_backends

    def password_modes(self):
        """! @brief The values `mode` can take on this server."""
        return ["local", *sorted(self.password_backends), "both"]

    def _auth_local(self, username, password):
        r = self.get_user(username)
        if not r or r["source"] != "local" or r["disabled"]:
            return None
        if not r["password_hash"] or not check_password_hash(
                r["password_hash"], password):
            return None
        self._writer.submit(self._write, [self._login_stamp(r["id"])])
        return r

    @staticmethod
    def _login_stamp(user_id):
        return ("UPDATE auth_users SET last_login=? WHERE id=?", (datetime.utcnow().isoformat(), user_id))

    def _write(self, statements):
        """! @brief (writer thread) Run [(sql, args)] in one transaction, again while the
        database is locked. @return True once committed."""
        db = self._db()
        for attempt in range(10):
            try:
                for sql, args in statements:
                    db.execute(sql, args)
                db.commit()
                return True
            except Exception as e:
                db.rollback()
                if "locked" not in str(e).lower() and "busy" not in str(e).lower():
                    log.error("auth write failed: %s", e)
                    return False
                time.sleep(0.5)
        log.error("auth write failed: the database stayed locked")
        return False

    def _new_session(self, user_id):
        """! @brief A new session, last_login stamped with it; (token, csrf). It is valid at
        once: when the database is busy it is served from memory until it is written."""
        now = time.time()
        row = {"token": secrets.token_urlsafe(32), "user_id": user_id,
               "csrf": secrets.token_urlsafe(24), "created_at": now,
               "expires_at": now + self.cfg().get("session_days", 14) * 86400,
               "user_agent": request.headers.get("User-Agent", "")[:255], "ip": request.remote_addr}
        self._pending[row["token"]] = row
        try:
            self._writer.submit(self._store_session, row).result(_WRITE_WAIT)
        except FutureTimeout:
            log.info("sign-in: the database is busy; the session is saved when it is free")
        return row["token"], row["csrf"]

    def _store_session(self, row):
        """! @brief (writer thread) Write a pending session."""
        if row["token"] not in self._pending:
            return                                  # signed out already
        if not self._write([("INSERT INTO auth_sessions(token,user_id,csrf,created_at,expires_at,"
                             "user_agent,ip) VALUES(:token,:user_id,:csrf,:created_at,:expires_at,"
                             ":user_agent,:ip)", row), self._login_stamp(row["user_id"])]):
            return                                  # stays valid in memory until a restart
        if self._pending.pop(row["token"], None) is None:      # revoked while it was being written
            self._write([("DELETE FROM auth_sessions WHERE token=?", (row["token"],))])

    def drop_pending(self, user_id, keep=None):
        """! @brief Forget a user's sessions not written yet, except token `keep`."""
        for t, row in list(self._pending.items()):
            if row["user_id"] == user_id and t != keep:
                self._pending.pop(t, None)

    def _session(self, token):
        if not token:
            return None
        r = self._pending.get(token) or self._db().execute(
            "SELECT * FROM auth_sessions WHERE token=?", (token,)).fetchone()
        if not r:
            return None
        if r["expires_at"] < time.time():
            self._db().execute("DELETE FROM auth_sessions WHERE token=?", (token,))
            self._db().commit()
            return None
        return r

    def start_session(self, resp, user_row):
        """! @brief Sign `user_row` in on this browser: a new session, its cookie set
        on `resp`, last_login stamped. For login providers (OIDC) that have proved
        who the user is themselves; the password route uses it too.
        @return the CSRF token of the new session.
        """
        token, csrf = self._new_session(user_row["id"])
        self._set_session_cookie(resp, token)
        return csrf

    def _set_session_cookie(self, resp, token):
        secure = (request.is_secure or
                  request.headers.get("X-Forwarded-Proto", "").lower() == "https")
        resp.set_cookie(
            COOKIE_NAME, token, httponly=True, samesite="Lax",
            secure=secure, max_age=self.cfg().get("session_days", 14) * 86400)

    def providers(self):
        """! @brief The login page's provider buttons, [{id, label, url}]."""
        out = []
        for fn in self.login_providers:
            try:
                out.extend(p for p in (fn() or []) if p.get("id") and p.get("url"))
            except Exception as e:
                log.error("login provider failed: %s", e)
        return out

    def revoke(self, token):
        self._pending.pop(token, None)
        self._db().execute("DELETE FROM auth_sessions WHERE token=?", (token,))
        self._db().commit()

    def revoke_user_sessions(self, user_id):
        self.drop_pending(user_id)
        self._db().execute("DELETE FROM auth_sessions WHERE user_id=?", (user_id,))
        self._db().commit()

    def _load_current(self):
        """! @brief Set g.user / g.session from an authenticator or the session cookie."""
        g.user = None
        g.session = None
        g.api_key = None
        for authn in self.authenticators:
            hit = authn()
            if hit is not None:  # that authenticator decides
                if hit:
                    g.user, g.api_key = hit
                return
        tok = request.cookies.get(COOKIE_NAME)
        sess = self._session(tok)
        if not sess:
            return
        r = self._db().execute(
            "SELECT * FROM auth_users WHERE id=?", (sess["user_id"],)).fetchone()
        if not r or r["disabled"]:
            self.revoke(tok)
            return
        g.session = sess
        g.user = self._row_to_user(r)

    def _is_public(self, path):
        return is_public(path)

    def _gate(self):
        """! @brief before_request: require login and CSRF on protected paths."""
        if not self.enabled():
            g.user = {"username": "anonymous", "is_admin": True,
                      "id": 0, "source": "disabled", "role": "admin",
                      "group_id": None, "perms": {},
                      "features": features.effective_permissions("admin", {})}
            return None
        self._load_current()
        if self._is_public(request.path):
            return None
        if g.user is None:
            if request.path.startswith("/api/"):
                return jsonify({"success": False, "error": "authentication required"}), 401
            return redirect("/login")
        if request.method not in ("GET", "HEAD", "OPTIONS") and not g.api_key:
            sent = request.headers.get("X-CSRF-Token", "")
            if not g.session or sent != g.session["csrf"]:
                return jsonify({"error": "bad or missing CSRF token"}), 403
        return None

    def install(self):
        app = self.app
        app.before_request(self._gate)

        @app.after_request
        def _headers(resp):
            resp.headers.setdefault("X-Content-Type-Options", "nosniff")
            resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
            resp.headers.setdefault("Referrer-Policy", "same-origin")
            return resp

        @app.route("/login")
        def _login_page():
            return render_template("login.html")

        @app.route("/api/auth/config")
        def _auth_config():
            c = self.cfg()
            return jsonify({
                "enabled": c.get("enabled", True),
                "mode": c.get("mode", "local"),
                "needs_bootstrap": self.enabled() and self.user_count() == 0 and self.local_accounts_on(),
                # sign-in buttons modules add (OIDC / OAuth2): label + where to go
                "providers": [{"id": p["id"], "label": p.get("label") or p["id"], "url": p["url"]}
                              for p in self.providers()],
            })

        @app.route("/api/auth/login", methods=["POST"])
        def _login():
            data = request.get_json(silent=True) or {}
            username = str(data.get("username", ""))[:128]
            password = str(data.get("password", ""))[:1024]

            client = request.remote_addr
            now = time.time()
            key = (client, username.lower())
            fails = _LOGIN_FAILS.get(key)
            if fails and now - fails[1] > _LOGIN_WINDOW:
                _LOGIN_FAILS.pop(key, None); fails = None
            if (fails and fails[0] >= _LOGIN_MAX) or _client_blocked(client, now):
                return jsonify({"error": "too many failed attempts, try later"}), 429

            if self.enabled() and self.user_count() == 0 and self.local_accounts_on():
                try:
                    self.create_local_user(username, password, is_admin=True)
                    log.info("bootstrap: created initial admin %r", username)
                except Exception as e:
                    return jsonify({"error": str(e)}), 400

            u = self.authenticate(username, password)
            if not u:
                _note_failure(client, username, now)
                audit("login_failed", f"user={username!r} ip={client}")
                return jsonify({"error": "invalid credentials"}), 401
            for check in self.login_checks:
                stop = check(u, data)
                if stop:
                    body, status = stop
                    # a wrong second factor counts; the first "code required" prompt
                    # (no code sent yet) does not
                    asked = status == 403 and (body or {}).get("second_factor") and not data.get("totp")
                    if status >= 400 and not asked:
                        _note_failure(client, username, now)
                    return jsonify(body), status
            _LOGIN_FAILS.pop(key, None)
            token, csrf = self._new_session(u["id"])
            resp = jsonify({"ok": True, "user": self._row_to_user(u), "csrf": csrf})
            self._set_session_cookie(resp, token)
            return resp

        @app.route("/api/auth/logout", methods=["POST"])
        def _logout():
            tok = request.cookies.get(COOKIE_NAME)
            if tok:
                self.revoke(tok)
            resp = jsonify({"ok": True})
            resp.delete_cookie(COOKIE_NAME)
            return resp

        @app.route("/api/auth/me")
        def _me():
            if not g.get("user"):
                return jsonify({"user": None}), 401
            return jsonify({
                "user": g.user,
                "csrf": g.session["csrf"] if g.get("session") else None,
            })

        @app.route("/api/auth/password", methods=["POST"])
        def _change_password():
            if not g.get("user"):
                return jsonify({"error": "not logged in"}), 401
            if g.user["source"] != "local":
                return jsonify({"error": f"password managed by {g.user['source']}"}), 400
            data = request.get_json(silent=True) or {}
            old = data.get("old_password", "")
            new = data.get("new_password", "")
            r = self.get_user(g.user["username"])
            if not r or not check_password_hash(r["password_hash"], old):
                return jsonify({"error": "current password incorrect"}), 403
            if not new:
                return jsonify({"error": "new password required"}), 400
            self.set_password(g.user["id"], new)
            # end the user's other sessions; a request signed in with an API key has none
            # of its own to keep, so it ends them all
            keep = g.session["token"] if g.session else ""
            self.drop_pending(g.user["id"], keep=keep)
            self._db().execute("DELETE FROM auth_sessions WHERE user_id=? AND token<>?",
                               (g.user["id"], keep))
            self._db().commit()
            return jsonify({"ok": True})

        def require_admin(fn=None, *, level="write"):
            """! @brief Decorator for account management: admins, or users with `level` on
            settings.users (who may not touch admin accounts or the admin flag).
            """
            def deco(fn):
                @functools.wraps(fn)
                def wrap(*a, **k):
                    u = g.get("user")
                    if not u:
                        return jsonify({"success": False, "error": "authentication required"}), 401
                    if not u.get("is_admin") and not features.has_level(
                            u.get("features") or {}, features.settings_tab_feature("users"), level):
                        return jsonify({"error": "admin required"}), 403
                    return fn(*a, **k)
                wrap._cim_gate = ("settings.users", level)
                return wrap
            return deco(fn) if fn else deco

        def _manager_limit(target_id=None, d=None):
            """! @brief For a non-admin manager: an error response when touching admins, else None."""
            if g.user.get("is_admin"):
                return None
            if d is not None and d.get("is_admin"):
                return jsonify({"error": "only an admin can grant admin"}), 403
            if target_id is not None:
                r = self._db().execute("SELECT is_admin FROM auth_users WHERE id=?", (target_id,)).fetchone()
                if r is not None and r["is_admin"]:
                    return jsonify({"error": "only an admin can change an admin account"}), 403
            return None

        @app.route("/api/auth/users")
        @require_admin(level="read")
        def _list_users():
            users = self.list_users()
            return jsonify({"users": users,
                            "columns": user_columns(users),
                            "groups": self.list_groups(),
                            "account_fields": account_fields(),
                            "mode": self.cfg().get("mode"),
                            "modes": self.password_modes()})

        @app.route("/api/auth/users/create", methods=["POST"])
        @require_admin
        def _create_user():
            d = request.get_json(silent=True) or {}
            if d.get("role") is not None and d["role"] not in features.ROLE_DEFAULT_LEVEL:
                return jsonify({"error": "unknown role"}), 400
            if d.get("role") == "admin" and not g.user.get("is_admin"):
                return jsonify({"error": "only an admin can grant admin"}), 403
            lim = _manager_limit(None, d)
            if lim:
                return lim
            try:
                u = self.create_local_user(
                    d.get("username"), d.get("password"),
                    is_admin=bool(d.get("is_admin")),
                    display_name=d.get("display_name"),
                    email=d.get("email"),
                    role=d.get("role"),
                    group_id=d.get("group_id"),
                    group_ids=d.get("group_ids"),
                    perms=d.get("perms"),
                    extra=d.get("extra"))
            except Exception as e:
                return jsonify({"error": str(e)}), 400
            return jsonify({"ok": True, "user": u})

        @app.route("/api/auth/users/update", methods=["POST"])
        @require_admin
        def _update_user():
            d = request.get_json(silent=True) or {}
            uid = d.get("id")
            if not uid:
                return jsonify({"error": "id required"}), 400
            lim = _manager_limit(uid, d)
            if lim:
                return lim
            if d.get("role") == "admin" and not g.user.get("is_admin"):
                return jsonify({"error": "only an admin can grant admin"}), 403
            if d.get("is_admin") is False or d.get("disabled") is True:
                admins = [u for u in self.list_users()
                          if u["is_admin"] and not u["disabled"]]
                if len(admins) <= 1 and admins and admins[0]["id"] == uid:
                    return jsonify({"error": "cannot demote/disable the last "
                                    "active admin"}), 400
            if d.get("role") is not None and d["role"] not in features.ROLE_DEFAULT_LEVEL:
                return jsonify({"error": "unknown role"}), 400
            kw = dict(is_admin=d.get("is_admin"), disabled=d.get("disabled"),
                      display_name=d.get("display_name"), email=d.get("email"),
                      role=d.get("role"), perms=d.get("perms"))
            if "group_ids" in d:
                if not isinstance(d.get("group_ids") or [], list):
                    return jsonify({"error": "group_ids must be a list"}), 400
                kw["group_ids"] = d.get("group_ids") or []
            elif "group_id" in d:
                kw["group_id"] = d.get("group_id")
            if "extra" in d:
                kw["extra"] = d.get("extra")
            try:
                self.update_user(uid, **kw)
            except ValueError as e:
                return jsonify({"error": str(e)}), 400
            # disabling or demoting signs the user out now
            if d.get("disabled") is True or d.get("is_admin") is False:
                self.revoke_user_sessions(uid)
            if d.get("disabled") is True:
                self._user_event("user.disabled", uid)
            return jsonify({"ok": True})

        @app.route("/api/auth/features")
        @require_admin(level="read")
        def _features():
            return jsonify(features.catalog())

        @app.route("/api/auth/groups")
        @require_admin(level="read")
        def _list_groups():
            return jsonify({"groups": self.list_groups(),
                            "account_fields": account_fields(),
                            "catalog": features.catalog()})

        @app.route("/api/auth/groups/create", methods=["POST"])
        @require_admin
        def _create_group():
            d = request.get_json(silent=True) or {}
            try:
                if d.get("role") == "admin" and not g.user.get("is_admin"):
                    return jsonify({"error": "only an admin can grant admin"}), 403
                if d.get("role") is not None and d["role"] not in features.ROLE_DEFAULT_LEVEL:
                    return jsonify({"error": "unknown role"}), 400
                grp = self.create_group(
                    d.get("name"), role=d.get("role") or "custom",
                    perms=d.get("perms") or {}, extra=d.get("extra"))
                if isinstance(d.get("members"), list):
                    self.update_group(grp["id"], members=d["members"])
            except Exception as e:
                return jsonify({"error": str(e)}), 400
            return jsonify({"ok": True, "group": grp})

        @app.route("/api/auth/groups/update", methods=["POST"])
        @require_admin
        def _update_group():
            d = request.get_json(silent=True) or {}
            gid = d.get("id")
            if not gid:
                return jsonify({"error": "id required"}), 400
            if d.get("role") == "admin" and not g.user.get("is_admin"):
                return jsonify({"error": "only an admin can grant admin"}), 403
            if d.get("role") is not None and d["role"] not in features.ROLE_DEFAULT_LEVEL:
                return jsonify({"error": "unknown role"}), 400
            if "members" in d and not isinstance(d.get("members"), list):
                return jsonify({"error": "members must be a list of user ids"}), 400
            try:
                self.update_group(gid, name=d.get("name"), role=d.get("role"),
                                  perms=d.get("perms"), extra=d.get("extra"),
                                  members=d.get("members"))
            except ValueError as e:
                return jsonify({"error": str(e)}), 400
            return jsonify({"ok": True})

        @app.route("/api/auth/groups/delete", methods=["POST"])
        @require_admin
        def _delete_group():
            d = request.get_json(silent=True) or {}
            gid = d.get("id")
            if not gid:
                return jsonify({"error": "id required"}), 400
            self.delete_group(gid)
            return jsonify({"ok": True})

        @app.route("/api/auth/users/set_password", methods=["POST"])
        @require_admin
        def _admin_set_password():
            d = request.get_json(silent=True) or {}
            uid, pw = d.get("id"), d.get("password")
            if not uid or not pw:
                return jsonify({"error": "id and password required"}), 400
            lim = _manager_limit(uid)
            if lim:
                return lim
            self.set_password(uid, pw)
            self.revoke_user_sessions(uid)
            return jsonify({"ok": True})

        @app.route("/api/auth/users/delete", methods=["POST"])
        @require_admin
        def _delete_user():
            d = request.get_json(silent=True) or {}
            uid = d.get("id")
            if not uid:
                return jsonify({"error": "id required"}), 400
            if g.user["id"] == uid:
                return jsonify({"error": "cannot delete yourself"}), 400
            lim = _manager_limit(uid)
            if lim:
                return lim
            self.delete_user(uid)
            return jsonify({"ok": True})

        return self